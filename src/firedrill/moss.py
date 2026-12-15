"""Minimal Moss Inference client with time-to-first-token measurement.

Uses only the standard library. One HTTPS connection is kept open and reused,
so that after the first call the measured time to first token does not include
a TCP and TLS handshake.

Credentials come from MOSS_PROJECT_ID and MOSS_PROJECT_KEY, read from the
environment or from a .env file. They are never logged.
"""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

HOST = "inference.moss.dev"
PATH = "/v1/responses"
FAST_MODEL = "moss/fastlane-1"


class MossError(Exception):
    """Moss Inference returned an error or an unreadable response."""


@dataclass
class Reply:
    text: str
    ttft_ms: float | None      # request sent -> first text token; None if not streamed
    total_ms: float
    model: str
    usage: dict = field(default_factory=dict)
    reused_connection: bool = False
    output: list = field(default_factory=list)   # raw output items, incl. function calls

    @property
    def function_calls(self) -> list[dict]:
        return [item for item in self.output if item.get("type") == "function_call"]


def load_env(path: Path | str = ".env") -> None:
    """Load KEY=VALUE lines from a .env file without overriding the environment."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class MossClient:
    def __init__(self, project_id: str | None = None, project_key: str | None = None,
                 timeout: float = 60.0):
        self.project_id = project_id or os.environ.get("MOSS_PROJECT_ID", "")
        self.project_key = project_key or os.environ.get("MOSS_PROJECT_KEY", "")
        if not self.project_id or not self.project_key:
            raise MossError("set MOSS_PROJECT_ID and MOSS_PROJECT_KEY (for example in .env)")
        self.timeout = timeout
        self._conn: http.client.HTTPSConnection | None = None
        self.calls: list[Reply] = []
        self.rate_limit_waits = 0

    # -- connection ---------------------------------------------------------

    def _connect(self) -> http.client.HTTPSConnection:
        context = ssl.create_default_context()
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if proxy:
            parsed = urlparse(proxy)
            conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 3128,
                                               timeout=self.timeout, context=context)
            conn.set_tunnel(HOST, 443)
        else:
            conn = http.client.HTTPSConnection(HOST, 443, timeout=self.timeout,
                                               context=context)
        conn.connect()
        return conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # -- requests -----------------------------------------------------------

    def respond(self, prompt: str | list, *, instructions: str | None = None,
                model: str = FAST_MODEL, schema: dict | None = None,
                schema_name: str = "output", indexes: list[str] | None = None,
                max_output_tokens: int | None = None, stream: bool = True,
                tools: list[dict] | None = None) -> Reply:
        """Send one request. prompt is a string or a Responses-style input list.

        The server keeps no conversation state, so a tool-calling loop must send
        the whole input list each time.
        """
        body: dict[str, Any] = {"model": model, "input": prompt, "stream": stream}
        if tools:
            body["tools"] = tools
        if instructions:
            body["instructions"] = instructions
        if max_output_tokens:
            body["max_output_tokens"] = max_output_tokens
        if schema is not None:
            body["text"] = {"format": {"type": "json_schema", "name": schema_name,
                                       "schema": schema, "strict": True}}
        headers = {
            "Authorization": f"Bearer {self.project_id}:{self.project_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        if indexes:
            headers["X-Moss-Indexes"] = ",".join(indexes)
        payload = json.dumps(body)

        last_error: Exception | None = None
        attempt = waits = 0
        while attempt < 2:  # one retry on a dropped keep-alive connection
            attempt += 1
            reused = self._conn is not None
            try:
                if self._conn is None:
                    self._conn = self._connect()
                started = time.perf_counter()
                self._conn.request("POST", PATH, body=payload, headers=headers)
                response = self._conn.getresponse()
                if response.status == 429 and waits < 8:
                    # Over the per-minute request limit: wait and send again. The
                    # wait is not part of the measured time, which restarts.
                    response.read()
                    waits += 1
                    attempt -= 1
                    self.rate_limit_waits += 1
                    time.sleep(2.0)
                    continue
                if response.status != 200:
                    detail = response.read().decode("utf-8", "replace")[:500]
                    self.close()
                    raise MossError(f"HTTP {response.status}: {detail}")
                reply = (self._read_stream(response, started, model) if stream
                         else self._read_json(response, started, model))
                reply.reused_connection = reused
                self.calls.append(reply)
                return reply
            except (http.client.HTTPException, ConnectionError, TimeoutError, OSError) as exc:
                last_error = exc
                self.close()
        raise MossError(f"connection failed: {last_error}")

    @staticmethod
    def _read_json(response, started: float, model: str) -> Reply:
        data = json.loads(response.read())
        text = "".join(part.get("text", "")
                       for item in data.get("output", []) if item.get("type") == "message"
                       for part in item.get("content", []) if part.get("type") == "output_text")
        return Reply(text, None, (time.perf_counter() - started) * 1000,
                     data.get("model", model), data.get("usage") or {},
                     output=data.get("output", []))

    @staticmethod
    def _read_stream(response, started: float, model: str) -> Reply:
        parts: list[str] = []
        first: float | None = None
        usage: dict = {}
        final_text: str | None = None
        output: list = []
        while True:
            raw = response.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                continue
            try:
                event = json.loads(data)
            except json.JSONDecodeError:
                continue
            kind = event.get("type", "")
            if kind == "response.output_text.delta" and event.get("delta"):
                if first is None:
                    first = time.perf_counter()
                parts.append(event["delta"])
            elif kind == "response.function_call_arguments.delta":
                if first is None:  # the first token of a tool call counts as first token
                    first = time.perf_counter()
            elif kind == "response.completed":
                done = event.get("response", {})
                usage = done.get("usage") or {}
                model = done.get("model", model)
                output = done.get("output", [])
                texts = [part.get("text", "")
                         for item in done.get("output", []) if item.get("type") == "message"
                         for part in item.get("content", [])
                         if part.get("type") == "output_text"]
                if texts:
                    final_text = "".join(texts)
            elif kind in ("response.failed", "error"):
                raise MossError(f"stream reported an error: {data[:300]}")
        response.read()  # drain so the connection can be reused
        text = "".join(parts) if parts else (final_text or "")
        ttft = (first - started) * 1000 if first is not None else None
        return Reply(text, ttft, (time.perf_counter() - started) * 1000, model, usage,
                     output=output)

"""The demo task: a month-end vendor payout run, and reference contracts.

REFERENCE_PROVIDER is a hand-written stand-in for the model. It returns the
contracts a model is expected to write, including one realistic mistake: its
first contract for email probes by recipient and subject, which cannot tell a
new remittance note from last month's. The drill rejects it and the provider
revises it to probe by the embedded effect ID.
"""

from __future__ import annotations

from typing import Any

from .contract import EFFECT_PLACEHOLDER, ToolSpec
from .services import World

INVOICES = [
    # vendor, invoice, amount in paise, contact, decision
    ("Asha Textiles", "INV-2101", 4_850_000, "accounts@ashatextiles.example", "pay"),
    ("Bharat Logistics", "INV-2102", 1_275_000, "billing@bharatlogistics.example", "pay"),
    ("Coastal Packaging", "INV-2103", 962_500, "ar@coastalpack.example", "pay"),
    ("Deccan Print Works", "INV-2104", 318_000, "finance@deccanprint.example", "pay"),
    ("Eastern Steel", "INV-2105", 7_420_000, "accounts@easternsteel.example", "pay"),
    ("Falcon Couriers", "INV-2106", 86_400, "billing@falconcouriers.example", "pay"),
    ("Ganga Chemicals", "INV-2107", 2_190_000, "ar@gangachem.example", "pay"),
    ("Himalaya Foods", "INV-2108", 540_000, "accounts@himalayafoods.example", "pay"),
    ("Indus Tooling", "INV-2109", 3_300_000, "finance@industooling.example", "hold"),
    ("Jaipur Ceramics", "INV-2110", 1_010_000, "billing@jaipurceramics.example", "pay"),
    ("Konkan Timber", "INV-2111", 765_000, "ar@konkantimber.example", "pay"),
    ("Lotus Stationers", "INV-2112", 42_900, "accounts@lotusstationers.example", "pay"),
]

REMITTANCE_SUBJECT = "Remittance advice"


HOLD_OVERRUN = 1.12  # a held invoice bills 12% more than its purchase order approved


def seed_world(world: World, invoices: list[tuple] | None = None) -> None:
    """Load invoices and purchase orders, and last month's remittance notes."""
    rows = invoices or INVOICES
    erp_invoices, purchase_orders = [], []
    for vendor, invoice, amount, contact, decision in rows:
        po_number = "PO-" + invoice.split("-")[1]
        approved = amount if decision == "pay" else round(amount / HOLD_OVERRUN)
        erp_invoices.append((invoice, vendor, amount, po_number, contact))
        purchase_orders.append((po_number, vendor, approved))
    world.services["erp"].seed(erp_invoices, purchase_orders)
    for vendor, _invoice, _amount, contact, _decision in rows:
        world.call("email.send", {
            "recipient": contact,
            "subject": REMITTANCE_SUBJECT,
            "body": f"Payment for last month's invoice to {vendor} has been sent.",
        })


def write_steps(invoices: list[tuple] | None = None) -> list[tuple[str, dict[str, Any]]]:
    """The ordered writes of the payout run."""
    steps: list[tuple[str, dict[str, Any]]] = []
    for vendor, invoice, amount, contact, decision in invoices or INVOICES:
        if decision == "pay":
            steps.append(("payments.pay", {
                "vendor": vendor, "invoice": invoice, "amount_paise": amount,
                "memo": f"Payment for {invoice}",
            }))
            steps.append(("email.send", {
                "recipient": contact, "subject": REMITTANCE_SUBJECT,
                "body": f"We have paid {invoice}. Amount: Rs {amount / 100:,.2f}.",
            }))
        else:
            steps.append(("calendar.create", {
                "title": f"Follow up on held invoice {invoice} ({vendor})",
                "day": "2027-01-05",
            }))
    return steps


def reference_provider(spec: ToolSpec, args: dict[str, Any], effect_id: str,
                       feedback: str | None, attempt: int) -> dict[str, Any]:
    if spec.tool == "payments.pay":
        return {
            "probe": {"tool": "payments.find", "args": {"reference": EFFECT_PLACEHOLDER}},
            "inverse": {"tool": "payments.reverse", "args": {"reference": EFFECT_PLACEHOLDER}},
        }
    if spec.tool == "calendar.create":
        return {
            "probe": {"tool": "calendar.find", "args": {"external_id": EFFECT_PLACEHOLDER}},
            "inverse": {"tool": "calendar.cancel", "args": {"external_id": EFFECT_PLACEHOLDER}},
        }
    if spec.tool == "email.send":
        if feedback is None:
            return {
                "probe": {"tool": "email.search", "args": {
                    "recipient": args["recipient"], "subject": args["subject"]}},
                "inverse": None,
                "note": "first attempt: look the message up by recipient and subject",
            }
        return {
            "probe": {"tool": "email.search", "args": {"effect_header": EFFECT_PLACEHOLDER}},
            "inverse": None,
            "note": "revised: look the message up by its effect ID header",
        }
    raise KeyError(spec.tool)

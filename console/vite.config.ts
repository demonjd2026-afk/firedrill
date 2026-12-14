import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// The build lands inside the Python package, which serves it.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: { outDir: "../src/firedrill/web", emptyOutDir: true },
  server: { proxy: { "/api": "http://localhost:8787" } },
});

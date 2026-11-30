import { defineConfig } from "vite";
import { mockApi } from "./mock/plugin.ts";

// `npm run dev` serves made-up data from mock/ by default. To work against a
// real solo-runner, start it with WEBUI_PORT=8080 and run
//   SOLO_RUNNER_URL=http://localhost:8080 npm run dev
const target = process.env.SOLO_RUNNER_URL;

export default defineConfig({
  // Relative asset URLs: the UI also works behind a reverse proxy under a
  // sub-path (https://example.com/solo-runner/).
  base: "./",
  plugins: target ? [] : [mockApi()],
  server: target ? { proxy: { "/api": { target, changeOrigin: true } } } : {},
  build: {
    // The Python package serves this directory (solo_runner/webui/__init__.py).
    outDir: "../solo_runner/webui/static",
    emptyOutDir: true,
    // No inline scripts or styles: the server's Content-Security-Policy forbids them.
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
  },
});

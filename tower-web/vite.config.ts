import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The Python server (python3 -m scripts.tower up) serves dist/ and owns /api.
// In dev, Vite serves the page and forwards /api to it.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "127.0.0.1",
    // The server only accepts its own Host and Origin, so dev rewrites both. The token check still
    // applies: the page sends it in a header from localStorage, which another origin cannot read.
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8787",
        changeOrigin: true,
        headers: { origin: "http://127.0.0.1:8787" },
      },
    },
  },
  // Tower is served on loopback only, so ship readable code: a browser stack trace names real functions.
  build: {
    outDir: "dist",
    emptyOutDir: true,
    minify: false,
    sourcemap: true,
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
  },
});

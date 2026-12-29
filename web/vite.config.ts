/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true, // reachable from other devices on the LAN (e.g. Android)
    port: 5173,
    proxy: {
      // Same-origin API for remote devices: /api/x -> 127.0.0.1:4700/x.
      // Keeps staffd loopback-only and avoids CORS entirely.
      "/api": {
        target: "http://127.0.0.1:4700",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
  },
});

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { backendOrigin } from "./backend-origin.mjs";

export default defineConfig({
  plugins: [react()],
  test: {
    environment: "jsdom",
    setupFiles: "./src/test/setup.ts",
    exclude: ["e2e/**", "node_modules/**", "dist/**"],
    clearMocks: true,
    environmentOptions: {
      jsdom: { url: "http://localhost/" },
    },
  },
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api": {
        // A backend on this computer unless BACKEND_ORIGIN names another.
        target: backendOrigin(),
        changeOrigin: true,
      },
    },
  },
});

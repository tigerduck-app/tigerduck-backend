import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

// Mock mode (`npm run dev:mock`) answers /api from src/mock, so it runs with no backend.
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    // The reason rule the portal's Python reads too (src/lib/operatorText.ts).
    fs: { allow: [".", "../app/operator_text.json"] },
    proxy:
      mode === "mock"
        ? undefined
        : {
            "/api": {
              target: "http://localhost:40010",
              changeOrigin: true,
            },
          },
  },
}));

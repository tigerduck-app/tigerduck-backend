import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

export default defineConfig({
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
    proxy: {
      "/api": {
        target: "http://localhost:40010",
        changeOrigin: true,
      },
    },
  },
});

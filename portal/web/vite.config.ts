import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import path from "node:path";

// Mock mode (`--mode mock`) answers /api from src/mock, so it runs with no backend,
// and builds one index.html that opens from a folder: Chrome refuses module scripts
// and stylesheets loaded from file://, so they go inline.
function inlineBuild(): Plugin {
  return {
    name: "inline-build",
    apply: "build",
    enforce: "post",
    generateBundle(_, bundle) {
      const html = bundle["index.html"];
      if (html?.type !== "asset") return;
      let source = String(html.source);
      for (const [name, file] of Object.entries(bundle)) {
        if (file.type === "chunk") {
          // With code splitting off, Vite leaves its preload placeholder unfilled; no deps means none to preload.
          const code = file.code.replaceAll("__VITE_PRELOAD__", "void 0").replaceAll("</script", "<\\/script");
          source = source.replace(
            new RegExp(`<script[^>]*src="\\./${name}"[^>]*></script>`),
            () => `<script type="module">${code}</script>`,
          );
          delete bundle[name];
        } else if (name.endsWith(".css")) {
          source = source.replace(new RegExp(`<link[^>]*href="\\./${name}"[^>]*>`), () => `<style>${String(file.source)}</style>`);
          delete bundle[name];
        }
      }
      // The portal backend serves /static/favicon.png; from a folder it has to be inline.
      const favicon = readFileSync(path.resolve(import.meta.dirname, "../app/static/favicon.png")).toString("base64");
      html.source = source.replace('href="/static/favicon.png"',`href="data:image/png;base64,${favicon}"`);
    },
  };
}

export default defineConfig(({ mode }) => {
  const mock = mode === "mock";
  return {
    base: mock ? "./" : "/",
    plugins: [react(), ...(mock ? [inlineBuild()] : [])],
    resolve: {
      alias: {
        "@": path.resolve(import.meta.dirname, "./src"),
      },
    },
    build: mock
      ? {
          outDir: "dist-mock",
          emptyOutDir: true,
          assetsInlineLimit: 1_000_000,
          chunkSizeWarningLimit: 4_000,
          rolldownOptions: { output: { codeSplitting: false } },
        }
      : {
          outDir: "dist",
          emptyOutDir: true,
        },
    server: {
      port: 5173,
      proxy: mock
        ? undefined
        : {
            "/api": {
              target: "http://localhost:40010",
              changeOrigin: true,
            },
          },
    },
  };
});

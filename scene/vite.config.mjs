import { resolve } from "node:path";

const rua = resolve(import.meta.dirname, "../.tools/rua");
export default {
  root: rua,
  publicDir: false,
  base: "/scene-assets/",
  resolve: {
    alias: { "@": resolve(rua, "examples/typescript/viewer/src") },
    dedupe: ["react", "react-dom", "three"],
  },
  define: { "process.env.NODE_ENV": '"production"' },
  build: {
    outDir: resolve(import.meta.dirname, "../.tools/labagent-scene"),
    emptyOutDir: false,
    target: "es2023",
    minify: true,
    lib: {
      entry: resolve(import.meta.dirname, "entry.js"),
      formats: ["es"],
      fileName: () => "scene.js",
    },
  },
};

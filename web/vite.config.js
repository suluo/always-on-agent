import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
  },
  build: {
    outDir: "../alwayson/static/runtime-flow",
    emptyOutDir: true,
    cssCodeSplit: false,
    lib: {
      entry: "src/main.jsx",
      formats: ["es"],
      fileName: () => "runtime-flow.js",
      cssFileName: "runtime-flow",
    },
    rollupOptions: {
      output: {
        assetFileNames: (info) =>
          info.name && info.name.endsWith(".css") ? "runtime-flow.css" : "[name][extname]",
      },
    },
  },
});

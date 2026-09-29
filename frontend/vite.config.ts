import { defineConfig } from "vite";
export default defineConfig({
  publicDir: false,
  build: {
    outDir: "static",
    emptyOutDir: false,
    lib: {
      entry: "frontend/main.tsx",
      name: "SDP",
      formats: ["iife"],
      fileName: () => "material.js",
    },
    rollupOptions: {
      onwarn(warning, warn) {
        if (warning.code !== "MODULE_LEVEL_DIRECTIVE") warn(warning);
      },
    },
  },
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
});

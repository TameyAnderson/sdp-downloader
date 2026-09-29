import { defineConfig } from "vite";
export default defineConfig({
  publicDir: "frontend/public",
  plugins: [
    {
      name: "react-entry",
      transformIndexHtml(html) {
        return html.replace(
          /<script>[\s\S]*?<\/script>/,
          '<script type="module" src="/frontend/main.tsx"></script>',
        );
      },
    },
  ],
});

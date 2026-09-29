import { defineConfig } from "vitest/config";
export default defineConfig({
  test: {
    environment: "jsdom",
    include: ["frontend/**/*.test.ts", "frontend/**/*.test.tsx"],
    restoreMocks: true,
  },
});

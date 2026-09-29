import React from "react";
import { beforeAll, afterAll, afterEach, test, expect } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { safeUrl, historySchema, storage } from "./api";
import { Home } from "./Home";
import { Language } from "./ui";
import { I } from "./i18n";

const server = setupServer(
  http.get("http://localhost/api/history", () =>
    HttpResponse.json({
      ok: true,
      jobs: [],
      next_before: null,
      next_before_id: null,
    }),
  ),
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  cleanup();
  server.resetHandlers();
});
afterAll(() => server.close());
test("history contract validates mock responses", async () => {
  const data = await fetch("http://localhost/api/history").then((r) =>
    r.json(),
  );
  expect(historySchema.parse(data).jobs).toEqual([]);
  expect(() => historySchema.parse({ ok: true, jobs: "broken" })).toThrow();
});
test("external links reject executable URLs", () => {
  expect(safeUrl("javascript:alert(1)")).toBeUndefined();
  expect(safeUrl("https://example.com")).toBe("https://example.com/");
});
test("translations preserve matching keys", () =>
  expect(Object.keys(I.uk).sort()).toEqual(Object.keys(I.en).sort()));
test("form switches quality to bitrate and keeps draft", () => {
  storage.set("draft", "https://example.com");
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Language.Provider value="en">
        <Home jobs={[]} />
      </Language.Provider>
    </QueryClientProvider>,
  );
  expect(screen.getByLabelText("Video or post link")).toHaveProperty(
    "value",
    "https://example.com",
  );
  fireEvent.click(screen.getByRole("button", { name: "MP3" }));
  expect(screen.getByLabelText("Bitrate")).toBeTruthy();
  expect(screen.queryByLabelText("Quality")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Download to Telegram" }),
  ).toHaveProperty("disabled", true);
});

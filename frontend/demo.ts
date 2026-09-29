import { http, HttpResponse } from "msw";
import { setupWorker } from "msw/browser";
import { numberFields } from "./settings-fields";

export async function startDemo() {
  const role = new URLSearchParams(location.search).get("demo");
  const jobs = [
    {
      id: "demo-1",
      source: "youtube_video",
      mode: "video",
      status: "downloading",
      ts: Date.now() / 1000,
      pct: 42,
      title: "Невелика подорож до моря",
      url: "https://youtube.com/watch?v=demo",
    },
    {
      id: "demo-2",
      source: "instagram_reel",
      mode: "video",
      status: "done",
      ts: Date.now() / 1000 - 86400,
      pct: 100,
      title: "Місто після дощу",
      url: "https://www.instagram.com/reel/demo/",
    },
    {
      id: "demo-3",
      source: "tiktok_video",
      mode: "audio",
      status: "error",
      ts: Date.now() / 1000 - 86400,
      pct: null,
      title: "Улюблений трек",
      url: "https://www.tiktok.com/@demo/video/1",
    },
  ];
  const settings = {
    lang: "uk",
    whitelist: "0",
    notify_no_access: "0",
    cache: "1",
    engine_pref: "auto",
    titles_mode: "private",
    audio_too: "0",
    flags: {
      thumbnails: "1",
      verify_media: "1",
      verify_deep: "0",
      eng_cobalt: "1",
      eng_tikwm: "1",
      ytdlp_sleep: "0",
    },
    tunables: Object.fromEntries(numberFields.map((n) => [n.key, n.min])),
    cache_info: { entries: 12, max: 200 },
    cookies_info: {
      present: true,
      days: 42,
      updated: Date.now() / 1000 - 48 * 86400,
    },
  };
  const worker = setupWorker(
    http.all("/api/*", async ({ request }) => {
      const u = new URL(request.url);
      if (role === "error")
        return HttpResponse.json(
          { ok: false, error: "unavailable" },
          { status: 503 },
        );
      if (request.method === "POST") {
        const body = (await request.json()) as Record<string, unknown>;
        if (u.pathname === "/api/download")
          jobs.unshift({
            id: "demo-" + Date.now(),
            source: "youtube_video",
            mode: String(body.mode),
            status: "queued",
            ts: Date.now() / 1000,
            pct: 0,
            title: "Тестове завдання",
            url: String(body.url),
          });
        if (u.pathname.endsWith("/cancel")) {
          const job = jobs.find((j) => j.id === u.pathname.split("/")[3]);
          if (job) job.status = "cancelled";
        }
        if (u.pathname === "/api/settings") Object.assign(settings, body);
        return HttpResponse.json({
          ok: true,
          queued: 1,
          job_ids: [jobs[0].id],
          job_id: "demo-retry",
        });
      }
      const payload: Record<string, unknown> = {
        "/api/progress": {
          ok: true,
          jobs: jobs.filter((j) =>
            ["queued", "downloading"].includes(j.status),
          ),
          admin: role !== "user",
        },
        "/api/history": {
          ok: true,
          jobs: jobs.filter(
            (j) =>
              (!u.searchParams.get("status") ||
                j.status === u.searchParams.get("status")) &&
              j.url.includes(u.searchParams.get("search") || ""),
          ),
          next_before: null,
          next_before_id: null,
        },
        "/api/preview": {
          ok: true,
          info: {
            title: "Попередній перегляд · демо",
            uploader: "Demo creator",
            duration: 42,
          },
        },
        "/api/settings": { ok: true, settings },
        "/api/services": {
          ok: true,
          services: [
            {
              id: "youtube",
              label: "YouTube",
              enabled: true,
              tier: "extended",
            },
          ],
        },
        "/api/access": { ok: true, access: [] },
        "/api/stats": {
          ok: true,
          stats: {
            total: 12,
            ok: 10,
            fail: 2,
            by_source: [{ source: "youtube_video", c: 12 }],
            by_chat: [],
          },
        },
      };
      return HttpResponse.json(
        payload[u.pathname] || { ok: false, error: "demo_not_implemented" },
        { status: payload[u.pathname] ? 200 : 404 },
      );
    }),
  );
  await worker.start({ quiet: true, onUnhandledRequest: "bypass" });
}

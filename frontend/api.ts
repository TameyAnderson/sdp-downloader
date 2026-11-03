import { z } from "zod";
import type { components } from "./api-types";

export type Telegram = {
  initData: string;
  colorScheme?: string;
  ready?: () => void;
  expand?: () => void;
  isVersionAtLeast?: (version:string)=>boolean;
  setHeaderColor?: (color:string)=>void;
  setBackgroundColor?: (color:string)=>void;
  setBottomBarColor?: (color:string)=>void;
  onEvent?: (name: string, fn: () => void) => void;
  offEvent?: (name: string, fn: () => void) => void;
  HapticFeedback?: { selectionChanged: () => void };
  BackButton?: {
    show: () => void;
    hide: () => void;
    onClick: (fn: () => void) => void;
    offClick: (fn: () => void) => void;
  };
};
declare global {
  interface Window {
    Telegram?: { WebApp: Telegram };
  }
}
// The demo identity is compiled out of production and intercepted by MSW in dev.
export const demo =
  import.meta.env.DEV && new URLSearchParams(location.search).has("demo");
export const tg: Telegram | undefined = demo
  ? { initData: "local-demo-only", colorScheme: "light" }
  : window.Telegram?.WebApp;
export const authenticated = !!tg?.initData && location.protocol !== "file:";
export class ApiError extends Error {
  constructor(
    public code: string,
    public status = 0,
  ) {
    super(code);
  }
}
export async function request(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<unknown> {
  if (!authenticated) throw new ApiError("open_via_bot", 403);
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(abort, path.startsWith('/api/preview') ? 50000 : 20000);
  try {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    signal: controller.signal,
    headers: {
      "X-Telegram-Init-Data": tg!.initData,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok || !data || data.ok !== true)
    throw new ApiError(
      typeof data?.error === "string" ? data.error : "no_contact",
      response.status,
    );
  return data;
  } catch (error) {
    // Never retry mutations automatically: the server may have accepted them.
    if (body !== undefined && !(error instanceof ApiError)) throw new ApiError('submission_unknown');
    throw error;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}
export const jobSchema = z
  .object({
    id: z.string(),
    source: z.string(),
    mode: z.string(),
    status: z.string(),
    ts: z.number(),
    pct: z.number().nullable().optional(),
    url: z.string().nullable().optional(),
    title: z.string().nullable().optional(),
    delivery_uncertain: z.boolean().optional(),
    resolution: z.string().nullable().optional(),
    silent: z.boolean().nullable().optional(),
    failure: z
      .object({ message_key: z.string() })
      .passthrough()
      .nullable()
      .optional(),
  })
  .passthrough();
export type Job = z.infer<typeof jobSchema>;
export const historySchema = z.object({
  ok: z.literal(true),
  jobs: z.array(jobSchema),
  next_before: z.number().nullable(),
  next_before_id: z.string().nullable(),
});
export const progressSchema = z.object({
  ok: z.literal(true),
  jobs: z.array(jobSchema),
  admin: z.boolean(),
});
export const terminal = (status: string) =>
  ["done", "error", "cancelled", "interrupted", "toobig"].includes(status);
export type DownloadPayload = components["schemas"]["DownloadRequest"];
export const downloadSchema = z.object({
  ok: z.literal(true),
  queued: z.number(),
  job_ids: z.array(z.string()),
});
export function safeUrl(value: string): string | undefined {
  try {
    const u = new URL(value);
    return ["https:", "http:"].includes(u.protocol) ? u.href : undefined;
  } catch {
    return undefined;
  }
}
export const storage = {
  get(key: string, fallback = "") {
    try {
      return localStorage.getItem("sdp-" + key) ?? fallback;
    } catch {
      return fallback;
    }
  },
  set(key: string, value: string) {
    try {
      localStorage.setItem("sdp-" + key, value);
    } catch {
      /* Private browser storage may be disabled. */
    }
  },
};

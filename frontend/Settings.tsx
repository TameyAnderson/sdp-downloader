import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import { request } from "./api";
import { numberFields } from "./settings-fields";
import { useText, useTr } from "./ui";

const settingsSchema = z.object({
  settings: z
    .object({
      tunables: z.record(z.string(), z.number()),
      flags: z.record(z.string(), z.string()),
      cookies_info: z
        .object({
          present: z.boolean(),
          days: z.number().nullable().optional(),
          updated: z.number().nullable().optional(),
          expires: z.number().nullable().optional(),
          state: z.string().optional(),
        })
        .passthrough(),
      cache_info: z
        .object({ entries: z.number(), max: z.number() })
        .passthrough(),
    })
    .catchall(z.unknown()),
});
type SettingsData = z.infer<typeof settingsSchema>["settings"];
const serviceSchema = z.object({
  services: z.array(
    z.object({
      id: z.string(),
      label: z.string(),
      enabled: z.boolean(),
      tier: z.string(),
    }),
  ),
});
const accessSchema = z.object({
  access: z.array(
    z.object({ ident: z.string(), label: z.string().nullable().optional() }),
  ),
});
export function AdminSettings() {
  const text = useText();
  const client = useQueryClient();
  const settings = useQuery({
    queryKey: ["settings"],
    // Background focus refresh must not replace an unsaved settings draft.
    refetchOnWindowFocus: false,
    queryFn: ({ signal }) =>
      request("/api/settings", undefined, signal).then((d) =>
        settingsSchema.parse(d),
      ),
  });
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      request("/api/settings", body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["settings"] });
      client.invalidateQueries({ queryKey: ["services"] });
    },
  });
  if (settings.isLoading)
    return (
      <p role="status">
        {text("Завантажуємо налаштування…", "Loading settings…")}
      </p>
    );
  if (!settings.data || settings.isError)
    return (
      <div role="alert">
        <p>{text("Налаштування недоступні.", "Settings are unavailable.")}</p>
        <button onClick={() => settings.refetch()}>
          {text("Спробувати знову", "Try again")}
        </button>
      </div>
    );
  return (
    <>
      <p className="eyebrow">
        {text(
          "Керування ботом · адміністратор",
          "Bot management · administrator",
        )}
      </p>
      <SettingsForm
        key={settings.dataUpdatedAt}
        data={settings.data.settings}
        save={(body) => save.mutate(body)}
        pending={save.isPending}
      />
      {save.isError && (
        <p role="alert">
          {text(
            "Зміни не збережено. Спробуй ще раз.",
            "Changes were not saved. Try again.",
          )}
        </p>
      )}
      {save.isSuccess && <p role="status">{text("Збережено", "Saved")}</p>}
      <Services />
      <Access />
      <Maintenance />
      <Stats />
    </>
  );
}
function SettingsForm({
  data,
  save,
  pending,
}: {
  data: SettingsData;
  save: (body: Record<string, unknown>) => void;
  pending: boolean;
}) {
  const tr = useTr();
  const text = useText();
  const [values, setValues] = useState<Record<string, unknown>>({
    ...data,
    ...data.flags,
    ...data.tunables,
  });
  const update = (key: string, value: unknown) =>
    setValues((v) => ({ ...v, [key]: value }));
  const toggle = (key: string, label: string) => (
    <label className="setting-row" key={key}>
      <span>{tr(label)}</span>
      <input
        type="checkbox"
        role="switch"
        checked={String(values[key]) === "1"}
        onChange={(e) => update(key, e.target.checked ? "1" : "0")}
      />
    </label>
  );
  const numeric = (keys: string[]) =>
    numberFields
      .filter((n) => keys.includes(n.key))
      .map((n) => (
        <label className="setting-row" key={n.key} htmlFor={"t-" + n.key}>
          <span>{tr(n.label)}</span>
          <input
            id={"t-" + n.key}
            type="number"
            min={n.min}
            max={n.max}
            step={n.step}
            required
            value={String(values[n.key] ?? "")}
            onChange={(e) => update(n.key, e.target.value)}
          />
        </label>
      ));
  const select = (key: string, label: string, options: [string, string][]) => (
    <label className="setting-row">
      <span>{tr(label)}</span>
      <select
        value={String(values[key] || "")}
        onChange={(e) => update(key, e.target.value)}
      >
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </label>
  );
  const basic = ["cache_max", "cache_clear_days"];
  const quality = [
    "max_height",
    "long_max_height",
    "long_min_height",
    "playlist_max",
    "long_job_notify",
  ];
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const body: Record<string, unknown> = {};
        for (const key of [
          "lang",
          "whitelist",
          "notify_no_access",
          "cache",
          "audio_too",
          "engine_pref",
          "titles_mode",
          ...Object.keys(data.flags),
          ...numberFields.map((n) => n.key),
        ])
          body[key] = values[key];
        save(body);
      }}
    >
      <label className="setting-row">
        <span>{text("Мова повідомлень бота", "Bot message language")}</span>
        <select
          value={String(values.lang || "uk")}
          onChange={(e) => update("lang", e.target.value)}
        >
          <option value="uk">Українська</option>
          <option value="en">English</option>
        </select>
      </label>
      <details className="settings-group">
        <summary>{tr("beh_label")}</summary>
        {numeric(quality)}
        {toggle("thumbnails", "fl_thumbnails")}
        {toggle("verify_media", "fl_verify")}
        {toggle("verify_deep", "fl_deep")}
        {toggle("prefer_h264", "fl_h264")}
        {toggle("audio_too", "audio_too_label")}
        {select("titles_mode", "titles_label", [
          ["off", tr("tit_off")],
          ["private", tr("tit_priv")],
          ["all", tr("tit_all")],
        ])}
      </details>
      <details className="settings-group">
        <summary>{tr("engines_label")}</summary>
        {toggle("eng_cobalt", "Cobalt")}
        {toggle("eng_tikwm", "tikwm")}
        {select("engine_pref", "engine_label", [
          ["auto", tr("eng_auto")],
          ["cobalt", "Cobalt"],
          ["ytdlp", "yt-dlp"],
        ])}
        <p className="hint">{tr("engine_hint")}</p>
      </details>
      <details className="settings-group">
        <summary>
          {tr("cache_label")} · {data.cache_info.entries}
        </summary>
        {toggle("cache", "cache_label")}
        {numeric(basic)}
      </details>
      <details className="settings-group">
        <summary>{tr("limits_label")}</summary>
        {numeric(
          numberFields
            .map((n) => n.key)
            .filter(
              (k) => ![...basic, ...quality, "cookies_warn_days"].includes(k),
            ),
        )}
        {toggle("ytdlp_sleep", "fl_sleep")}
      </details>
      <details className="settings-group">
        <summary>
          Cookies ·{" "}
          {data.cookies_info.present
            ? text("додані", "present")
            : text("відсутні", "missing")}
        </summary>
        <p>
          {data.cookies_info.days == null
            ? tr("ck_unknown")
            : tr("ck_days").replace("{d}", String(data.cookies_info.days))}
        </p>
        <p className="hint">{tr("ck_unverified")}</p>
        {(() => {
          // One line per service: a short-lived YouTube key must not read as
          // "Instagram cookies are expiring", and the other way round.
          const services = (data.cookies_info as { services?: unknown })
            .services;
          if (!services || typeof services !== "object") return null;
          const warn = Number(data.tunables.cookies_warn_days ?? 3);
          const entries = Object.entries(
            services as Record<string, { days?: number | null; keys?: string[] }>,
          );
          if (!entries.length) return null;
          return (
            <ul className="cookie-services">
              {entries.map(([name, s]) => {
                const days = s?.days;
                const state =
                  days == null
                    ? tr("ck_on")
                    : days <= 0
                      ? tr("ck_dead")
                      : warn && days <= warn
                        ? tr("ck_soon")
                        : tr("ck_on");
                return (
                  <li key={name}>
                    <strong>{name}</strong> · {state}
                    {days == null
                      ? ` · ${tr("ck_none")}`
                      : ` · ~${days} ${text("дн.", "d")}`}
                    {s?.keys?.length
                      ? ` · ${tr("ck_keys")}: ${s.keys.join(", ")}`
                      : ""}
                  </li>
                );
              })}
            </ul>
          );
        })()}
        {data.cookies_info.updated && (
          <p>
            {tr("ck_upd")}{" "}
            {new Date(data.cookies_info.updated * 1000).toLocaleString()}
          </p>
        )}
        {numeric(["cookies_warn_days"])}
        <p className="hint">{tr("ck_send_hint")}</p>
      </details>
      <details className="settings-group">
        <summary>{tr("wl_label")}</summary>
        {toggle("whitelist", "wl_label")}
        {toggle("notify_no_access", "notify_label")}
        <p className="hint">{tr("wl_hint")}</p>
      </details>
      <button className="primary" disabled={pending}>
        {pending ? text("Зберігаємо…", "Saving…") : tr("save")}
      </button>
    </form>
  );
}
function Services() {
  const tr = useTr();
  const [open, setOpen] = useState(false);
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["services"],
    enabled: open,
    queryFn: ({ signal }) =>
      request("/api/services", undefined, signal).then((d) =>
        serviceSchema.parse(d),
      ),
  });
  const save = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) =>
      request("/api/settings", { ["svc:" + id]: on ? "1" : "0" }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["services"] }),
  });
  return (
    <details
      className="settings-group"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{tr("services_label")}</summary>
      {query.isError && <p role="alert">{tr("no_contact")}</p>}
      {query.data?.services.map((s) => (
        <label key={s.id} className="setting-row">
          <span>
            {s.label}
            <small>{tr(s.tier === "extended" ? "extended" : "basic")}</small>
          </span>
          <input
            type="checkbox"
            role="switch"
            checked={s.enabled}
            disabled={save.isPending}
            onChange={(e) => save.mutate({ id: s.id, on: e.target.checked })}
          />
        </label>
      ))}
      {save.isError && <p role="alert">{tr("no_contact")}</p>}
    </details>
  );
}
function Access() {
  const tr = useTr();
  const [open, setOpen] = useState(false);
  const [ident, setIdent] = useState("");
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["access"],
    enabled: open,
    queryFn: ({ signal }) =>
      request("/api/access", undefined, signal).then((d) =>
        accessSchema.parse(d),
      ),
  });
  const save = useMutation({
    mutationFn: (body: Record<string, string>) => request("/api/access", body),
    onSuccess: () => {
      setIdent("");
      client.invalidateQueries({ queryKey: ["access"] });
    },
  });
  return (
    <details
      className="settings-group"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{tr("access_list_title")}</summary>
      <form
        className="search"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({ ident });
        }}
      >
        <input
          aria-label={tr("add_chat")}
          placeholder={tr("ph_chat")}
          value={ident}
          required
          onChange={(e) => setIdent(e.target.value)}
        />
        <button disabled={save.isPending}>{tr("add")}</button>
      </form>
      <p className="hint">{tr("wl_note")}</p>
      {query.data?.access.map((a) => (
        <div className="setting-row" key={a.ident}>
          <span>
            {a.label || a.ident}
            <small>{a.ident}</small>
          </span>
          <button
            disabled={save.isPending}
            aria-label={tr("remove_chat") + " " + a.ident}
            onClick={() => save.mutate({ ident: a.ident, action: "remove" })}
          >
            ×
          </button>
        </div>
      ))}
      {(save.isError || query.isError) && (
        <p role="alert">{tr("no_contact")}</p>
      )}
    </details>
  );
}
function Maintenance() {
  const tr = useTr();
  const text = useText();
  const action = useMutation({
    mutationFn: (path: string) => request(path, {}),
  });
  return (
    <details className="settings-group">
      <summary>
        {text("Обслуговування та резервна копія", "Maintenance and backup")}
      </summary>
      <p className="hint">{tr("backup_hint")}</p>
      <div className="actions">
        <button
          disabled={action.isPending}
          onClick={() => action.mutate("/api/backup")}
        >
          {tr("backup_btn")}
        </button>
        <button
          disabled={action.isPending}
          onClick={() => {
            if (window.confirm(tr("cache_clear") + "?"))
              action.mutate("/api/cache/clear");
          }}
        >
          {tr("cache_clear")}
        </button>
      </div>
      <p className="hint">{tr("restore_hint")}</p>
      {action.isSuccess && <p role="status">{text("Виконано", "Done")}</p>}
      {action.isError && <p role="alert">{tr("no_contact")}</p>}
    </details>
  );
}
function Stats() {
  const text = useText();
  const tr = useTr();
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: ["stats"],
    enabled: open,
    queryFn: ({ signal }) =>
      request("/api/stats", undefined, signal).then((d) =>
        z
          .object({
            stats: z.object({
              total: z.number(),
              ok: z.number(),
              fail: z.number(),
              by_source: z.array(
                z.object({
                  name: z.string().nullable().optional(),
                  source: z.string().optional(),
                  c: z.number(),
                }),
              ),
              by_chat: z.array(
                z.object({
                  name: z.string().nullable().optional(),
                  source: z.string().optional(),
                  c: z.number(),
                }),
              ),
            }),
          })
          .parse(d),
      ),
  });
  return (
    <details
      className="settings-group"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{text("Статистика бота", "Bot statistics")}</summary>
      {query.isError && <p role="alert">{tr("no_contact")}</p>}
      {query.data && (
        <>
          <div className="stats-strip">
            {(["total", "ok", "fail"] as const).map((k) => (
              <div key={k}>
                <strong>{query.data.stats[k]}</strong>
                <span>{tr(k)}</span>
              </div>
            ))}
          </div>
          {(["by_source", "by_chat"] as const).map((k) => (
            <section key={k}>
              <h3>{tr(k)}</h3>
              {query.data.stats[k].map((row, i) => (
                <div className="setting-row" key={i}>
                  <span>{row.name || row.source}</span>
                  <strong>{row.c}</strong>
                </div>
              ))}
            </section>
          ))}
        </>
      )}
    </details>
  );
}

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { z } from "zod";
import {
  authenticated,
  downloadSchema,
  request,
  storage,
  terminal,
  tg,
  type DownloadPayload,
  type Job,
} from "./api";
import { Jobs } from "./Jobs";
import { Empty, Icon, useText, useTr } from "./ui";

export function Home({
  jobs,
  canPreview = false,
}: {
  jobs: Job[];
  canPreview?: boolean;
}) {
  const text = useText();
  const tr = useTr();
  const client = useQueryClient();
  const [draft, setDraft] = useState(() => storage.get("draft"));
  const [mode, setMode] = useState<"video" | "audio">("video");
  const [quality, setQuality] = useState("");
  const [abr, setAbr] = useState("");
  const [previewUrl, setPreviewUrl] = useState("");
  const links = draft.split("\n").filter((x) => x.trim());
  useEffect(() => {
    storage.set("draft", draft);
    const id = setTimeout(
      () => setPreviewUrl(draft.match(/https?:\/\/\S+/)?.[0] || ""),
      600,
    );
    return () => clearTimeout(id);
  }, [draft]);
  const preview = useQuery({
    queryKey: ["preview", previewUrl],
    enabled: authenticated && canPreview && !!previewUrl,
    staleTime: 60000,
    retry: false,
    queryFn: async ({ signal }) =>
      z
        .object({
          info: z
            .object({
              title: z.string().nullable().optional(),
              uploader: z.string().nullable().optional(),
              duration: z.number().nullable().optional(),
              size: z.number().nullable().optional(),
            })
            .passthrough(),
        })
        .parse(
          await request(
            "/api/preview?url=" + encodeURIComponent(previewUrl),
            undefined,
            signal,
          ),
        ),
  });
  const submit = useMutation({
    mutationFn: (body: DownloadPayload) => {
      return request("/api/download", body).then((d) =>
        downloadSchema.parse(d),
      );
    },
    onSuccess: (_result, submitted) => {
      setDraft(current => current.trim() === submitted.url ? '' : current);
      client.invalidateQueries({ queryKey: ["progress"] });
      client.invalidateQueries({ queryKey: ["history"] });
    },
  });
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>{text("Завантажити", "Download")}</h1>
        </div>
        <span className="heading-mark">
          <Icon name="download" />
        </span>
      </div>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          if(submit.isPending || !authenticated) return;
          submit.mutate({initData:tg?.initData||'',url:draft.trim(),mode,quality:quality?Number(quality):null,abr:abr?Number(abr):null});
        }}
      >
        <label htmlFor="url">
          {text("Посилання на відео або допис", "Video or post link")}
        </label>
        <textarea
          id="url"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="https://…"
          rows={4}
          required
          maxLength={32768}
        />
        <p className="hint">{tr("links_hint")}</p>
        {links.length > 1 && (
          <ul className="link-list">
            {links.map((link, i) => (
              <li key={i}>
                <span>{link}</span>
                <button
                  type="button"
                  aria-label={
                    text("Прибрати посилання", "Remove link") + " " + (i + 1)
                  }
                  onClick={() =>
                    setDraft(links.filter((_, n) => n !== i).join("\n"))
                  }
                >
                  <Icon name="close" />
                </button>
              </li>
            ))}
          </ul>
        )}
        {preview.data?.info.title && (
          <div className="preview">
            <span className="source-mark">↗</span>
            <div>
              <strong>{preview.data.info.title}</strong>
              <p>{preview.data.info.uploader}</p>
              <p>{[
                preview.data.info.duration ? `${Math.floor(preview.data.info.duration / 60)}:${String(Math.round(preview.data.info.duration % 60)).padStart(2, '0')}` : '',
                preview.data.info.size ? `${(preview.data.info.size / 1048576).toFixed(1)} MB` : '',
              ].filter(Boolean).join(' · ')}</p>
            </div>
          </div>
        )}
        <div className="format-row">
          <div className="segmented" aria-label={text("Формат", "Format")}>
            {(["video", "audio"] as const).map((m) => (
              <button
                type="button"
                key={m}
                aria-pressed={mode === m}
                onClick={() => setMode(m)}
              >
                {mode === m ? "✓ " : ""}
                {m === "video" ? text("Відео", "Video") : "MP3"}
              </button>
            ))}
          </div>
          <label className="quality">
            {mode === "video"
              ? text("Якість", "Quality")
              : text("Бітрейт", "Bitrate")}
            <select
              value={mode === "video" ? quality : abr}
              onChange={(e) =>
                mode === "video"
                  ? setQuality(e.target.value)
                  : setAbr(e.target.value)
              }
            >
              <option value="">{text("Авто", "Auto")}</option>
              {(mode === "video"
                ? [360, 480, 720, 1080, 1440, 2160, 4320]
                : [128, 192, 256, 320]
              ).map((n) => (
                <option key={n} value={n}>
                  {n}
                  {mode === "video" ? "p" : " kbps"}
                </option>
              ))}
            </select>
          </label>
        </div>
        <details className="tips">
          <summary>
            {text("Обрізка та плейлисти", "Trimming and playlists")}
          </summary>
          <p>
            {text(
              "Для обрізки допиши час після посилання: 0:10-0:30. Повний MP3 з YouTube потребує розширеного доступу. Плейлисти YouTube обробляються до встановленого адміністратором ліміту.",
              "To trim, append a time range after the link: 0:10-0:30. Full YouTube MP3 requires extended access. YouTube playlists are processed up to the administrator’s limit.",
            )}
          </p>
        </details>
        <button
          id="go"
          className="primary"
          disabled={!authenticated || !draft.trim() || submit.isPending}
        >
          <Icon name="download" />
          {submit.isPending
            ? text("Додаємо…", "Adding…")
            : text("Завантажити в Telegram", "Download to Telegram")}
        </button>
        <div role="status">
          {submit.isSuccess &&
            text(
              `Додано в чергу: ${submit.data.queued}`,
              `Queued: ${submit.data.queued}`,
            )}
        </div>
        {submit.isError && (
          <p role="alert">
            {submit.error.message === 'submission_unknown' ? text('Відповідь не отримано. Завдання могло потрапити в чергу — перевір історію перед повтором.', 'No response received. The job may already be queued — check history before retrying.') : tr(submit.error.message) == submit.error.message
              ? text(
                  "Не вдалося запустити завантаження. Перевір доступ, посилання та з’єднання.",
                  "Could not start. Check your access, link and connection.",
                )
              : tr(submit.error.message)}
          </p>
        )}
      </form>
      <section className="activity">
        <div className="section-heading">
          <h2>{text("Зараз у роботі", "In progress")}</h2>
          <span>{jobs.filter(job=>!terminal(job.status)).length}</span>
        </div>
        {jobs.length ? (
          <Jobs jobs={jobs} />
        ) : (
          <Empty
            title={text("Усе готово для нового", "Ready for something new")}
          >
            {text(
              "Додай посилання — файл надійде у чат.",
              "Add a link and receive the file in chat.",
            )}
          </Empty>
        )}
      </section>
    </>
  );
}

import { createElement, useState } from "react";
import "@material/web/progress/linear-progress.js";
import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ApiError,
  authenticated,
  historySchema,
  request,
  safeUrl,
  terminal,
  type Job,
} from "./api";
import { Empty, Icon, useText, sourceLabel } from "./ui";

export function Jobs({ jobs }: { jobs: Job[] }) {
  const text = useText();
  const client = useQueryClient();
  const [expanded, setExpanded] = useState<string | null>(null);
  const action = useMutation({
    mutationFn: async ({
      job,
      kind,
    }: {
      job: Job;
      kind: "cancel" | "retry";
    }) => {
      try {
        return await request(
          `/api/jobs/${encodeURIComponent(job.id)}/${kind}`,
          {},
        );
      } catch (e) {
        if (
          e instanceof ApiError &&
          e.code === "confirm_duplicate_risk" &&
          window.confirm(
            text(
              "Попередня відправка могла завершитися. Повторити з ризиком дублювання?",
              "The previous delivery may have succeeded. Retry with a risk of duplicates?",
            ),
          )
        )
          return request(`/api/jobs/${encodeURIComponent(job.id)}/retry`, {
            confirm_duplicate_risk: true,
          });
        throw e;
      }
    },
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ["history"] });
      client.invalidateQueries({ queryKey: ["progress"] });
    },
  });
  const status: Record<string, string> = {
    queued: text("У черзі", "Queued"),
    downloading: text("Завантаження", "Downloading"),
    processing: text("Обробка", "Processing"),
    sending: text("Відправлення", "Sending"),
    done: text("Надіслано", "Sent"),
    error: text("Помилка", "Failed"),
    cancelled: text("Скасовано", "Cancelled"),
    interrupted: text("Перервано", "Interrupted"),
    toobig: text("Завеликий файл", "File too large"),
  };
  return (
    <>
      <div className="job-list">
        {jobs.map((j, i) => {
          const day = new Date(j.ts * 1000).toLocaleDateString();
          const prev = i
            ? new Date(jobs[i - 1].ts * 1000).toLocaleDateString()
            : "";
          return (
            <div key={j.id}>
              {day !== prev && <p className="date-label">{day}</p>}
              <article className="job">
                <button
                  className="job-summary"
                  aria-expanded={expanded === j.id}
                  onClick={() => setExpanded(expanded === j.id ? null : j.id)}
                >
                  <span className="source-mark">
                    {j.mode === "audio" ? "♫" : "↘"}
                  </span>
                  <span className="job-copy">
                    <strong>
                      {j.title || j.url || sourceLabel(j.source)}
                    </strong>
                    <span>
                      {sourceLabel(j.source)} ·{" "}
                      {new Date(j.ts * 1000).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                      })}
                    </span>
                  </span>
                  <span className={`status ${j.status}`}>
                    {status[j.status] || j.status}
                  </span>
                </button>
                {!terminal(j.status) &&
                  createElement("md-linear-progress", {
                    "aria-label": status[j.status] || j.status,
                    indeterminate: j.pct == null,
                    value:
                      j.pct == null
                        ? 0
                        : Math.max(0, Math.min(100, j.pct)) / 100,
                  })}
                {expanded === j.id && (
                  <div className="job-detail">
                    <p>
                      {text("Номер завдання", "Job ID")}: {j.id}
                    </p>
                    {j.failure && (
                      <p>
                        {text(
                          "Завантаження не завершилось. Можна повторити спробу; якщо сервіс вимагає авторизацію — онови cookies через бота.",
                          "Download did not finish. Retry, or update cookies through the bot if authentication is required.",
                        )}
                      </p>
                    )}
                    {j.url && safeUrl(j.url) && (
                      <a href={safeUrl(j.url)} target="_blank" rel="noreferrer">
                        {text("Відкрити джерело", "Open source")} ↗
                      </a>
                    )}
                    <div className="actions">
                      {!terminal(j.status) ? (
                        <button
                          disabled={action.isPending}
                          onClick={() =>
                            action.mutate({ job: j, kind: "cancel" })
                          }
                        >
                          {text("Скасувати", "Cancel")}
                        </button>
                      ) : (
                        j.status !== "done" && (
                          <button
                            disabled={action.isPending}
                            onClick={() =>
                              action.mutate({ job: j, kind: "retry" })
                            }
                          >
                            {text("Повторити", "Retry")}
                          </button>
                        )
                      )}
                    </div>
                  </div>
                )}
              </article>
            </div>
          );
        })}
      </div>
      {action.isError && (
        <p role="alert">
          {text(
            "Дію не виконано. Онови список і спробуй ще раз.",
            "Action failed. Refresh and try again.",
          )}
        </p>
      )}
    </>
  );
}
export function History({ visible = true }: { visible?: boolean }) {
  const text = useText();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("");
  const [applied, setApplied] = useState("");
  const result = useInfiniteQuery({
    queryKey: ["history", applied, filter],
    enabled: authenticated && visible,
    refetchInterval: visible ? 5000 : false,
    initialPageParam: null as { ts: number; id: string } | null,
    queryFn: async ({ pageParam, signal }) => {
      const q = new URLSearchParams({
        limit: "30",
        search: applied,
        ...(filter ? { status: filter } : {}),
      });
      if (pageParam) {
        q.set("before", String(pageParam.ts));
        q.set("before_id", pageParam.id);
      }
      return historySchema.parse(
        await request("/api/history?" + q, undefined, signal),
      );
    },
    getNextPageParam: (last) =>
      last.jobs.length === 30 && last.next_before != null && last.next_before_id
        ? { ts: last.next_before, id: last.next_before_id }
        : undefined,
  });
  const jobs = result.data?.pages.flatMap((p) => p.jobs) || [];
  return (
    <>
      <div className="page-heading">
        <div>
          <p className="eyebrow">{text("Твоя медіатека", "Your library")}</p>
          <h1>{text("Історія", "History")}</h1>
        </div>
        <button
          aria-label={text("Оновити", "Refresh")}
          disabled={!authenticated || result.isFetching}
          onClick={() => result.refetch()}
        >
          ↻
        </button>
      </div>
      <form
        className="search"
        onSubmit={(e) => {
          e.preventDefault();
          setApplied(search);
        }}
      >
        <input
          aria-label={text("Пошук посилань", "Search links")}
          placeholder={text("Пошук за посиланням…", "Search by link…")}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <button type="submit">{text("Знайти", "Search")}</button>
      </form>
      <div
        className="chips"
        aria-label={text("Фільтр історії", "History filter")}
      >
        {[
          ["", text("Усі", "All")],
          ["done", text("Надіслані", "Sent")],
          ["error", text("Помилки", "Failed")],
          ["interrupted", text("Перервані", "Interrupted")],
        ].map(([v, label]) => (
          <button
            key={v}
            aria-pressed={filter === v}
            onClick={() => setFilter(v)}
          >
            {label}
          </button>
        ))}
      </div>
      {result.isError ? (
        <div role="alert">
          <p>
            {text("Не вдалося отримати історію.", "Could not load history.")}
          </p>
          <button onClick={() => result.refetch()}>
            {text("Спробувати знову", "Try again")}
          </button>
        </div>
      ) : result.isLoading ? (
        <p role="status">{text("Завантажуємо історію…", "Loading history…")}</p>
      ) : jobs.length ? (
        <Jobs jobs={jobs} />
      ) : (
        <Empty
          title={text("Тут буде твоя історія", "Your history starts here")}
        >
          {text(
            "Завантажені через бота файли з’являтимуться тут.",
            "Files downloaded through the bot will appear here.",
          )}
        </Empty>
      )}
      {result.hasNextPage && (
        <button
          disabled={result.isFetchingNextPage}
          onClick={() => result.fetchNextPage()}
        >
          {text("Показати ще", "Load more")} <Icon name="arrow" />
        </button>
      )}
    </>
  );
}

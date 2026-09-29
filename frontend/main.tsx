import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { motion, MotionConfig, useReducedMotion } from "motion/react";
import {
  authenticated,
  demo,
  progressSchema,
  request,
  storage,
  terminal,
  tg,
} from "./api";
import { Home } from "./Home";
import { History } from "./Jobs";
import { AdminSettings } from "./Settings";
import { Icon, Language, useText } from "./ui";
import tokens from "./tokens.css?inline";
import styles from "./style.css?inline";

const style = document.createElement("style");
style.textContent = tokens + "\n" + styles;
document.head.append(style);
const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: false, staleTime: 10000, refetchOnWindowFocus: true },
    mutations: { retry: false },
  },
});
const tabs = ["home", "history", "settings"] as const;
type Tab = (typeof tabs)[number];
function App() {
  const [lang, setLang] = useState(() =>
    storage.get("lang", "uk") === "en" ? "en" : "uk",
  );
  return (
    <Language.Provider value={lang}>
      <Shell lang={lang} setLang={setLang} />
    </Language.Provider>
  );
}
function Shell({
  lang,
  setLang,
}: {
  lang: string;
  setLang: (lang: string) => void;
}) {
  const text = useText();
  const [tab, setTab] = useState<Tab>("home");
  const [theme, setTheme] = useState(() => storage.get("theme", "auto"));
  const [hostTheme, setHostTheme] = useState(tg?.colorScheme);
  const [systemDark, setSystemDark] = useState(
    () => matchMedia("(prefers-color-scheme: dark)").matches,
  );
  const reduced = useReducedMotion();
  const offsets = useRef<Record<Tab, number>>({
    home: 0,
    history: 0,
    settings: 0,
  });
  const touch = useRef<{ x: number; y: number } | null>(null);
  const progress = useQuery({
    queryKey: ["progress"],
    enabled: authenticated,
    refetchInterval: 3000,
    queryFn: ({ signal }) =>
      request("/api/progress", undefined, signal).then((d) =>
        progressSchema.parse(d),
      ),
  });
  const active = progress.data?.jobs.filter((j) => !terminal(j.status)) || [];
  const admin = !progress.isError && progress.data?.admin === true;
  function navigate(next: Tab) {
    offsets.current[tab] = window.scrollY;
    setTab(next);
    requestAnimationFrame(() => window.scrollTo(0, offsets.current[next]));
    try {
      tg?.HapticFeedback?.selectionChanged();
    } catch {}
  }
  useEffect(() => {
    document.documentElement.lang = lang;
    storage.set("lang", lang);
  }, [lang]);
  useEffect(() => {
    const media = matchMedia("(prefers-color-scheme: dark)");
    const onSystem = () => setSystemDark(media.matches);
    const onHost = () => setHostTheme(tg?.colorScheme);
    media.addEventListener("change", onSystem);
    tg?.onEvent?.("themeChanged", onHost);
    try {
      tg?.ready?.();
      tg?.expand?.();
    } catch {}
    document.documentElement.dataset.ready = "true";
    return () => {
      media.removeEventListener("change", onSystem);
      tg?.offEvent?.("themeChanged", onHost);
    };
  }, []);
  useEffect(() => {
    storage.set("theme", theme);
    document.documentElement.dataset.theme =
      theme === "auto" ? hostTheme || (systemDark ? "dark" : "light") : theme;
    try {
      const colors=getComputedStyle(document.documentElement);
      const surface=colors.getPropertyValue('--md-sys-color-surface').trim();
      if(tg?.isVersionAtLeast?.('6.1')){tg.setHeaderColor?.(surface);tg.setBackgroundColor?.(surface);}
      if(tg?.isVersionAtLeast?.('7.10'))tg.setBottomBarColor?.(colors.getPropertyValue('--md-sys-color-surface-container').trim());
    } catch { /* Host color APIs are optional in browsers and older Telegram. */ }
  }, [theme, hostTheme, systemDark]);
  useEffect(() => {
    const back = () => navigate("home");
    try {
      if (tab === "home") tg?.BackButton?.hide();
      else tg?.BackButton?.show();
      tg?.BackButton?.onClick(back);
    } catch {}
    return () => {
      try {
        tg?.BackButton?.offClick(back);
      } catch {}
    };
  }, [tab]);
  const names = {
    home: text("Головна", "Home"),
    history: text("Історія", "History"),
    settings: text("Налаштування", "Settings"),
  };
  return (
    <MotionConfig reducedMotion="user">
      <a className="skip-link" href="#content">
        {text("До вмісту", "Skip to content")}
      </a>
      <header className="topbar">
        <a
          className="brand"
          href="#"
          onClick={(e) => {
            e.preventDefault();
            navigate("home");
          }}
        >
          <span className="logo">s.d.p</span>
          <span>downloader</span>
        </a>
        <span className="account">
          {admin
            ? text("Адміністратор", "Administrator")
            : authenticated
              ? text("Особистий простір", "Personal space")
              : text("Перегляд", "Preview")}
        </span>
      </header>
      <nav
        className="navigation"
        aria-label={text("Головна навігація", "Main navigation")}
      >
        {tabs.map((t) => (
          <button
            key={t}
            aria-current={tab === t ? "page" : undefined}
            onClick={() => navigate(t)}
          >
            <span className="nav-icon">
              {tab === t && (
                <motion.span
                  className="nav-indicator"
                  layoutId="navigation"
                  transition={{ type: "spring", stiffness: 450, damping: 36 }}
                />
              )}
              <Icon name={t} />
            </span>
            <span>{names[t]}</span>
          </button>
        ))}
      </nav>
      <main
        id="content"
        onTouchCancel={() => {
          touch.current = null;
        }}
        onTouchStart={(e) => {
          touch.current = null;
          const target = e.target as HTMLElement;
          if (
            target.closest(
              "input,textarea,select,button,a,summary,[data-no-swipe]",
            )
          )
            return;
          const p = e.touches[0];
          touch.current = { x: p.clientX, y: p.clientY };
        }}
        onTouchEnd={(e) => {
          const start = touch.current;
          touch.current = null;
          if (!start) return;
          const p = e.changedTouches[0],
            dx = p.clientX - start.x,
            dy = p.clientY - start.y;
          if (Math.abs(dx) > 80 && Math.abs(dx) > Math.abs(dy) * 2) {
            const next = tabs[tabs.indexOf(tab) + (dx < 0 ? 1 : -1)];
            if (next) navigate(next);
          }
        }}
      >
        {demo && (
          <aside className="preview-note">
            {text(
              "ДЕМОРЕЖИМ · тестові дані, реальних завантажень немає.",
              "DEMO · sample data, no real downloads.",
            )}{" "}
            <a href="/?demo=admin">Admin</a> · <a href="/?demo=user">User</a> ·{" "}
            <a href="/?demo=error">Error</a>
          </aside>
        )}
        {!authenticated && (
          <aside className="preview-note">
            {text(
              "Перегляд дизайну · відкрий мініапку через бота, щоб завантажувати й бачити свої дані.",
              "Design preview · open through the bot to download and see your data.",
            )}
          </aside>
        )}
        {progress.isError && (
          <p className="error-banner" role="alert">
            {text(
              "Не вдалося перевірити доступ або зв’язатися з ботом.",
              "Could not verify access or connect to the bot.",
            )}{" "}
            <button onClick={() => progress.refetch()}>
              {text("Повторити", "Retry")}
            </button>
          </p>
        )}
        {tabs.map((t) => (
          <motion.section
            key={t}
            id={"page-" + t}
            hidden={tab !== t}
            aria-label={names[t]}
            initial={false}
            animate={{
              opacity: tab === t ? 1 : 0,
              y: tab === t ? 0 : reduced ? 0 : 12,
            }}
            transition={{ duration: reduced ? 0 : 0.2 }}
          >
            {t === "home" && <Home jobs={progress.isError ? [] : progress.data?.jobs || []} canPreview={admin} />}
            {t === "history" && <History visible={tab === "history"} />}
            {t === "settings" && (
              <>
                <div className="page-heading">
                  <div>
                    <p className="eyebrow">
                      {text("Так, як зручно тобі", "Make it yours")}
                    </p>
                    <h1>{names.settings}</h1>
                  </div>
                </div>
                <section className="preferences">
                  <label className="setting-row">
                    <span>
                      {text("Оформлення", "Appearance")}
                      <small>
                        {text(
                          "М’ятна палітра · Material 3",
                          "Mint palette · Material 3",
                        )}
                      </small>
                    </span>
                    <select
                      aria-label={text("Тема", "Theme")}
                      value={theme}
                      onChange={(e) => setTheme(e.target.value)}
                    >
                      {[
                        ["auto", text("Як у системі", "System")],
                        ["light", text("Світла", "Light")],
                        ["dark", text("Темна", "Dark")],
                      ].map(([v, l]) => (
                        <option key={v} value={v}>
                          {l}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="setting-row">
                    <span>{text("Мова інтерфейсу", "Interface language")}</span>
                    <select
                      aria-label={text("Мова", "Language")}
                      value={lang}
                      onChange={(e) => setLang(e.target.value)}
                    >
                      <option value="uk">Українська</option>
                      <option value="en">English</option>
                    </select>
                  </label>
                </section>
                {admin ? (
                  <AdminSettings />
                ) : (
                  <p className="hint">
                    {text(
                      "Керування ботом доступне лише адміністратору.",
                      "Bot management is available to the administrator only.",
                    )}
                  </p>
                )}
              </>
            )}
          </motion.section>
        ))}
      </main>
      {tab !== "home" && active.length > 0 && (
        <button className="active-pill" onClick={() => navigate("home")}>
          <span className="pulse" />
          {text("У роботі", "In progress")}: {active.length}{" "}
          <Icon name="arrow" />
        </button>
      )}
    </MotionConfig>
  );
}
function mount() {
  createRoot(document.getElementById("root")!).render(
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>,
  );
}
if (import.meta.env.DEV && demo) {
  import("./demo")
    .then((m) => m.startDemo())
    .then(mount)
    .catch(() => {
      document.getElementById("root")!.textContent =
        "Demo failed to start. Run npm run demo:prepare.";
    });
} else mount();

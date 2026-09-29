import { createContext, useContext } from "react";
import { I } from "./i18n";
export const Language = createContext("uk");
export function useText() {
  const lang = useContext(Language);
  return (uk: string, en: string) => (lang === "uk" ? uk : en);
}
export function useTr() {
  const lang = useContext(Language);
  return (key: string) => I[lang]?.[key] ?? I.uk[key] ?? key;
}
export function Icon({
  name,
}: {
  name: "home" | "history" | "settings" | "download" | "arrow" | "close";
}) {
  const paths = {
    home: "M3 10 12 3l9 7v11h-6v-7H9v7H3Z",
    history: "M3 11a9 9 0 1 1 2 7M3 4v7h7M12 7v5l3 2",
    settings: "M4 7h16M4 17h16M8 4v6M16 14v6",
    download: "M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4",
    arrow: "m9 5 7 7-7 7",
    close: "m6 6 12 12M18 6 6 18",
  };
  return (
    <svg
      viewBox="0 0 24 24"
      width="24"
      height="24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name]} />
    </svg>
  );
}
export function Empty({
  title,
  children,
}: {
  title: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="empty">
      <span className="empty-mark">
        <Icon name="download" />
      </span>
      <h2>{title}</h2>
      {children && <p>{children}</p>}
    </div>
  );
}
export function sourceLabel(source:string){
  const known:Record<string,string>={youtube:'YouTube',tiktok:'TikTok',instagram:'Instagram',facebook:'Facebook',twitter:'X',reddit:'Reddit',vimeo:'Vimeo',soundcloud:'SoundCloud'};
  return known[source.split('_')[0]]||source.replaceAll('_',' ');
}

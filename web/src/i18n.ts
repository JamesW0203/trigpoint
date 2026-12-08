/** Trigpoint speaks Chinese or English. Every text is written in both, side by side where it is
 * used: t("目录", "Folders"). The language is the server's setting (one for the page, its messages,
 * the command line and AI summaries); the page keeps a copy so it opens in the right one. */
import { useSyncExternalStore } from "react";

export type Lang = "zh" | "en";
const KEY = "trigpoint.lang";
const stored = () => (typeof localStorage === "undefined" ? null : localStorage.getItem(KEY));
let current: Lang = stored() === "en" ? "en" : "zh";
const subs = new Set<() => void>();

const mark = () => {
  if (typeof document !== "undefined") document.documentElement.lang = current === "en" ? "en" : "zh-CN";
};
mark();

export function setLang(lang: Lang) {
  if (lang === current) return;
  current = lang;
  if (typeof localStorage !== "undefined") localStorage.setItem(KEY, lang);
  mark();
  subs.forEach((f) => f());
}

export const getLang = () => current;

/** The text in the current language. */
export const t = (zh: string, en: string) => (current === "en" ? en : zh);

const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => {
    subs.delete(cb);
  };
};

/** Re-render on a language change: memoised components call it (the rest re-render with App). */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, getLang);
}

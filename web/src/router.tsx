// A history-API router for three routes. Links push state; the back button pops it.
import { type AnchorHTMLAttributes, type MouseEvent, useEffect, useState } from "react";

export function navigate(to: string): void {
  if (to === location.pathname + location.search) return;
  history.pushState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
}

/** The current path and query, re-rendering on navigation. */
export function useLocation(): { path: string; query: URLSearchParams } {
  const [here, setHere] = useState(() => location.pathname + location.search);
  useEffect(() => {
    const on = () => setHere(location.pathname + location.search);
    addEventListener("popstate", on);
    return () => removeEventListener("popstate", on);
  }, []);
  const [path, search = ""] = here.split("?");
  return { path, query: new URLSearchParams(search) };
}

/** Replace one query parameter without adding a history entry. */
export function setQuery(name: string, value: string | null): void {
  const q = new URLSearchParams(location.search);
  if (value === null) q.delete(name);
  else q.set(name, value);
  const s = q.toString();
  history.replaceState(null, "", location.pathname + (s ? `?${s}` : ""));
  dispatchEvent(new PopStateEvent("popstate"));
}

/** Set several query parameters at once (null removes one); push adds a history entry, so the
 *  back button returns to the view before. */
export function setQueries(values: Record<string, string | null>, push = false): void {
  const q = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(values)) {
    if (v === null || v === "") q.delete(k);
    else q.set(k, v);
  }
  const s = q.toString();
  const to = location.pathname + (s ? `?${s}` : "");
  if (push) history.pushState(null, "", to);
  else history.replaceState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
}

export function Link({ to, ...rest }: { to: string } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  const click = (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    navigate(to);
    scrollTo(0, 0);
  };
  return <a href={to} onClick={click} {...rest} />;
}

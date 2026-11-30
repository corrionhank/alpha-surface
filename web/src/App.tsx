// The shell: header with navigation, a symbol box, the connection and the market clock, then the
// page the path names. Routes: / (collector), /inventory, /charts (/history before), /screen
// (the vol screen), /symbol/:symbol (one name).
import { type FormEvent, useState } from "react";

import { type Status, useApi } from "./api";
import { Notice } from "./components/ui";
import { MarketClock } from "./components/MarketClock";
import { ChartsPage } from "./pages/Charts";
import { CollectorPage } from "./pages/Collector";
import { InventoryPage } from "./pages/Inventory";
import { ScreenPage } from "./pages/Screen";
import { SymbolPage } from "./pages/Symbol";
import { Link, navigate, useLocation } from "./router";

function Wordmark() {
  return (
    <>
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true">
        <rect width="32" height="32" rx="7" fill="var(--accent)" />
        <g fill="none" stroke="#ffffff" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M7 16 L14 16" />
          <path d="M14 16 C 18 16, 21 12, 25 9" />
          <path d="M14 16 C 18 16, 21 20, 25 23" />
        </g>
      </svg>
      <span>
        <em>alpha</em>surface
      </span>
    </>
  );
}

function Connection({ s }: { s?: Status }) {
  if (!s) return null;
  const t = s.tastytrade;
  const live = t.connected && !t.problem;
  const label = live ? t.feed || "tastytrade" : t.problem ? "tastytrade unavailable" : t.configured ? "tastytrade not used yet" : "tastytrade not set up";
  return (
    <div className="conn">
      <span className={`status ${live ? "status-good" : t.problem ? "status-warn" : ""}`} title={t.problem || label}>
        <span aria-hidden="true">{live ? "●" : t.problem ? "!" : "○"}</span> <span className="conn-label">{label}</span>
      </span>
      <MarketClock status={s} />
    </div>
  );
}

export function App() {
  const { path, query } = useLocation();
  const { data: status } = useApi<Status>("/api/status", 60_000);
  const [sym, setSym] = useState("");
  const go = (e: FormEvent) => {
    e.preventDefault();
    const s = sym.trim().toUpperCase();
    if (/^[A-Z0-9.^/=-]{1,12}$/.test(s)) {
      navigate(`/symbol/${encodeURIComponent(s)}`);
      setSym("");
    }
  };

  const symbolRoute = path.match(/^\/symbol\/([^/]+)\/?$/);
  let page;
  if (path === "/" || path === "" || path === "/collector") page = <CollectorPage />;
  else if (path === "/screen") page = <ScreenPage query={query} />;
  else if (symbolRoute)
    page = <SymbolPage key={symbolRoute[1]} symbol={decodeURIComponent(symbolRoute[1]).toUpperCase()} expiry={query.get("expiry")} live={!!status?.market.open} />;
  else if (path === "/charts" || path === "/history") page = <ChartsPage query={query} names={status?.instruments ?? status?.universe ?? []} />;
  else if (path === "/inventory") page = <InventoryPage query={query} />;
  else page = <Notice tone="info">No page at {path}. <Link to="/">Go to the collector.</Link></Notice>;
  const at = (p: string) => (path === p ? "page" : undefined);

  const t = status?.tastytrade;
  return (
    <>
      <header className="top">
        <div className="top-inner">
          <Link to="/" className="brand" aria-label="Alpha Surface">
            <Wordmark />
          </Link>
          <nav>
            <Link to="/" aria-current={path === "/" || path === "/collector" ? "page" : undefined}>
              Collector
            </Link>
            <Link to="/inventory" aria-current={at("/inventory")}>
              Inventory
            </Link>
            <Link to="/charts" aria-current={path === "/charts" || path === "/history" ? "page" : undefined}>
              Charts
            </Link>
            <Link to="/screen" aria-current={path === "/screen" || symbolRoute ? "page" : undefined}>
              Vol screen
            </Link>
          </nav>
          <form className="search" onSubmit={go} role="search">
            <input value={sym} onChange={(e) => setSym(e.target.value)} placeholder="Symbol" aria-label="Open a symbol" spellCheck={false} />
          </form>
          <Connection s={status} />
        </div>
      </header>
      <main>
        {t?.problem && (
          <Notice tone="warn">
            <strong>tastytrade is unavailable.</strong> {t.problem.replace(/\.?$/, ".")} Until it connects, SPY, QQQ and DIA read implied vol from their Cboe vol index, chains come
            from {status?.chain_source === "yfinance" ? "Yahoo (delayed)" : status?.chain_source}, and stored data fills in the rest.
          </Notice>
        )}
        {page}
      </main>
      <footer>Descriptive only: what the options market has priced against what the market has done. Not a forecast and not a trade.</footer>
    </>
  );
}

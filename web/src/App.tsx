import { useCallback, useEffect, useMemo, useState } from "react";
import { ReactFlowProvider } from "@xyflow/react";
import { api, type ModuleView, type Overview, type SearchHit, type Status } from "./api";
import { MapView } from "./MapView";
import { AskPanel, ModuleSummary, SymbolPanel, TIER_LABEL } from "./Panels";

type Tab = "detail" | "ask";

const LANG_NAME: Record<string, string> = { python: "Python", typescript: "TypeScript", javascript: "JavaScript" };

export function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [moduleId, setModuleId] = useState<string | null>(null);
  const [moduleView, setModuleView] = useState<ModuleView | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("detail");
  const [hideTests, setHideTests] = useState(true);
  const [showAmbiguous, setShowAmbiguous] = useState(false);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [error, setError] = useState<string | null>(null);

  const setAgentStatus = useCallback(
    (a: Status["agent"]) => setStatus((st) => (st ? { ...st, agent: a } : st)),
    [],
  );

  const load = useCallback(() => {
    api.status().then(setStatus, (e) => setError(String(e)));
    api.overview().then(setOverview, (e) => setError(String(e)));
  }, []);
  useEffect(load, [load]);

  useEffect(() => {
    if (!moduleId) {
      setModuleView(null);
      return;
    }
    api.module(moduleId).then(setModuleView, (e) => setError(String(e)));
  }, [moduleId, overview]);

  // Pick up edits: re-index when the tab regains focus and files changed.
  useEffect(() => {
    const onFocus = () =>
      api.reindex().then((r) => {
        if (r.reindexed) load();
      }, () => undefined);
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [load]);

  useEffect(() => {
    if (!query.trim()) {
      setHits([]);
      return;
    }
    const t = setTimeout(() => api.search(query).then(setHits, () => setHits([])), 150);
    return () => clearTimeout(t);
  }, [query]);

  /** Navigate to any symbol id: open its module and select it. */
  const pick = useCallback(
    async (id: string) => {
      try {
        const d = await api.symbol(id);
        if (d.kind === "module") {
          if (moduleId) setModuleId(d.id);
          setSelected(d.id);
        } else {
          setModuleId(d.module);
          setSelected(d.id);
        }
        setTab("detail");
      } catch {
        /* not a known symbol: ignore */
      }
    },
    [moduleId],
  );

  const selectedModule = useMemo(
    () => (!moduleId && selected ? overview?.nodes.find((n) => n.id === selected) ?? null : null),
    [overview, moduleId, selected],
  );

  const s = status?.summary;
  const cov = s?.coverage;
  return (
    <div className="app">
      <header>
        <div className="brand">
          <svg viewBox="0 0 32 32" width="20" height="20" aria-hidden>
            <path d="M16 3 L29 27 H3 Z" fill="var(--accent)" />
            <circle cx="16" cy="19" r="3" fill="var(--bg)" />
          </svg>
          <strong>Trigpoint</strong>
          {status && <span className="repo">{status.name}</span>}
        </div>
        <nav className="crumbs">
          <button className={moduleId ? "link" : "current"} onClick={() => { setModuleId(null); setSelected(moduleId); }}>
            全部模块
          </button>
          {moduleId && (
            <>
              <span className="muted">/</span>
              <span className="current">{moduleId}</span>
            </>
          )}
        </nav>
        <div className="search">
          <input placeholder="搜索类、函数、模块…" value={query} onChange={(e) => setQuery(e.target.value)} />
          {hits.length > 0 && (
            <ul className="hits">
              {hits.map((h) => (
                <li key={h.id}>
                  <button
                    onClick={() => {
                      setQuery("");
                      pick(h.id);
                    }}
                  >
                    <span className={`hit-kind k-${h.kind}`}>{h.kind}</span>
                    <span className="hit-id">{h.id}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        {s && (
          <div
            className="stats"
            title={[
              "调用边解析率 = 已解析调用点 /（已解析 + 多候选 + 未解析）。外部库和内置函数的调用不计入。",
              ...(s.languages ?? []).map(
                (l) => `${LANG_NAME[l.lang] ?? l.lang}：${l.modules} 个文件，解析率 ${l.coverage == null ? "—" : `${(l.coverage * 100).toFixed(0)}%`}`,
              ),
            ].join("\n")}
          >
            {(s.languages ?? []).length > 1
              ? (s.languages ?? []).map((l) => `${LANG_NAME[l.lang] ?? l.lang} ${l.modules}`).join(" · ")
              : `${s.counts.module ?? 0} 模块`}{" "}
            · 解析率 {cov == null ? "—" : `${(cov * 100).toFixed(0)}%`}
          </div>
        )}
      </header>

      <main>
        <div className="map">
          {error && <div className="banner error">{error}</div>}
          <ReactFlowProvider>
            <MapView
              overview={overview}
              moduleView={moduleId ? moduleView : null}
              hideTests={hideTests}
              showAmbiguous={showAmbiguous}
              selected={selected}
              onSelect={setSelected}
              onOpenModule={(id) => {
                setModuleId(id);
                setSelected(null);
              }}
            />
          </ReactFlowProvider>
          <div className="legend">
            {(["resolved", "ambiguous", "inferred"] as const).map((t) => (
              <span key={t} className={`lg lg-${t}`}>
                <i />
                {TIER_LABEL[t]}
              </span>
            ))}
            <label className="toggle">
              <input type="checkbox" checked={showAmbiguous} onChange={(e) => setShowAmbiguous(e.target.checked)} />
              显示多候选边
            </label>
            {!moduleId && (
              <label className="toggle">
                <input type="checkbox" checked={hideTests} onChange={(e) => setHideTests(e.target.checked)} />
                隐藏测试
              </label>
            )}
          </div>
        </div>

        <aside>
          <div className="tabs">
            <button className={tab === "detail" ? "on" : ""} onClick={() => setTab("detail")}>
              详情
            </button>
            <button className={tab === "ask" ? "on" : ""} onClick={() => setTab("ask")}>
              问答
            </button>
          </div>
          <div className="tab-body">
            {tab === "detail" &&
              (selectedModule ? (
                <ModuleSummary mod={selectedModule} onOpen={() => { setModuleId(selectedModule.id); setSelected(null); }} />
              ) : selected ? (
                <SymbolPanel id={selected} onPick={pick} />
              ) : (
                <div className="detail muted">
                  <p>点击地图上的节点查看详情，双击模块放大进入。</p>
                  <p>
                    实线是静态分析确定的边；虚线是按名字匹配的多个候选，可能不准；点线留给 AI 推断的边，会明确标出。
                  </p>
                </div>
              ))}
            {tab === "ask" && status && (
              <AskPanel
                status={status.agent}
                focus={selected}
                onStatus={setAgentStatus}
                onPick={pick}
              />
            )}
          </div>
        </aside>
      </main>
    </div>
  );
}

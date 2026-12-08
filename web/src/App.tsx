import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ReactFlowProvider } from "@xyflow/react";
import { api, type ModuleView, type Overview, type PackageView, type SearchHit, type Status } from "./api";
import { MapView, type MapLevel } from "./MapView";
import { AskPanel, FileSummary, PackageSummary, SymbolPanel, TIER_LABEL } from "./Panels";

type Tab = "detail" | "ask";

export function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [packageId, setPackageId] = useState<string | null>(null);
  const [packageView, setPackageView] = useState<PackageView | null>(null);
  const [moduleId, setModuleId] = useState<string | null>(null);
  const [moduleView, setModuleView] = useState<ModuleView | null>(null);
  const [mapVersion, setMapVersion] = useState(0); // bumped when the repository was re-scanned
  const [analysing, setAnalysing] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("detail");
  const [hideTests, setHideTests] = useState(true);
  const [showAmbiguous, setShowAmbiguous] = useState(false);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [error, setError] = useState<string | null>(null);
  const autoOpened = useRef(false);

  const setAgentStatus = useCallback(
    (a: Status["agent"]) => setStatus((st) => (st ? { ...st, agent: a } : st)),
    [],
  );

  const load = useCallback(() => {
    api.status().then(setStatus, (e) => setError(String(e)));
    api.overview().then(setOverview, (e) => setError(String(e)));
  }, []);
  useEffect(load, [load]);

  // A repository with a single package opens straight into it.
  useEffect(() => {
    if (!overview || autoOpened.current) return;
    autoOpened.current = true;
    if (overview.nodes.length === 1) setPackageId(overview.nodes[0].id);
  }, [overview]);

  // Opening a package computes its call graph the first time, which can take a moment.
  useEffect(() => {
    setPackageView(null);
    if (!packageId) return;
    let cancelled = false;
    setAnalysing(true);
    api
      .package(packageId)
      .then(
        (view) => {
          if (cancelled) return;
          setPackageView(view);
          api.status().then(setStatus, () => undefined); // coverage now includes this package
        },
        (e) => !cancelled && setError(String(e)),
      )
      .finally(() => !cancelled && setAnalysing(false));
    return () => {
      cancelled = true;
    };
  }, [packageId, mapVersion]);

  useEffect(() => {
    setModuleView(null);
    if (!moduleId) return;
    let cancelled = false;
    api.module(moduleId).then(
      (view) => {
        if (cancelled) return;
        setModuleView(view);
        setPackageId(view.module.package); // e.g. after jumping to a file in another package
      },
      (e) => !cancelled && setError(String(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [moduleId, mapVersion]);

  // Pick up edits: re-scan when the tab regains focus and files changed.
  useEffect(() => {
    const onFocus = () =>
      api.reindex().then((r) => {
        if (!r.reindexed) return;
        load();
        setMapVersion((v) => v + 1);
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

  const openPackage = useCallback((id: string) => {
    setModuleId(null);
    setPackageId(id);
    setSelected(null);
  }, []);

  const openModule = useCallback((id: string) => {
    setModuleId(id);
    setSelected(null);
  }, []);

  const goToOverview = () => {
    setSelected(packageId);
    setModuleId(null);
    setPackageId(null);
    api.overview().then(setOverview, () => undefined); // shows the coverage of packages opened since
  };

  const goToPackage = () => {
    setSelected(moduleId);
    setModuleId(null);
  };

  /** Navigate to any code id: a file opens its package, a symbol opens its file. */
  const pick = useCallback(async (id: string) => {
    try {
      const d = await api.symbol(id);
      if (d.package) setPackageId(d.package);
      setModuleId(d.kind === "module" ? null : d.file);
      setSelected(d.id);
      setTab("detail");
    } catch {
      /* not a known symbol: ignore */
    }
  }, []);

  const level: MapLevel | null = useMemo(() => {
    if (moduleId) return moduleView ? { kind: "module", data: moduleView } : null;
    if (packageId) return packageView ? { kind: "package", data: packageView } : null;
    return overview ? { kind: "overview", data: overview } : null;
  }, [overview, packageId, packageView, moduleId, moduleView]);

  const selectedPackage = useMemo(() => {
    if (!selected || moduleId) return null;
    const id = selected.startsWith("pkg:") ? selected.slice(4) : packageId ? null : selected;
    return id === null ? null : (overview?.nodes.find((p) => p.id === id) ?? null);
  }, [overview, packageId, moduleId, selected]);

  const selectedFile = useMemo(
    () => (packageId && !moduleId && selected ? (packageView?.nodes.find((n) => n.id === selected) ?? null) : null),
    [packageId, packageView, moduleId, selected],
  );

  const packageLabel = overview?.nodes.find((p) => p.id === packageId)?.label ?? packageId;
  const s = status?.summary;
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
          <button className={packageId ? "link" : "current"} onClick={goToOverview}>
            全部包
          </button>
          {packageId && (
            <>
              <span className="muted">/</span>
              <button className={moduleId ? "link" : "current"} onClick={goToPackage}>
                {packageLabel}
              </button>
            </>
          )}
          {moduleId && (
            <>
              <span className="muted">/</span>
              <span className="current">{moduleId}</span>
            </>
          )}
        </nav>
        <div className="search">
          <input placeholder="搜索类、函数、文件…" value={query} onChange={(e) => setQuery(e.target.value)} />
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
                    <span className={`hit-kind k-${h.kind}`}>{h.kind === "module" ? "file" : h.kind}</span>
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
            title="调用边解析率 = 已解析调用点 /（已解析 + 多候选 + 未解析），只统计已经打开过的包。外部库和内置函数的调用不计入。"
          >
            {s.counts.packages} 包 · {s.counts.files} 文件 · 解析率{" "}
            {s.coverage == null ? "—" : `${(s.coverage * 100).toFixed(0)}%`}
          </div>
        )}
      </header>

      <main>
        <div className="map">
          {error && <div className="banner error">{error}</div>}
          {!error && analysing && <div className="banner thinking">正在分析这个包的调用关系（只在第一次打开时计算，不花 token）…</div>}
          <ReactFlowProvider>
            <MapView
              level={level}
              hideTests={hideTests}
              showAmbiguous={showAmbiguous}
              selected={selected}
              onSelect={setSelected}
              onOpen={(kind, id) => (kind === "package" ? openPackage(id) : openModule(id))}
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
            <label className="toggle">
              <input type="checkbox" checked={hideTests} onChange={(e) => setHideTests(e.target.checked)} />
              隐藏测试
            </label>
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
              (selectedPackage ? (
                <PackageSummary pkg={selectedPackage} onOpen={() => openPackage(selectedPackage.id)} />
              ) : selectedFile ? (
                <FileSummary file={selectedFile} onOpen={() => openModule(selectedFile.id)} />
              ) : selected && !selected.startsWith("pkg:") ? (
                <SymbolPanel id={selected} onPick={pick} />
              ) : (
                <div className="detail muted">
                  <p>点击地图上的节点查看详情，双击打开。地图分三层：全部包 → 包里的文件 → 文件里的类和函数。</p>
                  <p>调用关系在第一次打开某个包时才计算，用的是静态分析，不花 token。</p>
                  <p>
                    实线是静态分析确定的边；虚线是按名字匹配的多个候选，可能不准；点线留给 AI 推断的边，会明确标出。
                  </p>
                </div>
              ))}
            {tab === "ask" && status && (
              <AskPanel status={status.agent} focus={selected} onStatus={setAgentStatus} onPick={pick} />
            )}
          </div>
        </aside>
      </main>
    </div>
  );
}

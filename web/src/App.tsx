import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ReactFlowProvider } from "@xyflow/react";
import { api, type AiNoteRow, type AiResult, type ModuleView, type Overview, type PreciseStatus, type SearchHit, type Status } from "./api";
import { isTestModule, MapView } from "./MapView";
import { AskPanel, GroupPanel, ModuleSummary, RuleGist, SelectionPanel, SymbolPanel, TIER_LABEL } from "./Panels";
import { AiBox } from "./Ai";

type Tab = "detail" | "ask";

const LANG_NAME: Record<string, string> = {
  python: "Python",
  typescript: "TypeScript",
  javascript: "JavaScript",
  c: "C",
  cpp: "C++",
};

export function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  const [moduleId, setModuleId] = useState<string | null>(null);
  const [moduleView, setModuleView] = useState<ModuleView | null>(null);
  // one block, or a box selection; the detail panel follows a single selected block
  const [selection, setSelection] = useState<string[]>([]);
  const selected = selection.length === 1 ? selection[0] : null;
  const setSelected = useCallback((id: string | null) => setSelection(id ? [id] : []), []);
  // a question the map put in the Q&A box (n changes on every request, so the same text can come twice)
  const [draft, setDraft] = useState<{ text: string; n: number } | null>(null);
  const [tab, setTab] = useState<Tab>("detail");
  const [hideTests, setHideTests] = useState(true);
  const [showAmbiguous, setShowAmbiguous] = useState(false);
  const [showInferred, setShowInferred] = useState(true);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [error, setError] = useState<string | null>(null);
  // AI notes that landed since the map was loaded: laid over it without a new layout
  const [aiNotes, setAiNotes] = useState<Record<string, AiNoteRow>>({});
  const [aiRev, setAiRev] = useState(0); // the open module gained inferred edges: refetch it
  const [symRev, setSymRev] = useState(0); // some module did: refetch the selected symbol's neighbours
  const landedAt = useRef<Record<string, number>>({});

  const setAgentStatus = useCallback((a: Status["agent"]) => {
    setStatus((st) => (st ? { ...st, agent: a } : st));
  }, []);

  const load = useCallback(() => {
    api.status().then(setStatus, (e) => setError(String(e)));
    const sent = Date.now();
    api.overview().then(
      (ov) => {
        setOverview(ov);
        // the fresh overview carries every AI note that still matches the code, except ones that
        // landed while it was on its way
        setAiNotes((n) => Object.fromEntries(Object.entries(n).filter(([id]) => (landedAt.current[id] ?? 0) > sent)));
      },
      (e) => setError(String(e)),
    );
  }, []);
  useEffect(load, [load]);

  // While the SCIP pass runs, poll; when it finishes, reload the map with the upgraded edges.
  const preciseState = status?.precise?.state;
  const prevPrecise = useRef(preciseState);
  useEffect(() => {
    const was = prevPrecise.current;
    prevPrecise.current = preciseState;
    if ((was === "running" || was === "installing") && preciseState === "done") load();
    if (preciseState !== "running" && preciseState !== "installing") return;
    const t = setInterval(() => api.status().then(setStatus, () => undefined), 2000);
    return () => clearInterval(t);
  }, [preciseState, load]);

  const enablePrecise = useCallback(() => {
    api.enablePrecise().then(
      (p) => setStatus((st) => (st ? { ...st, precise: p } : st)),
      (e) => setError(String(e)),
    );
  }, []);

  useEffect(() => {
    if (!moduleId) {
      setModuleView(null);
      return;
    }
    api.module(moduleId).then(setModuleView, (e) => setError(String(e)));
  }, [moduleId, overview, aiRev]);

  /** An AI explanation is in: show its notes at once; refetch the open module only for new inferred edges. */
  const aiDone = useCallback(
    (r: AiResult, fresh: boolean) => {
      if ((r.indexed_at ?? 0) > (status?.summary.indexed_at ?? Infinity)) {
        load(); // files changed and were re-indexed before sending: the whole map is out of date
        return;
      }
      if (r.notes) {
        const now = Date.now();
        for (const id of Object.keys(r.notes)) landedAt.current[id] = now;
        setAiNotes((n) => ({ ...n, ...r.notes }));
      }
      if (r.kind !== "module" || !(r.edges ?? 0)) return;
      if (fresh) setSymRev((v) => v + 1);
      // the open module was loaded before its edges existed (written just now, or while no panel watched)
      const shown = moduleView?.module.id === moduleId && moduleView?.edges.some((e) => e.tier === "inferred");
      if (r.target === moduleId && (fresh || !shown)) setAiRev((v) => v + 1);
    },
    [moduleId, moduleView, status?.summary.indexed_at, load],
  );
  /** The note the page already has for `id`: landed this session, or carried by the overview. */
  const knownNote = (id: string): AiNoteRow | undefined => {
    if (aiNotes[id]) return aiNotes[id];
    const g = overview?.groups.find((x) => x.id === id);
    if (g?.ai_name) return { id, kind: "group", title: g.ai_name, summary: g.ai_summary ?? "", model: "" };
    const m = overview?.nodes.find((x) => x.id === id);
    if (m?.ai_summary) return { id, kind: "module", title: "", summary: m.ai_summary, model: "" };
    return undefined;
  };
  const aiBox = (id: string) =>
    status?.ai ? (
      <AiBox key={id} id={id} ai={status.ai} agent={status.agent} onAgent={setAgentStatus} onDone={aiDone} known={knownNote(id)} />
    ) : null;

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

  /** "Ask AI" on the map: select those blocks and put a question about them in the Q&A box. */
  const ask = useCallback((ids: string[]) => {
    setSelection(ids);
    setTab("ask");
    setDraft((d) => ({
      text: ids.length > 1 ? "这几个是什么关系？各自负责什么？" : "这是做什么的？",
      n: (d?.n ?? 0) + 1,
    }));
  }, []);

  const selectedModule = useMemo(
    () => (!moduleId && selected ? overview?.nodes.find((n) => n.id === selected) ?? null : null),
    [overview, moduleId, selected],
  );

  const selectedGroup = useMemo(
    () => (!moduleId && selected?.startsWith("pkg:") ? overview?.groups.find((g) => g.id === selected) ?? null : null),
    [overview, moduleId, selected],
  );

  const s = status?.summary;
  // The headline rate follows the map: with tests hidden, test code (pytest fixtures, mocks)
  // doesn't drag the number down. flask is 33% with its tests and 55% without.
  const shown = useMemo(() => {
    if (!overview || !hideTests) return null;
    let res = 0;
    let internal = 0;
    for (const n of overview.nodes) {
      if (isTestModule(n.file)) continue;
      res += n.call_sites.resolved;
      internal += n.call_sites.resolved + n.call_sites.ambiguous + n.call_sites.unresolved;
    }
    return internal ? res / internal : null;
  }, [overview, hideTests]);
  const cov = shown !== null ? shown : s?.coverage;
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
              ...(hideTests && overview
                ? [`这里不含测试代码（和地图一致）；含测试是 ${s.coverage == null ? "—" : `${(s.coverage * 100).toFixed(0)}%`}，下面按语言的数字也含测试。`]
                : []),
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
        {status?.precise && <PreciseChip p={status.precise} onEnable={enablePrecise} />}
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
              showInferred={showInferred}
              selection={selection}
              storeKey={`trigpoint.moved:${status?.root ?? ""}:${moduleId ?? ""}`}
              aiNotes={aiNotes}
              onSelect={setSelection}
              onAsk={ask}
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
            <label className="toggle">
              <input type="checkbox" checked={showInferred} onChange={(e) => setShowInferred(e.target.checked)} />
              显示 AI 推断边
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
              (selection.length > 1 ? (
                <SelectionPanel ids={selection} onPick={setSelected} onAsk={() => ask(selection)} />
              ) : selectedGroup && overview ? (
                <GroupPanel group={selectedGroup} overview={overview} onPick={pick} ai={aiBox(selectedGroup.id)} />
              ) : selectedModule ? (
                <ModuleSummary
                  mod={selectedModule}
                  ai={aiBox(selectedModule.id)}
                  onOpen={() => { setModuleId(selectedModule.id); setSelected(null); }}
                />
              ) : selected ? (
                <SymbolPanel id={selected} onPick={pick} ai={aiBox(selected)} rev={aiRev + symRev} />
              ) : moduleId ? (
                <div className="detail">
                  <div className="kind">模块</div>
                  <h3>{moduleId}</h3>
                  {moduleView && moduleView.module.id === moduleId && <RuleGist doc={moduleView.module.doc} />}
                  {aiBox(moduleId)}
                  <p className="muted small">点击类或函数看详情；紫色点线是 AI 推断的边，点开节点能看到它依据的代码行。</p>
                </div>
              ) : (
                <div className="detail muted">
                  <p>点击地图上的模块或目录查看详情，双击模块放大进入。AI 摘要只在你选中或点开时才生成，地图本身不等它。</p>
                  <p>
                    实线是静态分析确定的边；虚线是按名字匹配的多个候选，可能不准；紫色点线是 AI 推断的边，点开节点能看到它依据的代码行。
                  </p>
                </div>
              ))}
            {tab === "ask" && status && (
              <AskPanel
                status={status.agent}
                focus={selection}
                draft={draft}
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

const INDEXER_NOTE =
  "精确解析用 scip-typescript（TypeScript 编译器）、scip-python（pyright）和 scip-clang（Clang）" +
  "在本机后台分析 TS/JS、Python 和 C/C++，把只能按名字猜的多候选边升级成已解析。代码不会离开你的电脑。";

function PreciseChip({ p, onEnable }: { p: PreciseStatus; onEnable: () => void }) {
  if (p.state === "installing" || p.state === "running") {
    return (
      <span className="precise busy" title={INDEXER_NOTE}>
        <i className="spinner" />
        {p.detail || "精确解析中"}
      </span>
    );
  }
  if (p.state === "error") {
    return (
      <button className="precise err" title={`${p.detail}\n\n点击重试`} onClick={onEnable}>
        精确解析失败
      </button>
    );
  }
  if (p.state === "done" && p.result) {
    const r = p.result;
    const errs = Object.entries(r.errors ?? {});
    const lines = [
      `已用 ${r.indexers.join("、") || "SCIP"} 精确解析（${r.seconds}s）`,
      `${r.upgraded} 个调用点升级为已解析，${r.to_external} 个确认是外部调用`,
      ...(r.clang
        ? [
            `scip-clang 分析了 ${r.clang.units} 个编译单元` +
              (r.clang.compdb === "cmake" ? "（compile_commands.json 由 CMake 配置生成）" : "") +
              (r.clang.failed_units ? `，${r.clang.failed_units} 个失败` : ""),
          ]
        : []),
      ...errs.map(([k, v]) => `${k} 出错：${v}`),
      "",
      INDEXER_NOTE,
    ];
    if (errs.length) {
      return (
        <button className="precise ok warn" title={`${lines.join("\n")}\n\n点击重试`} onClick={onEnable}>
          已精确解析（部分）
        </button>
      );
    }
    return (
      <span className="precise ok" title={lines.join("\n")}>
        已精确解析
      </span>
    );
  }
  if (p.enabled) return null; // about to start
  return (
    <button
      className="precise off"
      onClick={onEnable}
      title={
        INDEXER_NOTE +
        `\n\n首次开启会按仓库用到的语言下载索引器：TS/JS 和 Python 约 80 MB${p.installed ? "（已安装）" : ""}，` +
        "电脑上没有 Node.js 22.23 以上时还会下载便携版 Node（和问答共用）；C/C++ 的 scip-clang 约 150 MB，" +
        "需要 compile_commands.json：仓库里没有时，CMake 项目会自动运行一次 CMake 配置来生成。这会执行项目的 CMake 脚本" +
        "（包括 try_compile 之类的检查，但不构建目标），" +
        "不想要可以设环境变量 TRIGPOINT_CMAKE=0。之后每次启动自动运行。"
      }
    >
      开启精确解析
    </button>
  );
}

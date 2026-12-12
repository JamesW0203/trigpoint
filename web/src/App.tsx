import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ReactFlowProvider } from "@xyflow/react";
import {
  api,
  type AiNoteRow,
  type AiResult,
  type Overview,
  type PreciseStatus,
  type PullRequestInfo,
  type SearchHit,
  type Status,
  type WorkspaceInfo,
} from "./api";
import { dropDrafts } from "./CodeEditor";
import { isTestModule, MapView } from "./MapView";
import type { MapRequest } from "./mapNavigation";
import { FilePanel, GroupPanel, ModuleSummary, SelectionPanel, SymbolPanel, tierLabel } from "./Panels";
import { AiBox } from "./Ai";
import { setLang, t, useLang, type Lang } from "./i18n";
import { Explorer } from "./Explorer";
import { AskPanel } from "./Chat";
import { Dock, usePinned, type WidthRange } from "./Dock";
import { Sidebar } from "./Icons";
import { linkTarget, mapIdsForPath, pathForMapId } from "./changes";

/** What the map is compared against: a branch, or a pull request's base. */
interface Compare {
  base: string;
  label: string;
  /** set when comparing a pull request: switching to another branch ends it */
  pr?: number;
}

// the two panels together never take more than 75% of the window, so the map always keeps a quarter
const FILES_WIDTH: WidthRange = { initial: 264, min: 180, share: 0.3 };
const SIDE_WIDTH: WidthRange = { initial: 420, min: 320, share: 0.45 };
const detail = (e: unknown) => String(e).replace(/^Error: \d+ /, "");

type Tab = "detail" | "ask";

const LANG_NAME: Record<string, string> = {
  python: "Python",
  typescript: "TypeScript",
  javascript: "JavaScript",
  c: "C",
  cpp: "C++",
};

export function App() {
  const lang = useLang();
  const langSynced = useRef(false);
  const [status, setStatus] = useState<Status | null>(null);
  const [overview, setOverview] = useState<Overview | null>(null);
  // a request to fly the map to a block (from search, a link in an answer, or a panel)
  const [flyTo, setFlyTo] = useState<MapRequest | null>(null);
  const fly = useCallback((id: string) => setFlyTo({ ids: [id] }), []);
  // one block, or a box selection; the detail panel follows a single selected block
  const [selection, setSelection] = useState<string[]>([]);
  const selected = selection.length === 1 ? selection[0] : null;
  const setSelected = useCallback((id: string | null) => setSelection(id ? [id] : []), []);
  // a question the map put in the Q&A box, until the box has taken it
  const [draft, setDraft] = useState<string | null>(null);
  const [asked, setAsked] = useState(0); // the map asked a question: a tucked right panel slides out for it
  const [leftPinned, setLeftPinned] = usePinned("files");
  const [rightPinned, setRightPinned] = usePinned("side");
  const [tab, setTab] = useState<Tab>("detail");
  const [hideTests, setHideTests] = useState(true);
  const [showAmbiguous, setShowAmbiguous] = useState(false);
  const [showInferred, setShowInferred] = useState(true);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [error, setError] = useState<string | null>(null);
  // AI notes that landed since the map was loaded: laid over it without a new layout
  const [aiNotes, setAiNotes] = useState<Record<string, AiNoteRow>>({});
  const [symRev, setSymRev] = useState(0); // some module or edit did: refetch the selected symbol
  const landedAt = useRef<Record<string, number>>({});
  // the explorer: the repository's files and branch, what the map is compared against, and a file
  // opened in the tree that has no block on the map (README, config…)
  const [workspace, setWorkspace] = useState<WorkspaceInfo | null>(null);
  const [compare, setCompare] = useState<Compare | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [treeOnly, setTreeOnly] = useState<{ path: string; dir: boolean } | null>(null);

  const setAgentStatus = useCallback((a: Status["agent"]) => {
    setStatus((st) => (st ? { ...st, agent: a } : st));
  }, []);

  // Each checkout (a branch or a PR's branch, switched here or in a terminal) is a different map:
  // the viewport and zoom level of the last one point at a layout that is gone, so the map that
  // arrives for a new checkout starts over at the top level, fitted to the window.
  const checkouts = useRef(0);
  const lastHead = useRef<string | null>(null);
  const [mapCheckout, setMapCheckout] = useState(0); // the checkout of the map on screen
  /** Show the workspace; true when it is another checkout than the one before. */
  const showWorkspace = useCallback((ws: WorkspaceInfo): boolean => {
    const head = ws.branch ?? ws.commit;
    const moved = lastHead.current !== null && head !== lastHead.current;
    if (moved) {
      checkouts.current++;
      // what was selected, or flown to, belongs to the other code
      setSelection([]);
      setTreeOnly(null);
      setFlyTo(null);
      dropDrafts(); // unsaved edits too: saving one now would write it onto the other branch
    }
    lastHead.current = head;
    setWorkspace(ws);
    return moved;
  }, []);

  const base = compare?.base;
  const loadSeq = useRef(0); // only the latest map request may land (a comparison can start and stop meanwhile)
  const load = useCallback(() => {
    api.status().then((st) => {
      // once, when the page opens: the server's setting (the command line may have changed it);
      // after that the page's own switch decides, so a reload in flight cannot undo a switch
      if (!langSynced.current) setLang(st.lang);
      langSynced.current = true;
      setStatus(st);
    }, (e) => setError(String(e)));
    const sent = Date.now();
    const seq = ++loadSeq.current;
    const checkout = checkouts.current;
    api.overview(base).then(
      (ov) => {
        if (seq !== loadSeq.current) return;
        setOverview(ov);
        setMapCheckout(checkout);
        // the fresh overview carries every AI note that still matches the code, except ones that
        // landed while it was on its way
        setAiNotes((n) => Object.fromEntries(Object.entries(n).filter(([id]) => (landedAt.current[id] ?? 0) > sent)));
      },
      (e) => {
        if (seq !== loadSeq.current) return;
        if (!base) return setError(String(e));
        setError(t(`没法和 ${base} 对比：`, `Cannot compare with ${base}: `) + detail(e));
        setCompare(null); // back to the plain map
      },
    );
  }, [base]);
  useEffect(load, [load]);
  const loadWorkspace = useCallback(() => {
    api.workspace().then((ws) => void showWorkspace(ws), (e) => setError(String(e)));
  }, [showWorkspace]);
  useEffect(loadWorkspace, [loadWorkspace]);

  // While the SCIP pass runs, poll; when it finishes, reload the map with the upgraded edges.
  const preciseState = status?.precise?.state;
  const prevPrecise = useRef(preciseState);
  useEffect(() => {
    const was = prevPrecise.current;
    prevPrecise.current = preciseState;
    if ((was === "running" || was === "installing") && preciseState === "done") load();
    if (preciseState !== "running" && preciseState !== "installing") return;
    const timer = setInterval(() => api.status().then(setStatus, () => undefined), 2000);
    return () => clearInterval(timer);
  }, [preciseState, load]);

  const enablePrecise = useCallback(() => {
    api.enablePrecise().then(
      (p) => setStatus((st) => (st ? { ...st, precise: p } : st)),
      (e) => setError(String(e)),
    );
  }, []);

  /** An AI explanation is in: show its notes at once; reload the map only for new inferred edges. */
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
      // a cached result whose edges the map already has needs nothing; otherwise the edges were
      // written after the map loaded (just now, or while nothing watched): reload, the geometry stays
      // (a file without classes or functions has one block, its top-level code)
      const inModule = new Set([`${r.target}#<top>`, ...(overview?.symbols.filter((x) => x.module === r.target).map((x) => x.id) ?? [])]);
      const shown =
        overview?.edges.some((e) => (e.source === r.target || e.target === r.target) && (e.calls.inferred ?? 0) > 0) ||
        overview?.symbol_edges.some((e) => (inModule.has(e.source) || inModule.has(e.target)) && (e.tiers.inferred ?? 0) > 0);
      if (!fresh && shown) return;
      setSymRev((v) => v + 1);
      load();
    },
    [status?.summary.indexed_at, load, overview],
  );
  /** Code was edited on the map and saved: the map and the selected symbol's code are out of date. */
  const edited = useCallback(() => {
    setSymRev((v) => v + 1);
    load();
  }, [load]);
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

  // Pick up edits: re-index when the tab regains focus and files changed. The file tree, the branch
  // (switched in a terminal?) and a comparison can change without any source file changing.
  useEffect(() => {
    const onFocus = async () => {
      // the branch first: a map reloaded for another branch must start over
      const [ws, r] = await Promise.all([
        api.workspace().catch((e) => void setError(String(e))),
        api.reindex().catch(() => undefined),
      ]);
      const moved = ws ? showWorkspace(ws) : false;
      if (moved || r?.reindexed || base) load();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [load, showWorkspace, base]);

  // ---- the explorer ------------------------------------------------------------------------
  /** Switch branch (or check out a PR) in the user's repository; the server re-indexes, then the map reloads. */
  const checkout = useCallback(
    async (message: string, run: () => Promise<{ workspace: WorkspaceInfo }>): Promise<boolean> => {
      setBusy(message);
      setError(null);
      try {
        showWorkspace((await run()).workspace);
        return true;
      } catch (e) {
        setError(detail(e));
        return false;
      } finally {
        setBusy(null);
      }
    },
    [showWorkspace],
  );
  const switchBranch = useCallback(
    async (name: string) => {
      if (!(await checkout(`正在切换到 ${name} 并重建地图…`, () => api.switchBranch(name)))) return;
      if (compare?.pr) setCompare(null); // left the pull request's branch: its comparison no longer applies
      else load();
    },
    [checkout, load, compare],
  );
  const openPullRequest = useCallback(
    async (pr: PullRequestInfo) => {
      let prBase = "";
      const ok = await checkout(`正在检出 PR #${pr.number} 的分支 ${pr.head}…`, async () => {
        const r = await api.openPullRequest(pr.number);
        prBase = r.base;
        return r;
      });
      if (!ok) return;
      if (prBase === base) load(); // same base, new code: the comparison must be computed again
      setCompare({ base: prBase, label: `PR #${pr.number} ${pr.title}`, pr: pr.number });
    },
    [checkout, load, base],
  );
  const stopCompare = useCallback(() => setCompare(null), []);

  /** A file or folder clicked in the tree: select it on the map when it is there. */
  const openPath = useCallback(
    (path: string, dir: boolean) => {
      const ids = overview ? mapIdsForPath(path, dir, overview) : [];
      setTab("detail");
      if (ids.length) {
        setTreeOnly(null);
        setSelection(ids);
        fly(ids[0]);
      } else {
        setSelection([]);
        setTreeOnly({ path, dir });
      }
    },
    [overview, fly],
  );
  // selecting on the map takes over from a file opened in the tree
  useEffect(() => {
    if (selection.length) setTreeOnly(null);
  }, [selection]);
  const selectedPaths = useMemo(() => {
    if (treeOnly) return [treeOnly.path];
    if (!overview) return [];
    return selection.map((id) => pathForMapId(id, overview)?.path).filter((p): p is string => !!p);
  }, [selection, overview, treeOnly]);
  const fileChange = useMemo(() => new Map((overview?.comparison?.files ?? []).map((f) => [f.path, f])), [overview]);

  useEffect(() => {
    if (!query.trim()) {
      setHits([]);
      return;
    }
    const timer = setTimeout(() => api.search(query).then(setHits, () => setHits([])), 150);
    return () => clearTimeout(timer);
  }, [query]);

  /** Navigate to any id: fly the map there and select it. */
  const known = useMemo(
    () => new Set([...(overview?.groups ?? []), ...(overview?.nodes ?? []), ...(overview?.symbols ?? [])].map((x) => x.id)),
    [overview],
  );
  const pick = useCallback(
    (id: string) => {
      // links in answers can name things outside the repo (os.path.join): those lead nowhere
      if (!known.has(id)) return;
      setSelected(id);
      fly(id);
      setTab("detail");
    },
    [setSelected, fly, known],
  );

  /** The steps of the flow card last used: the map numbers them while only its steps are selected. */
  const [flow, setFlow] = useState<string[] | null>(null);
  /** Links in the Q&A: fly and select on the map, and leave the conversation on screen. */
  const chatLinks = useMemo(
    () => ({
      linkTo: (text: string) => (overview ? linkTarget(text, known, overview) : null),
      onPick: (id: string, line?: number) => {
        setSelected(id);
        setFlyTo({ ids: [id], code: true, line });
      },
      onFlow: (ids: string[], at: number | null, line?: number) => {
        const here = [...new Set(ids.filter((id) => known.has(id)))];
        const pickIds = at === null ? here : here.filter((id) => id === ids[at]);
        if (!pickIds.length) return;
        setFlow(ids);
        setSelection(pickIds);
        setFlyTo({ ids: pickIds, code: at !== null, line });
      },
    }),
    [known, overview, setSelected],
  );

  const dropDraft = useCallback(() => setDraft(null), []);
  /** "Ask AI" on the map: select those blocks and put a question about them in the Q&A box. */
  const ask = useCallback((ids: string[]) => {
    setSelection(ids);
    setTab("ask");
    setAsked((n) => n + 1);
    setDraft(ids.length > 1 ? t("这几个是什么关系？各自负责什么？", "How are these related? What does each do?") : t("这是做什么的？", "What does this do?"));
  }, []);

  const selectedModule = useMemo(
    () => (selected ? overview?.nodes.find((n) => n.id === selected) ?? null : null),
    [overview, selected],
  );

  const selectedGroup = useMemo(
    () => (selected?.startsWith("pkg:") ? overview?.groups.find((g) => g.id === selected) ?? null : null),
    [overview, selected],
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
        <PinButton side="left" pinned={leftPinned} onToggle={() => setLeftPinned(!leftPinned)} />
        <div className="brand">
          <svg viewBox="0 0 32 32" width="20" height="20" aria-hidden>
            <path d="M16 3 L29 27 H3 Z" fill="var(--accent)" />
            <circle cx="16" cy="19" r="3" fill="var(--bg)" />
          </svg>
          <strong>Trigpoint</strong>
          {status && <span className="repo">{status.name}</span>}
        </div>
        <div className="spacer" />
        <div className="search">
          <input placeholder={t("搜索类、函数、模块…", "Search classes, functions, modules…")} value={query} onChange={(e) => setQuery(e.target.value)} />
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
              t(
                "调用边解析率 = 已解析调用点 /（已解析 + 多候选 + 未解析）。外部库和内置函数的调用不计入。",
                "Calls resolved = resolved call sites / (resolved + candidates + unresolved). Calls into libraries and built-ins are not counted.",
              ),
              ...(hideTests && overview
                ? [
                    t(
                      `这里不含测试代码（和地图一致）；含测试是 ${pct(s.coverage)}，下面按语言的数字也含测试。`,
                      `Tests are left out here (as on the map); with tests it is ${pct(s.coverage)}, and the numbers per language below include tests.`,
                    ),
                  ]
                : []),
              ...(s.languages ?? []).map((l) =>
                t(
                  `${LANG_NAME[l.lang] ?? l.lang}：${l.modules} 个文件，解析率 ${pct(l.coverage)}`,
                  `${LANG_NAME[l.lang] ?? l.lang}: ${l.modules} files, ${pct(l.coverage)} resolved`,
                ),
              ),
            ].join("\n")}
          >
            {(s.languages ?? []).length > 1
              ? (s.languages ?? []).map((l) => `${LANG_NAME[l.lang] ?? l.lang} ${l.modules}`).join(" · ")
              : t(`${s.counts.module ?? 0} 模块`, `${s.counts.module ?? 0} modules`)}{" "}
            · {t("解析率", "resolved")} {pct(cov)}
          </div>
        )}
        {status?.precise && <PreciseChip p={status.precise} onEnable={enablePrecise} />}
        <LangSwitch lang={lang} onSwitched={load} onFailed={setError} />
        <PinButton side="right" pinned={rightPinned} onToggle={() => setRightPinned(!rightPinned)} />
      </header>

      <main>
        <Dock side="left" name="files" label={t("文件栏", "File sidebar")} range={FILES_WIDTH} pinned={leftPinned}>
          <Explorer
            workspace={workspace}
            comparison={overview?.comparison}
            compareLabel={compare?.label ?? null}
            busy={busy}
            selectedPaths={selectedPaths}
            onOpen={openPath}
            onSwitchBranch={switchBranch}
            onCompare={(b, label) => setCompare({ base: b, label })}
            onOpenPullRequest={openPullRequest}
            onStopCompare={stopCompare}
          />
        </Dock>
        <div className="map">
          {error && (
            <div className="banner error">
              {error}
              <button className="banner-x" title={t("关闭", "Close")} onClick={() => setError(null)}>
                ✕
              </button>
            </div>
          )}
          {busy && <div className="banner">{busy}</div>}
          <ReactFlowProvider key={mapCheckout}>
            <MapView
              overview={overview}
              hideTests={hideTests}
              showAmbiguous={showAmbiguous}
              showInferred={showInferred}
              selection={selection}
              storeKey={`trigpoint.map:${status?.root ?? ""}`}
              aiNotes={aiNotes}
              flyTo={flyTo}
              flow={flow}
              onSelect={setSelection}
              onAsk={ask}
              onEdited={edited}
            />
          </ReactFlowProvider>
          <div className="legend">
            {(["resolved", "ambiguous", "inferred"] as const).map((tier) => (
              <span key={tier} className={`lg lg-${tier}`}>
                <i />
                {tierLabel(tier)}
              </span>
            ))}
            <label className="toggle">
              <input type="checkbox" checked={showAmbiguous} onChange={(e) => setShowAmbiguous(e.target.checked)} />
              {t("显示多候选边", "Candidate edges")}
            </label>
            <label className="toggle">
              <input type="checkbox" checked={showInferred} onChange={(e) => setShowInferred(e.target.checked)} />
              {t("显示 AI 推断边", "AI-inferred edges")}
            </label>
            <label className="toggle">
              <input type="checkbox" checked={hideTests} onChange={(e) => setHideTests(e.target.checked)} />
              {t("隐藏测试", "Hide tests")}
            </label>
          </div>
        </div>

        <Dock side="right" name="side" label={t("详情和问答栏", "Details and Ask sidebar")} range={SIDE_WIDTH} pinned={rightPinned} reveal={asked}>
          <aside>
            <div className="tabs">
              <button className={tab === "detail" ? "on" : ""} onClick={() => setTab("detail")}>
                {t("详情", "Details")}
              </button>
              <button className={tab === "ask" ? "on" : ""} onClick={() => setTab("ask")}>
                {t("问答", "Ask")}
              </button>
            </div>
            <div className="tab-body">
              {tab === "detail" &&
                (selection.length > 1 ? (
                  <SelectionPanel ids={selection} onPick={pick} onAsk={() => ask(selection)} />
                ) : selectedGroup && overview ? (
                  <GroupPanel group={selectedGroup} overview={overview} onPick={pick} ai={aiBox(selectedGroup.id)} />
                ) : selectedModule?.deleted ? (
                  <FilePanel path={selectedModule.file} change={fileChange.get(selectedModule.file)} comparison={overview?.comparison} />
                ) : selectedModule ? (
                  <ModuleSummary
                    mod={selectedModule}
                    ai={aiBox(selectedModule.id)}
                    onOpen={() => fly(selectedModule.id)}
                    change={fileChange.get(selectedModule.file)}
                    base={overview?.comparison?.base}
                  />
                ) : selected ? (
                  <SymbolPanel id={selected} onPick={pick} ai={aiBox(selected)} rev={symRev} />
                ) : treeOnly && !treeOnly.dir ? (
                  <FilePanel path={treeOnly.path} change={fileChange.get(treeOnly.path)} comparison={overview?.comparison} />
                ) : treeOnly ? (
                  <div className="detail muted">
                    <p>
                      <span className="mono">{treeOnly.path}</span>
                      {t(
                        " 里没有地图能显示的源码（Python、TS/JS、C/C++），所以地图上没有它。",
                        " holds no source the map can show (Python, TS/JS, C/C++), so it is not on the map.",
                      )}
                    </p>
                  </div>
                ) : (
                  <div className="detail muted">
                    <p>
                      {t(
                        "这是一张固定的地图：双指缩放（或 ⌘/Ctrl + 滚轮），过左上角比例尺的刻度时整张图一起换层级，从目录到文件、到类和函数、再到代码；块的位置和形状不变，只换里面的细节。块的大小按代码行数。勾上“固定层级”，缩放就只改比例、不换层级。",
                        "This is one fixed map: pinch (or ⌘/Ctrl + wheel) to zoom, and when the zoom passes a mark on the scale at the top left the whole map changes level, from folders to files, to classes and functions, to code. Blocks keep their place and shape; only the detail inside changes. A block's size follows its lines of code. Tick “Lock level” to zoom without changing level.",
                      )}
                    </p>
                    <p>
                      {t(
                        "点击块查看详情，双击进入下一级。块里放不下的内容，选中这个块后可以在块里滚动。AI 摘要只在你选中时才生成，地图本身不等它。",
                        "Click a block for details, double-click to go a level deeper. What does not fit in a block scrolls inside it once you select the block. AI summaries are written only for what you select; the map never waits for them.",
                      )}
                    </p>
                    <p>
                      {t(
                        "实线是静态分析确定的边；虚线是按名字匹配的多个候选，可能不准；紫色点线是 AI 推断的边，点开节点能看到它依据的代码行。",
                        "Solid lines are edges static analysis proved; dashed lines are candidates matched by name and may be wrong; dotted purple lines are inferred by AI, and opening a node shows the lines of code they rest on.",
                      )}
                    </p>
                  </div>
                ))}
              {/* always there, only hidden: the conversation outlives a look at the details */}
              {status && (
                <AskPanel
                  hidden={tab !== "ask"}
                  status={status.agent}
                  focus={selection}
                  draft={draft}
                  onDraftUsed={dropDraft}
                  onStatus={setAgentStatus}
                  links={chatLinks}
                />
              )}
            </div>
          </aside>
        </Dock>
      </main>
    </div>
  );
}

/** Pin a sidebar open, or tuck it away to slide out when the mouse reaches its edge. */
function PinButton({ side, pinned, onToggle }: { side: "left" | "right"; pinned: boolean; onToggle: () => void }) {
  const what = side === "left" ? t("文件栏", "File sidebar") : t("详情和问答栏", "Details and Ask sidebar");
  return (
    <button
      className={`pin-btn ${pinned ? "on" : ""}`}
      aria-pressed={pinned}
      title={
        pinned
          ? t(`收起${what}：鼠标移到窗口${side === "left" ? "左" : "右"}边时滑出，移开收回`, `Tuck the ${what.toLowerCase()} away: it slides out when the mouse reaches the ${side} edge, and back when it leaves`)
          : t(`固定${what}`, `Pin the ${what.toLowerCase()} open`)
      }
      onClick={onToggle}
    >
      <Sidebar side={side} on={pinned} />
    </button>
  );
}

const pct = (x: number | null | undefined) => (x == null ? "—" : `${(x * 100).toFixed(0)}%`);

/** 中 / EN: one setting for the page, the server's messages, the command line and AI summaries. */
function LangSwitch({ lang, onSwitched, onFailed }: { lang: Lang; onSwitched: () => void; onFailed: (e: string) => void }) {
  const other: Lang = lang === "en" ? "zh" : "en";
  return (
    <button
      className="lang-switch"
      title={t("Switch to English (page, messages, command line and AI summaries)", "切换到中文（页面、提示、命令行和 AI 摘要）")}
      onClick={() => {
        setLang(other);
        // show the language that took effect (TRIGPOINT_LANG on the server wins over the switch)
        // and reload: the server's messages and AI notes follow it
        api.setLang(other).then(
          (r) => {
            setLang(r.lang);
            if (r.lang !== other)
              onFailed(t("服务器设置了 TRIGPOINT_LANG，以它为准", "The server sets TRIGPOINT_LANG, which wins over this switch"));
            onSwitched();
          },
          (e) => {
            setLang(lang); // the server did not switch: neither does the page
            onFailed(String(e));
          },
        );
      }}
    >
      <span className={lang === "zh" ? "on" : ""}>中</span>
      <span className={lang === "en" ? "on" : ""}>EN</span>
    </button>
  );
}

const indexerNote = () =>
  t(
    "精确解析用 scip-typescript（TypeScript 编译器）、scip-python（pyright）和 scip-clang（Clang）" +
      "在本机后台分析 TS/JS、Python 和 C/C++，把只能按名字猜的多候选边升级成已解析。代码不会离开你的电脑。",
    "Precise analysis runs scip-typescript (the TypeScript compiler), scip-python (pyright) and scip-clang (Clang) " +
      "in the background on this computer over TS/JS, Python and C/C++, turning candidate edges matched by name into resolved ones. Your code never leaves your computer.",
  );

function PreciseChip({ p, onEnable }: { p: PreciseStatus; onEnable: () => void }) {
  if (p.state === "installing" || p.state === "running") {
    return (
      <span className="precise busy" title={indexerNote()}>
        <i className="spinner" />
        {p.detail || t("精确解析中", "Precise analysis…")}
      </span>
    );
  }
  if (p.state === "error") {
    return (
      <button className="precise err" title={`${p.detail}\n\n${t("点击重试", "Click to retry")}`} onClick={onEnable}>
        {t("精确解析失败", "Precise analysis failed")}
      </button>
    );
  }
  if (p.state === "done" && p.result) {
    const r = p.result;
    const errs = Object.entries(r.errors ?? {});
    const lines = [
      t(`已用 ${r.indexers.join("、") || "SCIP"} 精确解析（${r.seconds}s）`, `Analysed with ${r.indexers.join(", ") || "SCIP"} (${r.seconds}s)`),
      t(`${r.upgraded} 个调用点升级为已解析，${r.to_external} 个确认是外部调用`, `${r.upgraded} call sites now resolved, ${r.to_external} confirmed external`),
      ...(r.clang
        ? [
            t(`scip-clang 分析了 ${r.clang.units} 个编译单元`, `scip-clang analysed ${r.clang.units} compilation units`) +
              (r.clang.compdb === "cmake" ? t("（compile_commands.json 由 CMake 配置生成）", " (compile_commands.json made by CMake configure)") : "") +
              (r.clang.failed_units ? t(`，${r.clang.failed_units} 个失败`, `, ${r.clang.failed_units} failed`) : ""),
          ]
        : []),
      ...errs.map(([k, v]) => t(`${k} 出错：${v}`, `${k} failed: ${v}`)),
      "",
      indexerNote(),
    ];
    if (errs.length) {
      return (
        <button className="precise ok warn" title={`${lines.join("\n")}\n\n${t("点击重试", "Click to retry")}`} onClick={onEnable}>
          {t("已精确解析（部分）", "Precise (partly)")}
        </button>
      );
    }
    return (
      <span className="precise ok" title={lines.join("\n")}>
        {t("已精确解析", "Precise")}
      </span>
    );
  }
  if (p.enabled) return null; // about to start
  return (
    <button
      className="precise off"
      onClick={onEnable}
      title={
        indexerNote() +
        "\n\n" +
        t(
          `首次开启会按仓库用到的语言下载索引器：TS/JS 和 Python 约 80 MB${p.installed ? "（已安装）" : ""}，` +
            "电脑上没有 Node.js 22.23 以上时还会下载便携版 Node（和问答共用）；C/C++ 的 scip-clang 约 150 MB，" +
            "需要 compile_commands.json：仓库里没有时，CMake 项目会自动运行一次 CMake 配置来生成。这会执行项目的 CMake 脚本" +
            "（包括 try_compile 之类的检查，但不构建目标），" +
            "不想要可以设环境变量 TRIGPOINT_CMAKE=0。之后每次启动自动运行。",
          `The first time, it downloads the indexers for the repository's languages: about 80 MB for TS/JS and Python${p.installed ? " (installed)" : ""}, ` +
            "plus a portable Node when this computer has no Node.js 22.23 or later (shared with Q&A); scip-clang for C/C++ is about 150 MB " +
            "and needs compile_commands.json: without one, a CMake project runs CMake configure once to make it. That runs the project's CMake scripts " +
            "(checks such as try_compile, but builds nothing); set TRIGPOINT_CMAKE=0 to prevent it. After that it runs at every start.",
        )
      }
    >
      {t("开启精确解析", "Precise analysis")}
    </button>
  );
}

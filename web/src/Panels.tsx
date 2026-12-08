import { Fragment, type ReactNode, useEffect, useRef, useState } from "react";
import { Evidence } from "./Ai";
import {
  api,
  type AgentEvent,
  type AgentStatus,
  type FileChangeInfo,
  type FileText,
  type Group,
  type ModuleNode,
  type Neighbor,
  type Overview,
  type SymbolDetail,
  type Tier,
} from "./api";
import { CHANGE_LABEL } from "./changes";

export const TIER_LABEL: Record<Tier, string> = { resolved: "已解析", ambiguous: "多候选", inferred: "AI 推断" };

function TierBadge({ tier }: { tier: Tier }) {
  return <span className={`tier tier-${tier}`}>{TIER_LABEL[tier]}</span>;
}

/* ------------------------------------------------------------------------- */
/* details                                                                    */
/* ------------------------------------------------------------------------- */

function NeighborList({ title, items, onPick }: { title: string; items: Neighbor[]; onPick: (id: string) => void }) {
  if (!items.length) return null;
  return (
    <section>
      <h4>
        {title} <span className="muted">{items.length}</span>
      </h4>
      <ul className="nbrs">
        {items.map((n) => (
          <li key={`${n.id}:${n.tier}:${n.kind}`}>
            <button className="link" onClick={() => onPick(n.id)} title={n.id}>
              {n.id}
            </button>
            <span className="nbr-meta">
              {n.kind !== "calls" && <span className="muted">{n.kind === "inherits" ? "继承" : n.kind === "imports" ? "导入" : n.kind}</span>}
              {n.n > 1 && <span className="muted">×{n.n}</span>}
              <TierBadge tier={n.tier} />
            </span>
            {n.evidence && n.evidence.length > 0 && <Evidence items={n.evidence} onPick={onPick} />}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** What the rules say about a module when it has no docstring: its largest top-level definitions. */
export function RuleGist({ doc, main }: { doc: string; main?: string[] }) {
  if (doc) return <p>{doc}</p>;
  if (main && main.length) return <p className="muted">主要定义：{main.join("、")}</p>;
  return null;
}

/** What the comparison did to a file, in one line. */
function ChangeNote({ change, base }: { change: FileChangeInfo; base: string }) {
  const counts = change.status === "deleted" ? `${change.deleted} 行` : `+${change.added} −${change.deleted} 行`;
  return (
    <p className={`change-note chg-text-${change.status}`}>
      和 {base} 相比：{change.old_path ? `重命名自 ${change.old_path}，` : ""}
      {CHANGE_LABEL[change.status]}（{counts}）
    </p>
  );
}

const MAX_FILE_LINES = 3000;

/** A file of the tree that isn't a block on the map (README, config…), or one the comparison
 * deleted (shown as it was in the base). */
export function FilePanel({ path, change, base }: { path: string; change?: FileChangeInfo; base?: string }) {
  const [file, setFile] = useState<FileText | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const ref = change?.status === "deleted" ? base : undefined;
  useEffect(() => {
    let live = true;
    setFile(null);
    setErr(null);
    api.file(path, ref).then(
      (f) => live && setFile(f),
      (e) => live && setErr(String(e)),
    );
    return () => {
      live = false;
    };
  }, [path, ref]);
  const lines = file?.text?.split("\n") ?? [];
  return (
    <div className="detail">
      <div className="kind">文件</div>
      <h3>{path.split("/").pop()}</h3>
      <div className="muted mono">{path}</div>
      {change && base && <ChangeNote change={change} base={base} />}
      {ref && <p className="muted small">下面是它在 {ref} 里的内容。</p>}
      {err && <p className="error">{err}</p>}
      {!err && !file && <p className="muted">加载中…</p>}
      {file && file.text === null && <p className="muted">{file.reason}</p>}
      {file?.text != null && (
        <pre className="code">
          {lines.slice(0, MAX_FILE_LINES).map((l, i) => (
            <Fragment key={i}>
              <span className="ln">{i + 1}</span>
              {l}
              {"\n"}
            </Fragment>
          ))}
          {lines.length > MAX_FILE_LINES && <span className="muted">… 还有 {lines.length - MAX_FILE_LINES} 行没显示</span>}
        </pre>
      )}
    </div>
  );
}

export function ModuleSummary({ mod, onOpen, ai, change, base }: {
  mod: ModuleNode;
  onOpen: () => void;
  ai: ReactNode;
  /** when comparing and this file changed */
  change?: FileChangeInfo;
  base?: string;
}) {
  const cs = mod.call_sites;
  return (
    <div className="detail">
      <div className="kind">模块</div>
      <h3>{mod.id}</h3>
      <div className="muted mono">{mod.file}</div>
      {change && base && <ChangeNote change={change} base={base} />}
      <RuleGist doc={mod.doc} main={mod.main} />
      {ai}
      {mod.parse_error && <p className="error">解析失败：{mod.parse_error}</p>}
      <dl className="facts">
        <dt>规模</dt>
        <dd>
          {mod.loc} 行 · {mod.classes} 个类 · {mod.functions} 个函数/方法
        </dd>
        <dt>调用点</dt>
        <dd>
          已解析 {cs.resolved} · 多候选 {cs.ambiguous} · 未解析 {cs.unresolved}
          <span className="muted"> · 外部 {cs.external}</span>
          {(mod.ai_picked ?? 0) > 0 && <span className="inferred-word"> · AI 选定 {mod.ai_picked}</span>}
        </dd>
        <dt>解析率</dt>
        <dd>{mod.coverage === null ? "—" : `${(mod.coverage * 100).toFixed(0)}%`}</dd>
      </dl>
      <button className="primary" onClick={onOpen}>
        在地图上放大到这个文件 →
      </button>
      <p className="muted small">在地图上双击它，会放大到下一级，看到它的类和函数。</p>
    </div>
  );
}

export function SymbolPanel({ id, onPick, ai, rev }: { id: string; onPick: (id: string) => void; ai: ReactNode; rev: number }) {
  const [d, setD] = useState<SymbolDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true; // a slower answer for a symbol clicked earlier must not land
    setErr(null);
    api.symbol(id).then(
      (x) => live && setD(x),
      (e) => live && setErr(String(e)),
    );
    return () => {
      live = false;
    };
  }, [id, rev]); // rev: new AI edges landed
  if (err) return <div className="detail error">{err}</div>;
  if (!d || d.id !== id) return <div className="detail muted">加载中…</div>;
  const kindLabel = { module: "模块", class: "类", object: "对象", function: "函数", method: "方法" }[d.kind] ?? d.kind;
  return (
    <div className="detail">
      <div className="kind">{kindLabel}</div>
      <h3>{d.id}</h3>
      <div className="muted mono">
        {d.file}:{d.line}
      </div>
      {d.signature && <pre className="sig">{d.signature}</pre>}
      {d.doc && <p>{d.doc}</p>}
      {ai}
      <NeighborList title="被谁调用 / 引用" items={d.callers.filter((c) => c.kind !== "contains")} onPick={onPick} />
      <NeighborList title="调用了谁" items={d.callees.filter((c) => c.kind !== "contains")} onPick={onPick} />
      {d.kind !== "module" && (
        <section>
          <h4>源码</h4>
          <pre className="code">
            {d.code.split("\n").map((l, i) => (
              <Fragment key={i}>
                <span className="ln">{d.line + i}</span>
                {l}
                {"\n"}
              </Fragment>
            ))}
          </pre>
        </section>
      )}
    </div>
  );
}

/** A directory: what the rules can tell at once (size, languages, biggest files), and its AI nickname. */
export function GroupPanel({ group, overview, onPick, ai }: { group: Group; overview: Overview; onPick: (id: string) => void; ai: ReactNode }) {
  const below = new Set([group.id]);
  for (let grew = true; grew; ) {
    grew = false;
    for (const g of overview.groups) {
      if (g.parent && below.has(g.parent) && !below.has(g.id)) {
        below.add(g.id);
        grew = true;
      }
    }
  }
  const mods = overview.nodes.filter((n) => n.group && below.has(n.group));
  const direct = mods.filter((n) => n.group === group.id);
  const subdirs = overview.groups.filter((g) => g.parent === group.id);
  const loc = mods.reduce((a, n) => a + n.loc, 0);
  const langs = [...new Set(mods.map((n) => n.lang))];
  const biggest = [...mods].sort((a, b) => b.loc - a.loc).slice(0, 6);
  return (
    <div className="detail">
      <div className="kind">目录</div>
      <h3>{group.full}</h3>
      {ai}
      <dl className="facts">
        <dt>规模</dt>
        <dd>
          {mods.length} 个文件（直接在这里的 {direct.length} 个）· {subdirs.length} 个子目录 · {loc} 行
        </dd>
        <dt>语言</dt>
        <dd>{langs.join("、") || "—"}</dd>
      </dl>
      {subdirs.length > 0 && (
        <section>
          <h4>子目录</h4>
          <ul className="nbrs">
            {subdirs.map((g) => (
              <li key={g.id}>
                <span className="mono">{g.full}</span>
                {g.ai_name && <span className="grp-ai small">{g.ai_name}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h4>最大的文件</h4>
        <ul className="nbrs">
          {biggest.map((n) => (
            <li key={n.id}>
              <button className="link" onClick={() => onPick(n.id)} title={n.doc || n.main.join("、")}>
                {n.file}
              </button>
              <span className="muted">{n.loc} 行</span>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

/* ------------------------------------------------------------------------- */
/* agent                                                                      */
/* ------------------------------------------------------------------------- */

type Segment =
  | { kind: "tool"; name: string; input: Record<string, unknown> }
  | { kind: "text"; text: string }
  | { kind: "status"; text: string }
  | { kind: "error"; text: string };

interface Turn {
  question: string;
  focus: string[];
  segments: Segment[];
  running: boolean;
}

const TOOL_LABEL: Record<string, string> = {
  tp_search_symbols: "搜索符号",
  tp_get_symbol: "读取符号源码",
  tp_read_file: "读取文件片段",
  tp_grep: "搜索代码",
  tp_module_dependencies: "查看模块依赖",
};

function toolSummary(name: string, v: Record<string, unknown>) {
  const arg = (v.qualname ?? v.query ?? v.module ?? v.path ?? v.pattern ?? "") as string;
  const range = name === "tp_read_file" ? ` ${v.start_line ?? 1}-${v.end_line ?? ""}` : "";
  return `${TOOL_LABEL[name] ?? name} ${arg}${range}`;
}

function applyEvent(segs: Segment[], e: AgentEvent): Segment[] {
  const last = segs[segs.length - 1];
  switch (e.type) {
    case "text_delta":
      if (last?.kind === "text") return [...segs.slice(0, -1), { kind: "text", text: last.text + e.delta }];
      return [...segs.filter((x) => x.kind !== "status"), { kind: "text", text: e.delta }];
    case "tool":
      return [...segs.filter((x) => x.kind !== "status"), { kind: "tool", name: e.name, input: e.input }];
    case "status":
      return [...segs.filter((x) => x.kind !== "status"), { kind: "status", text: e.text }];
    case "error":
      return [...segs.filter((x) => x.kind !== "status"), { kind: "error", text: e.message }];
    case "done":
      return segs.filter((x) => x.kind !== "status");
  }
}

/** Render `qualified.names` in backticks as links into the map. */
function AnswerText({ text, onPick }: { text: string; onPick: (id: string) => void }) {
  const parts = text.split(/(`[^`\n]+`)/g);
  return (
    <div className="answer">
      {parts.map((p, i) => {
        if (p.startsWith("`") && p.endsWith("`") && p.length > 1) {
          const inner = p.slice(1, -1);
          if (/^[A-Za-z_][\w]*(\.[A-Za-z_]\w*)+$/.test(inner)) {
            return (
              <button key={i} className="link code-link" onClick={() => onPick(inner)}>
                {inner}
              </button>
            );
          }
          return <code key={i}>{inner}</code>;
        }
        return <Fragment key={i}>{p}</Fragment>;
      })}
    </div>
  );
}

function RuntimeGate({ status, onStatus }: { status: AgentStatus; onStatus: (s: AgentStatus) => void }) {
  // Poll while Node.js / pi are being prepared in the background.
  const preparing = status.runtime.state === "preparing" || status.runtime.state === "idle";
  useEffect(() => {
    if (!preparing) return;
    const t = setInterval(() => api.status().then((s) => onStatus(s.agent), () => undefined), 1500);
    return () => clearInterval(t);
  }, [preparing, onStatus]);

  if (status.runtime.state === "error") {
    const pi = status.backend === "pi";
    return (
      <div className="detail">
        <h3>{pi ? "agent 运行环境准备失败" : `${status.backend_label} 还不能用`}</h3>
        <p className="error">{status.runtime.detail}</p>
        <p className="muted">
          {pi
            ? "可以点重试，或在终端运行 trigpoint setup-agent 查看详细输出。也可以自己装 pi（brew install pi-coding-agent），Trigpoint 会直接用它；已经装了 Node ≥ 22.19 的话，也可以用环境变量 TRIGPOINT_NODE 指定它。"
            : "装好之后点重试。也可以用环境变量 TRIGPOINT_AGENT=pi 换回默认的 pi。"}
        </p>
        <button className="primary" onClick={() => api.consent().then(onStatus)}>
          重试
        </button>
      </div>
    );
  }
  return (
    <div className="detail">
      <h3>正在准备 agent</h3>
      <p className="thinking">{status.runtime.detail || "准备中…"}</p>
      <p className="muted small">只在第一次需要，之后启动 trigpoint 会直接可用。地图可以照常使用。</p>
    </div>
  );
}

/** a selection in one line: the ids themselves, or the first few and how many in all */
const focusLabel = (ids: string[]) =>
  ids.length <= 3 ? ids.join("、") : `${ids.slice(0, 3).join("、")} 等 ${ids.length} 个`;

const AUTH_ERROR = /401|403|authenticat|api[ _-]?key|x-api-key|unauthori[sz]ed|permission/i;

export function AskPanel({
  status,
  focus,
  draft,
  onDraftUsed,
  onStatus,
  onPick,
}: {
  status: AgentStatus;
  /** what is selected on the map: sent with the question */
  focus: string[];
  /** a question the map put here ("ask AI" on a selection) */
  draft: string | null;
  /** the draft is in the box: drop it, so coming back to this tab doesn't put it there again */
  onDraftUsed: () => void;
  onStatus: (s: AgentStatus) => void;
  onPick: (id: string) => void;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!draft) return;
    setQ(draft);
    boxRef.current?.focus();
    boxRef.current?.select();
    onDraftUsed();
  }, [draft, onDraftUsed]);
  useEffect(() => {
    // braces matter: newer browsers return a Promise from scrollIntoView,
    // which React would then try to call as the cleanup function.
    endRef.current?.scrollIntoView({ block: "end" });
  }, [turns]);

  if (!status.consented) {
    return (
      <div className="detail">
        <h3>使用问答前请确认</h3>
        <p>{status.what_is_sent}</p>
        <p className="muted">{status.runtime_note}</p>
        <p className="muted">
          agent：{status.backend_label}
          {status.runtime.pi_version ? ` ${status.runtime.pi_version}` : ""}
          {status.runtime.source === "local" ? "（本机）" : ""} · 模型 {status.model}。这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。
        </p>
        <button className="primary" onClick={() => api.consent().then(onStatus)}>
          我知道了，开启问答和 AI 解释
        </button>
      </div>
    );
  }
  if (status.runtime.state !== "ready") return <RuntimeGate status={status} onStatus={onStatus} />;
  if (!status.logged_in) {
    return (
      <div className="detail">
        <h3>{status.backend_label} 还没有能用的模型</h3>
        <p>{status.login_hint || `先在终端登录 ${status.backend_label}。`}</p>
        <p className="muted small">问答和 AI 解释都用 {status.backend_label} 自己的登录、默认模型和额度。</p>
        <button onClick={() => api.recheckAgent().then((s) => onStatus(s.agent))}>我已经在终端登录好了</button>
      </div>
    );
  }

  const running = turns.some((t) => t.running);
  const send = async () => {
    const question = q.trim();
    if (!question || running) return;
    setQ("");
    const idx = turns.length;
    setTurns((ts) => [...ts, { question, focus, segments: [], running: true }]);
    const push = (e: AgentEvent) =>
      setTurns((ts) => ts.map((t, i) => (i === idx ? { ...t, segments: applyEvent(t.segments, e) } : t)));
    try {
      await api.ask(question, focus, push);
    } catch (e) {
      push({ type: "error", message: String(e) });
    }
    setTurns((ts) => ts.map((t, i) => (i === idx ? { ...t, running: false } : t)));
  };
  const reset = async () => {
    await api.newConversation();
    setTurns([]);
  };

  return (
    <div className="ask">
      <div className="turns">
        {turns.length === 0 && (
          <div className="muted empty">
            问一个关于这个仓库的问题，比如“请求是怎么从入口走到数据库的？”。agent 读取的每一段代码都会按顺序列在回答里。
          </div>
        )}
        {turns.map((t, i) => (
          <div className="turn" key={i}>
            <div className="q">
              {t.question}
              {t.focus.length > 0 && <div className="muted small">关注：{focusLabel(t.focus)}</div>}
            </div>
            {t.segments.map((s, j) =>
              s.kind === "tool" ? (
                <div className="tool" key={j} title={JSON.stringify(s.input)}>
                  ↳ {toolSummary(s.name, s.input)}
                </div>
              ) : s.kind === "text" ? (
                <AnswerText key={j} text={s.text} onPick={onPick} />
              ) : s.kind === "status" ? (
                <div key={j} className="muted small">
                  {s.text}
                </div>
              ) : (
                <div key={j} className="error">
                  {AUTH_ERROR.test(s.text) ? (
                    <>
                      {status.backend_label} 没有登录或登录已失效：在终端登录后再问。{" "}
                      <button className="link small" onClick={() => api.recheckAgent().then((r) => onStatus(r.agent))}>
                        我已经登录好了
                      </button>
                      <div className="muted small" title={s.text}>
                        {s.text.length > 120 ? `${s.text.slice(0, 120)}…` : s.text}
                      </div>
                    </>
                  ) : (
                    s.text
                  )}
                </div>
              ),
            )}
            {t.running && <div className="muted small thinking">思考中…</div>}
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <div className="composer">
        <div className="composer-bar">
          <span className="muted small">{focus.length ? `将带上当前选中：${focusLabel(focus)}` : `${status.backend_label} · ${status.model}`}</span>
          <span className="bar-actions">
            {turns.length > 0 && (
              <button className="link small" disabled={running} onClick={reset}>
                新对话
              </button>
            )}
          </span>
        </div>
        <textarea
          ref={boxRef}
          value={q}
          placeholder="问点什么（Enter 发送，Shift+Enter 换行）"
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }}
        />
        <button className="primary" disabled={running || !q.trim()} onClick={send}>
          发送
        </button>
      </div>
    </div>
  );
}

/** A box selection in the detail panel: what is in it; click one to look at it alone. */
export function SelectionPanel({ ids, onPick, onAsk }: { ids: string[]; onPick: (id: string) => void; onAsk: () => void }) {
  return (
    <div className="detail">
      <div className="kind">已选 {ids.length} 个</div>
      <ul className="sel-list">
        {ids.map((id) => (
          <li key={id}>
            <button className="link" onClick={() => onPick(id)}>
              {id}
            </button>
          </li>
        ))}
      </ul>
      <button className="primary" onClick={onAsk}>
        问 AI 这几个是什么关系
      </button>
      <p className="muted small">
        地图上选区内部的连线加粗高亮，和选区外相连的连线变淡。按住选中的任意一块拖动，整组一起移动；右键有缩放到选区、复制路径和放回原处。⇧ 点击加入或移出，Esc 清空。
      </p>
    </div>
  );
}

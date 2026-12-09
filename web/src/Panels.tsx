import { Fragment, type ReactNode, useEffect, useRef, useState } from "react";
import { AgentPicker } from "./AgentPicker";
import { Evidence } from "./Ai";
import {
  api,
  type AgentEvent,
  type AgentStatus,
  type ComparisonInfo,
  type FileChangeInfo,
  type FileText,
  type Group,
  type ModuleNode,
  type Neighbor,
  type Overview,
  type SymbolDetail,
  type Tier,
} from "./api";
import { changeLabel } from "./changes";
import { t } from "./i18n";

export const tierLabel = (tier: Tier) =>
  ({ resolved: t("已解析", "Resolved"), ambiguous: t("多候选", "Candidates"), inferred: t("AI 推断", "AI-inferred") })[tier];

function TierBadge({ tier }: { tier: Tier }) {
  return <span className={`tier tier-${tier}`}>{tierLabel(tier)}</span>;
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
              {n.kind !== "calls" && <span className="muted">{n.kind === "inherits" ? t("继承", "inherits") : n.kind === "imports" ? t("导入", "imports") : n.kind}</span>}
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
  if (main && main.length) return <p className="muted">{t("主要定义：", "Main definitions: ")}{main.join(t("、", ", "))}</p>;
  return null;
}

/** What the comparison did to a file, in one line. */
function ChangeNote({ change, base }: { change: FileChangeInfo; base: string }) {
  const lines = change.status === "deleted" ? `${change.deleted}` : `+${change.added} −${change.deleted}`;
  return (
    <p className={`change-note chg-text-${change.status}`}>
      {t(`和 ${base} 相比：`, `Against ${base}: `)}
      {change.old_path ? t(`重命名自 ${change.old_path}，`, `renamed from ${change.old_path}, `) : ""}
      {changeLabel(change.status)}
      {t(`（${lines} 行）`, ` (${lines} lines)`)}
    </p>
  );
}

const MAX_FILE_LINES = 3000;

/** A file of the tree that isn't a block on the map (README, config…), or one the comparison
 * deleted (shown as it was in the base). */
export function FilePanel({ path, change, comparison }: { path: string; change?: FileChangeInfo; comparison?: ComparisonInfo }) {
  const base = comparison?.base;
  const [file, setFile] = useState<FileText | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // a deleted file as it was where the comparison starts (the fork point), not at the tip of the base
  const ref = change?.status === "deleted" ? comparison?.merge_base : undefined;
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
      <div className="kind">{t("文件", "File")}</div>
      <h3>{path.split("/").pop()}</h3>
      <div className="muted mono">{path}</div>
      {change && base && <ChangeNote change={change} base={base} />}
      {ref && <p className="muted small">{t(`下面是它在分叉点 ${ref.slice(0, 7)} 的内容。`, `Below is what it held at the fork point ${ref.slice(0, 7)}.`)}</p>}
      {err && <p className="error">{err}</p>}
      {!err && !file && <p className="muted">{t("加载中…", "Loading…")}</p>}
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
          {lines.length > MAX_FILE_LINES && <span className="muted">{t(`… 还有 ${lines.length - MAX_FILE_LINES} 行没显示`, `… ${lines.length - MAX_FILE_LINES} more lines not shown`)}</span>}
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
      <div className="kind">{t("模块", "Module")}</div>
      <h3>{mod.id}</h3>
      <div className="muted mono">{mod.file}</div>
      {change && base && <ChangeNote change={change} base={base} />}
      <RuleGist doc={mod.doc} main={mod.main} />
      {ai}
      {mod.parse_error && <p className="error">{t("解析失败：", "Parse failed: ")}{mod.parse_error}</p>}
      <dl className="facts">
        <dt>{t("规模", "Size")}</dt>
        <dd>
          {t(`${mod.loc} 行 · ${mod.classes} 个类 · ${mod.functions} 个函数/方法`, `${mod.loc} lines · ${mod.classes} classes · ${mod.functions} functions/methods`)}
        </dd>
        <dt>{t("调用点", "Call sites")}</dt>
        <dd>
          {t(`已解析 ${cs.resolved} · 多候选 ${cs.ambiguous} · 未解析 ${cs.unresolved}`, `resolved ${cs.resolved} · candidates ${cs.ambiguous} · unresolved ${cs.unresolved}`)}
          <span className="muted"> · {t("外部", "external")} {cs.external}</span>
          {(mod.ai_picked ?? 0) > 0 && <span className="inferred-word"> · {t("AI 选定", "AI picked")} {mod.ai_picked}</span>}
        </dd>
        <dt>{t("解析率", "Resolved")}</dt>
        <dd>{mod.coverage === null ? "—" : `${(mod.coverage * 100).toFixed(0)}%`}</dd>
      </dl>
      <button className="primary" onClick={onOpen}>
        {t("在地图上放大到这个文件 →", "Zoom to this file on the map →")}
      </button>
      <p className="muted small">{t("在地图上双击它，会放大到下一级，看到它的类和函数。", "Double-click it on the map to zoom a level deeper, to its classes and functions.")}</p>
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
  if (!d || d.id !== id) return <div className="detail muted">{t("加载中…", "Loading…")}</div>;
  const kindLabel =
    { module: t("模块", "Module"), class: t("类", "Class"), object: t("对象", "Object"), function: t("函数", "Function"), method: t("方法", "Method") }[d.kind] ?? d.kind;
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
      <NeighborList title={t("被谁调用 / 引用", "Called / used by")} items={d.callers.filter((c) => c.kind !== "contains")} onPick={onPick} />
      <NeighborList title={t("调用了谁", "Calls")} items={d.callees.filter((c) => c.kind !== "contains")} onPick={onPick} />
      {d.kind !== "module" && (
        <section>
          <h4>{t("源码", "Source")}</h4>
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
      <div className="kind">{t("目录", "Folder")}</div>
      <h3>{group.full}</h3>
      {ai}
      <dl className="facts">
        <dt>{t("规模", "Size")}</dt>
        <dd>
          {t(
            `${mods.length} 个文件（直接在这里的 ${direct.length} 个）· ${subdirs.length} 个子目录 · ${loc} 行`,
            `${mods.length} files (${direct.length} directly here) · ${subdirs.length} subfolders · ${loc} lines`,
          )}
        </dd>
        <dt>{t("语言", "Languages")}</dt>
        <dd>{langs.join(t("、", ", ")) || "—"}</dd>
      </dl>
      {subdirs.length > 0 && (
        <section>
          <h4>{t("子目录", "Subfolders")}</h4>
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
        <h4>{t("最大的文件", "Largest files")}</h4>
        <ul className="nbrs">
          {biggest.map((n) => (
            <li key={n.id}>
              <button className="link" onClick={() => onPick(n.id)} title={n.doc || n.main.join(t("、", ", "))}>
                {n.file}
              </button>
              <span className="muted">{t(`${n.loc} 行`, `${n.loc} lines`)}</span>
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

const toolLabel = (name: string) =>
  ({
    tp_search_symbols: t("搜索符号", "Search symbols"),
    tp_get_symbol: t("读取符号源码", "Read symbol source"),
    tp_read_file: t("读取文件片段", "Read file excerpt"),
    tp_grep: t("搜索代码", "Search code"),
    tp_module_dependencies: t("查看模块依赖", "Module dependencies"),
  })[name] ?? name;

function toolSummary(name: string, v: Record<string, unknown>) {
  const arg = (v.qualname ?? v.query ?? v.module ?? v.path ?? v.pattern ?? "") as string;
  const range = name === "tp_read_file" ? ` ${v.start_line ?? 1}-${v.end_line ?? ""}` : "";
  return `${toolLabel(name)} ${arg}${range}`;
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
    const timer = setInterval(() => api.status().then((s) => onStatus(s.agent), () => undefined), 1500);
    return () => clearInterval(timer);
  }, [preparing, onStatus]);

  if (status.runtime.state === "error") {
    const pi = status.backend === "pi";
    return (
      <div className="detail">
        <h3>{pi ? t("agent 运行环境准备失败", "Preparing the agent runtime failed") : t(`${status.backend_label} 还不能用`, `${status.backend_label} is not usable yet`)}</h3>
        <p className="error">{status.runtime.detail}</p>
        <p className="muted">
          {pi
            ? t(
                "可以点重试，或在终端运行 trigpoint setup-agent 查看详细输出。也可以自己装 pi（brew install pi-coding-agent），Trigpoint 会直接用它；已经装了 Node ≥ 22.19 的话，也可以用环境变量 TRIGPOINT_NODE 指定它。",
                "Click Retry, or run trigpoint setup-agent in a terminal for the full output. You can also install pi yourself (brew install pi-coding-agent) and Trigpoint will use it; if you have Node ≥ 22.19, you can name it in TRIGPOINT_NODE.",
              )
            : t("装好之后点重试，或者在上面换一个 agent。", "Click Retry once it is installed, or pick another agent above.")}
        </p>
        <button className="primary" onClick={() => api.consent().then(onStatus)}>
          {t("重试", "Retry")}
        </button>
      </div>
    );
  }
  return (
    <div className="detail">
      <h3>{t("正在准备 agent", "Preparing the agent")}</h3>
      <p className="thinking">{status.runtime.detail || t("准备中…", "Preparing…")}</p>
      <p className="muted small">{t("只在第一次需要，之后启动 trigpoint 会直接可用。地图可以照常使用。", "Only the first time; later starts are ready at once. The map works meanwhile.")}</p>
    </div>
  );
}

/** a selection in one line: the ids themselves, or the first few and how many in all */
const focusLabel = (ids: string[]) =>
  ids.length <= 3
    ? ids.join(t("、", ", "))
    : t(`${ids.slice(0, 3).join("、")} 等 ${ids.length} 个`, `${ids.slice(0, 3).join(", ")} and ${ids.length - 3} more`);

const AUTH_ERROR = /401|403|authenticat|api[ _-]?key|x-api-key|unauthori[sz]ed|permission/i;

type AskProps = {
  status: AgentStatus;
  /** what is selected on the map: sent with the question */
  focus: string[];
  /** a question the map put here ("ask AI" on a selection) */
  draft: string | null;
  /** the draft is in the box: drop it, so coming back to this tab doesn't put it there again */
  onDraftUsed: () => void;
  onStatus: (s: AgentStatus) => void;
  onPick: (id: string) => void;
};

/** The Q&A tab: which agent answers, then the conversation with it. */
export function AskPanel(props: AskProps) {
  // a new agent, model or effort ends the conversation: start the panel over with it
  const [round, setRound] = useState(0);
  return (
    <div className="ask-tab">
      <AgentPicker status={props.status} onStatus={props.onStatus} onSwitched={() => setRound((r) => r + 1)} />
      <Conversation key={round} {...props} />
    </div>
  );
}

function Conversation({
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
        <h3>{t("使用问答前请确认", "Before you use Q&A")}</h3>
        <p>{status.what_is_sent}</p>
        <p className="muted">{status.runtime_note}</p>
        <p className="muted">
          agent{t("：", ": ")}{status.backend_label}
          {status.runtime.pi_version ? ` ${status.runtime.pi_version}` : ""}
          {status.runtime.source === "local" ? t("（本机）", " (local)") : ""} · {t("模型", "model")} {status.model}.{" "}
          {t("这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。", "This consent is for this repository only and is kept in ~/.trigpoint/config.json.")}
        </p>
        <button className="primary" onClick={() => api.consent().then(onStatus)}>
          {t("我知道了，开启问答和 AI 解释", "Got it, turn on Q&A and AI explanations")}
        </button>
      </div>
    );
  }
  if (status.runtime.state !== "ready") return <RuntimeGate status={status} onStatus={onStatus} />;
  if (!status.logged_in) {
    return (
      <div className="detail">
        <h3>{t(`${status.backend_label} 还没有能用的模型`, `${status.backend_label} has no usable model yet`)}</h3>
        <p>{status.login_hint || t(`先在终端登录 ${status.backend_label}。`, `Sign in to ${status.backend_label} in a terminal first.`)}</p>
        <p className="muted small">
          {t(`问答和 AI 解释都用 ${status.backend_label} 自己的登录、默认模型和额度。`, `Q&A and AI explanations use ${status.backend_label}'s own sign-in, default model and quota.`)}
        </p>
        <button onClick={() => api.recheckAgent().then((s) => onStatus(s.agent))}>{t("我已经在终端登录好了", "I have signed in")}</button>
      </div>
    );
  }

  const running = turns.some((turn) => turn.running);
  const send = async () => {
    const question = q.trim();
    if (!question || running) return;
    setQ("");
    const idx = turns.length;
    setTurns((ts) => [...ts, { question, focus, segments: [], running: true }]);
    const push = (e: AgentEvent) =>
      setTurns((ts) => ts.map((turn, i) => (i === idx ? { ...turn, segments: applyEvent(turn.segments, e) } : turn)));
    try {
      await api.ask(question, focus, push);
    } catch (e) {
      push({ type: "error", message: String(e) });
    }
    setTurns((ts) => ts.map((turn, i) => (i === idx ? { ...turn, running: false } : turn)));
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
            {t(
              "问一个关于这个仓库的问题，比如“请求是怎么从入口走到数据库的？”。agent 读取的每一段代码都会按顺序列在回答里。",
              "Ask a question about this repository, such as “How does a request get from the entry point to the database?”. Every piece of code the agent reads is listed in order in the answer.",
            )}
          </div>
        )}
        {turns.map((turn, i) => (
          <div className="turn" key={i}>
            <div className="q">
              {turn.question}
              {turn.focus.length > 0 && <div className="muted small">{t("关注：", "About: ")}{focusLabel(turn.focus)}</div>}
            </div>
            {turn.segments.map((s, j) =>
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
                      {t(
                        `${status.backend_label} 没有登录或登录已失效：在终端登录后再问。`,
                        `${status.backend_label} is not signed in, or the sign-in expired: sign in in a terminal, then ask again.`,
                      )}{" "}
                      <button className="link small" onClick={() => api.recheckAgent().then((r) => onStatus(r.agent))}>
                        {t("我已经登录好了", "I have signed in")}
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
            {turn.running && <div className="muted small thinking">{t("思考中…", "Thinking…")}</div>}
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <div className="composer">
        <div className="composer-bar">
          <span className="muted small">{focus.length ? t("将带上当前选中：", "With the selection: ") + focusLabel(focus) : `${status.backend_label} · ${status.model}`}</span>
          <span className="bar-actions">
            {turns.length > 0 && (
              <button className="link small" disabled={running} onClick={reset}>
                {t("新对话", "New conversation")}
              </button>
            )}
          </span>
        </div>
        <textarea
          ref={boxRef}
          value={q}
          placeholder={t("问点什么（Enter 发送，Shift+Enter 换行）", "Ask something (Enter sends, Shift+Enter for a new line)")}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }}
        />
        <button className="primary" disabled={running || !q.trim()} onClick={send}>
          {t("发送", "Send")}
        </button>
      </div>
    </div>
  );
}

/** A box selection in the detail panel: what is in it; click one to look at it alone. */
export function SelectionPanel({ ids, onPick, onAsk }: { ids: string[]; onPick: (id: string) => void; onAsk: () => void }) {
  return (
    <div className="detail">
      <div className="kind">{t(`已选 ${ids.length} 个`, `${ids.length} selected`)}</div>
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
        {t("问 AI 这几个是什么关系", "Ask AI how these are related")}
      </button>
      <p className="muted small">
        {t(
          "地图上选区内部的连线加粗高亮，和选区外相连的连线变淡。按住选中的任意一块拖动，整组一起移动；右键有缩放到选区、复制路径和放回原处。⇧ 点击加入或移出，Esc 清空。",
          "On the map, edges inside the selection are drawn bold and edges leaving it fade. Drag any selected block to move the whole group; right-click to zoom to the selection, copy paths or put blocks back. ⇧-click adds or removes, Esc clears.",
        )}
      </p>
    </div>
  );
}

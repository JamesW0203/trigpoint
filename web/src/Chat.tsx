/** The Q&A tab: a conversation with the coding agent, laid out like a coding-agent chat (T3 Code):
 * your questions as bubbles on the right, the agent's reading as a compact work log, its answer as
 * Markdown, and one composer card at the bottom with the agent picker, send and stop. Every chat is
 * kept (per repository, on this computer): the bar on top opens past ones, as they were answered. */
import { Children, isValidElement, memo, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { AgentPicker } from "./AgentPicker";
import { api, type AgentEvent, type AgentStatus, type ChatInfo, type Flow, type FlowHop, type SavedChat } from "./api";
import { t } from "./i18n";
import { ArrowDown, ArrowUp, Check, Chevron, Copy, History, Pencil, Plus, StopSquare, ToolDot, Trash } from "./Icons";

export type Segment =
  | { kind: "tool"; name: string; input: Record<string, unknown> }
  | { kind: "flow"; flow: Flow }
  | { kind: "text"; text: string }
  | { kind: "status"; text: string }
  | { kind: "error"; text: string };

export interface Turn {
  question: string;
  focus: string[];
  segments: Segment[];
  running: boolean;
  /** stopped before the agent finished */
  stopped: boolean;
  started: number;
  ended: number | null;
  /** a kept turn answered on another commit than the code's now: that one (short hash) */
  staleFrom?: string;
}

/** What one turn shows, in order: runs of tool calls become one work log entry. */
export type Item =
  | { kind: "work"; tools: Extract<Segment, { kind: "tool" }>[] }
  | Exclude<Segment, { kind: "tool" }>;

export function applyEvent(segs: Segment[], e: AgentEvent): Segment[] {
  const last = segs[segs.length - 1];
  const settled = segs.filter((x) => x.kind !== "status"); // a status line lasts until something happens
  switch (e.type) {
    case "text_delta":
      if (last?.kind === "text") return [...segs.slice(0, -1), { kind: "text", text: last.text + e.delta }];
      return [...settled, { kind: "text", text: e.delta }];
    case "tool":
      return [...settled, { kind: "tool", name: e.name, input: e.input }];
    case "flow":
      return [...settled, { kind: "flow", flow: { title: e.title, steps: e.steps, hops: e.hops } }];
    case "status":
      return [...settled, { kind: "status", text: e.text }];
    case "error":
      return [...settled, { kind: "error", text: e.message }];
    case "done":
      return settled;
    case "chat":
      return segs;
  }
}

/** A kept chat as the panel shows it. A turn whose answer never ended (the server went away mid-answer,
 * so it was never closed: `ended` is null) shows as stopped. */
export function restore(chat: SavedChat): Turn[] {
  return chat.turns.map((st) => ({
    question: st.question,
    focus: st.focus,
    segments: st.events.reduce(applyEvent, []),
    running: false,
    stopped: st.aborted || st.ended === null,
    started: st.started * 1000,
    ended: (st.ended ?? st.started) * 1000,
    staleFrom: st.commit && chat.commit && st.commit !== chat.commit ? st.commit : undefined,
  }));
}

/** when a chat was last asked in, for the history list: 刚刚, 5 分钟前, 3 天前, then the date */
export function ago(seconds: number, now = Date.now()): string {
  const s = Math.max(0, now / 1000 - seconds);
  if (s < 60) return t("刚刚", "just now");
  if (s < 3600) return t(`${Math.floor(s / 60)} 分钟前`, `${Math.floor(s / 60)}m ago`);
  if (s < 86400) return t(`${Math.floor(s / 3600)} 小时前`, `${Math.floor(s / 3600)}h ago`);
  if (s < 7 * 86400) return t(`${Math.floor(s / 86400)} 天前`, `${Math.floor(s / 86400)}d ago`);
  const d = new Date(seconds * 1000);
  return t(`${d.getMonth() + 1} 月 ${d.getDate()} 日`, d.toLocaleDateString("en", { month: "short", day: "numeric" }));
}

export function itemsOf(segs: Segment[]): Item[] {
  const out: Item[] = [];
  for (const s of segs) {
    const last = out[out.length - 1];
    if (s.kind === "tool") {
      if (last?.kind === "work") last.tools.push(s);
      else out.push({ kind: "work", tools: [s] });
    } else if (s.kind === "text" && !s.text.trim()) {
      continue; // the blank between two tool calls
    } else out.push(s);
  }
  return out;
}

/** 4 s, 1 min 5 s */
export function duration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return t(`${s} 秒`, `${s}s`);
  return t(`${Math.floor(s / 60)} 分 ${s % 60} 秒`, `${Math.floor(s / 60)}m ${s % 60}s`);
}

export const toolLabel = (name: string) =>
  ({
    tp_search_symbols: t("搜索符号", "Search symbols"),
    tp_get_symbol: t("读取符号", "Read symbol"),
    tp_read_file: t("读取文件", "Read file"),
    tp_grep: t("搜索代码", "Search code"),
    tp_module_dependencies: t("模块依赖", "Module dependencies"),
    tool_search: t("查找工具", "Find tools"),
  })[name] ?? connectorLabel(name);

/** a connector's tool (mcp__<server>__<tool>) as "server · tool" */
const connectorLabel = (name: string) => {
  const m = /^mcp__(.+?)__(.+)$/.exec(name);
  return m ? `${m[1]} · ${m[2]}` : name;
};

export function toolArg(name: string, v: Record<string, unknown>) {
  if (!name.startsWith("tp_")) {
    // a connector's tool (or tool_search): its first plain argument, e.g. a ticket key
    const first = Object.values(v ?? {}).find((x) => typeof x === "string" || typeof x === "number");
    return first === undefined ? "" : String(first);
  }
  const arg = String(v.qualname ?? v.query ?? v.module ?? v.path ?? v.pattern ?? "");
  const range = name === "tp_read_file" && v.start_line ? `:${v.start_line}-${v.end_line ?? ""}` : "";
  return `${arg}${range}`;
}

/** the closed work log's line: code reads as places in the code; connector calls counted apart */
export function workSummary(names: string[]): string {
  const code = names.filter((n) => n.startsWith("tp_")).length;
  const other = names.length - code;
  const parts = [
    code ? t(`查看了 ${code} 处代码`, `Looked at ${code} ${code === 1 ? "place" : "places"} in the code`) : "",
    other ? t(`调用了 ${other} 次其他工具`, `${other} other tool ${other === 1 ? "call" : "calls"}`) : "",
  ].filter(Boolean);
  return parts.join(t("，", ", "));
}

/** a selection in one line: the ids themselves, or the first few and how many in all */
const focusLabel = (ids: string[]) =>
  ids.length <= 3
    ? ids.join(t("、", ", "))
    : t(`${ids.slice(0, 3).join("、")} 等 ${ids.length} 个`, `${ids.slice(0, 3).join(", ")} and ${ids.length - 3} more`);

const AUTH_ERROR = /401|403|authenticat|api[ _-]?key|x-api-key|unauthori[sz]ed|permission/i;

/** Where an answer's links lead on the map: what the page passes down. */
export interface MapLinks {
  /** the map id a piece of inline code names (a symbol id, a file path, path:line), or null */
  linkTo: (text: string) => { id: string; line?: number } | null;
  /** fly the map to this id and select it; the conversation stays on screen */
  onPick: (id: string, line?: number) => void;
  /** a flow card's steps: number them on the map; `at` picks one step, null shows them all */
  onFlow: (ids: string[], at: number | null, line?: number) => void;
  /** the map's selection, so a card can show which steps are selected */
  selection: string[];
}

/* ------------------------------------------------------------------------- */
/* pieces                                                                    */
/* ------------------------------------------------------------------------- */

function CopyButton({ text, label }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="icon-btn"
      title={t("复制", "Copy")}
      onClick={() =>
        navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1200);
        })
      }
    >
      {done ? <Check /> : <Copy />}
      {label && <span>{done ? t("已复制", "Copied") : label}</span>}
    </button>
  );
}

function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children);
  return "";
}

/** The answer as Markdown; `qualified.names` in backticks are links into the map. Memoized: the
 * turn re-renders on every streamed word and on the working timer, and a finished paragraph need
 * not be parsed again each time. */
const AnswerText = memo(function AnswerText({ text, linkTo, onPick }: { text: string } & Pick<MapLinks, "linkTo" | "onPick">) {
  const components: Components = {
    code({ children, className }) {
      const inner = textOf(children);
      const target = className ? null : linkTo(inner);
      if (target) {
        return (
          <button className="code-link" title={t("在地图上找到它", "Find it on the map")} onClick={() => onPick(target.id, target.line)}>
            {inner}
          </button>
        );
      }
      return <code className={className}>{children}</code>;
    },
    pre({ children }) {
      // the block's own <code>: render its text here, so a one-line block never becomes a link
      const code = Children.toArray(children).find(isValidElement) as { props: { className?: string; children?: ReactNode } } | undefined;
      const lang = /language-(\S+)/.exec(code?.props.className ?? "")?.[1] ?? "";
      const body = textOf(code?.props.children ?? children).replace(/\n$/, "");
      return (
        <div className="code-block">
          <div className="code-head">
            <span>{lang}</span>
            <CopyButton text={body} />
          </div>
          <pre>
            <code>{body}</code>
          </pre>
        </div>
      );
    },
    img({ src, alt }) {
      // never loaded: an answer can carry text from the repository, and an outside image would
      // tell whoever wrote it that the page was opened. Shown as a link to open by hand.
      return (
        <a href={src} target="_blank" rel="noreferrer noopener" title={src}>
          {alt || t("图片", "image")}
        </a>
      );
    },
    a({ href, children }) {
      return (
        <a href={href} target="_blank" rel="noreferrer noopener">
          {children}
        </a>
      );
    },
  };
  return (
    <div className="md">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </Markdown>
    </div>
  );
});

const hopTitle = (h: FlowHop, name: (id: string) => string) =>
  h.kind === "call"
    ? t("上一步调用这一步", "The step above calls this one")
    : h.kind === "return"
      ? t("这一步调用了上一步（数据往哪边走，静态分析看不出）", "This step calls the one above (static analysis can't tell which way the data goes)")
      : h.kind === "via"
        ? t(`${name(h.via)} 调用了这两步（先后顺序静态分析看不出）`, `${name(h.via)} calls both steps (static analysis can't tell in which order)`)
        : t("静态分析没看到这两步之间的调用，只是 agent 的判断", "Static analysis sees no call between these steps: only the agent says so");

/** A flow the agent showed: numbered steps, each a link into the map, and how each hop is backed. */
export function FlowCard({ flow, onFlow, selection }: { flow: Flow } & Pick<MapLinks, "onFlow" | "selection">) {
  const ids = flow.steps.map((s) => s.id);
  const short = (id: string) => id.split(/[.#:]/).filter(Boolean).pop() ?? id;
  return (
    <div className="flow-card">
      <div className="flow-head">
        <span className="flow-title">{flow.title || t("流程", "Flow")}</span>
        <button className="link small" onClick={() => onFlow(ids, null)} title={t("在地图上选中所有步骤并标上序号", "Select every step on the map and number them")}>
          {t("在地图上看整条流程", "Show it all on the map")}
        </button>
      </div>
      <ol className="flow-steps">
        {flow.steps.map((s, i) => {
          const hop = i > 0 ? flow.hops[i - 1] : null;
          return (
            <li key={i}>
              {hop && (
                <div className={`flow-hop hop-${hop.kind === "none" ? "none" : hop.tier}`} title={hopTitle(hop, short)}>
                  <i />
                  {hop.kind === "via" ? <span>{t(`经 ${short(hop.via)}`, `via ${short(hop.via)}`)}</span> : hop.kind === "return" ? <span>{t("返回", "returns")}</span> : hop.kind === "none" ? <span>{t("未经静态验证", "not in static analysis")}</span> : null}
                </div>
              )}
              <button className={`flow-step ${selection.includes(s.id) ? "on" : ""}`} onClick={() => onFlow(ids, i, s.kind === "module" ? undefined : s.line)} title={`${s.id}\n${s.file}:${s.line}`}>
                <span className="flow-n">{i + 1}</span>
                <span className="flow-body">
                  <span className="flow-name">
                    {s.name}
                    {s.kind === "class" || s.kind === "module" ? "" : "()"}
                    <small>
                      {s.file.split("/").pop()}:{s.line}
                    </small>
                  </span>
                  {s.note && <span className="flow-note">{s.note}</span>}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** The code the agent read for one stretch of its answer: one line, opens to the list. */
function WorkLog({ tools, live }: { tools: Extract<Segment, { kind: "tool" }>[]; live: boolean }) {
  const [open, setOpen] = useState<boolean | null>(null); // null: follow `live`
  const shown = open ?? live;
  const last = tools[tools.length - 1];
  return (
    <div className={`work ${shown ? "open" : ""}`}>
      <button className="work-head" onClick={() => setOpen(!shown)}>
        <Chevron open={shown} />
        <span>
          {live
            ? [toolLabel(last.name), toolArg(last.name, last.input)].filter(Boolean).join(" ")
            : workSummary(tools.map((s) => s.name))}
        </span>
      </button>
      {shown && (
        <ul className="work-list">
          {tools.map((s, i) => (
            <li key={i} title={JSON.stringify(s.input)}>
              <ToolDot name={s.name} />
              <span className="work-tool">{toolLabel(s.name)}</span>
              <span className="work-arg">{toolArg(s.name, s.input)}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function useNow(on: boolean) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!on) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [on]);
  return now;
}

function TurnView({ turn, status, onStatus, links }: { turn: Turn; status: AgentStatus; onStatus: (s: AgentStatus) => void; links: MapLinks }) {
  const now = useNow(turn.running);
  const items = itemsOf(turn.segments);
  const answer = turn.segments.flatMap((s) => (s.kind === "text" ? [s.text] : [])).join("\n\n");
  return (
    <div className="turn">
      <div className="user-row">
        <div className="bubble">
          {turn.question}
          {turn.focus.length > 0 && (
            <div className="bubble-ctx" title={turn.focus.join("\n")}>
              @ {focusLabel(turn.focus)}
            </div>
          )}
        </div>
      </div>
      <div className="agent-row">
        {turn.staleFrom && (
          <div className="stale-note" title={t("回答之后有新的提交，回答里说的代码可能已经变了", "There are newer commits since this answer: the code it describes may have changed")}>
            {t(`回答时代码在 ${turn.staleFrom}，之后有新提交`, `Answered on ${turn.staleFrom}; the code has newer commits`)}
          </div>
        )}
        {items.map((it, j) =>
          it.kind === "work" ? (
            <WorkLog key={j} tools={it.tools} live={turn.running && j === items.length - 1} />
          ) : it.kind === "flow" ? (
            <FlowCard key={j} flow={it.flow} onFlow={links.onFlow} selection={links.selection} />
          ) : it.kind === "text" ? (
            <AnswerText key={j} text={it.text} linkTo={links.linkTo} onPick={links.onPick} />
          ) : it.kind === "status" ? (
            <div key={j} className="muted small">
              {it.text}
            </div>
          ) : (
            <div key={j} className="chat-error">
              {AUTH_ERROR.test(it.text) ? (
                <>
                  {t(
                    `${status.backend_label} 没有登录或登录已失效：在终端登录后再问。`,
                    `${status.backend_label} is not signed in, or the sign-in expired: sign in in a terminal, then ask again.`,
                  )}{" "}
                  <button className="link small" onClick={() => api.recheckAgent().then((r) => onStatus(r.agent))}>
                    {t("我已经登录好了", "I have signed in")}
                  </button>
                  <div className="muted small" title={it.text}>
                    {it.text.length > 120 ? `${it.text.slice(0, 120)}…` : it.text}
                  </div>
                </>
              ) : (
                it.text
              )}
            </div>
          ),
        )}
        {turn.running ? (
          <div className="working">
            <span className="dots">
              <i />
              <i />
              <i />
            </span>
            {t("工作中", "Working")} · {duration(now - turn.started)}
          </div>
        ) : (
          <div className="turn-foot">
            <span>
              {turn.stopped
                ? t(`已停止 · 用时 ${duration((turn.ended ?? now) - turn.started)}`, `Stopped after ${duration((turn.ended ?? now) - turn.started)}`)
                : t(`用时 ${duration((turn.ended ?? now) - turn.started)}`, `Took ${duration((turn.ended ?? now) - turn.started)}`)}
            </span>
            {answer && <CopyButton text={answer} />}
          </div>
        )}
      </div>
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

/* ------------------------------------------------------------------------- */
/* the tab                                                                   */
/* ------------------------------------------------------------------------- */

type AskProps = {
  status: AgentStatus;
  /** another tab is showing: keep the conversation, out of sight */
  hidden?: boolean;
  /** what is selected on the map: sent with the question */
  focus: string[];
  /** a question the map put here ("ask AI" on a selection) */
  draft: string | null;
  /** the draft is in the box: drop it, so coming back to this tab doesn't put it there again */
  onDraftUsed: () => void;
  onStatus: (s: AgentStatus) => void;
  /** where links in answers and flow cards lead (the selection is `focus`) */
  links: Omit<MapLinks, "selection">;
};

/** The Q&A tab: the conversation, with which agent answers picked in its composer. */
export function AskPanel(props: AskProps) {
  const picker = <AgentPicker status={props.status} onStatus={props.onStatus} />;
  return (
    <div className="ask-tab" hidden={props.hidden}>
      <Conversation {...props} picker={picker} />
    </div>
  );
}

/** The bar over the conversation: which chat this is, the list of past ones, and a new one. */
function ChatBar({
  chat,
  title,
  locked,
  empty,
  onOpen,
  onNew,
  onRenamed,
  onDeleted,
}: {
  chat: string | null;
  title: string;
  locked: boolean;
  /** nothing on screen: a new chat would change nothing */
  empty: boolean;
  onOpen: (id: string) => void;
  onNew: () => void;
  /** a chat got a new name (the server's, after trimming) */
  onRenamed: (id: string, title: string) => void;
  /** a chat was deleted (the one on screen, maybe: the panel checks, as that may have changed meanwhile) */
  onDeleted: (id: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [chats, setChats] = useState<ChatInfo[] | null>(null);
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [deleting, setDeleting] = useState<string | null>(null);
  const [error, setError] = useState("");
  const boxRef = useRef<HTMLDivElement>(null);
  const reload = () =>
    api.chats().then(
      (r) => {
        setChats(r.chats);
        setError("");
        return r.chats;
      },
      (e) => {
        setError(String(e));
        return null;
      },
    );
  useEffect(() => {
    if (!open) return;
    setQuery("");
    setDeleting(null);
    setEditing(null);
    setError("");
    reload();
    // a click anywhere else closes the list
    const close = (e: MouseEvent) => {
      if (!boxRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  const words = query.trim().toLowerCase();
  const shown = (chats ?? []).filter((c) => !words || c.title.toLowerCase().includes(words));
  const rename = async (id: string) => {
    setEditing(null);
    if (!name.trim()) return;
    try {
      await api.renameChat(id, name);
    } catch (e) {
      setError(String(e));
      return;
    }
    const now = (await reload())?.find((c) => c.id === id);
    if (now) onRenamed(id, now.title);
  };
  const remove = async (id: string) => {
    setDeleting(null);
    try {
      await api.deleteChat(id);
    } catch (e) {
      setError(String(e));
      return;
    }
    onDeleted(id);
    reload();
  };
  return (
    <div className="chat-bar" ref={boxRef}>
      <button className={`chat-title ${open ? "on" : ""}`} onClick={() => setOpen(!open)} title={t("以前的对话", "Past chats")}>
        <History />
        <span>{title}</span>
        <Chevron open={open} />
      </button>
      <button className="icon-btn" title={t("新对话", "New chat")} disabled={locked || empty}
        onClick={() => {
          setOpen(false);
          onNew();
        }}
      >
        <Plus />
      </button>
      {open && (
        <div className="chat-list">
          <input autoFocus value={query} placeholder={t("搜索以前的对话", "Search past chats")} onChange={(e) => setQuery(e.target.value)} />
          {error && <div className="chat-error small">{error}</div>}
          {chats === null ? (
            !error && <div className="muted small pad">{t("读取中…", "Loading…")}</div>
          ) : shown.length === 0 ? (
            <div className="muted small pad">{chats.length ? t("没有对得上的对话", "No chat matches") : t("还没有对话，问的问题都会留在这里", "No chats yet: what you ask stays here")}</div>
          ) : (
            <ul>
              {shown.map((c) => (
                <li key={c.id} className={c.id === chat ? "on" : ""}>
                  {editing === c.id ? (
                    <input
                      autoFocus
                      className="chat-rename"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      onBlur={() => rename(c.id)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing) rename(c.id);
                        if (e.key === "Escape") setEditing(null);
                      }}
                    />
                  ) : (
                    <button
                      className="chat-item"
                      disabled={locked && c.id !== chat}
                      title={locked && c.id !== chat ? t("回答完才能换对话", "Switch once the answer is done") : c.title}
                      onClick={() => {
                        setOpen(false);
                        if (c.id !== chat) onOpen(c.id);
                      }}
                    >
                      <span className="chat-item-title">{c.title}</span>
                      <span className="chat-item-meta">
                        {ago(c.updated)} · {t(`${c.turns} 问`, `${c.turns} ${c.turns === 1 ? "question" : "questions"}`)}
                      </span>
                    </button>
                  )}
                  {editing !== c.id &&
                    (deleting === c.id ? (
                      <button className="link small danger" onClick={() => remove(c.id)} onMouseLeave={() => setDeleting(null)}>
                        {t("确认删除", "Delete")}
                      </button>
                    ) : (
                      <span className="chat-item-actions">
                        <button
                          className="icon-btn"
                          title={t("重命名", "Rename")}
                          onClick={() => {
                            setName(c.title);
                            setEditing(c.id);
                          }}
                        >
                          <Pencil />
                        </button>
                        <button className="icon-btn" title={t("删除", "Delete")} disabled={locked && c.id === chat} onClick={() => setDeleting(c.id)}>
                          <Trash />
                        </button>
                      </span>
                    ))}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function Conversation({ status, hidden, focus, draft, onDraftUsed, onStatus, links: mapLinks, picker }: AskProps & { picker: ReactNode }) {
  const links = useMemo(() => ({ ...mapLinks, selection: focus }), [mapLinks, focus]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [chat, setChat] = useState<string | null>(null);
  const chatNow = useRef(chat); // for answers that come back after another chat was opened
  chatNow.current = chat;
  const [title, setTitle] = useState("");
  const [q, setQ] = useState("");
  const [atBottom, setAtBottom] = useState(true);
  const scrollRef = useRef<HTMLDivElement>(null);
  const boxRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (!draft) return;
    setQ(draft);
    boxRef.current?.focus({ preventScroll: true }); // the panel may still be sliding out
    boxRef.current?.select();
    onDraftUsed();
  }, [draft, onDraftUsed]);
  useEffect(() => {
    // follow the answer while the reader is at the bottom; leave them be once they scroll up
    // (and once more on coming back from another tab: hidden, the box had no height to follow)
    const el = scrollRef.current;
    if (el && atBottom && !hidden) el.scrollTop = el.scrollHeight;
  }, [turns, atBottom, hidden]);
  const asked = useRef(false); // something was asked or opened here: the latest chat comes too late
  const shownFor = useRef(0); // counts what the panel was asked to show: a chat that loads late is dropped
  const open = async (id: string) => {
    asked.current = true;
    const mine = ++shownFor.current;
    try {
      const saved = await api.chat(id);
      if (mine !== shownFor.current) return; // something else was opened, asked or started meanwhile
      setChat(saved.id);
      setTitle(saved.title);
      setTurns(restore(saved));
      setAtBottom(true);
    } catch {
      /* gone meanwhile: stay where we are */
    }
  };
  useEffect(() => {
    // back where the last visit left off: the latest chat
    api.chats().then(
      (r) => {
        if (!asked.current && r.chats[0]) open(r.chats[0].id);
      },
      () => undefined,
    );
  }, []);
  useEffect(() => {
    // the box grows with what is typed, up to a third of the panel
    const box = boxRef.current;
    if (!box) return;
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight}px`;
  }, [q]);

  if (!status.consented) {
    return (
      <>
        <div className="picker-bar">{picker}</div>
        <div className="detail">
          <h3>{t("使用问答前请确认", "Before you use Q&A")}</h3>
          <p>{status.what_is_sent}</p>
          <p className="muted">{status.runtime_note}</p>
          <p className="muted">
            agent{t("：", ": ")}
            {status.backend_label}
            {status.runtime.pi_version ? ` ${status.runtime.pi_version}` : ""}
            {status.runtime.source === "local" ? t("（本机）", " (local)") : ""} · {t("模型", "model")} {status.model}.{" "}
            {t("这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。", "This consent is for this repository only and is kept in ~/.trigpoint/config.json.")}
          </p>
          <button className="primary" onClick={() => api.consent().then(onStatus)}>
            {t("我知道了，开启问答和 AI 解释", "Got it, turn on Q&A and AI explanations")}
          </button>
        </div>
      </>
    );
  }
  if (status.runtime.state !== "ready") {
    return (
      <>
        <div className="picker-bar">{picker}</div>
        <RuntimeGate status={status} onStatus={onStatus} />
      </>
    );
  }
  if (!status.logged_in) {
    return (
      <>
        <div className="picker-bar">{picker}</div>
        <div className="detail">
          <h3>{t(`${status.backend_label} 还没有能用的模型`, `${status.backend_label} has no usable model yet`)}</h3>
          <p>{status.login_hint || t(`先在终端登录 ${status.backend_label}。`, `Sign in to ${status.backend_label} in a terminal first.`)}</p>
          <p className="muted small">
            {t(`问答和 AI 解释都用 ${status.backend_label} 自己的登录、默认模型和额度。`, `Q&A and AI explanations use ${status.backend_label}'s own sign-in, default model and quota.`)}
          </p>
          <button onClick={() => api.recheckAgent().then((s) => onStatus(s.agent))}>{t("我已经在终端登录好了", "I have signed in")}</button>
        </div>
      </>
    );
  }

  const running = turns.some((turn) => turn.running);
  const send = async (text = q) => {
    const question = text.trim();
    if (!question || running) return;
    asked.current = true;
    shownFor.current++;
    setQ("");
    setAtBottom(true);
    const idx = turns.length;
    if (!chat) setTitle(question);
    setTurns((ts) => [...ts, { question, focus, segments: [], running: true, stopped: false, started: Date.now(), ended: null }]);
    const update = (f: (turn: Turn) => Turn) => setTurns((ts) => ts.map((turn, i) => (i === idx ? f(turn) : turn)));
    const push = (e: AgentEvent) => {
      if (e.type === "chat") setChat(e.id); // a new chat: the server named it
      update((turn) => ({ ...turn, segments: applyEvent(turn.segments, e), stopped: turn.stopped || (e.type === "done" && !!e.aborted) }));
    };
    try {
      await api.ask(question, focus, chat, push);
    } catch (e) {
      push({ type: "error", message: String(e) });
    }
    update((turn) => ({ ...turn, running: false, ended: Date.now() }));
  };
  const startNew = () => {
    asked.current = true;
    shownFor.current++;
    setChat(null);
    setTitle("");
    setTurns([]);
  };
  const suggestions = [
    ...(focus.length ? [t(`${focusLabel(focus)} 是做什么的？`, `What does ${focusLabel(focus)} do?`)] : []),
    t("这个项目的入口在哪里，启动后发生了什么？", "Where does this project start, and what happens next?"),
    t("主要有哪几块，它们怎么协作？", "What are the main parts, and how do they work together?"),
  ];

  return (
    <div className="ask">
      <ChatBar
        chat={chat}
        title={title || t("新对话", "New chat")}
        locked={running}
        empty={!chat && turns.length === 0}
        onOpen={open}
        onNew={startNew}
        onRenamed={(id, name) => id === chatNow.current && setTitle(name)}
        onDeleted={(id) => id === chatNow.current && startNew()}
      />
      <div
        className="timeline"
        ref={scrollRef}
        onScroll={(e) => {
          const el = e.currentTarget;
          setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 48);
        }}
      >
        {turns.length === 0 ? (
          <div className="chat-empty">
            <h3>{t("问问这个仓库", "Ask about this repository")}</h3>
            <p className="muted">
              {t(
                `${status.backend_label} 会读代码来回答，读过的每一处都按顺序列在回答里。回答里的名字可以点，点了在地图上定位。`,
                `${status.backend_label} reads the code to answer, and lists every place it read, in order. Names in the answer are links to the map.`,
              )}
            </p>
            <div className="suggestions">
              {suggestions.map((s) => (
                <button key={s} onClick={() => send(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        ) : (
          turns.map((turn, i) => <TurnView key={`${turn.started}-${i}`} turn={turn} status={status} onStatus={onStatus} links={links} />)
        )}
      </div>
      <div className="composer">
        {!atBottom && (
          <button
            className="to-bottom"
            title={t("回到最新", "Jump to latest")}
            onClick={() => {
              const el = scrollRef.current;
              if (el) el.scrollTop = el.scrollHeight;
              setAtBottom(true);
            }}
          >
            <ArrowDown />
          </button>
        )}
        <div className="composer-card">
          {focus.length > 0 && (
            <div className="ctx-row">
              <span className="ctx-chip" title={t(`问题会带上地图上选中的：\n${focus.join("\n")}`, `The question goes with what is selected on the map:\n${focus.join("\n")}`)}>
                @ {focusLabel(focus)}
              </span>
            </div>
          )}
          <textarea
            ref={boxRef}
            rows={1}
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
          <div className="composer-foot">
            {picker}
            <span className="foot-actions">
              {running ? (
                <button className="send stop" title={t("停止", "Stop")} onClick={() => api.stopAnswer()}>
                  <StopSquare />
                </button>
              ) : (
                <button className="send" title={t("发送", "Send")} disabled={!q.trim()} onClick={() => send()}>
                  <ArrowUp />
                </button>
              )}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

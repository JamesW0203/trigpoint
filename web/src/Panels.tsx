import { Fragment, useEffect, useRef, useState } from "react";
import { AiNote, Evidence } from "./Ai";
import { api, type AgentEvent, type AgentStatus, type ModuleNode, type Neighbor, type SymbolDetail, type Tier } from "./api";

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

export function ModuleSummary({ mod, onOpen }: { mod: ModuleNode; onOpen: () => void }) {
  const cs = mod.call_sites;
  return (
    <div className="detail">
      <div className="kind">模块</div>
      <h3>{mod.id}</h3>
      <div className="muted mono">{mod.file}</div>
      {mod.doc && <p>{mod.doc}</p>}
      <AiNote text={mod.ai_summary} />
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
        放大进入这个模块 →
      </button>
      <p className="muted small">也可以在地图上双击模块。</p>
    </div>
  );
}

export function SymbolPanel({ id, onPick }: { id: string; onPick: (id: string) => void }) {
  const [d, setD] = useState<SymbolDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setD(null);
    setErr(null);
    api.symbol(id).then(setD, (e) => setErr(String(e)));
  }, [id]);
  if (err) return <div className="detail error">{err}</div>;
  if (!d) return <div className="detail muted">加载中…</div>;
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
      <AiNote text={d.ai_summary} model={d.ai_model} />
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
  focus: string | null;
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

/** Paste a key once; the server saves it to ~/.trigpoint/config.json for every later run. */
export function KeyForm({
  status,
  onStatus,
  onDone,
}: {
  status: AgentStatus;
  onStatus: (s: AgentStatus) => void;
  onDone?: () => void;
}) {
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const save = async (value: string | null) => {
    setBusy(true);
    setErr(null);
    try {
      onStatus(await api.saveKey(value));
      setKey("");
      if (value !== null) onDone?.();
    } catch (e) {
      setErr(String(e instanceof Error ? e.message : e).replace(/^\d+\s*/, ""));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className="key-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (key.trim() && !busy) save(key);
      }}
    >
      <input
        type="password"
        autoComplete="off"
        spellCheck={false}
        placeholder="sk-ant-…"
        value={key}
        onChange={(e) => setKey(e.target.value)}
        aria-label="Anthropic API key"
      />
      <button className="primary" type="submit" disabled={busy || !key.trim()}>
        {busy ? "保存中…" : "保存"}
      </button>
      {err && <p className="error small">{err}</p>}
      <p className="muted small">
        只保存在这台电脑的 ~/.trigpoint/config.json（仅你的账户可读），以后每次启动 trigpoint 自动使用，不用再填。
        {status.key_source === "saved" && (
          <>
            {" "}
            <button type="button" className="link small" disabled={busy} onClick={() => save(null)}>
              删除已保存的 key
            </button>
          </>
        )}
      </p>
      {status.key_source === "env" && (
        <p className="muted small">当前终端设置了环境变量 ANTHROPIC_API_KEY，它会优先于这里保存的 key。</p>
      )}
    </form>
  );
}

const AUTH_ERROR = /401|403|authenticat|api[ _-]?key|x-api-key|unauthori[sz]ed|permission/i;

export function AskPanel({
  status,
  focus,
  onStatus,
  onPick,
}: {
  status: AgentStatus;
  focus: string | null;
  onStatus: (s: AgentStatus) => void;
  onPick: (id: string) => void;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const [keyOpen, setKeyOpen] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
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
          我知道了，开启问答
        </button>
      </div>
    );
  }
  if (status.runtime.state !== "ready") return <RuntimeGate status={status} onStatus={onStatus} />;
  if (!status.has_key) {
    return (
      <div className="detail">
        <h3>{status.backend_label} 还没有能用的模型</h3>
        <p>{status.login_hint || "agent 已就绪。问答使用你自己的 Anthropic API key，在这里填一次就行："}</p>
        <KeyForm status={status} onStatus={onStatus} />
        <p className="muted small">
          也可以在终端运行 trigpoint set-key。想让 Trigpoint 用另一个模型，可以设置 TRIGPOINT_MODEL（例如 openai/gpt-5）。
        </p>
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
              {t.focus && <div className="muted small">关注：{t.focus}</div>}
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
                      {status.backend === "claude-code" && !status.key_source
                        ? "Claude Code 没有登录或登录已失效：在终端运行 claude 登录后再问，或者填一个 API key。"
                        : "模型服务拒绝了这个 API key（可能填错了或已失效）。"}
                      {status.key_source === "env" ? (
                        "它来自环境变量 ANTHROPIC_API_KEY，请在终端里改掉后重启 trigpoint。"
                      ) : (
                        <button className="link small" onClick={() => setKeyOpen(true)}>
                          {status.key_source ? "更换 key" : "填 API key"}
                        </button>
                      )}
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
        {keyOpen && (
          <div className="key-change">
            <div className="composer-bar">
              <strong className="small">更换 API key</strong>
              <button className="link small" onClick={() => setKeyOpen(false)}>
                关闭
              </button>
            </div>
            <KeyForm status={status} onStatus={onStatus} onDone={() => setKeyOpen(false)} />
          </div>
        )}
        <div className="composer-bar">
          <span className="muted small">{focus ? `将带上当前选中：${focus}` : `${status.backend_label} · ${status.model}`}</span>
          <span className="bar-actions">
            {status.key_source === "saved" && !keyOpen && (
              <button className="link small" title="更换或删除已保存的 key" onClick={() => setKeyOpen(true)}>
                key {status.key_hint}
              </button>
            )}
            {turns.length > 0 && (
              <button className="link small" disabled={running} onClick={reset}>
                新对话
              </button>
            )}
          </span>
        </div>
        <textarea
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

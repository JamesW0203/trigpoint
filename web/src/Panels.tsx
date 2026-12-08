import { Fragment, useEffect, useRef, useState } from "react";
import {
  api,
  shortLabel,
  type AgentEvent,
  type AgentStatus,
  type CallSites,
  type FileNode,
  type Language,
  type Neighbor,
  type PackageNode,
  type SymbolDetail,
  type Tier,
} from "./api";

export const TIER_LABEL: Record<Tier, string> = { resolved: "已解析", ambiguous: "多候选", inferred: "AI 推断" };

const LANGUAGE_LABEL: Record<Language, string> = { python: "Python", typescript: "TypeScript", javascript: "JavaScript" };
const KIND_LABEL: Record<string, string> = {
  module: "文件",
  class: "类",
  function: "函数",
  method: "方法",
  object: "对象",
};

const percent = (v: number | null) => (v === null ? "—" : `${(v * 100).toFixed(0)}%`);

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
              {shortLabel(n.id)}
            </button>
            <span className="nbr-meta">
              {n.kind !== "calls" && <span className="muted">{n.kind === "inherits" ? "继承" : n.kind === "imports" ? "导入" : n.kind}</span>}
              {n.n > 1 && <span className="muted">×{n.n}</span>}
              <TierBadge tier={n.tier} />
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function CallSiteFacts({ sites, coverage }: { sites: CallSites; coverage: number | null }) {
  return (
    <>
      <dt>调用点</dt>
      <dd>
        已解析 {sites.resolved} · 多候选 {sites.ambiguous} · 未解析 {sites.unresolved}
        <span className="muted"> · 外部 {sites.external}</span>
      </dd>
      <dt>解析率</dt>
      <dd>{percent(coverage)}</dd>
    </>
  );
}

export function PackageSummary({ pkg, onOpen }: { pkg: PackageNode; onOpen: () => void }) {
  const languages = Object.entries(pkg.languages)
    .map(([l, n]) => `${LANGUAGE_LABEL[l as Language] ?? l} ${n}`)
    .join(" · ");
  return (
    <div className="detail">
      <div className="kind">包</div>
      <h3>{pkg.label}</h3>
      <div className="muted mono">{pkg.id === "." ? "仓库根目录" : pkg.id}</div>
      <dl className="facts">
        <dt>规模</dt>
        <dd>
          {pkg.files} 个文件（{languages}）· {pkg.loc} 行 · {pkg.classes} 个类 · {pkg.functions} 个函数/方法
        </dd>
        {pkg.analyzed_files > 0 ? (
          <CallSiteFacts sites={pkg.call_sites} coverage={pkg.coverage} />
        ) : (
          <>
            <dt>调用</dt>
            <dd className="muted">还没计算。打开这个包时才计算它的调用关系，不花 token。</dd>
          </>
        )}
        {pkg.parse_errors > 0 && (
          <>
            <dt>解析</dt>
            <dd className="error">{pkg.parse_errors} 个文件解析失败</dd>
          </>
        )}
      </dl>
      <button className="primary" onClick={onOpen}>
        打开这个包 →
      </button>
      <p className="muted small">也可以在地图上双击包。</p>
    </div>
  );
}

export function FileSummary({ file, onOpen }: { file: FileNode; onOpen: () => void }) {
  return (
    <div className="detail">
      <div className="kind">文件 · {LANGUAGE_LABEL[file.language]}</div>
      <h3>{file.label}</h3>
      <div className="muted mono">{file.file}</div>
      {file.doc && <p>{file.doc}</p>}
      {file.parse_error && <p className="error">解析失败：{file.parse_error}</p>}
      {file.analysis_error && <p className="error">调用分析失败：{file.analysis_error}</p>}
      <dl className="facts">
        <dt>规模</dt>
        <dd>
          {file.loc} 行 · {file.classes} 个类 · {file.functions} 个函数/方法
        </dd>
        {file.analyzed && <CallSiteFacts sites={file.call_sites} coverage={file.coverage} />}
      </dl>
      <button className="primary" onClick={onOpen}>
        打开这个文件 →
      </button>
      <p className="muted small">也可以在地图上双击文件。</p>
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
  return (
    <div className="detail">
      <div className="kind">
        {KIND_LABEL[d.kind] ?? d.kind} · {LANGUAGE_LABEL[d.language]}
      </div>
      <h3>{d.kind === "module" ? d.file : d.id.split("::")[1]}</h3>
      <div className="muted mono">
        {d.file}:{d.line}
      </div>
      {d.signature && <pre className="sig">{d.signature}</pre>}
      {d.doc && <p>{d.doc}</p>}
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

/** A code id: a source file path, optionally with `::Qualified.name`. */
const CODE_ID = /^[\w@.\-/]+\.(py|[cm]?tsx?|[cm]?jsx?)(::[\w$#.]+)?$/;

/** Render code ids in backticks as links into the map. */
function AnswerText({ text, onPick }: { text: string; onPick: (id: string) => void }) {
  const parts = text.split(/(`[^`\n]+`)/g);
  return (
    <div className="answer">
      {parts.map((p, i) => {
        if (p.startsWith("`") && p.endsWith("`") && p.length > 1) {
          const inner = p.slice(1, -1);
          if (CODE_ID.test(inner)) {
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
    return (
      <div className="detail">
        <h3>agent 运行环境准备失败</h3>
        <p className="error">{status.runtime.detail}</p>
        <p className="muted">可以点重试，或在终端运行 trigpoint setup-agent 查看详细输出。已经装了 Node ≥ 22.19 的话，也可以用环境变量 TRIGPOINT_NODE 指定它。</p>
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
          agent：pi {status.runtime.pi_version} · 模型 {status.model}。这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。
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
        <h3>还差一个模型 API key</h3>
        <p>agent 已就绪。问答使用你自己的 key，在终端里运行：</p>
        <pre className="sig">trigpoint set-key</pre>
        <p className="muted">
          或者设置环境变量 ANTHROPIC_API_KEY 后重启 trigpoint。想用其他模型服务商，可以设置 TRIGPOINT_MODEL（例如 openai/gpt-5）和对应的 key。
        </p>
        <button onClick={() => api.status().then((s) => onStatus(s.agent))}>我已经设置好了</button>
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
                  {s.text}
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
          <span className="muted small">{focus ? `将带上当前选中：${focus}` : `pi · ${status.model}`}</span>
          {turns.length > 0 && (
            <button className="link small" disabled={running} onClick={reset}>
              新对话
            </button>
          )}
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

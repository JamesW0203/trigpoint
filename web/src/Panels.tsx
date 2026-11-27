import { Fragment, useEffect, useRef, useState } from "react";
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
  const kindLabel = { module: "模块", class: "类", function: "函数", method: "方法" }[d.kind] ?? d.kind;
  return (
    <div className="detail">
      <div className="kind">{kindLabel}</div>
      <h3>{d.id}</h3>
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

interface Turn {
  question: string;
  focus: string | null;
  events: AgentEvent[];
  running: boolean;
}

const TOOL_LABEL: Record<string, string> = {
  search_symbols: "搜索符号",
  get_symbol: "读取符号源码",
  read_file: "读取文件片段",
  module_dependencies: "查看模块依赖",
};

function toolSummary(e: Extract<AgentEvent, { type: "tool" }>) {
  const v = e.input;
  const arg = (v.qualname ?? v.query ?? v.module ?? v.path ?? "") as string;
  const range = e.name === "read_file" ? ` ${v.start_line ?? 1}-${v.end_line ?? ""}` : "";
  return `${TOOL_LABEL[e.name] ?? e.name} ${arg}${range}`;
}

/** Render `qualified.names` in backticks as links into the map. */
function AnswerText({ text, onPick }: { text: string; onPick: (id: string) => void }) {
  const parts = text.split(/(`[^`\n]+`)/g);
  return (
    <div className="answer">
      {parts.map((p, i) => {
        if (p.startsWith("`") && p.endsWith("`")) {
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
  useEffect(() => endRef.current?.scrollIntoView({ block: "end" }), [turns]);

  if (!status.has_key) {
    return (
      <div className="detail">
        <h3>还没有配置 API key</h3>
        <p>代码地图不需要 key 就能用。问答使用你自己的 Anthropic API key，在终端里运行：</p>
        <pre className="sig">trigpoint set-key</pre>
        <p className="muted">或者设置环境变量 ANTHROPIC_API_KEY，然后重启 trigpoint。</p>
      </div>
    );
  }
  if (!status.consented) {
    return (
      <div className="detail">
        <h3>使用问答前请确认</h3>
        <p>{status.what_is_sent}</p>
        <p className="muted">模型：{status.model}。这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。</p>
        <button className="primary" onClick={() => api.consent().then(onStatus)}>
          我知道了，开启问答
        </button>
      </div>
    );
  }

  const running = turns.some((t) => t.running);
  const send = async () => {
    const question = q.trim();
    if (!question || running) return;
    setQ("");
    const idx = turns.length;
    setTurns((ts) => [...ts, { question, focus, events: [], running: true }]);
    const push = (e: AgentEvent) =>
      setTurns((ts) => ts.map((t, i) => (i === idx ? { ...t, events: [...t.events, e] } : t)));
    try {
      await api.ask(question, focus, push);
    } catch (e) {
      push({ type: "error", message: String(e) });
    }
    setTurns((ts) => ts.map((t, i) => (i === idx ? { ...t, running: false } : t)));
  };

  return (
    <div className="ask">
      <div className="turns">
        {turns.length === 0 && (
          <div className="muted empty">
            问一个关于这个仓库的问题，比如“请求是怎么从入口走到数据库的？”。agent 每次读取的代码都会列在回答上方。
          </div>
        )}
        {turns.map((t, i) => (
          <div className="turn" key={i}>
            <div className="q">
              {t.question}
              {t.focus && <div className="muted small">关注：{t.focus}</div>}
            </div>
            <div className="tools">
              {t.events
                .filter((e) => e.type === "tool")
                .map((e, j) => (
                  <div className="tool" key={j} title={JSON.stringify((e as { input: unknown }).input)}>
                    ↳ {toolSummary(e as Extract<AgentEvent, { type: "tool" }>)}
                  </div>
                ))}
            </div>
            {t.events.map((e, j) =>
              e.type === "text" ? (
                <AnswerText key={j} text={e.text} onPick={onPick} />
              ) : e.type === "error" ? (
                <div key={j} className="error">
                  {e.message}
                </div>
              ) : null,
            )}
            {t.running && <div className="muted small thinking">思考中…</div>}
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <div className="composer">
        {focus && <div className="muted small">将带上当前选中：{focus}</div>}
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

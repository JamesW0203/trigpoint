import { type ReactNode, useEffect, useRef, useState } from "react";
import { api, type AiEvidence, type AiStatus } from "./api";

/* AI output is always labelled as such: a purple "AI" tag, the model that wrote it, and for
   inferred edges the exact line of code it rests on, so it can be checked. */

const money = (v: number | null | undefined) =>
  v == null ? "—" : v < 0.01 ? "<$0.01" : `$${v.toFixed(2)}`;

export function AiNote({ text, model, label = "AI 摘要" }: { text?: string; model?: string; label?: string }) {
  if (!text) return null;
  return (
    <div className="ai-note" title={model ? `由 ${model} 生成，可能有误` : "AI 生成，可能有误"}>
      <span className="ai-tag">{label}</span>
      {text}
    </div>
  );
}

const LINK_KIND: Record<string, string> = {
  callback: "回调",
  dispatch: "动态分派",
  event: "事件",
  registry: "注册表",
  http: "HTTP",
  other: "其他",
};

export function Evidence({ items, onPick }: { items: AiEvidence[]; onPick: (id: string) => void }) {
  return (
    <ul className="evidence">
      {items.map((e, i) => (
        <li key={i}>
          <div className="mono small">
            <span className="muted">
              {e.file ?? e.module}:{e.line}
            </span>{" "}
            {e.code}
          </div>
          <div className="small">
            {e.type === "pick" ? (
              <>
                静态分析按名字找到 {e.candidates?.length ?? 0} 个候选，AI 选了这个
                {e.confidence === "medium" && "（把握一般）"}
              </>
            ) : (
              <>没有直接调用，AI 认为这里有{LINK_KIND[e.kind ?? "other"] ?? e.kind}依赖</>
            )}
            {e.reason && <>：{e.reason}</>}
          </div>
          {e.type === "pick" && (e.candidates?.length ?? 0) > 1 && (
            <div className="small muted">
              其他候选：
              {e.candidates!.map((c) => (
                <button key={c} className="link small" onClick={() => onPick(c)}>
                  {c}
                </button>
              ))}
            </div>
          )}
        </li>
      ))}
    </ul>
  );
}

/** Header chip: turn the AI layer on (after saying what is sent and what it costs), follow a run, pause/resume. */
export function AiChip({
  ai,
  onStatus,
  keyForm,
}: {
  ai: AiStatus;
  onStatus: (a: AiStatus) => void;
  /** the Q&A panel's key form: the AI layer uses the same saved Anthropic key */
  keyForm: (done: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [plan, setPlan] = useState<AiStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    setErr(null);
    api.aiPlan().then(setPlan, (e) => setErr(String(e)));
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);

  if (!ai.available) return null;
  const act = (fn: () => Promise<AiStatus>) => () =>
    fn().then(
      (s) => {
        onStatus(s);
        setOpen(false);
      },
      (e) => setErr(String(e)),
    );

  let chip: { cls: string; text: string };
  if (!ai.enabled) chip = { cls: "off", text: "开启 AI 解释" };
  else if (ai.state === "running")
    chip = { cls: "busy", text: ai.progress.total ? `AI 解释 ${ai.progress.done}/${ai.progress.total}` : ai.detail || "AI 解释中" };
  else if (ai.state === "no_key" || !ai.has_key) chip = { cls: "err", text: "AI 解释需要模型登录" };
  else if (ai.state === "error") chip = { cls: "err", text: "AI 解释失败" };
  else if (ai.state === "paused") chip = { cls: "ok warn", text: "AI 解释已暂停" };
  else chip = { cls: "ok", text: "AI 解释" };

  const p = plan ?? ai;
  const run = ai.last_run;
  return (
    <div className="ai-chip" ref={ref}>
      <button className={`precise ai ${chip.cls}`} onClick={() => setOpen((o) => !o)}>
        {chip.cls === "busy" && <i className="spinner" />}
        {chip.text}
      </button>
      {open && (
        <div className="ai-pop">
          <p>
            用 AI 给目录起名、给模块和主要函数写一句话摘要，并在静态分析确定不了的地方补上<b className="inferred-word">推断边</b>
            （点线，附上依据的代码行，可以核对）。静态分析的边不会被改动。
          </p>
          <p className="muted small">{ai.what_is_sent}</p>
          <dl className="facts">
            <dt>模型</dt>
            <dd>
              {ai.model}
              {ai.backend && <span className="muted">（经 {ai.backend}）</span>}
            </dd>
            <dt>待解释</dt>
            <dd>
              {plan ? `${p.pending.modules} 个模块、${p.pending.groups} 个目录` : "计算中…"}
              {plan && p.pending.est_usd != null && p.pending.modules + p.pending.groups > 0 && (
                <span className="muted">，预计约 {money(p.pending.est_usd)}</span>
              )}
            </dd>
            <dt>预算</dt>
            <dd>
              {ai.budget_usd == null ? (
                <>
                  不设上限<span className="muted">：花费和额度由你的 {ai.backend || "agent"} 自己管；想让 Trigpoint 到某个金额就暂停，设 TRIGPOINT_AI_BUDGET</span>
                </>
              ) : (
                <>
                  每次最多 {money(ai.budget_usd)}，超出就暂停<span className="muted">（TRIGPOINT_AI_BUDGET）</span>
                  {!ai.priced && (
                    <div className="muted small">不知道 {ai.model} 的价格：预算按 agent 报告的花费算，报告不了的按已知最贵的模型（每百万 token $8 / $40）折算，包月套餐会比实际偏高。</div>
                  )}
                </>
              )}
            </dd>
            {run && (
              <>
                <dt>上次</dt>
                <dd>
                  {run.modules} 个模块、{run.groups} 个目录，{run.calls} 次调用，{money(run.cost_usd)}，{run.seconds}s
                  {run.failed > 0 && <span className="error">，{run.failed} 个失败</span>}
                </dd>
              </>
            )}
          </dl>
          {ai.detail && ai.state !== "running" && <p className={ai.state === "error" ? "error small" : "muted small"}>{ai.detail}</p>}
          {ai.errors.length > 0 && ai.state !== "running" && (
            <ul className="muted small ai-errors">
              {ai.errors.map((e, i) => (
                <li key={i}>{e}</li>
              ))}
            </ul>
          )}
          {err && <p className="error small">{err}</p>}
          <div className="ai-actions">
            {!ai.has_key ? (
              <div className="ai-key">
                <p className="small">{ai.login_hint || "需要你自己的模型 API key（和问答共用，只填一次）："}</p>
                {keyForm(() => api.aiPlan().then(onStatus, () => undefined))}
                <button
                  className="link small"
                  onClick={() => api.recheckAgent().then(() => api.aiPlan()).then(onStatus, () => undefined)}
                >
                  我已经在终端登录好了
                </button>
              </div>
            ) : !ai.enabled ? (
              <button className="primary" onClick={act(api.aiEnable)}>
                开启并开始
              </button>
            ) : ai.state === "running" ? (
              <button onClick={act(api.aiStop)}>停止</button>
            ) : (
              (ai.state === "paused" || ai.state === "error" || (plan && p.pending.modules + p.pending.groups > 0)) && (
                <button className="primary" onClick={act(api.aiRun)}>
                  {ai.state === "paused" ? "继续" : ai.state === "error" ? "重试" : "补齐"}
                </button>
              )
            )}
            {ai.enabled && (
              <button className="link small" onClick={act(api.aiDisable)}>
                关闭 AI 解释
              </button>
            )}
          </div>
          <p className="muted small">只有内容变化的文件会重新发送；结果缓存在 ~/.trigpoint，关闭后再开启不会重复花钱。</p>
        </div>
      )}
    </div>
  );
}

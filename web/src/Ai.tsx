import { useEffect, useRef, useState } from "react";
import { api, type AgentStatus, type AiEvidence, type AiNoteRow, type AiResult, type AiStatus } from "./api";

/* AI output is always labelled as such: a purple "AI" tag, the model that wrote it, and for
   inferred edges the exact line of code it rests on, so it can be checked. */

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

/** The AI part of a detail panel. Asks for the explanation of what `id` belongs to (its module, or the
 * directory) when the panel opens: cached answers come back at once, new ones land while the map stays
 * fully usable. Nothing else on the map waits for it. */
export function AiBox({
  id,
  ai,
  agent,
  onAgent,
  onDone,
  known,
}: {
  id: string;
  /** what the page already shows for it (from the map or an earlier answer): shown until the answer is in */
  known?: AiNoteRow;
  ai: AiStatus;
  agent: AgentStatus;
  onAgent: (s: AgentStatus) => void;
  /** `fresh`: it was written just now (not read from the cache), so views showing it may refetch */
  onDone: (r: AiResult, fresh: boolean) => void;
}) {
  const [res, setR] = useState<AiResult | null>(null);
  let r = res;
  const [err, setErr] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const done = useRef(onDone);
  done.current = onDone;

  useEffect(() => {
    if (!ai.available) return;
    let stopped = false;
    let timer: number | undefined;
    let waited = false;
    setR(null);
    setErr(null);
    const go = (again: boolean) =>
      api.aiExplain(id, again).then(
        (res) => {
          if (stopped) return;
          setR(res);
          if (res.state === "running") {
            waited = true;
            timer = window.setTimeout(() => go(false), 1500);
          } else if (res.state === "done") done.current(res, waited);
        },
        (e) => !stopped && setErr(String(e)),
      );
    // a short pause first, so clicking across the map on the way somewhere sends nothing
    timer = window.setTimeout(() => go(retry > 0), retry > 0 ? 0 : 450);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [id, retry, ai.available, agent.consented]);

  if (!ai.available || r?.state === "off") return null;
  if (err) return <div className="ai-box error small">{err}</div>;
  const group = id.startsWith("pkg:");
  if ((!r || r.state === "running") && (known?.summary || (group && known?.title))) {
    // no "loading" for what is already known; a newer answer replaces it when it lands
    r = { id, target: id, kind: group ? "group" : "module", state: "done", notes: { [id]: known } };
  }
  if (!r || r.state === "running") {
    return (
      <div className="ai-box pending">
        <span className="ai-tag">AI</span>
        <i className="spinner" />
        {r?.detail || (group ? "正在起名…" : "正在读这段代码…")}
      </div>
    );
  }
  if (r.state === "consent") {
    return (
      <div className="ai-box">
        <p className="small">{ai.what_is_sent}</p>
        {ai.runtime_note && <p className="muted small">{ai.runtime_note}</p>}
        <p className="muted small">和问答共用一个确认，只针对当前仓库；花费和额度算在 {ai.backend || "agent"} 自己的账号或套餐上。</p>
        <button className="primary" onClick={() => api.consent().then(onAgent)}>
          允许发送，开始解释
        </button>
      </div>
    );
  }
  if (r.state === "no_login" || r.state === "error") {
    return (
      <div className="ai-box">
        <p className={r.state === "error" ? "error small" : "small"}>
          {r.state === "error" ? `AI 解释失败：${r.detail}` : r.detail || `先登录 ${ai.backend || "agent"}（和问答共用同一个登录）`}
        </p>
        {r.state === "no_login" ? (
          <button
            className="link small"
            onClick={() =>
              api.recheckAgent().then((s) => {
                onAgent(s.agent);
                setRetry((n) => n + 1);
              })
            }
          >
            我已经在终端登录好了
          </button>
        ) : (
          <button className="link small" onClick={() => setRetry((n) => n + 1)}>
            重试
          </button>
        )}
      </div>
    );
  }
  const note = r.notes?.[id];
  if (group) {
    return note?.title ? (
      <AiNote label="AI 昵称" model={note.model} text={note.summary ? `${note.title}：${note.summary}` : note.title} />
    ) : (
      <div className="ai-box muted small">AI 没有给这个目录起名。</div>
    );
  }
  return (
    <>
      {note?.summary ? (
        <AiNote text={note.summary} model={note.model} />
      ) : (
        <div className="ai-box muted small">
          {id === r.target ? "AI 没有写出这个模块的摘要。" : "这个符号太短，AI 没有单独写摘要；模块的摘要在模块详情里。"}
        </div>
      )}
      {id === r.target && (r.edges ?? 0) > 0 && (
        <p className="small inferred-word">AI 在这个模块里补了 {r.edges} 条推断边（紫色点线），放大到函数级，鼠标移到块上或选中它就能看到。</p>
      )}
    </>
  );
}

import { useEffect, useRef, useState } from "react";
import { api, type AgentStatus, type AiEvidence, type AiNoteRow, type AiResult, type AiStatus } from "./api";
import { ConsentTerms } from "./Consent";
import { t } from "./i18n";

/* AI output is always labelled as such: a purple "AI" tag, the model that wrote it, and for
   inferred edges the exact line of code it rests on, so it can be checked. */

export function AiNote({ text, model, label }: { text?: string; model?: string; label?: string }) {
  if (!text) return null;
  return (
    <div className="ai-note" title={model ? t(`由 ${model} 生成，可能有误`, `Written by ${model}; may be wrong`) : t("AI 生成，可能有误", "Written by AI; may be wrong")}>
      <span className="ai-tag">{label ?? t("AI 摘要", "AI summary")}</span>
      {text}
    </div>
  );
}

const linkKind = (kind: string) =>
  ({
    callback: t("回调", "callback"),
    dispatch: t("动态分派", "dynamic dispatch"),
    event: t("事件", "event"),
    registry: t("注册表", "registry"),
    http: "HTTP",
    other: t("其他", "other"),
  })[kind] ?? kind;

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
                {t(
                  `静态分析按名字找到 ${e.candidates?.length ?? 0} 个候选，AI 选了这个`,
                  `Static analysis found ${e.candidates?.length ?? 0} candidates by name; AI picked this one`,
                )}
                {e.confidence === "medium" && t("（把握一般）", " (fairly sure)")}
              </>
            ) : (
              <>{t(`没有直接调用，AI 认为这里有${linkKind(e.kind ?? "other")}依赖`, `No direct call; AI sees a ${linkKind(e.kind ?? "other")} dependency here`)}</>
            )}
            {e.reason && <>{t("：", ": ")}{e.reason}</>}
          </div>
          {e.type === "pick" && (e.candidates?.length ?? 0) > 1 && (
            <div className="small muted">
              {t("其他候选：", "Other candidates: ")}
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
        {r?.detail || (group ? t("正在起名…", "Naming it…") : t("正在读这段代码…", "Reading this code…"))}
      </div>
    );
  }
  if (r.state === "consent") {
    return (
      <div className="ai-box">
        {/* one consent for both: what the Q&A sends too, its user's own instructions included */}
        <ConsentTerms
          agent={agent}
          full={[
            ai.what_is_sent,
            agent.what_is_sent,
            ai.runtime_note,
            t(`花费和额度算在 ${ai.backend || "agent"} 自己的账号或套餐上。`, `Cost and quota go to ${ai.backend || "the agent"}'s own account or plan.`),
          ]}
        />
        <button className="primary" onClick={() => api.consent().then(onAgent)}>
          {t("同意并开启问答和 AI 解释", "Agree and turn on Q&A and AI explanations")}
        </button>
      </div>
    );
  }
  if (r.state === "no_login" || r.state === "error") {
    return (
      <div className="ai-box">
        <p className={r.state === "error" ? "error small" : "small"}>
          {r.state === "error"
            ? t(`AI 解释失败：${r.detail}`, `AI explanation failed: ${r.detail}`)
            : r.detail || t(`先登录 ${ai.backend || "agent"}（和问答共用同一个登录）`, `Sign in to ${ai.backend || "the agent"} first (the same sign-in as Q&A)`)}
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
            {t("我已经在终端登录好了", "I have signed in")}
          </button>
        ) : (
          <button className="link small" onClick={() => setRetry((n) => n + 1)}>
            {t("重试", "Retry")}
          </button>
        )}
      </div>
    );
  }
  const note = r.notes?.[id];
  if (group) {
    return note?.title ? (
      <AiNote label={t("AI 昵称", "AI name")} model={note.model} text={note.summary ? `${note.title}${t("：", ": ")}${note.summary}` : note.title} />
    ) : (
      <div className="ai-box muted small">{t("AI 没有给这个目录起名。", "AI gave this folder no name.")}</div>
    );
  }
  return (
    <>
      {note?.summary ? (
        <AiNote text={note.summary} model={note.model} />
      ) : (
        <div className="ai-box muted small">
          {id === r.target
            ? t("AI 没有写出这个模块的摘要。", "AI wrote no summary for this module.")
            : t("太短，没有单独的摘要。", "Too short for a summary of its own.")}
        </div>
      )}
      {id === r.target && (r.edges ?? 0) > 0 && (
        <p className="small inferred-word">
          {t(
            `AI 补了 ${r.edges} 条推断边，在函数级可以看到。`,
            `AI added ${r.edges} inferred edges, shown at the function level.`,
          )}
        </p>
      )}
    </>
  );
}

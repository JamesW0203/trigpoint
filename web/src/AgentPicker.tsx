import { useEffect, useState } from "react";
import { api, type AgentCatalogReply, type AgentStatus } from "./api";
import { t } from "./i18n";

const OTHER = "\u0000other"; // the "type a model id" entry of the model list

/** The efforts a model takes: its own list when the agent gives one, else the agent's. */
export function effortsFor(reply: AgentCatalogReply | null, model: string | null): string[] {
  if (!reply) return [];
  const m = reply.catalog.models.find((x) => x.id === model);
  return m?.efforts?.length ? m.efforts : reply.catalog.efforts;
}

/** The effort used when none is picked, in words: the model's or the agent's default. */
export function defaultEffort(reply: AgentCatalogReply | null, model: string | null): string {
  if (!reply) return "";
  const m = reply.catalog.models.find((x) => x.id === model);
  return m?.default_effort || reply.catalog.default_effort || "";
}

/**
 * Agent, model and effort for this session, in the Q&A composer: which coding agent answers
 * (pi, Claude Code, Codex), with which of its models and how hard it thinks. A change applies
 * at once, to the Q&A and the AI explanations; the conversation starts over.
 */
export function AgentPicker({
  status,
  onStatus,
  onSwitched,
}: {
  status: AgentStatus;
  onStatus: (s: AgentStatus) => void;
  /** the agent, model or effort changed: the conversation was ended */
  onSwitched: () => void;
}) {
  const [reply, setReply] = useState<AgentCatalogReply | null>(null);
  const [typing, setTyping] = useState(false);
  const [custom, setCustom] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const backend = status.backend;
  const loggedIn = status.logged_in;
  useEffect(() => {
    // the models an agent lists depend on its login: ask again once it has one
    let live = true;
    api.agentCatalog(backend).then(
      (r) => live && setReply(r),
      () => live && setReply(null),
    );
    return () => {
      live = false;
    };
  }, [backend, loggedIn]);

  const choose = async (name: string, model: string | null, effort: string | null) => {
    setBusy(true);
    setError("");
    try {
      const r = await api.chooseAgent(name, model, effort);
      onStatus(r.agent);
      onSwitched();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const switchAgent = async (name: string) => {
    // back to what was picked for that agent last time
    setBusy(true); // asking a pi or Codex for its models can take a moment: no second pick meanwhile
    let r: AgentCatalogReply;
    try {
      r = await api.agentCatalog(name);
    } catch (e) {
      setError(String(e)); // don't switch: it would forget the model and effort picked for it
      setBusy(false);
      return;
    }
    await choose(name, r.chosen.model, r.chosen.effort);
  };

  const model = status.chosen_model;
  const models = reply?.catalog.models ?? [];
  const listed = model === null || models.some((m) => m.id === model);
  const inUse = model ?? status.default_model; // the default model, when the agent says which it is
  const efforts = effortsFor(reply, inUse);
  const pickedEffort = status.chosen_effort;
  const effort = pickedEffort && efforts.includes(pickedEffort) ? pickedEffort : "";
  const named = status.default_model;
  const defaultLabel = named ? t(`默认（${named}）`, `Default (${named})`) : t("默认模型", "Default model");
  const dflt = defaultEffort(reply, inUse);
  const off = busy; // switching mid-answer is fine: that answer stops

  return (
    <div className="agent-picker" title={t("这个会话由哪个 agent、用哪个模型、多大思考强度来回答", "Which agent answers in this session, with which model and how much reasoning")}>
      <select aria-label={t("agent", "Agent")} value={backend} disabled={off} onChange={(e) => switchAgent(e.target.value)}>
        {status.backends.map((b) => (
          <option key={b.name} value={b.name}>
            {b.label}
          </option>
        ))}
      </select>
      {typing ? (
        <input
          autoFocus
          className="model-input"
          value={custom}
          placeholder={backend === "pi" ? "provider/model" : t("模型 id", "model id")}
          onChange={(e) => setCustom(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              setTyping(false);
              if (custom.trim()) choose(backend, custom.trim(), pickedEffort);
            } else if (e.key === "Escape") setTyping(false);
          }}
          onBlur={() => setTyping(false)}
        />
      ) : (
        <select
          aria-label={t("模型", "Model")}
          value={model ?? ""}
          disabled={off}
          onChange={(e) => {
            if (e.target.value === OTHER) {
              setCustom(model ?? "");
              setTyping(true);
            } else {
              const next = e.target.value || null;
              // an effort the new model doesn't take goes back to its default
              const takes = effortsFor(reply, next ?? status.default_model).includes(pickedEffort ?? "");
              choose(backend, next, takes ? pickedEffort : null);
            }
          }}
        >
          <option value="">{defaultLabel}</option>
          {models.map((m) => (
            <option key={m.id} value={m.id}>
              {m.label}
            </option>
          ))}
          {!listed && model && <option value={model}>{model}</option>}
          <option value={OTHER}>{t("其他模型…", "Other model…")}</option>
        </select>
      )}
      <select
        aria-label={t("思考强度", "Effort")}
        value={effort}
        disabled={off || efforts.length === 0}
        onChange={(e) => choose(backend, model, e.target.value || null)}
      >
        <option value="">{dflt ? t(`默认（${dflt}）`, `Default (${dflt})`) : t("默认强度", "Default effort")}</option>
        {efforts.map((x) => (
          <option key={x} value={x}>
            {x}
          </option>
        ))}
      </select>
      {error && <div className="error small">{error}</div>}
    </div>
  );
}

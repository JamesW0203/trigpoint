import type { AgentStatus } from "./api";
import { t } from "./i18n";

/** What turning the agent on means: the points to weigh, then the server's full text (`full`) folded. */
export function ConsentTerms({ agent, full }: { agent: AgentStatus; full: string[] }) {
  const installsPi = agent.backend === "pi" && agent.runtime.source !== "local" && agent.runtime.state !== "ready";
  return (
    <>
      <ul className="terms">
        <li>
          {t(
            `会发给 ${agent.backend_label} 的模型服务商：你的问题、agent 读到的代码、你选中的模块，以及你和仓库给它的说明（如 CLAUDE.md）和它的记忆。`,
            `Sent to ${agent.backend_label}'s model provider: your questions, the code the agent reads, the modules you select, your own and the repository's instructions for it (such as CLAUDE.md), and its memory.`,
          )}
        </li>
        <li>{t("agent 自己不能改文件，也不能运行命令。", "The agent itself cannot change files or run commands.")}</li>
        <li>
          <strong>
            {t(
              "你给它配好的连接（如 Jira）可以直接写入，不会逐次问你，仓库里的说明文件也可能引导它去写。只在信得过的仓库里开启。",
              "Connections you set up for it (such as Jira) can write without asking each time, and a repository's instruction files may lead it to. Turn this on only in repositories you trust.",
            )}
          </strong>
        </li>
        {installsPi && <li>{t("电脑上没有 pi，第一次会下载约 200 MB。", "There is no pi on this computer: the first use downloads about 200 MB.")}</li>}
      </ul>
      <details className="fold">
        <summary>{t("完整说明", "Full terms")}</summary>
        {full.filter(Boolean).map((paragraph) => (
          <p key={paragraph}>{paragraph}</p>
        ))}
        <p>{t("这个确认只针对当前仓库，记录在 ~/.trigpoint/config.json。", "This consent is for this repository only and is kept in ~/.trigpoint/config.json.")}</p>
      </details>
    </>
  );
}

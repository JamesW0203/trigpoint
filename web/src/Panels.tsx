import { Fragment, type ReactNode, useEffect, useState } from "react";
import { Evidence } from "./Ai";
import {
  api,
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
import { mostUsedFiles } from "./dependents";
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
  }, [id, rev]); // rev: new AI edges landed, or code was edited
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
        <FileList rows={largestFiles(mods, 6)} onPick={onPick} />
      </section>
    </div>
  );
}

/** Nothing selected: where to start reading, and how to work the map, folded. */
export function StartPanel({ overview, keep, onPick }: { overview: Overview; keep: (file: ModuleNode) => boolean; onPick: (id: string) => void }) {
  const used = mostUsedFiles(overview, keep).slice(0, 6);
  return (
    <div className="detail start">
      {used.length > 0 && (
        <section>
          <h4>{t("被用得最多的文件", "Most used files")}</h4>
          <FileList rows={used.map(({ file, users }) => ({ file, note: t(`${users} 个文件在用`, `used by ${users}`) }))} onPick={onPick} />
        </section>
      )}
      <section>
        <h4>{t("最大的文件", "Largest files")}</h4>
        <FileList rows={largestFiles(overview.nodes.filter(keep), 6)} onPick={onPick} />
      </section>
      <details className="fold">
        <summary>{t("操作方法", "Controls")}</summary>
        <dl className="keys">
          {[
            [t("双指捏合，⌘/Ctrl 滚轮", "Pinch, ⌘/Ctrl wheel"), t("缩放，过刻度换一级", "zoom; past a mark, change level")],
            [t("单击", "Click"), t("看详情", "details")],
            [t("双击", "Double-click"), t("进入下一级", "go a level deeper")],
            [t("在选中的块上滚动", "Scroll over a selected block"), t("看块里放不下的内容", "see what does not fit in it")],
            [t("拖动空白处", "Drag empty space"), t("框选", "select a box")],
            [t("⇧ 单击", "⇧ click"), t("加入或移出选区", "add to or remove from the selection")],
            [t("拖动选中的块", "Drag selected blocks"), t("一起移动", "move them together")],
            [t("右键", "Right-click"), t("更多操作", "more actions")],
            ["L", t("固定层级", "lock the level")],
            ["Esc", t("清空选区", "clear the selection")],
          ].map(([key, action]) => (
            <Fragment key={key}>
              <dt>{key}</dt>
              <dd>{action}</dd>
            </Fragment>
          ))}
        </dl>
      </details>
    </div>
  );
}

const largestFiles = (files: ModuleNode[], count: number) =>
  [...files].sort((a, b) => b.loc - a.loc).slice(0, count).map((file) => ({ file, note: t(`${file.loc} 行`, `${file.loc} lines`) }));

function FileList({ rows, onPick }: { rows: { file: ModuleNode; note: string }[]; onPick: (id: string) => void }) {
  return (
    <ul className="nbrs">
      {rows.map(({ file, note }) => (
        <li key={file.id}>
          <button className="link" onClick={() => onPick(file.id)} title={file.doc || file.main.join(t("、", ", "))}>
            {file.file}
          </button>
          <span className="muted">{note}</span>
        </li>
      ))}
    </ul>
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
    </div>
  );
}

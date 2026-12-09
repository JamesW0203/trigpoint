import { useEffect, useMemo, useRef, useState } from "react";
import { api, type BranchInfo, type ChangeStatus, type ComparisonInfo, type PullRequestInfo, type WorkspaceInfo } from "./api";
import { ancestors, buildTree, changeLabel, treeChanges, type TreeNode } from "./changes";
import { t } from "./i18n";

const LETTER: Record<ChangeStatus, string> = { added: "A", modified: "M", deleted: "D" };

function ago(unix: number): string {
  const s = Date.now() / 1000 - unix;
  if (s < 3600) { const n = Math.max(1, Math.round(s / 60)); return t(`${n} 分钟前`, `${n} min ago`); }
  if (s < 86400) { const n = Math.round(s / 3600); return t(`${n} 小时前`, `${n} h ago`); }
  if (s < 86400 * 60) { const n = Math.round(s / 86400); return t(`${n} 天前`, `${n} days ago`); }
  const n = Math.round(s / 86400 / 30);
  return t(`${n} 个月前`, `${n} months ago`);
}

/* ---- a filterable list in a popover, like VS Code's quick pick ---------------------------- */

interface PickItem {
  key: string;
  label: string;
  detail?: string;
  hint?: string;
  current?: boolean;
  group?: string;
}

function QuickPick({ placeholder, items, error, onPick, onClose }: {
  placeholder: string;
  /** null while loading */
  items: PickItem[] | null;
  error: string | null;
  onPick: (key: string) => void;
  onClose: () => void;
}) {
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const shown = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean);
    return (items ?? []).filter((it) => words.every((w) => `${it.label} ${it.detail ?? ""}`.toLowerCase().includes(w))).slice(0, 300);
  }, [items, q]);
  useEffect(() => setActive(0), [q]);
  useEffect(() => {
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && onClose();
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [onClose]);
  useEffect(() => box.current?.querySelector(".qp-item.on")?.scrollIntoView({ block: "nearest" }), [active]);
  return (
    <div className="quickpick" ref={box}>
      <input
        autoFocus
        placeholder={placeholder}
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") onClose();
          else if (e.key === "ArrowDown") setActive((a) => Math.min(a + 1, shown.length - 1));
          else if (e.key === "ArrowUp") setActive((a) => Math.max(a - 1, 0));
          else if (e.key === "Enter" && shown[active]) onPick(shown[active].key);
          else return;
          e.preventDefault();
        }}
      />
      {error ? (
        <div className="qp-note error">{error}</div>
      ) : items === null ? (
        <div className="qp-note muted">{t("加载中…", "Loading…")}</div>
      ) : !shown.length ? (
        <div className="qp-note muted">{t("没有匹配的", "No matches")}</div>
      ) : (
        <ul>
          {shown.map((it, i) => (
            <li key={it.key}>
              {it.group && it.group !== shown[i - 1]?.group && <div className="qp-group">{it.group}</div>}
              <button className={`qp-item ${i === active ? "on" : ""}`} onMouseEnter={() => setActive(i)} onClick={() => onPick(it.key)}>
                <span className="qp-label">
                  {it.current && <span className="qp-current">✓</span>}
                  {it.label}
                  {it.hint && <small>{it.hint}</small>}
                </span>
                {it.detail && <span className="qp-detail">{it.detail}</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/* ---- the sidebar ---------------------------------------------------------------------------- */

type Picker = "branch" | "compare-branch" | "compare-pr" | null;

interface Props {
  workspace: WorkspaceInfo | null;
  comparison: ComparisonInfo | undefined;
  /** what the comparison is called: "PR #12 …" or "对比 main" */
  compareLabel: string | null;
  /** a branch switch or PR checkout in progress */
  busy: string | null;
  /** the paths of what is selected, on the map or here: highlighted and revealed */
  selectedPaths: string[];
  onOpen: (path: string, dir: boolean) => void;
  onSwitchBranch: (name: string) => void;
  onCompare: (base: string, label: string) => void;
  onOpenPullRequest: (pr: PullRequestInfo) => void;
  onStopCompare: () => void;
}

export function Explorer(props: Props) {
  const { workspace, comparison, compareLabel, busy, selectedPaths, onOpen } = props;
  const [picker, setPicker] = useState<Picker>(null);
  const [branches, setBranches] = useState<BranchInfo[] | null>(null);
  const [prs, setPrs] = useState<PullRequestInfo[] | null>(null);
  const [pickError, setPickError] = useState<string | null>(null);
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const rows = useRef(new Map<string, HTMLButtonElement>());

  const open = (p: Picker) => {
    setPickError(null);
    setPicker(p);
    if (p === "compare-pr") {
      setPrs(null);
      api.pullRequests().then((r) => setPrs(r.pull_requests), (e) => setPickError(String(e).replace(/^Error: \d+ /, "")));
    } else if (p) {
      setBranches(null);
      api.branches().then((r) => setBranches(r.branches), (e) => setPickError(String(e).replace(/^Error: \d+ /, "")));
    }
  };
  const close = () => setPicker(null);

  // ---- the tree: the files, plus the ones the comparison deleted ---------------------------
  const fileStatus = useMemo(() => new Map((comparison?.files ?? []).map((f) => [f.path, f.status])), [comparison]);
  const tree = useMemo(() => {
    const changed = comparison?.files.map((f) => f.path) ?? [];
    const deleted = comparison?.files.filter((f) => f.status === "deleted").map((f) => f.path) ?? [];
    return buildTree(onlyChanged && comparison ? changed : [...(workspace?.files ?? []), ...deleted]);
  }, [workspace, comparison, onlyChanged]);
  const status = useMemo(() => treeChanges(tree, fileStatus), [tree, fileStatus]);
  const renamedFrom = useMemo(() => new Map((comparison?.files ?? []).filter((f) => f.old_path).map((f) => [f.path, f.old_path!])), [comparison]);

  // what is selected elsewhere (on the map) comes into view here
  const selected = useMemo(() => new Set(selectedPaths), [selectedPaths]);
  const selectedKey = selectedPaths.join("\n");
  useEffect(() => {
    if (!selectedPaths.length) return;
    setExpanded((ex) => {
      const want = selectedPaths.flatMap(ancestors).filter((d) => !ex.has(d));
      return want.length ? new Set([...ex, ...want]) : ex;
    });
    requestAnimationFrame(() => rows.current.get(selectedPaths[0])?.scrollIntoView({ block: "nearest" }));
  }, [selectedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const visible = useMemo(() => {
    const out: { node: TreeNode; depth: number }[] = [];
    const walk = (n: TreeNode, depth: number) => {
      for (const c of n.children) {
        out.push({ node: c, depth });
        if (c.dir && (onlyChanged || expanded.has(c.path))) walk(c, depth + 1);
      }
    };
    walk(tree, 0);
    return out;
  }, [tree, expanded, onlyChanged]);

  const toggle = (path: string) =>
    setExpanded((ex) => {
      const next = new Set(ex);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const counts = useMemo(() => {
    const c = { added: 0, modified: 0, deleted: 0 };
    for (const f of comparison?.files ?? []) c[f.status]++;
    return c;
  }, [comparison]);

  const branchItems = (forCompare: boolean): PickItem[] | null =>
    branches &&
    branches.map((b) => ({
      key: b.name,
      label: b.name,
      detail: `${b.subject} · ${ago(b.updated_at)}`,
      current: !forCompare && !b.remote && b.name === workspace?.branch,
      group: b.remote ? t("远程分支", "Remote branches") : t("本地分支", "Local branches"),
    }));
  const prItems: PickItem[] | null =
    prs &&
    prs.map((p) => ({
      key: String(p.number),
      label: `#${p.number} ${p.title}`,
      detail: `${p.head} → ${p.base} · ${p.author}${p.from_fork ? t(" · 来自 fork", " · from a fork") : ""}`,
      hint: p.draft ? t("草稿", "draft") : undefined,
    }));

  const repo = workspace?.repository;
  return (
    <nav className="explorer">
      {repo && (
        <div className="ex-section ex-git">
          <div className="ex-row">
            <button className="ex-branch" disabled={!!busy} onClick={() => open("branch")} title={t("切换分支（在你的仓库里执行 git switch）", "Switch branch (runs git switch in your repository)")}>
              <span className="ex-branch-icon">⎇</span>
              <span className="ex-branch-name">{workspace.branch ?? `${workspace.commit}${t("（游离 HEAD）", " (detached HEAD)")}`}</span>
              <span className="muted">▾</span>
            </button>
            {workspace.uncommitted.length > 0 && (
              <span className="ex-dirty" title={t(
                  `没提交的改动：\n${workspace.uncommitted.join("\n")}\n\n有这些改动时不能切换分支。`,
                  `Uncommitted changes:\n${workspace.uncommitted.join("\n")}\n\nBranches cannot be switched while they are there.`,
                )}>
                ● {workspace.uncommitted.length}
              </span>
            )}
          </div>
          {comparison ? (
            <div className="ex-compare">
              <div className="ex-compare-head">
                <span className="ex-compare-label" title={`${compareLabel ?? ""}\n` + t(
                  `${comparison.head} 对比 ${comparison.base}（从分叉点 ${comparison.merge_base} 算起，含没提交的改动）`,
                  `${comparison.head} against ${comparison.base} (from the fork point ${comparison.merge_base}, uncommitted changes included)`,
                )}>
                  {compareLabel}
                </span>
                <button className="ex-x" title={t("结束对比", "Stop comparing")} onClick={props.onStopCompare}>
                  ✕
                </button>
              </div>
              <div className="ex-counts">
                <span className="chg-text-added">+{counts.added}</span>
                <span className="chg-text-modified">~{counts.modified}</span>
                <span className="chg-text-deleted">−{counts.deleted}</span>
                <span className="muted">{t(`个文件 · 对比 ${comparison.base}`, `files · against ${comparison.base}`)}</span>
              </div>
              <label className="ex-only">
                <input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} />
                {t("只看改动的文件", "Only changed files")}
              </label>
            </div>
          ) : (
            <div className="ex-row ex-actions">
              <button disabled={!!busy} onClick={() => open("compare-pr")} title={t("列出 GitHub 上打开的 PR（用你本机 gh 的登录）", "List the open PRs on GitHub (with your local gh login)")}>
                {t("对比 PR…", "Compare PR…")}
              </button>
              <button disabled={!!busy} onClick={() => open("compare-branch")} title={t("当前代码和另一个分支比", "Compare the current code with another branch")}>
                {t("对比分支…", "Compare branch…")}
              </button>
            </div>
          )}
          {busy && <div className="ex-busy"><i className="spinner" />{busy}</div>}
          {picker === "branch" && (
            <QuickPick
              placeholder={t("切换到哪个分支？输入名字筛选", "Switch to which branch? Type to filter")}
              items={branchItems(false)}
              error={pickError}
              onClose={close}
              onPick={(name) => {
                close();
                if (name !== workspace.branch) props.onSwitchBranch(name);
              }}
            />
          )}
          {picker === "compare-branch" && (
            <QuickPick
              placeholder={t("当前代码和哪个分支比？（合并到的那个，比如 main）", "Compare with which branch? (the one it merges into, e.g. main)")}
              items={branchItems(true)}
              error={pickError}
              onClose={close}
              onPick={(name) => {
                close();
                props.onCompare(name, t(`对比分支 ${name}`, `Compare with ${name}`));
              }}
            />
          )}
          {picker === "compare-pr" && (
            <QuickPick
              placeholder={t("看哪个 PR？会切换到它的分支", "Which PR? Trigpoint switches to its branch")}
              items={prItems}
              error={pickError}
              onClose={close}
              onPick={(key) => {
                close();
                const pr = prs?.find((p) => String(p.number) === key);
                if (pr) props.onOpenPullRequest(pr);
              }}
            />
          )}
        </div>
      )}
      <div className="ex-title">
        <span>{t("文件", "Files")}</span>
        {workspace && <span className="muted">{workspace.files.length}</span>}
      </div>
      <div className="ex-tree" role="tree">
        {!workspace && <div className="qp-note muted">{t("加载中…", "Loading…")}</div>}
        {visible.map(({ node, depth }) => {
          const s = status.get(node.path);
          const from = renamedFrom.get(node.path);
          return (
            <button
              key={node.path}
              ref={(el) => {
                if (el) rows.current.set(node.path, el);
                else rows.current.delete(node.path);
              }}
              role="treeitem"
              className={`ex-item ${selected.has(node.path) ? "on" : ""} ${s ? `chg-text-${s}` : ""} ${s === "deleted" && !node.dir ? "ex-gone" : ""}`}
              style={{ paddingLeft: 8 + depth * 12 }}
              title={[node.path, from && t(`重命名自 ${from}`, `renamed from ${from}`), s && changeLabel(s)].filter(Boolean).join("\n")}
              onClick={() => {
                if (node.dir && !onlyChanged) toggle(node.path);
                onOpen(node.path, node.dir);
              }}
            >
              <span className="ex-chev">{node.dir ? (onlyChanged || expanded.has(node.path) ? "▾" : "▸") : ""}</span>
              <span className="ex-name">{node.name}</span>
              {s && <span className="ex-letter">{node.dir ? "●" : from ? "R" : LETTER[s]}</span>}
            </button>
          );
        })}
      </div>
    </nav>
  );
}

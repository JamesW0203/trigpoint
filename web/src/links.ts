// Click-to-definition on the code level: which names in a block's code are links, and where they lead.
import type { CodeLink } from "./api";
import { CARD_HEAD, LINE } from "./geo";
import { t } from "./i18n";

/** the space above a code card's first line (styles.css .code-body padding-top) */
export const CODE_PAD = 6;

/** Landing on line `i` (0-based in the block) of a code card `h` world units tall that holds `n`
 * lines: how far its code scrolls, and where the line then is, from the card's top. A line that
 * shows without scrolling stays put; one further down is scrolled to a third of the way down. */
export function landingIn(i: number, h: number, n: number) {
  const view = h - CARD_HEAD; // the code's part of the card
  const top = CODE_PAD + i * LINE;
  const most = Math.max(0, CODE_PAD + n * LINE + 10 - view); // 10: room for a horizontal scrollbar
  const scrollTop = top + LINE <= view * 0.9 ? 0 : Math.min(most, Math.max(0, top - view / 3));
  return { scrollTop, y: CARD_HEAD + top - scrollTop };
}

/** A name in the code that can be clicked: a call (leads to its definition) or a definition's own
 * name (lists who calls it). */
export type LinkSpot = { kind: "call"; link: CodeLink } | { kind: "def"; id: string; name: string };

/** A definition drawn in a block: the block's own symbol and the members drawn on it. */
export interface Def {
  id: string;
  label: string;
  line: number;
}

const WORD = /[\w$]/;

/** Where `name` starts on `text` as a whole word, nearest to `col` (the first when col < 0). The
 * index's column can be a UTF-8 byte offset, so it is a hint, not an exact position. */
export function findName(text: string, name: string, col: number): number {
  if (!name) return -1;
  let best = -1;
  for (let i = text.indexOf(name); i >= 0; i = text.indexOf(name, i + 1)) {
    if ((i > 0 && WORD.test(text[i - 1])) || WORD.test(text[i + name.length] ?? "")) continue;
    if (col < 0 && /["'`/]/.test(text[i - 1] ?? "")) continue; // without a column: not a string key like {"save": save}
    if (col < 0) return i;
    if (best < 0 || Math.abs(i - col) < Math.abs(best - col)) best = i;
  }
  return best;
}

/** The links in a block's code: `lines` are the block's lines from `start` (1-based). Returns the
 * offsets in the joined text where a linked name starts (what highlight() takes) and the spots. */
export function placeLinks(lines: string[], start: number, links: CodeLink[], defs: Def[]) {
  const offsetOf: number[] = [];
  let at = 0;
  for (const l of lines) {
    offsetOf.push(at);
    at += l.length + 1;
  }
  const marks = new Map<number, { index: number; title: string; ai: boolean }>();
  const spots: LinkSpot[] = [];
  const end = start + lines.length - 1;
  const put = (line: number, name: string, col: number, spot: LinkSpot, title: string) => {
    if (line < start || line > end) return;
    const i = findName(lines[line - start], name, col);
    if (i < 0) return;
    const off = offsetOf[line - start] + i;
    if (marks.has(off)) return;
    marks.set(off, { index: spots.length, title, ai: spot.kind === "call" && byAi(spot.link) });
    spots.push(spot);
  };
  for (const d of defs) {
    put(d.line, d.label, -1, { kind: "def", id: d.id, name: d.label }, t(`谁调用了 ${d.label}`, `Who calls ${d.label}`));
  }
  for (const link of links) put(link.line, link.name, link.col, { kind: "call", link }, linkTitle(link));
  return { marks, spots };
}

/** A link the AI layer made or settled: drawn like the map's AI edges. */
export const byAi = (link: CodeLink) => link.tier === "inferred" || (link.targets.length === 1 && link.targets[0].ai);

export function linkTitle(link: CodeLink): string {
  const [first] = link.targets;
  if (link.targets.length === 1) {
    const where = `${first.file}:${first.line}`;
    if (first.ai && link.tier !== "inferred") return t(`AI 选定的定义：${where}（静态分析不能确定）`, `Definition picked by AI: ${where} (static analysis is not sure)`);
    return link.tier === "resolved"
      ? t(`跳到定义 ${where}`, `Go to definition ${where}`)
      : link.tier === "inferred"
        ? t(`AI 推断的引用：${where}`, `Reference inferred by AI: ${where}`)
        : t(`可能是 ${where}（静态分析不能确定）`, `Probably ${where} (static analysis is not sure)`);
  }
  return link.tier === "unresolved"
    ? t(`仓库里有 ${link.targets.length} 个叫 ${link.name} 的定义`, `${link.targets.length} definitions named ${link.name} in the repo`)
    : t(`${link.targets.length} 个可能的定义`, `${link.targets.length} possible definitions`);
}

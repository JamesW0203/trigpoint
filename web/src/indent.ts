/** Tab and Enter in the code editor, as pure edits of the text box: which range to replace with
 * what, and where the selection goes afterwards. */

export interface Edit {
  /** replace value[from..to) with text */
  from: number;
  to: number;
  text: string;
  /** the selection after the edit */
  selStart: number;
  selEnd: number;
}

/** Where the line holding `a` starts. */
const lineStart = (value: string, a: number) => (a > 0 ? value.lastIndexOf("\n", a - 1) + 1 : 0);

export const indentOf = (line: string) => /^[ \t]*/.exec(line)![0];

/** The code's indent unit: a tab if it indents with tabs, else as many spaces as the smallest step
 * in from the block's first line (a method's body is one step in from its `def`); when the code
 * shows no step, the language's usual one. */
export function unitOf(code: string, lang = ""): string {
  const lines = code.split("\n").filter((l) => /\S/.test(l));
  if (lines.some((l) => indentOf(l).includes("\t"))) return "\t";
  const base = indentOf(lines[0] ?? "").length;
  const steps = lines.map((l) => indentOf(l).length - base).filter((n) => n > 0);
  return steps.length ? " ".repeat(Math.min(...steps)) : lang === "javascript" || lang === "typescript" ? "  " : "    ";
}

/** Tab: with no selection insert one unit at the cursor. ⇧Tab, or Tab over a selection: outdent or
 * indent every line the selection (or the cursor) touches. A selection stays on those lines; a
 * cursor stays where it was in its text. */
export function tab(value: string, a: number, b: number, outdent: boolean, unit: string): Edit {
  if (a === b && !outdent) return { from: a, to: a, text: unit, selStart: a + unit.length, selEnd: a + unit.length };
  const from = lineStart(value, a);
  // a selection ending at the start of a line does not take that line
  const last = b > a && value[b - 1] === "\n" ? b - 1 : b;
  const lineEnd = value.indexOf("\n", last);
  const to = lineEnd < 0 ? value.length : lineEnd;
  const lines = value.slice(from, to).split("\n");
  const strip = unit === "\t" ? /^\t/ : new RegExp(`^ {1,${unit.length}}`);
  const out = lines.map((l) => (outdent ? l.replace(strip, "") : unit + l));
  const text = out.join("\n");
  if (a === b) {
    // the cursor's line only: it moves with its text, never before the line's start
    const removed = lines[0].length - out[0].length;
    const pos = Math.max(from, a - removed);
    return { from, to, text, selStart: pos, selEnd: pos };
  }
  return { from, to, text, selStart: from, selEnd: from + text.length - (to - last) };
}

/** Enter: a new line with the current line's indent, one unit more after `:` `{` `(` `[`. */
export function enter(value: string, a: number, b: number, unit: string): Edit {
  const line = value.slice(lineStart(value, a), a);
  const indent = indentOf(line);
  const more = /[:{[(]\s*$/.test(line) ? unit : "";
  const text = "\n" + indent + more;
  return { from: a, to: b, text, selStart: a + text.length, selEnd: a + text.length };
}

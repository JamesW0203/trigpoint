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

/** The file's indent unit: a tab if its first indented line starts with one, else four spaces. */
export const unitOf = (code: string) =>
  indentOf(code.split("\n").find((l) => /^[ \t]+\S/.test(l)) ?? "").startsWith("\t") ? "\t" : "    ";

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
  const strip = unit === "\t" ? /^\t/ : /^ {1,4}/;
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
export function enter(value: string, a: number, b: number): Edit {
  const line = value.slice(lineStart(value, a), a);
  const indent = indentOf(line);
  const more = /[:{[(]\s*$/.test(line) ? (indent.includes("\t") ? "\t" : "    ") : "";
  const text = "\n" + indent + more;
  return { from: a, to: b, text, selStart: a + text.length, selEnd: a + text.length };
}

import { createContext, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { highlight } from "./highlight";
import { t } from "./i18n";

/** What a block's editor sends to be saved: its lines as loaded, and the text to put there. */
export interface EditRequest {
  file: string;
  start: number;
  end: number;
  old: string;
  text: string;
}

/** The map tells the code cards which one is being edited (the one selected block, at the code
 * level) and how to save it. */
export const EditContext = createContext<{ editing: string | null; save: (r: EditRequest) => Promise<void> }>({
  editing: null,
  save: async () => undefined,
});

/** Unsaved edits by block id. Kept outside the cards: a card scrolled off screen or deselected is
 * unmounted, and its edit must still be there when it comes back. */
const drafts = new Map<string, string>();
/** Saved edits waiting for the re-indexed map, by block id: the code the edit was made on. Until
 * the new code arrives the card keeps showing the edit, so it does not flash back to the old code. */
const landing = new Map<string, string>();

type SaveState = { saving: true } | { error: string } | null;

/** A block's code as an editor: the highlighted code with a transparent textarea over it, so the
 * colours stay and the browser does the typing, selection and undo. ⌘/Ctrl+S writes it into the
 * file; Tab indents; Enter keeps the line's indent; Esc leaves the text box. */
export function useCodeEdit(id: string, file: string | undefined, start: number, end: number, lines: string[] | null) {
  const { editing, save } = useContext(EditContext);
  const original = useMemo(() => (lines ? lines.join("\n") : null), [lines]);
  const [, bump] = useState(0);
  const [state, setState] = useState<SaveState>(() => (landing.has(id) ? { saving: true } : null));
  useEffect(() => {
    if (original === null || !landing.has(id) || landing.get(id) === original) return;
    landing.delete(id);
    drafts.delete(id);
    setState(null);
  }, [id, original]);
  const draft = drafts.get(id);
  // a draft that equals the code again (undone, or the file was saved elsewhere) is no edit
  const text = original === null ? null : draft !== undefined && draft !== original ? draft : original;
  const dirty = text !== original;
  const setText = (v: string) => {
    if (v === original) drafts.delete(id);
    else drafts.set(id, v);
    setState(null);
    bump((n) => n + 1);
  };
  const submit = () => {
    if (!dirty || !file || original === null || text === null || (state && "saving" in state)) return;
    setState({ saving: true });
    save({ file, start, end, old: original, text }).then(
      () => landing.set(id, original),
      (e: unknown) => setState({ error: String(e instanceof Error ? e.message : e).replace(/^\d{3} /, "") }),
    );
  };
  return { editable: editing === id && text !== null, busy: !!state && "saving" in state, text, dirty, state, setText, submit };
}

/** The status in a code card's tab: unsaved, saving, or why saving failed. */
export function EditStatus({ dirty, state }: { dirty: boolean; state: SaveState }) {
  if (state && "saving" in state) return <em className="edit-status">{t("保存中…", "Saving…")}</em>;
  if (state && "error" in state) return <em className="edit-status err" title={state.error}>{state.error}</em>;
  if (dirty) return <em className="edit-status">● {t("未保存 · ⌘S 保存", "Unsaved · ⌘S to save")}</em>;
  return null;
}

const indentOf = (line: string) => /^[ \t]*/.exec(line)![0];

export function CodeEditor({ text, lang, busy, onChange, onSave }: {
  text: string;
  lang: string;
  /** saving: the text waits for the saved code to come back */
  busy: boolean;
  onChange: (v: string) => void;
  onSave: () => void;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const html = useMemo(() => highlight(text, lang), [text, lang]);
  // through the browser's own editing command, so ⌘Z undoes it like typing
  const insert = (s: string) => document.execCommand("insertText", false, s);
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    const el = e.currentTarget;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      onSave();
    } else if (e.key === "Escape") {
      el.blur();
    } else if (e.key === "Tab" && !e.metaKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault();
      const unit = indentOf(text.split("\n").find((l) => /^[ \t]+\S/.test(l)) ?? "").startsWith("\t") ? "\t" : "    ";
      const { selectionStart: a, selectionEnd: b, value } = el;
      const from = value.lastIndexOf("\n", a - 1) + 1;
      if (a === b && !e.shiftKey) return void insert(unit);
      // a selection (or ⇧Tab): indent or outdent each of its lines
      const to = b > a && value[b - 1] === "\n" ? b - 1 : b;
      const block = value.slice(from, to).split("\n");
      const out = block.map((l) => (e.shiftKey ? l.replace(unit === "\t" ? /^\t/ : /^ {1,4}/, "") : unit + l)).join("\n");
      el.setSelectionRange(from, to);
      insert(out);
      el.setSelectionRange(from, from + out.length);
    } else if (e.key === "Enter" && !e.metaKey && !e.ctrlKey && !e.altKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      const { selectionStart: a, value } = el;
      const line = value.slice(value.lastIndexOf("\n", a - 1) + 1, a);
      insert("\n" + indentOf(line) + (/[:{[(]\s*$/.test(line) ? (indentOf(line).includes("\t") ? "\t" : "    ") : ""));
    }
  };
  return (
    <div className="code-edit nodrag">
      {/* the extra line break gives a last empty line its height */}
      <pre className="code-text" aria-hidden dangerouslySetInnerHTML={{ __html: html + "\n" }} />
      <textarea
        ref={ref}
        className="code-input"
        value={text}
        spellCheck={false}
        autoCapitalize="off"
        autoComplete="off"
        autoCorrect="off"
        wrap="off"
        readOnly={busy}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={onKeyDown}
      />
    </div>
  );
}

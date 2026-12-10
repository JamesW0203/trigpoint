import { createContext, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type Ref } from "react";
import { t } from "./i18n";
import { Drafts } from "./drafts";
import { enter, tab, unitOf, type Edit } from "./indent";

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
export const EditContext = createContext<{
  editing: string | null;
  /** resolves to the index the save produced */
  save: (r: EditRequest) => Promise<number>;
}>({
  editing: null,
  save: async () => 0,
});

const drafts = new Drafts();

/** The working tree switched to another branch or pull request: unsaved edits belong to the code
 * that was there, so they go (saving one now would write it onto the other branch). */
export const dropDrafts = () => drafts.clear();

type SaveState = { saving: true } | { error: string } | null;

/** A block's code as an editor: the highlighted code with a transparent textarea over it, so the
 * colours stay and the browser does the typing, selection and undo. ⌘/Ctrl+S writes it into the
 * file; Tab indents; Enter keeps the line's indent; Esc leaves the text box. */
export function useCodeEdit(id: string, file: string | undefined, start: number, end: number, lines: string[] | null, textAt: number) {
  const { editing, save } = useContext(EditContext);
  const original = useMemo(() => (lines ? lines.join("\n") : null), [lines]);
  const [, bump] = useState(0);
  const [state, setState] = useState<SaveState>(() => (drafts.isLanding(id) ? { saving: true } : null));
  useEffect(() => {
    if (original !== null && drafts.arrived(id, textAt)) setState(null);
  }, [id, original, textAt]);
  const text = drafts.shown(id, original);
  const dirty = text !== original;
  const setText = (v: string) => {
    drafts.edit(id, v, original);
    setState(null);
    bump((n) => n + 1);
  };
  const submit = () => {
    if (!dirty || !file || original === null || text === null || (state && "saving" in state)) return;
    setState({ saving: true });
    save({ file, start, end, old: original, text }).then(
      // the map reloads after this: the card leaves "saving" when code from that index arrives
      (at) => drafts.saved(id, at),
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

export function CodeEditor({ text, html, busy, preRef, onChange, onSave, onLink }: {
  text: string;
  /** the text highlighted, with its links (as the code level draws it) */
  html: string;
  /** saving: the text waits for the saved code to come back */
  busy: boolean;
  preRef?: Ref<HTMLPreElement>;
  onChange: (v: string) => void;
  onSave: () => void;
  /** ⌘/Ctrl-click: follow the link under the pointer; true if there was one */
  onLink: (e: { target: EventTarget | null; clientX: number; clientY: number }) => boolean;
}) {
  const ref = useRef<HTMLTextAreaElement>(null);
  // through the browser's own editing command, so ⌘Z undoes it like typing
  const apply = (el: HTMLTextAreaElement, e: Edit) => {
    el.setSelectionRange(e.from, e.to);
    document.execCommand("insertText", false, e.text);
    el.setSelectionRange(e.selStart, e.selEnd);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    const el = e.currentTarget;
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      onSave();
    } else if (e.key === "Escape") {
      el.blur();
    } else if (e.key === "Tab" && !e.metaKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault();
      apply(el, tab(el.value, el.selectionStart, el.selectionEnd, e.shiftKey, unitOf(text)));
    } else if (e.key === "Enter" && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      apply(el, enter(el.value, el.selectionStart, el.selectionEnd, unitOf(text)));
    }
  };
  return (
    <div className="code-edit nodrag">
      {/* the extra line break gives a last empty line its height */}
      <pre ref={preRef} className="code-text" aria-hidden dangerouslySetInnerHTML={{ __html: html + "\n" }} />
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
        // as in an editor, a plain click places the cursor and ⌘/Ctrl-click follows a call
        onMouseDown={(e) => {
          if (!(e.metaKey || e.ctrlKey)) return;
          const under = document.elementsFromPoint(e.clientX, e.clientY).find((el) => el.closest("[data-link]"));
          if (under && onLink({ target: under, clientX: e.clientX, clientY: e.clientY })) {
            e.preventDefault();
            e.stopPropagation();
          }
        }}
      />
    </div>
  );
}

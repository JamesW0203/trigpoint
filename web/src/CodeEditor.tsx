import { createContext, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode, type Ref } from "react";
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
  // saving: the request is in flight; after it, the card is "landing" until the new code arrives
  const [state, setState] = useState<SaveState>(null);
  // looking at the code as it is in the file, while an edit of it is stale
  const [peek, setPeek] = useState(false);
  useEffect(() => {
    if (original !== null && drafts.arrived(id, textAt)) bump((n) => n + 1);
  }, [id, original, textAt]);
  const stale = drafts.stale(id, original);
  const draft = drafts.shown(id, original);
  const dirty = draft !== original;
  const text = peek && stale ? original : draft;
  const setText = (v: string) => {
    if (original === null) return;
    drafts.edit(id, v, original);
    setState(null);
    bump((n) => n + 1);
  };
  const submit = () => {
    if (!dirty || !file || original === null || draft === null || (state && "saving" in state)) return;
    setState({ saving: true });
    setPeek(false);
    // a stale edit is saved over the file's code on purpose: the card said so
    save({ file, start, end, old: original, text: draft }).then(
      // the map reloads after this: the card leaves "saving" when code from that index arrives
      (at) => {
        drafts.saved(id, at);
        setState(null);
      },
      (e: unknown) => setState({ error: String(e instanceof Error ? e.message : e).replace(/^\d{3} /, "") }),
    );
  };
  const discard = () => {
    drafts.discard(id);
    setState(null);
    setPeek(false);
    bump((n) => n + 1);
  };
  return {
    editable: editing === id && text !== null && !(peek && stale),
    busy: (!!state && "saving" in state) || drafts.isLanding(id),
    text,
    dirty,
    stale,
    peek: peek && stale,
    state,
    setText,
    submit,
    discard,
    togglePeek: () => setPeek((p) => !p),
  };
}

/** A button in a card's tab: pressing it neither drags nor selects the card. */
const TabButton = ({ onClick, children }: { onClick: () => void; children: ReactNode }) => (
  <button
    type="button"
    className="edit-btn nodrag"
    onMouseDown={(e) => e.stopPropagation()}
    onClick={(e) => {
      e.stopPropagation();
      onClick();
    }}
  >
    {children}
  </button>
);

/** The status in a code card's tab: unsaved, saving, stale (changed elsewhere), or why saving failed. */
export function EditStatus({ ed }: { ed: ReturnType<typeof useCodeEdit> }) {
  const { state, dirty, stale, peek } = ed;
  if (ed.busy) return <em className="edit-status">{t("保存中…", "Saving…")}</em>;
  if (stale)
    return (
      <em className="edit-status err acts">
        <span
          title={t(
            "这段代码在别处被改过，你的修改是在旧版本上做的。⌘S 会用你的修改覆盖文件里的。",
            "This code was changed elsewhere since you began editing. ⌘S overwrites the file's version with yours.",
          )}
        >
          {peek ? t("文件里现在的代码", "The file's code now") : t("别处改过 · ⌘S 覆盖", "Changed elsewhere · ⌘S overwrites")}
        </span>
        <TabButton onClick={ed.togglePeek}>{peek ? t("回到我的修改", "Back to my edit") : t("看文件里的", "See the file's")}</TabButton>
        <TabButton onClick={ed.discard}>{t("放弃修改", "Discard")}</TabButton>
      </em>
    );
  if (!dirty) return null;
  // any edit can be thrown away (once its text box is gone, so is the browser's undo)
  return (
    <em className={`edit-status acts${state && "error" in state ? " err" : ""}`}>
      {state && "error" in state ? (
        <span title={state.error}>{state.error}</span>
      ) : (
        <span>● {t("未保存 · ⌘S 保存", "Unsaved · ⌘S to save")}</span>
      )}
      <TabButton onClick={ed.discard}>{t("放弃修改", "Discard")}</TabButton>
    </em>
  );
}

export function CodeEditor({ text, html, lang, busy, preRef, onChange, onSave, onLink }: {
  text: string;
  /** the language: its usual indent when the code shows none */
  lang: string;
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
      apply(el, tab(el.value, el.selectionStart, el.selectionEnd, e.shiftKey, unitOf(text, lang)));
    } else if (e.key === "Enter" && !e.metaKey && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      apply(el, enter(el.value, el.selectionStart, el.selectionEnd, unitOf(text, lang)));
    }
  };
  return (
    // a click in the text (⇧-click extends the text selection) is not a click on the card: it must
    // not deselect it
    <div className="code-edit nodrag" onClick={(e) => e.stopPropagation()}>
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

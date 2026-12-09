/** Side panels that can be pinned open or tucked away: tucked, a panel leaves only a thin rail at
 * the window's edge; moving the mouse there slides it out over the map, and moving away slides it
 * back. While you type in it (a text box or a menu has the focus) it stays out. */
import { type FocusEvent, type ReactNode, useEffect, useRef, useState } from "react";

/** pinned or tucked, remembered per panel */
export function usePinned(name: string): [boolean, (on: boolean) => void] {
  const key = `trigpoint.pinned.${name}`;
  const [pinned, setPinned] = useState(() => (typeof localStorage === "undefined" ? true : localStorage.getItem(key) !== "0"));
  const set = (on: boolean) => {
    setPinned(on);
    localStorage.setItem(key, on ? "1" : "0");
  };
  return [pinned, set];
}

/** a text box or menu: while one of these has the focus, the panel stays out */
export const holdsFocus = (el: Element | null) => !!el && el.matches("input, textarea, select, [contenteditable='true']");

const CLOSE_AFTER = 300; // ms after the mouse leaves
const OPEN_AFTER = 80; // ms on the rail: passing over it on the way somewhere doesn't open it

/** Hover-to-open for a tucked panel: `open`, and the handlers that drive it. `reveal` changing
 * slides it out from outside (the map asked the Q&A a question). */
export function useAutoHide(tucked: boolean, reveal?: unknown) {
  const [hover, setHover] = useState(false);
  const [typing, setTyping] = useState(false);
  const [revealed, setRevealed] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const lastReveal = useRef(reveal);
  useEffect(() => {
    if (lastReveal.current === reveal) return; // only a new reveal opens it
    lastReveal.current = reveal;
    if (tucked) setRevealed(true);
  }, [reveal, tucked]);
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => {
    if (!tucked) setRevealed(false);
  }, [tucked]);
  const later = (f: () => void, ms: number) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(f, ms);
  };
  return {
    open: tucked && (hover || typing || revealed),
    handlers: {
      onMouseEnter: () => later(() => setHover(true), OPEN_AFTER),
      onMouseLeave: () =>
        later(() => {
          setHover(false);
          setRevealed(false);
        }, CLOSE_AFTER),
      onFocus: (e: FocusEvent) => setTyping(holdsFocus(e.target as Element)),
      onBlur: (e: FocusEvent) => {
        const next = e.relatedTarget as Element | null;
        const left = !next || !e.currentTarget.contains(next);
        if (left || !holdsFocus(next)) setTyping(false);
        if (left) setRevealed(false); // slid out for a question: done once you click elsewhere
      },
    },
  };
}

/** A sidebar: in the layout when pinned; tucked, a rail at the edge it slides out from. Both ways
 * render the same tree, so pinning or tucking keeps what the panel holds (a conversation). */
export function Dock({ side, pinned, reveal, children }: { side: "left" | "right"; pinned: boolean; reveal?: unknown; children: ReactNode }) {
  const { open, handlers } = useAutoHide(!pinned, reveal);
  return (
    <div className={`dock dock-${side} ${pinned ? "pinned" : "tucked"} ${open ? "open" : ""}`} {...(pinned ? {} : handlers)}>
      <div className="dock-rail" aria-hidden>
        <i />
      </div>
      <div className="dock-panel">{children}</div>
    </div>
  );
}

/** Side panels that can be pinned open or tucked away: tucked, a panel leaves only a thin rail at
 * the window's edge; moving the mouse there slides it out over the map, and moving away slides it
 * back. While you type in it (a text box or a menu has the focus) it stays out. Pinned or slid
 * out, dragging the panel's inner edge sets its width, remembered per panel. */
import {
  type FocusEvent,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import { t } from "./i18n";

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

/** how wide a panel may be: never under `min` px, and at most `share` of the window (unless
 * that is under `min`) */
export interface WidthRange {
  initial: number;
  min: number;
  share: number;
}
const KEY_STEP = 16; // px per arrow key on the edge

export function clampWidth(w: number, { min, share }: WidthRange, windowWidth: number) {
  const max = Math.max(min, Math.floor(windowWidth * share));
  return Math.round(Math.min(Math.max(w, min), max));
}

/** The width to store after the edge asks for `wanted`, or null when the panel would look the same
 * (it is already at a limit): nothing changes on screen, so a width saved on a wider window stays. */
export function resized(shown: number, wanted: number, range: WidthRange, windowWidth: number) {
  const next = clampWidth(wanted, range, windowWidth);
  return next === shown ? null : next;
}

/** the width a drag asks for: the left panel's edge moves right to grow it, the right one's left */
export const dragWidth = (side: "left" | "right", from: number, dx: number) => from + (side === "left" ? dx : -dx);

/** a panel's width, remembered per panel */
export function useWidth(name: string, range: WidthRange): [number, (w: number) => void] {
  const key = `trigpoint.width.${name}`;
  const [width, setWidth] = useState(() => {
    const saved = typeof localStorage === "undefined" ? NaN : Number(localStorage.getItem(key));
    return saved > 0 ? saved : range.initial;
  });
  const set = (w: number) => {
    setWidth(w);
    if (w === range.initial) localStorage.removeItem(key);
    else localStorage.setItem(key, String(w));
  };
  return [width, set];
}

/** The drag handle on a panel's inner edge. Dragging shows the width live (`onDrag`) and stores it
 * on release (`onResize`); a double click goes back to the default; with the focus on it (a click
 * or Tab), the arrow keys nudge it. */
function Edge({
  side,
  label,
  width,
  range,
  onDrag,
  onResize,
}: {
  side: "left" | "right";
  label: string;
  width: number;
  range: WidthRange;
  onDrag: (w: number | null) => void;
  onResize: (w: number) => void;
}) {
  const drag = useRef<{ x: number; from: number; to: number | null }>(undefined);
  const end = () => {
    const d = drag.current;
    drag.current = undefined;
    document.body.classList.remove("resizing");
    if (d?.to != null) onResize(d.to);
    onDrag(null);
  };
  return (
    <div
      className="dock-edge"
      role="separator"
      aria-orientation="vertical"
      aria-label={t(`调整${label}宽度：拖动，或用左右方向键；双击恢复默认`, `Resize the ${label.toLowerCase()}: drag, or use the arrow keys; double-click to reset`)}
      aria-valuenow={width}
      aria-valuemin={range.min}
      aria-valuemax={Math.max(range.min, Math.floor(window.innerWidth * range.share))}
      tabIndex={0}
      onPointerDown={(e: PointerEvent<HTMLDivElement>) => {
        if (e.button !== 0) return;
        e.preventDefault(); // no text selection; it also stops the focus, so take it here
        e.currentTarget.focus();
        // captured, the pointer stays "in" the panel while dragging past its edge, so a slid-out
        // panel doesn't tuck itself away mid-drag
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { x: e.clientX, from: width, to: null };
        document.body.classList.add("resizing");
      }}
      onPointerMove={(e: PointerEvent) => {
        const d = drag.current;
        if (!d) return;
        const next = resized(width, dragWidth(side, d.from, e.clientX - d.x), range, window.innerWidth);
        if (next === null) return;
        d.to = next;
        onDrag(next);
      }}
      onPointerUp={end}
      onLostPointerCapture={() => drag.current && end()}
      onDoubleClick={() => onResize(range.initial)} // the default isn't stored; Dock fits it to the window
      onKeyDown={(e: KeyboardEvent) => {
        const dx = e.key === "ArrowRight" ? KEY_STEP : e.key === "ArrowLeft" ? -KEY_STEP : 0;
        if (!dx) return;
        e.preventDefault();
        const next = resized(width, dragWidth(side, width, dx), range, window.innerWidth);
        if (next !== null) onResize(next);
      }}
    />
  );
}

/** A sidebar: in the layout when pinned; tucked, a rail at the edge it slides out from. Both ways
 * render the same tree, so pinning or tucking keeps what the panel holds (a conversation). `name`
 * keys the remembered width; `label` names the panel for screen readers. */
export function Dock({
  side,
  name,
  label,
  range,
  pinned,
  reveal,
  children,
}: {
  side: "left" | "right";
  name: string;
  label: string;
  range: WidthRange;
  pinned: boolean;
  reveal?: unknown;
  children: ReactNode;
}) {
  const { open, handlers } = useAutoHide(!pinned, reveal);
  const [width, setWidth] = useWidth(name, range);
  const [dragged, setDragged] = useState<number | null>(null); // shown while dragging, stored on release
  const [windowWidth, setWindowWidth] = useState(() => (typeof window === "undefined" ? Infinity : window.innerWidth));
  useEffect(() => {
    const onResize = () => setWindowWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  // a width saved on a wider window still leaves the map its share here
  const shown = clampWidth(dragged ?? width, range, windowWidth);
  return (
    <div className={`dock dock-${side} ${pinned ? "pinned" : "tucked"} ${open ? "open" : ""}`} {...(pinned ? {} : handlers)}>
      <div className="dock-rail" aria-hidden>
        <i />
      </div>
      <div className="dock-panel" style={{ width: shown }}>
        {children}
        <Edge side={side} label={label} width={shown} range={range} onDrag={setDragged} onResize={setWidth} />
      </div>
    </div>
  );
}

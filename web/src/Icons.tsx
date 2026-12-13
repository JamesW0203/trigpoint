/** Small line icons (16px, currentColor), drawn here so the page needs no icon package. */
import type { ReactNode } from "react";

function Icon({ children, size = 16 }: { children: ReactNode; size?: number }) {
  return (
    <svg
      viewBox="0 0 16 16"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      {children}
    </svg>
  );
}

export const ArrowUp = () => (
  <Icon>
    <path d="M8 13V3M3.5 7.5 8 3l4.5 4.5" />
  </Icon>
);
export const StopSquare = () => (
  <Icon size={12}>
    <rect x="3" y="3" width="10" height="10" rx="1.5" fill="currentColor" stroke="none" />
  </Icon>
);
export const Copy = () => (
  <Icon size={14}>
    <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" />
    <path d="M10.5 5.5V4A1.5 1.5 0 0 0 9 2.5H4A1.5 1.5 0 0 0 2.5 4v5A1.5 1.5 0 0 0 4 10.5h1.5" />
  </Icon>
);
export const Check = () => (
  <Icon size={14}>
    <path d="M3 8.5 6.5 12 13 4.5" />
  </Icon>
);
export const Chevron = ({ open }: { open: boolean }) => (
  <span className={`chev ${open ? "open" : ""}`}>
    <Icon size={12}>
      <path d="M6 4l4 4-4 4" />
    </Icon>
  </span>
);
export const Plus = () => (
  <Icon size={14}>
    <path d="M8 3v10M3 8h10" />
  </Icon>
);
/** a clock with an arrow back round it: past chats */
export const History = () => (
  <Icon size={14}>
    <path d="M2.5 8a5.5 5.5 0 1 0 1.6-3.9M2.5 2.5v2.5H5" />
    <path d="M8 5v3l2 1.5" />
  </Icon>
);
export const Pencil = () => (
  <Icon size={12}>
    <path d="M10.5 2.5l3 3-7.5 7.5H3v-3z" />
  </Icon>
);
export const Trash = () => (
  <Icon size={12}>
    <path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.7 8.5h6.6l.7-8.5" />
  </Icon>
);
export const ArrowDown = () => (
  <Icon size={14}>
    <path d="M8 3v10M3.5 8.5 8 13l4.5-4.5" />
  </Icon>
);
/** a pushpin: filled when the panel is pinned open */
export const Pin = ({ on }: { on: boolean }) => (
  <Icon size={14}>
    <path
      d="M9.5 2.5 13.5 6.5 11 7.5 8.5 10l.5 3-6-6 3 .5L8.5 5z"
      fill={on ? "currentColor" : "none"}
    />
    <path d="M2.5 13.5 5.5 10.5" />
  </Icon>
);
/** a window with its left (or right) column shaded: that sidebar is pinned when shaded */
export const Sidebar = ({ side, on }: { side: "left" | "right"; on: boolean }) => (
  <Icon>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="2" />
    {side === "left" ? (
      <>
        <path d="M6 2.75v10.5" />
        {on && <rect x="2.5" y="3.5" width="3.5" height="9" rx="1" fill="currentColor" stroke="none" opacity=".45" />}
      </>
    ) : (
      <>
        <path d="M10 2.75v10.5" />
        {on && <rect x="10" y="3.5" width="3.5" height="9" rx="1" fill="currentColor" stroke="none" opacity=".45" />}
      </>
    )}
  </Icon>
);
/** a tool call in the work log */
export const ToolDot = ({ name }: { name: string }) => (
  <Icon size={13}>
    {name === "tp_search_symbols" || name === "tp_grep" ? (
      <>
        <circle cx="7" cy="7" r="4" />
        <path d="M10 10l3.5 3.5" />
      </>
    ) : name === "tp_module_dependencies" ? (
      <>
        <circle cx="4" cy="4" r="1.8" />
        <circle cx="12" cy="4" r="1.8" />
        <circle cx="8" cy="12" r="1.8" />
        <path d="M5.3 5.3 7 10.3M10.7 5.3 9 10.3" />
      </>
    ) : (
      <>
        <path d="M4 1.75h5.5L12.5 4.75v9.5H4z" />
        <path d="M6 8h4.5M6 10.5h4.5" />
      </>
    )}
  </Icon>
);

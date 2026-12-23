import type { Viewport } from "@xyflow/react";
import type { SymbolRow } from "./api";
import { HYST, isItem, itemRank, shownAs, TOP, type Geo } from "./geo";
import { landingIn } from "./links";

export interface MapRequest {
  ids: string[];
  code?: boolean;
  line?: number;
}

export interface Landing {
  block: string;
  line: number;
  seq: number;
  fromChat?: boolean;
}

export interface MapViewState extends Viewport {
  lock: number | null;
  selection: string[];
  landing: Landing | null;
}

export interface ViewHistory {
  back: MapViewState[];
  current: MapViewState;
  forward: MapViewState[];
}

export function initialHistory(current: MapViewState): ViewHistory {
  return { back: [], current, forward: [] };
}

const sameViewport = (left: Viewport, right: Viewport) =>
  left.x === right.x && left.y === right.y && left.zoom === right.zoom;

export type MovePhase = "queuedJump" | "queuedReplay" | "jump" | "replay" | null;

export function startMove(phase: MovePhase): MovePhase {
  if (phase === "queuedJump") return "jump";
  if (phase === "queuedReplay") return "replay";
  return null;
}

export function moveEndAction(phase: MovePhase, ended: Viewport, live: Viewport) {
  if (phase === "queuedJump" || phase === "queuedReplay" || !sameViewport(ended, live)) return "ignore";
  return phase === "replay" ? "replay" : "record";
}

export function recordView(history: ViewHistory, current: MapViewState): ViewHistory {
  const previous = history.current.landing;
  const sameLine = previous?.block === current.landing?.block && previous?.line === current.landing?.line;
  if (sameLine && sameViewport(history.current, current)) return { ...history, current };
  return { back: [...history.back.slice(-49), history.current], current, forward: [] };
}

export function stepView(history: ViewHistory, direction: "back" | "forward"): ViewHistory {
  const from = history[direction];
  if (!from.length) return history;
  const opposite = direction === "back" ? "forward" : "back";
  const target = from[from.length - 1];
  const landing = target.landing;
  const previous = history.current.landing;
  const current = landing && landing !== previous
    ? { ...target, landing: { ...landing, seq: Math.max(landing.seq, previous?.seq ?? 0) + 1 } }
    : target;
  return {
    ...history,
    [direction]: from.slice(0, -1),
    current,
    [opposite]: [...history[opposite], history.current],
  };
}

export function chatLanding(request: MapRequest, geo: Geo, symbols: SymbolRow[]) {
  if (!request.code || request.ids.length !== 1) return null;
  const [id] = request.ids;
  const node = geo.nodes.get(geo.blockOf(id) ?? "");
  if (!node) return null;
  if (node.kind === "block") {
    const line = request.line ?? symbols.find((symbol) => symbol.id === id)?.line ?? node.sym?.line ?? 1;
    return { block: node.id, line };
  }
  if (node.kind !== "file") return null;
  if (geo.nodes.has(id + TOP)) return { block: id + TOP, line: request.line ?? 1 };
  const { line } = request;
  if (line === undefined) return null;
  const block = node.children.find((child) => {
    const symbol = geo.nodes.get(child)?.sym;
    return symbol && symbol.line <= line && line <= symbol.end_line;
  });
  return block ? { block, line } : null;
}

export const CHAT_ZOOM = 1.1;

export function landingAtZoom(landing: Landing | null, zoom: number) {
  return landing?.fromChat && zoom < CHAT_ZOOM * HYST ? null : landing;
}

export function codeCenter(
  [left, top, width, height]: readonly [number, number, number, number],
  start: number, end: number, line: number, viewportWidth: number, zoom = CHAT_ZOOM,
) {
  const at = landingIn(Math.max(0, Math.min(line, end) - start), height, end - start + 1);
  const x = left + Math.min(width / 2, (viewportWidth / 2 - 40) / zoom);
  return { x, y: top + at.y, zoom };
}

type Box = readonly [left: number, top: number, width: number, height: number];

/** The blocks drawn at a level; with `within`, only those that show one of these nodes or lie inside one. */
export function blocksAtLevel(geo: Geo, level: number, within?: string[]): string[] {
  const blocks = [...geo.nodes.values()].filter((node) => isItem(node, itemRank(level))).map((node) => node.id);
  if (!within) return blocks;
  const wanted = new Set(within.map((id) => shownAs(geo, id, level) ?? id));
  return blocks.filter((block) => {
    for (let id: string | null = block; id; id = geo.nodes.get(id)?.parent ?? null) if (wanted.has(id)) return true;
    return false;
  });
}

/** Where to centre a view of this size (in map units) so that it shows a block: where it is centred
 * now if a block is there, else on the nearest block, or on its top left part if it is bigger than the view. */
export function centerOnBlock(blocks: Box[], center: { x: number; y: number }, view: { width: number; height: number }) {
  let nearest: Box | undefined;
  let shortest = Infinity;
  for (const block of blocks) {
    const [left, top, width, height] = block;
    const distance = Math.hypot(
      Math.max(left - center.x, 0, center.x - left - width),
      Math.max(top - center.y, 0, center.y - top - height),
    );
    if (distance < shortest) [nearest, shortest] = [block, distance];
  }
  if (!nearest || shortest === 0) return center;
  const [left, top, width, height] = nearest;
  return { x: left + Math.min(width / 2, view.width * 0.45), y: top + Math.min(height / 2, view.height * 0.45) };
}

export function mapShortcut(event: Pick<KeyboardEvent, "key"> & Partial<KeyboardEvent>) {
  const mod = event.metaKey || event.ctrlKey;
  if (event.key === "Escape") return "clear";
  if (event.shiftKey && event.code === "Digit1") return "fit";
  if (event.shiftKey && event.code === "Digit2") return "selection";
  if (!mod && !event.shiftKey && !event.repeat && event.key.toLowerCase() === "l") return "lock";
  if (mod && event.key.toLowerCase() === "a") return "all";
  if (mod && event.key.toLowerCase() === "c") return "copy";
  return null;
}

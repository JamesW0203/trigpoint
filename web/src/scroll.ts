/** Can a scrolling box still move the way the wheel turns? Then the wheel is the box's; once it
 * is at its end (or that axis does not scroll at all), the wheel goes on to the map. */
export interface ScrollBox {
  scrollTop: number;
  scrollLeft: number;
  clientHeight: number;
  clientWidth: number;
  scrollHeight: number;
  scrollWidth: number;
  /** whether each axis scrolls (`overflow` auto or scroll, not hidden or visible) */
  x: boolean;
  y: boolean;
}

export function canScroll(b: ScrollBox, dx: number, dy: number): boolean {
  const y = b.y && (dy < 0 ? b.scrollTop > 0 : dy > 0 && b.scrollTop + b.clientHeight < b.scrollHeight - 1);
  const x = b.x && (dx < 0 ? b.scrollLeft > 0 : dx > 0 && b.scrollLeft + b.clientWidth < b.scrollWidth - 1);
  return x || y;
}

/** Does a card's scrolling part take this wheel turn? Only on a selected card, and only while it can
 * still move that way; otherwise (an unselected card, or one at its end) the map pans. */
export const takesWheel = (selected: boolean, b: ScrollBox, dx: number, dy: number) => selected && canScroll(b, dx, dy);

export const scrolls = (overflow: string) => overflow === "auto" || overflow === "scroll";

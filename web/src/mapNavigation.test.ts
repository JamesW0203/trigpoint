import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ReactFlowProvider } from "@xyflow/react";
import { MapControls } from "./MapView";
import { setLang } from "./i18n";
import {
  CHAT_ZOOM, initialHistory, landingAtZoom, mapShortcut, moveEndAction, recordView, startMove, stepView, type MapViewState,
} from "./mapNavigation";

const origin: MapViewState = { x: 26, y: -15, zoom: 0.05, lock: 2, selection: ["app"], landing: null };
const code = { x: -340, y: 210, zoom: 1.1, lock: 4, selection: ["app.run"], landing: { block: "app.run", line: 7, seq: 1 } };

describe("map movement events", () => {
  it("ignores an interrupted animation before a replay or replacement jump starts", () => {
    const midway = { x: 10, y: 42, zoom: 0.32 };
    for (const queued of ["queuedReplay", "queuedJump"] as const) {
      expect(moveEndAction(queued, midway, midway)).toBe("ignore");
      const started = startMove(queued);
      expect(moveEndAction(started, midway, code)).toBe("ignore");
      expect(moveEndAction(started, code, code)).toBe(queued === "queuedReplay" ? "replay" : "record");
    }
  });

  it("records fit and manual moves even if the last replay end was superseded", () => {
    const fit = startMove("replay");
    expect(moveEndAction(fit, origin, origin)).toBe("record");
    const fitted = recordView(initialHistory(code), { ...origin, landing: null });
    const updated = { ...fitted.current, selection: ["new"], lock: 3 };
    const next = recordView(recordView(fitted, updated), code);
    expect(stepView(next, "back").current).toEqual(updated);
    expect(next.back[0]).toEqual(code);
  });
});

describe("map view history", () => {
  it("keeps the Chat landing through rounding and zooming in, then releases it on zoom out", () => {
    const target = { ...code.landing, fromChat: true };
    expect(landingAtZoom(target, CHAT_ZOOM - Number.EPSILON)).toBe(target);
    expect(landingAtZoom(target, 1.15)).toBe(target);
    expect(landingAtZoom(target, 1)).toBe(target);
    expect(landingAtZoom(target, 0.8)).toBeNull();
    expect(landingAtZoom(null, 1.15)).toBeNull();
    expect(landingAtZoom(code.landing, 0.8)).toBe(code.landing);
  });

  it("issues a fresh scroll request when returning to a code line from the overview", () => {
    const previous = stepView(recordView(initialHistory(origin), code), "back");
    const revisited = stepView(previous, "forward");
    expect(revisited.current.landing).not.toBe(code.landing);
    expect(revisited.current.landing).toEqual({ ...code.landing, seq: 2 });
    expect(code.landing.seq).toBe(1);
  });

  it("starts at the fitted map and restores the viewport and code context both ways", () => {
    const start = initialHistory(origin);
    expect(stepView(start, "back")).toBe(start);
    expect(stepView(start, "forward")).toBe(start);
    const jumped = recordView(start, code);
    const previous = stepView(jumped, "back");
    expect(previous.current).toEqual(origin);
    expect(previous.back).toHaveLength(0);
    expect(stepView(previous, "forward")).toEqual({
      ...jumped, current: { ...code, landing: { ...code.landing, seq: 2 } },
    });
  });

  it("ignores a replay's move end, but a new pan or zoom discards the forward branch", () => {
    const previous = stepView(recordView(initialHistory(origin), code), "back");
    const settled = recordView(previous, { ...origin, selection: [] });
    expect(settled.forward).toEqual([code]);
    expect(settled.back).toHaveLength(0);
    const panned = recordView(settled, { ...origin, x: 42 });
    expect(panned.forward).toHaveLength(0);
    expect(stepView(panned, "back").current.selection).toEqual([]);
    expect(recordView(previous, { ...origin, zoom: 0.8 }).forward).toHaveLength(0);
  });

  it("keeps the most recent 50 stops", () => {
    let history = initialHistory(origin);
    for (let index = 1; index <= 60; index++) history = recordView(history, { ...origin, y: index });
    expect(history.back).toHaveLength(50);
    expect(history.back[0].y).toBe(10);
  });

  it("can revisit two lines that scroll to the same place on a tall card", () => {
    const second = { ...code, landing: { ...code.landing, line: 310, seq: 2 } };
    const jumped = recordView(initialHistory(code), second);
    const back = stepView(jumped, "back");
    expect(back.current).toEqual({ ...code, landing: { ...code.landing, seq: 3 } });
    const replay = recordView(back, { ...code, landing: { ...code.landing, seq: 3 } });
    expect(stepView(replay, "forward").current).toEqual({ ...second, landing: { ...second.landing, seq: 4 } });
  });
});

describe("map controls", () => {
  it("labels the arrows in both languages and enables only available directions", () => {
    const start = initialHistory(origin);
    const jumped = recordView(start, code);
    try {
      for (const lang of ["zh", "en"] as const) {
        setLang(lang);
        for (const history of [start, jumped, stepView(jumped, "back")]) {
          const controls = createElement(MapControls, { history, onStep: () => {} });
          const html = renderToStaticMarkup(createElement(ReactFlowProvider, { children: controls }));
          const labels = lang === "zh" ? { back: "后退", forward: "前进" } : { back: "Back", forward: "Forward" };
          for (const direction of ["back", "forward"] as const) {
            const label = labels[direction];
            const button = html.match(new RegExp(`<button[^>]*aria-label="${label}"[^>]*>`))?.[0];
            expect(button).toContain(`title="${label}"`);
            expect(button?.includes("disabled")).toBe(!history[direction].length);
          }
          for (const action of ["zoomin", "zoomout", "fitview"]) expect(html).toContain(`react-flow__controls-${action}`);
        }
      }
    } finally {
      setLang("zh");
    }
  });
});

describe("map keyboard actions", () => {
  it("leaves undo, redo and browser history alone, even outside an input", () => {
    for (const modifier of [{ ctrlKey: true }, { metaKey: true }]) {
      expect(mapShortcut({ ...modifier, key: "z" })).toBeNull();
      expect(mapShortcut({ ...modifier, shiftKey: true, key: "Z" })).toBeNull();
      expect(mapShortcut({ ...modifier, key: "y" })).toBeNull();
    }
    expect(mapShortcut({ altKey: true, key: "ArrowLeft" })).toBeNull();
    expect(mapShortcut({ altKey: true, key: "ArrowRight" })).toBeNull();
    expect(mapShortcut({ shiftKey: true, key: "!", code: "Digit1" })).toBe("fit");
    expect(mapShortcut({ shiftKey: true, key: "@", code: "Digit2" })).toBe("selection");
  });
});

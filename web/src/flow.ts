/**
 * Laying out the children of one box on the map so their calls read as a flow, left to right, the
 * way flowchart tools (Graphviz dot, dagre, ELK "layered") draw a graph. This is the Sugiyama method:
 *
 * 1. Children linked by calls form groups. A child linked to nothing is left to the box's own packing.
 * 2. Each group becomes a graph without cycles: a call back up a chain is laid out as if reversed.
 * 3. Every child gets a column one right of its furthest caller, so a call goes left to right. An
 *    entry point that nothing calls moves right, next to the first thing it calls.
 * 4. The order inside each column is the one with the fewest crossing lines: sweep the columns left
 *    to right and back, moving each child to the mean position of its neighbours (barycenter). A
 *    call that skips columns is followed through invisible stops when the expanded graph is small.
 * 5. Each child then moves as close as it can to the height of its neighbours without overlapping
 *    or leaving its order. A column too tall for the group's shape wraps into several, and a flow
 *    far wider than the whole box would be wraps into rows (what ELK calls graph wrapping).
 */

/** a call from child `from` to child `to`; weight: how many calls, imports or inheritances */
export interface Link {
  from: number;
  to: number;
  weight: number;
}

/** children laid out together, positions relative to the group's top left corner */
export interface FlowGroup {
  members: number[];
  pos: [number, number][];
  w: number;
  h: number;
}

/** how many sweeps look for fewer crossings, and how many passes move children toward their neighbours */
const SWEEPS = 12;
const ALIGN_PASSES = 4;
/** a column taller than this times the side of a square holding the group wraps */
const WRAP = 1.6;
/** a flow wider than this times the width of its whole box wraps into rows */
const WIDE_FLOW = 2;
const MAX_EXPANDED_LINKS = 3000;

function components(count: number, links: Link[]) {
  const root = Array.from({ length: count }, (_, index) => index);
  const find = (index: number) => {
    while (root[index] !== index) {
      root[index] = root[root[index]];
      index = root[index];
    }
    return index;
  };
  const active = links.filter(({ from, to, weight }) => from !== to && weight > 0);
  for (const { from, to } of active) root[find(from)] = find(to);
  const byRoot = new Map<number, { members: number[]; edges: Link[] }>();
  for (const index of root.keys()) {
    const parent = find(index);
    if (!byRoot.has(parent)) byRoot.set(parent, { members: [], edges: [] });
    byRoot.get(parent)!.members.push(index);
  }
  for (const edge of active) byRoot.get(find(edge.from))!.edges.push(edge);
  const groups = [];
  const alone: number[] = [];
  for (const group of byRoot.values()) {
    if (group.members.length === 1) alone.push(group.members[0]);
    else groups.push(group);
  }
  return { groups, alone };
}

export function flowGroups(
  sizes: [number, number][], links: Link[], gap: number, columnGap: number, aspect: number,
): { groups: FlowGroup[]; alone: number[] } {
  const { groups, alone } = components(sizes.length, links);
  const area = sizes.reduce((total, [width, height]) => total + (width + gap) * (height + gap), 0);
  const wrapAt = Math.sqrt(area * aspect) * WIDE_FLOW;
  return { groups: groups.map(({ members, edges }) => layered(members, sizes, edges, gap, columnGap, aspect, wrapAt)), alone };
}

export function flowColumns(count: number, links: Link[]): number[][] {
  const { groups, alone } = components(count, links);
  const ordered = groups.flatMap(({ members, edges }) => {
    const columns = orderedColumns(members, acyclicLinks(members, edges));
    return columns.map((column) => column.map((index) => members[index]));
  });
  return ordered.concat(alone.map((index) => [index]));
}

// ---- no cycles: a depth-first walk, entry points first, reverses the calls back up its path ----
function acyclicLinks(members: number[], links: Link[]): Link[] {
  const local = new Map(members.map((member, index) => [member, index]));
  const outgoing: { to: number; weight: number }[][] = members.map(() => []);
  const hasCaller = new Uint8Array(members.length);
  for (const link of links) {
    const to = local.get(link.to)!;
    hasCaller[to] = 1;
    outgoing[local.get(link.from)!].push({ to, weight: link.weight });
  }
  for (const edges of outgoing) edges.sort((first, second) => second.to - first.to);
  const starts = [...members.keys()].sort((first, second) => hasCaller[first] - hasCaller[second]);
  const state = new Uint8Array(members.length); // 0 not seen, 1 on the path, 2 done
  const dag = new Map<string, Link>();
  for (const start of starts) {
    if (state[start]) continue;
    const path = [start];
    state[start] = 1;
    while (path.length) {
      const current = path[path.length - 1];
      const edge = outgoing[current].pop();
      if (!edge) {
        state[current] = 2;
        path.pop();
        continue;
      }
      const [from, to] = state[edge.to] === 1 ? [edge.to, current] : [current, edge.to];
      const key = `${from}>${to}`;
      const existing = dag.get(key);
      if (existing) existing.weight += edge.weight;
      else dag.set(key, { from, to, weight: edge.weight });
      if (!state[edge.to]) {
        state[edge.to] = 1;
        path.push(edge.to);
      }
    }
  }
  return [...dag.values()];
}

/** a linked child, or an invisible stop on a long call */
interface Neighbour {
  id: number;
  weight: number;
}

/** The mean position of these neighbours by link weight (the barycenter); `alone` when there are none. */
function barycenter(neighbours: Neighbour[], positionOf: (id: number) => number, alone: number): number {
  const weights = neighbours.reduce((total, neighbour) => total + neighbour.weight, 0);
  if (!weights) return alone;
  return neighbours.reduce((total, neighbour) => total + positionOf(neighbour.id) * neighbour.weight, 0) / weights;
}

function orderedColumns(members: number[], edges: Link[]): number[][] {
  const n = members.length;
  const preds: number[][] = members.map(() => []);
  const succs: number[][] = members.map(() => []);
  for (const e of edges) {
    preds[e.to].push(e.from);
    succs[e.from].push(e.to);
  }

  // ---- columns: one right of the furthest caller; entry points move next to what they call ------
  const column = new Array(n).fill(0);
  const left = preds.map((p) => p.length);
  const queue = [...Array(n).keys()].filter((v) => left[v] === 0);
  for (let q = 0; q < queue.length; q++) {
    const v = queue[q];
    for (const s of succs[v]) {
      column[s] = Math.max(column[s], column[v] + 1);
      if (--left[s] === 0) queue.push(s);
    }
  }
  for (let entry = 0; entry < n; entry++) {
    if (preds[entry].length || !succs[entry].length) continue;
    const firstCallee = succs[entry].reduce((first, target) => Math.min(first, column[target]), Infinity);
    column[entry] = firstCallee - 1;
  }
  const used = [...new Set(column)].sort((a, b) => a - b);
  const dense = new Map(used.map((c, i) => [c, i]));
  for (let v = 0; v < n; v++) column[v] = dense.get(column[v])!;
  const ncol = used.length;

  // ---- order inside the columns: invisible stops for long calls, then barycenter sweeps ---------
  const order: number[][] = Array.from({ length: ncol }, () => []);
  column.forEach((rank, index) => order[rank].push(index));
  if (ncol === n) return order;
  const segments = edges.reduce((total, edge) => total + column[edge.to] - column[edge.from], 0);
  const expand = segments <= MAX_EXPANDED_LINKS;
  const up: Neighbour[][] = members.map(() => []);
  const down: Neighbour[][] = members.map(() => []);
  const link = (a: number, b: number, weight: number) => {
    down[a].push({ id: b, weight });
    up[b].push({ id: a, weight });
  };
  for (const edge of edges) {
    if (!expand) {
      link(edge.from, edge.to, edge.weight);
      continue;
    }
    let prev = edge.from;
    for (let rank = column[edge.from] + 1; rank < column[edge.to]; rank++) {
      const stop = up.length;
      order[rank].push(stop);
      up.push([]);
      down.push([]);
      link(prev, stop, edge.weight);
      prev = stop;
    }
    link(prev, edge.to, edge.weight);
  }
  const place = new Array(up.length).fill(0);
  const index = (o: number[][]) => o.forEach((col) => col.forEach((v, i) => (place[v] = i)));
  const crossings = (columns: number[][]) => {
    index(columns);
    let total = 0;
    for (let rank = 0; rank + 1 < columns.length; rank++) {
      const targetCounts = new Uint32Array(columns[rank + 1].length + 1);
      let seen = 0;
      for (const source of columns[rank]) {
        for (const target of down[source]) {
          let below = seen;
          for (let slot = place[target.id] + 1; slot > 0; slot -= slot & -slot) below -= targetCounts[slot];
          total += below;
        }
        for (const target of down[source]) {
          for (let slot = place[target.id] + 1; slot < targetCounts.length; slot += slot & -slot) targetCounts[slot]++;
          seen++;
        }
      }
    }
    return total;
  };
  const sweep = (o: number[][], downward: boolean) => {
    index(o);
    const cols = downward ? [...Array(ncol).keys()].slice(1) : [...Array(ncol).keys()].reverse().slice(1);
    for (const c of cols) {
      if (o[c].length === 1) continue;
      const key = new Map<number, number>();
      for (const v of o[c]) key.set(v, barycenter(downward ? up[v] : down[v], (id) => place[id], place[v]));
      o[c] = o[c].slice().sort((a, b) => key.get(a)! - key.get(b)! || place[a] - place[b]);
      o[c].forEach((v, i) => (place[v] = i));
    }
  };
  let best = order.slice();
  let fewest = expand ? crossings(order) : Infinity;
  for (let pass = 0; pass < SWEEPS && fewest > 0; pass++) {
    sweep(order, pass % 2 === 0);
    if (!expand) continue;
    const count = crossings(order);
    if (count < fewest) {
      fewest = count;
      best = order.slice();
    }
  }
  return expand ? best.map((col) => col.filter((index) => index < n)) : order;
}

/** One group, laid out in columns. `members` are in source order, which breaks every tie. */
function layered(
  members: number[], sizes: [number, number][], links: Link[], gap: number, columnGap: number, aspect: number, wrapAt: number,
): FlowGroup {
  const n = members.length;
  const size = members.map((member) => sizes[member]);
  const edges = acyclicLinks(members, links);
  const order = orderedColumns(members, edges);
  const ncol = order.length;

  // ---- columns too tall for the group's shape wrap, in order --------------------------------------
  const area = size.reduce((a, [w, h]) => a + (w + columnGap) * (h + gap), 0);
  const tallest = size.reduce((height, entry) => Math.max(height, entry[1]), 0);
  const limit = Math.max(tallest, Math.sqrt(area) * WRAP);
  const strips: number[][] = [];
  const stripsOf: number[][] = [];
  for (const col of order) {
    const mine: number[] = [];
    let strip: number[] = [];
    let height = 0;
    for (const v of col) {
      if (strip.length && height + size[v][1] > limit) {
        mine.push(strips.length);
        strips.push(strip);
        strip = [];
        height = 0;
      }
      strip.push(v);
      height += size[v][1] + gap;
    }
    mine.push(strips.length);
    strips.push(strip);
    stripsOf.push(mine);
  }
  const x = new Array(n).fill(0);
  let cx = 0;
  for (let c = 0; c < ncol; c++) {
    stripsOf[c].forEach((s, i) => {
      let width = 0;
      for (const member of strips[s]) {
        x[member] = cx;
        width = Math.max(width, size[member][0]);
      }
      cx += width + (i + 1 < stripsOf[c].length ? gap : columnGap);
    });
  }

  // ---- heights: each child toward its neighbours, order and spacing kept -------------------------
  const y = new Array(n).fill(0);
  for (const strip of strips) {
    let top = 0;
    for (const v of strip) {
      y[v] = top;
      top += size[v][1] + gap;
    }
  }
  const neighbours: Neighbour[][] = members.map(() => []);
  for (const e of edges) {
    neighbours[e.from].push({ id: e.to, weight: e.weight });
    neighbours[e.to].push({ id: e.from, weight: e.weight });
  }
  const centre = (v: number) => y[v] + size[v][1] / 2;
  for (let pass = 0; pass < ALIGN_PASSES; pass++) {
    const seq = pass % 2 === 0 ? strips : strips.slice().reverse();
    for (const strip of seq) {
      const want = strip.map((v) => barycenter(neighbours[v], centre, centre(v)) - size[v][1] / 2);
      const tops = spaced(want, strip.map((v) => size[v][1]), gap);
      strip.forEach((v, i) => (y[v] = tops[i]));
    }
  }

  // ---- a flow too wide for the box's shape wraps into rows, like a line of text ------------------
  const spans = order.map((column) => {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const member of column) {
      x0 = Math.min(x0, x[member]);
      x1 = Math.max(x1, x[member] + size[member][0]);
      y0 = Math.min(y0, y[member]);
      y1 = Math.max(y1, y[member] + size[member][1]);
    }
    return { x0, x1, y0, y1 };
  });
  const rowsOf = (width: number) => {
    const placed: { start: number; end: number; dx: number; dy: number }[] = [];
    let top = 0, widest = 0;
    for (let start = 0; start < ncol;) {
      const left = spans[start].x0;
      let end = start + 1, low = spans[start].y0, high = spans[start].y1;
      while (end < ncol && spans[end].x1 - left <= width) {
        low = Math.min(low, spans[end].y0);
        high = Math.max(high, spans[end].y1);
        end++;
      }
      placed.push({ start, end, dx: -left, dy: top - low });
      widest = Math.max(widest, spans[end - 1].x1 - left);
      top += high - low + columnGap;
      start = end;
    }
    return { placed, w: widest, h: top - columnGap };
  };
  const fit = (row: { w: number; h: number }) => Math.max(row.w, row.h * aspect);
  let wrapped = rowsOf(spans[ncol - 1].x1);
  if (ncol > 2 && wrapped.w > wrapAt) {
    let lower = spans.reduce((width, span) => Math.max(width, span.x1 - span.x0), 0);
    let upper = wrapped.w;
    while (upper - lower > 0.5) {
      const width = (lower + upper) / 2;
      const candidate = rowsOf(width);
      if (fit(candidate) < fit(wrapped)) wrapped = candidate;
      if (candidate.w > candidate.h * aspect) upper = width;
      else lower = width;
    }
  }
  const pos: [number, number][] = new Array(n);
  for (const row of wrapped.placed) {
    for (let rank = row.start; rank < row.end; rank++) {
      for (const member of order[rank]) pos[member] = [x[member] + row.dx, y[member] + row.dy];
    }
  }
  return { members, pos, w: wrapped.w, h: wrapped.h };
}

/**
 * Tops for boxes stacked in this order, each at least `gap` below the one before, as close as
 * possible (least squares) to the tops wanted. With z = top minus the stack above it, this is a
 * non-decreasing fit to the wanted z's: pool adjacent violators.
 */
export function spaced(want: number[], heights: number[], gap: number): number[] {
  const offset: number[] = [];
  let acc = 0;
  for (const h of heights) {
    offset.push(acc);
    acc += h + gap;
  }
  const blocks: { mean: number; count: number }[] = [];
  want.forEach((w, i) => {
    blocks.push({ mean: w - offset[i], count: 1 });
    while (blocks.length > 1 && blocks[blocks.length - 2].mean > blocks[blocks.length - 1].mean) {
      const b = blocks.pop()!;
      const a = blocks[blocks.length - 1];
      a.mean = (a.mean * a.count + b.mean * b.count) / (a.count + b.count);
      a.count += b.count;
    }
  });
  const tops: number[] = [];
  for (const b of blocks) for (let k = 0; k < b.count; k++) tops.push(b.mean + offset[tops.length]);
  return tops;
}

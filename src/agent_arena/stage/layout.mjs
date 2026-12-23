// Where everything stands. Given the graph (graph.mjs), place each thing on the stage: columns
// from left to right in the order the work flows, groups as regions around their members, and
// the soft strokes and loops between them.
//
// Nothing is placed by hand, so two agents and two hundred use the same rules. A group picks how
// much room each member gets from how many members it has: full tiles for a few, one line each
// for a dozen, a dot each for a crowd. A folded group is one line however many it holds.
//
// Pure: no page. The tests run this file under Node.

export const SIZE = {
  you: [204, 112],
  tile: [196, 118],
  hero: [252, 140],
  line: [196, 46],
  dot: [26, 26],
  tests: [108, 118],
  testsLine: [108, 46],
  plan: [196, 136],
  result: [208, 152],
  answer: [240, 152],
  note: [204, 104],
  review: [196, 66],
  head: 40, // a region's title row
  rail: 38, // the room under a take's row for its loop
  pad: 12,
  gap: 8,
  columnGap: 52,
  stackGap: 18,
  folded: [264, 78],
};

const MANY_TILES = 6; // up to this many members get a full tile each
const MANY_LINES = 24; // up to this many get a line each; beyond that, a dot each

const CROWD = 60; // with more agents than this on the stage, every group shows one step less
const DENSER = { tile: "line", line: "dot", dot: "dot" };

// `total` is how many agents are on the whole stage: a team of ten gets a line each when it is
// alone, and a dot each when it is one of ten such teams.
export function densityFor(count, wanted, total = 0) {
  if (wanted) return wanted;
  const own = count <= MANY_TILES ? "tile" : count <= MANY_LINES ? "line" : "dot";
  return total > CROWD && count > 3 ? DENSER[own] : own;
}

function grid(count, density) {
  if (density === "dot") return Math.max(6, Math.ceil(Math.sqrt(count * 1.9)));
  if (density === "line") return Math.max(1, Math.ceil(count / 8));
  return count <= 3 ? 1 : count <= 6 ? 2 : 3;
}

// ---------------------------------------------------------------- measuring, bottom up

// A note is as tall as its text needs, at 28 characters to a line of 15 pixels. It never scrolls.
export function noteHeight(note) {
  const lines = Math.ceil(String(note.text || "").length / 28);
  return Math.max(SIZE.note[1], 44 + 15 * lines + (note.actions?.length ? 34 : 0));
}

function measure(node, context) {
  const { folded, density, crowded } = context;
  if (node.kind === "step") return { node, mode: "card", w: 182, h: 74 + Math.max(node.routes.length, 1) * 17, kids: [] };
  if (node.kind === "group") {
    if (folded.has(node.id)) return { node, mode: "folded", w: SIZE.folded[0], h: SIZE.folded[1], kids: [] };
    return node.type === "take" ? measureTake(node, context) : measureTeam(node, context);
  }
  if (node.kind === "seat") {
    const mode = context.mode || (crowded ? "line" : "tile");
    const [w, h] = SIZE[mode];
    return { node, mode, w, h, kids: [] };
  }
  if (node.kind === "tests") {
    const [w, h] = context.mode === "line" ? SIZE.testsLine : SIZE.tests;
    return { node, mode: context.mode === "line" ? "line" : "card", w, h, kids: [] };
  }
  const [w, least] = SIZE[node.kind] || SIZE.tile;
  const h = node.kind === "note" ? noteHeight(node) : least;
  return { node, mode: density.get(node.id) || "card", w, h, kids: [] };
}

function measureTake(node, context) {
  if (node.alone) return measureAlone(node, context);
  const mode = context.takeMode;
  // The builder is the one at work; whoever reviews it is a smaller seat beside what judges it.
  const shown = node.members.filter((member) => !(member.under && mode === "line"));
  const kids = shown.map((member) => measure(member, { ...context, mode: member.role === "reviews" ? "line" : mode }));
  const rowHeight = Math.max(...kids.filter((kid) => !kid.node.under).map((kid) => (kid.node.role === "reviews" && mode !== "line" ? SIZE.tile[1] : kid.h)));
  const x = row(kids, SIZE.pad, SIZE.head, rowHeight, SIZE.gap);
  const w = x - SIZE.gap + SIZE.pad;
  const rail = mode === "line" ? 0 : SIZE.rail;
  return { node, mode: mode === "line" ? "slim" : "open", w, h: SIZE.head + rowHeight + rail + SIZE.pad - (rail ? 4 : 0), kids, rowHeight };
}

// The only take has no frame: its agent stands on the stage with what judges it beside it.
function measureAlone(node, context) {
  const few = context.total <= 2;
  const kids = node.members.map((member, index) => measure(member, { ...context, mode: member.role === "reviews" ? "line" : few && index === 0 ? "hero" : "tile" }));
  const rowHeight = Math.max(...kids.filter((kid) => !kid.node.under).map((kid) => (kid.node.role === "reviews" ? SIZE.tile[1] : kid.h)));
  const x = row(kids, 0, 0, rowHeight, SIZE.gap + 6);
  return { node, mode: "bare", w: x - SIZE.gap - 6, h: rowHeight, kids, rowHeight };
}

// Stand a take's members in a row. A reviewer sits at the top of its place with what it sent
// back under it; everything else is centred on the row.
function row(kids, left, top, rowHeight, gap) {
  let x = left;
  const placed = new Map();
  for (const kid of kids) {
    const above = kid.node.under ? placed.get(kid.node.under) : null;
    if (above) {
      kid.dx = above.dx;
      kid.dy = above.dy + above.h + 6;
      continue;
    }
    kid.dx = x;
    kid.dy = top + (kid.node.role === "reviews" ? 0 : (rowHeight - kid.h) / 2);
    placed.set(kid.node.id, kid);
    x += kid.w + gap;
  }
  return x;
}

function measureTeam(node, context) {
  const seats = node.members.filter((member) => member.kind === "seat");
  const groups = node.members.filter((member) => member.kind === "group");
  const mode = densityFor(seats.length, context.density.get(node.id), context.total);
  const kids = [];
  let y = SIZE.head;
  let w = 0;
  if (node.lead) {
    const lead = measure(node.lead, { ...context, mode: mode === "tile" ? "tile" : "line" });
    lead.dx = SIZE.pad;
    lead.dy = y;
    kids.push(lead);
    y += lead.h + SIZE.gap;
    w = Math.max(w, lead.w);
  }
  if (seats.length) {
    const columns = grid(seats.length, mode);
    const gap = mode === "dot" ? 6 : SIZE.gap;
    const [cw, ch] = SIZE[mode];
    // Lines and tiles fill a column before starting the next; dots run across like text.
    const rows = Math.ceil(seats.length / columns);
    seats.forEach((member, index) => {
      const kid = measure(member, { ...context, mode });
      const column = mode === "dot" ? index % columns : Math.floor(index / rows);
      const row = mode === "dot" ? Math.floor(index / columns) : index % rows;
      kid.dx = SIZE.pad + column * (cw + gap);
      kid.dy = y + row * (ch + gap);
      kids.push(kid);
    });
    const usedColumns = mode === "dot" ? Math.min(columns, seats.length) : Math.ceil(seats.length / rows);
    w = Math.max(w, usedColumns * cw + (usedColumns - 1) * gap);
    y += rows * ch + (rows - 1) * gap + SIZE.gap;
  }
  for (const group of groups) {
    const kid = measure(group, context);
    kid.dx = SIZE.pad;
    kid.dy = y;
    kids.push(kid);
    y += kid.h + SIZE.gap;
    w = Math.max(w, kid.w);
  }
  return { node, mode, w: Math.max(w, 232) + SIZE.pad * 2, h: y - SIZE.gap + SIZE.pad, kids };
}

// ---------------------------------------------------------------- placing, top down

function place(measured, x, y, depth, parent, out) {
  const box = {
    id: measured.node.id,
    node: measured.node,
    kind: measured.node.kind,
    mode: measured.mode,
    x,
    y,
    w: measured.w,
    h: measured.h,
    depth,
    parent,
    rowHeight: measured.rowHeight || 0,
  };
  out.push(box);
  for (const kid of measured.kids) place(kid, x + kid.dx, y + kid.dy, depth + 1, box.id, out);
  return box;
}

// Split a tall stack into side-by-side stacks, so a wide stage is used rather than scrolled.
// `beside` is the width everything else on the stage takes: the whole picture should come out
// near the shape of the window, not just this column.
function wrap(items, aspect, beside = 0) {
  if (items.length < 4) return [items];
  let best = [items];
  let bestScore = Infinity;
  for (let columns = 1; columns <= Math.min(8, items.length); columns += 1) {
    const per = Math.ceil(items.length / columns);
    const stacks = [];
    for (let index = 0; index < items.length; index += per) stacks.push(items.slice(index, index + per));
    const width = stacks.reduce((total, stack) => total + Math.max(...stack.map((item) => item.w)), 0) + (stacks.length - 1) * SIZE.stackGap;
    const height = Math.max(...stacks.map((stack) => stack.reduce((total, item) => total + item.h, 0) + (stack.length - 1) * SIZE.stackGap));
    const score = Math.abs(Math.log((width + beside) / height / aspect));
    if (score < bestScore) {
      best = stacks;
      bestScore = score;
    }
  }
  return best;
}

// The work flowing across the window: one column after another, each centred on the tallest.
function placeAcross(columns, aspect) {
  const widths = columns.map((column) => Math.max(...column.items.map((item) => item.w)) + SIZE.columnGap);
  const across = widths.reduce((total, width) => total + width, 0);
  const stacks = [];
  const trunks = new Map();
  let x = 0;
  columns.forEach((column, at) => {
    const split = column.grouped ? wrap(column.items, aspect, across - widths[at]) : [column.items];
    const first = x;
    const placed = split.map((items) => {
      const stack = { items, x, width: Math.max(...items.map((item) => item.w)), height: tall(items) };
      x += stack.width + SIZE.stackGap;
      return stack;
    });
    x += SIZE.columnGap - SIZE.stackGap;
    stacks.push(...placed);
    if (split.length > 1) trunks.set(column, { id: `column:${column.index}`, x: first, w: x - SIZE.columnGap - first, h: Math.max(...placed.map((stack) => stack.height)) });
  });
  const height = Math.max(0, ...stacks.map((stack) => stack.height));
  for (const stack of stacks) stack.y = (height - stack.height) / 2;
  for (const trunk of trunks.values()) trunk.y = (height - trunk.h) / 2;
  return { stacks, trunks, width: Math.max(0, x - SIZE.columnGap), height };
}

// The same work flowing down the window, for a window that is tall rather than wide: what
// comes before the teams in a row at the top, the teams under it, what they lead to at the foot.
function placeDown(columns, aspect) {
  const at = columns.findIndex((column) => column.grouped);
  const bands = [];
  // What an agent made stands beside it rather than under it, to keep the row short.
  const mini = (column) => {
    const made = column.items.filter((item) => item.node.kind === "plan");
    const rest = column.items.filter((item) => item.node.kind !== "plan");
    return [{ column, items: rest }, ...made.map((item) => ({ column, items: [item], beside: true }))].filter((part) => part.items.length);
  };
  if (at < 0) for (const column of columns) bands.push(mini(column));
  else {
    if (at > 0) bands.push(columns.slice(0, at).flatMap(mini));
    bands.push(wrap(columns[at].items, aspect * 1.7).map((items) => ({ column: columns[at], items })));
    for (const column of columns.slice(at + 1)) bands.push(mini(column));
  }
  const gap = 46;
  const sized = bands.map((band) => {
    const stacks = band.map((part) => ({ ...part, width: Math.max(...part.items.map((item) => item.w)), height: tall(part.items) }));
    const gaps = stacks.slice(1).map((stack, index) => (stack.beside || stack.column === stacks[index].column ? SIZE.stackGap : SIZE.columnGap));
    return { stacks, gaps, width: stacks.reduce((total, stack) => total + stack.width, 0) + gaps.reduce((total, one) => total + one, 0), height: Math.max(...stacks.map((stack) => stack.height)) };
  });
  const width = Math.max(0, ...sized.map((band) => band.width));
  const stacks = [];
  const trunks = new Map();
  let y = 0;
  for (const band of sized) {
    let x = (width - band.width) / 2;
    // Several teams or takes, one under another or side by side: one stroke reaches them all
    // and one leaves them, or strokes to the far ones would run across the near ones.
    const column = band.stacks[0].column;
    const teams = column.grouped && column.items.length > 1;
    if (teams) trunks.set(column, { id: `column:${column.index}`, x, y, w: band.width, h: band.height });
    band.stacks.forEach((stack, index) => {
      stacks.push({ items: stack.items, x, y: y + (teams ? 0 : (band.height - stack.height) / 2), width: stack.width, height: stack.height });
      x += stack.width + (band.gaps[index] || 0);
    });
    y += band.height + gap;
  }
  return { stacks, trunks, width, height: Math.max(0, y - gap) };
}

function tall(items) {
  return items.reduce((total, item) => total + item.h, 0) + (items.length - 1) * SIZE.stackGap;
}

// `options.free` is the room the picture has ({w, h}). With it, the work flows across or
// down, whichever lets it be drawn larger.
export function layout(graph, options = {}) {
  const folded = options.folded || new Set();
  const density = options.density || new Map();
  const free = options.free || null;
  const aspect = options.aspect || (free ? Math.max(0.8, free.w / Math.max(200, free.h)) : 1.5);
  const seats = graph.seats ? graph.seats.length : 0;
  const takes = graph.columns.flat().filter((node) => node.kind === "group" && node.type === "take").length;
  const context = { folded, density, total: seats, crowded: seats > 40, takeMode: takes > 4 ? "line" : "tile" };
  const columns = [];
  graph.columns.forEach((column, index) => {
    if (!column.length) return;
    const lone = column.length === 1 && column[0].kind === "seat" && seats <= 2;
    const items = column.map((node) => measure(node, lone ? { ...context, mode: "hero" } : context));
    columns.push({ index, items, grouped: column.some((node) => node.kind === "group"), ids: column.map((node) => node.id) });
  });
  let chosen = placeAcross(columns, aspect);
  let flow = "across";
  if (free && columns.length > 1 && options.flow !== "across") {
    const down = placeDown(columns, aspect);
    const size = (placed) => Math.min(1.15, free.w / Math.max(1, placed.width), free.h / Math.max(1, placed.height));
    if (options.flow === "down" || size(down) > size(chosen) + 0.05) {
      chosen = down;
      flow = "down";
    }
  }
  const boxes = [];
  for (const stack of chosen.stacks) {
    let y = stack.y;
    for (const item of stack.items) {
      place(item, stack.x, y, 0, "", boxes);
      y += item.h + SIZE.stackGap;
    }
  }
  if (graph.positions) {
    for (const box of boxes) {
      if (box.kind !== "step") continue;
      const stepId = box.node?.step?.id;
      const pos = stepId && graph.positions[stepId];
      if (pos && Number.isFinite(pos.x) && Number.isFinite(pos.y)) {
        box.x = pos.x;
        box.y = pos.y;
      }
    }
    if (boxes.length) {
      chosen.width = Math.max(chosen.width, ...boxes.map((box) => box.x + box.w));
      chosen.height = Math.max(chosen.height, ...boxes.map((box) => box.y + box.h));
    }
  }
  const byId = new Map(boxes.map((box) => [box.id, box]));
  const trunks = new Map();
  for (const [column, trunk] of chosen.trunks) for (const id of column.ids) trunks.set(id, trunk);
  const strokes = [];
  const drawn = new Set();
  for (const link of graph.links) {
    const from = trunks.get(link.from) || byId.get(link.from);
    const to = trunks.get(link.to) || byId.get(link.to);
    if (!from || !to) continue;
    const key = `${from.id}>${to.id}${link.kind === "fail" ? ":fail" : ""}`;
    if (drawn.has(key)) continue;
    drawn.add(key);
    let d;
    // Workflow jumps and returns travel beside the row. Never cut across another step.
    if (from.kind === "step" && to.kind === "step" && (flow === "across" ? to.x < from.x || to.x > from.x + from.w + SIZE.columnGap : to.y < from.y || to.y > from.y + from.h + 46)) {
      if (flow === "across") {
        const x1 = from.x + from.w / 2, x2 = to.x + to.w / 2;
        const lowY = Math.max(chosen.height, from.y + from.h, to.y + to.h);
        const y = lowY + 18 + Math.abs(x1 - x2) / 16;
        d = `M${x1} ${from.y + from.h} C${x1} ${y} ${x2} ${y} ${x2} ${to.y + to.h}`;
      } else {
        const y1 = from.y + from.h / 2, y2 = to.y + to.h / 2;
        const farX = Math.max(chosen.width, from.x + from.w, to.x + to.w);
        const x = farX + 18 + Math.abs(y1 - y2) / 16;
        d = `M${from.x + from.w} ${y1} C${x} ${y1} ${x} ${y2} ${to.x + to.w} ${y2}`;
      }
    } else if (to.x >= from.x + from.w - 1) {
      const x1 = from.x + from.w;
      const y1 = from.y + from.h / 2;
      const x2 = to.x;
      const y2 = to.y + to.h / 2;
      const reach = Math.max(24, (x2 - x1) / 2);
      d = `M${r(x1)} ${r(y1)} C${r(x1 + reach)} ${r(y1)} ${r(x2 - reach)} ${r(y2)} ${r(x2)} ${r(y2)}`;
    } else {
      const x1 = from.x + from.w / 2;
      const y1 = from.y + from.h;
      const x2 = to.x + to.w / 2;
      const y2 = to.y;
      const reach = Math.max(16, (y2 - y1) / 2);
      d = `M${r(x1)} ${r(y1)} C${r(x1)} ${r(y1 + reach)} ${r(x2)} ${r(y2 - reach)} ${r(x2)} ${r(y2)}`;
    }
    strokes.push({ id: key, kind: trunks.has(link.from) || trunks.has(link.to) ? "flow" : link.kind, from: from.id, to: to.id, d });
  }
  // A take's loop: from where the work is judged, back under the row to whoever builds it.
  const loops = [];
  for (const box of boxes) {
    if (box.kind !== "group" || box.node.type !== "take" || box.mode !== "open") continue;
    const kids = boxes.filter((kid) => kid.parent === box.id && !kid.node.under);
    const builder = kids[0];
    const judge = kids[kids.length - 1];
    if (!builder || !judge || builder === judge) continue;
    const bottom = box.y + SIZE.head + box.rowHeight;
    const x1 = judge.x + judge.w / 2;
    const x2 = builder.x + builder.w / 2;
    const dip = bottom + 24;
    loops.push({
      id: `${box.id}.loop`,
      group: box.id,
      d: `M${r(x1)} ${r(bottom + 3)} C${r(x1)} ${r(dip + 6)} ${r(x1 - 30)} ${r(dip)} ${r(x1 - 46)} ${r(dip)} L${r(x2 + 46)} ${r(dip)} C${r(x2 + 30)} ${r(dip)} ${r(x2)} ${r(dip + 6)} ${r(x2)} ${r(bottom + 5)}`,
      label: { x: (x1 + x2) / 2, y: dip },
      tip: { x: x2, y: bottom + 4 },
    });
  }
  return { boxes, byId, strokes, loops, width: chosen.width, height: chosen.height, flow };
}

function r(value) {
  return Math.round(value * 10) / 10;
}

// The view that shows all of it, inside the free part of the window.
export function fit(size, free, limits = [0.2, 1.15]) {
  if (!size.width || !size.height || free.w <= 0 || free.h <= 0) return { k: 1, x: free.x, y: free.y };
  const k = Math.min(limits[1], Math.max(limits[0], Math.min(free.w / size.width, free.h / size.height)));
  return { k, x: free.x + (free.w - size.width * k) / 2, y: free.y + (free.h - size.height * k) / 2 };
}

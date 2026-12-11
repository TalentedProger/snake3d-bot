"use strict";

const canvas = document.getElementById("map");
const ctx = canvas.getContext("2d");
const colors = ["#67e2c2", "#69bfff", "#f4c769", "#de9bf5", "#f3899c"];
const view = { cx: 0, cy: 0, scale: 42, panX: 0, panY: 0 };
let state = null;
let scheduled = false;
let dragging = null;
let lastPositions = new Map();
let animations = new Map();
let selectedMouseId = null;

function node(id) { return document.getElementById(id); }
function key(position) { return `${position[0]},${position[1]}`; }
function validPosition(position) { return Array.isArray(position) && position.length >= 2 && Number.isFinite(position[0]) && Number.isFinite(position[1]); }
function bounds() {
  if (!state) return null;
  const positions = [...(state.knownCells || []), ...(state.knownWalls || []),
    ...(state.mice || []).map(m => m.position), ...(state.enemy || []).map(m => m.position)].filter(validPosition);
  if (!positions.length) return null;
  return {
    minX: Math.min(...positions.map(p => p[0])), maxX: Math.max(...positions.map(p => p[0])),
    minY: Math.min(...positions.map(p => p[1])), maxY: Math.max(...positions.map(p => p[1]))
  };
}
function fit() {
  const b = bounds();
  if (!b) return;
  selectedMouseId = null;
  const rect = canvas.getBoundingClientRect();
  view.cx = (b.minX + b.maxX) / 2;
  view.cy = (b.minY + b.maxY) / 2;
  view.scale = Math.max(0.5, Math.min(64, (rect.width - 60) / (b.maxX - b.minX + 2),
    (rect.height - 60) / (b.maxY - b.minY + 2)));
  view.panX = 0;
  view.panY = 0;
  invalidate();
  updateUI();
}
function followSquad() {
  selectedMouseId = null;
  const mice = (state?.mice || []).filter(m => validPosition(m.position));
  if (!mice.length) return;
  view.cx = mice.reduce((sum, m) => sum + m.position[0], 0) / mice.length;
  view.cy = mice.reduce((sum, m) => sum + m.position[1], 0) / mice.length;
  view.panX = 0;
  view.panY = 0;
  invalidate();
  updateUI();
}
function focusMouse(mouseId) {
  const mouse = (state?.mice || []).find(m => m.id === mouseId);
  if (!mouse || !validPosition(mouse.position)) return;
  selectedMouseId = mouseId;
  view.cx = mouse.position[0];
  view.cy = mouse.position[1];
  view.panX = 0;
  view.panY = 0;
  view.scale = Math.max(48, view.scale);
  updateUI();
  invalidate();
}
function screen(x, y, width, height) {
  return [width / 2 + (x - view.cx) * view.scale + view.panX,
          height / 2 + (y - view.cy) * view.scale + view.panY];
}
function world(px, py, width, height) {
  return [Math.round((px - width / 2 - view.panX) / view.scale + view.cx),
          Math.round((py - height / 2 - view.panY) / view.scale + view.cy)];
}
function invalidate() {
  if (!scheduled) { scheduled = true; requestAnimationFrame(paint); }
}
function resize() {
  const rect = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.round(rect.width * ratio));
  canvas.height = Math.max(1, Math.round(rect.height * ratio));
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  invalidate();
}
function tile(position, fill, width, height, border = "#ffffff12") {
  const [x, y] = screen(position[0], position[1], width, height);
  const s = view.scale;
  if (x + s / 2 < 0 || y + s / 2 < 0 || x - s / 2 > width || y - s / 2 > height) return;
  ctx.fillStyle = fill;
  if (s < 3) {
    ctx.fillRect(x - Math.max(1, s) / 2, y - Math.max(1, s) / 2, Math.max(1, s), Math.max(1, s));
    return;
  }
  ctx.fillRect(x - s / 2 + 1, y - s / 2 + 1, s - 2, s - 2);
  ctx.strokeStyle = border;
  ctx.lineWidth = 1;
  ctx.strokeRect(x - s / 2 + .5, y - s / 2 + .5, s - 1, s - 1);
}
function circle(position, radius, fill, width, height, stroke = null) {
  if (!validPosition(position)) return;
  const [x, y] = screen(position[0], position[1], width, height);
  ctx.beginPath(); ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.fillStyle = fill; ctx.fill();
  if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 2; ctx.stroke(); }
}
function label(position, text, fill, width, height, size = 12) {
  if (!validPosition(position)) return;
  const [x, y] = screen(position[0], position[1], width, height);
  ctx.fillStyle = fill;
  ctx.font = `700 ${size}px Segoe UI, sans-serif`;
  ctx.textAlign = "center"; ctx.textBaseline = "middle";
  ctx.fillText(text, x, y);
}
function animatedPosition(mouse) {
  const animation = animations.get(mouse.id);
  if (!animation) return mouse.position;
  const t = Math.min(1, (performance.now() - animation.started) / 420);
  if (t >= 1) { animations.delete(mouse.id); return mouse.position; }
  const eased = 1 - (1 - t) ** 3;
  return [animation.from[0] + (animation.to[0] - animation.from[0]) * eased,
          animation.from[1] + (animation.to[1] - animation.from[1]) * eased];
}
function drawTrail(points, color, width, height) {
  if (!points || points.length < 2) return;
  ctx.beginPath();
  points.slice(-60).forEach((point, index) => {
    const [x, y] = screen(point[0], point[1], width, height);
    if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = color;
  ctx.globalAlpha = .47;
  ctx.lineWidth = Math.max(2, view.scale * .11);
  ctx.lineJoin = "round"; ctx.lineCap = "round"; ctx.stroke();
  ctx.globalAlpha = 1;
}
function drawFacing(position, facing, color, width, height) {
  const vector = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] }[facing];
  if (!vector) return;
  const [x, y] = screen(position[0], position[1], width, height);
  const offset = Math.max(9, view.scale * .27);
  ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x + vector[0] * offset, y + vector[1] * offset);
  ctx.strokeStyle = color; ctx.lineWidth = 3; ctx.lineCap = "round"; ctx.stroke();
}
function drawItems(width, height) {
  for (const entry of state.coins || []) {
    circle(entry, Math.max(4, view.scale * .14), "#efc45d", width, height, "#fff0ad");
    if (entry[2] > 1 && view.scale >= 27) label([entry[0] + .24, entry[1] - .24], String(entry[2]), "#fff0ad", width, height, 10);
  }
  for (const entry of state.cheese || []) circle(entry, Math.max(4, view.scale * .13), "#f29a64", width, height);
  for (const bag of state.bags || []) circle(bag.position, Math.max(5, view.scale * .16), "#c98bdf", width, height);
  for (const field of ["armors", "belts", "boots", "caps"]) {
    for (const entry of state[field] || []) circle(entry, Math.max(4, view.scale * .11), "#b793e5", width, height);
  }
  for (const trap of state.traps || []) {
    circle(trap.position, Math.max(6, view.scale * .18), "#e97169", width, height, "#ffb4a1");
    label(trap.position, "!", "#371b20", width, height, Math.max(10, view.scale * .35));
  }
}
function paint() {
  scheduled = false;
  const rect = canvas.getBoundingClientRect();
  const width = rect.width, height = rect.height;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = "#091722"; ctx.fillRect(0, 0, width, height);
  if (!state?.roundId) {
    ctx.fillStyle = "#8faab4"; ctx.font = "14px Segoe UI, sans-serif";
    ctx.textAlign = "center"; ctx.fillText("Ожидание снимка арены", width / 2, height / 2);
    return;
  }
  for (const entry of state.knownCells || []) tile(entry, entry[2] === state.turnNo ? "#2c5861" : "#1b3943", width, height);
  for (const entry of state.knownWalls || []) tile(entry, entry[2] === state.turnNo ? "#687983" : "#3e515d", width, height, "#9baeb250");
  drawItems(width, height);
  (state.mice || []).forEach((m, i) => drawTrail(state.trails?.[m.id], colors[i % colors.length], width, height));
  (state.enemy || []).forEach(m => drawTrail(state.trails?.[m.id], "#f36f67", width, height));
  for (const record of state.enemyGhosts || []) {
    const position = record.mouse?.position;
    if (!validPosition(position)) continue;
    ctx.globalAlpha = .43;
    circle(position, Math.max(7, view.scale * .24), "#913f45", width, height, "#ef8981");
    label(position, "?", "#ffe2dc", width, height, Math.max(10, view.scale * .32));
    ctx.globalAlpha = 1;
  }
  for (const mouse of state.enemy || []) {
    if (!validPosition(mouse.position)) continue;
    const position = animatedPosition(mouse);
    circle(position, Math.max(8, view.scale * .27), "#e96e67", width, height, "#ffd2bd");
    label(position, "E", "#37191c", width, height, Math.max(10, view.scale * .32));
    drawFacing(position, mouse.facing, "#fff0e8", width, height);
  }
  (state.mice || []).forEach((mouse, index) => {
    if (!validPosition(mouse.position)) return;
    const position = animatedPosition(mouse);
    const color = colors[index % colors.length];
    if (mouse.id === selectedMouseId) {
      circle(position, Math.max(17, view.scale * .48), "#72dfc422", width, height, "#9affdd");
    }
    circle(position, Math.max(8, view.scale * .28), color, width, height, "#edfaff");
    label(position, String(index + 1), "#071926", width, height, Math.max(11, view.scale * .32));
    drawFacing(position, mouse.facing, "#f9ffff", width, height);
  });
  if (animations.size) invalidate();
}
function mouseCard(mouse, index) {
  const card = document.createElement("button"); card.type = "button";
  card.className = "mouse-card";
  card.classList.toggle("selected", mouse.id === selectedMouseId);
  card.classList.toggle("hero", mouse.id === state?.heroId);
  card.title = "Показать мышь на карте";
  card.addEventListener("click", () => focusMouse(mouse.id));
  const badge = document.createElement("div"); badge.className = "mouse-badge";
  badge.style.background = colors[index % colors.length]; badge.textContent = String(index + 1);
  const center = document.createElement("div");
  const name = document.createElement("b"); name.textContent = `${mouse.id === state?.heroId ? "★ Ведущая " : ""}Мышь ${index + 1} · ${String(mouse.id || "?").slice(0, 8)}`;
  const position = document.createElement("small"); position.textContent = `${(mouse.position || []).join(", ")} · ${mouse.facing || "?"}`;
  center.append(name, position);
  const right = document.createElement("div"); right.className = "right";
  right.textContent = `♥ ${mouse.hp ?? "—"}`;
  const pocket = document.createElement("small"); pocket.textContent = `◉ ${mouse.pocket?.coins ?? 0} → ${(mouse.pocket?.coins ?? 0) * 15} оч.  ◆ ${mouse.pocket?.cheese ?? 0}`;
  right.append(pocket);
  card.append(badge, center, right);
  return card;
}
function enemyCard(mouse, lastSeenTurn = null) {
  const card = document.createElement("div"); card.className = "mouse-card";
  const badge = document.createElement("div"); badge.className = "mouse-badge";
  badge.style.background = lastSeenTurn === null ? "#ef7f72" : "#8c6970";
  badge.textContent = lastSeenTurn === null ? "E" : "?";
  const center = document.createElement("div");
  const name = document.createElement("b");
  name.textContent = `Враг · ${String(mouse.id || "?").slice(0, 8)}`;
  const position = document.createElement("small");
  position.textContent = `${(mouse.position || []).join(", ")} · ${lastSeenTurn === null ? "виден сейчас" : `видели на ходу ${lastSeenTurn}`}`;
  center.append(name, position);
  const right = document.createElement("div"); right.className = "right";
  right.textContent = `♥ ${mouse.hp ?? "—"}`;
  const cargo = document.createElement("small"); cargo.textContent = `◉ ${mouse.pocket?.coins ?? "?"}`;
  right.append(cargo);
  card.append(badge, center, right);
  return card;
}
function updateUI() {
  if (!state) return;
  node("round").textContent = state.roundId || "—";
  node("turn").textContent = state.turnNo ?? "—";
  node("explored").textContent = (state.knownCells?.length || 0) + (state.knownWalls?.length || 0);
  node("enemyCount").textContent = state.enemy?.length || 0;
  node("loot").textContent = `${state.coins?.length || 0} / ${state.cheese?.length || 0}`;
  const carriedCoins = state.score?.carriedCoins ?? (state.mice || []).reduce(
    (total, mouse) => total + (mouse.pocket?.coins || 0), 0);
  node("carriedCoins").textContent = carriedCoins;
  node("carriedPoints").textContent = `+${state.score?.carriedPoints ?? carriedCoins * 15}`;
  node("serverScore").textContent = state.score?.server ?? "нет в API";
  node("scoreNote").textContent = state.score?.server == null
    ? "Монеты в карманах ещё не зачислены: каждая даст 15 очков только после эвакуации. Сервер не передаёт общий счёт в ответе арены; также влияют эвакуации, убийства и штрафы."
    : "Монеты в карманах ещё не зачислены: каждая даст 15 очков только после эвакуации. Показан счёт, переданный сервером.";
  node("latency").textContent = Number.isFinite(state.latencyMs) ? `${Math.round(state.latencyMs)} мс` : "—";
  node("squadCount").textContent = `${state.mice?.length || 0} / 5`;
  const mice = node("mice"); mice.replaceChildren(...(state.mice || []).map(mouseCard));
  if (!(state.mice || []).length) mice.textContent = "Своих мышей пока нет на карте.";
  const enemies = node("enemies");
  enemies.replaceChildren(...(state.enemy || []).map(enemy => enemyCard(enemy)),
    ...(state.enemyGhosts || []).map(record => enemyCard(record.mouse, record.lastSeenTurn)));
  if (!enemies.childElementCount) enemies.textContent = "Пока не видны.";
  node("enemySummary").textContent = `${state.enemy?.length || 0} сейчас · ${state.enemyGhosts?.length || 0} ранее`;
  const moves = node("moves"); moves.replaceChildren();
  if (!(state.moves || []).length) moves.textContent = "Нет данных о завершённых ходах.";
  for (const move of (state.moves || []).slice(-8)) {
    const row = document.createElement("div");
    row.textContent = `${String(move.mouseId || "?").slice(0, 8)} · ${move.action || "?"} · ${move.steps ?? 0}/${move.requested ?? 0}${move.reason ? ` · ${move.reason}` : ""}`;
    moves.append(row);
  }
  const error = node("error"); error.textContent = state.error || "";
  error.classList.toggle("visible", Boolean(state.error));
  updateStatus();
}
function updateStatus() {
  if (!state) return;
  const age = state.updatedAt ? Math.max(0, (Date.now() - Date.parse(state.updatedAt)) / 1000) : Infinity;
  const status = node("status");
  status.className = "status";
  let text;
  if (state.source === "snapshot") { status.classList.add("stale"); text = `Сохранённый снимок · ход ${state.turnNo}`; }
  else if (age < 5) { text = `Онлайн · ${Math.round(age)} с назад`; }
  else { status.classList.add("stale"); text = `Данные устарели · ${isFinite(age) ? Math.round(age) + " с" : "нет связи"}`; }
  if (state.error) status.classList.add("error");
  node("statusText").textContent = text;
}
async function refresh() {
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error(`Local HTTP ${response.status}`);
    const next = await response.json();
    const first = !state?.roundId || state.roundId !== next.roundId;
    for (const mouse of [...(next.mice || []), ...(next.enemy || [])]) {
      if (!validPosition(mouse.position) || !mouse.id) continue;
      const previous = lastPositions.get(mouse.id);
      if (previous && key(previous) !== key(mouse.position)) {
        animations.set(mouse.id, { from: previous, to: mouse.position, started: performance.now() });
      }
      lastPositions.set(mouse.id, mouse.position);
    }
    state = next;
    if (first) fit();
    if (selectedMouseId) {
      const selected = (state.mice || []).find(mouse => mouse.id === selectedMouseId);
      if (selected && validPosition(selected.position)) {
        view.cx = selected.position[0]; view.cy = selected.position[1];
        view.panX = 0; view.panY = 0;
      } else {
        selectedMouseId = null;
      }
    }
    updateUI(); invalidate();
  } catch (error) {
    const status = node("status"); status.className = "status error";
    node("statusText").textContent = `Локальный сервер недоступен: ${error.message}`;
  }
}
node("fit").addEventListener("click", fit);
node("follow").addEventListener("click", followSquad);
node("zoomIn").addEventListener("click", () => { view.scale = Math.min(120, view.scale * 1.25); invalidate(); });
node("zoomOut").addEventListener("click", () => { view.scale = Math.max(0.5, view.scale / 1.25); invalidate(); });
canvas.addEventListener("wheel", event => {
  event.preventDefault();
  view.scale = Math.max(0.5, Math.min(120, view.scale * (event.deltaY < 0 ? 1.13 : 1 / 1.13)));
  invalidate();
}, { passive: false });
canvas.addEventListener("pointerdown", event => {
  dragging = { x: event.clientX, y: event.clientY, panX: view.panX, panY: view.panY };
  canvas.setPointerCapture(event.pointerId); canvas.classList.add("dragging");
});
canvas.addEventListener("pointerup", () => { dragging = null; canvas.classList.remove("dragging"); });
canvas.addEventListener("pointercancel", () => { dragging = null; canvas.classList.remove("dragging"); });
canvas.addEventListener("pointermove", event => {
  if (dragging) {
    view.panX = dragging.panX + event.clientX - dragging.x;
    view.panY = dragging.panY + event.clientY - dragging.y;
    invalidate();
  }
  const rect = canvas.getBoundingClientRect();
  const [x, y] = world(event.clientX - rect.left, event.clientY - rect.top, rect.width, rect.height);
  node("hover").textContent = `[${x}, ${y}]`;
});
new ResizeObserver(resize).observe(canvas);
resize(); refresh();
setInterval(refresh, 900);
setInterval(updateStatus, 1000);

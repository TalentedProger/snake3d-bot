"use strict";

const telemetry = {
  status: document.getElementById("telemetryStatus"),
  quick: document.getElementById("telemetryQuick"),
  summary: document.getElementById("telemetrySummary"),
  table: document.getElementById("telemetryRows"),
  score: document.getElementById("scoreChart"),
  timing: document.getElementById("timingChart"),
  thirdStatus: document.getElementById("thirdStatus"),
  thirdSummary: document.getElementById("thirdSummary"),
  thirdChart: document.getElementById("thirdChart"),
};
const integer = new Intl.NumberFormat("ru-RU");
const statusNames = {
  accepted_current_tick: "Принята в тике",
  reply_next_tick: "Ответ в следующем тике",
  game_errors: "Ошибка игры",
  request_failed: "Сбой отправки",
  missed_deadline: "Не успели отправить",
  no_command: "Без команды",
  compute_error: "Ошибка расчёта",
  processing_error: "Ошибка обработки",
  watch: "Наблюдение",
  once: "Один снимок",
};
let visibleRows = [];
let loading = false;

function currentRound(rows) {
  let start = 0;
  for (let i = 0; i < rows.length; i++) {
    if (rows[i].round_reset) start = i;
  }
  return rows.slice(start);
}

function metric(label, value, tone = "") {
  const card = document.createElement("div");
  const caption = document.createElement("small");
  const number = document.createElement("strong");
  card.className = "stat";
  caption.textContent = label;
  number.textContent = value;
  if (tone) number.className = tone;
  card.append(caption, number);
  return card;
}

function percentile(values, ratio) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.ceil(sorted.length * ratio) - 1];
}

function renderSummary(rows) {
  telemetry.summary.replaceChildren();
  if (!rows.length) return;
  const latest = rows.at(-1);
  const windowRows = currentRound(rows).slice(-60);
  const scoreDelta = windowRows.reduce((total, row) => total + (row.score_delta || 0), 0);
  const deaths = windowRows.reduce((total, row) => total + (row.death_delta || 0), 0);
  const gaps = windowRows.reduce((total, row) => total + (row.turn_gap || 0), 0);
  const late = windowRows.filter(row => row.missed_deadline).length;
  const fallbacks = windowRows.filter(row => row.planning_fallback).length;
  const errors = windowRows.reduce((total, row) => total + (row.errors?.length || 0), 0);
  const network = windowRows.flatMap(row => [row.state_request_ms, row.command_request_ms])
    .filter(value => Number.isFinite(value));
  const p95 = percentile(network, .95);
  telemetry.summary.append(
    metric("Очки сейчас", integer.format(latest.points)),
    metric("Δ за 60 ходов", (scoreDelta > 0 ? "+" : "") + integer.format(scoreDelta), scoreDelta < 0 ? "bad" : "good"),
    metric("Смертей за 60", integer.format(deaths), deaths ? "bad" : ""),
    metric("Пропущено ходов", integer.format(gaps), gaps ? "warn" : ""),
    metric("Поздних команд", integer.format(late), late ? "bad" : ""),
    metric("Быстрых ходов", integer.format(fallbacks), fallbacks ? "warn" : ""),
    metric("Ошибок", integer.format(errors), errors ? "warn" : ""),
    metric("P95 сети", p95 === null ? "—" : integer.format(p95) + " мс", p95 > 400 ? "warn" : ""),
  );
}

function setupCanvas(canvas) {
  const width = Math.max(280, Math.floor(canvas.clientWidth));
  const height = 230;
  const pixelRatio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * pixelRatio);
  canvas.height = Math.round(height * pixelRatio);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  return { ctx, width, height };
}

function drawPlot(canvas, rows, series, scoreEvents = false) {
  const { ctx, width, height } = setupCanvas(canvas);
  ctx.font = "11px Arial, sans-serif";
  if (!rows.length) {
    ctx.fillStyle = "#99aca6";
    ctx.fillText("Данные появятся после запуска бота", 16, height / 2);
    return;
  }
  const left = 54, right = 12, top = 14, bottom = 28;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const values = rows.flatMap(row => series.map(item => row[item.key]))
    .filter(value => Number.isFinite(value));
  if (!values.length) {
    ctx.fillStyle = "#99aca6";
    ctx.fillText("Пока нет измерений", 16, height / 2);
    return;
  }
  let low = scoreEvents ? Math.min(...values) : Math.min(0, ...values);
  let high = Math.max(...values);
  const padding = Math.max(1, (high - low) * .08);
  high += padding;
  if (scoreEvents) low -= padding;
  if (high === low) high += 1;
  const firstTurn = rows[0].turn;
  const lastTurn = rows.at(-1).turn;
  const x = row => left + (lastTurn === firstTurn ? .5 : (row.turn - firstTurn) / (lastTurn - firstTurn)) * plotWidth;
  const y = value => top + (high - value) / (high - low) * plotHeight;
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const level = low + (high - low) * i / 4;
    const py = y(level);
    ctx.strokeStyle = "#30443f";
    ctx.beginPath(); ctx.moveTo(left, py); ctx.lineTo(width - right, py); ctx.stroke();
    ctx.fillStyle = "#99aca6";
    ctx.fillText(integer.format(Math.round(level)), 3, py + 4);
  }
  if (scoreEvents) {
    for (const row of rows) {
      const eventColor = row.death_delta ? "#ff8984" : row.turn_gap ? "#e8c278" : null;
      if (!eventColor) continue;
      ctx.strokeStyle = eventColor;
      ctx.globalAlpha = .65;
      ctx.beginPath(); ctx.moveTo(x(row), top); ctx.lineTo(x(row), height - bottom); ctx.stroke();
      ctx.globalAlpha = 1;
    }
  }
  for (const item of series) {
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    let active = false;
    for (const row of rows) {
      const value = row[item.key];
      if (!Number.isFinite(value)) { active = false; continue; }
      if (!active) ctx.moveTo(x(row), y(value)); else ctx.lineTo(x(row), y(value));
      active = true;
    }
    ctx.stroke();
    if (rows.length === 1 && Number.isFinite(rows[0][item.key])) {
      ctx.fillStyle = item.color;
      ctx.beginPath(); ctx.arc(x(rows[0]), y(rows[0][item.key]), 3, 0, 2 * Math.PI); ctx.fill();
    }
  }
  ctx.fillStyle = "#99aca6";
  ctx.fillText("Ход " + firstTurn, left, height - 7);
  const end = "Ход " + lastTurn;
  ctx.fillText(end, width - right - ctx.measureText(end).width, height - 7);
}

function directionName(direction) {
  if (!Array.isArray(direction)) return "?";
  const axis = direction.findIndex(value => value !== 0);
  return axis < 0 ? "стоп" : (direction[axis] > 0 ? "+" : "−") + "XYZ"[axis];
}

function commandName(row) {
  const snakes = row.command?.snakes || [];
  return snakes.length ? snakes.map(snake => snake.id.slice(0, 6) + ": " + directionName(snake.direction)).join(" · ") : "—";
}

function errorName(error) {
  const detail = error.message || error.type || "ошибка";
  const status = error.http_status ? " HTTP " + error.http_status : "";
  return error.stage + ": " + detail + status;
}

function renderTable(rows) {
  telemetry.table.replaceChildren();
  if (!rows.length) {
    const tr = document.createElement("tr"), td = document.createElement("td");
    td.colSpan = 9; td.textContent = "Запустите бота, чтобы увидеть записи.";
    tr.append(td); telemetry.table.append(tr); return;
  }
  for (const row of rows.slice(-16).reverse()) {
    const tr = document.createElement("tr");
    const delta = row.score_delta === null ? "—" : (row.score_delta > 0 ? "+" : "") + integer.format(row.score_delta);
    const values = [
      row.turn + (row.turn_gap ? " (+" + row.turn_gap + " пропуск)" : ""),
      integer.format(row.points) + " / " + delta,
      row.alive + " / " + row.death_counts?.join("·") + (row.death_delta ? " (−" + row.death_delta + ")" : ""),
      row.state_request_ms === null ? "↳" : row.state_request_ms + " мс",
      row.compute_ms === null ? "—" : row.compute_ms + " мс",
      row.command_request_ms === null ? "—" : row.command_request_ms + " мс",
      row.send_margin_ms === null ? "—" : row.send_margin_ms + " мс",
      commandName(row),
      (row.planning_fallback ? "Быстрый ход · " : "") +
        (statusNames[row.command_status] || row.command_status) +
        (row.errors?.length ? " · " + row.errors.map(errorName).join("; ") : ""),
    ];
    values.forEach((value, index) => {
      const td = document.createElement("td");
      td.textContent = value;
      if (index >= 7) td.classList.add("long");
      if ((index === 1 && row.score_delta < 0) || (index === 2 && row.death_delta) ||
          (index === 6 && row.send_margin_ms !== null && row.send_margin_ms < 150) ||
          (index === 8 && (row.errors?.length || row.missed_deadline))) td.classList.add("bad");
      tr.append(td);
    });
    telemetry.table.append(tr);
  }
}

function renderThird(rows) {
  telemetry.thirdSummary.replaceChildren();
  const measured = rows.filter(row => row.snake_metrics?.[2]);
  if (!measured.length) {
    telemetry.thirdStatus.textContent = "В этом запуске ещё нет измерений по третьей змейке.";
    drawPlot(telemetry.thirdChart, [], [{ key: "third_points", color: "#87dec0" }]);
    return;
  }
  const latest = measured.at(-1);
  const policy = latest.third_policy || {};
  const windowRows = measured.slice(-60);
  const pickups = windowRows.filter(row => row.snake_metrics[2].pickup).length;
  const points = windowRows.reduce((total, row) => total + (row.snake_metrics[2].credited_points || 0), 0);
  const loops = windowRows.filter(row => row.third_policy?.loop).length;
  const deaths = windowRows.reduce((total, row) => total + (row.snake_metrics[2].death_count >
    (measured[measured.indexOf(row) - 1]?.snake_metrics?.[2]?.death_count ?? row.snake_metrics[2].death_count) ? 1 : 0), 0);
  telemetry.thirdStatus.textContent = "Цель: " + (policy.goal ? policy.goal.join(", ") : "поиск") +
    (policy.eta ? " · примерно " + policy.eta + " тиков" : "") +
    " · режим: " + (policy.reason || "ожидание") +
    (policy.loop ? " · выход из петли" : "");
  telemetry.thirdSummary.append(
    metric("Сборов за 60", integer.format(pickups)),
    metric("Подтв. очков за 60", integer.format(points)),
    metric("Тиков в петле", integer.format(loops), loops ? "warn" : ""),
    metric("Уникальных клеток / 60", policy.observed_60 ? policy.unique_60 + " / " + policy.observed_60 : "—"),
    metric("Без сбора, тиков", Number.isFinite(policy.ticks_since_pickup) ? integer.format(policy.ticks_since_pickup) : "—"),
    metric("Без прогресса к цели", Number.isFinite(policy.stalled_ticks) ? integer.format(policy.stalled_ticks) : "—"),
    metric("Смертей за 60", integer.format(deaths), deaths ? "bad" : ""),
  );
  let cumulative = 0;
  const plotRows = measured.map(row => ({ ...row,
    third_points: (cumulative += row.snake_metrics[2].credited_points || 0) }));
  drawPlot(telemetry.thirdChart, plotRows, [{ key: "third_points", color: "#87dec0" }]);
}

function render(rows) {
  visibleRows = currentRound(rows);
  renderSummary(visibleRows);
  drawPlot(telemetry.score, visibleRows, [{ key: "points", color: "#64dba5" }], true);
  drawPlot(telemetry.timing, visibleRows, [
    { key: "state_request_ms", color: "#7eb9f0" },
    { key: "compute_ms", color: "#d3a6ee" },
    { key: "command_request_ms", color: "#f2b477" },
    { key: "send_margin_ms", color: "#64dba5" },
  ]);
  renderThird(visibleRows);
  renderTable(visibleRows);
}

async function loadTelemetry() {
  if (loading) return;
  loading = true;
  try {
    const response = await fetch("telemetry_recent.json", { cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const data = await response.json();
    if (data.version !== 1 || !Array.isArray(data.rows)) throw new Error("неизвестный формат");
    render(data.rows);
    const age = Math.max(0, Math.round((Date.now() - Date.parse(data.updated_at)) / 1000));
    const last = data.rows.at(-1);
    telemetry.status.textContent = age > 10
      ? "Журнал не обновлялся " + age + " с · проверьте бота"
      : last ? "Ход " + last.turn + " · запись обновлена " + age + " с назад"
             : "Ждём первый ответ игрового сервера";
    telemetry.status.className = age > 10 ? "warn" : "";
    telemetry.quick.textContent = last ? "Графики и журнал · ход " + last.turn + " ↓" : "Графики и журнал ↓";
  } catch (error) {
    telemetry.status.textContent = "Нет журнала · перезапустите бота с новой версией";
    telemetry.status.className = "warn";
    telemetry.quick.textContent = "Графики и журнал ↓";
    render([]);
  } finally {
    loading = false;
  }
}

window.addEventListener("resize", () => render(visibleRows));
loadTelemetry();
setInterval(loadTelemetry, 2000);

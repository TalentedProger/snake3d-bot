"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor() {
    this.children = [];
    this.clientWidth = 640;
    this.classList = { add() {} };
    this.textContent = "";
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = [...items]; }
  getContext() {
    return {
      setTransform() {}, clearRect() {}, fillText() {}, beginPath() {},
      moveTo() {}, lineTo() {}, stroke() {}, arc() {}, fill() {},
      measureText(value) { return { width: value.length * 6 }; },
    };
  }
}

const elements = new Map();
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  },
  createElement() { return new Element(); },
};
global.window = { devicePixelRatio: 1, addEventListener() {} };
global.setInterval = () => 0;
global.fetch = async () => ({ ok: false, status: 404 });
vm.runInThisContext(fs.readFileSync("telemetry_view.js", "utf8"));

const row = {
  turn: 10, points: 100, score_delta: 25, alive: 3,
  death_counts: [0, 0, 0], death_delta: 0, turn_gap: 0,
  state_request_ms: 200, compute_ms: 80, command_request_ms: 210,
  send_margin_ms: 500, command_status: "accepted_current_tick",
  command: { snakes: [] }, errors: [], planning_fallback: false,
  snake_metrics: [
    { slot: 1, death_count: 0 }, { slot: 2, death_count: 0 },
    { slot: 3, death_count: 0, pickup: { points_visible: 25 }, credited_points: 25 },
  ],
  third_policy: { goal: [4, 2, 0], eta: 3, reason: "reachable_fruit",
    loop: false, stalled_ticks: 0, unique_60: 8, observed_60: 10,
    ticks_since_pickup: 0 },
};
render([row]);
assert.equal(elements.get("thirdSummary").children.length, 7);
assert.match(elements.get("thirdStatus").textContent, /4, 2, 0/);
assert.equal(elements.get("telemetryRows").children.length, 1);
render([{ ...row, snake_metrics: undefined, third_policy: null }]);
assert.match(elements.get("thirdStatus").textContent, /нет измерений/);
console.log("Telemetry dashboard renders new and old journal rows");

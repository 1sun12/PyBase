import { EVERY, FINISH, GATE, WIDTH, gates, newSkier, step, trees } from "./sim.js";

const $ = (id) => document.getElementById(id);
const canvas = $("slope"), draw = canvas.getContext("2d");
const RUNS = "/api/collections/runs/records";
const COLORS = ["#d5281e", "#1d4e9e", "#1a7a43"];

let me = newSkier(), ghosts = [], best = [], running = false, held = 0, view = { x: WIDTH / 2, y: 0 };

// ---- PyBase: the board, the ghosts, and new times from everybody else as they happen

async function api(path, options) {
  const answer = await fetch(path, options);
  const body = answer.status === 204 ? null : await answer.json();
  if (!answer.ok) throw new Error(Object.values(body.data ?? {})[0]?.message ?? body.message);
  return body;
}
const json = (body) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

async function loadBoard(newest) {
  best = (await api(`${RUNS}?sort=time&perPage=8`)).items;
  $("runs").replaceChildren(...best.map((run, i) => {
    const row = document.createElement("li"), name = document.createElement("b");
    name.textContent = run.name;
    row.append(`${i + 1}`, name, run.time.toFixed(2));
    row.classList.toggle("new", run.id === newest);
    return row;
  }));
  if (!running) ghosts = best.slice(0, 3);
}

const events = new EventSource("/api/realtime");
events.addEventListener("PB_CONNECT", (e) => {
  api("/api/realtime", json({ clientId: e.lastEventId, subscriptions: ["runs/*"] }))
    .then(() => loadBoard())
    .catch(console.error);
});
events.addEventListener("runs/*", (e) => loadBoard(JSON.parse(e.data).record.id).catch(console.error));

async function finish() {
  running = false;
  const time = me.ticks / 60 + 2 * me.missed;
  const missed = me.missed ? `, with ${me.missed} missed ${me.missed === 1 ? "gate" : "gates"}` : "";
  let text = `${time.toFixed(2)} seconds${missed}. `;
  try {
    const run = await api(RUNS, json({ name: $("name").value, ticks: me.ticks, missed: me.missed, path: me.path }));
    const faster = await api(`${RUNS}?perPage=1&fields=id&filter=${encodeURIComponent(`time < ${run.time}`)}`);
    text += `You're number ${faster.totalItems + 1} on this slope.`;
  } catch (error) {
    text += `Your time wasn't saved: ${error.message}`;
  }
  $("message").textContent = text;
  document.querySelector("button").textContent = "Ski again";
  $("clock").hidden = true;
  $("start").hidden = false;
  document.body.classList.remove("running");
}

// ---- The game

const at = (run, ticks) => { // where a ghost is
  const i = Math.min(Math.floor(ticks / EVERY), run.path.length / 2 - 2), part = Math.min(ticks / EVERY - i, 1);
  const [x, y, x2, y2] = run.path.slice(i * 2, i * 2 + 4);
  return { x: x + (x2 - x) * part, y: y + (y2 - y) * part, angle: Math.atan2(x2 - x, y2 - y) };
};

function split() { // how far behind the best run at the gate just passed
  const y = gates[me.next - 1].y, path = ghosts[0]?.path;
  if (!path) return;
  let i = 0;
  while (path[i * 2 + 1] < y) i++;
  const gap = (me.ticks - i * EVERY) / 60;
  $("split").textContent = `${gap > 0 ? "+" : "−"}${Math.abs(gap).toFixed(2)}`;
  $("split").className = gap > 0 ? "behind" : "ahead";
}

$("name").value = localStorage.getItem("name") ?? "";
$("start").addEventListener("submit", (e) => {
  e.preventDefault();
  localStorage.setItem("name", $("name").value);
  document.activeElement.blur();
  me = newSkier();
  ghosts = best.slice(0, 3);
  held = 0;
  running = true;
  $("split").textContent = "";
  $("clock").hidden = false;
  $("start").hidden = true;
  document.body.classList.add("running");
});

const keys = { ArrowLeft: -1, a: -1, ArrowRight: 1, d: 1 };
addEventListener("keydown", (e) => { if (running && keys[e.key]) { held = keys[e.key]; e.preventDefault(); } });
addEventListener("keyup", (e) => { if (keys[e.key] === held) held = 0; });
addEventListener("blur", () => { held = 0; });
canvas.addEventListener("pointerdown", (e) => { held = e.clientX < innerWidth / 2 ? -1 : 1; });
for (const name of ["pointerup", "pointercancel"]) addEventListener(name, () => { held = 0; });

// ---- Drawing

const shape = (color, ...points) => {
  draw.fillStyle = color;
  draw.beginPath();
  points.forEach(([x, y]) => draw.lineTo(x, y));
  draw.fill();
};

function tree({ x, y, size }) {
  draw.save();
  draw.translate(x, y);
  draw.scale(size, size);
  shape("#cfdde8", [-6, 0], [6, 2], [92, 34], [60, 6]);
  shape("#5b3a29", [-3, -8], [3, -8], [3, 3], [-3, 3]);
  for (const [top, base, half] of [[-46, -4, 25], [-64, -26, 20], [-82, -48, 14]]) {
    shape("#17443f", [0, top], [half, base], [-half, base]);
    shape("#2c665c", [0, top], [-half, base], [-half * 0.25, base]);
  }
  shape("#fff", [0, -82], [6, -67], [1, -70], [-6, -66]);
  draw.restore();
}

function gate({ x, y }, i) {
  for (const side of [-1, 1]) {
    const px = x + side * GATE;
    shape("#cfdde8", [px, y], [px + 40, y + 14], [px + 41, y + 12]);
    shape("#14262e", [px - 1.5, y], [px + 1.5, y], [px + 1.5, y - 44], [px - 1.5, y - 44]);
    shape(i % 2 ? "#1d4e9e" : "#d5281e", [px, y - 44], [px - side * 26, y - 40], [px - side * 26, y - 22], [px, y - 20]);
  }
}

function track(points, end, color) {
  draw.strokeStyle = color;
  draw.lineWidth = 2.5;
  for (const off of [-4, 4]) {
    draw.beginPath();
    for (let i = 0; i < points.length && points[i + 1] <= end.y; i += 2) draw.lineTo(points[i] + off, points[i + 1]);
    draw.lineTo(end.x + off, end.y);
    draw.stroke();
  }
}

function skier({ x, y, angle, down }, color, name) {
  draw.save();
  draw.translate(x, y);
  shape("#cfdde8", [-6, 2], [6, 4], [46, 20], [36, 8]);
  draw.save();
  draw.rotate(down ? 1.5 : -angle);
  for (const off of [-7, 3]) shape("#14262e", [off, -16], [off + 4, -16], [off + 4, 17], [off + 2, 21], [off, 17]);
  draw.restore();
  draw.rotate(down ? 1.3 : -angle * 0.35);
  shape("#14262e", [-6, 2], [6, 2], [7, -14], [-7, -14]);
  shape(color, [-9, -12], [9, -12], [7, -31], [-7, -31]);
  shape(color, [-9, -28], [-16, -14], [-12, -12], [-5, -24]);
  shape(color, [9, -28], [16, -14], [12, -12], [5, -24]);
  draw.fillStyle = "#e9b48f";
  draw.beginPath();
  draw.arc(0, -36, 6.5, 0, 7);
  draw.fill();
  draw.fillStyle = color;
  draw.beginPath();
  draw.arc(0, -38, 7, Math.PI, 0);
  draw.fill();
  draw.restore();
  if (name) {
    draw.font = "700 19px Barlow";
    draw.textAlign = "center";
    draw.lineWidth = 4;
    draw.strokeStyle = "#f3f7fa";
    draw.strokeText(name, x, y - 54);
    draw.fillStyle = color;
    draw.fillText(name, x, y - 54);
  }
}

function render() {
  const ratio = devicePixelRatio, w = innerWidth, h = innerHeight;
  if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
  }
  const scale = Math.max(Math.min(h / 820, w / 620), 0.6);
  const wide = Math.min(1, Math.max(0, (w / scale - 620) / 500)); // on a wide screen the slope stays in the middle
  view.x = WIDTH / 2 + (me.x - WIDTH / 2) * (1 - wide * 0.75);
  view.y = me.y;
  draw.setTransform(ratio * scale, 0, 0, ratio * scale, ratio * (w / 2 - view.x * scale), ratio * (h * 0.36 - view.y * scale));
  const top = view.y - (h * 0.36) / scale - 60, bottom = view.y + (h * 0.64) / scale + 100;
  const left = view.x - w / 2 / scale, right = view.x + w / 2 / scale;
  shape("#f3f7fa", [left, top], [right, top], [right, bottom], [left, bottom]);

  // a finish line of checks
  for (let i = 0; i < 40; i++) shape(i % 2 ? "#14262e" : "#fff", ...[[0, 0], [22.5, 0], [22.5, 12], [0, 12]].map(([x, y]) => [i * 22.5 + x, FINISH + y]));

  const racers = ghosts.map((run, i) => [at(run, running || me.ticks ? me.ticks : 0), COLORS[i], run]);
  for (const [place, color, run] of racers) track(run.path, place, `${color}55`);
  track(me.path, me, "#9db4c6");

  const things = [
    ...trees.map((t) => [t.y, () => tree(t)]),
    ...gates.map((g, i) => [g.y, () => gate(g, i)]),
    ...(me.ticks ? racers.map(([place, color, run]) => [place.y, () => skier(place, color, run.name)]) : []),
    [me.y + 0.1, () => skier(me, "#f2b705")],
  ];
  things.filter(([y]) => y > top && y < bottom).sort((a, b) => a[0] - b[0]).forEach(([, paint]) => paint());
}

let last = 0, owed = 0;
function frame(now) {
  owed = Math.min(owed + now - last, 100); // after a pause, don't catch up
  last = now;
  while (owed >= 1000 / 60) {
    owed -= 1000 / 60;
    if (!running) continue;
    const passed = me.next;
    step(me, held);
    if (me.next > passed) split();
    if (me.y >= FINISH) finish();
  }
  $("time").textContent = (me.ticks / 60).toFixed(2);
  render();
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

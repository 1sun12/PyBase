// The course and the movement of a skier. One step is 1/60 of a second.
export const WIDTH = 900, GATE = 58, EVERY = 6;

let seed = 1912;
const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;

export const gates = Array.from({ length: 22 }, (_, i) => ({
  x: Math.round(WIDTH / 2 + (i % 2 ? 1 : -1) * (40 + random() * 115)),
  y: 380 + i * 270,
}));
export const FINISH = gates.at(-1).y + 400;

// The middle of the piste at a height: the line from gate to gate.
function line(y) {
  const i = gates.findIndex((g) => g.y > y);
  if (i < 1) return i === 0 ? WIDTH / 2 : gates.at(-1).x;
  const [a, b] = [gates[i - 1], gates[i]];
  return a.x + ((b.x - a.x) * (y - a.y)) / (b.y - a.y);
}

export const trees = [];
for (let y = -700; y < FINISH + 1100; y += 13) {
  const x = -900 + random() * 2700, off = Math.abs(x - line(y));
  const inside = x > 0 && x < WIDTH;
  if (y > FINISH - 120 && off < 420) continue;
  if (off > (inside ? 150 : 330) && (!inside || random() < 0.7)) trees.push({ x, y, size: 0.75 + random() * 0.6 });
}

export const newSkier = () => ({ x: WIDTH / 2, y: 0, angle: 0, speed: 0, ticks: 0, missed: 0, down: 0, tree: null, next: 0, path: [WIDTH / 2, 0] });

// steer: -1 left, 0 straight on, 1 right
export function step(s, steer) {
  s.ticks++;
  if (s.down) {
    s.down--;
  } else {
    s.angle = Math.max(-1.15, Math.min(1.15, steer ? s.angle + steer * 0.05 : s.angle * 0.96));
    s.speed += (6.2 * Math.cos(s.angle) ** 0.6 - s.speed) * 0.022;
    s.x = Math.max(15, Math.min(WIDTH - 15, s.x + Math.sin(s.angle) * s.speed));
    s.y += Math.cos(s.angle) * s.speed;
    const tree = trees.find((t) => t !== s.tree && Math.abs(t.y - s.y) < 12 && Math.abs(t.x - s.x) < 15);
    if (tree) Object.assign(s, { tree, down: 45, speed: 0, angle: 0 });
    const gate = gates[s.next];
    if (gate && s.y >= gate.y) {
      if (Math.abs(s.x - gate.x) > GATE) s.missed++;
      s.next++;
    }
  }
  if (s.ticks % EVERY === 0) s.path.push(Math.round(s.x), Math.round(s.y));
}

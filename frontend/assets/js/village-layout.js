// 每段世界使用同一组有前后关系的空地。沿道路和溪谷留出透视通道。
const plots = [
  [.89, .83], [.65, .26], [.77, .51], [.37, .29], [.24, .45],
  [.49, .36], [.83, .34], [.39, .79], [.07, .73], [.13, .57],
  [.75, .78], [.91, .62], [.50, .56], [.18, .25], [.31, .64],
];
const treesPerPage = 60;

export function hash(text) {
  let value = 2166136261;
  for (const letter of text) value = Math.imul(value ^ letter.charCodeAt(0), 16777619);
  value = Math.imul(value ^ (value >>> 16), 0x7feb352d);
  value = Math.imul(value ^ (value >>> 15), 0x846ca68b);
  return ((value ^ (value >>> 16)) >>> 0) / 4294967296;
}

export function allocateSlots(ids, capacity = plots.length) {
  const occupied = new Set();
  const slots = new Map();
  for (const id of ids) {
    if (slots.has(id)) continue;
    const home = Math.floor(hash(id) * capacity);
    let slot = home;
    let step = 0;
    // 哈希起点只依赖固定段容量。追加指标时查找空位，原来的映射无需重算到不同位置。
    while (occupied.has(slot)) {
      step += 1;
      slot = (home + step) % capacity + Math.floor(step / capacity) * capacity;
    }
    occupied.add(slot);
    slots.set(id, slot);
  }
  return slots;
}

export function layoutVillage(metricIds, taskIds = []) {
  const metrics = new Map();
  const trees = new Map();
  let width = 1;
  for (const [id, slot] of allocateSlots(metricIds)) {
    const section = Math.floor(slot / plots.length);
    const [x, depth] = plots[slot % plots.length];
    width = Math.max(width, section + 1);
    metrics.set(id, { slot, x: section + x, depth });
  }
  // 任务树独立分槽。题集大小变化不会挪动任何指标地物。
  for (const [id, slot] of allocateSlots(taskIds, treesPerPage)) {
    const section = Math.floor(slot / treesPerPage);
    const column = slot % 12;
    const row = Math.floor((slot % treesPerPage) / 12);
    const x = .046 + column * .080 + (row % 2 ? .029 : 0) + (hash(id + ":root-x") - .5) * .034;
    const depth = .24 + row * .119 + (hash(id + ":root-y") - .5) * .067;
    width = Math.max(width, section + 1);
    trees.set(id, { slot, x: section + x, depth });
  }
  return { metrics, trees, width };
}

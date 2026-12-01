import { house, mill, water } from "./buildings.js";
import { bridge, fence, horse } from "./yard.js";

export { drawConstruction } from "./construction.js";
export { drawFoundation, drawPerson, drawTree } from "./nature.js";

// kind 是注册表与绘制的唯一衔接。每个地物画笔用 level 选择同一造型的细节。
export const painters = { house, mill, water, bridge, horse, fence };

const treeBounds = {
  passed: [-33, 33, -86, 6], failed: [-15, 15, -34, 5],
  setup_error: [-13, 13, -38, 5], unknown: [-11, 11, -19, 5],
};
const buildingBounds = {
  house: level => [-36 - level * 3, 39 + level * 3, level === 4 ? -122 : -47 - 12 * level, 6],
  mill: level => level === 4 ? [-63, 68, -119, 6] : [-44, 44, -74 - level * 10, 6],
  water: level => [-24, 30, level === 4 ? -76 : level === 3 ? -56 : -32, 8],
  bridge: level => [-35 - 4 * level, 35 + 4 * level, -20 - 5 * level, 13],
  horse: level => level === 1 ? [-26, 35, -59, 6] : [-50, 47, -59, 6],
  fence: level => [-31 - 4 * level, 31 + 4 * level, -22 - 3 * level, 6],
};
const foundationBounds = {
  lighthouse: [-19, 19, -19, 5], bank: [-30, 30, -19, 5], library: [-30, 30, -19, 5],
  house: [-30, 30, -19, 5], bridge: [-30, 30, -19, 5], fence: [-30, 30, -19, 5],
};

// 画面命中统一用画笔的局部尺寸，经同一投影缩放后返回相对对象基点的屏幕范围。
export function painterBounds(thing, level) {
  const { kind, scale, status } = thing;
  let limits;
  if (kind === "person") limits = [-15, 25, -60, 5];
  else if (kind === "tree") limits = treeBounds[status] ?? treeBounds.unknown;
  else limits = (level != null ? buildingBounds[kind]?.(level) : foundationBounds[kind]) ?? [-21, 21, -19, 5];
  const [left, right, top, bottom] = limits;
  return { left: left * scale, right: right * scale, top: top * scale, bottom: bottom * scale };
}

import { $ } from "./dom.js";
import { penCurve, tracePen } from "./painters/pen.js";
import { subscribeWorld } from "./world.js";

const svgNamespace = "http://www.w3.org/2000/svg";
function svgNode(name, attrs = {}) {
  const node = document.createElementNS(svgNamespace, name);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}

// 线稿沿用村庄画笔；SVG 内保留 CSS 颜色引用，换主题时无需重建 DOM。
function ink(parent, actions, fill = "none", stroke = "ink") {
  const outline = typeof actions === "function" ? actions : g => {
    for (const [command, ...points] of actions) g[command](...points);
  };
  const path = tracePen(parent, outline);
  path.style.fill = fill === "none" ? fill : `var(--world-${fill})`;
  path.style.stroke = stroke === "none" ? stroke : `var(--world-${stroke})`;
  parent.append(path);
  return path;
}

const M = (...points) => ["moveTo", ...points];
const L = (...points) => ["lineTo", ...points];
const Q = (...points) => ["quadraticCurveTo", ...points];
const Z = ["closePath"];

function ground(svg) {
  ink(svg, [M(12, 84), Q(41, 77, 73, 81), Q(103, 79, 132, 84), Q(99, 93, 65, 90), Q(31, 94, 12, 84), Z], "ground-2", "none");
  ink(svg, penCurve(15, 84, 39, 85, -1.6), "none", "wood");
  ink(svg, penCurve(102, 86, 129, 84, 1.3), "none", "wood");
}

function seedling(svg) {
  ground(svg);
  ink(svg, [M(48, 85), Q(68, 74, 91, 85), Q(76, 92, 48, 85), Z], "wood-light", "none");
  const sprout = svgNode("g", { class: "village-sprout" });
  const crown = svgNode("g", { class: "village-crown" });
  svg.append(sprout, crown);
  ink(sprout, [M(71, 84), Q(69, 71, 70, 57), M(71, 75), Q(76, 66, 85, 65)]);
  ink(sprout, [M(70, 69), Q(52, 68, 52, 57), Q(64, 56, 70, 69), Z], "leaf");
  ink(sprout, [M(73, 70), Q(74, 57, 88, 57), Q(88, 66, 73, 70), Z], "leaf");
  ink(crown, [M(71, 85), Q(72, 68, 70, 37), M(71, 65), L(82, 57), M(70, 71), L(60, 62)]);
  ink(crown, [M(69, 59), Q(50, 69, 45, 54), Q(42, 44, 51, 39), Q(47, 27, 60, 25), Q(68, 12, 81, 25), Q(98, 25, 94, 39), Q(107, 49, 94, 58), Q(86, 65, 69, 59), Z], "leaf");
  ink(crown, [M(69, 65), Q(71, 48, 68, 33), M(70, 53), Q(77, 48, 82, 44), M(70, 50), L(61, 42)]);
  // 一滴水属于空态插画，真实首条结果到达后才切换到长成的树。
  const drop = ink(svg, [M(87, 43), Q(93, 30, 97, 42), Q(94, 50, 87, 43), Z], "river", "none");
  drop.classList.add("village-sprout");
}

function signpost(svg) {
  ground(svg);
  ink(svg, [M(67, 87), L(69, 27), L(75, 28), L(75, 87), Z], "wood");
  ink(svg, [M(40, 34), Q(72, 32, 95, 33), L(106, 41), L(96, 49), Q(70, 51, 40, 48), Z], "wood-light");
  ink(svg, [M(44, 56), Q(73, 55, 92, 57), L(93, 70), Q(67, 72, 45, 70), L(35, 64), Z], "wood-light");
  ink(svg, [M(55, 41), L(88, 41), M(53, 63), L(79, 63)], "none", "wood");
  ink(svg, [M(47, 84), Q(46, 77, 42, 75), M(47, 84), Q(48, 78, 52, 77), M(104, 85), Q(105, 77, 109, 75)], "none", "leaf");
}

function cottage(svg) {
  ground(svg);
  ink(svg, [M(38, 85), L(45, 51), L(101, 52), L(105, 85), Z], "wood-light");
  ink(svg, [M(38, 53), L(72, 24), L(109, 53), M(49, 53), L(73, 33), L(98, 54), M(70, 28), L(73, 50), M(45, 55), L(45, 83), M(98, 55), L(98, 85)]);
  ink(svg, [M(45, 64), L(98, 64), M(45, 75), L(98, 75)], "none", "wood");
  ink(svg, [M(62, 85), L(62, 69), Q(70, 61, 80, 69), L(80, 85), Z], "ground-2");
  ink(svg, [M(33, 40), L(33, 84), M(45, 40), L(28, 40), M(28, 58), L(41, 58), M(27, 76), L(42, 76), M(34, 81), L(47, 41)], "none", "wood");
}

function lantern(svg, x, y) {
  ink(svg, [M(x - 3, y - 5), Q(x, y - 13, x + 3, y - 5)], "none");
  const body = ink(svg, [M(x - 5, y - 5), L(x + 5, y - 5), L(x + 4, y + 6), L(x - 4, y + 6), Z]);
  body.style.removeProperty("fill");
  body.classList.add("village-lantern-core");
  ink(svg, [M(x - 6, y - 5), L(x + 6, y - 5), M(x - 5, y + 6), L(x + 5, y + 6)], "none");
}

function keeper(svg) {
  ground(svg);
  // 木门留出可通行的缺口，灯的发光范围仅局限在这幅小插画内。
  ink(svg, [M(28, 84), L(29, 38), L(53, 30), L(74, 38), L(74, 83), M(26, 40), L(53, 28), L(77, 40), M(22, 66), L(29, 64), M(22, 73), L(29, 72)], "none", "wood");
  ink(svg, [M(37, 83), L(37, 59), Q(51, 43, 65, 59), L(65, 83)], "none", "wood");
  ink(svg, [M(76, 87), Q(82, 75, 83, 65), Q(90, 58, 96, 68), L(102, 87), Q(90, 92, 76, 87), Z], "wood-light");
  ink(svg, [M(80, 66), Q(78, 56, 87, 53), Q(96, 54, 97, 63), Q(91, 67, 80, 66), Z], "wood");
  ink(svg, [M(91, 67), Q(96, 72, 98, 79), L(109, 75), M(84, 89), L(83, 92), M(94, 89), L(96, 92)]);
  const id = "village-welcome-glow";
  const gradient = svgNode("radialGradient", { id });
  gradient.append(svgNode("stop", { offset: 0 }), svgNode("stop", { offset: 1, "stop-opacity": 0 }));
  svg.append(gradient, svgNode("circle", { cx: 109, cy: 82, r: 23, fill: `url(#${id})`, class: "village-lantern-glow" }));
  lantern(svg, 109, 82);
}

export function renderVillageIllustration(kind) {
  const svg = svgNode("svg", { viewBox: kind === "beacon" ? "0 0 24 24" : "0 0 144 100", class: `village-illustration village-illustration--${kind}`, "aria-hidden": "true", focusable: "false" });
  const painter = { seedling, signpost, cottage, keeper, beacon: node => lantern(node, 12, 13) }[kind];
  painter(svg);
  return svg;
}

export function growSeedling(svg) {
  svg.classList.add("is-grown");
}

const workspace = $("chat-workspace"), welcomeArt = $("welcome-illustration"), beacon = $("welcome-beacon");
welcomeArt.append(renderVillageIllustration("keeper"));
beacon.prepend(renderVillageIllustration("beacon"));
for (const id of ["extension-agents-empty", "extension-mcp-empty"]) $(id).prepend(renderVillageIllustration("cottage"));

let chat = null, background = null;
const lanternText = { idle: "空闲", running: "运行中", approval: "等待审批", error: "出错" };
function updateLantern() {
  // 工作区入口确定当前观察对象，断线或没有已观察任务时让灯保持静默。
  const state = (workspace.dataset.entryMode === "task" ? background : chat)?.state || "unknown";
  if (workspace.dataset.lantern === state) return;
  workspace.dataset.lantern = state;
  $("welcome-lantern-status").textContent = lanternText[state] || "";
  beacon.title = lanternText[state] || "";
}
subscribeWorld("chat", fact => { chat = fact; updateLantern(); });
subscribeWorld("background", fact => { background = fact; updateLantern(); });
new MutationObserver(updateLantern).observe(workspace, { attributes: true, attributeFilter: ["data-entry-mode"] });

import { canvasColor } from "../theme-tokens.js";

const svgNamespace = "http://www.w3.org/2000/svg";

// 笔宽和笔触偏移从同一套主题令牌读取，Canvas 缩放仍由场景负责。
export function penScale(token) {
  const value = Number.parseFloat(canvasColor(token.replace(/^--world-/, "")));
  return Number.isFinite(value) ? value : 1;
}

// 路径回调共用 moveTo、lineTo、quadraticCurveTo 和 closePath。SVG 记录指令，Canvas 直接写路径。
export function tracePen(target, outline) {
  if (target.namespaceURI !== svgNamespace) {
    target.beginPath();
    outline(target);
    return target;
  }
  const commands = [];
  outline({
    moveTo: (x, y) => commands.push(`M${x} ${y}`),
    lineTo: (x, y) => commands.push(`L${x} ${y}`),
    quadraticCurveTo: (cx, cy, x, y) => commands.push(`Q${cx} ${cy} ${x} ${y}`),
    closePath: () => commands.push("Z"),
  });
  const path = document.createElementNS(svgNamespace, "path");
  path.setAttribute("d", commands.join(" "));
  return path;
}

// 稳定的轻微曲率在重绘时不会抖动，适用于插画里的地面、叶片和木料。
export function penCurve(x, y, endX, endY, bend = 1) {
  return g => {
    g.moveTo(x, y);
    g.quadraticCurveTo((x + endX) / 2, (y + endY) / 2 + bend * penScale("--world-pen-jitter"), endX, endY);
  };
}

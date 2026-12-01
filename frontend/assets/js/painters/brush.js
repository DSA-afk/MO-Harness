import { canvasAlpha, canvasColor } from "../theme-tokens.js";
import { penScale, tracePen } from "./pen.js";

const tone = paint => typeof paint === "string" ? canvasColor(paint)
  : paint?.token ? canvasAlpha(paint.token, paint.opacity) : paint;

// 笔触在地物的局部坐标中绘制，位置、比例和透明度由场景投影提供。
export function ink(ctx, outline, fill = null, color = null, width = 1) {
  tracePen(ctx, outline);
  if (fill) {
    ctx.fillStyle = tone(fill);
    ctx.fill();
  }
  if (color) {
    ctx.strokeStyle = tone(color);
    ctx.lineWidth = width * penScale("--world-pen-width");
    ctx.stroke();
  }
}

export function local(ctx, thing, draw) {
  ctx.save();
  ctx.translate(thing.x, thing.y);
  ctx.scale(thing.scale, thing.scale);
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.setLineDash([]);
  draw(ctx);
  ctx.restore();
}

export function light(ctx, x, y, radius, token, alpha) {
  const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
  gradient.addColorStop(0, canvasAlpha(token, alpha));
  gradient.addColorStop(1, canvasAlpha(token, 0));
  ctx.fillStyle = gradient;
  ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
}

export function shade(ctx, radius, alpha = .55) {
  ctx.save();
  ctx.scale(1, .19);
  light(ctx, 0, 0, radius, "shadow", alpha);
  ctx.restore();
}

export function tint(ctx, start, end, colors) {
  const gradient = ctx.createLinearGradient(...start, ...end);
  colors.forEach((color, i) => gradient.addColorStop(i / (colors.length - 1), canvasColor(color)));
  return gradient;
}

// 用偏斜的二次曲线画窗和补丁，边线复用同一轮廓。
export function pane(ctx, x, y, w, h, fill, color = null) {
  const jitter = penScale("--world-pen-jitter");
  ink(ctx, g => {
    g.moveTo(x, y + jitter);
    g.quadraticCurveTo(x + w * .47, y - jitter, x + w, y);
    g.quadraticCurveTo(x + w + jitter, y + h * .64, x + w - .28 * jitter, y + h);
    g.quadraticCurveTo(x + w * .53, y + h - .56 * jitter, x - .28 * jitter, y + h + .71 * jitter);
    g.closePath();
  }, fill, color, .75);
}

export function leaf(ctx, x, y, radius, fill, lean = 0) {
  ink(ctx, g => {
    g.moveTo(x - radius * .83, y + radius * .43);
    g.quadraticCurveTo(x - radius * 1.17, y - radius * .52, x - radius * .31 + lean, y - radius * .81);
    g.quadraticCurveTo(x + radius * .46, y - radius * 1.02, x + radius * .72, y - radius * .45);
    g.quadraticCurveTo(x + radius * 1.13, y + radius * .11, x + radius * .69, y + radius * .55);
    g.quadraticCurveTo(x + radius * .04, y + radius * .96, x - radius * .83, y + radius * .43);
  }, fill);
}

export function mossOn(ctx, x, y, spread, amount) {
  if (!(amount > 0)) return;
  ctx.save();
  ctx.globalAlpha *= amount;
  for (let i = 0; i < 4; i++) {
    const px = x + (i - 1.5) * spread * .46;
    const py = y - Math.sin(i * 2.4 + .4) * 2.5;
    leaf(ctx, px, py, 3 + i % 2 * 1.8, i % 2 ? "leaf" : "leaf-shadow", i - 1);
  }
  ink(ctx, g => {
    g.moveTo(x - spread * .4, y);
    g.quadraticCurveTo(x - spread * .5, y - 8, x - spread * .15, y - 13);
  }, null, "leaf-light", .8);
  ctx.restore();
}

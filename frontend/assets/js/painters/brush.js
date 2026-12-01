// 笔触在地物的局部坐标中绘制，位置、比例和透明度由场景投影提供。
export function ink(ctx, outline, fill = null, color = null, width = 1) {
  ctx.beginPath();
  outline(ctx);
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  if (color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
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

export function light(ctx, x, y, radius, color, alpha) {
  const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
  gradient.addColorStop(0, `rgba(${color},${alpha})`);
  gradient.addColorStop(1, `rgba(${color},0)`);
  ctx.fillStyle = gradient;
  ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
}

export function shade(ctx, radius, alpha = .55) {
  ctx.save();
  ctx.scale(1, .19);
  light(ctx, 0, 0, radius, "3,9,12", alpha);
  ctx.restore();
}

export function tint(ctx, start, end, colors) {
  const gradient = ctx.createLinearGradient(...start, ...end);
  colors.forEach((color, i) => gradient.addColorStop(i / (colors.length - 1), color));
  return gradient;
}

// 用偏斜的二次曲线画窗和补丁，边线复用同一轮廓。
export function pane(ctx, x, y, w, h, fill, color = null) {
  ink(ctx, g => {
    g.moveTo(x, y + .7);
    g.quadraticCurveTo(x + w * .47, y - .7, x + w, y);
    g.quadraticCurveTo(x + w + .7, y + h * .64, x + w - .2, y + h);
    g.quadraticCurveTo(x + w * .53, y + h - .4, x - .2, y + h + .5);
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
    leaf(ctx, px, py, 3 + i % 2 * 1.8, i % 2 ? "#647650" : "#405745", i - 1);
  }
  ink(ctx, g => {
    g.moveTo(x - spread * .4, y);
    g.quadraticCurveTo(x - spread * .5, y - 8, x - spread * .15, y - 13);
  }, null, "#7c825c", .8);
  ctx.restore();
}

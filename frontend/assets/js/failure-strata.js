import { canvasAlpha, canvasColor } from "./theme-tokens.js";

const layers = [
  ["strata-passed", "strata-pass-edge"],
  ["strata-unknown", "strata-unknown-edge"],
  ["strata-setup", "strata-setup-edge"],
  ["strata-failed", "star-failed"],
];

function ridge(ctx, points) {
  for (let i = 1; i < points.length - 1; i += 1) {
    ctx.quadraticCurveTo(i * 10, points[i], i * 10 + 5, (points[i] + points[i + 1]) / 2);
  }
  const last = points.length - 1;
  ctx.quadraticCurveTo(last * 10 - 5, points[last - 1], last * 10, points[last]);
}

// 原稿用叠起的噪声地层表示当前星图。厚度分母使用本次目录中的真实任务数。
export function drawFailureStrata(ctx, width, height, counts, current, time, finish, noise) {
  const { passed, unknown, setup_error: setup, failed } = counts;
  const unscored = unknown + (counts.running ?? 0) + (counts.completed ?? 0) + (counts.review ?? 0);
  const total = passed + unscored + setup + failed;
  if (!total) return;
  const targets = [passed, passed + unscored, passed + unscored + setup, total];
  const unit = height * .16 / total;
  const amplitude = Math.min(30, height * .075);
  const pointCount = Math.ceil(width / 10) + 2;
  for (let index = 0; index < current.length; index += 1) {
    current[index] += (targets[index] - current[index]) * (finish ? 1 : .14);
  }
  for (let index = layers.length - 1; index >= 0; index -= 1) {
    const thickness = (current[index] - (current[index - 1] ?? 0)) / total;
    if (thickness < .001) continue;
    const points = Array.from({ length: pointCount }, (_, x) =>
      height - unit * current[index] - amplitude * (noise(x / 20 + index * 2.1 + time / 11) - .4),
    );
    const [fill, stroke] = layers[index];
    const gradient = ctx.createLinearGradient(0, Math.min(...points), 0, height);
    gradient.addColorStop(0, canvasColor(fill));
    gradient.addColorStop(1, canvasColor("sky-bottom"));
    ctx.globalAlpha = Math.min(1, thickness * 36);
    ctx.beginPath();
    ctx.moveTo(0, height);
    ctx.lineTo(0, points[0]);
    ridge(ctx, points);
    ctx.lineTo((pointCount - 1) * 10, height);
    ctx.closePath();
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.beginPath();
    ctx.moveTo(0, points[0]);
    ridge(ctx, points);
    ctx.strokeStyle = canvasAlpha(stroke, index === 3 ? .75 : .4);
    ctx.lineWidth = 1.2;
    if (index === 3) {
      ctx.shadowColor = canvasAlpha("star-failed", .9);
      ctx.shadowBlur = 14;
    }
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.globalAlpha = 1;
  }
}

import { canvasAlpha, canvasColor } from "./theme-tokens.js";

const uiFont = '"Segoe UI","Microsoft YaHei UI","PingFang SC",sans-serif';
const serif = '"Noto Serif SC","Source Han Serif SC","Songti SC",Georgia,serif';
const states = { unknown: "尚未测量", passed: "通过", failed: "失败", setup_error: "初始化异常", running: "正在测试", completed: "执行结束，未评分", review: "需人工核对" };
const colors = ["trajectory-model", "trajectory-tool", "star-failed"];
const widths = [5, 3, 5.5];
const measured = (value) => Number.isFinite(value) && value >= 0;
const seconds = (value) => `${value.toFixed(2)} 秒`;

// 仅用已记录步骤给螺线分配笔触长度。实际总耗时单列，不用于补齐或缩放步骤。
export function drawTrajectory(ctx, width, height, star, fade, time, motion, noise, glow) {
  if (!star || fade < .01) return;
  const { x, y, phase, task, result } = star;
  const all = result.steps ?? [];
  const steps = all.filter((step) => measured(step.seconds));
  const total = steps.reduce((sum, step) => sum + step.seconds, 0);
  const knownByKind = { model: null, tool: null };
  for (const step of steps) {
    knownByKind[step.kind] = (knownByKind[step.kind] ?? 0) + step.seconds;
  }
  glow(x, y, 96, "sky-top", .72 * fade);
  if (total > 0) {
    const length = 12.5;
    const limit = fade * length;
    const scale = width < 600 ? .78 : 1;
    const point = (angle, kind) => {
      const heading = -1.57 + angle;
      const shake = kind === 2 && motion && fade < .99 ? 2.4 * Math.sin(angle * 16 + time * 18) : 0;
      const radius = scale * (16 + angle * 3.7 + 3 * noise(angle * .9 + phase) + shake);
      return [x + Math.cos(heading) * radius, y + Math.sin(heading) * radius];
    };
    let start = 0;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.setLineDash(result.inferred ? [2, 2.5] : []);
    for (const step of steps) {
      const kind = step.error ? 2 : step.kind === "tool" ? 1 : 0;
      const end = start + step.seconds / total * length;
      const visible = Math.min(end, limit);
      if (visible > start) {
        ctx.strokeStyle = canvasColor(colors[kind]);
        ctx.lineWidth = widths[kind];
        ctx.beginPath();
        ctx.moveTo(...point(start, kind));
        for (let angle = start + .08; angle < visible; angle += .08) ctx.lineTo(...point(angle, kind));
        ctx.lineTo(...point(visible, kind));
        ctx.stroke();
      }
      start = end;
    }
    ctx.setLineDash([]);
    glow(...point(limit, 0), 12, "lantern-highlight", .8 * fade);
  }

  const narrow = width < 600;
  const right = x > width * .6;
  const labelX = narrow ? Math.max(18, Math.min(x - 75, width - 238)) : x + (right ? -104 : 104);
  const labelY = narrow ? Math.min(y + 69, height - 136) : y - 8;
  const maxWidth = narrow ? Math.min(220, width - 36) : Math.max(106, (right ? labelX : width - labelX) - 18);
  const pieces = [];
  if (knownByKind.model !== null) pieces.push(`模型 ${seconds(knownByKind.model)}`);
  if (knownByKind.tool !== null) pieces.push(`工具 ${seconds(knownByKind.tool)}`);
  const coverage = all.length > steps.length ? `${all.length - steps.length} 步耗时尚未测量` : null;
  const orderNote = result.inferred && steps.length ? "顺序为推断" : null;

  ctx.globalAlpha = fade;
  ctx.textAlign = !narrow && right ? "right" : "left";
  ctx.fillStyle = canvasColor("canvas-text");
  ctx.font = `600 16px ${serif}`;
  ctx.fillText(`${task.id}，${task.group || task.category}`, labelX, labelY, maxWidth);
  ctx.font = `13px ${uiFont}`;
  ctx.fillStyle = canvasColor("canvas-secondary");
  const duration = measured(result.seconds) ? seconds(result.seconds) : "耗时尚未测量";
  const state = states[result.status] ?? states.unknown;
  const summary = result.status === "unknown" && !measured(result.seconds) ? state : `${state}，${duration}`;
  ctx.fillText(summary, labelX, labelY + 20, maxWidth);
  ctx.fillText(pieces.join("，") || "轨迹耗时尚未测量", labelX, labelY + 38, maxWidth);
  if (orderNote || coverage) {
    ctx.fillText([orderNote, coverage].filter(Boolean).join("，"), labelX, labelY + 56, maxWidth);
  }
  ctx.globalAlpha = 1;
  ctx.textAlign = "left";
}

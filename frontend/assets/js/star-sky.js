import { drawFailureStrata } from "./failure-strata.js";
import { drawTrajectory } from "./trajectory-rings.js";
import { createCamera } from "./camera.js";
import { createVillageScene } from "./village-scene.js";
import { switchThreshold } from "./village-model.js";
import { hash } from "./village-layout.js";
import { cancelFrame, requestFrame } from "./frame-scheduler.js";
import { canvasAlpha, canvasColor, canvasTheme, onCanvasTheme } from "./theme-tokens.js";

const tau = Math.PI * 2;
const desktopCenters = [[.2, .28], [.66, .24], [.3, .56], [.72, .52]];
const mobileCenters = [[.3, .2], [.7, .3], [.3, .5], [.7, .62]];
const uiFont = '"Segoe UI","Microsoft YaHei UI","PingFang SC",sans-serif';
const missing = { status: "unknown", seconds: null };
const emptyCounts = { passed: 0, failed: 0, setup_error: 0, unknown: 0, running: 0, completed: 0, review: 0 };
const stateOf = (result) => Object.hasOwn(emptyCounts, result?.status) ? result.status : "unknown";

const h = (n) => {
  const x = Math.sin(n * 127.1) * 43758.5453;
  return x - Math.floor(x);
};
function noise(x) {
  const i = Math.floor(x), f = x - i;
  const t = f * f * (3 - 2 * f);
  return h(i) * (1 - t) + h(i + 1) * t;
}
const ridgeNoise = (x) => (noise(x) + .5 * noise(x * 2.1 + 7) + .25 * noise(x * 4.3 + 3)) / 1.75;
const dust = Array.from({ length: 170 }, (_, i) => [
  hash("dust-x:" + i), hash("dust-y:" + i), .3 + hash("dust-size:" + i) * 1.1,
  hash("dust-phase:" + i) * tau, .1 + hash("dust-alpha:" + i) * .3,
]);

function blob(ctx, x, y, radius, amplitude, time, phase) {
  const vertices = Array.from({ length: 12 }, (_, i) => {
    const angle = i / 12 * tau;
    const dx = Math.cos(angle), dy = Math.sin(angle);
    const r = radius + amplitude * noise(dx * 1.2 + dy * .9 + time + phase);
    return [x + dx * r, y + dy * r];
  });
  const midpoint = (left, right) => [(left[0] + right[0]) / 2, (left[1] + right[1]) / 2];
  ctx.beginPath();
  ctx.moveTo(...midpoint(vertices[0], vertices.at(-1)));
  for (let i = 0; i < vertices.length; i += 1) {
    const next = vertices[(i + 1) % vertices.length];
    ctx.quadraticCurveTo(...vertices[i], ...midpoint(vertices[i], next));
  }
  ctx.closePath();
}

function drawStar(ctx, glow, star, time, motion, dense) {
  const { x, y, phase, state } = star;
  if (state === "unknown") {
    ctx.fillStyle = canvasAlpha("star", .42);
    const flecks = dense ? 6 : 9;
    for (let i = 0; i < flecks; i += 1) {
      const angle = i / flecks * tau + phase;
      const radius = 4.5 + 1.2 * Math.sin(i * 2.3 + phase);
      ctx.beginPath();
      ctx.ellipse(x + Math.cos(angle) * radius, y + Math.sin(angle) * radius, .89, .59, angle, 0, tau);
      ctx.fill();
    }
  } else if (state === "passed") {
    const breath = motion ? .88 + .12 * Math.sin(time * 1.2 + phase) : 1;
    const dark = canvasTheme() === "dark";
    glow(x, y, 24, "star-passed", (dark ? .42 : .16) * breath);
    if (dark) glow(x, y, 7, "star-core", .95);
    ctx.fillStyle = canvasColor("star-core");
    ctx.beginPath();
    ctx.arc(x, y, 1.5, 0, tau);
    ctx.fill();
    ctx.lineCap = "round";
    ctx.strokeStyle = canvasAlpha("star-passed", .64 * breath);
    ctx.lineWidth = .9;
    const rays = dense ? 3 : 5;
    ctx.beginPath();
    for (let i = 0; i < rays; i += 1) {
      const angle = i / rays * tau + phase;
      const length = (7 + 10 * noise(i * 3 + phase)) * breath;
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(x + Math.cos(angle + .35) * length * .55,
        y + Math.sin(angle + .35) * length * .55, x + Math.cos(angle) * length, y + Math.sin(angle) * length);
    }
    ctx.stroke();
  } else if (state === "failed") {
    glow(x, y, 26, "star-failed", motion ? .32 + .08 * noise(time + phase) : .36);
    blob(ctx, x, y, 4.6, 3, 0, phase);
    ctx.fillStyle = canvasColor("star-failed");
    ctx.fill();
    // 上浮的红色余烬是失败形态的一部分。静止时保留形状，涟漪仅在状态变化时播放。
    for (let i = 0; i < 2; i += 1) {
      const angle = i * 1.8 + phase;
      ctx.fillStyle = canvasAlpha("star-ember", i === 0 ? .55 : .3);
      ctx.beginPath();
      ctx.ellipse(x + Math.cos(angle) * 4, y - 7 - i * 5, 1.3 - i * .3, .65, angle, 0, tau);
      ctx.fill();
    }
  } else if (state === "running" || state === "completed" || state === "review") {
    // 单题运行的执行结局独立于质量评分。运行、完成和需核对各有可辨认的轮廓。
    const token = `star-${state}`;
    const breath = state === "running" && motion ? .62 + .24 * Math.sin(time * 2 + phase) : .82;
    glow(x, y, state === "completed" ? 21 : 17, token, .24 * breath);
    ctx.strokeStyle = canvasColor(token);
    ctx.fillStyle = canvasAlpha(token, breath);
    ctx.lineWidth = 1.35;
    ctx.beginPath();
    if (state === "review") {
      ctx.moveTo(x, y - 7); ctx.lineTo(x + 6, y + 4); ctx.lineTo(x - 6, y + 4); ctx.closePath();
    } else if (state === "running") {
      ctx.arc(x, y, 5.5, 0, tau);
    } else {
      ctx.moveTo(x, y - 8); ctx.lineTo(x + 2.4, y - 2.4); ctx.lineTo(x + 8, y);
      ctx.lineTo(x + 2.4, y + 2.4); ctx.lineTo(x, y + 8); ctx.lineTo(x - 2.4, y + 2.4);
      ctx.lineTo(x - 8, y); ctx.lineTo(x - 2.4, y - 2.4); ctx.closePath();
      ctx.fill();
    }
    ctx.stroke();
  } else {
    glow(x, y, 16, "star-setup", .2);
    blob(ctx, x, y, 4.2, 2, 0, phase);
    ctx.fillStyle = canvasAlpha("star-setup", .6);
    ctx.fill();
    ctx.strokeStyle = canvasAlpha("star-setup", .55);
    ctx.lineWidth = 1;
    ctx.lineCap = "round";
    ctx.beginPath();
    for (let i = 0; i < 3; i += 1) {
      const angle = i * 2.09 + phase;
      // 灰蓝异常星外缘用短曲笔，区别于未测量的封闭散点圈。
      ctx.moveTo(x + Math.cos(angle) * 8, y + Math.sin(angle) * 8);
      ctx.quadraticCurveTo(x + Math.cos(angle + .23) * 12.2, y + Math.sin(angle + .23) * 12.2,
        x + Math.cos(angle + .69) * 9.4, y + Math.sin(angle + .69) * 9.4);
    }
    ctx.stroke();
  }
}

function drawChange(ctx, glow, star, now) {
  if (!star.change) return;
  const elapsed = now - star.change.at;
  const nova = star.change.state !== "failed";
  const color = nova ? "star-completed" : "star-failed";
  const offsets = nova ? [0] : [0, 260];
  if (elapsed >= (nova ? 600 : 900)) {
    star.change = null;
    return;
  }
  for (const delay of offsets) {
    const progress = (elapsed - delay) / 600;
    if (progress < 0 || progress >= 1) continue;
    ctx.strokeStyle = canvasAlpha(color, 1 - progress);
    ctx.lineWidth = 1.5;
    const drift = delay ? 3.5 : 1.6;
    blob(ctx, star.x + Math.cos(star.phase + delay) * drift, star.y + Math.sin(star.phase + delay) * drift,
      progress * (nova ? 46 : 34) + 1, 3 + progress * 6, elapsed / 380, star.phase + delay);
    ctx.stroke();
  }
  if (nova) glow(star.x, star.y, 30, color, .6 * (1 - elapsed / 600));
}

function drawConstellations(ctx, groups, width) {
  ctx.lineWidth = 1.28;
  ctx.lineCap = "round";
  ctx.strokeStyle = canvasAlpha("constellation", .42);
  ctx.setLineDash([2.2, 4.7]);
  ctx.fillStyle = canvasColor("canvas-secondary");
  ctx.font = (width < 700 ? 12 : 13) + "px " + uiFont;
  ctx.textAlign = "center";
  if ("letterSpacing" in ctx) ctx.letterSpacing = width < 700 ? "1px" : "3px";
  for (const { label, stars, maxText } of groups) {
    const first = stars[0], last = stars.at(-1);
    if (stars.length > 1) {
      ctx.beginPath();
      ctx.moveTo(first.x, first.y);
      for (let i = 1; i < stars.length - 1; i += 1) {
        const star = stars[i], next = stars[i + 1];
        ctx.quadraticCurveTo(star.x, star.y, (star.x + next.x) / 2, (star.y + next.y) / 2);
      }
      const beside = stars.at(-2);
      ctx.quadraticCurveTo((last.x + beside.x) / 2 - 5 * Math.sin(last.phase),
        last.y + 7 * Math.cos(last.phase), last.x, last.y);
      ctx.stroke();
    }
    ctx.fillText(label, stars.reduce((sum, star) => sum + star.x, 0) / stars.length,
      Math.min(...stars.map((star) => star.y)) - 24, maxText);
  }
  ctx.setLineDash([]);
  ctx.textAlign = "left";
  if ("letterSpacing" in ctx) ctx.letterSpacing = "0px";
}

// 同一题的种子来自固定 ID，运行切换只更改其状态及观测值。
function constellationData(tasks) {
  const byCategory = new Map();
  for (const task of tasks) {
    const label = task.group || task.category || "未分类";
    if (!byCategory.has(label)) byCategory.set(label, []);
    byCategory.get(label).push(task);
  }
  return [...byCategory].map(([label, members]) => {
    const ordered = [...members].sort((a, b) => hash(a.id) - hash(b.id) || a.id.localeCompare(b.id));
    const stars = ordered.map((task, index) => {
      const angle = index / ordered.length * tau + hash(task.id + ":angle") * .7;
      const radius = ordered.length === 1 ? 0 : .45 + hash(task.id + ":radius") * .55;
      return { task, ox: Math.cos(angle) * radius, oy: Math.sin(angle) * radius * .8,
        phase: hash(task.id + ":phase") * tau, switchAt: switchThreshold(task.id),
        state: "unknown", result: missing, change: null };
    });
    return { label, stars };
  });
}

export function createStarSky(canvas, { onFrame, onSelection, onActivate, onGroundHover, onGroundItems } = {}) {
  const ctx = canvas.getContext("2d");
  const media = window.matchMedia("(prefers-reduced-motion: reduce)");
  const listeners = new AbortController();
  const options = { signal: listeners.signal };
  const tones = new Map();
  const camera = createCamera();
  const village = createVillageScene(camera);
  let active = false, width = 0, height = 0, ratio = 1, previousFrame = 0;
  let progress = 0, counts = { ...emptyCounts }, fromLabel = "", toLabel = "", background;
  let groups = [], stars = [], hovered = null, pinned = null, expanded = null, fade = 0;
  let lastSelection = null, lastResult = null, lastHovered = null, lastPinned = false, lastFrame = "";
  let staticLayer = null, layerDirty = true, layerOpen = -1;
  let starIndex = new Map(), view = camera.step(0, false);
  let pointer = null, gesture = null, over = null, entryTimer = 0, dragged = false, canEnter = false;
  let compare = false, highlighted = null;
  const stratum = [0, 0, 0, 0];

  function glow(x, y, radius, tint, alpha, target = ctx) {
    if (!tones.has(tint)) {
      const stamp = document.createElement("canvas");
      stamp.width = stamp.height = 96;
      const pen = stamp.getContext("2d");
      const gradient = pen.createRadialGradient(48, 48, 0, 48, 48, 48);
      gradient.addColorStop(0, canvasColor(tint));
      gradient.addColorStop(1, canvasAlpha(tint, 0));
      pen.fillStyle = gradient;
      pen.fillRect(0, 0, 96, 96);
      tones.set(tint, stamp);
    }
    const before = target.globalAlpha;
    target.globalAlpha *= alpha;
    target.drawImage(tones.get(tint), x - radius, y - radius, radius * 2, radius * 2);
    target.globalAlpha = before;
  }

  function layout() {
    const narrow = width < 700;
    // 画布嵌入工作区后，多留一行给来源控件，窄屏也不会压住第一组星座。
    const topInset = narrow ? Math.min(62, height * .12) : Math.min(36, height * .07);
    const columns = Math.max(1, Math.ceil(Math.sqrt(groups.length * (narrow ? .7 : 1.35))));
    const rows = Math.max(1, Math.ceil(groups.length / columns));
    for (const [index, group] of groups.entries()) {
      let center;
      if (groups.length === 1) center = [.5, .45];
      else if (groups.length === 2) center = index === 0 ? [.29, .37] : [.7, .48];
      else if (groups.length <= 4) center = (narrow ? mobileCenters : desktopCenters)[index];
      else center = [((index % columns) + .5) / columns, ((Math.floor(index / columns) + .5) / rows) * .85];
      const cluster = narrow ? width * .15 : Math.min(width, height) * .17;
      const multi = groups.length > 4;
      const radiusX = Math.min(cluster * (narrow ? 1 : 1.3), width / (multi ? columns * 3 : 5));
      const radiusY = Math.min(cluster, height / (multi ? rows * 6 : 8));
      group.maxText = multi ? width / columns - 10 : width * .33;
      for (const star of group.stars) {
        star.x = star.bx = center[0] * width + star.ox * radiusX;
        star.y = star.by = (.2 + center[1] * .5) * height + topInset + star.oy * radiusY;
      }
    }
  }

  function schedule() { if (active && width && height) requestFrame(draw); }

  function recolor() {
    tones.clear();
    layerDirty = true;
    village.updateTheme();
    if (!width || !height) return;
    const dark = canvasTheme() === "dark";
    background = dark
      ? ctx.createRadialGradient(width * .5, height * .3, 0, width * .5, height * .3, Math.max(width, height) * .8)
      : ctx.createLinearGradient(0, 0, 0, height);
    background.addColorStop(0, canvasColor("sky-top"));
    background.addColorStop(1, canvasColor("sky-bottom"));
    // 切换主题时减少动画模式和缓存的大题集同样重画一次。
    schedule();
  }
  const stopTheme = onCanvasTheme(recolor);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const newRatio = window.devicePixelRatio || 1;
    if (!rect.width || !rect.height || (width === rect.width && height === rect.height && ratio === newRatio)) return;
    width = rect.width;
    height = rect.height;
    ratio = newRatio;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    camera.resize(width, height);
    village.resize(width, height, ratio);
    recolor();
    layout();
    schedule();
  }

  function drawSkyStar(target, brushGlow, star, time, motion, dense, open) {
    const scale = 1 - .27 * open;
    target.save();
    target.translate(star.x, star.y);
    target.scale(scale, scale);
    target.translate(-star.x, -star.y);
    drawStar(target, brushGlow, star, time, motion, dense);
    target.restore();
  }

  function drawDenseLayer(time) {
    const anchorX = width * .055 * view.open, anchorY = height * .014 * view.open;
    if (layerDirty || layerOpen !== view.open) {
      // 大题集缓存星点与连线，仅在尺寸、目录或状态变化时重绘；涟漪和下钻仍在主画布独立更新。
      staticLayer ??= document.createElement("canvas");
      staticLayer.width = canvas.width;
      staticLayer.height = canvas.height;
      const brush = staticLayer.getContext("2d");
      brush.setTransform(ratio, 0, 0, ratio, 0, 0);
      for (const star of stars) {
        star.x = star.bx * view.skyScaleX + anchorX;
        star.y = star.by * view.skyScaleY + anchorY;
      }
      drawConstellations(brush, groups, width);
      const staticGlow = (x, y, radius, tint, alpha) => glow(x, y, radius, tint, alpha, brush);
      for (const star of stars) drawSkyStar(brush, staticGlow, star, 0, false, true, view.open);
      layerDirty = false;
      layerOpen = view.open;
    }
    const dx = view.skyX - anchorX + (time ? (noise(time * .25) - .5) * 4 : 0);
    const dy = view.skyY - anchorY + (time ? (noise(time * .25 + 40) - .5) * 4 : 0);
    ctx.drawImage(staticLayer, dx, dy, width, height);
    for (const star of stars) {
      star.x = star.bx * view.skyScaleX + anchorX + dx;
      star.y = star.by * view.skyScaleY + anchorY + dy;
    }
  }

  function draw(now) {
    if (!active || document.hidden) return;
    const motion = !media.matches;
    const dense = stars.length >= 50;
    if (motion && now - previousFrame < (stars.length > 350 ? 27 : 13)) {
      schedule();
      return;
    }
    const elapsed = previousFrame ? Math.min(70, now - previousFrame) : 16;
    previousFrame = now;
    const time = motion ? now / 1000 : 0;
    camera.look(gesture?.dragging ? null : pointer);
    view = camera.step(elapsed, motion);
    ctx.fillStyle = background;
    ctx.fillRect(0, 0, width, height);
    const horizon = village.skyline(width * .5, view);
    if (view.open > .012) {
      const haze = ctx.createLinearGradient(0, horizon - height * .18, 0, horizon + height * .045);
      haze.addColorStop(0, canvasAlpha("sky-haze", 0));
      haze.addColorStop(1, canvasAlpha("sky-haze", .25 * view.open));
      ctx.fillStyle = haze;
      ctx.fillRect(0, horizon - height * .18, width, height * .26);
    }
    for (const [x, y, size, phase, alpha] of dust) {
      ctx.fillStyle = canvasAlpha("star", alpha * (motion ? .84 + .08 * Math.sin(time * .8 + phase) : 1));
      ctx.beginPath();
      ctx.ellipse((x * width + time * size * .45) % width, y * height * .85, size * .7, size * .52, phase, 0, tau);
      ctx.fill();
    }
    // 整片星图先投影进远处天空。山脊在星图之后绘制，因此能自然挡住低处星光。
    ctx.save();
    ctx.globalAlpha = 1 - .13 * view.open;
    if (dense && (view.open === 0 || view.open === 1)) drawDenseLayer(time);
    else {
      for (const star of stars) {
        star.x = star.bx * view.skyScaleX + view.skyX + (noise(time * .25 + star.phase * 5) - .5) * 10;
        star.y = star.by * view.skyScaleY + view.skyY + (noise(time * .25 + star.phase * 5 + 40) - .5) * 10;
      }
      drawConstellations(ctx, groups, width);
      for (const star of stars) drawSkyStar(ctx, glow, star, time, motion, dense, view.open);
    }
    ctx.restore();
    const marked = starIndex.get(highlighted) ?? pinned;
    if (marked && !camera.inVillage) {
      ctx.strokeStyle = canvasAlpha("star-completed", .8);
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.arc(marked.x, marked.y, 18, 0, tau);
      ctx.stroke();
    }
    if (motion) for (const star of stars) drawChange(ctx, glow, star, now);
    const selected = camera.inVillage ? null : pinned || hovered;
    if (selected && selected !== expanded) {
      expanded = selected;
      fade = 0;
    }
    fade += ((selected ? 1 : 0) - fade) * (motion ? .2 : 1);
    drawTrajectory(ctx, width, height, expanded, fade, time, motion, noise, glow);
    village.draw(ctx, view, now, motion);
    if (view.open < .36) drawFailureStrata(ctx, width, height, counts, stratum, time, !motion, ridgeNoise);
    if (view.open < .3) {
      const lanternX = width * .58, lanternY = village.skyline(lanternX, view) - 2;
      const near = pointer && Math.abs(pointer.y - groundTop(pointer)) < height * .10;
      const strength = (near ? .56 : .28) * (1 - view.open / .3);
      glow(lanternX, lanternY, near ? 38 : 25, "lantern-glow", strength);
      glow(lanternX, lanternY, 5, "lantern", strength);
    }
    const ground = camera.inVillage && view.open > .54 && !gesture?.dragging;
    over = ground ? village.hit(pointer) : null;
    if (ground) village.showHighlight(ctx, over, starIndex);
    canvas.style.cursor = over || hovered ? "pointer" : gesture?.dragging ? "grabbing" : "";
    onGroundHover?.(village.hover(over));
    if (ground) drawPanEdges();
    checkGroundEntry();
    if (motion) schedule();
  }

  function drawPanEdges() {
    if (!camera.maxPan) return;
    ctx.save();
    ctx.strokeStyle = canvasAlpha("canvas-text", .7);
    ctx.lineWidth = 1.3;
    const y = height * .70;
    for (const direction of [-1, 1]) {
      if (direction < 0 ? camera.pan <= .005 : camera.pan >= camera.maxPan - .005) continue;
      const x = direction < 0 ? 17 : width - 17;
      ctx.beginPath();
      ctx.moveTo(x - direction * 5, y - 8);
      ctx.quadraticCurveTo(x + direction * 8, y, x - direction * 5, y + 8);
      ctx.stroke();
    }
    ctx.restore();
  }

  function reportSelection() {
    const selected = pinned || hovered;
    if (selected === lastSelection && selected?.result === lastResult && hovered === lastHovered && Boolean(pinned) === lastPinned) return;
    lastSelection = selected;
    lastResult = selected?.result;
    lastHovered = hovered;
    lastPinned = Boolean(pinned);
    onSelection?.(selected ? { task: selected.task, result: selected.result, pinned: lastPinned, hovered: hovered?.task.id } : null);
  }

  function updateResults(animate, observation = false) {
    counts = { ...emptyCounts };
    const now = performance.now();
    for (const star of stars) {
      const result = (progress >= star.switchAt ? star.task.b : star.task.a) ?? missing;
      const old = star.state, next = stateOf(result);
      star.result = result;
      star.state = next;
      counts[next] += 1;
      if (old === next) continue;
      layerDirty = true;
      const changedResult = observation ? old === "running" && (next === "completed" || next === "failed")
        : compare && (next === "passed" || next === "failed");
      star.change = animate && changedResult && !media.matches ? { state: next, at: now } : null;
    }
    const transitioning = progress > 0 && progress < 1 && fromLabel !== toLabel;
    const frame = JSON.stringify([counts, transitioning, fromLabel, toLabel]);
    if (frame !== lastFrame) {
      lastFrame = frame;
      onFrame?.({ counts, transitioning, fromLabel, toLabel });
    }
    reportSelection();
    schedule();
  }

  function hit(point, touch = false) {
    if (!point) return null;
    let nearest = null, distance = touch ? 784 : 625;
    for (const star of stars) {
      const gap = (star.x - point.x) ** 2 + (star.y - point.y) ** 2;
      if (gap < distance) {
        distance = gap;
        nearest = star;
      }
    }
    return nearest;
  }

  function select(id) {
    pinned = starIndex.get(id) ?? null;
    if (pinned) leaveVillage();
    hovered = null;
    reportSelection();
    schedule();
  }

  function position(event) {
    const rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  function cancelEntry() {
    clearTimeout(entryTimer);
    entryTimer = 0;
  }

  function groundTop(point) {
    return view.open > .03 ? village.skyline(point.x, view) : height * .84 - 5;
  }

  function checkGroundEntry() {
    if (canEnter && pointer && !gesture && !camera.inVillage && view.open < .22 && pointer.y > groundTop(pointer)) {
      if (!entryTimer) entryTimer = setTimeout(enterVillage, 250);
    } else cancelEntry();
  }

  function enterVillage() {
    cancelEntry();
    hovered = null;
    camera.enter();
    reportSelection();
    schedule();
  }

  function leaveVillage() {
    cancelEntry();
    canEnter = false;
    camera.leave();
    village.clearFocus();
    onGroundHover?.(null);
    schedule();
  }

  canvas.addEventListener("pointermove", (event) => {
    const point = position(event);
    if (gesture?.id === event.pointerId) {
      const dx = point.x - gesture.x, dy = point.y - gesture.y;
      if (gesture.sky && !gesture.dragging && dy > 24 && dy > Math.abs(dx)) {
        gesture.dragging = dragged = true;
        canvas.setPointerCapture(event.pointerId);
        enterVillage();
      } else if (!gesture.sky && !gesture.dragging && camera.maxPan > 0 && Math.abs(dx) > 8 && Math.abs(dx) > Math.abs(dy)) {
        gesture.dragging = true;
        dragged = true;
        canvas.setPointerCapture(event.pointerId);
      }
      if (gesture.dragging && !gesture.sky) camera.setPan(gesture.pan - dx / width);
    }
    pointer = event.pointerType === "touch" ? null : point;
    canEnter = Boolean(pointer);
    if (!camera.inVillage && pointer && view.open < .22) {
      const onGround = point.y > groundTop(point);
      hovered = onGround ? null : hit(point);
      reportSelection();
    }
    checkGroundEntry();
    schedule();
  }, options);
  canvas.addEventListener("pointerleave", () => {
    cancelEntry();
    pointer = hovered = null;
    onGroundHover?.(null);
    reportSelection();
    schedule();
  }, options);
  canvas.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    dragged = false;
    const point = position(event);
    const sky = !camera.inVillage;
    if (sky || point.y >= groundTop(point)) gesture = { id: event.pointerId, ...point, pan: camera.pan, dragging: false, sky };
  }, options);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    canvas.addEventListener(type, () => { gesture = null; schedule(); }, options);
  }
  canvas.addEventListener("click", (event) => {
    if (dragged) { dragged = false; return; }
    const point = position(event);
    if (camera.inVillage) {
      const entry = view.open > .5 ? village.hit(point) : null;
      if (entry?.object.kind === "tree") select(entry.thing.id);
      else if (!entry && point.y < groundTop(point)) {
        pinned = hit(point, event.pointerType === "touch");
        leaveVillage();
        reportSelection();
      }
      return;
    }
    if (point.y >= groundTop(point)) { enterVillage(); return; }
    const target = hit(point, event.pointerType === "touch");
    pinned = target;
    hovered = target;
    reportSelection();
    if (target) onActivate?.(target.task);
    schedule();
  }, options);
  canvas.addEventListener("wheel", event => {
    if (event.ctrlKey || camera.inVillage || event.deltaY <= 0) return;
    event.preventDefault();
    enterVillage();
  }, { ...options, passive: false });
  // 画布获得键盘焦点后，用回车切换视角，复用指针操作的相机流程。
  canvas.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.repeat) return;
    if (camera.inVillage) leaveVillage();
    else enterVillage();
  }, options);
  canvas.parentElement.addEventListener("keydown", (event) => {
    if (camera.inVillage && event.key === "Escape") leaveVillage();
  }, options);
  media.addEventListener("change", () => {
    for (const star of stars) star.change = null;
    village.finishChanges();
    schedule();
  }, options);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      cancelEntry();
      previousFrame = 0;
      pointer = hovered = over = gesture = null;
      canEnter = false;
      reportSelection();
    } else schedule();
  }, options);
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);

  function setActive(enabled) {
    active = Boolean(enabled);
    if (!active) {
      cancelEntry();
      pointer = hovered = over = null;
      gesture = null;
      leaveVillage();
      previousFrame = 0;
      cancelFrame(draw);
    } else {
      resize();
      schedule();
    }
  }

  return {
    setData(data) {
      fromLabel = data.fromLabel;
      toLabel = data.toLabel;
      progress = 0;
      const previous = starIndex;
      groups = constellationData(data.tasks);
      stars = groups.flatMap((group) => group.stars);
      starIndex = new Map(stars.map(star => [star.task.id, star]));
      if (data.animate) for (const star of stars) star.state = previous.get(star.task.id)?.state ?? "unknown";
      pinned = pinned ? starIndex.get(pinned.task.id) ?? null : null;
      hovered = expanded = null;
      fade = 0;
      layerDirty = true;
      stratum.fill(0);
      layout();
      updateResults(Boolean(data.animate), true);
    },
    setVillage(data) {
      compare = data?.compare ?? false;
      village.setData(data);
      onGroundItems?.(village.items());
      schedule();
    },
    setProgress(value) {
      const next = Math.min(1, Math.max(0, Number(value) || 0));
      if (next === progress) return;
      progress = next;
      updateResults(true);
      village.setProgress(next, performance.now(), !media.matches);
      onGroundItems?.(village.items());
    },
    focusGround(id) {
      if (!village.focus(id)) return;
      cancelEntry();
      hovered = null;
      schedule();
    },
    clearGroundFocus() { village.clearFocus(); schedule(); },
    setActive,
    select,
    highlight(id) { highlighted = id; schedule(); },
    destroy() {
      setActive(false);
      stopTheme();
      listeners.abort();
      observer.disconnect();
    },
  };
}

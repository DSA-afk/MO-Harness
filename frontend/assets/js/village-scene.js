import { chooseSide, diffMetric } from "./village-model.js";
import { layoutVillage } from "./village-layout.js";
import { createTerrain } from "./village-terrain.js";
import { painters, drawTree, drawPerson, drawFoundation, drawConstruction, painterBounds } from "./painters/index.js";
import { canvasAlpha, canvasTheme } from "./theme-tokens.js";

const fade = (value) => Math.min(1, Math.max(0, value));
const lanternKeeper = { id: "person", kind: "person", x: .58, depth: .71 };

export function createVillageScene(camera) {
  const terrain = createTerrain();
  let data = null, width = 0, height = 0, progress = 0;
  let objects = [], metrics = [], placed = [], focused = null, foreground = null, lastView = null;

  function setData(next) {
    data = next;
    progress = 0;
    placed = [];
    focused = null;
    metrics = [];
    if (!data) {
      objects = [];
      camera.setWorld(1);
      return;
    }
    const layout = layoutVillage(data.metrics.map(item => item.id), data.trees.map(item => item.id));
    camera.setWorld(layout.width);
    camera.setPan(0);
    objects = [
      ...data.metrics.map(track => ({ track, kind: "metric", slot: layout.metrics.get(track.id) })),
      ...data.trees.map(track => ({ track, kind: "tree", slot: layout.trees.get(track.id) })),
      { track: lanternKeeper, kind: "person", slot: lanternKeeper },
    ];
    setProgress(0, 0, false);
  }

  function setProgress(next, now, animate) {
    progress = next;
    for (const object of objects) {
      if (object.kind === "person") continue;
      const { track } = object;
      const side = chooseSide(track, progress);
      if (side === object.side) continue;
      const before = object.current, after = track[side];
      object.side = side;
      object.current = after;
      if (object.kind !== "metric") continue;
      // 只有真正跨过该物件的切换点才比较两侧。换数据源和单次运行直接显示现状。
      const change = before && data.comparable ? diffMetric(before, after) : "same";
      object.comparison = change === "same" && side === "b" ? track.change : change;
      object.from = before;
      object.to = after;
      object.transition = animate && change !== "same" ? { from: before, change, now } : null;
    }
    metrics = objects.filter(item => item.kind === "metric").map(item => item.current);
  }

  function resize(w, h, ratio) {
    width = w;
    height = h;
    terrain.resize(w, h, ratio);
    foreground = null;
  }

  function drawObject(ctx, object, thing, now, motion) {
    const time = motion ? now / 1000 : 0;
    if (object.kind === "tree") return drawTree(ctx, thing, null, time);
    if (object.kind === "person") return drawPerson(ctx, thing, null, time);

    const record = object.current;
    const paint = painters[thing.kind] ?? drawFoundation;
    const previous = object.transition;
    const duration = previous?.change === "build" ? 1020 : 800;
    const phase = previous && motion ? fade((now - previous.now) / duration) : 1;
    if (phase >= 1) object.transition = null;
    if (!record.measured) {
      drawFoundation(ctx, thing, null, time);
      if (previous?.from?.measured && phase < 1) {
        ctx.save();
        ctx.globalAlpha *= 1 - phase;
        paint(ctx, { ...thing, ...previous.from, ...object.projected, moss: phase }, previous.from.level ?? 1, time);
        ctx.restore();
      }
      return;
    }
    const level = record.level ?? 1;
    if (previous?.change === "build" && phase < 1) {
      if (phase < .32) drawFoundation(ctx, thing, null, time);
      const growth = fade((phase - .22) / .78);
      if (growth > 0) {
        ctx.save();
        ctx.globalAlpha *= fade(growth * 2.2);
        ctx.translate(thing.x, thing.y);
        ctx.scale(.83 + .17 * growth, Math.max(.04, 1 - (1 - growth) ** 2));
        ctx.translate(-thing.x, -thing.y);
        paint(ctx, thing, level, time);
        ctx.restore();
      }
      drawConstruction(ctx, thing, phase, time);
    } else if (previous?.from?.level && phase < 1) {
      const blend = phase * phase * (3 - 2 * phase);
      const from = { ...thing, ...previous.from, ...object.projected, moss: blend * .45 };
      ctx.save();
      ctx.globalAlpha *= 1 - blend;
      paint(ctx, from, previous.from.level, time);
      ctx.restore();
      ctx.save();
      ctx.globalAlpha *= blend;
      const rising = previous.change === "upgrade";
      ctx.translate(thing.x, thing.y);
      ctx.scale(1, rising ? .86 + blend * .14 : 1 + .04 * (1 - blend));
      ctx.translate(-thing.x, -thing.y);
      paint(ctx, { ...thing, moss: rising ? 0 : blend }, level, time);
      ctx.restore();
      if (rising) drawConstruction(ctx, { ...thing, effect: "upgrade" }, phase, time);
    } else {
      paint(ctx, { ...thing, moss: object.comparison === "decline" ? 1 : 0 }, level, time);
    }
  }

  function draw(ctx, view, now, motion) {
    placed = [];
    lastView = view;
    const layers = [[], [], [], []];
    for (const object of view.open > .012 ? objects : []) {
      const { slot, current, kind, track } = object;
      const projected = terrain.project(slot, view);
      if (projected.x < -130 || projected.x > width + 130) continue;
      object.projected = projected;
      const thing = { ...(current ?? {}), ...projected, id: track.id, kind: track.kind,
        status: current?.status ?? "unknown", phase: (slot.x * 9 + slot.depth) % (Math.PI * 2) };
      const bounds = painterBounds(thing, current?.measured ? current.level ?? 1 : null);
      layers[projected.layer].push({ object, thing, bounds });
    }
    ctx.save();
    // 没有记录也保留真实入口的地平线，只在贴地视角绘制已知地物。
    const alpha = Math.min(1, .64 + view.open * .70);
    for (const [layer, group] of layers.entries()) {
      ctx.globalAlpha = alpha;
      terrain.draw(ctx, layer, view);
      // 远丘后画山麓，山麓后画溪谷和近坡。同层也按脚点排序，后画的地物遮住远处地物。
      group.sort((a, b) => a.thing.y - b.thing.y);
      for (const entry of group) {
        const { object, thing } = entry;
        ctx.globalAlpha = alpha * (.76 + .24 * thing.depth);
        drawObject(ctx, object, thing, now, motion);
        placed.push(entry);
      }
    }
    if (!foreground) {
      foreground = ctx.createLinearGradient(0, height * .78, 0, height);
      foreground.addColorStop(0, canvasAlpha("shadow", 0));
      foreground.addColorStop(1, canvasAlpha("shadow", canvasTheme() === "dark" ? .46 : .22));
    }
    ctx.globalAlpha = alpha;
    ctx.fillStyle = foreground;
    ctx.fillRect(0, height * .78, width, height * .22);
    ctx.restore();
  }

  function highlight(ctx, entry, star) {
    if (!entry) return;
    const { thing, bounds, object } = entry;
    const x = thing.x, y = thing.y + bounds.top + 4;
    ctx.save();
    if (star && object.kind === "tree") {
      const line = ctx.createLinearGradient(x, y, star.x, star.y);
      line.addColorStop(0, canvasAlpha("lantern", .68));
      line.addColorStop(.6, canvasAlpha("lantern-glow", .36));
      line.addColorStop(1, canvasAlpha("lantern", .72));
      ctx.strokeStyle = line;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo((x + star.x) * .5 + 25, (y + star.y) * .48, star.x, star.y);
      ctx.stroke();
    }
    const spread = Math.max(10, (bounds.right - bounds.left) * .34);
    ctx.strokeStyle = canvasAlpha("lantern", .70);
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    ctx.moveTo(x - spread, thing.y + 6);
    ctx.quadraticCurveTo(x + spread * .09, thing.y + 13, x + spread, thing.y + 5);
    ctx.stroke();
    ctx.restore();
  }

  function hit(point) {
    if (!point) return null;
    return placed.findLast(({ thing, bounds }) => {
      const dx = point.x - thing.x, dy = point.y - thing.y;
      if (thing.layer < 3 && point.y >= terrain.skyline(point.x, lastView, thing.layer + 1)) return false;
      return dx >= bounds.left - 3 && dx <= bounds.right + 3 && dy >= bounds.top - 4 && dy <= bounds.bottom + 3;
    }) ?? null;
  }

  return {
    setData, setProgress,
    resize,
    updateTheme() { foreground = null; terrain.clearCache(); },
    draw, hit,
    items: () => metrics,
    finishChanges() { for (const object of objects) object.transition = null; },
    skyline: (x, view) => terrain.skyline(x, view),
    showHighlight(ctx, hovered, stars) {
      const entry = hovered ?? placed.find(item => item.thing.id === focused);
      highlight(ctx, entry, entry && stars.get(entry.thing.id));
    },
    focus(id) {
      const object = objects.find(entry => entry.track.id === id);
      if (!object) return false;
      focused = id;
      camera.enter();
      camera.center(object.slot.x);
      return true;
    },
    clearFocus() { focused = null; },
    hover(entry) {
      if (!entry) return null;
      const { thing, object, bounds } = entry;
      return { kind: object.kind, id: thing.id, x: thing.x, y: thing.y + bounds.top - 5,
        thing: object.kind === "metric" ? object.current : thing, metrics,
        from: object.from, to: object.to, change: object.comparison, direction: object.side };
    },
  };
}

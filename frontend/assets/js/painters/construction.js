import { ink, leaf, light, local } from "./brush.js";

// level 在施工笔触中表示 0～1 的进度，由对象差异动画提供。
export function drawConstruction(ctx, thing, progress) {
  local(ctx, thing, g => {
    const w = ["house", "bridge", "fence"].includes(thing.kind) ? 27 : 18;
    if (thing.effect === "upgrade") {
      g.globalAlpha *= Math.sin(Math.PI * progress) * .82;
      for (let i = 0; i < 7; i++) {
        const x = Math.sin(i * 7.19) * (w * .46 + progress * w);
        const y = -4 - Math.abs(Math.cos(i * 2.3)) * (16 + progress * 44);
        light(g, x, y, 5 + i % 3, "lantern-glow", .59);
        leaf(g, x, y, i % 2 ? 1.7 : 1.15, "lantern-highlight", x * .06);
      }
      return;
    }
    const height = 12 + progress * 39;
    g.save();
    g.globalAlpha *= Math.sin(Math.PI * progress) * .78;
    const wood = "wood-light";
    ink(g, p => {
      p.moveTo(-w, 2);
      p.quadraticCurveTo(-w + 1.7, -height * .52, -w + 3, -height);
      p.moveTo(w - 1, 1);
      p.quadraticCurveTo(w, -height * .47, w + 1, -height + 2.5);
      p.moveTo(-w, -1);
      p.lineTo(w - .5, -height + 2.5);
      p.moveTo(w - 1, 0);
      p.lineTo(-w + 3, -height);
    }, null, wood, 1.65);
    for (let i = 1; i <= 2; i++) {
      ink(g, p => {
        const y = -height * i / 2;
        p.moveTo(-w - 1, y);
        p.quadraticCurveTo(-.4, y - 1.5, w + 2, y + 1);
      }, null, "wood-pale", 1.4);
    }
    g.restore();
    g.save();
    g.globalAlpha *= (1 - progress) * .62;
    for (let i = 0; i < 7; i++) {
      const x = Math.sin(i * 7.19) * (w * .55 + progress * w);
      const y = -Math.abs(Math.cos(i * 2.3)) * (3 + progress * 18);
      leaf(g, x, y, 1.5 + i % 3 * .65, "wood-pale", i % 2);
    }
    g.restore();
  });
}

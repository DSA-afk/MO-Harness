import { ink, leaf, local, mossOn, pane, shade, tint } from "./brush.js";

export function bridge(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const w = 32 + level * 4;
    const rise = 10 + level * 4;
    const decay = thing.moss ?? 0;
    shade(g, w + 7, .35);
    for (let i = 0; i < 3; i++) {
      const drift = Math.sin(t * 1.4 + i) * 2.5;
      ink(g, p => {
        p.moveTo(-w * .45 + drift + 4 * i, 3 + i * 3);
        p.quadraticCurveTo(drift, 6 + i * 3, w * .48 + drift - 3 * i, 2 + i * 3);
      }, null, { token: "water-glint", opacity: .38 }, .75);
    }
    const deckY = x => -rise * (1 - (x / w) ** 2) - 3 * x / w;
    if (level < 3) {
      const planks = 9 + level * 3;
      for (let i = 0; i < planks; i++) {
        const x = -w + i * 2 * w / (planks - 1);
        const y = deckY(x);
        pane(g, x - 2.4, y - 1.9, 4, 4, i % 2 ? "wood" : "wood-light");
      }
    } else {
      // 石拱的洞口沿溪流敞开。厚度和砖缝跟着桥面一起抬高。
      const outline = p => {
        p.moveTo(-w, 2);
        p.quadraticCurveTo(-w * .14, -rise * 2.08, w, -4);
        p.lineTo(w - .7, 7);
        p.lineTo(w * .55, 9);
        p.quadraticCurveTo(w * .34, -rise * .7, 7, -rise * .65);
        p.quadraticCurveTo(-w * .48, -rise * .69, -w * .59, 7);
        p.lineTo(-w - 1, 9);
        p.closePath();
      };
      ink(g, outline, tint(g, [0, -rise], [0, 11], ["stone-light", "stone-shadow"]), "ink-muted", .8);
      g.save();
      g.beginPath();
      outline(g);
      g.clip();
      for (let j = 0; j < 4; j++) {
        const y = 4 - j * 5;
        ink(g, p => {
          p.moveTo(-w, y);
          p.quadraticCurveTo(-w * .13, y - rise * 1.8, w, y - 4);
          for (let i = 1; i < 9; i++) {
            const px = -w + 2 * w * (i + (j % 2) * .45) / 10;
            const yy = deckY(px) + y + rise * .15;
            p.moveTo(px, yy - 3);
            p.lineTo(px + 1.5, yy + 4);
          }
        }, null, { token: "ink-deep", opacity: .48 }, .85);
      }
      g.restore();
    }
    const rail = level === 1 ? 7 : 10 + level;
    const posts = 3 + level;
    ink(g, p => {
      p.moveTo(-w, -rail + 2);
      p.quadraticCurveTo(-w * .17, -rail - rise * 2, w, -rail - 4);
      p.moveTo(-w, 2);
      p.quadraticCurveTo(-w * .14, -rise * 2.03, w, -4);
      for (let i = 0; i < posts; i++) {
        const x = (i * 2 / (posts - 1) - 1) * w;
        const y = deckY(x);
        p.moveTo(x, y + 1);
        p.quadraticCurveTo(x - .6, y - rail * .48, x + .3, y - rail + .8);
      }
    }, null, level < 3 ? "wood-light" : "wood-pale", level === 1 ? 1.1 : 1.6);
    if (level === 4) {
      pane(g, -w + 2, -14, 4, 7, "lantern", "ink-muted");
      pane(g, w - 8, -20, 4, 7, "lantern", "ink-muted");
    }
    mossOn(g, -w + 7, 4, 10, decay);
  });
}

function steed(ctx, x, y, scale, phase, t, dark = false) {
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(scale, scale);
  const sway = t ? Math.sin(t * 1.4 + phase) * 1.15 : 0;
  shade(ctx, 28);
  const coat = tint(ctx, [2, -44], [3, -18], dark ? ["stone", "ink-deep"] : ["wood", "wood-shadow"]);
  ink(ctx, g => {
    g.moveTo(-15, -31);
    g.quadraticCurveTo(-5, -40, 10, -33);
    g.quadraticCurveTo(14, -40, 20, -49 + sway);
    g.quadraticCurveTo(22, -54 + sway, 29, -49 + sway);
    g.quadraticCurveTo(33, -47 + sway, 32, -43 + sway);
    g.quadraticCurveTo(28, -41 + sway, 23, -44 + sway);
    g.quadraticCurveTo(22, -37, 17, -31);
    g.quadraticCurveTo(18, -25, 9, -23);
    g.quadraticCurveTo(-2, -16, -15, -24);
    g.quadraticCurveTo(-19, -25, -15, -31);
    g.closePath();
  }, coat, "ink-muted", .9);
  for (const [x0, bend, color] of [[-12, -2.3, "wood-shadow"], [-8, .8, "ink"], [8, 1.9, "wood"], [12, -.3, "wood-shadow"]]) {
    ink(ctx, g => {
      g.moveTo(x0, -25);
      g.quadraticCurveTo(x0 + bend, -11, x0 + bend * 1.3 + sway * .25, -1);
    }, null, color, 2.5);
  }
  ink(ctx, g => {
    g.moveTo(-14, -30);
    g.quadraticCurveTo(-23, -31, -24 + sway, -19);
    g.moveTo(13, -33);
    g.quadraticCurveTo(15, -44, 20, -48 + sway);
    g.lineTo(21, -56 + sway);
    g.moveTo(23, -50 + sway);
    g.lineTo(26, -56 + sway);
  }, null, "ink-deep", 2.2);
  leaf(ctx, 27, -47 + sway, 1.1, "skin");
  ctx.restore();
}

function wagon(ctx, x, heavy, t) {
  const y = -1;
  ink(ctx, g => {
    g.moveTo(x - 21, y - 13);
    g.quadraticCurveTo(x - 18, y - 4, x - 16, y - 3);
    g.lineTo(x + 13, y - 4);
    g.quadraticCurveTo(x + 16, y - 7, x + 18, y - 14);
    g.quadraticCurveTo(x - 3, y - 19, x - 21, y - 13);
  }, "wood", "wood-pale", 1);
  if (heavy) for (let i = 0; i < 3; i++) {
    pane(ctx, x - 13 + i * 8, y - 19, 8, 8, i % 2 ? "clay" : "wood-light", "ink-deep");
  }
  for (const wheel of [x - 10, x + 9]) {
    ink(ctx, g => {
      g.moveTo(wheel - 5.5, y - 4);
      g.quadraticCurveTo(wheel - 5, y - 10, wheel + .5, y - 9);
      g.quadraticCurveTo(wheel + 6, y - 9, wheel + 5.9, y - 3.6);
      g.quadraticCurveTo(wheel + 4.9, y + 1.3, wheel, y + 1.3);
      g.quadraticCurveTo(wheel - 5, y + 1, wheel - 5.5, y - 4);
    }, "ink-deep", "ink-muted", 1.2);
    ink(ctx, g => {
      g.moveTo(wheel - 4.5, y - 4.2);
      g.quadraticCurveTo(wheel, y - 4, wheel + 5, y - 3.1);
      g.moveTo(wheel + Math.sin(t * .7), y - 8);
      g.lineTo(wheel + .3, y);
    }, null, "wood-light", .8);
  }
  ink(ctx, g => {
    g.moveTo(x + 15, y - 13);
    g.quadraticCurveTo(x + 24, y - 14, x + 33, y - 21);
  }, null, "wood-light", 1.3);
}

export function horse(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const phase = thing.phase ?? 0;
    if (level === 4) {
      steed(g, -25, -7, .68, phase + 1, t, true);
      steed(g, 21, -8, .69, phase + 2, t, true);
    }
    if (level === 2 || level === 3) wagon(g, -27, level === 3, t);
    steed(g, level === 2 || level === 3 ? 12 : 0, 0, 1, phase, t);
    mossOn(g, -15, 1, 12, thing.moss ?? 0);
  });
}

export function fence(ctx, thing, level) {
  local(ctx, thing, g => {
    const posts = 3 + level;
    const width = 26 + 3.5 * level;
    const yAt = x => -.09 * x + Math.sin(x * .07) * 2.2;
    const decay = thing.moss ?? 0;
    shade(g, width + 9);
    if (level >= 3) {
      const wall = level === 4 ? 24 : 8;
      ink(g, p => {
        p.moveTo(-width - 3, yAt(-width));
        p.lineTo(-width - 2, yAt(-width) - wall);
        p.quadraticCurveTo(-7, -wall - 1, width + 1, yAt(width) - wall);
        p.lineTo(width + 2, yAt(width));
        p.quadraticCurveTo(-2, -1, -width - 3, yAt(-width));
        p.closePath();
      }, tint(g, [0, -wall], [0, 6], ["stone", "stone-shadow"]), "ink-fine", .9);
      for (let row = 0; row < (level === 4 ? 3 : 1); row++) {
        for (let i = 0; i < 9; i++) {
          const x = (i - 4) * width / 4.75;
          const y = yAt(x) - 6.5 - row * 7 + Math.sin(i * 1.5) * .65;
          pane(g, x - 3.2, y, 6.9, 4.1, i % 3 ? "stone-shadow" : "stone-light", "ink");
        }
      }
    }
    for (let i = 0; i < posts; i++) {
      const x = (i * 2 / (posts - 1) - 1) * width;
      const y = yAt(x);
      const h = 17 + level * 2 + Math.sin(i * 2.6) * 2.5;
      if (level === 4 && i % 3 !== 0) continue;
      ink(g, p => {
        p.moveTo(x, y - (level === 4 ? 15 : 0));
        p.quadraticCurveTo(x + .4, y - h * .7, x - .7, y - h);
      }, null, i % 2 ? "ink" : "wood", level === 1 ? 2.5 : 3.2);
    }
    if (level < 4) for (let i = 0; i < Math.min(2, level); i++) {
      const y = -9 - i * 7;
      ink(g, p => {
        p.moveTo(-width, y + yAt(-width));
        p.quadraticCurveTo(width * .18, y + i - .5, width, y + yAt(width));
      }, null, i ? "wood-light" : "wood-shadow", 2.1);
    }
    // 补丁数等于已知重试数。更多补丁用网格挤进同一跨栏的占地。
    const retries = Number.isSafeInteger(thing.retriesCount) && thing.retriesCount > 0 ? thing.retriesCount : 0;
    const cols = Math.max(1, Math.ceil(Math.sqrt(retries * 2.5)));
    const steps = Math.max(1, Math.ceil(retries / cols));
    const w = Math.min(9, width * 1.65 / cols);
    const h = Math.min(5, 11 / steps);
    for (let i = 0; i < retries; i++) {
      const x = (i % cols - (Math.min(cols, retries) - 1) * .5) * w;
      const y = yAt(x) - 16 + Math.floor(i / cols) * h;
      pane(g, x - w * .43, y - h * .45, w * .84, h * .82, i % 2 ? "clay" : "clay-light");
    }
    mossOn(g, -width * .57, -4, 17, decay);
  });
}

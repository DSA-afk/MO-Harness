import { ink, leaf, light, local, mossOn, pane, shade, tint } from "./brush.js";

function windowLight(ctx, x, y, w, h, decay = 0) {
  light(ctx, x + w * .47, y + h * .5, Math.max(w, h) * 2.1, "lantern-glow", .34 * (1 - decay));
  pane(ctx, x, y, w, h, decay > .55 ? "cloak-shadow" : "lantern", "ink-deep");
  ink(ctx, g => {
    g.moveTo(x + w * .5, y);
    g.lineTo(x + w * .49, y + h);
    g.moveTo(x, y + h * .51);
    g.lineTo(x + w, y + h * .53);
  }, null, "ink", .75);
}

export function house(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const w = 24 + level * 3;
    const floors = level > 1 ? 2 : 1;
    const wall = 14 + floors * 15 + (level - 1) * 2;
    const roof = wall + 20 + level * 2;
    const decay = thing.moss ?? 0;
    shade(g, w + 22);
    ink(g, p => {
      p.moveTo(-w + 2, -1);
      p.quadraticCurveTo(-w - 1, -wall * .59, -w + .4, -wall);
      p.lineTo(w - 7, -wall + 1);
      p.quadraticCurveTo(w - 4, -wall * .55, w - 4, -2);
      p.quadraticCurveTo(0, 2, -w + 2, -1);
      p.closePath();
    }, tint(g, [-w, -wall], [w, 0], ["wood-light", "wood-shadow"]), "ink-deep", .9);
    ink(g, p => {
      p.moveTo(w - 6, -wall + 2);
      p.quadraticCurveTo(w + 4, -wall - .5, w + 12, -wall + 7);
      p.lineTo(w + 11, -8);
      p.quadraticCurveTo(w + 2, -3, w - 4, -1);
      p.closePath();
    }, "stone-shadow");
    if (level < 4) {
      ink(g, p => {
        p.moveTo(w * .49, -wall - 8);
        p.lineTo(w * .47, -roof + 2);
        p.lineTo(w * .76, -roof + .5);
        p.lineTo(w * .76, -wall - 6);
      }, "stone", "ink-fine", .75);
    }
    ink(g, p => {
      p.moveTo(-w - 7, -wall + 3);
      p.quadraticCurveTo(-w * .54, -wall - 12, -6, -roof);
      p.quadraticCurveTo(4, -roof + 2, 10, -roof + 3);
      p.quadraticCurveTo(w * .64, -wall - 14, w + 18, -wall + 8);
      p.quadraticCurveTo(w + 4, -wall + 9, w - 6, -wall + 4);
      p.quadraticCurveTo(0, -wall + .3, -w - 7, -wall + 3);
    }, tint(g, [0, -roof], [0, -wall + 7], ["roof", "roof-shadow"]), "roof-edge", .95);
    for (let i = 0; i < 4; i++) {
      ink(g, p => {
        const y = -wall + 1 + i * 4;
        p.moveTo(-w + 4, y);
        p.quadraticCurveTo(-w * .45, y + 1.5, -w * .25, y - .4);
        p.moveTo(w * .44, y);
        p.quadraticCurveTo(w * .66, y - 1, w - 8, y + .5);
      }, null, { token: "ink-deep", opacity: .36 }, .85);
    }
    pane(g, -6, -17, 11, 17, "ink-deep", "ink-muted");
    for (let floor = 0; floor < floors; floor++) {
      for (const side of [-1, 1]) windowLight(g, side * w * .48 - 4, -20 - floor * 17, 8, 9, decay);
    }
    if (level >= 3) {
      for (let i = 0; i < 6; i++) {
        const x = (i < 3 ? -1 : 1) * (12 + i % 3 * 6);
        leaf(g, x, -3 + Math.sin(i * 4), 5 + i % 3, i % 2 ? "leaf" : "leaf-shadow", i % 3 - 1);
      }
      pane(g, -8, -2, 16, 2, "wood-pale");
    }
    if (level === 4) {
      const x = w - 2;
      const y = roof + 14;
      ink(g, p => {
        p.moveTo(x - 8, -12);
        p.quadraticCurveTo(x - 8, -y * .66, x - 6, -y);
        p.lineTo(x + 7, -y + 1);
        p.quadraticCurveTo(x + 8, -y * .61, x + 10, -8);
        p.closePath();
      }, tint(g, [x - 7, -y], [x + 11, -y], ["wood", "stone-shadow"]), "ink", .8);
      ink(g, p => {
        p.moveTo(x - 10, -y + 2);
        p.quadraticCurveTo(x - 3, -y - 10, x, -y - 16);
        p.quadraticCurveTo(x + 6, -y - 12, x + 11, -y + 3);
        p.closePath();
      }, "clay-shadow", "ink-fine", .8);
      windowLight(g, x - 2, -y + 8, 6, 11, decay);
      ink(g, p => {
        p.moveTo(x, -y - 17);
        p.lineTo(x + .1, -y - 28);
        p.quadraticCurveTo(x + 7, -y - 30 + Math.sin(t * 1.4), x + 13, -y - 24);
        p.quadraticCurveTo(x + 6, -y - 23, x + .3, -y - 24);
      }, "clay", "clay-light", .75);
    }
    mossOn(g, -13, -1, 23, decay);
  });
}

function windmill(ctx, x, y, h, blades, t, decay) {
  ctx.save();
  ctx.translate(x, y);
  const hub = -h;
  shade(ctx, 27);
  ink(ctx, g => {
    g.moveTo(-14, 0);
    g.quadraticCurveTo(-11, hub * .53, -8, hub - 2);
    g.lineTo(8, hub - 2);
    g.quadraticCurveTo(9, hub * .48, 14, 0);
    g.closePath();
  }, tint(ctx, [-15, 0], [14, 0], ["stone", "roof-shadow"]), "ink-muted", .7);
  ink(ctx, g => {
    g.moveTo(-12, hub + 2);
    g.quadraticCurveTo(-5, hub - 16, 0, hub - 19);
    g.quadraticCurveTo(7, hub - 15, 12, hub + 1);
    g.closePath();
  }, "roof-shadow", "roof-edge", .9);
  pane(ctx, -4, -12, 8, 12, "ink-deep");
  windowLight(ctx, -3, -24, 6, 7, decay);
  for (let i = 0; i < blades; i++) {
    ctx.save();
    ctx.translate(0, hub);
    ctx.rotate(.32 + i * Math.PI * 2 / blades + t * .38);
    const long = 22 + h * .27;
    ink(ctx, g => {
      g.moveTo(8, 0);
      g.quadraticCurveTo(long * .55, -3, long, -3.5);
      g.quadraticCurveTo(long - 2, 2.3, long - 6, 7.5);
      g.quadraticCurveTo(long * .61, 5.5, 10, 4.7);
      g.closePath();
    }, i % 2 ? "stone" : "wood-light", "ink", .7);
    ink(ctx, g => {
      g.moveTo(0, 0);
      g.quadraticCurveTo(long * .48, -.7, long, -3.5);
      for (let j = 13; j < long - 4; j += 5) {
        g.moveTo(j, -1.6);
        g.lineTo(j - 1.5, 5.4);
      }
    }, null, "wood-pale", .9);
    ctx.restore();
  }
  leaf(ctx, 0, hub, 3.8, "lantern", 1);
  mossOn(ctx, -7, 0, 11, decay);
  ctx.restore();
}

export function mill(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const decay = thing.moss ?? 0;
    if (level === 4) windmill(g, 25, -8, 46, 4, t + .45, decay);
    windmill(g, level === 4 ? -17 : 0, 0, 39 + level * 8, level >= 3 ? 5 : 4, t, decay);
  });
}

export function water(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const w = 14 + level * 2;
    const h = level >= 4 ? 44 : 17 + level * 3;
    const lift = level === 4 ? 16 : 0;
    const decay = thing.moss ?? 0;
    shade(g, 30);
    if (lift) ink(g, p => {
      p.moveTo(-w - 1, 0);
      p.quadraticCurveTo(-w * .77, -8, -w * .69, -lift - 7);
      p.moveTo(w + 2, 0);
      p.quadraticCurveTo(w * .79, -8, w * .67, -lift - 7);
      p.moveTo(-w * .75, -3);
      p.quadraticCurveTo(0, -15, w * .73, -lift);
    }, null, "stone", 2.8);
    const y = -h - lift;
    const front = level < 2 ? ["wood", "wood-shadow"] : ["water", "water-shadow"];
    ink(g, p => {
      p.moveTo(-w, y);
      p.quadraticCurveTo(-w - 3, y + h * .55, -w + 4, -lift + 1);
      p.quadraticCurveTo(1, -lift + 8, w - 3, -lift);
      p.quadraticCurveTo(w + 3, y + h * .51, w, y);
      p.quadraticCurveTo(0, y + 5, -w, y);
      p.closePath();
    }, tint(g, [-w, y], [w, -lift], front), "water-shadow", .9);
    ink(g, p => {
      p.moveTo(-w - .5, y);
      p.quadraticCurveTo(-1, y - 9.6, w + 1, y);
      p.quadraticCurveTo(w * .25, y + 10.5, -w - .5, y);
      p.closePath();
    }, "water-shadow", "water-ink", 1.3);
    ink(g, p => {
      p.moveTo(-w * .8, y + 1);
      p.quadraticCurveTo(0, y + 3 + Math.sin(t * 1.4), w * .75, y + .5);
    }, null, "water-glint", 1);
    for (let i = 1; i <= 2; i++) {
      const band = y + h * i / 3;
      ink(g, p => {
        p.moveTo(-w, band);
        p.quadraticCurveTo(1, band + 7.1, w - .3, band + .5);
      }, null, level < 2 ? "wood-pale" : "water-ink", 1.3);
    }
    if (level >= 3) {
      const lx = w - 6;
      const top = y - level * 3;
      ink(g, p => {
        p.moveTo(lx, 0);
        p.quadraticCurveTo(lx + .5, top * .6, lx, top);
        p.moveTo(lx + 7, 0);
        p.quadraticCurveTo(lx + 8, top * .51, lx + 7, top + 1);
        for (let rung = -7; rung > top; rung -= 5) {
          p.moveTo(lx, rung);
          p.lineTo(lx + 7, rung + .6);
        }
      }, null, "wood-light", 1.15);
    }
    if (level === 3) {
      ink(g, p => {
        p.moveTo(-w + 2, y + 2);
        p.lineTo(-w + 4, y - 16);
        p.moveTo(w - 1, y + 2);
        p.lineTo(w - 2, y - 15);
      }, null, "wood", 2);
      ink(g, p => {
        p.moveTo(-w - 3, y - 15);
        p.quadraticCurveTo(-7, y - 26, 1, y - 26);
        p.quadraticCurveTo(10, y - 23, w + 4, y - 13);
        p.quadraticCurveTo(0, y - 16, -w - 3, y - 15);
      }, "roof", "roof-edge", 1);
    } else if (level === 4) {
      windowLight(g, -5, y + 13, 7, 15, decay);
    }
    mossOn(g, -5, -2, 24, decay);
  });
}

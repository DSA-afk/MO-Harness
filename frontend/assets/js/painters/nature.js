import { ink, leaf, light, local, pane, shade, tint } from "./brush.js";

// 未测量指标只留下低矮石基。材质与低轮廓区分地基和已测量建筑。
export function drawFoundation(ctx, thing) {
  local(ctx, thing, g => {
    const w = ["house", "bridge", "fence", "bank", "library"].includes(thing.kind) ? 28 : 18;
    const round = thing.kind === "water" || thing.kind === "lighthouse";
    shade(g, w + 7, .25);
    ink(g, p => {
      p.moveTo(-w, -5);
      p.quadraticCurveTo(-w * .84, -11, -w * .51, round ? -15 : -12);
      p.quadraticCurveTo(w * .25, round ? -17 : -15, w * .68, -14);
      p.quadraticCurveTo(w * .81, -12, w, -5);
      p.quadraticCurveTo(w * .59, .7, -w * .1, 1.2);
      p.quadraticCurveTo(-w * .83, 1.1, -w, -5);
      p.closePath();
    }, tint(g, [-w, -15], [w, 0], ["stone", "stone-shadow", "cloak-shadow"]), "ink-muted", .95);
    ink(g, p => {
      p.moveTo(-w * .91, -6);
      p.quadraticCurveTo(-w * .09, -2.5, w * .91, -7);
      p.moveTo(-w * .57, -8);
      p.quadraticCurveTo(-w * .55, -3, -w * .47, -.7);
      p.moveTo(w * .16, -6);
      p.quadraticCurveTo(w * .13, -3, w * .23, .3);
      p.moveTo(w * .62, -8);
      p.quadraticCurveTo(w * .58, -3, w * .65, -2);
    }, null, "ink-deep", .95);
  });
}

const crowns = [
  [-15, 2, 15, "leaf-shadow"], [14, 1, 14, "leaf-shadow"], [0, -7, 20, "leaf"],
  [-9, -13, 12, "leaf"], [8, -14, 12, "leaf-light"], [16, -3, 7, "leaf-light"],
];

// 枝叶、折枝、低垂枝条和短小幼苗分别对应四种任务状态。
export function drawTree(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const phase = thing.phase ?? 0;
    const state = thing.status;
    const sway = t ? Math.sin(t * 1.06 + phase) * 1.8 : 0;
    shade(g, 21);
    if (state === "unknown" || state === "running" || !state) {
      ink(g, p => {
        p.moveTo(-5, .1);
        p.quadraticCurveTo(-1.5, -.8, 0, 0);
        p.quadraticCurveTo(3, -.9, 6, .2);
        p.moveTo(0, 0);
        p.quadraticCurveTo(-1.5, -5.4, 1, -14);
      }, null, "leaf-shadow", 1.45);
      ink(g, p => {
        p.moveTo(0, -7);
        p.quadraticCurveTo(-6.6, -7.9, -8, -14.2);
        p.quadraticCurveTo(-1.2, -13.1, 0, -7);
        p.moveTo(1, -10.1);
        p.quadraticCurveTo(1.8, -16, 8, -17.1);
        p.quadraticCurveTo(7.3, -11.1, 1, -10.1);
      }, "leaf", "leaf-light", .75);
      return;
    }
    // 地物投影仍控制远近，树自身的高度、树冠与枝条粗细表现已知任务状态。
    const h = state === "passed" ? 55 : state === "completed" ? 39 : state === "failed" ? 25 : 22;
    const color = state === "passed" || state === "completed" ? "wood-shadow" : state === "failed" ? "clay-shadow" : "water-shadow";
    ink(g, p => {
      p.moveTo(-1, 1);
      p.quadraticCurveTo(-3 + sway * .4, -h * .47, sway, -h);
      p.moveTo(sway * .4, -h * .48);
      p.quadraticCurveTo(-5 + sway, -h * .66, -12 + sway, -h * .7);
      p.moveTo(0, -2);
      p.quadraticCurveTo(-3, 1, -7, 1.5);
      p.moveTo(0, -3);
      p.quadraticCurveTo(4, .4, 7, 1.1);
    }, null, color, state === "passed" ? 3.8 : state === "failed" ? 1.7 : 1.85);
    if (state === "passed") {
      light(g, sway, -h, 31, "leaf-pale", .15);
      crowns.forEach(([x, y, size, color], i) => leaf(g, x + sway, y - h, size, color, i % 3 - 1));
      for (let i = 0; i < 4; i++) {
        const a = phase + i * 1.6;
        leaf(g, sway + Math.cos(a) * 13, -h - 8 + Math.sin(a) * 11, 1.65, "leaf-pale", .6);
      }
      if (t) for (let i = 0; i < 2; i++) {
        leaf(g, sway + Math.sin(t * .73 + i * 3 + phase) * 22, -h - 2 + Math.cos(t * .5 + phase * 2 + i * 4) * 16,
          .92, "leaf-pale");
      }
    } else if (state === "completed") {
      // 已有答卷的树再长一截，保留与已评分通过的树冠区别。
      leaf(g, sway - 6, -h - 1, 7, "clay-light", -1);
      leaf(g, sway + 7, -h - 9, 8, "clay", 2);
      leaf(g, sway + 1, -h + 2, 10, "wood-light");
    } else if (state === "failed") {
      light(g, 0, -4, 13, "star-failed", .32);
      ink(g, p => {
        p.moveTo(sway, -h);
        p.quadraticCurveTo(sway + 2.6, -h - 2.9, sway + 6, -h - 2);
        p.moveTo(sway * .65, -h * .63);
        p.quadraticCurveTo(5, -h * .65, 8, -h * .84);
        p.moveTo(-10 + sway, -h * .73);
        p.lineTo(-13 + sway, -h * .86);
      }, null, "clay", 1.12);
      const u = t ? (t * .74 + phase * .16) % 1 : .4;
      leaf(g, Math.sin(phase + u * 7) * 6, -4 - u * 16, 2 - u * 1.1, "clay-light");
    } else {
      light(g, sway, -h - 5, 16, state === "review" ? "star-review" : "water-glint", .16);
      ink(g, p => {
        [[-8, -27], [-2, -35], [8, -26]].forEach(([x, y], i) => {
          p.moveTo(sway, -h + (i % 2) * 4);
          p.quadraticCurveTo(x * .52 + sway, y + 8, x + sway, y);
          p.moveTo(x + sway, y);
          p.quadraticCurveTo(x + 3 + sway, y + 1, x + 2 + sway, y + 5);
        });
      }, null, "water-ink", 1.25);
    }
  });
}

export function drawPerson(ctx, thing, level, t) {
  local(ctx, thing, g => {
    const sway = t ? Math.sin(t * 1.45) * 1.2 : 0;
    shade(g, 23, .65);
    g.save();
    g.translate(19, 2);
    g.scale(1, .25);
    light(g, 0, 0, 45, "lantern-glow", .36);
    g.restore();
    light(g, 19, -23 + sway, 38, "lantern-glow", .38);
    ink(g, p => {
      p.moveTo(-6, -43 + sway);
      p.quadraticCurveTo(-14, -35 + sway, -12, -26);
      p.quadraticCurveTo(-17, -10, -12, 0);
      p.quadraticCurveTo(0, 2, 11, 0);
      p.quadraticCurveTo(16, -24, 7, -43 + sway);
      p.closePath();
    }, tint(g, [-14, 0], [15, -7], ["cloak-shadow", "cloak", "cloak-light"]), "ink-deep", .85);
    ink(g, p => {
      p.moveTo(6, -39 + sway);
      p.quadraticCurveTo(15, -33, 18, -28 + sway);
    }, null, "cloak-light", 3.7);
    leaf(g, 0, -50 + sway, 7.4, "skin", .3);
    ink(g, p => {
      p.moveTo(-7, -52 + sway);
      p.quadraticCurveTo(-4, -60 + sway, 4, -56 + sway);
      p.quadraticCurveTo(7, -54 + sway, 7, -50 + sway);
    }, "cloak", "ink-muted", .7);
    ink(g, p => {
      p.moveTo(-7, -43 + sway);
      p.quadraticCurveTo(0, -39 + sway, 8, -43 + sway);
      p.quadraticCurveTo(10, -41 + sway, 10, -39 + sway);
    }, null, "clay-light", 2.45);
    pane(g, 15, -27 + sway, 7, 9, "lantern", "ink-muted");
    ink(g, p => {
      p.moveTo(15, -27 + sway);
      p.quadraticCurveTo(16, -31 + sway, 19, -31 + sway);
      p.quadraticCurveTo(21, -30 + sway, 22, -27 + sway);
      p.moveTo(18.5, -27 + sway);
      p.lineTo(18.5, -18 + sway);
    }, null, "ink-muted", .85);
  });
}

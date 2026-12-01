const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

export function createCamera() {
  let width = 1, height = 1, aim = 0, aimX = 0, aimY = 0;
  let openness = 0, lookX = 0, lookY = 0, pan = 0, limit = 0;

  return {
    resize(w, h) { width = w; height = h; },
    setWorld(worldWidth) {
      limit = Math.max(0, worldWidth - 1);
      pan = clamp(pan, 0, limit);
    },
    enter() { aim = 1; },
    leave() { aim = 0; },
    get inVillage() { return aim === 1; },
    get openness() { return openness; },
    get pan() { return pan; },
    get maxPan() { return limit; },
    setPan(value) { pan = clamp(value, 0, limit); },
    center(worldX) { pan = clamp(worldX - .5, 0, limit); },
    look(point) {
      aimX = point ? (.5 - point.x / width) * Math.min(width * .075, 43) : 0;
      aimY = point ? (.5 - point.y / height) * 16 : 0;
    },
    // 视角开合使用缓动，贴地拖动仍按指针直接移动。减少动画时立即落到目标视图。
    step(elapsed, motion) {
      openness += (aim - openness) * (motion ? 1 - Math.exp(-elapsed / 122) : 1);
      if (Math.abs(aim - openness) < .006) openness = aim;
      const easing = motion ? 1 - Math.exp(-elapsed / 140) : 1;
      lookX += ((motion ? aimX * openness : 0) - lookX) * easing;
      lookY += ((motion ? aimY * openness : 0) - lookY) * easing;
      return {
        open: openness,
        skyX: (width * .055 - lookX * .18) * openness,
        skyY: (height * .014 - lookY * .18) * openness,
        skyScaleX: 1 - .11 * openness,
        skyScaleY: 1 - .39 * openness,
        top: height * (.84 - .435 * openness),
        lookX,
        lookY,
        pan,
      };
    },
  };
}

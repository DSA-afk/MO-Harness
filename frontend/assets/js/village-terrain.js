import { canvasAlpha, canvasColor } from "./theme-tokens.js";

const slopes = [
  { y: .095, relief: .105, edge: .40 },
  { y: .285, relief: .107, edge: .35 },
  { y: .515, relief: .105, edge: .32 },
  { y: .735, relief: .092, edge: .29 },
];
const ink = (n) => {
  const x = Math.sin(n * 127.1 + 7.17) * 43758.5453;
  return x - Math.floor(x);
};
const mix = (a, b, t) => a + (b - a) * t;

function noise(x) {
  const i = Math.floor(x), d = x - i;
  return mix(ink(i), ink(i + 1), d * d * (3 - 2 * d));
}

function ridgeY(layer, x) {
  if (layer === slopes.length) return 1.045;
  const slope = slopes[layer];
  return slope.y + slope.relief * (Math.sin(x * 9.1 + layer * 2.1) * .31 + noise(x * 7.3 + layer * 13) - .43);
}

function groundY(x, depth) {
  const layer = Math.min(3, Math.floor(depth * 4));
  return mix(ridgeY(layer, x), ridgeY(layer + 1, x), .11 + .84 * (depth * 4 - layer));
}

function contour(ctx, tile, width, height, layer, fill) {
  const amount = Math.ceil(width / 7);
  let previous = ridgeY(layer, tile) * height;
  ctx.beginPath();
  ctx.moveTo(0, previous);
  for (let i = 1; i <= amount; i++) {
    const x = i * width / amount;
    const y = ridgeY(layer, tile + x / width) * height;
    ctx.quadraticCurveTo(x - width / amount * .5, previous, x, y);
    previous = y;
  }
  if (fill) {
    ctx.lineTo(width, height);
    ctx.lineTo(0, height);
    ctx.closePath();
  }
}

function ribbon(ctx, tile, width, height, layer, river) {
  const points = Array.from({ length: 41 }, (_, i) => {
    const d = i / 40;
    const x = river ? .43 + .20 * Math.sin(d * 4.8 + 1.1) + .055 * Math.sin(d * 10)
      : .39 + .20 * d + .083 * Math.sin(d * 8 - 1);
    return [x * width, groundY(tile + x, d) * height, width * (river ? .0018 + .031 * d ** 2 : .001 + .017 * d ** 2)];
  });
  ctx.save();
  contour(ctx, tile, width, height, layer, true);
  if (layer < 3) contourBelow(ctx, tile, width, height, layer + 1);
  ctx.clip("evenodd");
  ctx.beginPath();
  for (const [i, [x, y, w]] of points.entries()) {
    if (i === 0) ctx.moveTo(x - w, y);
    else ctx.lineTo(x - w, y);
  }
  for (let i = points.length - 1; i >= 0; i--) {
    const [x, y, w] = points[i];
    ctx.lineTo(x + w, y);
  }
  ctx.closePath();
  ctx.fillStyle = river ? canvasAlpha("river", .23) : canvasAlpha("path", .20);
  ctx.fill();
  ctx.strokeStyle = river ? canvasAlpha("water-glint", .25) : canvasAlpha("path-edge", .18);
  ctx.lineWidth = .8;
  ctx.stroke();
  ctx.restore();
}

function contourBelow(ctx, tile, width, height, layer) {
  ctx.moveTo(0, ridgeY(layer, tile) * height);
  const amount = Math.ceil(width / 7);
  for (let i = 1; i <= amount; i++) ctx.lineTo(i * width / amount, ridgeY(layer, tile + i / amount) * height);
  ctx.lineTo(width, height);
  ctx.lineTo(0, height);
  ctx.closePath();
}

function texture(ctx, tile, width, height, layer) {
  const unit = Math.min(1.22, Math.max(.53, width / 960));
  for (let i = 0; i < 86; i++) {
    const seed = tile * 1379 + layer * 341 + i * 3;
    const u = ink(seed), depth = (layer + .11 + .78 * ink(seed + 1)) / 4, weight = ink(seed + 2);
    const x = u * width, y = groundY(tile + u, depth) * height;
    const k = unit * (.43 + depth * 1.34) * (.65 + weight * .65);
    ctx.lineWidth = Math.max(.55, .65 * k);
    ctx.strokeStyle = weight > .47 ? canvasAlpha("grass", .23) : canvasAlpha("shadow", .36);
    ctx.beginPath();
    ctx.moveTo(x - 4 * k, y + .7 * k);
    ctx.quadraticCurveTo(x, y - 1.7 * k, x + 5 * k, y);
    if (weight > .83 && layer > 1) {
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(x + .5 * k, y - 4 * k, x - 2 * k, y - 7 * k);
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(x + 3 * k, y - 4 * k, x + 5 * k, y - 5 * k);
    }
    ctx.stroke();
  }
}

export function createTerrain() {
  let width = 1, height = 1, rasterHeight = 1, density = 1;
  const tiles = new Map();

  function bitmap(layer, tile) {
    const key = `${layer}:${tile}`;
    if (tiles.has(key)) {
      const cached = tiles.get(key);
      tiles.delete(key);
      tiles.set(key, cached);
      return cached;
    }
    // 每个地层只缓存当前及相邻视口，拖到新区段时再生成，避免画布宽度随世界无限增长。
    if (tiles.size >= 16) tiles.delete(tiles.keys().next().value);
    const surface = document.createElement("canvas");
    surface.width = Math.ceil(width * density);
    surface.height = Math.ceil(rasterHeight * density);
    const ctx = surface.getContext("2d");
    ctx.scale(surface.width / width, surface.height / rasterHeight);
    const { y, edge } = slopes[layer];
    const token = `ground-${layer + 1}`;
    const gradient = ctx.createLinearGradient(0, (y - .1) * rasterHeight, 0, (y + .51) * rasterHeight);
    gradient.addColorStop(0, canvasColor(token));
    gradient.addColorStop(1, canvasColor(`${token}-base`));
    contour(ctx, tile, width, rasterHeight, layer, true);
    ctx.fillStyle = gradient;
    ctx.fill();
    ribbon(ctx, tile, width, rasterHeight, layer, true);
    ribbon(ctx, tile, width, rasterHeight, layer, false);
    texture(ctx, tile, width, rasterHeight, layer);
    contour(ctx, tile, width, rasterHeight, layer, false);
    ctx.strokeStyle = canvasAlpha(`${token}-edge`, edge);
    ctx.lineWidth = 1.05;
    ctx.stroke();
    tiles.set(key, surface);
    return surface;
  }

  const offset = (view, layer) => view.lookX * (.24 + .23 * layer) - view.pan * width;
  const top = (view, layer) => view.top + view.lookY * (.19 + .18 * layer);

  return {
    clearCache() { tiles.clear(); },
    resize(w, h, pixelRatio) {
      width = w;
      height = h;
      density = Math.min(pixelRatio, 1.5);
      rasterHeight = Math.max(1, h * .60);
      tiles.clear();
    },
    skyline(x, view, layer = 0) {
      const y = top(view, layer);
      return y + ridgeY(layer, (x - offset(view, layer)) / width) * (height - y);
    },
    project({ x, depth }, view) {
      const layer = Math.min(3, Math.floor(depth * 4));
      const y = top(view, layer), span = height - y;
      const unit = Math.min(1.37, Math.max(.58, width / 935), Math.max(.57, height / 590));
      return { x: x * width + offset(view, layer), y: y + groundY(x, depth) * span, depth, layer,
        scale: (.39 + 1.34 * depth) * unit * (.67 + .33 * view.open) };
    },
    draw(ctx, layer, view) {
      const shift = offset(view, layer), y = top(view, layer);
      const first = Math.floor(-shift / width), last = Math.floor((width - shift) / width);
      for (let tile = first; tile <= last; tile++) {
        ctx.drawImage(bitmap(layer, tile), Math.floor(tile * width + shift), y, Math.ceil(width) + 1, height - y + 1);
      }
    },
  };
}

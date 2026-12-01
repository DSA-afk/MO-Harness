import { loadThree } from "./dependencies.js";
import { $, baseName, clock, el, fmt, label, motionPreference, reduce, short } from "./dom.js";
import { cancelFrame, requestFrame } from "./frame-scheduler.js";
import { agents, approvals, conversation } from "./session-state.js";
import { canvasColor, canvasTheme, onCanvasTheme } from "./theme-tokens.js";

function osloHour() { const [h, m] = clock("Europe/Oslo").split(":").map(Number); return h + m / 60; }

/* ---------------- 三维场景：主 Agent 核心、MCP 服务、子 Agent 和奥斯陆交易日 ---------------- */
const panel = $("scene-panel"), workspace = $("files-workspace");
let scene = null, loading = false;
// THREE 由依赖加载结果传入；这里创建显示用场景，返回供事件处理器调用的更新方法。
// 三维对象保存展示状态，模型请求、工具执行及权限判断仍在后端。
function buildScene(THREE) {
  const canvas = $("gl"), labels = $("labels"), inspect = $("inspect");
  // 初始化渲染器、相机、光源和雾，设备像素比上限为 2；参数保持冻结值。
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  // CSS 令牌是 sRGB，先转换为线性材质颜色再参与场景照明。
  THREE.ColorManagement.legacyMode = false;
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.outputEncoding = THREE.sRGBEncoding; renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.15;
  const themeRoles = new WeakMap();
  function recolor(target) {
    for (const [property, token] of Object.entries(themeRoles.get(target) ?? {})) target[property].set(canvasColor(token));
  }
  function bindColors(target, roles) { themeRoles.set(target, roles); recolor(target); return target; }
  function material(Kind, { color, emissive, ...options }) {
    const roles = emissive ? { color, emissive } : { color };
    return bindColors(new Kind(options), roles);
  }
  const world = new THREE.Scene();
  world.fog = bindColors(new THREE.FogExp2(canvasColor("sky-bottom"), .006), { color: "sky-bottom" });
  const camera = new THREE.PerspectiveCamera(40, 2, .1, 400);
  const home = new THREE.Vector3(0, 0, 0), look = home.clone();
  let yaw = .55, pitch = .62, dist = 40, wantDist = 40, wantPitch = .62;
  world.add(bindColors(new THREE.AmbientLight(canvasColor("scene-ambient"), .37), { color: "scene-ambient" }));
  world.add(bindColors(new THREE.PointLight(canvasColor("scene-key"), 5, 120, 1), { color: "scene-key" }));
  const rimL = bindColors(new THREE.DirectionalLight(canvasColor("scene-fill"), .6), { color: "scene-fill" });
  rimL.position.set(-20, 14, -10); world.add(rimL);

  // 主核心、外壳和轨道仍表示运行状态，轮廓和材质共享画布色阶。
  const core = new THREE.Mesh(new THREE.IcosahedronGeometry(2.3, 5), material(THREE.MeshStandardMaterial, { color: "scene-core", emissive: "scene-emission", emissiveIntensity: 1.1, roughness: .28, metalness: .2 }));
  core.userData = { kind: "主 Agent", title: "AgentForge", kv: [], prio: 0 };
  world.add(core);
  const shell = new THREE.Mesh(new THREE.IcosahedronGeometry(2.9, 2), material(THREE.MeshBasicMaterial, { color: "lantern", wireframe: true, transparent: true, opacity: .12 })); world.add(shell);
  function ring(r, color, op) { const m = new THREE.Mesh(new THREE.TorusGeometry(r, .025, 8, 256), material(THREE.MeshBasicMaterial, { color, transparent: true, opacity: op, toneMapped: false })); m.rotation.x = Math.PI / 2; world.add(m); }
  ring(7.5, "scene-orbit", .22); ring(11.5, "scene-orbit", .16);

  let pickables = [core], labelled = [], labelEls = [];
  // 根据场景对象 userData 重建 HTML 标签，并保留标题、徽标和优先级。
  function relabel() {
    labels.replaceChildren();
    labelEls = labelled.map((o) => {
      const u = o.userData, d = el("div", "lbl" + (u.hot ? " hot" : "") + (u.warn ? " warn" : "") + (u.sess ? " sess" : ""), u.title);
      if (u.badge) d.append(el("small", null, u.badge));
      labels.append(d); return d;
    });
  }
  const sessions = [];
  /* 外环使用奥斯陆时间：亚洲 02-07、伦敦 09-15:30、纽约 15:30-22。 */
  const DAY_R = 16.5, hToA = (h) => -h / 24 * Math.PI * 2 + Math.PI / 2;
  const base = new THREE.Mesh(new THREE.TorusGeometry(DAY_R, .03, 6, 256), material(THREE.MeshBasicMaterial, { color: "scene-orbit", transparent: true, opacity: .2 })); base.rotation.x = Math.PI / 2; world.add(base);
  [["亚洲", 2, 7, "scene-session-east"], ["伦敦", 9, 15.5, "scene-session-europe"], ["纽约", 15.5, 22, "scene-session-west"]].forEach(([n, a, b, c]) => {
    const m = new THREE.Mesh(new THREE.TorusGeometry(DAY_R, .12, 8, 128, (b - a) / 24 * Math.PI * 2), material(THREE.MeshBasicMaterial, { color: c, transparent: true, opacity: .95, fog: false, toneMapped: false }));
    m.rotation.x = Math.PI / 2; m.rotation.z = -hToA(a); world.add(m);
    const ang = hToA((a + b) / 2), anchor = new THREE.Object3D(); anchor.position.set(Math.cos(ang) * (DAY_R + 2.4), 0, -Math.sin(ang) * (DAY_R + 2.4));
    const time = hour => `${String(Math.floor(hour)).padStart(2, "0")}:${hour % 1 ? "30" : "00"}`;
    anchor.userData = { kind: "交易时段", title: n, sess: true, prio: 5, kv: [["奥斯陆时间", `${time(a)}–${time(b)}`]] }; world.add(anchor); sessions.push(anchor);
  });
  for (let h = 0; h < 24; h++) { const ang = hToA(h), t = new THREE.Mesh(new THREE.BoxGeometry(.05, .05, h % 6 ? .35 : .8), material(THREE.MeshBasicMaterial, { color: "scene-orbit", transparent: true, opacity: h % 6 ? .25 : .55 })); t.position.set(Math.cos(ang) * (DAY_R + .8), 0, -Math.sin(ang) * (DAY_R + .8)); t.lookAt(0, 0, 0); world.add(t); }
  const needle = new THREE.Mesh(new THREE.BoxGeometry(.06, .06, 4), material(THREE.MeshBasicMaterial, { color: "star" })); world.add(needle);
  /* Edit 或 Write 执行期间，用靠近核心的文件卫星显示正在写入的文件。 */
  const fileSat = new THREE.Mesh(new THREE.BoxGeometry(1.1, .06, 1.4), material(THREE.MeshStandardMaterial, { color: "scene-session-europe", emissive: "scene-emission-ok", emissiveIntensity: .9 }));
  fileSat.userData = { kind: "文件", title: "", hot: true, prio: 1, kv: [] }; fileSat.visible = false; world.add(fileSat);
  const beam = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]), material(THREE.LineBasicMaterial, { color: "scene-session-europe", transparent: true, opacity: .8 })); beam.visible = false; world.add(beam);
  const writing = new Map();   // 按 tool_use_id 保存正在写入的文件路径
  const pulses = [];
  // 工具开始时创建短暂标记，后续 frame() 推进并移除。减少动画时保留状态文字。
  const pulseShape = new THREE.OctahedronGeometry(.19, 0);
  function pulse(to, color) {
    if (reduce) return;
    const marker = new THREE.Mesh(pulseShape, material(THREE.MeshBasicMaterial, { color, transparent: true }));
    marker.userData = { to, t: 0 };
    world.add(marker);
    pulses.push(marker);
  }
  // 背景星点保留原版随机生成方式，不引入固定种子或新的资源文件。
  const starGeo = new THREE.BufferGeometry(), N = 1400, pos = new Float32Array(N * 3);
  for (let i = 0; i < N; i++) { const r = 60 + Math.random() * 120, th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1); pos.set([r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph) * .6, r * Math.sin(ph) * Math.sin(th)], i * 3); }
  starGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  world.add(new THREE.Points(starGeo, material(THREE.PointsMaterial, { color: "scene-orbit", size: .18, transparent: true, opacity: .7 })));

  let serverObjs = new Map(), agentObjs = [];
  // 每次服务或 Agent 对象变化后，重建可拾取对象和标签列表。
  function rebuildLabels() {
    pickables = [core, ...serverObjs.values(), ...agentObjs];
    labelled = [...serverObjs.values(), ...agentObjs, fileSat, ...sessions];
    relabel();
  }
  // 移除旧对象并释放其直接几何体和材质，保留原版资源清理范围。
  function clearObjs(objs) { objs.forEach((o) => { world.remove(o); o.geometry.dispose(); o.material.dispose(); }); }
  // MCP 行的名称、状态和工具数构成缓存键；未变化时跳过重建，失败服务使用警示颜色。
  function setServers(rows) {
    const key = rows.map((r) => `${r.name}:${r.state}:${r.tools}`).join("|");
    if (key === setServers.key) return; setServers.key = key;
    clearObjs([...serverObjs.values()]); serverObjs = new Map();
    rows.forEach((s, i) => {
      const a = i / Math.max(1, rows.length) * Math.PI * 2, size = .32 + Math.min(s.tools, 40) / 60, bad = s.state === "failed", up = s.state === "running";
      const m = new THREE.Mesh(new THREE.SphereGeometry(size, 40, 40), material(THREE.MeshStandardMaterial, { color: bad ? "star-failed" : up ? "scene-running" : "scene-idle",
        emissive: bad ? "scene-emission-error" : up ? "scene-emission-running" : "scene-emission-idle", emissiveIntensity: bad || up ? .9 : .4, roughness: .45, metalness: .35 }));
      m.userData = { kind: "MCP 服务", title: s.name, a, r: 7.5, speed: .06 + i * .004, prio: bad ? 1 : 3, warn: bad, kv: [["工具", s.tools], ["传输", s.transport], ["状态", label(s.state)]].concat(bad ? [["错误", s.error.slice(0, 80)]] : []), hits: 0 };
      world.add(m); serverObjs.set(s.name, m);
    });
    rebuildLabels();
    requestFrame(frame);
  }
  // 按主会话及子 Agent 状态重建轨道对象；等待审批和运行状态使用强调标记。
  function setAgents() {
    clearObjs(agentObjs); agentObjs = [];
    const list = [["主会话", approvals.length ? "needs you" : conversation.busy ? "working" : "idle", approvals.length ? `待确认 ${approvals[0].tool}` : ""]];
    for (const [name, a] of agents) list.push([name, a.state, a.note]);
    list.forEach(([name, st, note], i) => {
      const a = i / list.length * Math.PI * 2 + .4, col = st === "needs you" ? "star-review" : st === "working" ? "scene-running" : "scene-idle";
      const m = new THREE.Mesh(new THREE.OctahedronGeometry(st === "done" || st === "idle" ? .35 : .5, 0), material(THREE.MeshStandardMaterial, { color: col, emissive: col, emissiveIntensity: st === "done" || st === "idle" ? .15 : .8, flatShading: true, roughness: .3 }));
      m.userData = { kind: "子 Agent", title: name, a, r: 11.5, speed: .035, state: st, hot: st === "needs you", badge: st === "needs you" || st === "working" ? label(st) : "", prio: st === "needs you" ? 1 : st === "working" ? 2 : 4, kv: [["状态", label(st)]].concat(note ? [["当前", note]] : []) };
      world.add(m); agentObjs.push(m);
    });
    rebuildLabels();
    requestFrame(frame);
  }
  // 从当前 State、busy 和审批队列更新核心说明及亮度；没有单独焦点时刷新信息栏。
  function setCore() {
    const u = conversation.snapshot && conversation.snapshot.usage, kv = [];
    if (conversation.snapshot) kv.push(["模型", conversation.snapshot.model], ["模式", label(conversation.snapshot.mode)]);
    if (u) kv.push(["上下文", `${short(u.context_used)} / ${short(u.context_window)}`], ["请求", fmt(u.requests)]);
    kv.push(["当前", approvals.length ? "待确认" : conversation.busy ? "执行中" : "空闲"]);
    core.userData.kv = kv;
    core.material.emissiveIntensity = (conversation.busy ? 1.5 : 1.1) * (canvasTheme() === "dark" ? 1 : .42);
    if (!focusObj || focusObj === core) showInfo(core.userData);
    requestFrame(frame);
  }
  // 从 MCP 工具名前缀找到显示对象，保持原版命名解析规则。
  function serverOf(name) { const m = /^mcp__(.+?)__/.exec(name); return m ? serverObjs.get(m[1]) : null; }
  // 工具开始驱动光点及文件卫星；toolFinished() 删除对应 writing 项，下一帧更新可见性。
  function toolStarted(id, name, inputArgs) {
    const s = serverOf(name);
    if (s) { pulse(s, "scene-running"); s.userData.hits++; }
    else if (/^(Task|Agent)$/.test(name)) { const a = agentObjs[agentObjs.length - 1]; if (a) pulse(a, "star-review"); }
    if (/^(Write|Edit|MultiEdit)$/.test(name) && inputArgs) {
      writing.set(id, inputArgs.file_path || inputArgs.path || name);
      fileSat.userData.title = baseName(writing.get(id)); fileSat.userData.kv = [["正在写入", writing.get(id)]]; relabel();
    }
    requestFrame(frame);
  }
  function toolFinished(id) { writing.delete(id); requestFrame(frame); }
  // 将对象 userData 的标题、类型和键值列表显示到场景控制栏。
  function showInfo(u) {
    inspect.replaceChildren(el("strong", null, u.title), el("span", null, u.kind));
    u.kv.forEach(([k, v]) => { const s = el("span", null, k + " "); s.append(el("b", null, String(v))); inspect.append(s); });
  }
  let focusObj = null;
  const focusOn = (o) => { focusObj = o; showInfo(o.userData); wantDist = o === core ? 32 : 18; };
  // 方向键逐项读真实对象，详情栏与指针拾取共用文本及实时状态。
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-label", "三维运行视图，方向键查看对象，Home 返回主 Agent");
  canvas.addEventListener("keydown", event => {
    const direction = ["ArrowLeft", "ArrowUp"].includes(event.key) ? -1 : ["ArrowRight", "ArrowDown"].includes(event.key) ? 1 : 0;
    if (!direction && event.key !== "Home") return;
    const targets = [...pickables, ...(writing.size ? [fileSat] : []), ...sessions];
    const index = Math.max(0, targets.indexOf(focusObj));
    event.preventDefault();
    focusOn(targets[event.key === "Home" ? 0 : (index + direction + targets.length) % targets.length]);
    requestFrame(frame);
  });
  let drag = null, moved = 0;
  // 拖动改变相机角度；移动不足 5px 视为点击，滚轮缩放限制在原版距离范围。
  canvas.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY }; moved = 0; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", (e) => { if (!drag) return; const dx = e.clientX - drag.x, dy = e.clientY - drag.y; moved += Math.abs(dx) + Math.abs(dy); yaw -= dx * .005; wantPitch = pitch = Math.max(.08, Math.min(1.35, pitch + dy * .004)); drag = { x: e.clientX, y: e.clientY }; requestFrame(frame); });
  canvas.addEventListener("pointerup", (e) => { if (moved < 5) pick(e); drag = null; requestFrame(frame); });
  canvas.addEventListener("pointercancel", () => { drag = null; });
  canvas.addEventListener("wheel", (e) => { e.preventDefault(); wantDist = Math.max(12, Math.min(70, wantDist + e.deltaY * .03)); requestFrame(frame); }, { passive: false });
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  // 把屏幕坐标转为标准化设备坐标，用射线拾取对象；未命中时回到核心说明。
  function pick(e) {
    const r = canvas.getBoundingClientRect(); ndc.set((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1);
    ray.setFromCamera(ndc, camera); const hit = ray.intersectObjects(pickables, false)[0];
    if (hit) focusOn(hit.object); else { focusObj = null; showInfo(core.userData); wantDist = 40; }
  }
  // 视图范围按钮只调整目标距离、俯角和焦点，不过滤后端事件。
  document.querySelectorAll("[data-focus]").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("[data-focus]").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); focusObj = null; showInfo(core.userData);
    const f = b.dataset.focus;
    [wantDist, wantPitch] = f === "servers" ? [22, .9] : f === "agents" ? [30, .55] : f === "day" ? [50, 1.3] : [40, .62];
    requestFrame(frame);
  }));
  // 容器尺寸为零时跳过；否则更新渲染器大小和相机宽高比，由 ResizeObserver 触发。
  function resize() {
    const r = canvas.getBoundingClientRect();
    if (!r.width || !r.height) { cancelFrame(frame); return; }
    renderer.setSize(r.width, r.height, false);
    camera.aspect = r.width / r.height;
    camera.updateProjectionMatrix();
    requestFrame(frame);
  }

  const v = new THREE.Vector3();
  let elapsed = 0, previous = null;
  // 隐藏工作区或标签页时停止排帧，减少动画时按需更新静态投影。
  function frame(now) {
    if (panel.hidden || workspace.hidden || document.hidden) { previous = null; return; }
    if (!reduce) requestFrame(frame);
    const dt = previous === null || reduce ? 0 : Math.min(.05, (now - previous) / 1000);
    previous = now;
    const t = reduce ? 0 : (elapsed += dt), spin = reduce ? 0 : 1;
    core.rotation.y += dt * (conversation.busy ? .45 : .15) * spin; shell.rotation.y -= dt * .05 * spin; shell.rotation.x += dt * .03 * spin;
    [...serverObjs.values(), ...agentObjs].forEach((o) => { const u = o.userData; u.a += dt * u.speed * spin; o.position.set(Math.cos(u.a) * u.r, Math.sin(u.a * 2) * .25, -Math.sin(u.a) * u.r); o.rotation.y += dt * .6 * spin; if (u.state === "needs you") { const s = 1 + Math.sin(t * 4) * .18; o.scale.set(s, s, s); } });
    // 存在写入工具时显示文件卫星及连线；此状态来自 ToolStarted/ToolFinished。
    fileSat.visible = beam.visible = writing.size > 0;
    if (fileSat.visible) { fileSat.position.set(Math.cos(t * .4) * 4.6, 1.6 + Math.sin(t * 1.3) * .2, -Math.sin(t * .4) * 4.6); fileSat.rotation.y += dt * .8; const pa = beam.geometry.attributes.position; pa.setXYZ(1, fileSat.position.x, fileSat.position.y, fileSat.position.z); pa.needsUpdate = true; }
    const na = hToA(osloHour()); needle.position.set(Math.cos(na) * DAY_R, 0, -Math.sin(na) * DAY_R); needle.lookAt(0, 0, 0);
    for (let i = pulses.length - 1; i >= 0; i--) { const p = pulses[i]; p.userData.t += dt * .8; const k = p.userData.t; p.position.lerpVectors(core.position, p.userData.to.position, Math.min(1, k)); p.material.opacity = 1 - Math.max(0, k - .8) * 5; if (k > 1 || reduce) { world.remove(p); p.material.dispose(); pulses.splice(i, 1); } }
    const cameraStep = reduce ? 1 : .06;
    look.lerp(focusObj ? focusObj.position : home, cameraStep); dist += (wantDist - dist) * cameraStep; pitch += (wantPitch - pitch) * cameraStep;
    if (!drag && !focusObj && !reduce) yaw += dt * .02;
    camera.position.set(look.x + dist * Math.cos(pitch) * Math.sin(yaw), look.y + dist * Math.sin(pitch), look.z + dist * Math.cos(pitch) * Math.cos(yaw)); camera.lookAt(look);
    renderer.render(world, camera);
    /* 将标签投影到屏幕，按优先级排列；隐藏与已有标签或核心区域重叠的标签。 */
    const r = canvas.getBoundingClientRect(), placed = [];
    core.getWorldPosition(v); v.project(camera); const cx0 = (v.x + 1) / 2 * r.width, cy0 = (1 - v.y) / 2 * r.height; placed.push([cx0 - 40, cy0 - 40, cx0 + 40, cy0 + 40]);
    labelled.map((o, i) => [o, i]).sort((a, b) => a[0].userData.prio - b[0].userData.prio).forEach(([o, i]) => {
      const lbl = labelEls[i]; if (!lbl) return; if (!o.visible) { lbl.hidden = true; return; }
      o.getWorldPosition(v); v.project(camera);
      if (v.z >= 1 || Math.abs(v.x) > 1.02 || Math.abs(v.y) > 1.02) { lbl.hidden = true; return; }
      const x = (v.x + 1) / 2 * r.width, y = (1 - v.y) / 2 * r.height, w = lbl.offsetWidth || o.userData.title.length * 6.5 + 12, h = 16;
      const box = [x - w / 2, y - 12 - h, x + w / 2, y - 12];
      const hit = placed.some((p) => !(box[2] < p[0] || box[0] > p[2] || box[3] < p[1] || box[1] > p[3]));
      lbl.hidden = hit; if (!hit) { placed.push(box); lbl.style.left = x + "px"; lbl.style.top = y + "px"; }
    });
  }
  onCanvasTheme(() => {
    recolor(world.fog);
    world.traverse(object => {
      if (object.isLight) recolor(object);
      if (object.material) recolor(object.material);
    });
    setCore();
  });
  document.addEventListener("visibilitychange", () => { previous = null; });
  motionPreference.addEventListener("change", () => { previous = null; requestFrame(frame); });
  new ResizeObserver(resize).observe(canvas);
  setAgents(); setCore(); resize();
  return { setServers, setAgents, setCore, toolStarted, toolFinished, resize };
}

// 文件菜单显式打开后才请求可选的 3D 资源。加载失败只影响此面板。
async function openRunScene() {
  if (scene) { scene.resize(); return; }
  if (loading) return;
  loading = true;
  const notice = $("noscene");
  const controls = panel.querySelectorAll("[data-focus]");
  controls.forEach(control => { control.disabled = true; });
  notice.setAttribute("role", "status");
  notice.hidden = false;
  notice.textContent = "正在加载运行视图…";
  try {
    const THREE = await loadThree();
    if (panel.hidden) return;
    if (!THREE) {
      notice.textContent = "运行视图资源不可用。可用 mo-harness --vendor-monaco 准备本地资源。";
      return;
    }
    scene = buildScene(THREE);
    if (conversation.snapshot) scene.setServers(conversation.snapshot.mcp || []);
    controls.forEach(control => { control.disabled = false; });
    notice.hidden = true;
  } catch (error) {
    notice.textContent = `运行视图启动失败：${error.message}`;
  } finally { loading = false; }
}

function toggleRunScene() {
  panel.hidden = !panel.hidden;
  $("divider").hidden = panel.hidden;
  if (!panel.hidden) void openRunScene();
  return !panel.hidden;
}

export {
  scene, toggleRunScene,
};

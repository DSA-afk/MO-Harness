import { threeReady } from "./dependencies.js";
import { $, baseName, clock, el, fmt, label, reduce, short } from "./dom.js";
import { agents, approvals, conversation } from "./session-state.js";

function osloHour() { const [h, m] = clock("Europe/Oslo").split(":").map(Number); return h + m / 60; }

/* ---------------- 三维场景：主 Agent 核心、MCP 服务、子 Agent 和奥斯陆交易日 ---------------- */
let scene = null;
// THREE 由依赖加载结果传入；这里创建显示用场景，返回供事件处理器调用的更新方法。
// 三维对象保存展示状态，模型请求、工具执行及权限判断仍在后端。
function buildScene(THREE) {
  const canvas = $("gl"), labels = $("labels"), inspect = $("inspect");
  // 初始化渲染器、相机、光源和雾，设备像素比上限为 2；参数保持冻结值。
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.outputEncoding = THREE.sRGBEncoding; renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 1.15;
  const world = new THREE.Scene(); world.fog = new THREE.FogExp2(0x05070d, 0.006);
  const camera = new THREE.PerspectiveCamera(40, 2, .1, 400);
  const home = new THREE.Vector3(0, 0, 0), look = home.clone();
  let yaw = .55, pitch = .62, dist = 40, wantDist = 40, wantPitch = .62;
  world.add(new THREE.AmbientLight(0x6070a0, .14));
  world.add(new THREE.PointLight(0xffb347, 5, 120, 1));
  const rimL = new THREE.DirectionalLight(0x5ee1ff, .6); rimL.position.set(-20, 14, -10); world.add(rimL);

  // 使用临时二维画布生成光晕纹理，再创建透明加色 Sprite。
  function glowTex(color) { const c = document.createElement("canvas"); c.width = c.height = 128; const g = c.getContext("2d"); const r = g.createRadialGradient(64, 64, 0, 64, 64, 64); r.addColorStop(0, color); r.addColorStop(.25, color.replace(/[\d.]+\)$/, ".45)")); r.addColorStop(1, "rgba(0,0,0,0)"); g.fillStyle = r; g.fillRect(0, 0, 128, 128); return new THREE.CanvasTexture(c); }
  function glow(color, size) { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex(color), blending: THREE.AdditiveBlending, depthWrite: false, transparent: true })); s.scale.set(size, size, 1); return s; }

  // 主核心、外壳和轨道仅表示运行状态；着色器字符串属于执行代码，保持原值。
  const core = new THREE.Mesh(new THREE.IcosahedronGeometry(2.3, 5), new THREE.MeshStandardMaterial({ color: 0xff9a3c, emissive: 0xff6a00, emissiveIntensity: 1.1, roughness: .28, metalness: .2 }));
  core.userData = { kind: "主 Agent", title: "AgentForge", kv: [], prio: 0 };
  const rimMat = new THREE.ShaderMaterial({ transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, side: THREE.BackSide, uniforms: { c: { value: new THREE.Color(0xffa040) } },
    vertexShader: "varying vec3 n; varying vec3 v; void main(){ n = normalize(normalMatrix*normal); vec4 mv = modelViewMatrix*vec4(position,1.); v = normalize(-mv.xyz); gl_Position = projectionMatrix*mv; }",
    fragmentShader: "uniform vec3 c; varying vec3 n; varying vec3 v; void main(){ float f = pow(1.0 - abs(dot(n, v)), 2.2); gl_FragColor = vec4(c*f*1.6, f); }" });
  world.add(new THREE.Mesh(new THREE.SphereGeometry(3.1, 64, 64), rimMat));
  world.add(core); const coreGlow = glow("rgba(255,140,40,1)", 11); world.add(coreGlow);
  const shell = new THREE.Mesh(new THREE.IcosahedronGeometry(2.9, 2), new THREE.MeshBasicMaterial({ color: 0xffc27a, wireframe: true, transparent: true, opacity: .12 })); world.add(shell);
  function ring(r, color, op) { const m = new THREE.Mesh(new THREE.TorusGeometry(r, .025, 8, 256), new THREE.MeshBasicMaterial({ color, transparent: true, opacity: op })); m.rotation.x = Math.PI / 2; world.add(m); }
  ring(7.5, 0x9fb8ff, .22); ring(11.5, 0x9fb8ff, .16);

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
  const base = new THREE.Mesh(new THREE.TorusGeometry(DAY_R, .03, 6, 256), new THREE.MeshBasicMaterial({ color: 0x9fb8ff, transparent: true, opacity: .2 })); base.rotation.x = Math.PI / 2; world.add(base);
  [["亚洲", 2, 7, 0x6f8cff], ["伦敦", 9, 15.5, 0x6ee7a8], ["纽约", 15.5, 22, 0xffb347]].forEach(([n, a, b, c]) => {
    const m = new THREE.Mesh(new THREE.TorusGeometry(DAY_R, .12, 8, 128, (b - a) / 24 * Math.PI * 2), new THREE.MeshBasicMaterial({ color: c, transparent: true, opacity: .95, fog: false }));
    m.rotation.x = Math.PI / 2; m.rotation.z = -hToA(a); world.add(m);
    const ang = hToA((a + b) / 2), anchor = new THREE.Object3D(); anchor.position.set(Math.cos(ang) * (DAY_R + 2.4), 0, -Math.sin(ang) * (DAY_R + 2.4));
    anchor.userData = { kind: "交易时段", title: n, sess: true, prio: 5, kv: [] }; world.add(anchor); sessions.push(anchor);
  });
  for (let h = 0; h < 24; h++) { const ang = hToA(h), t = new THREE.Mesh(new THREE.BoxGeometry(.05, .05, h % 6 ? .35 : .8), new THREE.MeshBasicMaterial({ color: 0x9fb8ff, transparent: true, opacity: h % 6 ? .25 : .55 })); t.position.set(Math.cos(ang) * (DAY_R + .8), 0, -Math.sin(ang) * (DAY_R + .8)); t.lookAt(0, 0, 0); world.add(t); }
  const needle = new THREE.Mesh(new THREE.BoxGeometry(.06, .06, 4), new THREE.MeshBasicMaterial({ color: 0xffffff })); world.add(needle);
  const needleGlow = glow("rgba(255,255,255,1)", 2.2); world.add(needleGlow);
  /* Edit 或 Write 执行期间，用靠近核心的文件卫星显示正在写入的文件。 */
  const fileSat = new THREE.Mesh(new THREE.BoxGeometry(1.1, .06, 1.4), new THREE.MeshStandardMaterial({ color: 0x6ee7a8, emissive: 0x2fbf7a, emissiveIntensity: .9 }));
  fileSat.add(glow("rgba(110,231,168,1)", 4)); fileSat.userData = { kind: "文件", title: "", hot: true, prio: 1, kv: [] }; fileSat.visible = false; world.add(fileSat);
  const beam = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]), new THREE.LineBasicMaterial({ color: 0x6ee7a8, transparent: true, opacity: .8 })); beam.visible = false; world.add(beam);
  const writing = new Map();   // 按 tool_use_id 保存正在写入的文件路径
  const pulses = [];
  // 工具开始时创建短暂光点，后续 frame() 推进并移除；不代表网络请求本身。
  function pulse(to, color) { const s = glow(color, 1.1); s.userData = { to, t: 0 }; world.add(s); pulses.push(s); }
  // 背景星点保留原版随机生成方式，不引入固定种子或新的资源文件。
  const starGeo = new THREE.BufferGeometry(), N = 1400, pos = new Float32Array(N * 3);
  for (let i = 0; i < N; i++) { const r = 60 + Math.random() * 120, th = Math.random() * Math.PI * 2, ph = Math.acos(2 * Math.random() - 1); pos.set([r * Math.sin(ph) * Math.cos(th), r * Math.cos(ph) * .6, r * Math.sin(ph) * Math.sin(th)], i * 3); }
  starGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  world.add(new THREE.Points(starGeo, new THREE.PointsMaterial({ color: 0xaab8ff, size: .18, transparent: true, opacity: .7 })));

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
      const m = new THREE.Mesh(new THREE.SphereGeometry(size, 40, 40), new THREE.MeshStandardMaterial({ color: bad ? 0xff6b5b : up ? 0x9ef0ff : 0x7b8db8,
        emissive: bad ? 0x8a1a10 : up ? 0x1aa6c8 : 0x0d1426, emissiveIntensity: bad || up ? .9 : .4, roughness: .45, metalness: .35 }));
      m.userData = { kind: "MCP 服务", title: s.name, a, r: 7.5, speed: .06 + i * .004, prio: bad ? 1 : 3, warn: bad, kv: [["工具", s.tools], ["传输", s.transport], ["状态", label(s.state)]].concat(bad ? [["错误", s.error.slice(0, 80)]] : []), hits: 0 };
      if (bad) m.add(glow("rgba(255,107,91,1)", size * 5));
      world.add(m); serverObjs.set(s.name, m);
    });
    rebuildLabels();
  }
  // 按主会话及子 Agent 状态重建轨道对象；等待审批和运行状态使用强调标记。
  function setAgents() {
    clearObjs(agentObjs); agentObjs = [];
    const list = [["主会话", approvals.length ? "needs you" : conversation.busy ? "working" : "idle", approvals.length ? `待确认 ${approvals[0].tool}` : ""]];
    for (const [name, a] of agents) list.push([name, a.state, a.note]);
    list.forEach(([name, st, note], i) => {
      const a = i / list.length * Math.PI * 2 + .4, col = st === "needs you" ? 0xffb347 : st === "working" ? 0x5ee1ff : 0x5a6480;
      const m = new THREE.Mesh(new THREE.OctahedronGeometry(st === "done" || st === "idle" ? .35 : .5, 0), new THREE.MeshStandardMaterial({ color: col, emissive: col, emissiveIntensity: st === "done" || st === "idle" ? .15 : .8, flatShading: true, roughness: .3 }));
      m.userData = { kind: "子 Agent", title: name, a, r: 11.5, speed: .035, state: st, hot: st === "needs you", badge: st === "needs you" || st === "working" ? label(st) : "", prio: st === "needs you" ? 1 : st === "working" ? 2 : 4, kv: [["状态", label(st)]].concat(note ? [["当前", note]] : []) };
      if (st === "needs you" || st === "working") m.add(glow(st === "needs you" ? "rgba(255,179,71,1)" : "rgba(94,225,255,1)", 3));
      world.add(m); agentObjs.push(m);
    });
    rebuildLabels();
  }
  // 从当前 State、busy 和审批队列更新核心说明及亮度；没有单独焦点时刷新信息栏。
  function setCore() {
    const u = conversation.snapshot && conversation.snapshot.usage, kv = [];
    if (conversation.snapshot) kv.push(["模型", conversation.snapshot.model], ["模式", label(conversation.snapshot.mode)]);
    if (u) kv.push(["上下文", `${short(u.context_used)} / ${short(u.context_window)}`], ["请求", fmt(u.requests)]);
    kv.push(["当前", approvals.length ? "待确认" : conversation.busy ? "执行中" : "空闲"]);
    core.userData.kv = kv; core.material.emissiveIntensity = conversation.busy ? 1.5 : 1.1;
    if (!focusObj || focusObj === core) showInfo(core.userData);
  }
  // 从 MCP 工具名前缀找到显示对象，保持原版命名解析规则。
  function serverOf(name) { const m = /^mcp__(.+?)__/.exec(name); return m ? serverObjs.get(m[1]) : null; }
  // 工具开始驱动光点及文件卫星；toolFinished() 删除对应 writing 项，下一帧更新可见性。
  function toolStarted(id, name, inputArgs) {
    const s = serverOf(name);
    if (s) { pulse(s, "rgba(94,225,255,1)"); s.userData.hits++; }
    else if (/^(Task|Agent)$/.test(name)) { const a = agentObjs[agentObjs.length - 1]; if (a) pulse(a, "rgba(255,179,71,1)"); }
    if (/^(Write|Edit|MultiEdit)$/.test(name) && inputArgs) {
      writing.set(id, inputArgs.file_path || inputArgs.path || name);
      fileSat.userData.title = baseName(writing.get(id)); fileSat.userData.kv = [["正在写入", writing.get(id)]]; relabel();
    }
  }
  function toolFinished(id) { writing.delete(id); }
  // 将对象 userData 的标题、类型和键值列表显示到场景控制栏。
  function showInfo(u) {
    inspect.replaceChildren(el("strong", null, u.title), el("span", null, u.kind));
    u.kv.forEach(([k, v]) => { const s = el("span", null, k + " "); s.append(el("b", null, String(v))); inspect.append(s); });
  }
  let focusObj = null;
  const focusOn = (o) => { focusObj = o; showInfo(o.userData); wantDist = o === core ? 32 : 18; };
  let drag = null, moved = 0;
  // 拖动改变相机角度；移动不足 5px 视为点击，滚轮缩放限制在原版距离范围。
  canvas.addEventListener("pointerdown", (e) => { drag = { x: e.clientX, y: e.clientY }; moved = 0; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener("pointermove", (e) => { if (!drag) return; const dx = e.clientX - drag.x, dy = e.clientY - drag.y; moved += Math.abs(dx) + Math.abs(dy); yaw -= dx * .005; wantPitch = pitch = Math.max(.08, Math.min(1.35, pitch + dy * .004)); drag = { x: e.clientX, y: e.clientY }; });
  canvas.addEventListener("pointerup", (e) => { if (moved < 5) pick(e); drag = null; });
  canvas.addEventListener("wheel", (e) => { e.preventDefault(); wantDist = Math.max(12, Math.min(70, wantDist + e.deltaY * .03)); }, { passive: false });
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
  }));
  // 容器尺寸为零时跳过；否则更新渲染器大小和相机宽高比，由 ResizeObserver 触发。
  function resize() { const r = canvas.getBoundingClientRect(); if (!r.width || !r.height) return; renderer.setSize(r.width, r.height, false); camera.aspect = r.width / r.height; camera.updateProjectionMatrix(); }
  new ResizeObserver(resize).observe(canvas); resize();

  const v = new THREE.Vector3(), clk = new THREE.Clock();
  // 逐帧更新场景；页面隐藏时跳过本帧，时间步长上限为 0.05 秒。
  // 减少动画偏好只按原版抑制部分旋转与自动绕行，不宣称停止全部三维动画。
  function frame() {
    requestAnimationFrame(frame);
    if (document.hidden) return;
    const dt = Math.min(clk.getDelta(), .05), t = clk.elapsedTime, spin = reduce ? 0 : 1;
    core.rotation.y += dt * (conversation.busy ? .45 : .15) * spin; shell.rotation.y -= dt * .05 * spin; shell.rotation.x += dt * .03 * spin;
    const br = 1 + Math.sin(t * (conversation.busy ? 3.2 : 1.6)) * .04; coreGlow.scale.set(11 * br, 11 * br, 1);
    [...serverObjs.values(), ...agentObjs].forEach((o) => { const u = o.userData; u.a += dt * u.speed * spin; o.position.set(Math.cos(u.a) * u.r, Math.sin(u.a * 2) * .25, -Math.sin(u.a) * u.r); o.rotation.y += dt * .6 * spin; if (u.state === "needs you") { const s = 1 + Math.sin(t * 4) * .18; o.scale.set(s, s, s); } });
    // 存在写入工具时显示文件卫星及连线；此状态来自 ToolStarted/ToolFinished。
    fileSat.visible = beam.visible = writing.size > 0;
    if (fileSat.visible) { fileSat.position.set(Math.cos(t * .4) * 4.6, 1.6 + Math.sin(t * 1.3) * .2, -Math.sin(t * .4) * 4.6); fileSat.rotation.y += dt * .8; const pa = beam.geometry.attributes.position; pa.setXYZ(1, fileSat.position.x, fileSat.position.y, fileSat.position.z); pa.needsUpdate = true; }
    const na = hToA(osloHour()); needle.position.set(Math.cos(na) * DAY_R, 0, -Math.sin(na) * DAY_R); needle.lookAt(0, 0, 0); needleGlow.position.copy(needle.position);
    for (let i = pulses.length - 1; i >= 0; i--) { const p = pulses[i]; p.userData.t += dt * .8; const k = p.userData.t; p.position.lerpVectors(core.position, p.userData.to.position, Math.min(1, k)); p.material.opacity = 1 - Math.max(0, k - .8) * 5; if (k > 1) { world.remove(p); pulses.splice(i, 1); } }
    look.lerp(focusObj ? focusObj.position : home, .06); dist += (wantDist - dist) * .06; pitch += (wantPitch - pitch) * .06;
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
  // 初始化 Agent 与核心后开始帧循环，只向外暴露事件更新和尺寸调整方法。
  setAgents(); setCore(); frame();
  return { setServers, setAgents, setCore, toolStarted, toolFinished, resize };
}
// 依赖缺失或 WebGL 初始化异常仅显示场景错误；普通对话连接仍按下方入口建立。
threeReady.then((THREE) => {
  if ($("scene-panel").hidden) return; // 暂时隐藏运行视图，不启动场景动画。
  if (!THREE) { const n = $("noscene"); n.hidden = false; n.textContent = "3D 视图需要 three.js：运行 mo-harness --vendor-monaco 下载资源，或允许访问 CDN。"; return; }
  try { scene = buildScene(THREE); } catch (e) { const n = $("noscene"); n.hidden = false; n.textContent = `3D 视图启动失败：${e.message}`; return; }
  if (conversation.snapshot) { scene.setServers(conversation.snapshot.mcp || []); scene.setCore(); }
});

export {
  scene,
};

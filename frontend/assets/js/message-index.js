import { $, el, reduce } from "./dom.js";

/* ---------------- 用户消息定位：只改变当前日志滚动，不切会话、不发送消息 ---------------- */
function createMessageIndex(log, nav) {
  let messages = [], buttons = [], frame = 0, jumpFrame = 0;
  const schedule = () => { if (!frame) frame = requestAnimationFrame(update); };
  // 定位动画只写当前这一帧的位置；滚轮、拖拽、键盘或新消息立即取消，避免浏览器继续追逐旧目标。
  function cancelJump() { cancelAnimationFrame(jumpFrame); jumpFrame = 0; }
  function jumpTo(message) {
    cancelJump();
    const start = log.scrollTop, started = performance.now();
    const move = now => {
      jumpFrame = 0;
      if (message.parentElement !== log) return; // 切会话后不操作已移除的消息。
      const target = Math.max(0, Math.min(log.scrollHeight - log.clientHeight,
        message.getBoundingClientRect().top - log.getBoundingClientRect().top + log.scrollTop - 24));
      const progress = reduce ? 1 : Math.min(1, (now - started) / 220);
      log.scrollTo({top:start + (target - start) * (1 - (1 - progress) ** 3), behavior:"instant"});
      if (progress < 1) jumpFrame = requestAnimationFrame(move);
      schedule();
    };
    move(started);
  }
  function revealButton(button) {
    if (!button) return;
    // 只滚动定位列表本身，避免scrollIntoView连带移动对话或页面。
    const top = button.offsetTop, bottom = top + button.offsetHeight;
    if (top < nav.scrollTop) nav.scrollTop = top;
    else if (bottom > nav.scrollTop + nav.clientHeight) nav.scrollTop = bottom - nav.clientHeight;
  }
  function update() {
    frame = 0;
    const next = [...log.children].filter(node => node.classList.contains("u"));
    if (next.length !== messages.length || next.some((node, index) => node !== messages[index])) {
      cancelJump(); // 新用户轮次／历史重建拥有最新位置，旧定位不能把它拉回上一轮。
      messages = next;
      buttons = messages.map((message, index) => {
        const summary = message.textContent.replace(/\s+/g, " ").trim();
        const button = el("button", "message-jump"); button.type = "button";
        button.setAttribute("aria-label", `跳转到第 ${index + 1} 条用户消息：${summary.slice(0, 180)}`);
        button.setAttribute("aria-controls", log.id);
        button.append(el("span", "message-jump-label", summary), el("span", "message-jump-mark"));
        button.lastElementChild.setAttribute("aria-hidden", "true");
        button.onclick = () => {
          // 用容器相对坐标定位；流式内容、思考收起和工具展开后仍读取最新位置。
          jumpTo(message);
        };
        button.onkeydown = event => {
          const targets = { ArrowUp:index - 1, ArrowDown:index + 1, Home:0, End:buttons.length - 1 };
          if (!(event.key in targets)) return;
          event.preventDefault();
          const target = buttons[Math.max(0, Math.min(buttons.length - 1, targets[event.key]))];
          buttons.forEach(item => item.tabIndex = item === target ? 0 : -1);
          target.focus({preventScroll:true}); revealButton(target);
        };
        return button;
      });
      nav.replaceChildren(...buttons);
    }
    const height = log.clientHeight;
    nav.hidden = !messages.length || height < 48;
    log.classList.toggle("has-message-index", !!messages.length);
    if (nav.hidden) return;
    nav.style.top = `${log.offsetTop + height / 2}px`;
    nav.style.maxHeight = `${Math.min(256, Math.max(32, height - 24))}px`;
    const readingLine = log.getBoundingClientRect().top + 32;
    let active = 0;
    messages.forEach((message, index) => { if (message.getBoundingClientRect().top <= readingLine) active = index; });
    if (log.scrollHeight > height && log.scrollHeight - log.scrollTop - height <= 2) active = messages.length - 1;
    buttons.forEach((button, index) => {
      button.setAttribute("aria-current", String(index === active));
      // 键盘浏览时保留所在按钮，滚动同步只更新当前阅读标记。
      if (!nav.matches(":has(:focus-visible)")) button.tabIndex = index === active ? 0 : -1;
    });
    if (!nav.matches(":hover,:has(:focus-visible)")) revealButton(buttons[active]);
  }
  log.addEventListener("scroll", schedule, {passive:true});
  log.addEventListener("wheel", cancelJump, {passive:true});
  // 原生滑块、内容选择、定位按钮或输入控件被按下时，都先交还滚动控制权。
  document.addEventListener("pointerdown", cancelJump, {passive:true});
  document.addEventListener("keydown", event => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) cancelJump();
  });
  log.addEventListener("load", schedule, true);
  nav.addEventListener("mouseleave", schedule);
  nav.addEventListener("focusout", schedule);
  new ResizeObserver(schedule).observe(log);
  // 合并流式更新到一帧；文本和details开合只更新位置，不重建现有定位按钮。
  new MutationObserver(records => {
    // 用户气泡增删意味着任务或会话边界，须在下一动画帧之前撤销旧跳转。
    if (records.some(record => record.target === log && [...record.addedNodes, ...record.removedNodes]
      .some(node => node.nodeType === Node.ELEMENT_NODE && node.classList.contains("u")))) cancelJump();
    schedule();
  }).observe(log, {childList:true, subtree:true, characterData:true, attributes:true, attributeFilter:["open"]});
  schedule();
}
createMessageIndex($("log"), $("message-index"));

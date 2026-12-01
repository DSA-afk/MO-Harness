import { $, el, reduce } from "./dom.js";
import { cancelFrame, requestFrame } from "./frame-scheduler.js";

/* 迷你星图索引当前日志中的问题与失败工具，点击只改变阅读位置。 */
function createMessageIndex(log, nav) {
  let messages = [], buttons = [], jumpFrame = null;
  const schedule = () => requestFrame(update);
  // 定位动画只写当前这一帧的位置；滚轮、拖拽、键盘或新消息立即取消，避免浏览器继续追逐旧目标。
  function cancelJump() {
    if (jumpFrame) cancelFrame(jumpFrame);
    jumpFrame = null;
  }
  function jumpTo(message, focus = false) {
    if (!log.contains(message)) return;
    cancelJump();
    const group = message.closest(".tool-group");
    if (group) group.open = true;
    if (focus) {
      // 从回复返回时将键盘阅读位置一并交还给问题，不增加 Tab 停靠点。
      message.tabIndex = -1;
      message.focus({preventScroll:true});
    }
    const start = log.scrollTop, started = performance.now();
    const move = now => {
      jumpFrame = null;
      if (!log.contains(message)) return; // 切会话后不操作已移除的消息。
      const target = Math.max(0, Math.min(log.scrollHeight - log.clientHeight,
        message.getBoundingClientRect().top - log.getBoundingClientRect().top + log.scrollTop - 24));
      const progress = reduce ? 1 : Math.min(1, (now - started) / 220);
      log.scrollTo({top:start + (target - start) * (1 - (1 - progress) ** 3), behavior:"instant"});
      if (progress < 1) { jumpFrame = move; requestFrame(move); }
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
    const next = [...log.querySelectorAll(":scope > .u, :scope > .t.err, :scope > .tool-group > .tool-group-list > .t.err")];
    if (next.length !== messages.length || next.some((node, index) => node !== messages[index])) {
      const focused = messages[buttons.indexOf(document.activeElement)];
      if (messages.some(node => !log.contains(node)) || next.some(node => node.classList.contains("u") && !messages.includes(node))) cancelJump();
      messages = next;
      let questionIndex = 0;
      buttons = next.map((message, index) => {
        const failed = message.classList.contains("err");
        const summary = (failed ? `${message.querySelector("summary").title}：执行失败 ${message.querySelector(".arg")?.textContent || ""}`
          : message.textContent || (message.querySelector(".message-images") ? "图片对话" : "")).replace(/\s+/g, " ").trim();
        const button = el("button", "message-jump"); button.type = "button";
        button.dataset.kind = failed ? "failure" : "question";
        button.setAttribute("aria-label", `${failed ? "跳转到工具失败" : `跳转到第 ${++questionIndex} 条用户消息`}：${summary.slice(0, 180)}`);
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
      const focusedButton = buttons[messages.indexOf(focused)];
      if (focusedButton) { focusedButton.focus({preventScroll:true}); revealButton(focusedButton); }
    }
    const height = log.clientHeight;
    nav.hidden = !messages.length || height < 48;
    log.classList.toggle("has-message-index", !!messages.length);
    if (nav.hidden) return;
    nav.style.top = `${log.offsetTop + height / 2}px`;
    nav.style.maxHeight = `${Math.min(256, Math.max(32, height - 24))}px`;
    const readingLine = log.getBoundingClientRect().top + 32;
    let active = 0;
    messages.forEach((message, index) => {
      // 合并的工具组收起时以其标题作为阅读锚点；跳转到工具时再展开对应组。
      const anchor = message.closest(".tool-group:not([open])") || message;
      if (anchor.getBoundingClientRect().top <= readingLine) active = index;
    });
    if (log.scrollHeight > height && log.scrollHeight - log.scrollTop - height <= 2) active = messages.length - 1;
    const keyboardFocus = nav.matches(":has(:focus-visible)") ? document.activeElement : null;
    buttons.forEach((button, index) => {
      button.setAttribute("aria-current", String(index === active));
      // 键盘浏览时保留所在按钮，滚动同步只更新当前阅读标记。
      button.tabIndex = (keyboardFocus ? button === keyboardFocus : index === active) ? 0 : -1;
    });
    if (!keyboardFocus && !nav.matches(":hover")) revealButton(buttons[active]);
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
  // 同一帧合并流式更新；工具结果改变 class 时才可能新增失败星。
  new MutationObserver(records => {
    // 用户气泡增删意味着任务或会话边界，须在下一动画帧之前撤销旧跳转。
    if (records.some(record => record.target === log && [...record.addedNodes, ...record.removedNodes]
      .some(node => node.nodeType === Node.ELEMENT_NODE && node.classList.contains("u")))) cancelJump();
    schedule();
  }).observe(log, {childList:true, subtree:true, characterData:true, attributes:true, attributeFilter:["open", "class"]});
  schedule();
  return jumpTo;
}
export const jumpToMessage = createMessageIndex($("log"), $("message-index"));

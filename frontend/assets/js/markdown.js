import { el, outlineIcon } from "./dom.js";

/* ---------------- 对话记录：安全 Markdown、流式正文、推理与工具卡片 ---------------- */
// Markdown 只生成受控 DOM，不把模型返回值交给 innerHTML；原始 HTML 按文本展示。
// 支持常用块级结构和行内格式；未闭合代码围栏仍展示内容，适配逐字流式返回。
function renderInline(target, text, depth = 0) {
  if (depth > 16) { target.append(document.createTextNode(text)); return; }
  const pattern = /\\([\\`*_[\]{}()#+.!|>~-])|(`+)([^`]*?)\2(?!`)|!?\[([^\]\n]+)\]\(([^\s]+?)(?:\s+"[^"\n]*")?\)|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|\*([^*\n]+)\*|(?<![A-Za-z0-9])_([^_\n]+)_(?![A-Za-z0-9])/g;
  let cursor = 0, match;
  while ((match = pattern.exec(text))) {
    target.append(document.createTextNode(text.slice(cursor, match.index)));
    if (match[1]) target.append(document.createTextNode(match[1]));
    else if (match[2]) target.append(el("code", null, match[3]));
    else if (match[4]) {
      // 仅允许 http(s)、mailto 链接；文件路径与其他协议保留原文，不产生可执行 URL。
      const href = match[5]; let safe = false;
      try { safe = /^(https?:|mailto:)/i.test(href) && ["http:", "https:", "mailto:"].includes(new URL(href).protocol); } catch (e) {}
      if (safe) {
        const link = el("a"); link.href = href; link.target = "_blank"; link.rel = "noopener noreferrer";
        renderInline(link, (match[0].startsWith("!") ? "图片：" : "") + match[4], depth + 1); target.append(link);
      } else target.append(document.createTextNode(match[0]));
    } else {
      const tag = match[6] || match[7] ? "strong" : match[8] ? "del" : "em";
      const node = el(tag); renderInline(node, match[6] || match[7] || match[8] || match[9] || match[10], depth + 1); target.append(node);
    }
    cursor = pattern.lastIndex;
  }
  target.append(document.createTextNode(text.slice(cursor)));
}
// 表格分隔仅识别代码跨度之外的竖线，保留转义竖线与行内代码的原内容。
function tableCells(line) {
  let value = line.trim(); if (value.startsWith("|")) value = value.slice(1);
  if (value.endsWith("|") && !value.endsWith("\\|")) value = value.slice(0, -1);
  const cells = []; let cell = "", ticks = 0;
  for (let i = 0; i < value.length; i++) {
    const ch = value[i];
    if (ch === "\\" && i + 1 < value.length) { cell += ch + value[++i]; continue; }
    if (ch === "`") {
      let n = 1; while (value[i + n] === "`") n++;
      if (!ticks) ticks = n; else if (ticks === n) ticks = 0;
      cell += "`".repeat(n); i += n - 1; continue;
    }
    if (ch === "|" && !ticks) { cells.push(cell.trim()); cell = ""; } else cell += ch;
  }
  cells.push(cell.trim()); return cells;
}
function tableRule(line) {
  const cells = tableCells(line || ""); return cells.length > 0 && cells.every((x) => /^:?-{3,}:?$/.test(x));
}
// 复制只在显式点击后写剪贴板；权限不可用时选中文本，提供手动复制路径。
function codeBlock(target, text, language) {
  const block = el("div", "codeblock"), header = el("header"), pre = el("pre"), code = el("code", null, text);
  const copy = el("button", "copy-code"); copy.type = "button";
  const copyPath = "M9 8h11v13H9zM5 16H3V3h12v2";
  // 所有反馈保持图标；中文提示供悬浮和读屏使用，避免复制后按钮又变回文字。
  const showCopyState = (label, copied = false) => {
    copy.replaceChildren(outlineIcon(copied ? "m5 12 4 4L19 6" : copyPath));
    copy.title = label; copy.dataset.tooltip = label; copy.setAttribute("aria-label", label);
  };
  showCopyState("复制代码"); let resetTimer = null;
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(text); showCopyState("已复制", true); }
    catch (e) { const range = document.createRange(); range.selectNodeContents(code); const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range); showCopyState("已选中，请手动复制"); }
    clearTimeout(resetTimer); resetTimer = setTimeout(() => showCopyState("复制代码"), 2200);
  };
  header.append(el("span", null, language || "代码"), copy); pre.append(code); block.append(header, pre); target.append(block);
}
function renderBlocks(target, lines, depth = 0) {
  if (depth > 20) { target.append(el("p", null, lines.join("\n"))); return; }
  const listMatch = (line) => /^( *)([-+*]|\d+[.)])\s+(.*)$/.exec(line);
  const isRule = (line) => /^ {0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$/.test(line);
  const startsBlock = (i) => /^ {0,3}(?:#{1,6}\s|`{3,}|~{3,}|>)/.test(lines[i]) || listMatch(lines[i]) || isRule(lines[i]) || (i + 1 < lines.length && lines[i].includes("|") && tableRule(lines[i + 1]));
  for (let i = 0; i < lines.length;) {
    const line = lines[i]; if (!line.trim()) { i++; continue; }
    const fence = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      const body = [], marker = fence[1][0], size = fence[1].length; i++;
      while (i < lines.length && !(new RegExp("^ {0,3}" + marker + "{" + size + ",}\\s*$")).test(lines[i])) body.push(lines[i++]);
      if (i < lines.length) i++;
      codeBlock(target, body.join("\n"), fence[2].trim().split(/\s/)[0]); continue;
    }
    const heading = /^ {0,3}(#{1,6})\s+(.+?)\s*$/.exec(line);
    if (heading) { const h = el("h" + heading[1].length); renderInline(h, heading[2].replace(/\s+#+\s*$/, "")); target.append(h); i++; continue; }
    if (i + 1 < lines.length && /^ {0,3}(=+|-+)\s*$/.test(lines[i + 1]) && !listMatch(line) && !isRule(line)) {
      const h = el(lines[i + 1].trim()[0] === "=" ? "h1" : "h2"); renderInline(h, line.trim()); target.append(h); i += 2; continue;
    }
    if (isRule(line)) { target.append(el("hr")); i++; continue; }
    if (/^ {0,3}>/.test(line)) {
      const body = []; while (i < lines.length && /^ {0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^ {0,3}> ?/, ""));
      const quote = el("blockquote"); renderBlocks(quote, body, depth + 1); target.append(quote); continue;
    }
    if (line.includes("|") && i + 1 < lines.length && tableRule(lines[i + 1])) {
      const headers = tableCells(line), rules = tableCells(lines[i + 1]), wrapper = el("div", "table-scroll"), table = el("table"), head = el("thead"), body = el("tbody");
      wrapper.tabIndex = 0; wrapper.setAttribute("role", "region"); wrapper.setAttribute("aria-label", "表格，可横向滚动");
      const row = (values, tag) => { const tr = el("tr"); headers.forEach((_, k) => {
        const cell = el(tag); if (tag === "th") cell.scope = "col";
        if ((rules[k] || "").endsWith(":")) cell.className = rules[k].startsWith(":") ? "align-center" : "align-right";
        renderInline(cell, values[k] || ""); tr.append(cell);
      }); return tr; };
      head.append(row(headers, "th")); i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) body.append(row(tableCells(lines[i++]), "td"));
      table.append(head, body); wrapper.append(table); target.append(wrapper); continue;
    }
    const first = listMatch(line);
    if (first) {
      const ordered = /^\d/.test(first[2]), indent = first[1].length, list = el(ordered ? "ol" : "ul");
      if (ordered) list.start = parseInt(first[2], 10);
      while (i < lines.length) {
        const item = listMatch(lines[i]); if (!item || item[1].length !== indent || /^\d/.test(item[2]) !== ordered) break;
        const width = lines[i].length - item[3].length, body = [item[3]]; i++;
        while (i < lines.length) {
          const next = lines[i], nested = listMatch(next), leading = /^ */.exec(next)[0].length;
          if (nested && nested[1].length <= indent) break;
          if (next.trim() && leading <= indent && (startsBlock(i) || !lines[i - 1].trim())) break;
          if (!next.trim() && (i + 1 === lines.length || /^ */.exec(lines[i + 1])[0].length <= indent)) { i++; break; }
          body.push(next.slice(Math.min(width, leading))); i++;
        }
        const li = el("li"), task = /^\[([ xX])\]\s+/.exec(body[0]);
        if (task) { body[0] = body[0].slice(task[0].length); li.className = "task-item"; }
        renderBlocks(li, body, depth + 1);
        if (task) { const mark = el("span", "task-mark", task[1] === " " ? "☐" : "☑"); mark.setAttribute("aria-label", task[1] === " " ? "未完成" : "已完成"); (li.firstElementChild || li).prepend(mark); }
        list.append(li);
      }
      target.append(list); continue;
    }
    const paragraph = [line]; i++;
    while (i < lines.length && lines[i].trim() && !startsBlock(i) && !(i + 1 < lines.length && /^ {0,3}(=+|-+)\s*$/.test(lines[i + 1]))) paragraph.push(lines[i++]);
    const p = el("p"); renderInline(p, paragraph.join("\n")); target.append(p);
  }
}
function renderMarkdown(target, text) {
  // 先在脱离页面的片段中组装，再一次替换，避免组装期间把已显示回复清空或截短。
  const fragment = document.createDocumentFragment();
  renderBlocks(fragment, String(text || "").replace(/\r\n?/g, "\n").split("\n"));
  target.classList.add("prose"); target.replaceChildren(fragment);
}

export {
  renderMarkdown,
};

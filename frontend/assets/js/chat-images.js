import { $, el, outlineIcon } from "./dom.js";

const allowedTypes = new Set(["image/jpeg", "image/png", "image/webp"]);
const maxImages = 4, maxImageBytes = 5 * 1024 * 1024;
const emptyDraft = { files: [], reading: false, error: "" };
const drafts = new Map();

function imageDraft(tab) { return drafts.get(tab) ?? emptyDraft; }
function clearImageDraft(tab) { drafts.delete(tab); }
function hasImageDrafts() { return [...drafts.values()].some(draft => draft.reading || draft.files.length); }
function retainImageDrafts(tabs) {
  const active = new Set(tabs);
  for (const id of drafts.keys()) if (!active.has(id)) drafts.delete(id);
}

function moveImageDraft(from, to) {
  if (!drafts.has(from)) return;
  drafts.set(to, drafts.get(from));
  drafts.delete(from);
}

function setImageDraftError(tab, error) {
  if (drafts.has(tab)) drafts.set(tab, { ...drafts.get(tab), error });
}

function readDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reader.onabort = reject;
    reader.readAsDataURL(file);
  });
}

// 图片草稿归属选择时的会话；切换页面或关闭会话时，迟到的读取不能覆盖另一份草稿。
async function addChatImages(tab, files, onChange) {
  const previous = imageDraft(tab);
  if (previous.reading || !files.length) return;
  const count = previous.files.length + files.length;
  const total = [...previous.files, ...files].reduce((size, file) => size + file.size, 0);
  let error = "";
  if (files.some(file => !allowedTypes.has(file.type) || !file.size)) error = "请选择非空的 JPG、PNG 或 WebP 图片。";
  else if (count > maxImages) error = "每条消息最多添加 4 张图片。";
  else if (total > maxImageBytes) error = "每条消息的图片总大小不能超过 5 MiB。";
  if (error) {
    drafts.set(tab, { ...previous, error });
    onChange();
    return;
  }
  const reading = { ...previous, reading: true, error: "" };
  drafts.set(tab, reading);
  onChange();
  try {
    const selected = await Promise.all(files.map(async file => ({
      name: file.name, size: file.size, dataUrl: await readDataUrl(file),
    })));
    if (drafts.get(tab) === reading) drafts.set(tab, { ...emptyDraft, files: [...previous.files, ...selected] });
  } catch (_) {
    if (drafts.get(tab) === reading) drafts.set(tab, { ...previous, error: "图片读取失败，请重新添加。" });
  }
  onChange();
}

let displayedTab, displayedFiles;
// 流式响应也会同步输入控件。只在预览内容变化时重建，保留同一张图片的焦点。
function renderImageDraft(tab, visible, editable, supported, onChange) {
  const draft = imageDraft(tab), list = $("composer-images"), status = $("composer-image-status");
  const button = $("add-chat-images");
  button.hidden = !visible;
  button.disabled = !editable || !supported;
  list.hidden = !visible || !draft.files.length;
  if (tab !== displayedTab || draft.files !== displayedFiles) {
    displayedTab = tab;
    displayedFiles = draft.files;
    list.replaceChildren(...draft.files.map((file, index) => {
      const name = file.name || `图片 ${index + 1}`;
      const item = el("li", "composer-image"), picture = el("img"), remove = el("button", "composer-image-remove");
      picture.src = file.dataUrl;
      picture.alt = name;
      item.title = name;
      remove.type = "button";
      remove.setAttribute("aria-label", `移除${name}`);
      remove.append(outlineIcon("m7 7 10 10M17 7 7 17"));
      remove.onclick = () => {
        const current = imageDraft(tab);
        const files = current.files.filter(entry => entry !== file);
        if (files.length) drafts.set(tab, { ...emptyDraft, files });
        else clearImageDraft(tab);
        onChange();
        (list.children[Math.min(index, files.length - 1)]?.querySelector("button") || button).focus();
      };
      item.append(picture, remove);
      return item;
    }));
  }
  for (const remove of list.querySelectorAll("button")) remove.disabled = !editable;
  const message = draft.reading ? "正在读取图片…" : draft.error;
  status.hidden = !visible || !message;
  if (status.textContent !== message) status.textContent = message;
  status.classList.toggle("has-error", !!draft.error);
}

// 历史图片来自会话消息块。只把允许的光栅数据地址交给浏览器。
function renderMessageImages(parent, urls) {
  if (!Array.isArray(urls) || !urls.length) return;
  const list = el("div", "message-images");
  if (parent.textContent) list.classList.add("after-text");
  for (const url of urls) {
    if (typeof url !== "string" || !/^data:image\/(?:jpeg|png|webp);base64,/.test(url)) continue;
    const image = el("img");
    image.src = url;
    image.alt = `图片 ${list.childElementCount + 1}`;
    image.loading = "lazy";
    image.decoding = "async";
    list.append(image);
  }
  if (list.childElementCount) parent.append(list);
}

export {
  addChatImages, clearImageDraft, hasImageDrafts, imageDraft, moveImageDraft,
  renderImageDraft, renderMessageImages, retainImageDrafts, setImageDraftError,
};

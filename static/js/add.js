// Add box popover, file picker, window drag-and-drop, and clipboard paste
import { addFiles, failUpload } from "./tray.js";

const MAX_PASTE_TEXT = 1024 * 1024;
const MIME_EXT = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/webp": "webp",
};

const addBox = document.querySelector("#add-box");
const addInput = document.querySelector("#add-input");

let depth = 0;
let openedByDrag = false;

function closeBox() {
  openedByDrag = false;
  if (addBox?.matches(":popover-open")) addBox.hidePopover();
}

function pasteStamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
}

function normalizePastedFile(file) {
  if (!file.type.startsWith("image/") || (file.name && file.name !== "image.png")) return file;
  const ext = MIME_EXT[file.type] || file.type.slice(6).replace(/[^a-z0-9]/gi, "") || "png";
  return new File([file], `pasted-${pasteStamp()}.${ext}`, {
    type: file.type,
    lastModified: file.lastModified,
  });
}

addBox?.addEventListener("toggle", (e) => {
  if (e.newState === "closed") openedByDrag = false;
});

addInput?.addEventListener("change", () => {
  if (addInput.files?.length) addFiles(addInput.files);
  addInput.value = "";
  closeBox();
});

// dragenter and dragleave fire for every element crossed: count them to know when the files really left
addEventListener("dragenter", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  depth++;
  if (depth === 1 && addBox && !addBox.matches(":popover-open")) {
    openedByDrag = true;
    addBox.showPopover();
    // the focus ring on top of the drag highlight reads as a heavy border: the outline alone is enough
    addBox.querySelector("#add-input")?.blur();
  }
  document.body.classList.add("dragging");
});

addEventListener("dragleave", () => {
  if (!depth) return;
  depth--;
  if (!depth) {
    document.body.classList.remove("dragging");
    if (openedByDrag) closeBox();
  }
});

addEventListener("dragover", (e) => {
  if (e.dataTransfer?.types?.includes("Files")) e.preventDefault();
});

addEventListener("drop", (e) => {
  if (!e.dataTransfer?.types?.includes("Files")) return;
  e.preventDefault();
  depth = 0;
  document.body.classList.remove("dragging");
  closeBox();
  if (e.dataTransfer.files?.length) addFiles(e.dataTransfer.files);
});

document.addEventListener("paste", (e) => {
  if (e.defaultPrevented) return;
  const target = e.target instanceof Element ? e.target : e.target?.parentElement;
  if (target?.closest('input:not([type="file"]), textarea, [contenteditable]')) return;
  const cd = e.clipboardData;
  if (!cd) return;

  const files = cd.files?.length
    ? [...cd.files]
    : [...(cd.items ?? [])].filter((item) => item.kind === "file").map((item) => item.getAsFile()).filter(Boolean);
  if (files.length) {
    e.preventDefault();
    closeBox();
    addFiles(files.map(normalizePastedFile));
    return;
  }

  const text = cd.getData("text/plain");
  if (text.trim()) {
    e.preventDefault();
    closeBox();
    const blob = new Blob([text], { type: "text/plain" });
    if (blob.size > MAX_PASTE_TEXT) {
      failUpload("Text over 1 MB");
      return;
    }
    addFiles([new File([blob], `pasted-${pasteStamp()}.txt`, { type: "text/plain" })]);
  }
});

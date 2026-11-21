// viewer interactions: copy text, inline rename, plus Esc and empty-area click to close
import { announce } from "./lib.js";
import { editTitle } from "./rename.js";

export function initViewer(root, { close }) {
  const copyBtn = root.querySelector("[data-copy]");
  if (copyBtn) {
    let timer = 0;
    copyBtn.addEventListener("click", async () => {
      const text = copyBtn.parentElement.querySelector("pre")?.textContent ?? "";
      try {
        await navigator.clipboard.writeText(text);
        copyBtn.classList.add("is-done");
        announce("Copied");
        clearTimeout(timer);
        timer = setTimeout(() => copyBtn.classList.remove("is-done"), 1500);
      } catch {
        announce("Copy failed");
      }
    });
  }

  const renameBtn = root.querySelector("[data-rename]");
  const titleEl = root.querySelector("#title");
  const whenEl = root.querySelector(".when");
  if (renameBtn && titleEl) {
    renameBtn.addEventListener("click", () => {
      editTitle(titleEl, {
        id: root.dataset.id,
        button: renameBtn,
        onSave: (data) => {
          if (whenEl) whenEl.hidden = !data.title;
        },
      });
    });
  }

  // require pointerdown on the empty area too so dragging a text selection outside does not close
  const area = root.closest("dialog") || document;
  const stage = root.querySelector(".stage");
  const isEmpty = (target) =>
    target === root ||
    target === stage ||
    (!root.closest("dialog") && (target === document.body || target === document.documentElement));

  let downOnEmpty = false;
  area.addEventListener("pointerdown", (e) => {
    // let an open title input blur and save before allowing empty-area close
    downOnEmpty = e.button === 0 && isEmpty(e.target) && !root.querySelector(".title-input");
  });
  area.addEventListener("click", (e) => {
    if (downOnEmpty && isEmpty(e.target)) close();
    downOnEmpty = false;
  });
}

const standalone = document.querySelector("main.viewer");
if (standalone && !standalone.closest("dialog")) {
  const close = () => {
    location.href = standalone.dataset.back;
  };
  initViewer(standalone, { close });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) close();
  });
}

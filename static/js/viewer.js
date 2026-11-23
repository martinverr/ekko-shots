// viewer interactions: copy text, inline rename, delete, plus Esc and empty-area click to close
import { announce, send } from "./lib.js";
import { editTitle } from "./rename.js";
import { toast } from "./toast.js";

const areaControllers = new WeakMap();

export function initViewer(root, { close, onDelete, onRename } = {}) {
  const copyBtn = root.querySelector("[data-copy]");
  if (copyBtn) {
    let timer = 0;
    copyBtn.addEventListener("click", async () => {
      const text = (root.querySelector("aside.text pre") || root.querySelector(".stage-text pre"))?.textContent ?? "";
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
          onRename?.(data);
        },
      });
    });
  }

  const deleteBtn = root.querySelector("[data-delete]");
  if (deleteBtn) {
    deleteBtn.addEventListener("click", async () => {
      deleteBtn.disabled = true;
      const id = Number(root.dataset.id);
      const res = await send("POST", "/delete", { ids: [id] });
      if (!res.ok) {
        deleteBtn.disabled = false;
        toast(`Couldn't delete: ${res.error}`);
        return;
      }
      if (onDelete) {
        onDelete(res.data);
        return;
      }
      try {
        sessionStorage.setItem("shots.undo", JSON.stringify({ batch: res.data.batch, count: 1, ids: [id] }));
      } catch {
        // ignore storage errors when private mode blocks sessionStorage
      }
      location.href = root.dataset.back;
    });
  }

  // require pointerdown on the empty area too so dragging a text selection outside does not close
  const dialog = root.closest("dialog");
  const area = dialog || document;
  // replace any listeners left on a reused preview dialog from an earlier item
  areaControllers.get(area)?.abort();
  const ac = new AbortController();
  areaControllers.set(area, ac);

  const stage = root.querySelector(".stage");
  const isEmpty = (target) =>
    target === root ||
    target === stage ||
    (dialog ? target === dialog : target === document.body || target === document.documentElement);

  let downOnEmpty = false;
  area.addEventListener(
    "pointerdown",
    (e) => {
      // let an open title input blur and save before allowing empty-area close
      downOnEmpty = e.button === 0 && isEmpty(e.target) && !root.querySelector(".title-input");
    },
    { signal: ac.signal },
  );
  area.addEventListener(
    "click",
    (e) => {
      if (downOnEmpty && isEmpty(e.target)) close();
      downOnEmpty = false;
    },
    { signal: ac.signal },
  );
}

if (document.body?.dataset.page === "viewer") {
  const standalone = document.querySelector("main.viewer");
  if (standalone) {
    const close = () => {
      location.href = standalone.dataset.back;
    };
    initViewer(standalone, { close });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.defaultPrevented) close();
    });
  }
}

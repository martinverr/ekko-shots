// viewer interactions: copy text, inline rename, delete, restore, purge, plus Esc and empty-area click to close
import { announce, send, stash } from "./lib.js";
import { editTitle } from "./rename.js";
import { toast } from "./toast.js";

const areaControllers = new WeakMap();

export function bindPurge(btn, { onPurge, signal } = {}) {
  if (!btn) return { disarm: () => {} };
  const baseLabel = btn.getAttribute("aria-label");
  const dialog = btn.closest("dialog");
  let timer = 0;

  function disarm() {
    clearTimeout(timer);
    timer = 0;
    if (!btn.classList.contains("is-armed")) return;
    btn.classList.remove("is-armed");
    if (baseLabel === null) btn.removeAttribute("aria-label");
    else btn.setAttribute("aria-label", baseLabel);
  }

  btn.addEventListener(
    "click",
    () => {
      if (btn.disabled) return;
      if (btn.classList.contains("is-armed")) {
        disarm();
        onPurge?.();
        return;
      }
      btn.classList.add("is-armed");
      btn.setAttribute("aria-label", "Press again to delete forever");
      announce("Press again to delete forever");
      clearTimeout(timer);
      timer = setTimeout(disarm, 4000);
    },
    { signal },
  );

  document.addEventListener(
    "click",
    (e) => {
      if (btn.classList.contains("is-armed") && !btn.contains(e.target)) disarm();
    },
    { signal },
  );

  if (dialog) {
    // browsers fire cancel on the modal dialog on Esc, bypassing keydown preventDefault
    dialog.addEventListener(
      "cancel",
      () => {
        if (btn.classList.contains("is-armed")) disarm();
      },
      { signal },
    );
  } else {
    document.addEventListener(
      "keydown",
      (e) => {
        if (e.key === "Escape" && btn.classList.contains("is-armed")) {
          e.preventDefault();
          disarm();
        }
      },
      { capture: true, signal },
    );
  }

  signal?.addEventListener("abort", disarm);
  return { disarm };
}

export function initViewer(root, { close, onDelete, onRestore, onPurge, onRename } = {}) {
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

  // require pointerdown on the empty area too so dragging a text selection outside does not close
  const dialog = root.closest("dialog");
  const area = dialog || document;
  // replace any listeners left on a reused preview dialog from an earlier item
  areaControllers.get(area)?.abort();
  const ac = new AbortController();
  areaControllers.set(area, ac);

  const deleteBtn = root.querySelector("[data-delete]");
  const restoreBtn = root.querySelector("[data-restore]");
  const purgeBtn = root.querySelector("[data-purge]");
  const actionButtons = [deleteBtn, restoreBtn, purgeBtn].filter(Boolean);

  async function runAction({ url, failPrefix, onDone, stashKey, stashValue }) {
    for (const b of actionButtons) b.disabled = true;
    const id = Number(root.dataset.id);
    const res = await send("POST", url, { ids: [id] });
    if (!res.ok) {
      for (const b of actionButtons) b.disabled = false;
      toast(`${failPrefix}: ${res.error}`);
      return;
    }
    if (onDone) {
      onDone(res.data);
      return;
    }
    stash(stashKey, typeof stashValue === "function" ? stashValue(res.data, id) : stashValue);
    location.href = root.dataset.back;
  }

  deleteBtn?.addEventListener("click", () =>
    runAction({
      url: "/delete",
      failPrefix: "Couldn't delete",
      onDone: onDelete,
      stashKey: "shots.undo",
      stashValue: (data, id) => JSON.stringify({ batch: data.batch, count: 1, ids: [id] }),
    }),
  );

  restoreBtn?.addEventListener("click", () =>
    runAction({
      url: "/restore",
      failPrefix: "Couldn't restore",
      onDone: onRestore,
      stashKey: "shots.toast",
      stashValue: "Restored",
    }),
  );

  bindPurge(purgeBtn, {
    signal: ac.signal,
    onPurge: () =>
      runAction({
        url: "/purge",
        failPrefix: "Couldn't delete",
        onDone: onPurge,
        stashKey: "shots.toast",
        stashValue: "Deleted forever",
      }),
  });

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

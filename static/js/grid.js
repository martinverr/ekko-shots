// grid interactions: inline rename, selection mode, preview layer, and undo toast handoff
import { announce, refreshGrid, send } from "./lib.js";
import { editTitle } from "./rename.js";
import { homeDock, toast } from "./toast.js";
import { initViewer } from "./viewer.js";

const main = document.querySelector("main");
const preview = document.querySelector("#preview");
const bulk = document.querySelector("#bulk");
const bulkCount = bulk?.querySelector(".bulk-count");
const cancelBtn = bulk?.querySelector("[data-cancel]");
const allBtn = bulk?.querySelector("[data-all]");
const deleteBtn = bulk?.querySelector("[data-delete]");
const toastEl = document.querySelector("#toast");

const selected = new Set();
let lastToggledId = null;
let lastPointerType = "";
let suppressClickCell = null;
let suppressClickTimer = 0;
let deleting = false;

let previewOpener = null;
let previewNav = null;
let closeOptions = null;

function updateBulkBar() {
  if (!bulk) return;
  const n = selected.size;
  if (bulkCount) bulkCount.textContent = `${n} selected`;
  if (cancelBtn) cancelBtn.disabled = deleting;
  if (allBtn) allBtn.disabled = deleting;
  if (deleteBtn) deleteBtn.disabled = deleting || n === 0;
}

function setCellPicked(cell, picked) {
  const id = cell?.dataset.id;
  if (!id) return;
  if (picked) selected.add(id);
  else selected.delete(id);
  cell.classList.toggle("is-picked", picked);
  cell.querySelector(".pick")?.setAttribute("aria-checked", String(picked));
  lastToggledId = id;
}

function enterSelection(id) {
  if (!main || !bulk || main.classList.contains("is-selecting")) return;
  const targetCell = main.querySelector(`.cell[data-id="${id}"]`);
  if (!targetCell) return;

  selected.clear();
  deleting = false;
  main.classList.add("is-selecting");
  for (const cell of main.querySelectorAll(".cell")) {
    cell.classList.remove("is-picked");
    const pick = cell.querySelector(".pick");
    if (pick) {
      pick.hidden = false;
      pick.setAttribute("aria-checked", "false");
    }
    cell.querySelector(".cell-link")?.setAttribute("tabindex", "-1");
  }
  setCellPicked(targetCell, true);
  updateBulkBar();
  // bulk and toast share one grid cell in the dock
  if (toastEl) toastEl.hidden = true;
  homeDock();
  bulk.hidden = false;
  history.pushState({ selecting: true }, "");
  targetCell.querySelector(".pick")?.focus({ preventScroll: true });
}

let keepScroll = null;

function leaveSelection({ refocus = true, pop = true } = {}) {
  if (!main?.classList.contains("is-selecting")) return;
  const targetId = lastToggledId;
  lastToggledId = null;
  deleting = false;
  selected.clear();
  main.classList.remove("is-selecting");
  for (const cell of main.querySelectorAll(".cell")) {
    cell.classList.remove("is-picked");
    const pick = cell.querySelector(".pick");
    if (pick) {
      pick.hidden = true;
      pick.setAttribute("aria-checked", "false");
    }
    cell.querySelector(".cell-link")?.removeAttribute("tabindex");
  }
  if (bulk) bulk.hidden = true;
  if (pop && history.state?.selecting) {
    // going back to the mode's entry would restore the scroll it was entered at
    keepScroll = scrollY;
    history.back();
  }
  if (refocus && targetId) {
    main.querySelector(`.cell[data-id="${targetId}"] .cell-link`)?.focus({ preventScroll: true });
  }
}

async function deleteSelected() {
  if (deleting || !selected.size) return;
  deleting = true;
  updateBulkBar();
  const ids = [...selected].map(Number);
  const res = await send("POST", "/delete", { ids });
  if (!res.ok) {
    deleting = false;
    updateBulkBar();
    toast(`Couldn't delete: ${res.error}`);
    return;
  }

  const deleted = res.data?.deleted ?? ids;
  for (const id of deleted) {
    main?.querySelector(`.cell[data-id="${id}"]`)?.classList.add("is-leaving");
  }
  await new Promise((resolve) => setTimeout(resolve, 160));
  const refreshed = await refreshGrid();
  if (!refreshed) {
    try {
      sessionStorage.setItem(
        "shots.undo",
        JSON.stringify({ batch: res.data.batch, count: deleted.length, ids: deleted }),
      );
    } catch {
      // ignore storage errors when private mode blocks sessionStorage
    }
    location.reload();
    return;
  }

  const focusInBar = bulk?.contains(document.activeElement);
  leaveSelection({ refocus: false, pop: true });
  showUndoToast(res.data.batch, deleted.length, deleted);
  if (focusInBar) toastEl?.querySelector(".toast-action")?.focus();
}

function hidePreview() {
  previewNav?.abort();
  previewNav = null;
  const opts = closeOptions;
  closeOptions = null;
  document.documentElement.classList.remove("is-previewing");
  if (preview?.open) preview.close();
  homeDock();
  const opener = previewOpener;
  previewOpener = null;
  if ((opts?.refocus ?? true) && opener?.isConnected) opener.focus({ preventScroll: true });
  opts?.resolve?.();
}

function closePreview({ refocus = true } = {}) {
  if (!preview?.open) return Promise.resolve();
  if (history.state?.preview) {
    return new Promise((resolve) => {
      closeOptions = { refocus, resolve };
      history.back();
    });
  }
  closeOptions = { refocus };
  hidePreview();
  return Promise.resolve();
}

async function openPreview(url, { push = false, replace = false, opener = null } = {}) {
  if (!preview) {
    location.href = url;
    return;
  }
  previewNav?.abort();
  const ac = new AbortController();
  previewNav = ac;

  let res;
  try {
    res = await fetch(url, { redirect: "manual", signal: ac.signal });
  } catch (err) {
    if (err.name === "AbortError") return;
    toast("Couldn't open preview");
    return;
  }
  if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400)) {
    location.href = url;
    return;
  }
  if (!res.ok) {
    toast(`Couldn't open preview (${res.status})`);
    return;
  }

  const html = await res.text();
  if (ac.signal.aborted) return;
  const doc = new DOMParser().parseFromString(html, "text/html");
  const viewer = doc.querySelector("main.viewer");
  if (!viewer) {
    toast("Couldn't open preview");
    return;
  }

  const content = document.importNode(viewer, true);
  const id = Number(content.dataset.id);
  const wasOpen = preview.open;

  if (push) history.pushState({ preview: id }, "", url);
  else if (replace) history.replaceState({ preview: id }, "", url);

  previewOpener = opener || main?.querySelector(`.cell[data-id="${id}"] .cell-link`) || previewOpener;
  preview.classList.toggle("is-swapping", wasOpen);
  // swap only the viewer: the dock may be living inside the dialog
  const current = preview.querySelector("main.viewer");
  if (current) current.replaceWith(content);
  else preview.prepend(content);
  document.documentElement.classList.add("is-previewing");
  if (!wasOpen) {
    preview.showModal();
    homeDock();
  }
  content.querySelector(".close")?.focus();

  initViewer(content, {
    close: () => closePreview(),
    onRename: (data) => {
      const cap = document.querySelector(`#cap-${id}`);
      if (!cap) return;
      cap.dataset.title = data.title;
      cap.textContent = data.title || cap.dataset.fallback || data.caption;
    },
    onDelete: async (data) => {
      // wait for history.back() to restore the grid URL before refreshGrid fetches location.href
      await closePreview({ refocus: false });
      if (!(await refreshGrid())) location.reload();
      showUndoToast(data.batch, data.deleted.length, data.deleted);
    },
  });
}

main?.addEventListener("pointerdown", (e) => {
  lastPointerType = e.pointerType;
  suppressClickCell = null;
  clearTimeout(suppressClickTimer);
});

main?.addEventListener("contextmenu", (e) => {
  const link = e.target.closest(".cell-link");
  if (!link || lastPointerType !== "touch") return;
  e.preventDefault();
  if (main.classList.contains("is-selecting")) return;
  const cell = link.closest(".cell");
  if (!cell?.dataset.id) return;
  // long-press relies on Android firing contextmenu, add a 500 ms timer if an iPhone ever uses it
  suppressClickCell = cell.dataset.id;
  suppressClickTimer = setTimeout(() => {
    suppressClickCell = null;
  }, 400);
  enterSelection(cell.dataset.id);
  navigator.vibrate?.(10);
});

main?.addEventListener("auxclick", (e) => {
  if (main.classList.contains("is-selecting") && e.target.closest(".cell-link")) {
    e.preventDefault();
  }
});

main?.addEventListener("click", (e) => {
  const selectBtn = e.target.closest("[data-select]");
  if (selectBtn) {
    const cell = selectBtn.closest(".cell");
    if (cell?.dataset.id) enterSelection(cell.dataset.id);
    return;
  }
  const renameBtn = e.target.closest("[data-rename]");
  if (renameBtn) {
    if (main.classList.contains("is-selecting")) return;
    const cell = renameBtn.closest(".cell");
    const caption = cell?.querySelector(".caption");
    if (!cell || !caption) return;
    editTitle(caption, { id: cell.dataset.id, button: renameBtn });
    return;
  }
  if (main.classList.contains("is-selecting")) {
    const cell = e.target.closest(".cell");
    if (!cell) return;
    if (e.target.closest(".cell-link")) e.preventDefault();
    if (suppressClickCell && suppressClickCell === cell.dataset.id) {
      suppressClickCell = null;
      return;
    }
    if (!deleting && cell.dataset.id) setCellPicked(cell, !selected.has(cell.dataset.id));
    updateBulkBar();
    return;
  }
  const link = e.target.closest(".cell-link");
  if (!link) return;
  if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.defaultPrevented) return;
  e.preventDefault();
  openPreview(link.getAttribute("href"), { push: true, opener: link });
});

bulk?.addEventListener("click", (e) => {
  if (deleting) return;
  if (e.target.closest("[data-cancel]")) {
    leaveSelection({ refocus: true, pop: true });
    return;
  }
  if (e.target.closest("[data-all]")) {
    for (const cell of main?.querySelectorAll(".cell") ?? []) {
      setCellPicked(cell, true);
    }
    updateBulkBar();
    return;
  }
  if (e.target.closest("[data-delete]")) {
    deleteSelected();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || preview?.open || deleting) return;
  if (!main?.classList.contains("is-selecting")) return;
  e.preventDefault();
  leaveSelection({ refocus: true, pop: true });
});

preview?.addEventListener("click", (e) => {
  if (e.target.closest(".close")) {
    e.preventDefault();
    closePreview();
  }
});

preview?.addEventListener("cancel", (e) => {
  e.preventDefault();
  closePreview();
});

preview?.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
  if (e.target.closest("input, textarea, [contenteditable]")) return;
  const links = [...(main?.querySelectorAll(".cell-link") ?? [])];
  const currentId = preview.querySelector("main.viewer")?.dataset.id;
  const idx = links.findIndex((a) => a.closest(".cell")?.dataset.id === currentId);
  const next = links[idx + (e.key === "ArrowRight" ? 1 : -1)];
  if (idx === -1 || !next) return;
  e.preventDefault();
  openPreview(next.getAttribute("href"), { replace: true, opener: next });
});

window.addEventListener("popstate", (e) => {
  if (e.state?.preview) {
    openPreview(`${location.pathname}${location.search}`, {
      opener: main?.querySelector(`.cell[data-id="${e.state.preview}"] .cell-link`),
    });
  } else if (preview?.open) {
    hidePreview();
  }
  if (!e.state?.selecting && main?.classList.contains("is-selecting")) {
    leaveSelection({ refocus: true, pop: false });
  }
  if (keepScroll !== null) {
    const y = keepScroll;
    keepScroll = null;
    requestAnimationFrame(() => scrollTo({ top: y, behavior: "instant" }));
  }
});

async function undoDelete(batch, count, ids) {
  const res = await send("POST", "/restore", { batch });
  if (!res.ok) {
    toast(`Couldn't restore: ${res.error}`);
    return;
  }
  // restored on the server either way: if the grid cannot be refetched, reload it
  if (!(await refreshGrid(ids))) location.reload();
  announce(`${count} restored`);
}

function showUndoToast(batch, count, ids) {
  toast(`${count} deleted`, {
    action: "Undo",
    ms: 10000,
    onAction: () => undoDelete(batch, count, ids),
  });
}

let pendingUndo = "";
try {
  pendingUndo = sessionStorage.getItem("shots.undo") || "";
  if (pendingUndo) sessionStorage.removeItem("shots.undo");
} catch {
  // ignore storage errors when private mode blocks sessionStorage
}
if (pendingUndo) {
  try {
    const { batch, count, ids } = JSON.parse(pendingUndo);
    if (batch && count) {
      showUndoToast(batch, count, Array.isArray(ids) ? ids : []);
    }
  } catch {
    // ignore malformed undo payload
  }
}

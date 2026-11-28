// grid interactions: inline rename, selection mode, trash actions, and undo toast handoff
import { announce, refreshGrid, send, stash, unstash, wait } from "./lib.js";
import { openPreview } from "./preview.js";
import { editTitle } from "./rename.js";
import { homeDock, toast } from "./toast.js";
import { bindPurge } from "./viewer.js";

const main = document.querySelector("main");
const preview = document.querySelector("#preview");
const bulk = document.querySelector("#bulk");
const bulkCount = bulk?.querySelector(".bulk-count");
const cancelBtn = bulk?.querySelector("[data-cancel]");
const allBtn = bulk?.querySelector("[data-all]");
const deleteBtn = bulk?.querySelector("[data-delete]");
const restoreBtn = bulk?.querySelector("[data-restore]");
const purgeBtn = bulk?.querySelector("[data-purge]");
const toastEl = document.querySelector("#toast");

const selected = new Set();
let lastToggledId = null;
let lastPointerType = "";
let suppressClickCell = null;
let suppressClickTimer = 0;
let busy = false;
let keepScroll = null;

const purgeArm = bindPurge(purgeBtn, {
  onPurge: () =>
    runBulkAction({
      url: "/purge",
      failPrefix: "Couldn't delete",
      onSuccess: (res, ids) => {
        toast(`${res.data?.purged ?? ids.length} deleted forever`);
      },
      onReloadFallback: (res, ids) => `${res.data?.purged ?? ids.length} deleted forever`,
    }),
});

function updateBulkBar() {
  if (!bulk) return;
  const n = selected.size;
  if (n === 0 || busy) purgeArm.disarm();
  if (bulkCount) bulkCount.textContent = `${n} selected`;
  if (cancelBtn) cancelBtn.disabled = busy;
  if (allBtn) allBtn.disabled = busy;
  if (deleteBtn) deleteBtn.disabled = busy || n === 0;
  if (restoreBtn) restoreBtn.disabled = busy || n === 0;
  if (purgeBtn) purgeBtn.disabled = busy || n === 0;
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
  busy = false;
  purgeArm.disarm();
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

function leaveSelection({ refocus = true, pop = true } = {}) {
  if (!main?.classList.contains("is-selecting")) return;
  const targetId = lastToggledId;
  lastToggledId = null;
  busy = false;
  purgeArm.disarm();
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

async function runBulkAction({ url, failPrefix, getIds, onSuccess, onReloadFallback }) {
  if (busy || !selected.size) return;
  busy = true;
  updateBulkBar();
  const ids = [...selected].map(Number);
  const res = await send("POST", url, { ids });
  if (!res.ok) {
    busy = false;
    updateBulkBar();
    toast(`${failPrefix}: ${res.error}`);
    return;
  }

  const affected = getIds ? getIds(res, ids) : ids;
  for (const id of affected) {
    main?.querySelector(`.cell[data-id="${id}"]`)?.classList.add("is-leaving");
  }
  await wait(160);
  const refreshed = await refreshGrid();
  if (!refreshed) {
    const msg = onReloadFallback?.(res, affected);
    if (msg) stash("shots.toast", msg);
    location.reload();
    return;
  }

  const focusInBar = bulk?.contains(document.activeElement);
  leaveSelection({ refocus: false, pop: true });
  onSuccess(res, affected, focusInBar);
}

function deleteSelected() {
  return runBulkAction({
    url: "/delete",
    failPrefix: "Couldn't delete",
    getIds: (res, ids) => res.data?.deleted ?? ids,
    onSuccess: (res, deleted, focusInBar) => {
      showUndoToast(res.data.batch, deleted.length, deleted);
      if (focusInBar) toastEl?.querySelector(".toast-action")?.focus();
    },
    onReloadFallback: (res, deleted) => {
      stash("shots.undo", JSON.stringify({ batch: res.data.batch, count: deleted.length, ids: deleted }));
      return "";
    },
  });
}

function restoreSelected() {
  return runBulkAction({
    url: "/restore",
    failPrefix: "Couldn't restore",
    onSuccess: (res, ids) => {
      toast(`${res.data?.restored ?? ids.length} restored`);
    },
    onReloadFallback: (res, ids) => `${res.data?.restored ?? ids.length} restored`,
  });
}

async function restoreCell(cell, button) {
  const id = Number(cell.dataset.id);
  if (!id || button.disabled) return;
  button.disabled = true;
  const res = await send("POST", "/restore", { ids: [id] });
  if (!res.ok) {
    button.disabled = false;
    toast(`Couldn't restore: ${res.error}`);
    return;
  }
  cell.classList.add("is-leaving");
  await wait(160);
  if (!(await refreshGrid())) {
    stash("shots.toast", "Restored");
    location.reload();
    return;
  }
  toast("Restored");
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
  const restoreCellBtn = e.target.closest("[data-restore]");
  if (restoreCellBtn) {
    if (main.classList.contains("is-selecting")) return;
    const cell = restoreCellBtn.closest(".cell");
    if (cell) restoreCell(cell, restoreCellBtn);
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
    if (!busy && cell.dataset.id) setCellPicked(cell, !selected.has(cell.dataset.id));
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
  if (busy) return;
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
    return;
  }
  if (e.target.closest("[data-restore]")) {
    restoreSelected();
  }
});

document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || preview?.open || busy) return;
  if (!main?.classList.contains("is-selecting")) return;
  e.preventDefault();
  leaveSelection({ refocus: true, pop: true });
});

window.addEventListener("popstate", (e) => {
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

export function showUndoToast(batch, count, ids) {
  toast(`${count} deleted`, {
    action: "Undo",
    ms: 10000,
    onAction: () => undoDelete(batch, count, ids),
  });
}

const pendingUndo = unstash("shots.undo");
const pendingToast = unstash("shots.toast");
if (pendingUndo) {
  try {
    const { batch, count, ids } = JSON.parse(pendingUndo);
    if (batch && count) {
      showUndoToast(batch, count, Array.isArray(ids) ? ids : []);
    }
  } catch {
    // ignore malformed undo payload
  }
} else if (pendingToast) {
  toast(pendingToast);
}

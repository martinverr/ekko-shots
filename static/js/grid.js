// grid interactions: inline rename, preview layer over the grid, and undo toast handoff
import { announce, refreshGrid, send } from "./lib.js";
import { editTitle } from "./rename.js";
import { homeDock, toast } from "./toast.js";
import { initViewer } from "./viewer.js";

const main = document.querySelector("main");
const preview = document.querySelector("#preview");

let previewOpener = null;
let previewNav = null;
let closeOptions = null;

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

main?.addEventListener("click", (e) => {
  const button = e.target.closest("[data-rename]");
  if (button) {
    const cell = button.closest(".cell");
    const caption = cell?.querySelector(".caption");
    if (!cell || !caption) return;
    editTitle(caption, { id: cell.dataset.id, button });
    return;
  }
  const link = e.target.closest(".cell-link");
  if (!link || main.classList.contains("is-selecting")) return;
  if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.defaultPrevented) return;
  e.preventDefault();
  openPreview(link.getAttribute("href"), { push: true, opener: link });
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

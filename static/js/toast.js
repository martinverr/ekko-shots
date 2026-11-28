// single dock toast with optional action and auto-hide paused on hover, focus, or hidden tab
import { announce, pausable } from "./lib.js";

const dock = document.querySelector("#dock");
const toastEl = document.querySelector("#toast");
const textEl = toastEl?.querySelector(".toast-text");
const actionBtn = toastEl?.querySelector(".toast-action");

let currentAction = null;
const autoHide = pausable(toastEl, hide);

// a modal dialog makes everything outside it inert, so the dock lives inside the open one
export function homeDock() {
  if (!dock?.showPopover) return;
  const home = document.querySelector("dialog:modal") || document.body;
  // a hide and show replays the entrance of everything in the dock: only when it must move or rise
  if (home === document.body && dock.parentElement === home && dock.matches(":popover-open")) return;
  try {
    // re-showing puts the dock above any open modal dialog in the top layer
    if (dock.matches(":popover-open")) dock.hidePopover();
    if (dock.parentElement !== home) home.append(dock);
    dock.showPopover();
  } catch {
    // ignore if unsupported
  }
}

const raiseDock = homeDock;

function hide() {
  currentAction = null;
  if (toastEl) toastEl.hidden = true;
  autoHide.stop();
}

raiseDock();

actionBtn?.addEventListener("click", () => {
  const fn = currentAction;
  hide();
  fn?.();
});

export function toast(text, { action, onAction, ms = 5000 } = {}) {
  if (!toastEl || !textEl || !actionBtn) return;
  textEl.textContent = text;
  if (action) {
    actionBtn.textContent = action;
    actionBtn.hidden = false;
    currentAction = onAction ?? null;
  } else {
    actionBtn.hidden = true;
    actionBtn.textContent = "";
    currentAction = null;
  }
  raiseDock();
  toastEl.hidden = false;
  announce(text);
  autoHide.start(ms);
}

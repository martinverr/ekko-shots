// single dock toast with optional action and auto-hide paused on hover, focus, or hidden tab
import { announce } from "./lib.js";

const dock = document.querySelector("#dock");
const toastEl = document.querySelector("#toast");
const textEl = toastEl?.querySelector(".toast-text");
const actionBtn = toastEl?.querySelector(".toast-action");

let timer = 0;
let remaining = 0;
let startedAt = 0;
let hovered = false;
let focused = false;
let currentAction = null;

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
  clearTimeout(timer);
  timer = 0;
  hovered = false;
  focused = false;
  currentAction = null;
  if (toastEl) toastEl.hidden = true;
}

function startTimer() {
  clearTimeout(timer);
  timer = 0;
  if (remaining <= 0 || hovered || focused || document.hidden) return;
  startedAt = Date.now();
  timer = setTimeout(hide, remaining);
}

function pauseTimer() {
  if (!timer) return;
  clearTimeout(timer);
  timer = 0;
  remaining = Math.max(0, remaining - (Date.now() - startedAt));
}

raiseDock();

if (toastEl) {
  toastEl.addEventListener("pointerenter", () => {
    hovered = true;
    pauseTimer();
  });
  toastEl.addEventListener("pointerleave", () => {
    hovered = false;
    startTimer();
  });
  toastEl.addEventListener("focusin", () => {
    focused = true;
    pauseTimer();
  });
  toastEl.addEventListener("focusout", (e) => {
    if (!toastEl.contains(e.relatedTarget)) {
      focused = false;
      startTimer();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pauseTimer();
    else startTimer();
  });
}

actionBtn?.addEventListener("click", () => {
  const fn = currentAction;
  hide();
  fn?.();
});

export function toast(text, { action, onAction, ms = 5000 } = {}) {
  if (!toastEl || !textEl || !actionBtn) return;
  clearTimeout(timer);
  timer = 0;
  remaining = ms;
  startedAt = 0;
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
  startTimer();
}

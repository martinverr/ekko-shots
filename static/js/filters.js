// left-edge file-type filter panel with hover dwell, pinned button mode, and touch drawer scrim
const root = document.documentElement;
const main = document.querySelector("main");
const panel = document.querySelector("#filters");
const btn = document.querySelector(".filter-btn");
const scrim = document.querySelector(".filters-scrim");
const finePointer = matchMedia("(hover: hover) and (pointer: fine)");

let mode = null; // null | "edge" | "pinned"
let openTimer = 0;
let closeTimer = 0;

function clearOpenTimer() {
  if (!openTimer) return;
  clearTimeout(openTimer);
  openTimer = 0;
}

function clearCloseTimer() {
  if (!closeTimer) return;
  clearTimeout(closeTimer);
  closeTimer = 0;
}

function clearTimers() {
  clearOpenTimer();
  clearCloseTimer();
}

function isBlocked() {
  return root.classList.contains("is-previewing") || main?.classList.contains("is-selecting");
}

function open(nextMode) {
  if (!panel || !btn || isBlocked()) return;
  clearTimers();
  mode = nextMode;
  panel.inert = false;
  panel.classList.add("is-open");
  btn.setAttribute("aria-expanded", "true");
  if (scrim) scrim.hidden = nextMode !== "pinned";
  if (nextMode === "pinned") {
    const current = panel.querySelector('[aria-current="page"]') || panel.querySelector(".filter");
    current?.focus({ preventScroll: true });
  }
}

function close({ refocus = false } = {}) {
  if (!panel || !btn) return;
  clearTimers();
  mode = null;
  panel.classList.remove("is-open");
  btn.setAttribute("aria-expanded", "false");
  if (scrim) scrim.hidden = true;
  if (refocus) {
    btn.focus({ preventScroll: true });
  } else if (panel.contains(document.activeElement)) {
    // drop :focus-within when closing by pointer or scrim so the panel does not stay pinned open
    document.activeElement.blur();
  }
  // closed, the panel leaves the tab order: with JavaScript the bar button is the way in
  panel.inert = true;
}

if (panel && btn) {
  // without JavaScript nothing sets this, so Tab still reaches the entries through :focus-within
  panel.inert = true;
  btn.addEventListener("click", () => {
    if (mode === "pinned") close();
    else open("pinned");
  });

  panel.addEventListener("click", (e) => {
    if (e.target.closest(".filter")) close();
  });

  scrim?.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    close();
  });

  document.addEventListener(
    "pointermove",
    (e) => {
      if (!finePointer.matches || e.pointerType === "touch") return;
      if (isBlocked() || e.buttons !== 0 || mode === "pinned") {
        clearOpenTimer();
        return;
      }
      if (mode === null) {
        if (e.clientX < 32) {
          if (!openTimer) {
            openTimer = setTimeout(() => {
              openTimer = 0;
              if (!isBlocked() && mode === null) open("edge");
            }, 80);
          }
        } else {
          clearOpenTimer();
        }
        return;
      }
      if (mode === "edge") {
        const right = panel.getBoundingClientRect().right;
        const inZone = panel.contains(e.target) || e.clientX < right + 48;
        if (inZone) {
          clearCloseTimer();
        } else if (!closeTimer) {
          closeTimer = setTimeout(() => {
            closeTimer = 0;
            if (mode === "edge") close();
          }, 400);
        }
      }
    },
    { passive: true },
  );

  root.addEventListener("pointerleave", () => {
    clearOpenTimer();
    if (mode === "edge" && !closeTimer) {
      closeTimer = setTimeout(() => {
        closeTimer = 0;
        if (mode === "edge") close();
      }, 400);
    }
  });

  document.addEventListener("pointerdown", (e) => {
    if (mode !== "pinned" && !panel.matches(":focus-within")) return;
    if (panel.contains(e.target) || btn.contains(e.target) || scrim?.contains(e.target)) return;
    close();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || isBlocked()) return;
    if (mode === null && !panel.matches(":focus-within")) return;
    e.preventDefault();
    close({ refocus: true });
  });

  window.addEventListener("pagehide", () => {
    if (mode !== null) close();
  });

  const closeWhenBlocked = () => {
    if (!isBlocked()) return;
    clearTimers();
    if (mode !== null) close();
  };
  const observer = new MutationObserver(closeWhenBlocked);
  observer.observe(root, { attributeFilter: ["class"] });
  if (main) observer.observe(main, { attributeFilter: ["class"] });
}

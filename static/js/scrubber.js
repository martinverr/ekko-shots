// right-edge month scrubber: scroll thumb, month jump labels, and dock clearance
const root = document.documentElement;
const nav = document.querySelector(".scrubber");
const thumb = nav?.querySelector(".scrub-thumb");
const nowEl = nav?.querySelector(".scrub-now");
const list = nav?.querySelector(".scrub-months");
const bar = document.querySelector(".bar");
const dock = document.querySelector("#dock");
const finePointer = matchMedia("(hover: hover) and (pointer: fine)");

let nearTimer = 0;
let movingTimer = 0;
let rafId = 0;
let dragging = false;

function isPreviewing() {
  return root.classList.contains("is-previewing");
}

function getHeadings() {
  return [...document.querySelectorAll("#results .month")];
}

function shortMonth(heading) {
  const parts = heading.textContent.trim().split(/\s+/);
  return parts.length >= 2 ? `${parts[0].slice(0, 3)} ${parts[1]}` : heading.textContent.trim();
}

function clearNearTimer() {
  if (!nearTimer) return;
  clearTimeout(nearTimer);
  nearTimer = 0;
}

function clearMovingTimer() {
  if (!movingTimer) return;
  clearTimeout(movingTimer);
  movingTimer = 0;
}

function clearTimers() {
  clearNearTimer();
  clearMovingTimer();
}

function scheduleHideMoving() {
  clearMovingTimer();
  movingTimer = setTimeout(() => {
    movingTimer = 0;
    nav?.classList.remove("is-moving");
  }, 1000);
}

function syncMonths(headings) {
  if (!list) return;
  const wanted = [];
  const seen = new Set();
  for (const h of headings) {
    if (!h.id || seen.has(h.id)) continue;
    seen.add(h.id);
    wanted.push({ id: h.id, short: shortMonth(h) });
  }
  const existing = [...list.querySelectorAll("a")];
  if (
    existing.length === wanted.length &&
    existing.every((a, i) => a.getAttribute("href") === `#${wanted[i].id}`)
  ) {
    return;
  }
  const byHref = new Map(existing.map((a) => [a.getAttribute("href"), a.textContent]));
  list.textContent = "";
  for (const m of wanted) {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.href = `#${m.id}`;
    a.textContent = byHref.get(`#${m.id}`) || m.short;
    li.append(a);
    list.append(li);
  }
}

function updatePosition(headings = getHeadings()) {
  if (!nav || nav.hidden || !thumb) return;
  const maxScroll = Math.max(0, root.scrollHeight - window.innerHeight);
  const ratio = maxScroll > 0 ? Math.min(1, Math.max(0, window.scrollY / maxScroll)) : 0;
  const maxThumbY = Math.max(0, nav.clientHeight - 40);
  thumb.style.transform = `translateY(${ratio * maxThumbY}px)`;

  if (nowEl && headings.length) {
    // headings sit at 96 px after an anchor jump (scroll-margin-top), just below the 80 px bar
    const cutoff = (bar ? bar.getBoundingClientRect().bottom : 80) + 24;
    let active = headings[0];
    for (const h of headings) {
      if (h.getBoundingClientRect().top <= cutoff) active = h;
      else break;
    }
    const href = `#${active.id}`;
    const labelEl = [...(list?.querySelectorAll("a") ?? [])].find((a) => a.getAttribute("href") === href);
    const label = labelEl?.textContent || shortMonth(active);
    if (nowEl.textContent !== label) nowEl.textContent = label;
  } else if (nowEl) {
    nowEl.textContent = "";
  }
}

function scheduleUpdate() {
  if (rafId) return;
  rafId = requestAnimationFrame(() => {
    rafId = 0;
    updatePosition();
  });
}

function layoutLabels(headings) {
  if (!nav || nav.hidden || !list) return;
  const railHeight = nav.clientHeight;
  const docHeight = root.scrollHeight;
  if (railHeight <= 0 || docHeight <= 0) return;

  const byId = new Map(headings.map((h) => [h.id, h]));
  let prevY = -Infinity;
  for (const li of list.children) {
    const href = li.querySelector("a")?.getAttribute("href") || "";
    const heading = href.startsWith("#") ? byId.get(href.slice(1)) : null;
    if (!heading) {
      li.hidden = true;
      continue;
    }
    const docTop = heading.getBoundingClientRect().top + window.scrollY;
    const rawY = (docTop / docHeight) * railHeight;
    const y = Math.min(Math.max(0, railHeight - 24), Math.max(0, rawY));
    if (y - prevY < 24) {
      li.hidden = true;
    } else {
      li.hidden = false;
      li.style.top = `${y}px`;
      prevY = y;
    }
  }
}

function measure() {
  if (!nav || isPreviewing()) return;
  const headings = getHeadings();
  syncMonths(headings);
  const active = headings.length >= 2 || root.scrollHeight > window.innerHeight * 2;
  nav.hidden = !active;
  root.classList.toggle("has-scrubber", active);
  if (!active) {
    clearTimers();
    nav.classList.remove("is-near", "is-moving");
    return;
  }
  layoutLabels(headings);
  updatePosition(headings);
}

function updateDockHeight() {
  if (!dock) return;
  const showing = dock.querySelector("#bulk:not([hidden]), #toast:not([hidden]), #tray:not([hidden])");
  const h = showing ? Math.round(dock.getBoundingClientRect().height) : 0;
  root.style.setProperty("--dock-h", h > 0 ? `${h + 8}px` : "0px");
}

function scrollToPointer(clientY) {
  if (!nav) return;
  const rect = nav.getBoundingClientRect();
  if (rect.height <= 0) return;
  const ratio = Math.min(1, Math.max(0, (clientY - rect.top) / rect.height));
  const maxScroll = Math.max(0, root.scrollHeight - window.innerHeight);
  window.scrollTo({ top: ratio * maxScroll, behavior: "instant" });
}

if (nav) {
  if (dock) {
    new ResizeObserver(updateDockHeight).observe(dock);
  }
  new ResizeObserver(() => {
    if (nav.hidden || isPreviewing()) return;
    const headings = getHeadings();
    layoutLabels(headings);
    updatePosition(headings);
  }).observe(nav);

  window.addEventListener(
    "scroll",
    () => {
      if (nav.hidden || isPreviewing()) return;
      scheduleUpdate();
      nav.classList.add("is-moving");
      if (!dragging) scheduleHideMoving();
    },
    { passive: true },
  );

  document.addEventListener(
    "pointermove",
    (e) => {
      if (nav.hidden || isPreviewing()) return;
      if (!finePointer.matches || e.pointerType === "touch") return;
      if (dragging || e.buttons !== 0) return;
      const inZone = e.clientX > window.innerWidth - 72 || (nav.classList.contains("is-near") && nav.contains(e.target));
      if (inZone) {
        clearNearTimer();
        nav.classList.add("is-near");
      } else if (nav.classList.contains("is-near") && !nearTimer) {
        nearTimer = setTimeout(() => {
          nearTimer = 0;
          nav.classList.remove("is-near");
        }, 300);
      }
    },
    { passive: true },
  );

  root.addEventListener("pointerleave", () => {
    if (!nav.classList.contains("is-near") || nearTimer) return;
    nearTimer = setTimeout(() => {
      nearTimer = 0;
      nav.classList.remove("is-near");
    }, 300);
  });

  nav.addEventListener("pointerdown", (e) => {
    if (nav.hidden || isPreviewing()) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if (!e.target.closest(".scrub-track, .scrub-thumb")) return;
    e.preventDefault();
    dragging = true;
    clearMovingTimer();
    nav.classList.add("is-moving");
    nav.setPointerCapture?.(e.pointerId);
    scrollToPointer(e.clientY);
  });

  nav.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    scrollToPointer(e.clientY);
  });

  const stopDrag = (e) => {
    if (!dragging) return;
    dragging = false;
    if (e?.pointerId !== undefined && nav.hasPointerCapture?.(e.pointerId)) {
      nav.releasePointerCapture(e.pointerId);
    }
    scheduleHideMoving();
  };
  nav.addEventListener("pointerup", stopDrag);
  nav.addEventListener("pointercancel", stopDrag);

  list?.addEventListener("click", (e) => {
    const link = e.target.closest("a");
    // drop focus after a pointer click so :focus-within does not keep the rail open once the pointer leaves
    if (link && e.detail > 0) link.blur();
  });

  new MutationObserver(() => {
    const previewing = isPreviewing();
    nav.inert = previewing;
    if (previewing) {
      dragging = false;
      clearTimers();
      nav.classList.remove("is-near", "is-moving");
    } else {
      updateDockHeight();
      measure();
    }
  }).observe(root, { attributeFilter: ["class"] });

  window.addEventListener("resize", measure);
  window.addEventListener("load", measure);
  document.addEventListener("grid:changed", measure);

  updateDockHeight();
  measure();
}

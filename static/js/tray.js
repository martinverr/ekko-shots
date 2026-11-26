// upload queue, progress, status polling, and dock tray
import { announce, refreshGrid } from "./lib.js";
import { homeDock } from "./toast.js";

const READING_KEY = "shots.reading";
const POLL_MS = 2000;
const STALE_MS = 15 * 60 * 1000;
const HIDE_MS = 6000;
const REFRESH_DEBOUNCE_MS = 1000;
const STATUS_BATCH = 60;

const trayEl = document.querySelector("#tray");
const sumEl = trayEl?.querySelector(".tray-sum");
const collapseBtn = trayEl?.querySelector("[data-collapse]");
const closeBtn = trayEl?.querySelector("[data-close]");
const rowsEl = trayEl?.querySelector("#tray-rows");
const rowTpl = document.querySelector("#t-tray-row");

const items = [];
const uploadQueue = [];

let uploading = false;
let waveTotal = 0;
let lastPhase = "";

let pollTimer = 0;
let polling = false;

let hideTimer = 0;
let hideRemaining = 0;
let hideStartedAt = 0;
let hovered = false;
let focused = false;

let refreshTimer = 0;
const pendingRefreshIds = [];

function guessKind(file) {
  const type = (file.type || "").toLowerCase();
  const name = (file.name || "").toLowerCase();
  if (type === "application/pdf" || name.endsWith(".pdf")) return "pdf";
  if (type.startsWith("text/") || name.endsWith(".txt") || name.endsWith(".md")) return "text";
  return "image";
}

function isUnfilteredFirstPage() {
  const params = new URLSearchParams(location.search);
  const q = (params.get("q") || "").trim();
  const page = Number(params.get("page") || "1");
  const kind = params.get("kind");
  const inParam = params.get("in");
  return !q && !(page > 1) && !["image", "text", "pdf"].includes(kind) && inParam !== "trash";
}

function saveReading() {
  const reading = items
    .filter((it) => it.state === "reading" && it.path)
    .map((it) => ({
      path: it.path,
      name: it.name,
      kind: it.kind,
      restored: it.restored,
      startedAt: it.startedAt,
    }));
  try {
    if (reading.length) sessionStorage.setItem(READING_KEY, JSON.stringify(reading));
    else sessionStorage.removeItem(READING_KEY);
  } catch {
    // ignore storage errors when private mode blocks sessionStorage
  }
}

function showTray() {
  if (!trayEl) return;
  trayEl.hidden = false;
  homeDock();
}

function setCollapsed(collapsed) {
  if (!rowsEl || !collapseBtn) return;
  rowsEl.hidden = collapsed;
  collapseBtn.setAttribute("aria-expanded", String(!collapsed));
  const label = collapsed ? "Show list" : "Hide list";
  collapseBtn.setAttribute("aria-label", label);
  collapseBtn.dataset.tip = label;
}

function createRow({ name, kind }) {
  const frag = rowTpl.content.cloneNode(true);
  const li = frag.querySelector("li");
  const link = li.querySelector(".tray-row");
  const img = li.querySelector(".tray-pv img");
  const nameEl = li.querySelector(".tray-name");
  const stateEl = li.querySelector(".tray-state");
  const bar = li.querySelector(".tray-progress i");

  link.dataset.kind = kind;
  nameEl.textContent = name;
  stateEl.textContent = "Waiting";
  img.addEventListener("error", () => {
    img.hidden = true;
  });

  rowsEl.append(li);
  const item = {
    li,
    link,
    img,
    nameEl,
    stateEl,
    bar,
    file: null,
    name,
    kind,
    path: null,
    id: null,
    lines: 0,
    restored: false,
    startedAt: 0,
    state: "queued",
    error: "",
  };
  items.push(item);
  return item;
}

function setState(item, state, text) {
  item.state = state;
  item.link.dataset.state = state;
  item.stateEl.textContent = text;
}

function setUploading(item, pct = 0) {
  item.link.removeAttribute("href");
  item.bar.style.transform = `scaleX(${pct / 100})`;
  setState(item, "uploading", `${pct}%`);
}

function setReading(item, startedAt = Date.now()) {
  item.link.removeAttribute("href");
  item.startedAt = startedAt;
  setState(item, "reading", "Reading text…");
}

function setDone(item, { id, kind, lines }) {
  item.id = id;
  if (kind) {
    item.kind = kind;
    item.link.dataset.kind = kind;
  }
  item.lines = lines;
  item.link.href = `/s/${id}`;
  if (item.kind === "image") {
    item.img.src = `/thumb/${id}`;
    item.img.hidden = false;
  } else {
    item.img.hidden = true;
  }
  let label;
  if (item.restored) label = "Restored from trash";
  else if (item.kind === "image") label = "Ready";
  else if (lines === 0) label = "No text found";
  else label = `${lines} ${lines === 1 ? "line" : "lines"}`;
  setState(item, "done", label);
}

function setUnreadable(item, id) {
  item.id = id;
  item.link.removeAttribute("href");
  setState(item, "unreadable", item.kind === "pdf" ? "Couldn't read this PDF" : "Couldn't read this image");
}

function setFailed(item, reason) {
  item.error = reason || "Upload failed, check the connection";
  item.link.removeAttribute("href");
  setState(item, "failed", item.error);
}

function setStale(item) {
  item.link.removeAttribute("href");
  setState(item, "stale", "Not read yet");
}

function setSummary(lead, rest = "") {
  if (!sumEl) return;
  sumEl.textContent = lead;
  if (rest) {
    const span = document.createElement("span");
    span.textContent = rest;
    sumEl.append(span);
  }
}

function clearHideTimer() {
  clearTimeout(hideTimer);
  hideTimer = 0;
}

function startHideTimer() {
  clearHideTimer();
  if (hideRemaining <= 0 || hovered || focused || document.hidden) return;
  hideStartedAt = Date.now();
  hideTimer = setTimeout(closeTray, hideRemaining);
}

function pauseHideTimer() {
  if (!hideTimer) return;
  clearHideTimer();
  hideRemaining = Math.max(0, hideRemaining - (Date.now() - hideStartedAt));
}

// only reachable with nothing in flight (the × is hidden while busy), so no poll is left without an owner
function closeTray() {
  clearHideTimer();
  hideRemaining = 0;
  clearTimeout(pollTimer);
  pollTimer = 0;
  hovered = false;
  focused = false;
  lastPhase = "";
  waveTotal = 0;
  items.length = 0;
  if (rowsEl) rowsEl.textContent = "";
  if (trayEl) trayEl.hidden = true;
  setCollapsed(false);
  saveReading();
}

function updateUI({ announcePhase = true } = {}) {
  let queued = 0;
  let activeUpload = 0;
  let reading = 0;
  let done = 0;
  let unreadable = 0;
  let failed = 0;
  let stale = 0;

  for (const it of items) {
    if (it.state === "queued") queued++;
    else if (it.state === "uploading") activeUpload++;
    else if (it.state === "reading") reading++;
    else if (it.state === "done") done++;
    else if (it.state === "unreadable") unreadable++;
    else if (it.state === "failed") failed++;
    else if (it.state === "stale") stale++;
  }

  const busy = queued + activeUpload + reading > 0;
  if (closeBtn) closeBtn.hidden = busy;

  let phase;
  if (queued + activeUpload > 0) {
    phase = "uploading";
    const index = Math.max(1, waveTotal - queued);
    setSummary("Uploading ", `${index} of ${waveTotal}`);
  } else {
    waveTotal = 0;
    if (reading > 0) {
      phase = "reading";
      setSummary("Reading", ` · ${reading} left`);
    } else {
      phase = "settled";
      const ok = done + unreadable;
      setSummary(`${ok} added`, failed ? `, ${failed} failed` : "");
    }
  }

  if (announcePhase && phase !== lastPhase && sumEl) {
    lastPhase = phase;
    announce(sumEl.textContent);
  } else if (!announcePhase) {
    lastPhase = phase;
  }

  const canAutoHide = !busy && items.length > 0 && failed === 0 && unreadable === 0 && stale === 0;
  if (canAutoHide) {
    if (!hideTimer && hideRemaining === 0) {
      hideRemaining = HIDE_MS;
      startHideTimer();
    }
  } else {
    clearHideTimer();
    hideRemaining = 0;
  }
}

function scheduleGridRefresh(id) {
  if (!isUnfilteredFirstPage()) return;
  pendingRefreshIds.push(id);
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    refreshTimer = 0;
    const ids = pendingRefreshIds.splice(0);
    if (!ids.length || !isUnfilteredFirstPage()) return;
    if (document.querySelector("main")?.classList.contains("is-selecting")) return;
    refreshGrid(ids);
  }, REFRESH_DEBOUNCE_MS);
}

function schedulePoll(delay = POLL_MS) {
  if (pollTimer) return;
  pollTimer = setTimeout(() => {
    pollTimer = 0;
    pollStatus();
  }, delay);
}

async function pollStatus() {
  if (polling) return;
  const now = Date.now();
  let changed = false;

  for (const it of items) {
    if (it.state === "reading" && now - it.startedAt >= STALE_MS) {
      setStale(it);
      changed = true;
    }
  }

  const reading = items.filter((it) => it.state === "reading" && it.path);
  if (!reading.length) {
    if (changed) {
      saveReading();
      updateUI();
    }
    return;
  }

  polling = true;
  try {
    for (let i = 0; i < reading.length; i += STATUS_BATCH) {
      const slice = reading.slice(i, i + STATUS_BATCH);
      const qs = slice.map((it) => `path=${encodeURIComponent(it.path)}`).join("&");
      let res;
      try {
        res = await fetch(`/status?${qs}`, { redirect: "manual" });
      } catch {
        continue;
      }
      if (!res.ok) continue;
      const data = await res.json().catch(() => null);
      if (!data?.items) continue;

      for (const entry of data.items) {
        const matches = reading.filter((it) => it.path === entry.path && it.state === "reading");
        for (const it of matches) {
          if (entry.state === "read") {
            setDone(it, entry);
            scheduleGridRefresh(entry.id);
            changed = true;
          } else if (entry.state === "unreadable") {
            setUnreadable(it, entry.id);
            changed = true;
          }
        }
      }
    }
  } finally {
    polling = false;
  }

  if (changed) {
    saveReading();
    updateUI();
  }
  if (items.some((it) => it.state === "reading")) schedulePoll(POLL_MS);
}

function uploadOne(item) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/upload");
    xhr.setRequestHeader("X-Filename", encodeURIComponent(item.file.name || "screenshot"));

    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable || e.total <= 0) return;
      const ratio = Math.min(1, Math.max(0, e.loaded / e.total));
      item.bar.style.transform = `scaleX(${ratio})`;
      item.stateEl.textContent = `${Math.round(ratio * 100)}%`;
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const data = JSON.parse(xhr.responseText);
          if (data?.path) {
            resolve({ ok: true, data });
            return;
          }
        } catch {
          // fall through to error handling
        }
      }
      if (xhr.responseURL) {
        try {
          if (new URL(xhr.responseURL).origin !== location.origin) {
            resolve({ ok: false, error: "Sign-in expired, reload the page" });
            return;
          }
        } catch {
          // ignore malformed URL
        }
      }
      // an error page can be long: keep the row and its announcement readable
      const msg = (xhr.responseText || "").trim().slice(0, 120);
      resolve({ ok: false, error: msg || `Upload failed (${xhr.status})` });
    };

    xhr.onerror = () => resolve({ ok: false, error: "Upload failed, check the connection" });
    xhr.onabort = () => resolve({ ok: false, error: "Upload failed, check the connection" });
    xhr.send(item.file);
  });
}

async function processQueue() {
  if (uploading) return;
  uploading = true;
  try {
    while (uploadQueue.length) {
      const item = uploadQueue.shift();
      setUploading(item, 0);
      updateUI();
      const res = await uploadOne(item);
      item.file = null;
      if (res.ok) {
        const { name, path, kind, restored } = res.data;
        item.name = name || item.name;
        item.nameEl.textContent = item.name;
        item.path = path;
        item.kind = kind || item.kind;
        item.link.dataset.kind = item.kind;
        item.restored = Boolean(restored);
        setReading(item);
        saveReading();
        updateUI();
        if (item.restored) pollStatus();
        else schedulePoll(POLL_MS);
      } else {
        setFailed(item, res.error);
        updateUI();
      }
    }
  } finally {
    uploading = false;
    updateUI();
  }
}

export function addFiles(files) {
  const list = [...files];
  if (!list.length || !trayEl || !rowsEl || !rowTpl) return;
  waveTotal += list.length;
  for (const file of list) {
    const item = createRow({ name: file.name || "screenshot", kind: guessKind(file) });
    item.file = file;
    uploadQueue.push(item);
  }
  showTray();
  updateUI();
  processQueue();
}

export function failUpload(reason, name = "Pasted text") {
  if (!trayEl || !rowsEl || !rowTpl) return;
  const item = createRow({ name, kind: "text" });
  setFailed(item, reason);
  showTray();
  updateUI();
}

if (trayEl) {
  collapseBtn?.addEventListener("click", () => {
    setCollapsed(!rowsEl.hidden);
  });
  closeBtn?.addEventListener("click", closeTray);
  trayEl.addEventListener("pointerenter", () => {
    hovered = true;
    pauseHideTimer();
  });
  trayEl.addEventListener("pointerleave", () => {
    hovered = false;
    startHideTimer();
  });
  trayEl.addEventListener("focusin", () => {
    focused = true;
    pauseHideTimer();
  });
  trayEl.addEventListener("focusout", (e) => {
    if (!trayEl.contains(e.relatedTarget)) {
      focused = false;
      startHideTimer();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pauseHideTimer();
    else startHideTimer();
  });
  window.addEventListener("beforeunload", (e) => {
    if (items.some((it) => it.state === "queued" || it.state === "uploading")) {
      e.preventDefault();
    }
  });

  // resume polling for files that finished uploading before navigating away
  let saved = "";
  try {
    saved = sessionStorage.getItem(READING_KEY) || "";
  } catch {
    saved = "";
  }
  if (saved) {
    try {
      const parsed = JSON.parse(saved);
      if (Array.isArray(parsed) && parsed.length && rowsEl && rowTpl) {
        for (const entry of parsed) {
          if (!entry?.path) continue;
          const item = createRow({ name: entry.name || entry.path, kind: entry.kind || "image" });
          item.path = entry.path;
          item.restored = Boolean(entry.restored);
          setReading(item, typeof entry.startedAt === "number" ? entry.startedAt : Date.now());
        }
        if (items.length) {
          showTray();
          updateUI({ announcePhase: false });
          pollStatus();
        }
      }
    } catch {
      saveReading();
    }
  }
}

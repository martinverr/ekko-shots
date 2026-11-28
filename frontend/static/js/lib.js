// shared fetch, storage, timer, grid refresh, and screen-reader helpers

export function announce(text) {
  const el = document.querySelector("#announce");
  if (!el) return;
  el.textContent = "";
  // wait one frame so repeated messages still re-announce
  requestAnimationFrame(() => {
    el.textContent = text;
  });
}

export function stash(key, value) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    // ignore storage errors when private mode blocks sessionStorage
  }
}

export function unstash(key) {
  try {
    const value = sessionStorage.getItem(key);
    if (value !== null) sessionStorage.removeItem(key);
    return value || "";
  } catch {
    return "";
  }
}

export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function timer() {
  let id = 0;
  return {
    set(fn, ms) {
      if (id) return;
      id = setTimeout(() => {
        id = 0;
        fn();
      }, ms);
    },
    clear() {
      if (!id) return;
      clearTimeout(id);
      id = 0;
    },
  };
}

export function pausable(el, onDone) {
  if (!el) return { start() {}, stop() {}, get active() { return false; } };
  let id = 0;
  let remaining = 0;
  let startedAt = 0;
  let hovered = false;
  let focused = false;

  function resume() {
    clearTimeout(id);
    id = 0;
    if (remaining <= 0 || hovered || focused || document.hidden) return;
    startedAt = Date.now();
    id = setTimeout(() => {
      id = 0;
      remaining = 0;
      hovered = false;
      focused = false;
      onDone();
    }, remaining);
  }

  function pause() {
    if (!id) return;
    clearTimeout(id);
    id = 0;
    remaining = Math.max(0, remaining - (Date.now() - startedAt));
  }

  function stop() {
    clearTimeout(id);
    id = 0;
    remaining = 0;
    startedAt = 0;
    if (el.hidden) {
      hovered = false;
      focused = false;
    }
  }

  el.addEventListener("pointerenter", () => {
    hovered = true;
    pause();
  });
  el.addEventListener("pointerleave", () => {
    hovered = false;
    resume();
  });
  el.addEventListener("focusin", () => {
    focused = true;
    pause();
  });
  el.addEventListener("focusout", (e) => {
    if (!el.contains(e.relatedTarget)) {
      focused = false;
      resume();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pause();
    else resume();
  });

  return {
    start(ms) {
      clearTimeout(id);
      id = 0;
      remaining = ms;
      startedAt = 0;
      resume();
    },
    stop,
    get active() {
      return Boolean(id || remaining > 0);
    },
  };
}

export async function send(method, url, body) {
  let res;
  try {
    res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      redirect: "manual",
    });
  } catch {
    return { ok: false, status: 0, data: null, error: "Network error" };
  }
  if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400)) {
    return { ok: false, status: 0, data: null, error: "Sign-in expired, reload the page" };
  }
  if (!res.ok) {
    const text = (await res.text().catch(() => "")).trim();
    return { ok: false, status: res.status, data: null, error: text || `Error ${res.status}` };
  }
  const data = await res.json().catch(() => null);
  return { ok: true, status: res.status, data, error: "" };
}

export async function refreshGrid(newIds = []) {
  const current = document.querySelector("#results");
  if (!current) return false;
  let res;
  try {
    res = await fetch(location.href, { redirect: "manual" });
  } catch {
    return false;
  }
  if (res.type === "opaqueredirect" || (res.status >= 300 && res.status < 400) || !res.ok) {
    return false;
  }
  const html = await res.text();
  const doc = new DOMParser().parseFromString(html, "text/html");
  const next = doc.querySelector("#results");
  if (!next) return false;
  const fresh = document.importNode(next, true);
  current.replaceWith(fresh);
  if (newIds.length) {
    const ids = new Set(newIds.map(String));
    for (const cell of fresh.querySelectorAll(".cell")) {
      if (ids.has(cell.dataset.id)) cell.classList.add("is-new");
    }
  }
  document.dispatchEvent(new Event("grid:changed"));
  return true;
}

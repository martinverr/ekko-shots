// shared fetch and screen-reader announcement helpers

export function announce(text) {
  const el = document.querySelector("#announce");
  if (!el) return;
  el.textContent = "";
  // wait one frame so repeated messages still re-announce
  requestAnimationFrame(() => {
    el.textContent = text;
  });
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

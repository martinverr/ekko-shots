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

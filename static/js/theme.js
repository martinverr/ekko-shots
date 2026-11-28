// light/dark toggle backed by a cookie so SSR renders without a flash
const root = document.documentElement;
const button = document.querySelector("#theme");
const dark = matchMedia("(prefers-color-scheme: dark)");

const current = () => root.dataset.theme || (dark.matches ? "dark" : "light");

if (button) {
  if (!root.dataset.theme) button.setAttribute("aria-pressed", String(dark.matches));
  button.addEventListener("click", () => {
    const next = current() === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    button.setAttribute("aria-pressed", String(next === "dark"));
    const secure = location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `theme=${next}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
  });
}

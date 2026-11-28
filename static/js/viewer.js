// viewer interactions: copy text, plus Esc and empty-area click to close

export function initViewer(root, { close }) {
  const copyBtn = root.querySelector("[data-copy]");
  if (copyBtn) {
    let timer = 0;
    copyBtn.addEventListener("click", async () => {
      const text = copyBtn.parentElement.querySelector("pre")?.textContent ?? "";
      try {
        await navigator.clipboard.writeText(text);
        copyBtn.classList.add("is-done");
        clearTimeout(timer);
        timer = setTimeout(() => copyBtn.classList.remove("is-done"), 1500);
      } catch {
        // announce("Copy failed") lands with lib.js in task 5
      }
    });
  }

  // require pointerdown on the empty area too so dragging a text selection outside does not close
  const area = root.closest("dialog") || document;
  const stage = root.querySelector(".stage");
  const isEmpty = (target) =>
    target === root ||
    target === stage ||
    (!root.closest("dialog") && (target === document.body || target === document.documentElement));

  let downOnEmpty = false;
  area.addEventListener("pointerdown", (e) => {
    downOnEmpty = e.button === 0 && isEmpty(e.target);
  });
  area.addEventListener("click", (e) => {
    if (downOnEmpty && isEmpty(e.target)) close();
    downOnEmpty = false;
  });
}

const standalone = document.querySelector("main.viewer");
if (standalone && !standalone.closest("dialog")) {
  const close = () => {
    location.href = standalone.dataset.back;
  };
  initViewer(standalone, { close });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !e.defaultPrevented) close();
  });
}

// inline title editor shared by grid captions and the viewer heading
import { send } from "./lib.js";
import { toast } from "./toast.js";

export function editTitle(el, { id, button, onSave } = {}) {
  if (el.hidden) return;
  const current = el.dataset.title ?? "";
  const input = document.createElement("input");
  input.className = "title-input";
  input.type = "text";
  input.maxLength = 120;
  input.setAttribute("aria-label", "Title");
  input.value = current;
  input.placeholder = el.dataset.fallback ?? "";

  el.hidden = true;
  el.after(input);
  input.focus();
  input.select();

  let closed = false;
  let saving = false;

  function close(refocus) {
    if (closed) return;
    closed = true;
    input.remove();
    el.hidden = false;
    if (refocus) button?.focus();
  }

  async function save(refocus) {
    if (closed || saving) return;
    if (input.value === current) {
      close(refocus);
      return;
    }
    saving = true;
    input.readOnly = true;
    const res = await send("POST", `/title/${id}`, { title: input.value });
    if (!res.ok) {
      saving = false;
      input.readOnly = false;
      toast(`Couldn't rename: ${res.error}`);
      input.focus();
      return;
    }
    el.textContent = res.data.caption;
    el.dataset.title = res.data.title;
    onSave?.(res.data);
    close(refocus);
  }

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      save(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      close(true);
    }
  });

  input.addEventListener("blur", () => {
    save(false);
  });
}

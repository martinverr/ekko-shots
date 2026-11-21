// grid interactions: inline rename from the cell pencil button
import { editTitle } from "./rename.js";

const main = document.querySelector("main");

main?.addEventListener("click", (e) => {
  const button = e.target.closest("[data-rename]");
  if (!button) return;
  const cell = button.closest(".cell");
  const caption = cell?.querySelector(".caption");
  if (!cell || !caption) return;
  editTitle(caption, { id: cell.dataset.id, button });
});

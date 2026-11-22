// grid interactions: inline rename from the cell pencil button and undo toast handoff
import { announce, refreshGrid, send } from "./lib.js";
import { editTitle } from "./rename.js";
import { toast } from "./toast.js";

const main = document.querySelector("main");

main?.addEventListener("click", (e) => {
  const button = e.target.closest("[data-rename]");
  if (!button) return;
  const cell = button.closest(".cell");
  const caption = cell?.querySelector(".caption");
  if (!cell || !caption) return;
  editTitle(caption, { id: cell.dataset.id, button });
});

async function undoDelete(batch, count, ids) {
  const res = await send("POST", "/restore", { batch });
  if (!res.ok) {
    toast(`Couldn't restore: ${res.error}`);
    return;
  }
  // restored on the server either way: if the grid cannot be refetched, reload it
  if (!(await refreshGrid(ids))) location.reload();
  announce(`${count} restored`);
}

let pendingUndo = "";
try {
  pendingUndo = sessionStorage.getItem("shots.undo") || "";
  if (pendingUndo) sessionStorage.removeItem("shots.undo");
} catch {
  // ignore storage errors when private mode blocks sessionStorage
}
if (pendingUndo) {
  try {
    const { batch, count, ids } = JSON.parse(pendingUndo);
    if (batch && count) {
      const restoredIds = Array.isArray(ids) ? ids : [];
      toast(`${count} deleted`, {
        action: "Undo",
        ms: 10000,
        onAction: () => undoDelete(batch, count, restoredIds),
      });
    }
  } catch {
    // ignore malformed undo payload
  }
}

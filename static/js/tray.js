// upload queue and status notifications
import { toast } from "./toast.js";

const queue = [];
let running = false;

async function processQueue() {
  if (running) return;
  running = true;
  let added = 0;
  let failed = 0;
  try {
    while (queue.length) {
      const file = queue.shift();
      const res = await fetch("/upload", {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name) },
        body: file,
        redirect: "manual",
      }).catch(() => null);
      if (res?.ok) added++;
      else failed++;
    }
  } finally {
    running = false;
  }
  toast(`${added} added${failed ? `, ${failed} failed` : ""}`);
}

export function addFiles(files) {
  const list = [...files];
  if (!list.length) return;
  queue.push(...list);
  processQueue();
}

export function failUpload(reason) {
  toast(reason);
}

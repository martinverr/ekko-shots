// adds screenshots from this computer: the Add button, or files dropped anywhere on the page
const input = document.querySelector("#add");
const status = document.querySelector("#status");

async function add(files) {
  const images = [...files].filter((file) => /^image\/(png|jpeg|webp)$/.test(file.type));
  status.hidden = false;
  if (!images.length) {
    status.textContent = "Only PNG, JPEG or WebP images can be added.";
    return;
  }
  let added = 0;
  for (const [i, file] of images.entries()) {
    status.textContent = `Adding ${i + 1} of ${images.length}…`;
    const response = await fetch("/upload", {
      method: "POST",
      headers: { "X-Filename": encodeURIComponent(file.name) },
      body: file,
    }).catch(() => null);
    if (response?.ok) added++;
  }
  const refused = images.length - added;
  status.textContent = `${added} added${refused ? `, ${refused} refused` : ""}. They show up here once read, in about a minute.`;
}

input.addEventListener("change", () => {
  add(input.files);
  input.value = "";
});

// dragenter and dragleave fire for every element crossed: count them to know when the files really left
let depth = 0;
addEventListener("dragenter", (event) => {
  if (!event.dataTransfer.types.includes("Files")) return;
  depth++;
  document.body.classList.add("dragging");
});
addEventListener("dragleave", () => {
  depth = Math.max(0, depth - 1);
  if (!depth) document.body.classList.remove("dragging");
});
addEventListener("dragover", (event) => event.preventDefault());
addEventListener("drop", (event) => {
  event.preventDefault();
  depth = 0;
  document.body.classList.remove("dragging");
  add(event.dataTransfer.files);
});

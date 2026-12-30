export const $ = id => document.getElementById(id);
export const el = (tag, text, style) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (style) node.className = style;
  return node;
};
const icons = {
  down: "m6 9 6 6 6-6",
  up: "M12 20V4m-7 7 7-7 7 7",
  stop: "M6 6h12v12H6z",
  plus: "M12 5v14M5 12h14",
  chart: "M4 3v17h17M9 15v-5m5 5V5m5 10v-3",
  new: "M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M17 4l3 3m-10 6-.5 3.5L13 16l8-8a2.1 2.1 0 0 0-3-3Z",
  x: "M6 6l12 12M6 18 18 6",
  model: "m12 2 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 17l9 5 9-5",
  check: "M21 11v1a9 9 0 1 1-5-8M9 11l3 3 9-10",
  calendar: "M5 5h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2ZM7 3v4m10-4v4M3 10h18M7 14h2m3 0h2M7 17h2",
  refresh: "M3 11a9 9 0 0 1 15-6l3 3M21 3v5h-5m5 5a9 9 0 0 1-15 6l-3-3m0 5v-5h5",
  done: "M5 12l4 4 10-10",
  running: "M21 12a9 9 0 1 1-9-9",
  error: "M12 8v5m0 3h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
};
export function icon(name, node = el("i")) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", icons[name]);
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.append(path);
  node.replaceChildren(svg);
  return node;
}
for (const node of document.querySelectorAll("[data-icon]")) icon(node.dataset.icon, node);
for (const b of document.querySelectorAll("[data-close]")) b.onclick = () => b.closest("dialog").close();
export const open = node => { if (!node.open) node.showModal(); };
export function confirmAction(title, message, action, detail = "") {
  const dialog = $("confirm");
  $("confirmTitle").textContent = title;
  $("confirmText").textContent = message;
  $("allow").textContent = action;
  $("decline").textContent = "Cancel";
  $("detail").hidden = !detail;
  $("detail").textContent = detail;
  dialog.returnValue = "";
  return new Promise(resolve => {
    $("allow").onclick = () => dialog.close("allow");
    $("decline").onclick = () => dialog.close("cancel");
    dialog.onclose = () => {
      $("detail").textContent = $("confirmText").textContent = "";
      resolve(dialog.returnValue === "allow");
    };
    open(dialog);
    $("decline").focus();
  });
}

/* Small DOM helpers. No framework: the page is a handful of lists and a log,
 * and the heavy rendering (Markdown, highlighting) already happened on the
 * server. Text always goes in through textContent; the only innerHTML is HTML
 * the server built. */

export function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "html") node.innerHTML = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "style") node.setAttribute("style", value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of [].concat(children)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function bytes(size) {
  if (size === null || size === undefined) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} kB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const DATE = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short" });

/** A timestamp as a lab notebook would write it: a time today, a date before. */
export function when(stamp) {
  if (!stamp) return "—";
  const date = typeof stamp === "number" ? new Date(stamp * 1000) : new Date(stamp);
  if (Number.isNaN(date.getTime())) return "—";
  const today = new Date();
  const sameDay = date.toDateString() === today.toDateString();
  return sameDay ? TIME.format(date) : `${DATE.format(date)} ${TIME.format(date)}`;
}

export function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

/* ------------------------------------------------------------------ toast -- */
let toastTimer = null;

export function toast(message, kind = "") {
  document.querySelectorAll(".toast").forEach((node) => node.remove());
  const node = el("div", { class: `toast ${kind}`.trim(), text: message });
  document.body.append(node);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => node.remove(), 4200);
}

/* ----------------------------------------------------------------- dialog -- */
const dialog = () => document.getElementById("dialog");

function openDialog(head, body, buttons) {
  const node = dialog();
  clear(node);
  node.append(
    el("div", { class: "d-head", text: head }),
    el("div", { class: "d-body" }, body),
    el("div", { class: "d-foot" }, buttons),
  );
  node.showModal();
  return node;
}

/** Yes/no, with the real consequence spelled out in the body. */
export function confirmDialog({ title, body, confirm = "Delete", danger = true }) {
  return new Promise((resolve) => {
    const close = (answer) => { dialog().close(); resolve(answer); };
    const node = openDialog(title, [].concat(body).map((line) => el("p", { text: line })), [
      el("button", { class: "btn", text: "Cancel", onclick: () => close(false) }),
      el("button", {
        class: danger ? "btn danger" : "btn primary",
        text: confirm,
        onclick: () => close(true),
      }),
    ]);
    node.addEventListener("close", () => resolve(false), { once: true });
  });
}

/** One line of text, for renaming. Resolves to null when cancelled. */
export function promptDialog({ title, label, value = "", confirm = "Save" }) {
  return new Promise((resolve) => {
    const input = el("input", { value, spellcheck: "false" });
    const close = (answer) => { dialog().close(); resolve(answer); };
    const node = openDialog(title, [el("div", { text: label }), input], [
      el("button", { class: "btn", text: "Cancel", onclick: () => close(null) }),
      el("button", { class: "btn primary", text: confirm, onclick: () => close(input.value.trim() || null) }),
    ]);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); close(input.value.trim() || null); }
    });
    node.addEventListener("close", () => resolve(null), { once: true });
    input.focus();
    input.select();
  });
}

/** A panel of facts (Setup): no form, nothing to submit. */
export function infoDialog(title, content) {
  const close = () => dialog().close();
  openDialog(title, el("div", { class: "drawer" }, content),
             [el("button", { class: "btn", text: "Close", onclick: close })]);
}

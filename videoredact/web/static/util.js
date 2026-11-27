// Small DOM / formatting helpers. No framework. CSP-safe: styles are only ever set through the CSSOM.
export const $ = (s, r = document) => r.querySelector(s);
export const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
export const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

export function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(e.style, v);
    else if (k === "dataset") Object.assign(e.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") e.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "disabled" || k === "selected" || k === "indeterminate") e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  add(e, kids);
  return e;
}
function add(e, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    e.append(k.nodeType ? k : document.createTextNode(String(k)));
  }
}
export function clear(e) { e.replaceChildren(); return e; }

export function fmtDur(s) {
  if (s === null || s === undefined || !isFinite(s)) return "-";
  s = Math.max(0, Math.round(s));
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  if (hh) return `${hh} h ${String(mm).padStart(2, "0")} min`;
  if (mm) return `${mm} min ${String(ss).padStart(2, "0")} s`;
  return `${ss} s`;
}
export function fmtClock(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (isNaN(d)) return "-";
  const now = new Date();
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return t;
  const tom = new Date(now.getTime() + 864e5);
  if (d.toDateString() === tom.toDateString()) return "tomorrow " + t;
  return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" }) + " " + t;
}
export function fmtBytes(b) {
  if (b === null || b === undefined) return "-";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; }
  return (i ? b.toFixed(b < 10 ? 1 : 0) : b) + " " + u[i];
}
export function fmtTC(sec) { // m:ss.cc
  const m = Math.floor(sec / 60), s = sec - m * 60;
  return `${m}:${s.toFixed(2).padStart(5, "0")}`;
}

// Modal confirmation (native <dialog>; Esc / Cancel = no). Resolves true only when the confirm button is pressed.
// `body` is text or nodes; `danger` styles the confirm button as destructive and focuses Cancel by default.
export function confirmDialog({ title, body, confirm = "OK", danger = false }) {
  return new Promise(resolve => {
    let ok = false;
    const cancelBtn = h("button", { type: "button", onclick: () => dlg.close() }, "Cancel");
    const okBtn = h("button", { type: "button", class: danger ? "danger" : "primary", onclick: () => { ok = true; dlg.close(); } }, confirm);
    const dlg = h("dialog", { class: "confirm", "aria-label": title },
      h("h2", {}, title), h("div", { class: "cbody" }, body),
      h("div", { class: "row cacts" }, h("span", { class: "grow" }), cancelBtn, okBtn));
    dlg.addEventListener("close", () => { dlg.remove(); resolve(ok); });
    document.body.append(dlg);
    dlg.showModal();
    (danger ? cancelBtn : okBtn).focus();
  });
}

let toastEl = null, toastTimer = 0;
export function toast(msg, kind = "info", ms = 4000) {
  if (!toastEl) { toastEl = h("div", { id: "toast", role: "status" }); document.body.append(toastEl); }
  toastEl.textContent = msg;
  toastEl.className = "show " + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.className = ""; }, ms);
}

export function debounce(fn, ms) {
  let t = 0;
  const d = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  d.cancel = () => clearTimeout(t);
  return d;
}

// Small right-click menu: items = [[label, fn, {danger, disabled}?], ...]. Closes on any outside click / Esc / scroll.
let menuEl = null;
export function closeMenu() { if (menuEl) { menuEl.remove(); menuEl = null; } }
export function contextMenu(ev, items) {
  ev.preventDefault(); ev.stopPropagation();
  closeMenu();
  menuEl = h("div", { class: "ctxmenu", role: "menu" }, items.map(([label, fn, o = {}]) =>
    h("button", { role: "menuitem", class: o.danger ? "danger" : "", disabled: !!o.disabled, title: o.title || "",
      onclick: e => { e.stopPropagation(); closeMenu(); fn(); } }, label)));
  document.body.append(menuEl);
  const r = menuEl.getBoundingClientRect();
  menuEl.style.left = Math.min(ev.clientX, innerWidth - r.width - 4) + "px";
  menuEl.style.top = Math.min(ev.clientY, innerHeight - r.height - 4) + "px";
  const off = e => { if (menuEl && e.type === "keydown" && e.key !== "Escape") return; if (menuEl && e.target && menuEl.contains(e.target)) return; closeMenu(); done(); };
  const done = () => { for (const t of ["pointerdown", "keydown", "wheel", "blur"]) window.removeEventListener(t, off, true); };
  setTimeout(() => { for (const t of ["pointerdown", "keydown", "wheel", "blur"]) window.addEventListener(t, off, true); }, 0);
}

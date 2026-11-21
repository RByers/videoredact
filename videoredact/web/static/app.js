// Hash router + shell (header status). Screens export mount(container, params) -> optional cleanup().
import { $, $$, clear, h } from "./util.js";
import { api, subscribe } from "./api.js";

const routes = [
  [/^#\/setup$/, () => import("./setup.js")],
  [/^#\/queue$/, () => import("./queue.js")],
  [/^#\/job\/([^/?]+)(?:\?(.*))?$/, () => import("./review.js")],
  [/^#\/licenses$/, () => import("./licenses.js")],
];
let cleanup = null, token = 0;
const view = $("#view");

async function route() {
  const hash = location.hash || "#/setup";
  const t = ++token;
  if (cleanup) { try { cleanup(); } catch (e) { console.error(e); } cleanup = null; }
  clear(view);
  view.className = "";
  const nav = hash.split("/")[1].split("?")[0];
  $$("#top nav a").forEach(a => a.classList.toggle("on", a.dataset.nav === nav || (nav === "job" && a.dataset.nav === "queue")));
  for (const [re, load] of routes) {
    const m = re.exec(hash);
    if (!m) continue;
    try {
      const mod = await load();
      if (t !== token) return;
      const c = await mod.mount(view, { args: m.slice(1) });
      if (t !== token) { if (c) c(); return; }
      cleanup = c || null;
    } catch (e) {
      console.error(e);
      view.append(h("div", { class: "panel err" }, h("b", {}, "Failed to load this screen. "), String(e.message || e)));
    }
    return;
  }
  location.hash = "#/setup";
}
window.addEventListener("hashchange", route);

// header status: worker + live connection
const wEl = $("#worker"), lEl = $("#live");
function setWorker(w) {
  if (!w) return;
  wEl.className = "pill " + (w.alive ? "ok" : "bad");
  wEl.textContent = w.alive ? (w.current ? `worker: ${w.current.stage}` : "worker idle") : "worker down";
}
subscribe("worker", setWorker);
subscribe("status", s => { lEl.className = "pill " + (s.sse ? "ok" : "warn"); lEl.textContent = s.sse ? "live" : "reconnecting"; });
api.health().then(r => setWorker(r.worker)).catch(() => { wEl.className = "pill bad"; wEl.textContent = "server?"; });
setInterval(() => api.health().then(r => setWorker(r.worker)).catch(() => { wEl.className = "pill bad"; wEl.textContent = "server?"; }), 15000);

route();

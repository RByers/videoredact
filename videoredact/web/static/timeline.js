// Timeline: ruler (cuts, review items, possible-face strip, playhead), one row per object (draggable span ends,
// keyframe markers, review-item markers), zoomable, windowed rows (long videos can have thousands of objects).
import { h, clear, clamp, debounce, contextMenu } from "./util.js";
import { S, on, emit, col, visibleObjects, itemsFor } from "./state.js";
import { spanOf } from "./materialize.js";
import * as E from "./edits.js";

const ROWH = 20;
const PCOL = { P0: "#ff4d4d", P1: "#ffb020", P2: "#4da3ff", P3: "#8a93a6" };

export function buildTimeline(root) {
  const tl = { v0: 0, v1: Math.max(1, S.N - 1) };
  const head = h("div", { class: "tl-head" });
  const ruler = h("div", { class: "ruler" });
  const rows = h("div", { class: "rows" });
  const inner = h("div", { class: "rows-inner" });
  rows.append(inner);
  const playhead = h("div", { class: "playhead" });
  const main = h("div", { class: "tl-main" }, h("div", { class: "ruler-lab dim" }, "objects"), ruler, rows, playhead);
  root.append(head, main);

  const sortSel = h("select", { title: "Order of objects (also in the list)", onchange: e => { S.sort = e.target.value; emit("view"); } },
    h("option", { value: "risk" }, "sort: review risk"), h("option", { value: "time" }, "sort: time"));
  const info = h("span", { class: "dim" });
  head.append(h("b", {}, "Timeline"), h("button", { title: "Zoom out", onclick: () => zoom(2) }, "-"), h("button", { title: "Zoom in", onclick: () => zoom(0.5) }, "+"),
    h("button", { title: "Show the whole video", onclick: () => { tl.v0 = 0; tl.v1 = Math.max(1, S.N - 1); render(); } }, "fit"),
    h("button", { title: "Zoom to the selected object", onclick: zoomSel }, "to selection"), sortSel, info,
    h("span", { class: "grow" }),
    h("span", { class: "legend dim" }, h("i", { class: "lg key" }), "keyframe ", h("i", { class: "lg cut" }), "shot cut ", h("i", { class: "lg it" }), "review item ", h("i", { class: "lg cd" }), "uncovered possible face"));

  const pct = n => (n - tl.v0) / (tl.v1 - tl.v0) * 100;
  const frameAt = (x, el) => { const r = el.getBoundingClientRect(); return clamp(Math.round(tl.v0 + (x - r.left) / r.width * (tl.v1 - tl.v0)), 0, S.N - 1); };
  function zoom(f, center = (S.frame)) {
    const span = (tl.v1 - tl.v0) * f, mid = center;
    const min = Math.min(S.N - 1, 20);
    const sp = clamp(span, min, Math.max(1, S.N - 1));
    tl.v0 = clamp(mid - sp / 2, 0, Math.max(0, S.N - 1 - sp)); tl.v1 = tl.v0 + sp;
    render();
  }
  function zoomSel() {
    const o = S.primary && S.objIndex.get(S.primary); if (!o) return;
    const [a, b] = spanOf(o); const pad = Math.max(10, (b - a) * 0.1);
    tl.v0 = Math.max(0, a - pad); tl.v1 = Math.min(S.N - 1, b + pad); if (tl.v1 - tl.v0 < 10) tl.v1 = tl.v0 + 10; render();
  }
  main.addEventListener("wheel", e => {
    if (e.ctrlKey || e.metaKey) { e.preventDefault(); const r = ruler.getBoundingClientRect(); const f = clamp((e.clientX - r.left) / r.width, 0, 1); zoom(e.deltaY > 0 ? 1.25 : 0.8, tl.v0 + f * (tl.v1 - tl.v0)); }
    else if (e.shiftKey) { e.preventDefault(); const d = (tl.v1 - tl.v0) * 0.1 * Math.sign(e.deltaY || e.deltaX); const sp = tl.v1 - tl.v0; tl.v0 = clamp(tl.v0 + d, 0, S.N - 1 - sp); tl.v1 = tl.v0 + sp; render(); }
  }, { passive: false });

  // ------------------------------------------------------------------ scrubbing
  function scrub(ev, el, r0 = el.getBoundingClientRect()) { // rows may be rebuilt (selection): keep the geometry
    ev.preventDefault(); // no text selection while dragging
    const fx = x => clamp(Math.round(tl.v0 + (x - r0.left) / r0.width * (tl.v1 - tl.v0)), 0, S.N - 1);
    S.video.pause(); S.seekFrame(fx(ev.clientX));
    const mv = e => S.seekFrame(fx(e.clientX)), up = () => { window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up); };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  }
  ruler.addEventListener("pointerdown", e => { if (e.button !== 0) return; if (!e.target.dataset.n || e.target.classList.contains("rt")) scrub(e, ruler); else { e.preventDefault(); S.seekFrame(+e.target.dataset.n); } });

  // ------------------------------------------------------------------ rows
  let list = [];
  function render() {
    renderRuler(); renderRows(); movePlayhead();
    info.textContent = `frames ${Math.round(tl.v0)}-${Math.round(tl.v1)}  |  ${list.length} objects`;
  }
  function renderRuler() {
    clear(ruler);
    const sec = S.F, span = tl.v1 - tl.v0;
    const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600];
    const stepS = steps.find(s => s * sec / span >= 0.08) || 3600;
    const step = Math.max(1, Math.round(stepS * sec));
    for (let n = Math.ceil(tl.v0 / step) * step; n <= tl.v1; n += step) {
      const t = n / S.F, lab = t >= 60 ? `${Math.floor(t / 60)}:${String(Math.round(t % 60)).padStart(2, "0")}` : t.toFixed(t < 10 && stepS < 1 ? 1 : 0) + "s";
      ruler.append(h("span", { class: "rt", dataset: { n }, style: { left: pct(n) + "%" } }, lab));
    }
    for (const c of S.motion ? S.motion.cuts : []) if (c >= tl.v0 && c <= tl.v1) ruler.append(h("i", { class: "cut", title: `shot cut at frame ${c}`, style: { left: pct(c) + "%" } }));
    for (const it of S.items) if (it.n1 >= tl.v0 && it.n0 <= tl.v1) {
      ruler.append(h("i", { class: "itm" + (it.resolution ? " done" : ""), title: `${it.prio} ${it.kind} ${it.n0}-${it.n1}${it.note ? ": " + it.note : ""}`, dataset: { n: it.n0 },
        style: { left: pct(it.n0) + "%", width: Math.max(0.4, pct(it.n1) - pct(it.n0)) + "%", background: PCOL[it.prio] } }));
    }
    if (S.layers.cand) for (const n of S.cand.uncovered) if (n >= tl.v0 && n <= tl.v1) ruler.append(h("i", { class: "cdm", title: "uncovered possible face at frame " + n, dataset: { n }, style: { left: pct(n) + "%" } }));
  }
  function renderRows() {
    list = visibleObjects();
    inner.style.height = list.length * ROWH + "px";
    const top = rows.scrollTop, hh = rows.clientHeight || 160;
    const i0 = Math.max(0, Math.floor(top / ROWH) - 3), i1 = Math.min(list.length, Math.ceil((top + hh) / ROWH) + 3);
    clear(inner);
    const span = tl.v1 - tl.v0;
    for (let i = i0; i < i1; i++) {
      const o = list[i], [a, b] = spanOf(o);
      const sel = S.sel.has(o.id);
      const bar = h("div", { class: "bar" + (o.enabled ? "" : " off") + (o.follow !== "none" ? " f-" + o.follow : ""),
        style: { left: pct(a) + "%", width: Math.max(0.25, (b - a) / span * 100) + "%", background: col(o) } },
      h("i", { class: "hd l", title: "drag: change first frame" }), h("i", { class: "hd r", title: "drag: change last frame" }));
      const track = h("div", { class: "tr" }, bar);
      for (const k of o.keys) if (k[0] >= tl.v0 && k[0] <= tl.v1) track.append(h("i", { class: "kt k-" + k[5], title: `key ${k[0]} (${k[5]})`, dataset: { n: k[0] }, style: { left: pct(k[0]) + "%" } }));
      for (const it of itemsFor(o.id)) if (it.n1 >= tl.v0 && it.n0 <= tl.v1) track.append(h("i", { class: "im" + (it.resolution ? " done" : ""), title: `${it.prio} ${it.kind}`, style: { left: pct(it.n0) + "%", width: Math.max(0.5, pct(it.n1) - pct(it.n0)) + "%", background: PCOL[it.prio] } }));
      const row = h("div", { class: "trow" + (sel ? " sel" : "") + (S.primary === o.id ? " pri" : ""), dataset: { id: o.id }, style: { top: i * ROWH + "px" } },
        h("div", { class: "nm" + (o.enabled ? "" : " off"), title: `${o.id} ${o.label || ""} - click: select (again: deselect), double-click: toggle redaction` },
          h("i", { class: "dot", style: { background: col(o) } }), o.label || o.id),
        track);
      row.querySelector(".nm").addEventListener("click", ev => { if (ev.detail > 1) return; if (!E.clickSelect(o.id, { toggle: ev.metaKey || ev.ctrlKey, range: ev.shiftKey && S.primary ? rangeIds(o.id) : null })) return; const sp = spanOf(o); if (S.frame < sp[0] || S.frame > sp[1]) S.seekFrame(sp[0]); });
      row.querySelector(".nm").addEventListener("dblclick", () => E.setEnabled([o.id], !o.enabled));
      track.addEventListener("pointerdown", e => {
        if (e.button !== 0) return; // right button: context menu
        if (e.target.classList.contains("hd")) return spanDown(e, o, e.target.classList.contains("r") ? 1 : 0, track);
        if (e.target.dataset.n) { e.preventDefault(); E.select(o.id); S.seekFrame(+e.target.dataset.n); return; }
        // measure BEFORE select(): selecting re-renders the rows, which detaches this track (zero-width rect -> jump to end)
        const r0 = track.getBoundingClientRect();
        E.select(o.id); scrub(e, track, r0);
      });
      track.addEventListener("contextmenu", e => {
        const kn = e.target.classList.contains("kt") ? +e.target.dataset.n : null;
        if (kn !== null) {
          const last = o.keys.length <= 1;
          return contextMenu(e, [
            [`Go to keyframe ${kn}`, () => { E.select(o.id); S.seekFrame(kn); }],
            ["Delete keyframe", () => E.delKey(o.id, kn), { danger: true, disabled: last, title: last ? "The only keyframe: delete the object instead" : "" }],
          ]);
        }
        const n = frameAt(e.clientX, track), inSpan = n >= a && n <= b, manual = o.origin !== "detector";
        contextMenu(e, [
          [`Add keyframe at ${n}`, () => { E.select(o.id); S.seekFrame(n); E.addKeyHere(o, n); }, { disabled: !inSpan }],
          ["Edit...", () => { E.select(o.id); if (!inSpan) S.seekFrame(a); else S.seekFrame(n); S.showTab && S.showTab("edit"); }],
          [o.enabled ? "Don't redact" : "Redact", () => E.setEnabled([o.id], !o.enabled)],
          ["Delete object", () => E.deleteObject(o.id), { danger: true, disabled: !manual, title: manual ? "" : "Detected objects can't be deleted: switch redaction off instead" }],
        ]);
      });
      inner.append(row);
    }
  }
  function rangeIds(toId) {
    const ids = list.map(o => o.id), a = ids.indexOf(S.primary), b = ids.indexOf(toId);
    return ids.slice(Math.min(a, b), Math.max(a, b) + 1);
  }
  function spanDown(ev, o, side, track) {
    ev.stopPropagation(); ev.preventDefault();
    const r0 = track.getBoundingClientRect();          // rows are rebuilt on selection: keep the geometry, re-find the bar
    const fx = x => clamp(Math.round(tl.v0 + (x - r0.left) / r0.width * (tl.v1 - tl.v0)), 0, S.N - 1);
    E.select(o.id);
    const [a0, b0] = spanOf(o); let cur = side ? b0 : a0;
    const mv = e => {
      const f = fx(e.clientX); cur = side ? Math.max(f, a0) : Math.min(f, b0);
      const a = side ? a0 : cur, b = side ? cur : b0;
      const bar = inner.querySelector(`.trow[data-id="${o.id}"] .bar`);
      if (bar) { bar.style.left = pct(a) + "%"; bar.style.width = Math.max(0.25, (b - a) / (tl.v1 - tl.v0) * 100) + "%"; }
      S.video.pause(); S.seekFrame(cur);
    };
    const up = () => {
      window.removeEventListener("pointermove", mv); window.removeEventListener("pointerup", up);
      if (cur !== (side ? b0 : a0)) E.setSpan(o.id, side ? a0 : cur, side ? cur : b0); else render();
    };
    window.addEventListener("pointermove", mv); window.addEventListener("pointerup", up);
  }

  function movePlayhead() {
    if (S.frame < tl.v0 || S.frame > tl.v1) { const sp = tl.v1 - tl.v0; tl.v0 = clamp(S.frame - sp / 2, 0, Math.max(0, S.N - 1 - sp)); tl.v1 = tl.v0 + sp; render(); return; }
    // measured from the ruler itself (same box the click->frame mapping uses), so .tl-main padding, the label column
    // and the rows' scrollbar can't skew it; -1px centres the 2px line on the frame
    playhead.style.left = (ruler.offsetLeft + ruler.clientWidth * pct(S.frame) / 100 - 1) + "px";
  }
  // a new primary selection (from any view: objects list, video, keyboard) scrolls its row into view; a row that is
  // already visible (e.g. the one just clicked here) doesn't move
  let shownPri = null;
  function revealPrimary() {
    const pri = S.primary; if (pri === shownPri) return;
    shownPri = pri;
    const i = pri ? list.findIndex(o => o.id === pri) : -1; if (i < 0) return;
    const top = i * ROWH, hh = rows.clientHeight;
    if (top < rows.scrollTop) rows.scrollTop = top;
    else if (top + ROWH > rows.scrollTop + hh) rows.scrollTop = top + ROWH - hh;
  }
  rows.addEventListener("scroll", debounce(renderRows, 16));
  on("frame", movePlayhead);
  on("plan", render); on("plan-soft", render); on("sel", () => { list = visibleObjects(); revealPrimary(); renderRows(); }); on("view", render); on("items", render);
  const ro = new ResizeObserver(() => { main.style.setProperty("--sbw", (rows.offsetWidth - rows.clientWidth) + "px"); render(); });
  ro.observe(rows);
  render();
}

// Queue / dashboard: batches and jobs, per-stage status (incl. skipped), live progress + ETA, cancel / retry / logs.
import { api, subscribe } from "./api.js";
import { h, clear, fmtDur, fmtClock, toast, confirmDialog } from "./util.js";

export const STAGES = ["ingest", "motion", "detect", "track", "plan", "render", "verify", "export"];
const OVERNIGHT = ["ingest", "motion", "detect", "track", "plan"];
export const READY = new Set(["review", "rendering", "verified", "exported"]);

export async function mount(root) {
  let batches = [];
  const jobs = new Map();      // jid -> JobSummary
  const progress = new Map();  // jid -> ProgressDoc
  const openLogs = new Map();  // jid -> stage
  const logCache = new Map();
  const box = h("div", { class: "page queue" });
  root.append(box);
  let rafPending = false;
  const load = async () => {
    batches = await api.batches();
    for (const b of batches) for (const j of b.jobs) jobs.set(j.id, j);
    draw();
  };
  await load();

  const unsubs = [
    subscribe("job", j => { jobs.set(j.id, j); if (j.status !== "processing" && j.status !== "rendering") progress.delete(j.id); draw(); }),
    subscribe("progress", p => { progress.set(p.job_id, p); draw(); }),
    subscribe("batch_deleted", ({ id }) => { const i = batches.findIndex(x => x.id === id); if (i >= 0) { for (const j of batches[i].jobs) { jobs.delete(j.id); progress.delete(j.id); openLogs.delete(j.id); } batches.splice(i, 1); draw(); } }),
    subscribe("batch", b => { const i = batches.findIndex(x => x.id === b.id); if (i >= 0) batches[i] = b; else batches.unshift(b); for (const j of b.jobs) jobs.set(j.id, j); draw(); }),
  ];
  const timer = setInterval(() => { if (!document.hidden) load().catch(() => { }); }, 10000); // belt and braces vs missed events

  function draw() { if (rafPending) return; rafPending = true; requestAnimationFrame(() => { rafPending = false; render(); }); }

  function render() {
    clear(box);
    box.append(h("div", { class: "row" }, h("h1", { class: "grow" }, "Queue"), h("a", { class: "btn primary", href: "#/setup" }, "New batch")));
    if (!batches.length) box.append(h("p", { class: "dim" }, "No batches yet. Start one from New batch."));
    for (const b of batches) box.append(batchCard(b));
  }

  function batchCard(b) {
    const js = b.jobs.map(j => jobs.get(j.id) || j);
    const active = js.some(j => ["processing", "queued"].includes(j.status));
    const eta = js.reduce((a, j) => a + (progress.get(j.id)?.job_eta_s ?? j.eta_s ?? 0), 0);
    const counts = {};
    for (const j of js) counts[j.status] = (counts[j.status] || 0) + 1;
    return h("section", { class: "batch" },
      h("div", { class: "row bhead" },
        h("h2", { class: "grow" }, b.name, h("span", { class: "dim" }, "  " + fmtClock(b.created))),
        h("span", { class: "badge " + b.state }, b.state),
        Object.entries(counts).map(([k, v]) => h("span", { class: "dim" }, `${v} ${k}`)),
        eta > 0 ? h("span", { class: "eta" }, `ETA ${fmtDur(eta)} - done ${fmtClock(new Date(Date.now() + eta * 1000).toISOString())}`) : null,
        active ? h("button", { onclick: () => act(() => api.cancelBatch(b.id), "Batch cancelled") }, "Cancel batch") : null,
        h("button", { class: "danger", disabled: busyJobs(js), title: busyJobs(js) ? "Cancel the batch (or wait for it to finish) before deleting it" : "Delete this batch and all of its working files",
          onclick: () => deleteBatch(b, js) }, "Delete batch")),
      h("div", { class: "jobs" }, js.map(jobRow)));
  }

  function jobRow(j) {
    const p = progress.get(j.id);
    const running = STAGES.find(s => j.stages[s]?.state === "running");
    const canRetry = STAGES.some(s => ["failed", "cancelled"].includes(j.stages[s]?.state));
    const busy = ["processing", "queued"].includes(j.status) || (j.status === "rendering");
    const eta = p?.job_eta_s ?? j.eta_s;
    const r = h("div", { class: "job" },
      h("div", { class: "row" },
        h("span", { class: "jname grow", title: j.id }, j.label, h("span", { class: "dim" }, `  ${j.duration_s ? fmtDur(j.duration_s) : ""}${j.n_frames ? " - " + j.n_frames + " fr" : ""}`)),
        h("span", { class: "badge s-" + j.status }, j.status),
        j.verify_status ? h("span", { class: "badge v-" + j.verify_status, title: "verify" }, "verify " + j.verify_status) : null,
        eta ? h("span", { class: "eta" }, `${running ? running + " " : ""}ETA ${fmtDur(eta)}${j.finish_at ? " (" + fmtClock(j.finish_at) + ")" : ""}`) : null,
        READY.has(j.status) ? h("a", { class: "btn primary", href: `#/job/${j.id}` }, "Review") : null,
        canRetry ? h("button", { onclick: () => act(() => api.retry(j.id), "Retry queued") }, "Retry") : null,
        busy && j.status !== "rendering" ? h("button", { onclick: () => act(() => api.cancel(j.id), "Cancelled") }, "Cancel") : null),
      h("div", { class: "stages" }, STAGES.map(s => stageChip(j, s, p))));
    const ls = openLogs.get(j.id);
    if (ls) {
      const pre = h("pre", { class: "log" }, logCache.get(j.id + ls) ?? "loading...");
      r.append(h("div", { class: "logbox" }, h("div", { class: "row" }, h("b", {}, `${ls} log`), h("span", { class: "grow" }),
        h("button", { onclick: () => { openLogs.delete(j.id); draw(); } }, "Close")), pre));
      if (!logCache.has(j.id + ls) || running === ls) {
        api.log(j.id, ls, 200).then(t => { if (logCache.get(j.id + ls) !== t) { logCache.set(j.id + ls, t); if (openLogs.get(j.id) === ls) pre.textContent = t || "(empty)"; } }).catch(e => { pre.textContent = "no log: " + e.message; });
      }
    }
    return r;
  }

  function stageChip(j, s, p) {
    const v = j.stages[s] || { state: "pending", fraction: 0 };
    const live = p && p.stage === s && v.state === "running";
    const frac = live ? p.fraction : v.fraction;
    const tip = [`${s}: ${v.state}`, v.msg, v.est_s != null ? `predicted ${fmtDur(v.est_s)}` : "", v.elapsed_s != null ? `actual ${fmtDur(v.elapsed_s)}` : "", v.error ? "ERROR " + v.error : ""].filter(Boolean).join("\n");
    const chip = h("button", { class: `schip st-${v.state}`, title: tip, onclick: () => { openLogs.set(j.id, s); logCache.delete(j.id + s); draw(); } },
      h("span", { class: "fill", style: { width: (v.state === "done" ? 100 : v.state === "running" ? Math.round(frac * 100) : 0) + "%" } }),
      h("span", { class: "lbl" }, s),
      h("span", { class: "sub" }, v.state === "running" ? Math.round(frac * 100) + "%" + (live && p.eta_s != null ? " " + fmtDur(p.eta_s) : "") : v.state === "done" && v.elapsed_s != null ? fmtDur(v.elapsed_s) : v.state === "skipped" ? "skipped" : v.state === "pending" ? "" : v.state));
    return chip;
  }

  // Any job with a queued / running stage (overnight or render / verify / export): the server refuses deletion.
  function busyJobs(js) { return js.some(j => STAGES.some(s => ["queued", "running"].includes(j.stages[s]?.state))); }

  async function deleteBatch(b, js) {
    const unexported = js.filter(j => j.status !== "exported").length;
    const ok = await confirmDialog({
      title: `Delete batch "${b.name}"?`,
      danger: true, confirm: "Delete batch and files",
      body: [
        h("p", {}, `This permanently deletes the batch and all working files of its ${js.length} video${js.length === 1 ? "" : "s"}: `
          + "the working copies of the sources, proxies, detections, review edits, renders, verify reports and logs."),
        unexported ? h("p", { class: "err-t" }, `${unexported} video${unexported === 1 ? " has" : "s have"} not been exported; ${unexported === 1 ? "its" : "their"} review work will be lost.`) : null,
        h("p", { class: "dim" }, "The original files and anything already exported to the stick are not touched. This cannot be undone."),
      ],
    });
    if (!ok) return;
    try {
      await api.deleteBatch(b.id);
      batches = batches.filter(x => x.id !== b.id);
      for (const j of js) { jobs.delete(j.id); progress.delete(j.id); openLogs.delete(j.id); }
      toast("Batch deleted", "ok", 2000);
      draw();
    } catch (e) { toast(e.detail || e.message, "err", 6000); }
  }

  async function act(fn, okMsg) {
    try { await fn(); toast(okMsg, "ok", 2000); await load(); } catch (e) { toast(e.detail || e.message, "err", 6000); }
  }

  return () => { unsubs.forEach(u => u()); clearInterval(timer); };
}

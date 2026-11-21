// Licences screen: /api/licenses (the single licence source) + the NON-COMMERCIAL notice.
import { api } from "./api.js";
import { h } from "./util.js";

export async function mount(root) {
  const d = await api.licenses();
  const rows = (d.entries || []).map(e => h("tr", { class: e.noncommercial ? "nc-row" : "" },
    h("td", {}, h("b", {}, e.name), h("div", { class: "dim" }, e.kind + (e.version ? " " + e.version : ""))),
    h("td", {}, e.license, e.noncommercial ? h("span", { class: "badge warn" }, "non-commercial") : null),
    h("td", {}, e.use || "", e.notes ? h("div", { class: "dim" }, e.notes) : null),
    h("td", { class: "dim url" }, e.url || "")));
  root.append(h("div", { class: "page narrow" },
    h("h1", {}, "Licences"),
    h("div", { class: "panel warnbox" }, h("b", {}, "NON-COMMERCIAL DEMO. "), (d.notice || "").replace(/^NON-COMMERCIAL DEMO\.\s*/, "")),
    d.project ? h("p", {}, h("b", {}, d.project.name), " - ", d.project.license) : null,
    h("p", { class: "dim" }, `Checked ${d.checked || "?"}. Every dependency and model bundled with this build:`),
    h("table", { class: "tbl" }, h("thead", {}, h("tr", {}, h("th", {}, "Component"), h("th", {}, "Licence"), h("th", {}, "Use / notes"), h("th", {}, "Source"))), h("tbody", {}, rows))));
}

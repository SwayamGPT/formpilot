"use strict";
/* FormPilot dashboard. Data is only ever inserted with textContent (case titles come from file names). */

const S = { health: null, cases: new Map(), selected: null, tab: {}, fresh: new Set() };
const $ = (id) => document.getElementById(id);

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
}

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(body.message || res.statusText), { code: body.code || res.status });
  return body;
}

function toast(msg, kind = "") {
  const t = h("div", { class: `toast ${kind}`, role: "status" }, msg);
  $("toasts").append(t);
  setTimeout(() => t.remove(), kind === "err" ? 9000 : 5000);
}

const STATE_LABEL = { READY_FOR_REVIEW: "READY", REVIEW_REQUIRED: "REVIEW", BLOCKED: "BLOCKED", APPROVED: "APPROVED",
  VERIFIED: "VERIFIED", FAILED: "FAILED", INPUT_ERROR: "INPUT ERROR", QUEUED: "QUEUED", REVIEWING: "REVIEWING",
  GENERATING: "GENERATING" };
const chip = (state) => h("span", { class: `chip ${state}` }, STATE_LABEL[state] || state);
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const clock = (ts) => new Date((ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour12: false });

// ------------------------------------------------------------------ health / top bar
function renderHealth() {
  const hl = S.health;
  const pills = [
    h("span", { class: "pill ok" }, h("span", { class: "dot" }), "PDFium"),
    h("span", { class: `pill ${hl.renderers.includes("poppler") ? "ok" : "bad"}` }, h("span", { class: "dot" }),
      hl.renderers.includes("poppler") ? `Poppler ${hl.poppler}` : "Poppler missing"),
    h("span", { class: "pill", id: "busyPill" }, h("span", { class: "dot" }), "Idle"),
  ];
  $("health").replaceChildren(...pills);
  const f = hl.form;
  $("formLine").textContent = `USCIS ${f.id} · ${f.official ? `official edition ${f.edition_date}` : "synthetic test form"}` +
    " · local only, no data leaves this machine";
  const parts = hl.inbox.split(/[\\/]/).filter(Boolean);
  $("inboxPath").textContent = `…/${parts.slice(-2).join("/")}/`;
  $("inboxPath").title = hl.inbox;
  $("disclaimer").textContent = hl.disclaimer;
  const banner = $("popplerBanner");
  banner.hidden = hl.can_generate;
  banner.textContent = hl.can_generate ? "" : `PDF generation is disabled: the second renderer is missing. ${hl.poppler_help}`;
  const menu = $("scenarioMenu");
  menu.replaceChildren(...Object.entries(hl.scenarios).map(([key, s]) =>
    h("button", { type: "button", role: "menuitem", onclick: () => runScenario(key) }, s.title, h("small", {}, s.story))));
}

function setBusy(busy) {
  const p = $("busyPill");
  if (!p) return;
  p.className = `pill ${busy ? "busy" : ""}`;
  p.lastChild.textContent = busy ? "Processing" : "Idle";
}

// ------------------------------------------------------------------ queue
function renderQueue() {
  const list = [...S.cases.values()].sort((a, b) => (b.updated_at || "").localeCompare(a.updated_at || ""));
  $("queue").replaceChildren(...list.map((c) => {
    const meta = [];
    if (c.counts && c.counts.errors !== undefined) meta.push(plural(c.counts.errors, "error"), plural(c.counts.warnings, "warning"));
    if (c.has_evidence) meta.push("evidence ✓");
    if (c.inputs_changed_after_approval) meta.push("⚠ intake changed after approval");
    const li = h("li", { class: `q-item ${c.id === S.selected ? "sel" : ""} ${S.fresh.has(c.id) ? "fresh" : ""}`,
      tabindex: "0", "aria-selected": c.id === S.selected ? "true" : "false",
      onclick: () => select(c.id), onkeydown: (e) => { if (e.key === "Enter") select(c.id); } },
      h("span", { class: "q-title", title: c.title }, c.title), chip(c.state),
      h("span", { class: "q-meta" }, h("span", { class: "mono" }, c.package_id || c.id), ...meta.map((m) => h("span", {}, m))));
    return li;
  }));
  S.fresh.clear();
  const sel = $("queue").querySelector(".q-item.sel");
  if (sel && window.matchMedia("(min-width: 1100px)").matches) sel.scrollIntoView({ block: "nearest" });
  if (!list.length) $("queue").append(h("li", { class: "fine", style: "padding:8px 10px" }, "No cases yet."));
}

function feed(text, kind = "", at) {
  const li = h("li", {}, h("time", {}, clock(at)), h("span", { class: kind }, text));
  $("feed").prepend(li);
  while ($("feed").children.length > 60) $("feed").lastChild.remove();
}

// ------------------------------------------------------------------ pipeline
function fmt(stage, s) {
  if (!s) return "";
  if (s.status === "failed") return `${s.code || "FAILED"}: ${s.error || "check failed"}`;
  if (s.status === "running") return "running…";
  const n = (v) => (v === undefined ? "?" : v);
  switch (stage) {
    case "load_intake": return `${n(s.values)} values · sha ${s.sha || ""}`;
    case "load_evidence": return s.documents ? `${plural(s.documents, "document")} · ${plural(s.values, "value")}` : "no evidence supplied";
    case "normalize": return `${n(s.corroborated)} corroborated by evidence · ${n(s.conflicts)} conflicts`;
    case "map_fields": return `${n(s.fields)} fields mapped · ${n(s.filled)} will be filled`;
    case "validate": return `${n(s.rules)} checks · ${plural(n(s.errors), "error")} · ${plural(n(s.warnings), "warning")}`;
    case "coverage": return `${s.coverage} · ${n(s.fields)} PDF fields · ${n(s.unmapped)} unmapped`;
    case "gate": return s.state ? s.state.replaceAll("_", " ") : "";
    case "package_hash": return s.package_id || "";
    case "publish_review": return "review report published";
    case "check_approval": return `${s.approval_id || ""} · approved by ${s.approved_by || "?"}`;
    case "rehash_inputs": return `inputs identical to the approved package`;
    case "fill_pdf": return `${n(s.fields)} fields · ${s.mode} save${s.signature_kept ? " · Adobe signature intact" : ""}`;
    case "verify_l1": return `${n(s.checked)} field values read back`;
    case "verify_l2": return `${n(s.widgets)} appearance streams checked`;
    case "verify_l3_pdfium": case "verify_l3_poppler":
      return `${n(s.filled)} filled regions visible · ${n(s.outside_px)} px changed elsewhere`;
    case "publish_bundle": return `${s.bundle || ""} published (atomic)`;
    default: return "";
  }
}

function stageRow(id, c) {
  const st = (c && c.stages && c.stages[id]) || null;
  const status = st ? st.status : "pending";
  return h("div", { class: `stage ${status}`, "data-stage": id },
    h("span", { class: "ic", "aria-hidden": "true" }),
    h("span", { class: "lbl" }, S.health.labels[id] || id),
    h("span", { class: "ms" }, st && st.ms !== undefined ? `${st.ms} ms` : ""),
    h("span", { class: "res" }, fmt(id, st)));
}

function renderPipeline() {
  const c = S.cases.get(S.selected);
  $("caseName").textContent = c ? c.title : "No case selected";
  const box = $("pipeline");
  if (!c) { box.replaceChildren(h("p", { class: "fine" }, "Select a case, or run the demo cases.")); $("actions").replaceChildren(); return; }
  const gateState = c.stages && c.stages.gate && c.stages.gate.state;
  let gate;
  if (c.approval_id) gate = h("div", { class: "gate-node done" }, h("strong", {}, "✓ Human approval"),
    `${c.approved_by} · ${c.approval_id} · bound to ${c.package_id}`);
  else if (c.state === "BLOCKED") gate = h("div", { class: "gate-node blocked" }, h("strong", {}, "Human approval: not possible"),
    "The gate blocked this package. Fix the intake; the inbox re-reviews it automatically.");
  else if (gateState) gate = h("div", { class: "gate-node" }, h("strong", {}, "Waiting for a human"),
    "Read the report, then approve. Software never approves or signs.");
  else gate = h("div", { class: "gate-node" }, h("strong", {}, "Human approval"), "After the automated review.");
  box.replaceChildren(
    h("div", { class: "phase" }, "Automated review"), ...S.health.stages.review.map((id) => stageRow(id, c)),
    h("div", { class: "phase" }, "Human in the loop"), gate,
    h("div", { class: "phase" }, "Generate & verify"), ...S.health.stages.fill.map((id) => stageRow(id, c)));
  renderActions(c);
}

function renderActions(c) {
  const a = [];
  const can = S.health.can_generate;
  if (c.error) a.push(h("div", { class: "notice" }, `${c.error.code}: ${c.error.message}`));
  if (c.inputs_changed_after_approval && c.state !== "FAILED")
    a.push(h("div", { class: "notice warn" }, "The intake changed after approval. Generating the PDF will be refused."));
  switch (c.state) {
    case "READY_FOR_REVIEW": case "REVIEW_REQUIRED":
      a.push(h("button", { class: "btn human", type: "button", onclick: () => openApprove(c) }, "Approve…"));
      a.push(h("p", { class: "hint" }, c.state === "REVIEW_REQUIRED"
        ? "Warnings need a human decision: check them in the report before approving."
        : "All checks passed. Review the report, then approve."));
      break;
    case "BLOCKED":
      a.push(h("p", { class: "hint" }, `${plural(c.counts.errors || 0, "blocking issue")}. See "Issues & corrections" in the report; each names the cell to fix.`));
      break;
    case "APPROVED":
      a.push(h("button", { class: "btn primary", type: "button", disabled: !can, onclick: () => act(c, "fill") }, "Generate PDF"));
      a.push(h("button", { class: "btn danger", type: "button", onclick: () => act(c, "tamper") }, "Tamper with intake"));
      if (!can) a.push(h("p", { class: "hint" }, "Install Poppler to enable PDF generation (see the banner)."));
      break;
    case "VERIFIED":
      a.push(h("a", { class: "btn good", href: `/files/${c.bundle_dir}/I-90-filled.pdf`, download: "" }, "Download PDF"));
      a.push(h("a", { class: "btn", href: `/files/${c.bundle_dir}/audit.json`, download: "" }, "Audit JSON"));
      a.push(h("button", { class: "btn", type: "button", onclick: () => verifyBundle(c) }, "Verify bundle"));
      a.push(h("button", { class: "btn danger", type: "button", onclick: () => act(c, "tamper") }, "Tamper with intake"));
      break;
    case "FAILED": case "INPUT_ERROR":
      a.push(h("button", { class: "btn", type: "button", onclick: () => act(c, "rereview") }, "Review again"));
      if (c.error && c.error.code === "APPROVAL_INVALIDATED")
        a.push(h("p", { class: "hint" }, "Integrity check working as designed: the approved package no longer matches the inputs, so nothing was generated."));
      break;
    default:
      a.push(h("p", { class: "hint" }, "Working… stages update live."));
  }
  $("actions").replaceChildren(...a);
}

// ------------------------------------------------------------------ document
function renderDoc() {
  const c = S.cases.get(S.selected);
  const tabs = [];
  if (c && c.review_dir) tabs.push(["review", "Review report", `/files/${c.review_dir}/report.html`]);
  if (c && c.bundle_dir && c.state === "VERIFIED") {
    tabs.push(["final", "Final report", `/files/${c.bundle_dir}/report.html`]);
    tabs.push(["pdf", "Filled PDF", `/files/${c.bundle_dir}/I-90-filled.pdf`]);
  }
  if (!tabs.length) {
    $("tabs").replaceChildren();
    $("doc").replaceChildren(h("div", { class: "empty" }, h("h3", {}, c ? c.title : "No case selected"),
      h("p", { class: "fine" }, c ? (c.error ? `${c.error.code}: ${c.error.message}`
        : "The review report appears here as soon as the automated review finishes.")
        : "Select a case, or run the demo cases.")));
    return;
  }
  let want = S.tab[c.id] || (tabs.find((t) => t[0] === "final") ? "final" : "review");
  if (!tabs.find((t) => t[0] === want)) want = tabs[0][0];
  const [, , src] = tabs.find((t) => t[0] === want);
  $("tabs").replaceChildren(...tabs.map(([key, label]) => h("button", { class: "tab", role: "tab", type: "button",
    "aria-selected": key === want ? "true" : "false", onclick: () => { S.tab[c.id] = key; renderDoc(); } }, label)));
  const doc = $("doc");
  const cur = doc.querySelector("iframe");
  if (!cur || cur.dataset.src !== src) {
    const frame = h("iframe", { title: `${c.title}: ${want}`, src, "data-src": src });
    doc.replaceChildren(frame);
  }
}

function renderAll() { renderQueue(); renderPipeline(); renderDoc(); }
function select(id) { S.selected = id; renderAll(); }

// ------------------------------------------------------------------ actions
async function runScenario(key) {
  $("scenarioMenu").hidden = true; $("scenarioBtn").setAttribute("aria-expanded", "false");
  try { const r = await api(`/api/scenarios/${key}`, { method: "POST" }); feed(`Dropped ${plural(r.cases.length, "case")} into the inbox`); }
  catch (e) { toast(`${e.code}: ${e.message}`, "err"); }
}

async function act(c, what) {
  try {
    if (what === "tamper") {
      const r = await api(`/api/cases/${c.id}/tamper`, { method: "POST" });
      toast(`Intake edited after approval (${r.changed}). Generation should now be refused.`);
    } else await api(`/api/cases/${c.id}/${what}`, { method: "POST" });
  } catch (e) { toast(`${e.code}: ${e.message}`, "err"); }
}

async function verifyBundle(c) {
  try {
    const r = await api(`/api/cases/${c.id}/verify`);
    toast(r.ok ? `${r.bundle}: every file matches BUNDLE.json` : `${r.bundle}: ${r.problems.join("; ")}`, r.ok ? "ok" : "err");
  } catch (e) { toast(`${e.code}: ${e.message}`, "err"); }
}

function openApprove(c) {
  const dlg = $("approveDlg");
  $("apPkg").textContent = `${c.package_id} · ${c.title}`;
  $("apState").textContent = c.state === "REVIEW_REQUIRED"
    ? `Gate: REVIEW REQUIRED (${plural(c.counts.warnings, "warning")}, ${plural(c.counts.review_required, "field")} flagged).`
    : "Gate: READY FOR REVIEW. No errors or warnings.";
  $("apAckWrap").hidden = c.state !== "REVIEW_REQUIRED";
  $("apAckText").textContent = `I reviewed and accept the ${plural(c.counts.warnings, "warning")}`;
  $("apReviewed").checked = false; $("apAck").checked = false; $("apErr").textContent = "";
  try { $("apBy").value = localStorage.getItem("fp.reviewer") || ""; } catch { /* storage unavailable */ }
  dlg.dataset.caseId = c.id;
  dlg.showModal();
}

$("approveForm").addEventListener("submit", async (e) => {
  const dlg = $("approveDlg");
  if (e.submitter && e.submitter.value === "cancel") return;
  e.preventDefault();
  const c = S.cases.get(dlg.dataset.caseId);
  if (c.state === "REVIEW_REQUIRED" && !$("apAck").checked) { $("apErr").textContent = "Acknowledge the warnings first."; return; }
  try {
    const by = $("apBy").value.trim();
    await api(`/api/cases/${c.id}/approve`, { method: "POST",
      body: JSON.stringify({ by, reviewed: $("apReviewed").checked, ack_warnings: $("apAck").checked }) });
    try { localStorage.setItem("fp.reviewer", by); } catch { /* ignore */ }
    dlg.close();
    toast(`Approved by ${by}. Generate the PDF when ready.`, "ok");
  } catch (err) { $("apErr").textContent = `${err.code}: ${err.message}`; }
});

async function upload(file, evidence = [], title = "") {
  const fd = new FormData();
  fd.append("intake", file);
  for (const f of evidence) fd.append("evidence", f);
  fd.append("title", title);
  const res = await fetch("/api/cases", { method: "POST", body: fd });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(body.message || res.statusText), { code: body.code || res.status });
  return body;
}

$("uploadForm").addEventListener("submit", async (e) => {
  if (e.submitter && e.submitter.value === "cancel") return;
  e.preventDefault();
  try {
    await upload($("upIntake").files[0], [...$("upEvidence").files], $("upTitle").value.trim());
    $("uploadDlg").close(); $("uploadForm").reset();
  } catch (err) { $("upErr").textContent = `${err.code}: ${err.message}`; }
});

// ------------------------------------------------------------------ live events
function applyEvent(ev) {
  if (ev.type === "case") {
    const c = ev.case;
    const prev = S.cases.get(c.id);
    if (!prev) S.fresh.add(c.id);
    S.cases.set(c.id, c);
    if (!prev || prev.state !== c.state) {
      const bad = ["BLOCKED", "FAILED", "INPUT_ERROR"].includes(c.state);
      const good = ["READY_FOR_REVIEW", "VERIFIED", "APPROVED"].includes(c.state);
      feed(`${c.title}: ${STATE_LABEL[c.state] || c.state}${c.error ? ` (${c.error.code})` : ""}`, bad ? "f-err" : good ? "f-ok" : "", ev.at);
    }
    if (!S.selected) S.selected = c.id;
    renderAll();
  } else if (ev.type === "stage") {
    const c = S.cases.get(ev.case_id);
    if (!c) return;
    c.stages = { ...(c.stages || {}), [ev.stage]: { status: ev.status, ...ev.info } };
    if ($("followLive").checked && ev.status === "running" && S.selected !== ev.case_id) { S.selected = ev.case_id; renderAll(); }
    else if (S.selected === ev.case_id) {
      const row = document.querySelector(`.stage[data-stage="${ev.stage}"]`);
      if (row) { const fresh = stageRow(ev.stage, c); if (ev.status === "done") fresh.classList.add("flash"); row.replaceWith(fresh); }
      else renderPipeline();
    }
    if (ev.status === "failed") feed(`${c.title}: ${S.health.labels[ev.stage]} failed (${ev.info.code})`, "f-err", ev.at);
  } else if (ev.type === "removed") {
    S.cases.delete(ev.case_id);
    if (S.selected === ev.case_id) S.selected = null;
    renderAll();
  } else if (ev.type === "note") {
    feed(ev.message, "f-err", ev.at);
  } else if (ev.type === "busy" || ev.type === "idle") setBusy(ev.type === "busy");
}

function replayFeed(events) {
  $("feed").replaceChildren();
  const last = new Map();
  for (const ev of events) {
    if (ev.type === "note") feed(ev.message, "f-err", ev.at);
    else if (ev.type === "stage") feed(`${(S.cases.get(ev.case_id) || {}).title || ev.case_id}: ${S.health.labels[ev.stage]} failed (${ev.info.code})`, "f-err", ev.at);
    else if (ev.type === "case" && last.get(ev.case.id) !== ev.case.state) {
      last.set(ev.case.id, ev.case.state);
      const c = ev.case, bad = ["BLOCKED", "FAILED", "INPUT_ERROR"].includes(c.state);
      const good = ["READY_FOR_REVIEW", "VERIFIED", "APPROVED"].includes(c.state);
      feed(`${c.title}: ${STATE_LABEL[c.state] || c.state}${c.error ? ` (${c.error.code})` : ""}`, bad ? "f-err" : good ? "f-ok" : "", ev.at);
    }
  }
}

async function refresh() {
  const r = await api("/api/cases");
  S.cases = new Map(r.cases.map((c) => [c.id, c]));
  if (S.selected && !S.cases.has(S.selected)) S.selected = null;
  if (!S.selected && r.cases.length) S.selected = r.cases[0].id;
  setBusy(r.busy);
  replayFeed(r.recent || []);
  renderAll();
}

function connect() {
  const es = new EventSource("/api/events");
  es.onopen = () => refresh().catch(() => {});
  es.onmessage = (m) => { try { applyEvent(JSON.parse(m.data)); } catch (err) { console.error(err); } };
}

// ------------------------------------------------------------------ wiring
$("runAllBtn").addEventListener("click", () => runScenario("all"));
$("uploadBtn").addEventListener("click", () => { $("upErr").textContent = ""; $("uploadDlg").showModal(); });
$("scenarioBtn").addEventListener("click", () => {
  const m = $("scenarioMenu"); m.hidden = !m.hidden; $("scenarioBtn").setAttribute("aria-expanded", String(!m.hidden));
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".menu")) { $("scenarioMenu").hidden = true; $("scenarioBtn").setAttribute("aria-expanded", "false"); }
});
for (const target of [$("dropzone"), document.querySelector(".queue-col")]) {
  target.addEventListener("dragover", (e) => { e.preventDefault(); $("dropzone").classList.add("over"); });
  target.addEventListener("dragleave", () => $("dropzone").classList.remove("over"));
  target.addEventListener("drop", async (e) => {
    e.preventDefault(); $("dropzone").classList.remove("over");
    const files = [...e.dataTransfer.files];
    const intakes = files.filter((f) => f.name.toLowerCase().endsWith(".xlsx"));
    const ev = files.filter((f) => /\.ya?ml$/i.test(f.name));
    if (!intakes.length) { toast("Drop an .xlsx intake workbook (optionally with .yaml evidence files).", "err"); return; }
    for (const f of intakes) {
      try { await upload(f, intakes.length === 1 ? ev : [], f.name.replace(/\.xlsx$/i, "")); }
      catch (err) { toast(`${f.name}: ${err.code}: ${err.message}`, "err"); }
    }
  });
}

(async () => {
  try { S.health = await api("/api/health"); }
  catch (e) { document.body.prepend(h("div", { class: "banner" }, `Cannot reach the FormPilot server: ${e.message}`)); return; }
  renderHealth();
  await refresh();
  connect();
})();

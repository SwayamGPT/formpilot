"use strict";
/* FormPilot dashboard: a guided 4-step view of each case.
   Data is only ever inserted with textContent (case titles come from file names). */

const S = { health: null, cases: new Map(), selected: null, want: null, summaries: new Map() };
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
  setTimeout(() => t.remove(), kind === "err" ? 9000 : 6000);
}

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const RUNNING = new Set(["QUEUED", "REVIEWING", "GENERATING"]);

// Plain-language status for each case state: [label, tone]
const STATUS = {
  QUEUED: ["Waiting…", "run"], REVIEWING: ["Checking…", "run"], GENERATING: ["Generating PDF…", "run"],
  READY_FOR_REVIEW: ["Ready for your approval", "human"], REVIEW_REQUIRED: ["Needs your review", "warn"],
  BLOCKED: ["Needs fixes", "err"], APPROVED: ["Approved, ready to generate", "human"], VERIFIED: ["PDF ready", "ok"],
  FAILED: ["Stopped", "err"], INPUT_ERROR: ["Can't read this file", "err"],
};
function status(c) {
  if (c.state === "FAILED" && c.error && c.error.code === "APPROVAL_INVALIDATED") return ["Refused: changed after approval", "err"];
  return STATUS[c.state] || [c.state, "idle"];
}

// Plain-language explanations for error codes (the code itself is shown underneath, small)
function explain(err) {
  if (!err) return "";
  switch (err.code) {
    case "APPROVAL_INVALIDATED":
      return "The intake changed after it was approved, so nothing was generated. This is the integrity check doing its job.";
    case "RENDERER_MISSING": return "Poppler isn't installed on this computer, so the PDF can't be double-checked yet.";
    case "VERIFICATION_FAILED": return "The filled PDF failed a check, so it was not released.";
    case "APPROVAL_EXPIRED": return "The approval has expired. Approve the case again.";
    case "INPUT_REJECTED": case "MACRO_CONTENT_REJECTED": case "FORMULA_NOT_ALLOWED": case "INPUT_TOO_LARGE":
      return "This file couldn't be read safely.";
    default: return err.message || "Something went wrong.";
  }
}

// ------------------------------------------------------------------ sidebar
function renderSidebar() {
  const list = [...S.cases.values()].sort((a, b) => a.title.localeCompare(b.title));  // stable order
  $("cases").replaceChildren(...list.map((c) => {
    const [label, tone] = status(c);
    const sel = c.id === S.selected;
    return h("li", { class: `case-item tone-${tone} ${sel ? "sel" : ""}`, tabindex: "0", role: "button",
      "aria-current": sel ? "true" : null, onclick: () => select(c.id),
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(c.id); } } },
      h("span", { class: "dot", "aria-hidden": "true" }), h("span", { class: "t", title: c.title }, c.title),
      h("span", { class: "s" }, c.inputs_changed_after_approval && c.state !== "FAILED" ? "Changed after approval" : label));
  }));
  if (!list.length) $("cases").append(h("li", { class: "empty-list" }, "No cases yet."));
}

// ------------------------------------------------------------------ the 4 steps
function agg(c, ids) {
  const st = ids.map((id) => (c.stages || {})[id]).filter(Boolean);
  if (st.some((s) => s.status === "failed")) return "failed";
  if (st.some((s) => s.status === "running")) return "running";
  if (ids.length && st.length === ids.length && st.every((s) => s.status === "done")) return "done";
  return st.length ? "running" : "pending";
}
function current(c, ids) {
  const id = ids.find((i) => (c.stages || {})[i] && c.stages[i].status === "running")
    || ids.find((i) => !(c.stages || {})[i]);
  return id ? `${S.health.labels[id] || id}…` : "Working…";
}
const failedStage = (c, ids) => ids.find((i) => (c.stages || {})[i] && c.stages[i].status === "failed");

function stepRead(c) {
  const ids = S.health.steps.read, a = agg(c, ids), st = c.stages || {};
  if (c.state === "INPUT_ERROR" || a === "failed") return { tone: "err", icon: "✗", sum: explain(c.error), code: c.error && c.error.code };
  if (a === "running" || (c.state === "REVIEWING" && a === "pending")) return { tone: "run", spin: true, sum: current(c, ids) };
  if (a === "done") {
    const ev = st.load_evidence || {};
    const docs = ev.documents || 0, got = ev.extracted || 0;
    return { tone: "ok", icon: "✓", extraction: docs > 0,
      sum: `${plural(st.load_intake.values, "answer")} read from the intake workbook` +
        (docs ? ` · ${plural(got, "value")} extracted from ${plural(docs, "document")}` : " · no supporting documents") +
        ` · mapped to ${plural(st.map_fields.filled, "form field")}.` };
  }
  return { tone: "idle", icon: "1", sum: c.state === "QUEUED" ? "Waiting in line…" : "" };
}

function stepCheck(c) {
  const ids = S.health.steps.check, a = agg(c, ids), counts = c.counts || {};
  if (a === "failed") return { tone: "err", icon: "✗", sum: explain(c.error), code: c.error && c.error.code };
  if (a === "running") return { tone: "run", spin: true, sum: current(c, ids) };
  if (a !== "done") return { tone: "idle", icon: "2", sum: "" };
  const gate = (c.stages.gate && c.stages.gate.state) || c.state;
  const missing = counts.missing || 0;
  const miss = missing ? `${plural(missing, "required field")} missing · ` : "No missing information · ";
  if (gate === "BLOCKED") return { tone: "err", icon: "✗", problems: true,
    sum: `${miss}${plural(counts.errors || 0, "problem")} to fix before this case can go further.` };
  if (gate === "REVIEW_REQUIRED") return { tone: "warn", icon: "!", problems: true,
    sum: `${miss}no errors, but ${plural(counts.warnings || 0, "warning")} need a person to confirm.` };
  return { tone: "ok", icon: "✓", sum: "No missing information, no problems. Every filled field cites its source." };
}

function stepApprove(c) {
  if (c.approval_id) return { tone: "ok", icon: "✓", sum: `Approved by ${c.approved_by}.` };
  if (c.state === "READY_FOR_REVIEW" || c.state === "REVIEW_REQUIRED")
    return { tone: "human", icon: "3", sum: "Waiting for you. Check the fields and their sources, then approve." };
  if (c.state === "BLOCKED") return { tone: "idle", icon: "3", sum: "Not possible until the problems are fixed." };
  return { tone: "idle", icon: "3", sum: "" };
}

function stepGenerate(c) {
  const ids = S.health.steps.generate, a = agg(c, ids);
  if (c.state === "VERIFIED") return { tone: "ok", icon: "✓",
    sum: "Official PDF filled and verified 3 ways (values read back, appearance, two independent renderers). " +
      "Ready for a person to sign and submit: FormPilot never submits anything." };
  if (c.state === "GENERATING" || a === "running") return { tone: "run", spin: true, sum: current(c, ids) };
  if (c.state === "FAILED") {
    const where = failedStage(c, ids);
    return { tone: "err", icon: "✗", sum: explain(c.error),
      code: c.error ? `${c.error.code}${where ? ` at "${S.health.labels[where]}"` : ""}` : null };
  }
  if (c.state === "APPROVED") return { tone: "idle", icon: "4", sum: S.health.can_generate ? "Ready when you are."
    : "Needs Poppler on this computer to double-check the PDF (see the README)." };
  return { tone: "idle", icon: "4", sum: "" };
}

// Review-bundle JSON (masked exactly like the report), fetched once per bundle
function bundleJson(c, name) {
  if (!c.review_dir) return Promise.resolve(null);
  const k = `${c.review_dir}/${name}`;
  if (!S.summaries.has(k)) S.summaries.set(k, fetch(`/files/${k}`).then((r) => (r.ok ? r.json() : null)).catch(() => null));
  return S.summaries.get(k);
}
const snippetUrl = (c, rel) => `/files/${c.review_dir}/${rel}`;
const RESULT = { "matches intake": ["agrees with intake", "ok"], "value taken from evidence": ["fills a blank", "human"],
  conflict: ["conflicts with intake", "err"] };

function extractedList(c) {
  const box = h("div", { class: "extracted" });
  bundleJson(c, "extraction.json").then((x) => {
    if (!x) return;
    box.replaceChildren(...x.documents.map((d) => h("div", { class: "xdoc" },
      h("div", { class: "xdoc-head" }, h("strong", {}, d.filename), ` · ${d.id} · ${d.type}`,
        h("span", { class: "tag" }, d.extraction === "pdf_text"
          ? `extracted from PDF${d.pages ? `, ${plural(d.pages, "page")}` : ""}` : "seeded metadata")),
      ...d.notes.map((n) => h("div", { class: "xnote" }, `⚠ ${n.message}`)),
      h("ul", { class: "xrows" }, ...d.rows.map((r) => {
        const [label, tone] = RESULT[r.status] || [r.status, "idle"];
        return h("li", {},
          r.snippet ? h("button", { class: "snip", type: "button", title: "Show where this was read",
            onclick: () => showSnippet(c, r, d) }, h("img", { src: snippetUrl(c, r.snippet), alt: `${r.key} on the document` }))
            : h("span", { class: "snip none" }, "—"),
          h("span", { class: "k" }, r.key.replaceAll("_", " ")),
          h("span", { class: "v" }, r.value || "—"),
          h("span", { class: "ref" }, r.ref),
          h("span", { class: `pill tone-${tone}` }, label));
      })))));
  });
  return box;
}

function issuesList(c, tone) {
  const box = h("div", { class: "issues" });
  Promise.all([bundleJson(c, "fields.json"), bundleJson(c, "validation_summary.json")]).then(([f, sum]) => {
    const parts = [];
    const missing = f ? f.missing.filter((r) => r.state === "missing") : [];
    if (missing.length) parts.push(h("div", { class: "grp" }, "Missing information"), h("ul", { class: "problems" },
      ...missing.map((r) => h("li", { class: "tone-err" }, h("span", { class: "cell" }, r.form_item), r.label,
        h("span", { class: "act" }, `→ Fill it in the intake workbook${r.refs.length ? ` (${r.refs[0]})` : ""}`)))));
    const all = sum ? Object.values(sum.issues_by_sheet || {}).flat()
      .sort((x, y) => (x.status === "error" ? 0 : 1) - (y.status === "error" ? 0 : 1)) : [];
    const shown = all.slice(0, 5);
    if (shown.length) parts.push(h("div", { class: "grp" }, "Problems"), h("ul", { class: "problems" },
      ...shown.map((i) => h("li", { class: `tone-${i.status === "error" ? "err" : "warn"}` },
        h("span", { class: "cell" }, i.cell || ""), i.message, i.action ? h("span", { class: "act" }, `→ ${i.action}`) : null)),
      all.length > shown.length ? h("li", { class: `tone-${tone}` }, `+ ${all.length - shown.length} more in the review report`) : null));
    box.replaceChildren(...parts);
  });
  return box;
}

function showSnippet(c, r, d) {
  $("snipImg").src = snippetUrl(c, r.snippet);
  $("snipImg").alt = `${r.key} on ${d.filename}`;
  $("snipCap").textContent = `${r.key.replaceAll("_", " ")}: ${r.value} · ${d.filename}, ${r.location}` +
    (r.bbox ? ` · box [${r.bbox.join(", ")}] pt` : "");
  $("snipDlg").showModal();
}

// ------------------------------------------------------------------ form fields & their sources
const STATE_LABEL = { direct: "from intake", transformed: "reformatted", derived: "derived", constant: "fixed rule",
  missing: "missing", conflict: "conflict", human_required: "for a person" };
function renderFields(c) {
  bundleJson(c, "fields.json").then((f) => {
    if (S.selected !== c.id || !f) return;
    $("fieldsCount").textContent = `${f.filled.length} filled · ${f.missing.length} missing or in conflict · ` +
      `${f.for_a_person.length} left for a person`;
    const cov = f.coverage;
    $("coverageLine").textContent = `Mapping: the official form has ${cov.total} fields. ${cov.mapped} are mapped to ` +
      `intake data, ${cov.human_only} are left for a person (signatures, dates), ${cov.not_applicable + cov.unsupported} ` +
      `are not used for this application${cov.unmapped ? `, ${cov.unmapped} unmapped` : ", none unmapped"}.`;
    const rows = [...f.missing, ...f.filled, ...f.for_a_person];
    $("fieldsBody").replaceChildren(...rows.map((r) => {
      const fromDoc = r.sources.some((s) => s.kind === "evidence");
      const st = r.state === "direct" && fromDoc && !r.sources.some((s) => s.kind === "intake") ? "from document"
        : STATE_LABEL[r.state] || r.state;
      return h("tr", { class: `tone-${r.chip === "error" ? "err" : r.chip === "human" ? "human" : "ok"}` },
        h("td", { title: `PDF field: ${r.pdf_field}` }, h("span", { class: "item" }, r.form_item), h("br"), r.label),
        h("td", { class: "val" }, r.value === "" || r.value === null ? "—" : String(r.value)),
        h("td", {}, h("span", { class: "pill" }, st)),
        h("td", { class: "cites" }, ...(r.sources.length ? r.sources.map((s) => h("span", {
          class: `cite ${s.kind}`, title: `${s.document}${s.label ? ` · ${s.label}` : ""}${s.location ? ` · ${s.location}` : ""}` },
        s.ref)) : [h("span", { class: "fine" }, r.reason || "—")])));
    }));
  });
}

function renderSteps(c) {
  const defs = [["Read intake & documents", stepRead(c)], ["Check", stepCheck(c)],
    ["Approve for submission", stepApprove(c)], ["Generate & verify", stepGenerate(c)]];
  $("steps").replaceChildren(...defs.map(([title, d]) => h("li", { class: `step tone-${d.tone}` },
    h("span", { class: "ic", "aria-hidden": "true" }, d.spin ? h("span", { class: "spin" }) : d.icon),
    h("div", { class: "ttl" }, title, title.startsWith("Approve") ? h("small", {}, "a person, never the software") : null),
    h("div", { class: "sum" }, d.sum || "\u00a0", d.code ? h("span", { class: "code" }, d.code) : null),
    d.extraction ? extractedList(c) : null,
    d.problems ? issuesList(c, d.tone) : null)));
}

// ------------------------------------------------------------------ the one next action
function renderCta(c) {
  const a = [];
  const tamper = () => h("button", { class: "btn link", type: "button", onclick: () => act(c, "tamper") }, "Try to tamper with the intake");
  if (c.inputs_changed_after_approval && c.state !== "FAILED")
    a.push(h("div", { class: "notice" }, "The intake changed after approval. Generating the PDF will be refused."));
  switch (c.state) {
    case "READY_FOR_REVIEW": case "REVIEW_REQUIRED":
      a.push(h("button", { class: "btn primary big", type: "button", onclick: () => openApprove(c) }, "Review & approve"));
      a.push(h("button", { class: "btn", type: "button", onclick: () => showReport(c) }, "Open review report"));
      break;
    case "BLOCKED":
      a.push(h("button", { class: "btn primary big", type: "button", onclick: () => showReport(c, "#is") }, "See what to fix"));
      a.push(h("p", { class: "hint" }, "Correct the listed cells in the workbook and save it into the inbox again: it is re-checked automatically."));
      break;
    case "APPROVED":
      a.push(h("button", { class: "btn primary big", type: "button", disabled: !S.health.can_generate,
        onclick: () => act(c, "fill") }, "Generate PDF"));
      a.push(tamper());
      a.push(h("p", { class: "hint" }, "Demo: “tamper” changes one cell after approval, to show the PDF is then refused."));
      break;
    case "VERIFIED":
      a.push(h("a", { class: "btn primary big", href: `/files/${c.bundle_dir}/I-90-filled.pdf`, target: "_blank", rel: "noopener" }, "Open PDF"));
      a.push(h("a", { class: "btn", href: `/files/${c.bundle_dir}/audit.json`, download: "" }, "Download audit trail"));
      a.push(tamper());
      break;
    case "FAILED": case "INPUT_ERROR":
      a.push(h("button", { class: "btn primary big", type: "button", onclick: () => act(c, "rereview") }, "Check again"));
      if (c.error && c.error.code === "APPROVAL_INVALIDATED")
        a.push(h("p", { class: "hint" }, "Checking again builds a new review package from the changed intake. It needs a fresh approval."));
      break;
    default: break;
  }
  $("cta").replaceChildren(...a);
  $("cta").hidden = !a.length;
}

// ------------------------------------------------------------------ details: report, PDF, technical stages
function frameIn(box, holder, src, title) {
  holder.dataset.src = src;
  if (!box.open) return;
  const cur = holder.querySelector("iframe");
  if (!cur || cur.dataset.src !== src) holder.replaceChildren(h("iframe", { title, src, "data-src": src }));
}

function reportSrc(c) {
  if (c.state === "VERIFIED" && c.bundle_dir) return `/files/${c.bundle_dir}/report.html`;
  return c.review_dir ? `/files/${c.review_dir}/report.html` : null;
}

function showReport(c, anchor = "") {
  const box = $("reportBox");
  box.open = true;
  frameIn(box, $("reportFrame"), reportSrc(c) + anchor, `${c.title}: review report`);
  box.scrollIntoView({ behavior: "smooth", block: "start" });
}

function fmt(stage, s) {
  if (!s) return "";
  if (s.status === "failed") return `${s.code || "FAILED"}: ${s.error || "check failed"}`;
  if (s.status === "running") return "running…";
  const n = (v) => (v === undefined ? "?" : v);
  switch (stage) {
    case "load_intake": return `${n(s.values)} values · sha ${s.sha || ""}`;
    case "load_evidence": return s.documents ? `${plural(s.documents, "document")} · ${plural(s.values, "value")}` : "no evidence supplied";
    case "normalize": return `${n(s.corroborated)} corroborated · ${n(s.conflicts)} conflicts`;
    case "map_fields": return `${n(s.fields)} fields mapped · ${n(s.filled)} filled`;
    case "validate": return `${n(s.rules)} checks · ${plural(n(s.errors), "error")} · ${plural(n(s.warnings), "warning")}`;
    case "coverage": return `${s.coverage} · ${n(s.fields)} PDF fields · ${n(s.unmapped)} unmapped`;
    case "gate": return s.state ? s.state.replaceAll("_", " ") : "";
    case "package_hash": return s.package_id || "";
    case "publish_review": return "review report published";
    case "check_approval": return `${s.approval_id || ""} · ${s.approved_by || "?"}`;
    case "rehash_inputs": return "inputs identical to the approved package";
    case "fill_pdf": return `${n(s.fields)} fields · ${s.mode} save${s.signature_kept ? " · Adobe signature intact" : ""}`;
    case "verify_l1": return `${n(s.checked)} values read back`;
    case "verify_l2": return `${n(s.widgets)} appearance streams`;
    case "verify_l3_pdfium": case "verify_l3_poppler": return `${n(s.filled)} regions visible · ${n(s.outside_px)} px changed elsewhere`;
    case "publish_bundle": return `${s.bundle || ""} (atomic)`;
    default: return "";
  }
}

const ICON = { done: ["✓", "ok"], failed: ["✗", "err"], running: ["…", "run"], pending: ["○", "idle"] };
function renderTech(c) {
  const row = (id) => {
    const s = (c.stages || {})[id];
    const [ic, tone] = ICON[s ? s.status : "pending"] || ICON.pending;
    return h("li", { class: `tone-${tone}` }, h("span", { class: "k" }, ic), h("span", {}, S.health.labels[id] || id),
      h("span", { class: "ms" }, s && s.ms !== undefined ? `${s.ms} ms` : ""), h("span", { class: "r" }, fmt(id, s)));
  };
  const all = [...S.health.stages.review, ...S.health.stages.fill];
  const done = all.filter((id) => (c.stages || {})[id] && c.stages[id].status === "done").length;
  $("techCount").textContent = `${done} of ${all.length} done`;
  $("stages").replaceChildren(h("li", { class: "grp" }, "Automated review"), ...S.health.stages.review.map(row),
    h("li", { class: "grp" }, "Generate & verify (after approval)"), ...S.health.stages.fill.map(row));
  const acts = [];
  if (c.state === "VERIFIED") acts.push(h("button", { class: "btn small", type: "button", onclick: () => verifyBundle(c) }, "Re-check output hashes"));
  if (c.package_id) acts.push(h("span", { class: "fine mono" }, c.package_id));
  $("techActions").replaceChildren(...acts);
}

// ------------------------------------------------------------------ render
function renderCase() {
  const c = S.cases.get(S.selected);
  $("welcome").hidden = !!c;
  $("case").hidden = !c;
  if (!c) return;
  const [label, tone] = status(c);
  $("caseTitle").textContent = c.title;
  const when = c.updated_at ? new Date(c.updated_at) : null;
  $("caseSub").textContent = [c.package_id ? `Package ${c.package_id}` : null,
    when && !Number.isNaN(when.getTime()) ? `updated ${when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : null]
    .filter(Boolean).join(" · ");
  $("caseStatus").className = `status tone-${tone}`;
  $("caseStatus").textContent = label;
  renderSteps(c);
  renderCta(c);
  renderTech(c);
  $("fieldsBox").hidden = !c.review_dir;
  if (c.review_dir) renderFields(c);
  const src = reportSrc(c);
  $("reportBox").hidden = !src;
  if (src) { $("reportLink").href = src; frameIn($("reportBox"), $("reportFrame"), src, `${c.title}: review report`); }
  const pdf = c.state === "VERIFIED" && c.bundle_dir ? `/files/${c.bundle_dir}/I-90-filled.pdf` : null;
  $("pdfBox").hidden = !pdf;
  if (pdf) frameIn($("pdfBox"), $("pdfFrame"), pdf, `${c.title}: filled PDF`);
}

function renderAll() { renderSidebar(); renderCase(); }
function select(id) {
  if (S.selected !== id) { $("reportBox").open = false; $("pdfBox").open = false;
    $("reportFrame").replaceChildren(); $("pdfFrame").replaceChildren(); }
  S.selected = id; S.want = null; renderAll();
}

// ------------------------------------------------------------------ actions
async function loadDemo() {
  try {
    const r = await api("/api/scenarios/all", { method: "POST" });
    S.want = r.cases[0];
    if (S.cases.has(S.want)) select(S.want);
    toast(`${plural(r.cases.length, "demo case")} added. Each is checked automatically.`);
  } catch (e) { toast(`${e.code}: ${e.message}`, "err"); }
}

async function act(c, what) {
  try {
    if (what === "tamper") {
      const r = await api(`/api/cases/${c.id}/tamper`, { method: "POST" });
      toast(`Changed ${r.changed} after approval. Trying to generate again…`);
    } else await api(`/api/cases/${c.id}/${what}`, { method: "POST" });
  } catch (e) { toast(explain(e) === e.message ? `${e.code}: ${e.message}` : explain(e), "err"); }
}

async function verifyBundle(c) {
  try {
    const r = await api(`/api/cases/${c.id}/verify`);
    toast(r.ok ? "Every output file still matches its recorded hash." : `Problem: ${r.problems.join("; ")}`, r.ok ? "ok" : "err");
  } catch (e) { toast(`${e.code}: ${e.message}`, "err"); }
}

function openApprove(c) {
  const dlg = $("approveDlg");
  $("apCase").textContent = c.title;
  $("apReport").href = reportSrc(c) || "#";
  const warn = c.state === "REVIEW_REQUIRED";
  $("apAckWrap").hidden = !warn;
  $("apAckText").textContent = `I accept the ${plural((c.counts || {}).warnings || 0, "warning")} shown in step 2`;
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
  if (c.state === "REVIEW_REQUIRED" && !$("apAck").checked) { $("apErr").textContent = "Please accept the warnings first."; return; }
  try {
    const by = $("apBy").value.trim();
    await api(`/api/cases/${c.id}/approve`, { method: "POST",
      body: JSON.stringify({ by, reviewed: $("apReviewed").checked, ack_warnings: $("apAck").checked }) });
    try { localStorage.setItem("fp.reviewer", by); } catch { /* ignore */ }
    dlg.close();
    toast("Approved. Next: Generate PDF.", "ok");
  } catch (err) { $("apErr").textContent = err.message; }
});

async function upload(file, evidence = [], title = "") {
  const fd = new FormData();
  fd.append("intake", file);
  for (const f of evidence) fd.append("evidence", f);
  fd.append("title", title);
  const res = await fetch("/api/cases", { method: "POST", body: fd });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(body.message || res.statusText), { code: body.code || res.status });
  S.want = body.case;
  if (S.cases.has(S.want)) select(S.want);
  return body;
}

$("uploadForm").addEventListener("submit", async (e) => {
  if (e.submitter && e.submitter.value === "cancel") return;
  e.preventDefault();
  try {
    await upload($("upIntake").files[0], [...$("upEvidence").files], $("upTitle").value.trim());
    $("uploadDlg").close(); $("uploadForm").reset();
  } catch (err) { $("upErr").textContent = `${explain(err)} ${err.message}`; }
});

// ------------------------------------------------------------------ live events
function applyEvent(ev) {
  if (ev.type === "case") {
    const c = ev.case;
    S.cases.set(c.id, c);
    if (S.want === c.id || !S.selected) { select(c.id); return; }
    renderSidebar();
    if (S.selected === c.id) renderCase();
  } else if (ev.type === "stage") {
    const c = S.cases.get(ev.case_id);
    if (!c) return;
    c.stages = { ...(c.stages || {}), [ev.stage]: { status: ev.status, ...ev.info } };
    if (S.selected === ev.case_id) renderCase();
  } else if (ev.type === "removed") {
    S.cases.delete(ev.case_id);
    if (S.selected === ev.case_id) S.selected = S.cases.size ? S.cases.keys().next().value : null;
    renderAll();
  }  // "note" events (the tamper notice) are already shown by the action's own toast
}

async function refresh() {
  const r = await api("/api/cases");
  S.cases = new Map(r.cases.map((c) => [c.id, c]));
  if (S.selected && !S.cases.has(S.selected)) S.selected = null;
  if (!S.selected && r.cases.length) S.selected = r.cases[0].id;
  renderAll();
}

function connect() {
  const es = new EventSource("/api/events");
  es.onopen = () => refresh().catch(() => {});
  es.onmessage = (m) => { try { applyEvent(JSON.parse(m.data)); } catch (err) { console.error(err); } };
}

// ------------------------------------------------------------------ wiring
$("demoBtn").addEventListener("click", loadDemo);
$("welcomeDemoBtn").addEventListener("click", loadDemo);
$("addBtn").addEventListener("click", () => { $("upErr").textContent = ""; $("uploadDlg").showModal(); });
for (const [box, holder, title] of [["reportBox", "reportFrame", "review report"], ["pdfBox", "pdfFrame", "filled PDF"]])
  $(box).addEventListener("toggle", () => { if ($(box).open && $(holder).dataset.src) frameIn($(box), $(holder), $(holder).dataset.src, title); });

let dragDepth = 0;
document.addEventListener("dragenter", (e) => { if ([...e.dataTransfer.types].includes("Files")) { dragDepth++; $("dropOverlay").hidden = false; } });
document.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("dropOverlay").hidden = true; });
document.addEventListener("dragover", (e) => e.preventDefault());
document.addEventListener("drop", async (e) => {
  e.preventDefault(); dragDepth = 0; $("dropOverlay").hidden = true;
  const files = [...e.dataTransfer.files];
  const intakes = files.filter((f) => f.name.toLowerCase().endsWith(".xlsx"));
  const ev = files.filter((f) => /\.(pdf|ya?ml)$/i.test(f.name));
  if (!intakes.length) { toast("Drop an .xlsx intake workbook, optionally with its supporting PDF documents.", "err"); return; }
  for (const f of intakes) {
    try { await upload(f, intakes.length === 1 ? ev : [], f.name.replace(/\.xlsx$/i, "")); }
    catch (err) { toast(`${f.name}: ${explain(err)} ${err.message}`, "err"); }
  }
});

(async () => {
  try { S.health = await api("/api/health"); }
  catch (e) { document.body.prepend(h("div", { class: "notice" }, `Cannot reach the FormPilot server: ${e.message}`)); return; }
  const f = S.health.form;
  $("formLine").textContent = `Fills USCIS Form ${f.id}${f.official ? ` (official edition ${f.edition_date})` : " (synthetic test form)"}` +
    " from a client intake sheet · runs on this computer only";
  $("inboxPath").textContent = "inbox";
  $("inboxPath").title = S.health.inbox;
  $("disclaimer").textContent = S.health.disclaimer;
  await refresh();
  connect();
})();

# Architecture

FormPilot is an **evidence-grounded form automation** pipeline. The demo fills an I-90-shaped form from a
fictional intake workbook. What it is really demonstrating is the control flow around the fill: every value is
traced, validated, approved by a human against a hash, generated, and then independently verified.

```
                    forms/manifest.yaml ── form edition (sha256-pinned) ── mapping YAML (bound to that sha256)
                                   │                                          │
 intake.xlsx ──► loaders/xlsx ──┐  │                                          │
                                ├─► normalize ──► ClientProfile (IR) ──► mapping engine ──► FieldRecord × N
 evidence/*.pdf ──► loaders/ ───┘   typed values, sources,                transforms, derivations,
                    evidence        corroborations, conflicts             constants, human-required
                                                                               │
                         rules registry (structural · semantic · cross-field · eligibility · source-consistency)
                         + coverage (every PDF field classified) + integrity (edition/mapping checks)
                                                                               │
                                                       gate: BLOCKED | REVIEW_REQUIRED | READY_FOR_REVIEW
                                                                               │
                         ReviewPackage (immutable) ── canonical JSON ── package_sha256
                                                                               │
   formpilot review ──► out/review-PKG…/ (review.json, report.html, validation_summary.json, coverage)
   formpilot approve ─► out/approvals/APR….json   (bound to package_sha256 + component hashes [+ HMAC])
   formpilot fill ────► rebuild package from current inputs ─► hashes equal? ─► fill copy in staging
                         ─► L1 readback ─► L2 appearances ─► L3 visual ×2 renderers ─► atomic publish
                         ─► out/PKG…/ (I-90-filled.pdf, audit.json, report.html, verification.json, BUNDLE.json)
                            or out/failed-…/failure.json (no PDF)
```

## Design principles

* **Claude-independent core.** `src/formpilot` is a deterministic Python package with a CLI and works without
  Claude. The Claude skill (`.claude/skills/uscis-i90-fill`) orchestrates and explains, and cannot bypass the gate.
* **One intermediate representation.** Loaders produce source-referenced raw values. `normalize` produces a
  `ClientProfile` that knows nothing about Excel or I-90. Mapping is the only form-specific step, so a new
  input format (JSON, OCR output) or a new form (I-765) plugs in at one seam each. Neither is implemented:
  the scope is deliberately I-90 plus Excel plus text-PDF documents (and seeded YAML metadata).
* **Everything that influences output is hashed.** Intake bytes, the evidence directory (relative paths and
  contents), mapping and intake schema, form PDF, validation results and gate. The package hash covers the
  normalized profile and every field record. Timestamps, file locations and the environment are kept *outside*
  the hash.
* **The review package is the contract.** The reviewer approves `package_sha256`. `fill` does not trust
  `review.json`. It rebuilds the package from the current inputs (with the approval's `validation_as_of` date)
  and requires every hash to match. The first mismatch is reported precisely: `APPROVAL_INVALIDATED: input_sha256 mismatch`.
* **Environment drift is not approval drift.** Python/library/renderer versions are fingerprinted and recorded.
  A change yields `REPRODUCIBILITY_WARNING` and full re-verification, but does not invalidate the approval,
  because the human approved content, not a toolchain.
* **Outputs are atomic bundles.** All files are staged, hashed into `BUNDLE.json` (written last), and renamed
  into place in one `os.rename`. A failure leaves only `failed-…/failure.json`. Bundles are immutable and
  tamper-evident (`formpilot verify-bundle`).

## Module map

| Module | Responsibility |
|---|---|
| `loaders/xlsx.py` | safe workbook ingestion (container checks, limits, no formulas), cell references |
| `loaders/evidence.py` | evidence loading: PDFs extracted, YAML metadata ingested (strict schema, `fictional: true`, path confinement) |
| `loaders/documents.py` | text-PDF extraction: document templates, label anchors, page + bbox per value, warnings instead of guesses |
| `snippets.py` | image snippet of each extracted value's box (sensitive values pixelated) |
| `loaders/types.py` | typed parsing; parse failures become cell-referenced errors, never crashes |
| `normalize.py` | `ClientProfile`; evidence reconciliation (corroborate / conflict / fill blank), doc-type target resolution |
| `mapping.py` | mapping spec + engine; transforms; derivations; conditions; one `FieldRecord` per mapped field |
| `rules.py` | validator registry and profile rules, by category |
| `gate.py` | attach results to records, review flags, gate decision, integrity results |
| `coverage.py` | classify every PDF field: mapped, human_only, unsupported, not_applicable, unmapped |
| `review_package.py` | build the immutable package and its hashes |
| `approval.py` | approval creation, HMAC, expiry, hash comparison |
| `environment.py` | fingerprint + drift comparison |
| `pdf_utils.py` | inventory (types, exports, choice options, `/MaxLen`, tooltips), value translation, permission-respecting fill |
| `render.py`, `verify_pdf.py` | two renderers; three verification levels |
| `publish.py` | atomic bundles, failure records, bundle verification, retention |
| `report.py` + `templates/report.html.j2` | review dashboard (autoescaped, PII-masked by default) |
| `pipeline.py`, `cli.py` | review / approve / fill orchestration, CLI |
| `progress.py` | optional stage events (no-op by default; never hashed) for the live UI |
| `server/` | `formpilot serve`: FastAPI app, single worker thread, inbox watcher, SSE event bus, static dashboard |
| `schemas.py`, `docs_gen.py` | generated schemas and reference docs, checked in CI |

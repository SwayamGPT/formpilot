# PDF compatibility (Phase 0 spike)

The official USCIS PDF is the project's largest technical uncertainty, so it was investigated **before** any
package code was written. This document records what was tested, what was found, and the strategy the
pipeline uses.

## Status at a glance

| Edition | Status |
|---|---|
| `fixture-2026-11` (synthetic, I-90-shaped) | **GO.** All five spike questions pass; used by tests and CI. |
| Official current I-90 | **Not yet tested.** `www.uscis.gov` answered automated downloads from the build environment with *403 Access Denied* (CDN bot protection). We did not try to get around that. The spike must be re-run on the official file before any mapping for it is written. |

The fixture is **not** an official form and is stamped "SYNTHETIC TEST FIXTURE - NOT AN OFFICIAL USCIS FORM - DO
NOT FILE" on every page. It reproduces the awkward features government forms tend to have, so the strategy is
tested against them honestly:

* hybrid AcroForm + XFA (a stub XFA packet: `xfa: hybrid-simulated` in the manifest),
* text fields, checkboxes, radio groups (one widget per option),
* a text field with **three widgets** on different pages (repeated A-Number header),
* a `/Sig` signature field and a read-only "barcode" field.

## Questions and findings (fixture)

Run `python spike/pdf_spike.py <form.pdf> <workdir> [--strip-xfa] --json findings.json`. The committed output for
the fixture is `docs/spike/fixture-findings.json`.

| # | Question | Fixture finding |
|---|---|---|
| 1 | AcroForm, XFA, or both? | Hybrid: 89 AcroForm fields plus an `/XFA` array. Dynamic XFA (no AcroForm widgets) would be a **no-go** for pypdf; `inspect_pdf` classifies it and the review gate blocks it. |
| 2 | Fillable programmatically? | Yes. Types: 57 `/Tx`, 31 `/Btn`, 1 `/Sig`. One read-only field (barcode). No duplicate terminal names. |
| 3 | Usable checkbox/radio export values? | Checkboxes: a single on-state `/Yes`. Radios: one export per option (`/M`, `/F`, `/LPR`, …). FormPilot reads real export names from the PDF rather than assuming `/Yes`. |
| 4 | Do filled values render in independent viewers? | Yes, in **PDFium** (Chromium's engine, via pypdfium2, form environment initialised) and **Poppler** (`pdftoppm`). |
| 5 | Is layout damaged? | No. A full-page diff with every field rectangle masked changed **0 pixels** on every page, in both renderers. |

## Renderer behaviour that shaped the verifier

These were measured in the spike and are pinned by tests in `tests/test_pdf_mapping.py`:

1. **With an appearance stream present, neither renderer regenerates from `/V`.** Setting `/V` while keeping the
   blank appearance renders as blank (0 changed pixels). So a visible value proves the appearance we wrote is real,
   and a stale appearance is caught by level 3 (`test_stale_appearance_is_caught_by_levels_2_and_3`).
2. **With the appearance stream deleted, both renderers synthesise one from `/V`.** A purely visual check would
   wrongly pass. This is why level 2 (appearance-stream inspection) is a separate, mandatory check
   (`test_missing_appearance_is_caught_by_level_2`).
3. PDFium in pypdfium2 is built **without XFA**. For a hybrid file it renders the AcroForm layer, which is the
   layer we fill. Its "no XFA support" notice is expected and is suppressed in operator output.
4. A correct `/V` alone proves nothing about what a person will see, and a visible value proves nothing about
   `/V`. Hence three independent levels.

## Chosen strategy

* **Never modify the original.** The blank PDF's SHA-256 is pinned in `forms/manifest.yaml` and re-checked
  before and after every fill. Output goes to a staging directory.
* **Fill with pypdf** `update_page_form_field_values(auto_regenerate=False)`. It writes `/V` and generates an
  appearance stream for **every widget** of a text field (all three header widgets were verified). Buttons
  get `/V` on the field and `/AS` on each widget. pypdf keeps the field's border and background (`/MK`).
* **`/NeedAppearances` false.** Viewers display the appearance streams we verified, rather than regenerating
  their own.
* **Strip `/XFA` from the output copy only.** XFA-aware viewers (e.g. Adobe Acrobat) prefer the XFA datasets,
  which we do not update, so they would show an empty form. *Acrobat behaviour could not be tested in the build
  environment; re-verify this on the official edition with Acrobat Reader.*
* **Unsupported by design:** `/Sig` fields and signature-date fields (human-required), read-only computed
  barcode fields (classified `unsupported` in coverage).

## Verification levels (implemented in `src/formpilot/verify_pdf.py`)

| Level | What it proves | Fails when |
|---|---|---|
| 1 Dictionary readback | every approved value is in `/V`, and every other mapped field is blank/Off | wrong or extra values, filled signature |
| 2 Appearance streams | each widget of each filled text field has an `/N` stream containing the value; each button has exactly one widget in the approved `/AS` state with a matching appearance | missing/stale appearance, wrong radio state |
| 3a Visual, field regions | per renderer: filled regions change ≥ 8 px vs blank; empty regions change ≤ 3 px; for radios only the selected option's widget may change | value invisible, wrong option drawn |
| 3b Visual, full page | per renderer: pixels changed **outside all field rects** ≤ 0.01 % of the page | overlays, font/layout damage, shifted content |

Fewer than two working renderers is itself a verification failure.

## Adding the official edition (checklist)

1. Download `i-90.pdf` and `i-90instr.pdf` manually from uscis.gov; commit as `forms/i-90.pdf` and
   `forms/i-90-instructions.pdf` (public domain U.S. government works).
2. `python spike/pdf_spike.py forms/i-90.pdf /tmp/spike --json docs/spike/official-findings.json`, with and
   without `--strip-xfa`. If the classification is `dynamic XFA`, stop: pypdf cannot fill it reliably.
3. `formpilot inspect forms/i-90.pdf --json /tmp/inventory.json`; note multi-widget fields, export values and
   read-only fields.
4. Add an edition to `forms/manifest.yaml` (real `edition_date`, `sha256`, `downloaded_at`, `page_count`).
5. Copy `i90_fields.yaml` to a new mapping bound to the new SHA-256 and rebind every `pdf_field`; run
   `formpilot coverage --edition <id>` until it reports `COMPLETE`.
6. Re-verify every eligibility rule citation against the downloaded instructions (`references/validation_rules.md`).
7. Open a filled output in Adobe Acrobat Reader to confirm the XFA-stripping decision.

# PDF compatibility (Phase 0 spike)

The official USCIS PDF is the project's largest technical uncertainty, so it was investigated **before** any
mapping was written for it. This document records what was tested, what was found and the strategy the pipeline
uses.

## Status at a glance

| Edition | Status |
|---|---|
| `official-2025-01-20`: official USCIS Form I-90, edition 01/20/25 (`forms/i-90.pdf`) | **GO.** Spike passed; mapping bound by SHA-256; coverage COMPLETE (195/195 fields classified); end-to-end fill verified at all three levels in both renderers. **Default edition.** |
| `fixture-2026-11`: synthetic I-90-shaped fixture (`forms/fixture/i-90-fixture.pdf`) | **GO.** Used by most tests (small, deterministic). Stamped "NOT AN OFFICIAL USCIS FORM". |

The official form and its Instructions (`forms/i-90instr.pdf`, edition 01/20/25) were downloaded from
uscis.gov by the repository owner and committed unmodified. The build environment's automated download had been
refused by the site's bot protection, and we did not try to get around that. Both files are pinned by SHA-256 in
`forms/manifest.yaml`.

Committed spike outputs: `docs/spike/official-2025-01-20-findings.json`, `docs/spike/fixture-findings.json`.
Re-run with `python spike/pdf_spike.py <form.pdf> <workdir> [--strip-xfa] --json findings.json`.

## Findings on the official form (edition 01/20/25)

| # | Question | Finding |
|---|---|---|
| 1 | AcroForm, XFA, or both? | **Hybrid** (Adobe LiveCycle Designer 6.5): 195 AcroForm fields plus an `/XFA` packet. Not dynamic XFA, so pypdf can fill it. |
| 2 | Fillable programmatically? | Yes. 111 `/Tx`, 78 `/Btn`, 6 `/Ch` (state lists, height). No multi-widget fields, no duplicate names. **49 fields are read-only** in the AcroForm layer (7 of them computed barcodes; see below). |
| 3 | Usable checkbox/radio export values? | Yes, but **there are no radio groups**. Every "select one" item is a set of separate checkbox fields sharing a base name, each with its own on-state: `P2_checkbox1[0]` = `/1a`, `[1]` = `/1b`, `[2]` = `/1c`. Some exports contain spaces (`/ APT `). FormPilot reads every export name from the PDF. |
| 4 | Do filled values render in independent viewers? | Yes, in PDFium and Poppler, for text, comb, choice and checkbox fields (including read-only ones). |
| 5 | Is layout damaged? | No. 0 changed pixels outside field rectangles on all 7 pages, in both renderers, in the end-to-end test. |

### Things the official form has that the fixture did not

* **Encryption with restricted permissions.** The file opens without a password, but an owner password sets
  `/P -1036`: printing and **filling form fields are allowed**, **modifying the document is not**. pypdf would
  otherwise write an *unencrypted* copy, silently dropping those restrictions. FormPilot therefore:
  * refuses to fill a file whose permissions forbid filling (`FILL_NOT_PERMITTED`);
  * **keeps the `/XFA` packet** when modification is not permitted, because removing it is a structural change.
    The decision is recorded in `verification.json → fill.decisions`;
  * **re-encrypts the output (AES-128) with the original permission flags**, an empty user password and a fresh
    random owner password that is never stored.
* **Read-only fields unlocked by XFA scripts.** Prior-name fields, unit numbers, the Section A/B reason boxes,
  the interpreter language and the Part 8 header copies are locked in the AcroForm layer. In Adobe's XFA
  rendering, scripts unlock them when the triggering box is ticked. The mapping fills such a field only when it
  carries a `read_only_ok` reason; otherwise coverage reports a type problem and filling is refused.
* **Comb fields.** The A-Number is a comb field (one character per box). pypdf draws one text operator per
  character, so level-2 verification reassembles every string drawn in the appearance stream (`shown_text`)
  instead of searching for the literal value. This was found on the official form; the fixture had no comb
  fields.
* **Choice fields with their own option lists.** States (63 options) and height. Values must be one of the form's
  export values: inches are `0`–`11`, **not** `06`, although the Instructions' example says "09". A value
  outside the list becomes `missing` rather than being written.
* **Character limits (`/MaxLen`).** For example street 25, city 20, ZIP 5. A longer value would be truncated by
  viewers, so `fits_form_field` is an error that asks for an abbreviation or a Part 8 continuation. ZIP+4 is
  written as the 5-digit ZIP (`zip5` transform).
* **Weight as three single-digit fields**, with the Instructions' rule that unknown, under 30 or over 699 pounds
  is entered as `000`.
* A non-widget page annotation: every loop checks `/Subtype /Widget` before treating an annotation as a field.

## Renderer behaviour that shaped the verifier

Measured on both forms and pinned by tests in `tests/test_pdf_mapping.py`:

1. **With an appearance stream present, neither renderer regenerates from `/V`.** A stale appearance shows the
   blank field, so a visible value proves the appearance we wrote is real. This is caught at level 3.
2. **With the appearance stream deleted, both renderers synthesise one from `/V`,** so a purely visual check would
   wrongly pass. Level 2 (appearance-stream inspection) is therefore separate and mandatory.
3. PDFium in pypdfium2 is built **without XFA**, as is Poppler, so both render the AcroForm layer, which is the
   layer we fill.

## Chosen strategy

* **Never modify the original.** Each form's SHA-256 is pinned in the manifest and re-checked before and after
  every fill. Output goes to a staging directory.
* **Fill with pypdf** `update_page_form_field_values(auto_regenerate=False)`. This writes `/V` and an appearance
  stream for every text/choice widget, and `/V` + `/AS` for buttons.
* **`/NeedAppearances` false**, so viewers display the appearances we verified.
* **XFA:** removed from the output copy only when the document's permissions allow modification (the fixture);
  kept otherwise (the official form).
* **Encryption:** preserved with the original permission flags.
* **Not filled by design:** signatures and signature dates (human-required), preparer/interpreter statements,
  accommodation details, Part 8 narrative, computed 2D barcodes, foreign-address fields, and the commuter and
  automatic-conversion reasons. Each is classified with a reason in the coverage report.

## Verification levels (`src/formpilot/verify_pdf.py`)

| Level | What it proves | Fails when |
|---|---|---|
| 1 Dictionary readback | every approved value is in `/V`, and every other mapped field is blank/Off | wrong or extra values, filled signature |
| 2 Appearance streams | each text/choice widget's `/N` stream draws exactly the value (choices: their display text; comb fields reassembled); each button has exactly one widget in the approved `/AS` state with a matching appearance | missing/stale appearance, wrong state |
| 3a Visual, field regions | per renderer: filled regions change ≥ 8 px vs blank; empty regions change ≤ 3 px | value invisible, wrong box drawn |
| 3b Visual, full page | per renderer: pixels changed **outside all field rects** ≤ 0.01 % of the page | overlays, font/layout damage |

Fewer than two working renderers is itself a verification failure.

## Viewer checks on the official output

| Viewer | How | Result |
|---|---|---|
| PDFium (Chromium's engine) | automated, level 3 on every fill | values visible; 0 px changed outside fields on all 7 pages |
| Poppler | automated, level 3 on every fill | same |
| PDF.js 4.10.38 (Firefox's engine), `enableXfa: true` | manual check on `PKG-d67053db8dab` | classifies the form as *not pure XFA* and renders the AcroForm layer: 6/6 probe values present in the output (0/6 in the blank) |
| Adobe Acrobat Reader | manual check by the repository owner on `PKG-d67053db8dab` (Acrobat cannot run in the build environment) | **filled values shown correctly** |

Ordering note: the Phase 0 spike ran on the synthetic fixture before any package code was written. The official
PDF only became available later (committed by the owner), and its spike ran before the official mapping was
written. That spike found the encryption, comb, choice and read-only behaviours listed above.

## Notes

* **Adobe Acrobat (resolved).** Acrobat is XFA-aware, and because the official form's permissions forbid
  modification, the XFA packet stays in the output. The open question was whether Acrobat would show the filled
  AcroForm values or the unfilled XFA datasets. The repository owner opened `PKG-d67053db8dab/I-90-filled.pdf`
  in Adobe Acrobat Reader and the filled values display correctly. Re-check this for any new edition: a
  different XFA design could behave differently.
* The output's `/P` is written as the unsigned 32-bit form of the original value; the permission bits are
  identical.

## Adding a new edition (checklist)

1. Commit the new PDF and Instructions unmodified under `forms/`.
2. Run the spike (with and without `--strip-xfa`) and commit the findings JSON. Stop if the form is dynamic XFA.
3. `formpilot inspect <pdf> --json /tmp/inventory.json`: check field types, exports, read-only flags, `/MaxLen` and choice options.
4. Add the edition to `forms/manifest.yaml` (edition date, SHA-256 of form and Instructions).
5. Create a mapping bound to the new SHA-256. Run `formpilot coverage --edition <id>` until COMPLETE.
6. Re-check every eligibility rule and citation against the new Instructions (`references/validation_rules.md`).
7. Add a test module like `tests/test_official_edition.py`.

---
name: uscis-i90-fill
description: >-
  Prepare a USCIS Form I-90 (Application to Replace Permanent Resident Card) draft from a client intake
  workbook (.xlsx) and supporting PDF documents (values extracted), with per-field source references, validation, a hash-bound
  human approval gate, and verified PDF output. Use when asked to fill, prepare, check or review an I-90 from
  an intake sheet, or to explain where a value on a generated I-90 came from. Technical demonstration with
  fictional data only.
---

# USCIS I-90 fill (FormPilot)

FormPilot is a technical demonstration using fictional data. It is not affiliated with USCIS, does not provide
legal advice, and does not determine immigration eligibility. Generated documents require independent human
verification before submission.

**Your role is orchestration and explanation.** The deterministic Python package (`src/formpilot`) owns
parsing, mapping, validation, approval checks, filling and verification. You run it, read what it reports,
and explain that to the user. You never substitute your own judgement for its results.

## 1. Purpose and supported form

- Form: **I-90**. Default edition `official-2025-01-20`, the official USCIS form (edition 01/20/25, `forms/i-90.pdf`).
  `fixture-2026-11` is a synthetic test form; if a run used it (`--edition fixture-2026-11`), say so.
- Each edition has its own mapping in `mapping/`, bound by SHA-256. Field documentation:
  `references/field_mapping_<edition>.md`. Rules and their Instructions page citations: `references/validation_rules.md`.
- The generated PDF is an incremental save of the official form: its Adobe usage-rights signature, permissions,
  PDF version and XFA packet are untouched (a full rewrite made Acrobat show grey ink). Its filled values have been checked
  in PDFium, Poppler, PDF.js and Adobe Acrobat Reader (docs/PDF_COMPATIBILITY.md).

## 2. Required inputs

- Intake workbook `.xlsx` following `schemas/intake.schema.yaml`: sheets Client, Addresses, Card,
  Biographics, Contact. Column B = value, column D = machine key. `.xlsm`, macros and formulas are rejected.
- Optional evidence directory of supporting **text PDFs** (permanent resident card, marriage certificate, passport,
  marked FICTIONAL). FormPilot extracts each value from the text layer at its printed label, with page and box; it
  does **not** OCR scans. Unreadable documents and missing labels are reported as warnings, never guessed. YAML files
  (`schemas/evidence.schema.yaml`) are hand-written, **manually seeded** metadata: describe them that way.

## 3. Operational constraints (never break these)

- Never fabricate applicant information or fill a gap with a plausible guess.
- Never infer or state a legal eligibility determination. Eligibility rules are flags for attorney review.
- Never silently resolve conflicting sources, and never tell the user which source is "probably right".
- Never populate a field without a traceable source or an explicitly documented derivation/constant rule.
- Never fill applicant, interpreter or preparer signatures, dates of signature or certifications.
- Never run `approve` on the user's behalf. Approval is a human act; ask the user to run it, or run it only
  after the user explicitly tells you, in this conversation, that they (named) approve this package.
- Never use `--force` unless the user states this is authorised testing; it also needs
  `FORMPILOT_ALLOW_FORCE=1`. It cannot override integrity, eligibility or conflict errors, so do not try.
- Never bypass, edit or regenerate `review.json`, `approval.json`, `BUNDLE.json` or the mapping to get past
  a failure. Never use `--show-pii` unless the user asks for an unredacted report and accepts the exposure.
- Always cite workbook cells (`Client!B12`) or evidence references (`DOC-001 p.1`) when you report a value or
  an issue.
- Always verify the generated output (step 9) before reporting success.

## 4. Workflow

For a visual demo, `formpilot serve` starts the local dashboard (inbox, live pipeline, approve button). It
drives the same pipeline and the same gates; this skill's constraints apply there too, and approval stays a human
click. In chat, use the CLI as below.

Run commands from the repository root. Pass exact paths. Each step prints a `next:` line with the real path
quoted for the user's shell; use that rather than relying on shell globbing, which PowerShell and cmd don't do. Either `python -m formpilot …` (with `PYTHONPATH=src`) or the wrapper
`python .claude/skills/uscis-i90-fill/scripts/run.py …`.

1. **Discover.** Find the intake workbook and any evidence directory. Confirm they are the files the user
   means. If there is no workbook, stop and ask; do not create one from conversation details.
2. **Execute (validate).** `run.py validate <intake.xlsx> --evidence <dir>`. Exit code 0 = READY_FOR_REVIEW,
   1 = REVIEW_REQUIRED, 2 = BLOCKED.
3. **Review package.** `run.py review <intake.xlsx> --evidence <dir>`. This publishes
   `out/review-PKG-…/` with `review.json`, `report.html`, `validation_summary.json` and `coverage.txt`.
4. **Interpret.** Read `validation_summary.json`. It groups issues by workbook sheet, each with its cell,
   message, expected value and action. Read `coverage.txt` for unmapped fields.
5. **Communicate.** Report the gate state first. Then list issues grouped by sheet, each with its exact cell
   reference, what is wrong, what is expected and the action. Report conflicts as "Client!B2 and DOC-001 p.1
   disagree"; do not pick one. Point the user to `report.html` for the field-by-field provenance.
6. **Request corrections.** If BLOCKED, ask the user to correct the workbook or evidence and re-run step 3.
   Do not produce, or describe as ready, any submission document.
7. **Request approval.** If READY_FOR_REVIEW or REVIEW_REQUIRED, ask the user to review `report.html` and run:
   `run.py approve out/review-PKG-…/review.json --by "<their name>"` (add `--ack-warnings` only if they have
   reviewed the warnings). Explain that `--by` is a recorded label, not proof of identity.
8. **Generate.** Only with an approval file: `run.py fill out/approvals/APR-….json`. If it fails with
   `APPROVAL_INVALIDATED: <component> mismatch`, something changed after approval. Explain which component,
   and send the user back to step 3. Never work around it.
9. **Verify.** Run `run.py verify-bundle out/PKG-…/`. Read `verification.json`: level 1 (dictionary readback),
   level 2 (appearance streams) and level 3 (visual, per renderer, including the full-page diff) must all be
   `ok`. Report any `REPRODUCIBILITY_WARNING` entries (the environment changed since approval; verification
   was re-run and passed).

## 5. Error handling

| Code | Meaning | What you do |
|---|---|---|
| `INPUT_REJECTED`, `MACRO_CONTENT_REJECTED`, `FORMULA_NOT_ALLOWED` | unsafe or malformed workbook | explain the cell or part; ask for a clean `.xlsx` |
| `UNKNOWN_INTAKE_KEY`, `DUPLICATE_INTAKE_KEY`, `INTAKE_STRUCTURE`, `EVIDENCE_SCHEMA` | structure problem | report the location; do not edit the file yourself unless asked |
| `APPROVAL_REFUSED` | package BLOCKED, or warnings not acknowledged | explain; return to corrections or review |
| `APPROVAL_INVALIDATED` / `APPROVAL_EXPIRED` / `APPROVAL_UNVERIFIABLE` | approval no longer matches | re-review and re-approve; never edit the approval |
| `VERIFICATION_FAILED` | filled PDF failed a check; nothing was published | report the failing level and field from `out/failed-*/failure.json` |

## 6. Final response format

```
Form I-90 (<edition>, <official|SYNTHETIC FIXTURE>) · <package_id> · <gate state | GENERATED & VERIFIED>
Issues (by sheet):   <sheet> · <cell> · <message> → <action>      (or "none")
Conflicts:           <ref> vs <ref> on <field> (unresolved)       (or "none")
Human action needed: signatures/dates in Parts 5–7; approval if pending
Outputs:             report: <path>  ·  PDF: <path or "not generated">  ·  audit: <path>
Verification:        L1 ok · L2 ok · L3 pdfium ok / poppler ok     (only after fill)
```

Close with the one-sentence disclaimer above.

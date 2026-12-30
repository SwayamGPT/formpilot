# FormPilot

**Evidence-grounded form automation:** fill a government form from a client intake workbook, with a source
reference for every field, five categories of validation, a hash-bound human approval gate, and a filled PDF
that is independently verified before it is released.

The demo target is USCIS **Form I-90** (Application to Replace Permanent Resident Card). A local web dashboard
shows the automation running; the same deterministic Python package also has a CLI and a Claude Agent Skill.

![Live pipeline: cases arrive in the watched inbox and every stage reports as it runs](docs/img/01-live-pipeline.png)

## 60-second demo

```bash
pip install -r requirements.lock && pip install --no-deps -e .
```

```bash
formpilot serve
```

Your browser opens on `http://127.0.0.1:8765`. Click **Load demo cases**: three fictional clients land in the
watched inbox and are checked automatically. Each case is shown as four steps: **Read intake & documents → Check →
Approve for submission → Generate & verify**, with one button for the next action. Step 1 shows every value
extracted from the client's PR card PDF and exactly where it was read. On the clean case click **Review & approve**, then
**Generate PDF**. Then click **Try to tamper with the intake** to watch the integrity check refuse a changed
case. The 5-minute talk track is in [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). PDF generation needs Poppler
(see Quick start).

| Values extracted from the client's PR card, cross-checked with the intake | Exactly where each value was read |
|---|---|
| ![Extraction](docs/img/02-ready-for-review.png) | ![Snippet](docs/img/06-extraction-snippet.png) |
| **Every form field with its source citation** | **Missing information and problems, each with the cell to fix** |
| ![Fields and sources](docs/img/07-fields-and-sources.png) | ![Missing and problems](docs/img/05-missing-and-problems.png) |
| **Approved, generated, verified three ways** | **Tampering after approval is refused** |
| ![Verified bundle](docs/img/03-verified.png) | ![Tamper rejected](docs/img/04-tamper-rejected.png) |

What the dashboard is showing:
- **Automation:** a watched inbox (drop a workbook in the folder or onto the page), live progress through four
  steps (the 17 underlying stages, with timings, are under "Technical stages"), and atomic, verified output bundles.
- **Clear next step:** problems are listed inline with the exact cell and what to do; one primary button per case.
- **Human in the loop:** nothing is generated until a person approves a specific package (bound by SHA-256).
- **Safety:** local only (127.0.0.1), no network calls, no LLM sees client data, PII masked in the UI.

> **Disclaimer.** FormPilot is a technical demonstration using fictional data. It is not affiliated with USCIS,
> does not provide legal advice, and does not determine immigration eligibility. Generated documents require
> independent human verification before submission.

> **Form editions.** The default is the **official USCIS Form I-90, edition 01/20/25** (`forms/i-90.pdf`,
> committed unmodified with its Instructions and pinned by SHA-256). A synthetic I-90-shaped fixture
> (`forms/fixture/`, stamped "NOT AN OFFICIAL USCIS FORM") is kept for fast deterministic tests; select it with
> `--edition fixture-2026-11`. The filled official PDF has been checked in PDFium, Poppler, PDF.js and Adobe Acrobat
> Reader. Compatibility findings for both editions: [`docs/PDF_COMPATIBILITY.md`](docs/PDF_COMPATIBILITY.md).

## The six capabilities, and where to see them

| Capability | In the dashboard | Under the hood |
|---|---|---|
| **Intake document upload** | **+ Add case**, or drop an `.xlsx` with its PDFs on the page or into the watched inbox folder | `server/workspace.py`: `.xlsx` + `.pdf` only, size limits, macro/formula/PDF checks |
| **Information extraction** | Step 1 lists every value read from each PDF, with an image of where it was read | `loaders/documents.py`: text layer + label anchors, page and box per value, no OCR, no guessing |
| **USCIS form field mapping** | **Form fields & sources**: form item, value, PDF field name on hover; coverage of all 195 form fields | versioned mapping bound by SHA-256 to the official edition |
| **Validation and missing-field detection** | Step 2: "Missing information" first, then problems, each with its cell and the fix | rule registry (5 families), coverage, gate |
| **Source citations for populated fields** | Every filled field cites `Client!B4` and/or `DOC-001 p.1`; document citations open the snippet | provenance record per field, review report |
| **Human approval before submission** | Step 3 **Approve for submission**: name, "I reviewed", warnings acknowledged; FormPilot never submits | approval bound to the package SHA-256; generation re-checks every input |

## What it demonstrates

1. **Understanding client information.** A safe Excel loader produces a typed, source-referenced profile
   (`Client!B12`), and supporting PDFs are read for the values they show (`DOC-001 p.1`), which are
   cross-checked against the intake.
2. **Mapping to the right form fields.** A versioned mapping is bound by SHA-256 to one form edition. Each field
   uses one strategy: source, transform, documented derivation, approved constant, or human-required.
3. **Validating before acting.** Structural, semantic, cross-field, eligibility and source-consistency rules
   run from a registry. Eligibility rules are reason-specific flags for attorney review, each cited to a page of
   the edition 01/20/25 Instructions.
4. **Explaining every value.** Every mapped field has a provenance record, blanks included, with one of eight
   explicit states: `direct · transformed · derived · constant · missing · conflict · not_applicable · human_required`.
5. **Detecting missing, conflicting and unsupported information.** Evidence that disagrees with the intake is
   surfaced, never resolved. Every field discovered in the PDF is classified in a coverage report.
6. **Respecting the real form.** On the official PDF, every "select one" item is a group of separate checkboxes,
   many fields are unlocked only by XFA scripts, values must fit `/MaxLen` and choice lists, and the file is
   encrypted with "fill forms only" permissions. The output keeps those permissions and the XFA packet.
7. **Reproducible, reviewable output.** An immutable review package with a canonical hash; approval bound to
   that hash; three-level verification (dictionary, appearance streams, two independent renderers with
   field-region and full-page diffs); atomic, tamper-evident output bundles.

## Quick start

Requires Python 3.12+ and **Poppler** (`pdftoppm`), the second independent renderer. Poppler isn't a pip
package. `fill` stops with `RENDERER_MISSING` before filling anything if it can't find it.

| OS | Install Poppler |
|---|---|
| Windows | `choco install poppler`, `scoop install poppler`, `conda install -c conda-forge poppler`, or unzip a release from github.com/oschwartz10612/poppler-windows and add its `Library\bin` to `PATH` |
| macOS | `brew install poppler` |
| Debian/Ubuntu | `sudo apt install poppler-utils` |

If `pdftoppm` isn't on `PATH`, point `FORMPILOT_PDFTOPPM` at it, e.g. in PowerShell
`$env:FORMPILOT_PDFTOPPM = "C:\tools\poppler\Library\bin\pdftoppm.exe"`.

```bash
pip install -r requirements.lock && pip install --no-deps -e .
```

```bash
python examples/make_examples.py
```

The clean scenario, end to end. Each command prints the exact `next:` command (with the real paths, quoted for
your shell), so you can copy it from one step to the next:

```bash
formpilot review examples/intake_exemplar.xlsx --evidence examples/evidence/exemplar
```

Open `out/review-PKG-…/report.html` and review it, then record the approval. Paste the `next:` line, putting
your name in place of `<your name>`:

```bash
formpilot approve out/review-PKG-*/review.json --by "Demo Reviewer"
```

```bash
formpilot fill out/approvals/APR-*.json
```

```bash
formpilot verify-bundle out/PKG-*/
```

The `*` patterns work in **every shell, including Windows PowerShell and cmd**, which pass wildcards through
unexpanded: FormPilot expands them itself. If a pattern matches more than one file, for example after several
review runs, FormPilot asks for the exact path (`AMBIGUOUS_PATH`) instead of guessing. Use the `next:` line, or
remove old outputs with `formpilot clean --older-than 0`.

Without installing, use `PYTHONPATH=src python -m formpilot …` or `python .claude/skills/uscis-i90-fill/scripts/run.py …`.

## Demo scenarios

| Inputs | Result | Shows |
|---|---|---|
| `intake_exemplar.xlsx` + `evidence/exemplar` | READY_FOR_REVIEW → approved → verified PDF | the happy path; evidence corroborates intake |
| `intake_with_errors.xlsx` | BLOCKED | future DOB, 5-digit A-Number, bad ZIP/phone, missing physical address, each with its cell and action |
| `intake_conflict.xlsx` + `evidence/conflict` | BLOCKED (not forceable) | A-Number and country of birth disagree with the PR card; likely birth/citizenship swap |
| `intake_name_change.xlsx` + `evidence/name_change` | REVIEW_REQUIRED | card shows the *prior* name and is matched to it; missing name-change document flagged |
| `intake_name_change.xlsx` + both PDFs in `documents/` | READY_FOR_REVIEW | the marriage certificate is extracted and backs the name change |
| `intake_conditional.xlsx` | BLOCKED (eligibility flag) | conditional resident whose 2-year card is not lost/stolen/etc. but expiring: Instructions p.1 route this to I-751/I-829 |
| exemplar, then edit any cell after approval | `APPROVAL_INVALIDATED: input_sha256 mismatch` | nothing published; only `out/failed-…/failure.json` |

## Outputs

A **review bundle** `out/review-PKG-…/` contains `review.json` (the hashed package), `report.html`,
`validation_summary.json` (issues grouped by sheet with cell, expected value and action) and `coverage.txt/json`.

A **final bundle** `out/PKG-…/` contains `I-90-filled.pdf`, `audit.json` (package, approval, environment at
approval and at fill, every field record, every validation result, verification), `verification.json`,
`report.html`, a copy of the approval, and `BUNDLE.json` (hashes of every file, written last).

The report is a review dashboard. It shows overview tiles, coverage, field review by form Part with
expandable lifecycle details, issues and corrections, evidence traceability (`DOC-001 p.1 → Client!B4 → Part 1,
Item 3.a`), and a PDF preview with each mapped field outlined and linked to its record. Sensitive values are
masked unless `--show-pii --i-acknowledge-pii-exposure` is passed.

## Claude Agent Skill

`.claude/skills/uscis-i90-fill/SKILL.md` defines the workflow Claude follows: discover → execute → interpret →
communicate (exact cells) → request corrections → request approval → generate → verify. It also sets hard
constraints: never fabricate, never decide eligibility, never resolve conflicts, never sign, never approve or
force on its own, never claim success before verification. The gate lives in Python, so the skill cannot
bypass it. `references/` holds the generated field mapping and rule documentation.

## Project layout

```
src/formpilot/      deterministic package (no Claude dependency)
.claude/skills/     Claude skill: SKILL.md, mapping YAML, generated references, wrapper scripts
forms/              manifest.yaml (pinned editions), official i-90.pdf + i-90instr.pdf, synthetic fixture
schemas/            intake contract (hand-written) + generated JSON Schemas
templates/          report.html.j2
examples/           make_examples.py + generated fictional workbooks and document PDFs (stamped FICTIONAL)
spike/              Phase 0 fixture generator and PDF compatibility spike
docs/               ARCHITECTURE · PROVENANCE_MODEL · VALIDATION_DESIGN · THREAT_MODEL · PDF_COMPATIBILITY
tests/              offline pytest suite (security, provenance, coverage, PDF, approval, end-to-end)
```

## Development

```bash
ruff check src tests examples scripts
```

```bash
mypy
```

```bash
pytest -q
```

```bash
formpilot schemas --check
```

```bash
python scripts/check_repo_hygiene.py
```

CI (`.github/workflows/tests.yml`) runs all of the above on Python 3.12 and 3.13 with Poppler installed.

## Not in scope (yet)

OCR of scanned documents (extraction reads text PDFs only), other intake formats, other
forms, authenticated reviewers or server-held signing keys. The architecture leaves a seam for each.

## License

Copyright (c) Swayam Gupta. Source-available and free to use for any purpose. You may change your own copy and send pull requests, but you may not copy the code into another project or use it to build a clone. See [LICENSE](LICENSE) for the full terms.

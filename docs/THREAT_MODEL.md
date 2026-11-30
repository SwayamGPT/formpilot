# Threat model

Scope: a single operator running FormPilot locally on fictional data, as a demonstration of production-aware
handling of immigration data. FormPilot is **not** a hardened multi-user service. The limits are stated below.

## Assets

Applicant identifiers (A-Number, SSN, USCIS account number), addresses, contact details, DOB; the integrity of
what a reviewer approved; the integrity of the generated form.

## Threats and controls

| Threat | Control | Test |
|---|---|---|
| Macro / embedded content in the workbook | `.xlsx` only; zip parts inspected for `vbaProject.bin`, ActiveX, OLE embeddings and macro content types **before** parsing; openpyxl never executes code; external links not loaded | `test_security.py` |
| Formula injection / computed values | formulas in value or source cells rejected with the cell address | `test_rejects_formula_in_value_cell` |
| Zip bombs, huge workbooks | byte, uncompressed, sheet and row limits | `test_rejects_oversize_and_too_many_sheets` |
| Malicious YAML | `yaml.safe_load` only, size cap, strict Pydantic schemas (`extra=forbid`) | `test_evidence_requires_fictional_flag_and_safe_yaml` |
| Malicious or disguised PDF documents | `%PDF-` magic bytes required on upload and load; ≤ 5 MB, ≤ 10 pages, encrypted files rejected; only the text layer is read (no JavaScript, no rendering of untrusted actions); PDFium calls serialised; documents must be marked FICTIONAL | `test_extraction.py::test_unsafe_documents_are_rejected`, `test_upload_refuses_disguised_documents` |
| Path traversal via evidence filenames | bare-filename pattern + resolution confined to the evidence dir; symlinks rejected | `test_evidence_filename_traversal_rejected`, `test_evidence_symlink_rejected` |
| HTML/script injection into the report | Jinja2 autoescaping on, `StrictUndefined`, no `|safe` on data | `test_html_is_autoescaped` |
| PII in logs | `RedactingFilter` on every handler; error messages scrubbed in the CLI | `test_logging_filter_redacts` |
| PII in reports | sensitive keys masked by default; `--show-pii` needs `--i-acknowledge-pii-exposure`, adds a visible banner, and is recorded in `BUNDLE.json`; filled-page images shown only with that acknowledgement | `test_redaction.py` |
| PII in git | `out/` ignored; CI guard fails if outputs or PDFs outside `forms/` are tracked | `scripts/check_repo_hygiene.py` |
| Output exposure on disk | files `0600`, directories `0700`; `formpilot clean --older-than N` retention | `test_scenario_1_clean_flow` |
| PII sent to external services | the pipeline makes no network calls and sends no data to any LLM; the Claude skill only reads FormPilot's own (masked) summaries unless the user asks otherwise | design review |
| Input changed after approval | approval bound to `package_sha256` + component hashes; fill rebuilds and compares | `test_approval.py`, scenario 4 |
| Approval file edited | optional HMAC-SHA256 over the canonical approval (`FORMPILOT_APPROVAL_KEY`); once a key is configured, unsigned approvals are rejected | `test_hmac_protects_the_approval_file` |
| Stale approvals | 30-day expiry | `test_expired_approval` |
| Forged review package | `approve` recomputes the body hash and verifies the review bundle's `BUNDLE.json` | `test_edited_review_json_cannot_be_approved` |
| Partial / misleading outputs | atomic staging + rename; failures leave only `failure.json` with no PDF | `test_verification_failure_publishes_nothing` |
| Tampering with a delivered bundle | `BUNDLE.json` hashes every file; `verify-bundle` | `test_bundles_are_immutable_and_tamper_evident` |
| Stripping or breaking the government form's own protections | encrypted or usage-rights-signed originals are saved incrementally: original bytes, Adobe signature, encryption, permissions, PDF version and XFA stay untouched, and every fill verifies this; filling is refused if the form forbids it | `test_official_end_to_end_fill_and_verification`, `test_full_rewrite_would_break_the_usage_rights_signature` |
| Web UI exposure (`formpilot serve`) | binds to 127.0.0.1 (other hosts need an explicit acknowledgement flag); state-changing requests with a foreign `Origin` are refused (CSRF); uploads use the same loader checks plus size limits and sanitized names; bundle files are served read-only from the output folder (traversal returns 404); data is inserted into the page with `textContent` only | `tests/test_server.py` |
| Silent mapping/form drift | mapping pinned to the form's sha256; manifest pins the form; coverage flags unmapped fields | `test_mapping_coverage.py` |
| Agent overreach (Claude approves or forces) | approval and force are separate CLI acts with environment gates; SKILL.md forbids them without explicit user instruction; the gate is in Python, not in the prompt | `SKILL.md` constraints |

## What the approval does **not** prove

* `approved_by` is a **recorded label**, not an authenticated identity. There is no login or signature PKI.
* The HMAC shows the approval file was not modified **only while the key stays secret**. Anyone with the key
  (or with write access to the environment that holds it) can mint approvals.
* Hashes prove the inputs are unchanged since approval. They say nothing about whether the inputs are *true*.

A production system would add authenticated reviewers, server-held signing keys, an append-only audit log
and access control around `out/`.

# Provenance model

Every mapped PDF field yields exactly one `FieldRecord`, **including fields left blank**. Nothing is silently
omitted. Beyond the mapping, every field *discovered in the PDF* is classified by the coverage report.

## Field record (lifecycle of one value)

```json
{
  "id": "p1_family_name",
  "pdf_field": "P1_Line3a_FamilyName",
  "form_item": "Part 1, Item 3.a",
  "page": 1,
  "kind": "text",
  "value": "Fictitia",
  "state": "direct",
  "keys": ["family_name"],
  "source_refs": [
    {"kind": "intake", "document": "intake_exemplar.xlsx", "sheet": "Client", "cell": "B4",
     "label": "Family Name (Last)", "reliability": "client_reported"},
    {"kind": "evidence", "document": "fictional_pr_card.pdf", "doc_id": "DOC-001", "page": 1,
     "location": "Surname line, card front", "reliability": "document_seeded"}
  ],
  "transformation": {"type": "direct_mapping", "original": "Fictitia", "applied": "Fictitia"},
  "confidence": {"value": null, "method": "not_scored", "reason": "Source is manually structured (intake workbook)"},
  "validation": {"status": "passed", "rules": ["name_characters", "required"], "results": ["…"]},
  "review": {"required": false, "status": "not_required", "reason": null}
}
```

## States

| State | Meaning | Must carry |
|---|---|---|
| `direct` | copied from a source unchanged | ≥ 1 source ref, transformation `direct_mapping` |
| `transformed` | formatted/normalized (date → MM/DD/YYYY, enum → export value) | source refs, original + applied |
| `derived` | computed by a documented rule (e.g. checkbox from application reason) | all source refs used, derivation text citing them |
| `constant` | fixed value from an approved rule (e.g. `R-ADDR-US`) | a `rule` source ref with `approved_rule` reliability |
| `missing` | required information unavailable | reason |
| `conflict` | sources disagree; **nothing is written** | every conflicting source ref, reason |
| `not_applicable` | field genuinely does not apply (e.g. prior name when the name did not change) | reason |
| `human_required` | a human must supply or attest (signatures, signature dates, certifications) | reason; never filled |

`tests/test_provenance.py` enforces these invariants for all demo scenarios, and `tests/test_end_to_end.py`
enforces them again on the `audit.json` written to disk.

## Four separate concepts (never conflated)

| Concept | Where | Example |
|---|---|---|
| Source reliability | `source_refs[].reliability` | `client_reported`, `document_extracted` (read from a PDF, with `page` and `bbox`), `document_seeded`, `approved_rule` |
| Extraction confidence | `confidence` | `extraction_engine` for values read from a PDF (exact label match on the text layer, no probabilistic score), `not_scored` for the intake and seeded metadata. A confident extraction never means the value is *true*. |
| Validation status | `validation.status` | `passed` / `warning` / `error` |
| Human verification | `review.status` | `pending` → `approved` (with the approval id) in the final audit |

## Evidence: extraction, ingestion and reconciliation

* **Extraction (text PDFs):** `src/formpilot/loaders/documents.py` reads a supporting PDF's text layer with
  PDFium, recognises the document by its title (`schemas/document_templates.yaml`: permanent resident card,
  marriage certificate, passport) and finds each value next to, or directly below, its printed label. Every value
  keeps `page` and `bbox` (PDF points), and the review bundle has an image snippet of that box
  (`evidence/DOC-001-a_number.png`; sensitive values pixelated unless unredacted output was requested).
  Deterministic: the same PDF always gives the same values and package hash.
* **What extraction refuses to do:** there is no OCR and no guessing. A page with no text layer, an unknown
  document, a label that is missing or printed twice: each becomes a `document_extraction` **warning** (the case
  needs a person) and no value. Only documents marked `FICTIONAL` are accepted; PDFs must be small, unencrypted
  and at most 10 pages.
* **Ingestion (seeded metadata):** a YAML file can still describe a document by hand
  (`fictional: true`, `extraction_method: manually_seeded`, reliability `document_seeded`), for documents
  FormPilot cannot read. A YAML file naming a PDF takes precedence over extracting that PDF.
* **Reconciliation (implemented):** each evidence value is compared to the intake. Representation-level
  differences are normalized for comparison only (`A-000-123-456` ≡ `A000123456`). Outcomes:
  * equal: the evidence ref is added as **corroboration**;
  * intake blank: the evidence value is used, with both refs visible;
  * different: a `Conflict` holding both values and refs. The field becomes `conflict`, nothing is written,
    and the gate is BLOCKED.
* **Document-type awareness:** a permanent resident card shows the name *as on the card*. When the intake says
  the name has changed, card name values are reconciled against the **prior** name fields, not the current
  name. This avoids a false conflict (`tests/test_normalize.py`).

## Derived profile values

Some form choices depend on a computation over several intake values. These are added to the profile by
`normalize.py`, never guessed, and they cite every input cell. Example: `card_expires_after_16th_birthday`
(from `Client!B12` date of birth and `Card!B4` card expiration). It selects Part 2 box 2.g.1 or 2.g.2 on the
official form. If an input is missing or in conflict, the value is not created, and the dependent field becomes
`missing`.

## Traceability chain shown in the report

`DOC-001 p.1 (Surname line)` → matches `Client!B4` → fills `Part 1, Item 3.a` → `P1_Line3a_FamilyName` on page 1
(highlighted in the PDF preview).

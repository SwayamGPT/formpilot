# Validation design

The full, generated rule list is in `.claude/skills/uscis-i90-fill/references/validation_rules.md`.

## Categories

| Category | Examples | Forceable with `--force`? |
|---|---|---|
| structural | required value blank; A-Number not 7–9 digits; bad ZIP; unparseable date | yes (testing only) |
| semantic | DOB in the future; height outside 2–8 ft | yes (testing only) |
| cross_field | physical address missing when it differs from mailing; admission before birth | yes (testing only) |
| eligibility | conditional resident using a non-Section-B reason; turned-14 under 14 | **no** |
| source_consistency | intake vs evidence disagree; likely birth/citizenship swap | **no** |
| integrity | mapping bound to another edition; mapped field missing or wrong type in the PDF | **no** |

`--force` additionally requires `FORMPILOT_ALLOW_FORCE=1`, is recorded in the approval (`forced: true`) and
is shown in the final report.

## Registry

Field validators are plain functions registered by name and referenced from the mapping YAML:

```yaml
validation:
  date_of_birth: {required: true, validators: [date_of_birth]}
  a_number:      {required: true, validators: [a_number]}
```

Profile rules (cross-field, eligibility, source consistency) always run. An unknown validator name in the
mapping is itself an integrity error. Every result has the same shape:

```json
{"rule": "date_of_birth", "category": "semantic", "status": "error",
 "message": "Date of birth is in the future", "source_ref": "Client!B12", "actual_value": "2035-01-01",
 "expected": "A real past date, applicant younger than 120", "action": "Correct the date of birth in the intake workbook"}
```

`actual_value` is masked for sensitive keys (A-Number, SSN, addresses, contact details, DOB).

## Eligibility rules are reason-specific flags, not determinations

Being a conditional resident does **not** make an I-90 invalid. The rule fires only for application reasons
outside Section B (e.g. an expiring 2-year card, which is generally handled by removing conditions on Form
I-751/I-829). A conditional resident whose card was lost may use the I-90, and the tests check both cases. Each
eligibility message tells the user to *flag for attorney review*. FormPilot never states that someone is or is
not eligible.

Every eligibility rule was checked against the official *Form I-90 Instructions, edition 01/20/25*
(`forms/i-90instr.pdf`), and each result cites the page. Checking them changed several rules:

* conditional residents: added the rule that a card expired or expiring within **90 days** cannot be replaced
  with Form I-90 *for any reason* (p.1). Previously only the reason was checked;
* reached 14th birthday: now requires the 14th birthday within the last 30 days and an unexpired card, and the
  2.g.1 / 2.g.2 box is **derived** from whether the card expires after the 16th birthday (pp.5-6). The
  Instructions conflict on the alternative reason (2.j vs 2.f), so that case is flagged rather than resolved;
* card expiring: a card not expiring within six months is now an **error** ("may be denied", p.5);
* card never received: a new warning, since this reason applies only when the card was returned as undeliverable (pp.4, 7);
* DHS error: the warning now says the **original** card is required, not a copy (pp.5, 7);
* weight: 30-699 lb; outside that the form takes `000` (p.8). Class of admission: the three-character code (p.4).

## Gate

* any error (or any `missing` / `conflict` record) → **BLOCKED**
* else any warning, review-flagged field, or unmapped PDF field → **REVIEW_REQUIRED** (approval needs `--ack-warnings`)
* else → **READY_FOR_REVIEW**

Even READY_FOR_REVIEW is not "final". It means the package is ready for a human to review and approve.

## Determinism

Date-relative rules use `validation_as_of` (stored in the package). `fill` re-runs validation with the
approval's date, so an unchanged input always reproduces the same `validation_sha256`. Approvals expire after
30 days by default (`FORMPILOT_APPROVAL_MAX_AGE_DAYS`), so stale date-relative judgements are not reused.

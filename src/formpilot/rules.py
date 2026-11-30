"""Validation rule registry.

Five categories (plus ``integrity`` for mapping/form problems):

* structural          – required values, formats (A-Number, ZIP, phone, dates parse)
* semantic            – plausible values (DOB in the past, height/weight ranges)
* cross_field         – relationships between values (physical address when different)
* eligibility         – application-reason-specific checks, phrased as *flags for attorney
                        review*; FormPilot never makes an eligibility determination
* source_consistency  – intake vs evidence disagreements, never auto-resolved

Field validators are referenced by name from the mapping YAML ``validation:`` section.
Profile rules always run.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable
from dataclasses import dataclass

from formpilot.mapping import MappingSpec
from formpilot.models import (
    Category,
    ClientProfile,
    FieldRecord,
    ProvenanceState,
    Scalar,
    Severity,
    ValidationResult,
)
from formpilot.redact import maybe_mask

#: All eligibility citations were checked against forms/i-90instr.pdf (edition 01/20/25, sha256 86904a56f7c9…).
INSTRUCTIONS = "Form I-90 Instructions (ed. 01/20/25)"


@dataclass(frozen=True)
class Context:
    today: dt.date
    sensitive: frozenset[str]
    mapping: MappingSpec


# --------------------------------------------------------------------------- field validators


@dataclass(frozen=True)
class FieldRule:
    name: str
    category: Category
    check: Callable[[Scalar, Context], str | None]  # returns failure message or None
    expected: str
    action: str
    cap: Severity | None = None  # never report worse than this, whatever the key's configured severity


FIELD_RULES: dict[str, FieldRule] = {}


def field_rule(name: str, category: Category, expected: str, action: str, cap: Severity | None = None) -> Callable[
        [Callable[[Scalar, Context], str | None]], Callable[[Scalar, Context], str | None]]:
    def deco(fn: Callable[[Scalar, Context], str | None]) -> Callable[[Scalar, Context], str | None]:
        FIELD_RULES[name] = FieldRule(name, category, fn, expected, action, cap)
        return fn
    return deco


def _digits(v: Scalar) -> str:
    return re.sub(r"\D", "", str(v))


def _as_date(v: Scalar) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(v))
    except ValueError:
        return None


@field_rule("name_characters", Category.STRUCTURAL, "Letters, spaces, hyphens, apostrophes and periods only",
            "Correct the name in the intake workbook")
def _name_chars(v: Scalar, ctx: Context) -> str | None:
    s = str(v)
    if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ .'\-]*", s):
        return "Name contains characters that are not accepted on the form"
    return "Name is longer than 40 characters" if len(s) > 40 else None


@field_rule("a_number", Category.STRUCTURAL, "7 to 9 digits, optionally written as A-123456789",
            "Copy the A-Number exactly from the permanent resident card")
def _a_number(v: Scalar, ctx: Context) -> str | None:
    s = str(v).strip().upper()
    if not re.fullmatch(r"A?-?\s?[\d\s-]+", s):
        return "A-Number contains unexpected characters"
    n = len(_digits(s))
    return None if 7 <= n <= 9 else f"A-Number has {n} digits"


@field_rule("uscis_account", Category.STRUCTURAL, "12 digits", "Correct the USCIS online account number or leave blank")
def _acct(v: Scalar, ctx: Context) -> str | None:
    return None if re.fullmatch(r"[\d\s-]+", str(v)) and len(_digits(v)) == 12 else \
        "USCIS online account number must be 12 digits"


@field_rule("ssn", Category.STRUCTURAL, "9 digits (AAA-GG-SSSS), not starting 000, 666 or 9",
            "Correct the Social Security Number or leave blank")
def _ssn(v: Scalar, ctx: Context) -> str | None:
    d = _digits(v)
    if len(d) != 9:
        return "SSN must have 9 digits"
    if d[:3] in {"000", "666"} or d[0] == "9" or d[3:5] == "00" or d[5:] == "0000":
        return "SSN is not in a valid issued range"
    return None


US_STATES = frozenset([
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
    "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC",
    "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "AS", "GU", "MP", "PR", "VI", "AA", "AE", "AP",
])


@field_rule("us_state", Category.STRUCTURAL, "Two-letter USPS state code", "Use the USPS abbreviation, e.g. NY")
def _state(v: Scalar, ctx: Context) -> str | None:
    return None if str(v).strip().upper() in US_STATES else f"'{v}' is not a USPS state code"


@field_rule("us_zip", Category.STRUCTURAL, "5 digits or ZIP+4 (12345-6789)", "Correct the ZIP code")
def _zip(v: Scalar, ctx: Context) -> str | None:
    return None if re.fullmatch(r"\d{5}(-?\d{4})?", str(v).strip()) else "ZIP code format is invalid"


@field_rule("phone", Category.STRUCTURAL, "10-digit U.S. phone number", "Correct the phone number")
def _phone(v: Scalar, ctx: Context) -> str | None:
    d = _digits(v)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) != 10:
        return "Phone number must have 10 digits"
    return None if d[0] not in "01" and d[3] not in "01" or d[3:6] == "555" else "Phone number is not a valid NANP number"


@field_rule("email", Category.STRUCTURAL, "an address like name@example.com", "Correct the email address")
def _email(v: Scalar, ctx: Context) -> str | None:
    return None if re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", str(v)) else "Email address format is invalid"


@field_rule("class_of_admission", Category.STRUCTURAL,
            "The three-character code on the card, typically one or two letters followed by a number, e.g. IR2 "
            "(Instructions p.4)", "Copy the class of admission code from the card")
def _coa(v: Scalar, ctx: Context) -> str | None:
    return None if re.fullmatch(r"[A-Z0-9]{3}", str(v).strip().upper()) else \
        "Class of admission must be the three-character code printed on the card"


@field_rule("date_of_birth", Category.SEMANTIC, "A real past date, applicant younger than 120",
            "Correct the date of birth in the intake workbook")
def _dob(v: Scalar, ctx: Context) -> str | None:
    d = _as_date(v)
    if d is None:
        return None  # format errors are reported by the parser
    if d > ctx.today:
        return "Date of birth is in the future"
    return "Date of birth is more than 120 years ago" if (ctx.today - d).days > 120 * 366 else None


@field_rule("past_date", Category.SEMANTIC, "A date that is not in the future", "Correct the date")
def _past(v: Scalar, ctx: Context) -> str | None:
    d = _as_date(v)
    return "Date is in the future" if d is not None and d > ctx.today else None


@field_rule("height_feet", Category.SEMANTIC, "2 to 8 feet", "Check the height")
def _hf(v: Scalar, ctx: Context) -> str | None:
    return None if isinstance(v, int) and 2 <= v <= 8 else "Height (feet) is outside 2–8"


@field_rule("height_inches", Category.SEMANTIC, "0 to 11 inches", "Check the height")
def _hi(v: Scalar, ctx: Context) -> str | None:
    return None if isinstance(v, int) and 0 <= v <= 11 else "Height (inches) must be 0–11"


@field_rule("weight", Category.SEMANTIC, "30 to 699 pounds; otherwise the form takes \"000\" (Instructions p.8)",
            "Confirm the weight; values outside 30-699 are entered as 000 as the Instructions direct",
            cap=Severity.WARNING)
def _w(v: Scalar, ctx: Context) -> str | None:
    return None if isinstance(v, int) and 30 <= v <= 699 else \
        "Weight is outside 30-699 lbs, so it will be entered as \"000\" as the Instructions direct"


# --------------------------------------------------------------------------- helpers


def _res(rule: str, category: Category, status: Severity, message: str, profile: ClientProfile, keys: list[str],
         ctx: Context, *, expected: str | None = None, action: str | None = None, citation: str | None = None,
         show_value_key: str | None = None) -> ValidationResult:
    refs = [r.ref for r in profile.refs(*keys)]
    shown = show_value_key or (keys[0] if keys else None)
    actual = None
    if shown is not None:
        fv = profile.get(shown)
        if fv is not None:
            raw = fv.value if fv.parse_error is None else fv.raw
            actual = maybe_mask(shown, raw, ctx.sensitive) if raw not in (None, "") else None
    return ValidationResult(rule=rule, category=category, status=status, message=message, keys=keys,
                            source_ref=refs[0] if refs else None, source_refs=refs, actual_value=actual,
                            expected=expected, action=action, citation=citation)


def _age_on(dob: dt.date, on: dt.date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


# --------------------------------------------------------------------------- profile rules

ProfileRule = Callable[[ClientProfile, Context], list[ValidationResult]]
PROFILE_RULES: dict[str, tuple[Category, ProfileRule]] = {}
PROFILE_RULE_DOCS: dict[str, str] = {}


def profile_rule(name: str, category: Category, description: str) -> Callable[[ProfileRule], ProfileRule]:
    def deco(fn: ProfileRule) -> ProfileRule:
        PROFILE_RULES[name] = (category, fn)
        PROFILE_RULE_DOCS[name] = description
        return fn
    return deco


def _require(p: ClientProfile, ctx: Context, rule: str, when: str, keys: list[str]) -> list[ValidationResult]:
    out = []
    for k in keys:
        fv = p.get(k)
        if fv is not None and not fv.present and fv.conflict is None:
            out.append(_res(rule, Category.CROSS_FIELD, Severity.ERROR, f"{k.replace('_', ' ')} is required when {when}",
                            p, [k], ctx, expected="A value", action=f"Fill in {k.replace('_', ' ')} in the intake "
                            f"workbook ({', '.join(r.ref for r in p.refs(k)) or 'add the row'})"))
    return out


@profile_rule(
    "physical_address_when_different", Category.CROSS_FIELD,
    "Physical street, city, state and ZIP are required when the physical address differs from the mailing address.")
def _physical(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("physical_same_as_mailing") is False:
        return _require(p, ctx, "physical_address_when_different", "the physical address differs from mailing",
                        ["physical_street", "physical_city", "physical_state", "physical_zip"])
    return []


@profile_rule("prior_name_when_changed", Category.CROSS_FIELD,
              "Family and given name as shown on the card are required when the name has legally changed.")
def _prior_name(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("name_changed") is True:
        return _require(p, ctx, "prior_name_when_changed", "the name has changed",
                        ["prior_family_name", "prior_given_name"])
    return []


@profile_rule(
    "interpreter_details", Category.CROSS_FIELD,
    "Interpreter language and names are required when an interpreter is used; 'reads English' and "
    "'interpreter used' must not both be No, and both Yes is a warning.")
def _interpreter(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    out: list[ValidationResult] = []
    if p.val("interpreter_used") is True:
        out += _require(p, ctx, "interpreter_details", "an interpreter is used",
                        ["interpreter_language", "interpreter_family_name", "interpreter_given_name"])
    if p.val("reads_english") is True and p.val("interpreter_used") is True:
        out.append(_res("interpreter_details", Category.CROSS_FIELD, Severity.WARNING,
                        "Both 'reads English' and 'interpreter used' are Yes; normally only one applies", p,
                        ["reads_english", "interpreter_used"], ctx, action="Confirm with the applicant"))
    if p.val("reads_english") is False and p.val("interpreter_used") is False:
        out.append(_res("interpreter_details", Category.CROSS_FIELD, Severity.ERROR,
                        "Applicant does not read English and no interpreter is recorded", p,
                        ["reads_english", "interpreter_used"], ctx, action="Record the interpreter details"))
    return out


@profile_rule("preparer_details", Category.CROSS_FIELD,
              "Preparer names are required when a preparer is used.")
def _preparer(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("preparer_used") is True:
        return _require(p, ctx, "preparer_details", "a preparer is used", ["preparer_family_name", "preparer_given_name"])
    return []


@profile_rule("unit_type_and_number", Category.CROSS_FIELD,
              "Apt/Ste/Flr and the unit number must be given together (warning).")
def _unit(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    out = []
    for prefix in ("mailing", "physical"):
        t, n = f"{prefix}_unit_type", f"{prefix}_unit_number"
        if p.present(t) != p.present(n):
            out.append(_res("unit_type_and_number", Category.CROSS_FIELD, Severity.WARNING,
                            f"{prefix.title()} address has a unit {'type' if p.present(t) else 'number'} "
                            "but not the other", p, [t, n], ctx, action="Provide both Apt/Ste/Flr and its number"))
    return out


@profile_rule("admission_after_birth", Category.CROSS_FIELD,
              "Date of admission cannot precede date of birth.")
def _admission(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    dob, doa = _as_date(p.val("date_of_birth")), _as_date(p.val("date_of_admission"))
    if dob and doa and doa < dob:
        return [_res("admission_after_birth", Category.CROSS_FIELD, Severity.ERROR,
                     "Date of admission is before date of birth", p, ["date_of_admission", "date_of_birth"], ctx,
                     expected="Admission on or after birth", action="Check both dates against the card")]
    return []


# ---- eligibility (flags for attorney review; never determinations)
# Every rule below was checked against the Form I-90 Instructions, edition 01/20/25 (forms/i-90instr.pdf).

SECTION_B_REASONS = {"lost_stolen_destroyed", "never_received", "mutilated", "dhs_error", "name_changed"}


def _days(a: dt.date, b: dt.date) -> int:
    return (b - a).days


def _birthday(dob: dt.date, years: int) -> dt.date:
    try:
        return dob.replace(year=dob.year + years)
    except ValueError:  # 29 February
        return dob.replace(year=dob.year + years, day=28)


@profile_rule(
    "conditional_resident_reason", Category.ELIGIBILITY,
    "Conditional residents must use Section B, whose only reasons are lost/stolen/destroyed, never received, "
    "mutilated, DHS error and name change. Any other reason is flagged (error, never forceable).")
def _conditional(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    status, reason = p.val("residence_status"), p.val("application_reason")
    if status == "CONDITIONAL" and reason is not None and reason not in SECTION_B_REASONS:
        return [_res("conditional_resident_reason", Category.ELIGIBILITY, Severity.ERROR,
                     f"Reason '{reason}' is not available to conditional permanent residents: Section B lists only "
                     "lost/stolen/destroyed, never received, mutilated, DHS error and name change. An expiring "
                     "2-year card is handled by a petition to remove conditions (Form I-751 or I-829), not by "
                     "Form I-90. Flag for attorney review.",
                     p, ["residence_status", "application_reason"], ctx, show_value_key="application_reason",
                     expected=f"One of: {', '.join(sorted(SECTION_B_REASONS))}",
                     action="Attorney to confirm the correct filing before any form is prepared",
                     citation=f"{INSTRUCTIONS}, p.1 (purpose; conditional residents) and pp.4, 6 (Sections A and B)")]
    return []


@profile_rule(
    "conditional_card_within_90_days", Category.ELIGIBILITY,
    "Conditional residents may not use Form I-90, for any reason, to replace a card that is expired or will "
    "expire within 90 days (error, never forceable).")
def _conditional_90(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    exp = _as_date(p.val("card_expiration_date"))
    if p.val("residence_status") != "CONDITIONAL" or exp is None:
        return []
    if _days(ctx.today, exp) <= 90:
        state = "has expired" if exp < ctx.today else f"expires in {_days(ctx.today, exp)} days"
        return [_res("conditional_card_within_90_days", Category.ELIGIBILITY, Severity.ERROR,
                     f"The conditional resident card {state}. Conditional residents may not use Form I-90 for any "
                     "reason when the card is expired or will expire within 90 days; the petition to remove "
                     "conditions (Form I-751 or I-829) applies instead. Flag for attorney review.",
                     p, ["residence_status", "card_expiration_date"], ctx, show_value_key="card_expiration_date",
                     expected="Card expiring more than 90 days from the validation date",
                     action="Attorney to confirm the correct filing",
                     citation=f"{INSTRUCTIONS}, p.1 (What Is the Purpose of Form I-90?)")]
    return []


@profile_rule(
    "turned_14_age", Category.ELIGIBILITY,
    "Reasons 2.g.1/2.g.2 need the 14th birthday within the previous 30 days and an unexpired card; which box "
    "applies depends on whether the card expires after the 16th birthday (derived, not chosen).")
def _turned_14(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("application_reason") != "turned_14":
        return []
    dob = _as_date(p.val("date_of_birth"))
    if dob is None:
        return []
    cite = f"{INSTRUCTIONS}, pp.5-6 (Item Numbers 2.g.1 and 2.g.2)"
    keys = ["application_reason", "date_of_birth"]
    since = _days(_birthday(dob, 14), ctx.today)
    out = []
    if since < 0:
        out.append(_res("turned_14_age", Category.ELIGIBILITY, Severity.ERROR,
                        "Reason is 'reached 14th birthday' but the applicant is not yet 14. The Instructions direct "
                        "reason 2.j when filing before the 14th birthday.", p, keys, ctx,
                        show_value_key="application_reason", action="Attorney to confirm the reason", citation=cite))
    elif since > 30:
        out.append(_res("turned_14_age", Category.ELIGIBILITY, Severity.ERROR,
                        f"The 14th birthday was {since} days ago; reasons 2.g.1/2.g.2 require filing within 30 days. "
                        "The Instructions are inconsistent on the alternative (the 2.g notes say 2.j; the 2.g.1 text "
                        "says 2.f). Flag for attorney review.", p, keys, ctx, show_value_key="application_reason",
                        action="Attorney to choose between 2.f and 2.j", citation=cite))
    exp = _as_date(p.val("card_expiration_date"))
    if exp is not None and exp < ctx.today:
        out.append(_res("turned_14_age", Category.ELIGIBILITY, Severity.ERROR,
                        "The card has expired, so reasons 2.g.1/2.g.2 cannot be used; the Instructions direct "
                        "reason 2.f.", p, ["application_reason", "card_expiration_date"], ctx,
                        show_value_key="card_expiration_date", action="Attorney to confirm reason 2.f", citation=cite))
    return out


@profile_rule(
    "expiring_card_window", Category.ELIGIBILITY,
    "Reason 'expired or expiring' (2.f) needs the card expiration date, and the card must already be expired or "
    "expire within six months; otherwise the application may be denied (error).")
def _expiring(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("application_reason") != "expired_or_expiring":
        return []
    cite = f"{INSTRUCTIONS}, p.5 (Item Number 2.f)"
    exp = _as_date(p.val("card_expiration_date"))
    if exp is None:
        return [_res("expiring_card_window", Category.ELIGIBILITY, Severity.ERROR,
                     "Reason is 'card expired or expiring' but the card expiration date is missing", p,
                     ["application_reason", "card_expiration_date"], ctx, show_value_key="application_reason",
                     action="Add the expiration date printed on the card", citation=cite)]
    six_months = ctx.today + dt.timedelta(days=183)
    if exp > six_months:
        return [_res("expiring_card_window", Category.ELIGIBILITY, Severity.ERROR,
                     "The card does not expire within the next six months; the Instructions warn that an application "
                     "using reason 2.f may then be denied. Flag for attorney review.", p,
                     ["application_reason", "card_expiration_date"], ctx, show_value_key="card_expiration_date",
                     action="Attorney to confirm the reason for application", citation=cite)]
    return []


@profile_rule(
    "never_received_check", Category.ELIGIBILITY,
    "Reason 'issued but never received' applies only if the card was returned to USCIS as undeliverable; "
    "otherwise the Instructions direct 'lost, stolen or destroyed' (warning).")
def _never_received(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("application_reason") != "never_received":
        return []
    return [_res("never_received_check", Category.ELIGIBILITY, Severity.WARNING,
                 "Use 'never received' only if the card was returned to USCIS as undeliverable (check case status); "
                 "otherwise the Instructions direct reason 2.a / 3.a (lost, stolen or destroyed).", p,
                 ["application_reason"], ctx, action="Confirm the card's delivery status before approval",
                 citation=f"{INSTRUCTIONS}, p.4 (2.b) and p.7 (3.b)")]


@profile_rule(
    "name_change_evidence", Category.ELIGIBILITY,
    "Reason 'name changed' requires Part 1 Item 4 = Yes (error) and legal name-change documents registered with "
    "the civil authority; a missing name-change document in the evidence set is a warning.")
def _name_change(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    out = []
    if p.val("application_reason") == "name_changed":
        if p.val("name_changed") is not True:
            out.append(_res("name_change_evidence", Category.CROSS_FIELD, Severity.ERROR,
                            "Reason is 'name changed' but 'name legally changed' is not Yes", p,
                            ["application_reason", "name_changed"], ctx, show_value_key="name_changed",
                            action="Make the reason and the name-change answer consistent"))
        if not any(d.type == "name_change_document" for d in p.documents):
            out.append(_res("name_change_evidence", Category.ELIGIBILITY, Severity.WARNING,
                            "No name-change document is listed in the evidence set. The Instructions require legal "
                            "documents showing the change (e.g. a registered marriage certificate or court order).",
                            p, ["application_reason"], ctx, action="Add evidence of the legal name change",
                            citation=f"{INSTRUCTIONS}, p.3 (Item 4) and p.5 (2.e) / p.7 (3.e)"))
    return out


@profile_rule(
    "abandonment_or_removal", Category.ELIGIBILITY,
    "A 'Yes' to Part 3 Item 5 (I-407 / abandoned status) is an error flag and a 'Yes' to Item 4 (removal "
    "proceedings) a warning flag; either needs a detailed explanation in Part 8, written by a human.")
def _abandon(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    out = []
    cite = f"{INSTRUCTIONS}, p.8 (Part 3, Items 4 and 5)"
    if p.val("filed_i407_or_abandoned") is True:
        out.append(_res("abandonment_or_removal", Category.ELIGIBILITY, Severity.ERROR,
                        "Applicant reports filing Form I-407 or being found to have abandoned status. A detailed "
                        "explanation is required in Part 8. Flag for attorney review before any filing.", p,
                        ["filed_i407_or_abandoned"], ctx, action="Attorney review; explanation in Part 8",
                        citation=cite))
    if p.val("ever_in_removal_proceedings") is True:
        out.append(_res("abandonment_or_removal", Category.ELIGIBILITY, Severity.WARNING,
                        "Applicant reports exclusion/deportation/removal proceedings. A detailed explanation is "
                        "required in Part 8. Flag for attorney review.", p, ["ever_in_removal_proceedings"], ctx,
                        action="Attorney review; explanation in Part 8", citation=cite))
    return out


@profile_rule("dhs_error_review", Category.ELIGIBILITY,
              "DHS-error applications need the ORIGINAL incorrect card and proof of the correct data (warning).")
def _dhs(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    if p.val("application_reason") == "dhs_error":
        return [_res("dhs_error_review", Category.ELIGIBILITY, Severity.WARNING,
                     "Reason 'DHS error' requires attaching the ORIGINAL card with the incorrect data (a copy is not "
                     "acceptable) plus proof of the correct data. If the error was not caused by DHS, reason 2.e / "
                     "3.e applies instead.", p, ["application_reason"], ctx, action="Attorney review",
                     citation=f"{INSTRUCTIONS}, p.5 (2.d) and p.7 (3.d)")]
    return []


# ---- source consistency


@profile_rule(
    "document_extraction", Category.SOURCE_CONSISTENCY,
    "Anything extraction could not do (no text layer, unrecognised document, a label missing or printed twice) is a "
    "warning for a person to check. FormPilot never fills such a gap by guessing.")
def _extraction(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    return [ValidationResult(rule="document_extraction", category=Category.SOURCE_CONSISTENCY,
                             status=Severity.WARNING, message=n.message, source_ref=n.doc_id, source_refs=[n.doc_id],
                             expected="Every expected value readable on the document", action=n.action)
            for n in p.extraction_notes]



@profile_rule(
    "source_conflicts", Category.SOURCE_CONSISTENCY,
    "Any disagreement between intake and evidence (or between evidence documents) on the same value is an"
    " error. FormPilot never chooses a value.")
def _conflicts(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    out = []
    for key, fv in sorted(p.values.items()):
        if fv.conflict is None:
            continue
        refs = [cv.source.ref for cv in fv.conflict.values]
        label = next((cv.source.label for cv in fv.conflict.values if cv.source.kind == "intake" and cv.source.label),
                     key.replace("_", " "))
        shown = " vs ".join(maybe_mask(key, cv.value, ctx.sensitive) or "∅" for cv in fv.conflict.values)
        out.append(ValidationResult(
            rule="source_conflicts", category=Category.SOURCE_CONSISTENCY, status=Severity.ERROR,
            message=f"Sources disagree on {label}: {fv.conflict.message}. "
                    "FormPilot does not choose between them.",
            keys=[key], source_ref=refs[0], source_refs=refs, actual_value=shown,
            expected="All sources agree", action="Confirm the correct value with the applicant and correct the "
            "intake or evidence record; then re-run review"))
    return out


@profile_rule(
    "birth_citizenship_swap", Category.SOURCE_CONSISTENCY,
    "Flags a likely swap when the evidence's country of birth equals the intake's country of citizenship.")
def _swap(p: ClientProfile, ctx: Context) -> list[ValidationResult]:
    birth, cit = p.get("country_of_birth"), p.get("country_of_citizenship")
    if birth is None or cit is None:
        return []
    for ev in birth.conflict.values if birth.conflict else []:
        if ev.source.kind == "evidence" and cit.value is not None and \
                str(ev.value).casefold() == str(cit.value).casefold():
            return [_res("birth_citizenship_swap", Category.SOURCE_CONSISTENCY, Severity.ERROR,
                         "Country of birth on the evidence matches the intake's country of citizenship; the two "
                         "intake values may have been swapped", p, ["country_of_birth", "country_of_citizenship"],
                         ctx, action="Check both countries against the card")]
    return []


# --------------------------------------------------------------------------- runner


def run_validation(profile: ClientProfile, records: list[FieldRecord], ctx: Context) -> list[ValidationResult]:
    out: list[ValidationResult] = []
    for key, fv in sorted(profile.values.items()):
        if fv.parse_error:
            out.append(_res("type_format", Category.STRUCTURAL, Severity.ERROR, fv.parse_error, profile, [key], ctx,
                            action="Correct the value format in the intake workbook"))
    for key, kv in ctx.mapping.validation.items():
        maybe = profile.get(key)
        if maybe is None:
            continue
        fv = maybe
        if kv.required:
            ok = fv.present or fv.conflict is not None
            out.append(_res("required", Category.STRUCTURAL, Severity.PASSED if ok else Severity(kv.severity),
                            "present" if ok else f"{key.replace('_', ' ')} is required", profile, [key], ctx,
                            expected="A value", action=None if ok else "Fill in the value in the intake workbook"))
        if not fv.present or fv.parse_error or fv.conflict is not None:
            continue
        for name in kv.validators:
            rule = FIELD_RULES[name]
            msg = rule.check(fv.value, ctx)
            sev = Severity(kv.severity)
            if rule.cap is Severity.WARNING:
                sev = Severity.WARNING
            out.append(_res(name, rule.category, sev if msg else Severity.PASSED, msg or "ok",
                            profile, [key], ctx, expected=rule.expected, action=rule.action if msg else None))
    for _name, (_cat, fn) in PROFILE_RULES.items():
        out.extend(fn(profile, ctx))

    # Any record that ended up MISSING without an error explaining it gets one, so the gate never
    # depends on provenance state alone.
    error_keys = {k for r in out if r.status is Severity.ERROR for k in r.keys}
    for rec in records:
        if rec.state is ProvenanceState.MISSING and not set(rec.keys) & error_keys:
            out.append(ValidationResult(
                rule="required_when_applicable", category=Category.CROSS_FIELD, status=Severity.ERROR,
                message=f"{rec.form_item} ({rec.label}) cannot be completed: {rec.reason}", keys=rec.keys,
                source_ref=rec.source_refs[0].ref if rec.source_refs else None,
                source_refs=[r.ref for r in rec.source_refs], action="Provide the missing value in the intake"))
    return out


def validate_rule_names(mapping: MappingSpec) -> list[str]:
    """Names referenced in the mapping that do not exist in the registry (an integrity problem)."""
    return sorted({n for kv in mapping.validation.values() for n in kv.validators if n not in FIELD_RULES})

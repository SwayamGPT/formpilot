"""Hash-bound human approval.

An approval binds to the canonical ``package_sha256`` of the reviewed package (plus component
hashes so a mismatch can be explained precisely). ``fill`` rebuilds the package from the current
inputs; any difference rejects the approval.

What this does and does not prove (also in docs/THREAT_MODEL.md):
* the hashes prove the inputs, evidence, mapping, form and validation result are unchanged since
  approval;
* the optional HMAC (key from ``FORMPILOT_APPROVAL_KEY``) makes the approval file itself tamper-evident,
  but only while that key stays secret;
* ``approved_by`` is a recorded label. It is NOT proof of who approved.
"""

from __future__ import annotations

import datetime as dt
import hmac
import os
import secrets

from formpilot.errors import FormPilotError
from formpilot.integrity import canonical_json
from formpilot.models import ApprovalManifest, GateState, ReviewPackage

KEY_ENV = "FORMPILOT_APPROVAL_KEY"
FORCE_ENV = "FORMPILOT_ALLOW_FORCE"
MAX_AGE_ENV = "FORMPILOT_APPROVAL_MAX_AGE_DAYS"
DEFAULT_MAX_AGE_DAYS = 30


def _key() -> bytes | None:
    k = os.environ.get(KEY_ENV)
    return k.encode() if k else None


def _mac(manifest: ApprovalManifest, key: bytes) -> str:
    body = manifest.model_dump(mode="json", exclude={"hmac_sha256"})
    return hmac.new(key, canonical_json(body), "sha256").hexdigest()


def create_approval(pkg: ReviewPackage, approved_by: str, *, ack_warnings: bool = False, force: bool = False,
                    now: dt.datetime | None = None) -> ApprovalManifest:
    approved_by = approved_by.strip()
    if not approved_by or len(approved_by) > 120:
        raise FormPilotError("APPROVAL_REFUSED", "--by must name the reviewer (1-120 characters)")
    gate = pkg.body.gate
    forced = False
    if gate.state is GateState.BLOCKED:
        if not force:
            raise FormPilotError("APPROVAL_REFUSED", "the review package is BLOCKED; correct the errors and re-run review",
                                 details={"reasons": gate.reasons})
        if os.environ.get(FORCE_ENV) != "1":
            raise FormPilotError("APPROVAL_REFUSED", f"--force is for authorised testing only and requires {FORCE_ENV}=1")
        if not gate.forceable:
            raise FormPilotError("APPROVAL_REFUSED", "--force cannot override integrity, eligibility or source-conflict "
                                 "errors", details={"blocking_rules": gate.blocking_rules})
        forced = True
    if gate.state is GateState.REVIEW_REQUIRED and not ack_warnings:
        raise FormPilotError("APPROVAL_REFUSED", "the package has warnings / fields needing review; re-run with "
                             "--ack-warnings after reviewing them", details={"reasons": gate.reasons})
    now = now or dt.datetime.now(dt.UTC)
    m = ApprovalManifest(
        approval_id=f"APR-{now:%Y%m%d}-{secrets.token_hex(3).upper()}",
        approved_by=approved_by, approved_at=now.isoformat(timespec="seconds"),
        package_id=pkg.package_id, package_sha256=pkg.package_sha256,
        input_sha256=pkg.hashes.input_sha256, evidence_sha256=pkg.hashes.evidence_sha256,
        mapping_sha256=pkg.hashes.mapping_sha256, form_sha256=pkg.hashes.form_sha256,
        validation_sha256=pkg.hashes.validation_sha256, review_state=gate.state,
        validation_as_of=pkg.body.validation_as_of, warnings_acknowledged=ack_warnings, forced=forced,
        environment=pkg.environment, locator=pkg.locator,
    )
    key = _key()
    if key:
        m.hmac_sha256 = _mac(m, key)
    return m


def check_approval_file(m: ApprovalManifest, *, now: dt.datetime | None = None) -> None:
    """Checks that do not need the inputs: MAC, age."""
    key = _key()
    if m.hmac_sha256 is not None:
        if key is None:
            raise FormPilotError("APPROVAL_UNVERIFIABLE", f"approval is MAC-protected but {KEY_ENV} is not set")
        if not hmac.compare_digest(m.hmac_sha256, _mac(m, key)):
            raise FormPilotError("APPROVAL_INVALIDATED", "approval file was modified (HMAC mismatch)")
    elif key is not None:
        raise FormPilotError("APPROVAL_UNVERIFIABLE", f"{KEY_ENV} is set, so unsigned approvals are not accepted")
    now = now or dt.datetime.now(dt.UTC)
    max_age = int(os.environ.get(MAX_AGE_ENV, DEFAULT_MAX_AGE_DAYS))
    approved_at = dt.datetime.fromisoformat(m.approved_at)
    if now - approved_at > dt.timedelta(days=max_age):
        raise FormPilotError("APPROVAL_EXPIRED", f"approval {m.approval_id} is older than {max_age} days; re-review")


def verify_against(m: ApprovalManifest, rebuilt: ReviewPackage) -> None:
    """Reject the approval if anything the human approved has changed. First mismatch wins,
    checked from the most specific component to the overall package hash."""
    pairs = [
        ("input_sha256", m.input_sha256, rebuilt.hashes.input_sha256),
        ("evidence_sha256", m.evidence_sha256, rebuilt.hashes.evidence_sha256),
        ("mapping_sha256", m.mapping_sha256, rebuilt.hashes.mapping_sha256),
        ("form_sha256", m.form_sha256, rebuilt.hashes.form_sha256),
        ("validation_sha256", m.validation_sha256, rebuilt.hashes.validation_sha256),
        ("package_sha256", m.package_sha256, rebuilt.package_sha256),
    ]
    for name, approved, current in pairs:
        if approved != current:
            raise FormPilotError("APPROVAL_INVALIDATED", f"{name} mismatch",
                                 details={"component": name, "approved": approved, "current": current})
    if rebuilt.body.gate.state is GateState.BLOCKED and not m.forced:
        raise FormPilotError("APPROVAL_INVALIDATED", "package is BLOCKED")

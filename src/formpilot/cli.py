"""``formpilot`` command line.

  formpilot validate INTAKE [--evidence DIR]                 print gate + issues (exit 0 ready, 1 review, 2 blocked)
  formpilot review   INTAKE [--evidence DIR] [--out out]     publish a review bundle (review.json + report.html)
  formpilot approve  out/review-PKG-…/review.json --by NAME [--ack-warnings] [--force]
  formpilot fill     out/approvals/APR-….json [--out out]    fill + verify + publish final bundle, or fail
  formpilot verify-bundle DIR                                check BUNDLE.json hashes
  formpilot inspect  PDF [--json FILE]                       field inventory of any PDF
  formpilot coverage [--edition ID]                          mapping coverage of the configured edition
  formpilot schemas  [--check]                               (re)generate / check schemas/*.schema.yaml
  formpilot clean    --older-than DAYS [--out out]           retention policy for outputs
"""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import logging
import os
import shlex
import subprocess
import sys
from pathlib import Path

from formpilot import DISCLAIMER
from formpilot.config import find_root
from formpilot.errors import FormPilotError
from formpilot.redact import RedactingFilter, scrub

log = logging.getLogger("formpilot")


def _setup_logging(verbose: bool) -> None:
    h = logging.StreamHandler(sys.stderr)
    h.addFilter(RedactingFilter())
    h.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=[h], force=True)
    # pypdf logs harmless notices while decrypting the official USCIS PDF (empty user password)
    logging.getLogger("pypdf").setLevel(logging.ERROR)


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def _pii_gate(args: argparse.Namespace) -> None:
    if getattr(args, "show_pii", False) and not getattr(args, "i_acknowledge_pii_exposure", False):
        raise FormPilotError("PII_ACK_REQUIRED", "--show-pii also requires --i-acknowledge-pii-exposure; the report "
                             "will contain unredacted identifiers")


#: Arguments that name an existing input. Patterns are expanded here because Windows PowerShell and cmd pass
#: wildcards to programs literally (bash/zsh expand them before FormPilot runs).
PATH_ARGS = {"intake": "intake workbook", "evidence": "evidence directory", "review": "review.json",
             "approval": "approval file", "bundle": "output bundle", "pdf": "PDF"}
_WILDCARDS = set("*?[")


def _gate_of(path: Path) -> str | None:
    """Gate state recorded in the bundle that holds ``path`` (for review.json / bundle directories)."""
    bundle = path if path.is_dir() else path.parent
    manifest = bundle / "BUNDLE.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
    except (OSError, ValueError):
        return None
    gate = data.get("gate")
    return str(gate) if gate else None


def _resolve_path(arg: Path, what: str, argv: list[str] | None = None) -> Path:
    text = str(arg)
    if _WILDCARDS & set(text):
        matches = glob.glob(text)
        if not matches:
            raise FormPilotError("INPUT_NOT_FOUND", f"no {what} matches {text!r}")
        if len(matches) > 1:
            # Approval attests to ONE specific package, so never pick for the user; make choosing easy instead.
            ranked = sorted(matches, key=os.path.getmtime, reverse=True)
            candidates = []
            for m in ranked[:5]:
                when = dt.datetime.fromtimestamp(os.path.getmtime(m)).strftime("%Y-%m-%d %H:%M:%S")
                gate = _gate_of(Path(m))
                candidates.append(f"{m}  ({when}{', ' + gate if gate else ''})")
            if len(ranked) > 5:
                candidates.append(f"... and {len(ranked) - 5} more")
            details: dict[str, object] = {"candidates": candidates}
            if argv is not None:
                swapped = [ranked[0] if str(Path(a)) == text else a for a in argv]
                details["suggestion"] = _shell_line(["formpilot", *swapped])
            raise FormPilotError("AMBIGUOUS_PATH", f"{len(matches)} files match {text!r}; FormPilot will not guess "
                                 f"which {what} you mean", details=details)
        return Path(matches[0])
    if not arg.exists():
        raise FormPilotError("INPUT_NOT_FOUND", f"{what} not found: {text}")
    return arg


def _shell_line(parts: list[str]) -> str:
    """A command line the user can paste into their own shell (PowerShell/cmd on Windows, POSIX elsewhere)."""
    shown = []
    for part in parts:
        try:
            rel = os.path.relpath(part)
            shown.append(rel if not rel.startswith("..") and os.path.exists(part) else part)
        except ValueError:  # different drive on Windows
            shown.append(part)
    return subprocess.list2cmdline(shown) if os.name == "nt" else shlex.join(shown)


def cmd_validate(args: argparse.Namespace) -> int:
    from formpilot.pipeline import validation_summary
    from formpilot.review_package import build_package

    pkg = build_package(find_root(), args.intake, args.evidence, edition_id=args.edition, as_of=args.as_of)
    summary = validation_summary(pkg)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        g = pkg.body.gate
        print(f"{pkg.package_id}  {g.state.value}")
        print("  " + ", ".join(f"{k}={v}" for k, v in g.counts.items()))
        for sheet, issues in summary["issues_by_sheet"].items():
            print(f"\n  [{sheet}]")
            for i in issues:
                print(f"    {i['status'].upper():7} {i['cell'] or '-':12} {i['message']}")
                if i["action"]:
                    print(f"            action: {i['action']}")
    return {"READY_FOR_REVIEW": 0, "REVIEW_REQUIRED": 1, "BLOCKED": 2}[pkg.body.gate.state.value]


def cmd_review(args: argparse.Namespace) -> int:
    from formpilot.pipeline import review

    _pii_gate(args)
    path, pkg = review(args.intake, args.evidence, args.out, edition_id=args.edition, as_of=args.as_of,
                       show_pii=args.show_pii)
    print(f"{pkg.body.gate.state.value}  {pkg.package_id}")
    print(f"review bundle: {path}")
    print(f"  report:  {path / 'report.html'}")
    print(f"  package: {path / 'review.json'}")
    state = pkg.body.gate.state.value
    if state == "BLOCKED":
        print("approval is not possible until the errors are corrected (see validation_summary.json)")
        return 0
    cmd = ["formpilot", "approve", str(path / "review.json"), "--by", "<your name>"]
    if state == "REVIEW_REQUIRED":
        cmd.append("--ack-warnings")
        print("review the warnings in report.html first; approving needs --ack-warnings")
    print(f"next: {_shell_line(cmd)}")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    from formpilot.pipeline import approve

    out = approve(args.review, args.by, ack_warnings=args.ack_warnings, force=args.force)
    print(f"approval written: {out}")
    print(f"next: {_shell_line(['formpilot', 'fill', str(out)])}")
    return 0


def cmd_fill(args: argparse.Namespace) -> int:
    from formpilot.pipeline import fill

    _pii_gate(args)
    path, audit = fill(args.approval, args.out, show_pii=args.show_pii)
    print(f"verified output bundle: {path}")
    for w in audit["environment"]["reproducibility_warnings"]:
        print(f"  REPRODUCIBILITY_WARNING {w['component']}: {w['approved']} -> {w['current']} ({w['effect']})")
    print(f"  pdf:   {path / 'I-90-filled.pdf'}")
    print(f"  audit: {path / 'audit.json'}")
    print(f"  report: {path / 'report.html'}")
    return 0


def cmd_verify_bundle(args: argparse.Namespace) -> int:
    from formpilot.publish import verify_bundle

    problems = verify_bundle(args.bundle)
    print("bundle OK" if not problems else "\n".join(f"INVALID: {p}" for p in problems))
    return 0 if not problems else 2


def cmd_inspect(args: argparse.Namespace) -> int:
    from formpilot.pdf_utils import inspect_pdf

    inv = inspect_pdf(args.pdf)
    data = inv.to_json()
    if args.json:
        args.json.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"wrote {args.json}")
    print(f"{args.pdf}: {inv.page_count} pages, {len(inv.fields)} fields, classification={inv.classification}")
    types: dict[str, int] = {}
    for f in inv.fields.values():
        types[f.field_type] = types.get(f.field_type, 0) + 1
    print("  types: " + ", ".join(f"{k}={v}" for k, v in sorted(types.items())))
    multi = [n for n, f in inv.fields.items() if len(f.widgets) > 1 and not f.is_radio]
    print(f"  multi-widget fields: {multi or 'none'}")
    print(f"  read-only fields: {[n for n, f in inv.fields.items() if f.read_only] or 'none'}")
    print(f"  duplicate names: {inv.duplicate_names or 'none'}")
    return 0


def cmd_coverage(args: argparse.Namespace) -> int:
    from formpilot.coverage import build_coverage, coverage_text
    from formpilot.review_package import resolve

    r = resolve(find_root(), args.edition)
    c = build_coverage(r.inventory, r.mapping)
    print(coverage_text(c, f"I-90 form mapping coverage ({r.edition_id})"), end="")
    return 0 if c.status == "COMPLETE" else 1 if c.status == "REVIEW_REQUIRED" else 2


def cmd_schemas(args: argparse.Namespace) -> int:
    from formpilot.schemas import write_or_check

    stale = write_or_check(find_root(), check=args.check)
    if args.check and stale:
        print("stale schema files (run `formpilot schemas`): " + ", ".join(stale))
        return 2
    print("schemas up to date" if args.check else "schemas written")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from formpilot.server.app import serve

    if args.host not in {"127.0.0.1", "localhost", "::1"} and not args.i_understand_this_exposes_data:
        raise FormPilotError("REFUSED", f"--host {args.host} would expose applicant data to other machines; pass "
                             "--i-understand-this-exposes-data if that is really intended")
    serve(args.host, args.port, args.workspace, find_root(), open_browser=not args.no_browser)
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    from formpilot.publish import clean

    removed = clean(args.out, args.older_than)
    print(f"removed {len(removed)} item(s)" + (": " + ", ".join(removed) if removed else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="formpilot", description=DISCLAIMER)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    def inputs(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("intake", type=Path)
        sp.add_argument("--evidence", type=Path, default=None, help="directory of seeded evidence YAML")
        sp.add_argument("--edition", default=None, help="form edition id from forms/manifest.yaml")
        sp.add_argument("--as-of", type=_date, default=None, help="evaluate date rules as of YYYY-MM-DD")

    sp = sub.add_parser("validate", help="validate inputs and print the gate decision")
    inputs(sp)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("review", help="publish a review bundle")
    inputs(sp)
    sp.add_argument("--out", type=Path, default=Path("out"))
    sp.add_argument("--show-pii", action="store_true")
    sp.add_argument("--i-acknowledge-pii-exposure", action="store_true")
    sp.set_defaults(func=cmd_review)

    sp = sub.add_parser("approve", help="record a hash-bound approval of a review package")
    sp.add_argument("review", type=Path)
    sp.add_argument("--by", required=True)
    sp.add_argument("--ack-warnings", action="store_true")
    sp.add_argument("--force", action="store_true", help="authorised testing only (needs FORMPILOT_ALLOW_FORCE=1)")
    sp.set_defaults(func=cmd_approve)

    sp = sub.add_parser("fill", help="generate and verify the PDF from an approval")
    sp.add_argument("approval", type=Path)
    sp.add_argument("--out", type=Path, default=Path("out"))
    sp.add_argument("--show-pii", action="store_true")
    sp.add_argument("--i-acknowledge-pii-exposure", action="store_true")
    sp.set_defaults(func=cmd_fill)

    sp = sub.add_parser("verify-bundle", help="check an output bundle's integrity")
    sp.add_argument("bundle", type=Path)
    sp.set_defaults(func=cmd_verify_bundle)

    sp = sub.add_parser("inspect", help="inventory the fields of a PDF")
    sp.add_argument("pdf", type=Path)
    sp.add_argument("--json", type=Path, default=None)
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("coverage", help="mapping coverage report")
    sp.add_argument("--edition", default=None)
    sp.set_defaults(func=cmd_coverage)

    sp = sub.add_parser("schemas", help="generate or check JSON schemas")
    sp.add_argument("--check", action="store_true")
    sp.set_defaults(func=cmd_schemas)

    sp = sub.add_parser("serve", help="start the local web UI (drop-folder inbox, live pipeline, approvals)")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--workspace", type=Path, default=Path("workspace"))
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("--i-understand-this-exposes-data", action="store_true")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("clean", help="delete outputs older than N days")
    sp.add_argument("--older-than", type=int, required=True)
    sp.add_argument("--out", type=Path, default=Path("out"))
    sp.set_defaults(func=cmd_clean)
    return p


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(raw_argv)
    _setup_logging(args.verbose)
    try:
        for name, what in PATH_ARGS.items():
            value = getattr(args, name, None)
            if value is not None:
                setattr(args, name, _resolve_path(value, what, raw_argv))
        rc: int = args.func(args)
        return rc
    except FormPilotError as exc:
        print(f"{exc.code}: {scrub(exc.message)}", file=sys.stderr)
        if exc.details.get("component"):
            print(f"  component: {exc.details['component']}", file=sys.stderr)
        for r in list(exc.details.get("reasons", []) or [])[:10]:  # type: ignore[call-overload]
            print(f"  - {scrub(str(r))}", file=sys.stderr)
        # FormPilot-generated paths and commands are printed verbatim: scrubbing would mangle ids such as
        # APR-20261127-…, making the suggested command unusable. They contain no applicant data.
        verification = exc.details.get("verification")
        if isinstance(verification, dict):
            print("  failed checks:", file=sys.stderr)
            for level, failures in verification.items():
                items = failures.items() if isinstance(failures, dict) else [(None, failures)]
                for sub, fl in items:
                    for f in list(fl or [])[:10]:
                        print(f"    {level}{'/' + sub if sub else ''}: {scrub(str(f))}", file=sys.stderr)
        if exc.details.get("candidates"):
            print("  matches, newest first:", file=sys.stderr)
            for c in exc.details["candidates"]:  # type: ignore[attr-defined]
                print(f"    {c}", file=sys.stderr)
        if exc.details.get("suggestion"):
            print(f"  to use the most recent: {exc.details['suggestion']}", file=sys.stderr)
            print("  (or delete the output folders you no longer need)", file=sys.stderr)
        return 2
    except OSError as exc:  # unreadable/invalid paths: a one-line message, never a traceback
        print(f"INPUT_ERROR: {scrub(str(exc))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

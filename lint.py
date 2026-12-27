"""Check PeekCub's numbered engineering rules without importing inspected source."""
import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
from io import TextIOWrapper
import json
from pathlib import Path
import subprocess
import sys
from typing import Final
from zipfile import BadZipFile


ROOT: Final = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from lint_rules import roles, syntax
from lint_rules.archive import archive_findings
from lint_rules.calls import CallGraph
from lint_rules.inputs import local_imports, select
from lint_rules.source import Finding as Finding, Source, read


RULES: Final = {
    "PY-02", "PY-03", "PY-04", "PY-05", "PY-06", "PY-07", "EF-06", "EF-07", "EF-08", "TEST-03",
    "ARCH-03", "ARCH-04", "ARCH-05", "ARCH-06", "ARCH-07", "ARCH-13", "ARCH-15",
    "ARCH-16", "ARCH-17", "ARCH-19", "ARCH-20", "ARCH-21", "ARCH-22", "ARCH-23",
    "ARCH-24", "ARCH-25", "ARCH-26",
}


@dataclass
class Options:
    paths: list[Path] = field(default_factory=list)
    rule: list[str] = field(default_factory=list)
    changed: bool = False
    strict: bool = False
    errors_only: bool = False
    summary: bool = False
    json: bool = False
    archive: Path | None = None


def _parse(argv: list[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Exit 0 for clean or advisory findings, 1 for violations, 2 for invalid input or a tool error. "
        "Default scope is the checkout. Explicit paths are relative to the current directory."
    ))
    parser.add_argument("paths", nargs="*", type=Path, help="Python source file or directory.")
    parser.add_argument("--changed", action="store_true", help="Scan whole files changed since HEAD and untracked sources.")
    parser.add_argument("--rule", action="append", help="Comma-separated rule IDs. Supported: " + ", ".join(sorted(RULES)))
    parser.add_argument("--archive", type=Path, help="Check a portable app or Windows ZIP against production imports.")
    format_group = parser.add_mutually_exclusive_group()
    format_group.add_argument("--summary", action="store_true", help="Show counts per rule.")
    format_group.add_argument("--json", action="store_true", help="Emit a JSON report on stdout.")
    severity_group = parser.add_mutually_exclusive_group()
    severity_group.add_argument("--strict", action="store_true", help="Fail on review notes too.")
    severity_group.add_argument("--errors-only", action="store_true", help="Hide review notes.")
    options = Options()
    parser.parse_args(argv, namespace=options)
    options.rule = [rule.strip().upper() for group in options.rule for rule in group.split(",")]
    for rule in options.rule:
        if rule not in RULES:
            parser.error(f"Unsupported rule {rule!r}. See --help.")
    return options


def _sources(paths: set[Path]) -> dict[Path, Source | Finding]:
    # Resolve calls to unchanged helpers too, even in a single-file report
    pending = set(paths)
    if any(path.is_relative_to(ROOT) for path in paths):
        pending.update(select(ROOT, [], False))
    sources: dict[Path, Source | Finding] = {}
    while pending:
        path = pending.pop()
        parsed = read(path)
        sources[path] = parsed
        if isinstance(parsed, Source) and not path.is_relative_to(ROOT):
            pending.update(dep for dep in local_imports(parsed) if dep not in sources)
    return sources


def _scan(paths: set[Path]) -> dict[Path, list[Finding]]:
    report: dict[Path, list[Finding]] = {}
    modules: list[Source] = []
    for path, source in sorted(_sources(paths).items()):
        if isinstance(source, Source):
            modules.append(source)
            continue
        if path in paths:
            report[path] = [source]

    local = {module.module.partition(".")[0] for module in modules}
    graph = CallGraph(modules)
    for module in modules:
        if module.path not in paths:
            continue
        findings = [*syntax.inspect(module, local), *roles.inspect(module, graph)]
        report[module.path] = sorted(set(findings))
    return report


def check(path: Path) -> list[Finding]:
    """Check a single file, including calls through its named helpers."""
    absolute = path.resolve()
    return _scan({absolute})[absolute]


def _report(options: Options, report: dict[Path, list[Finding]]) -> int:
    findings = [(path, finding) for path in sorted(report) for finding in report[path]
                if not (options.errors_only and finding.severity == "review")
                and (not options.rule or finding.rule not in RULES or finding.rule in options.rule)]
    errors = sum(finding.severity == "error" for _, finding in findings)
    reviews = len(findings) - errors
    if options.json:
        records: list[dict[str, object]] = [{"file": str(path), **asdict(finding)} for path, finding in findings]
        print(json.dumps({"files": len(report), "errors": errors, "reviews": reviews, "findings": records}))
    elif options.summary:
        counts = Counter((f.rule, f.severity) for _, f in findings)
        for rule in sorted({f.rule for _, f in findings}):
            print(f"{rule}: {counts[rule, 'error']} errors, {counts[rule, 'review']} review")
    else:
        for path, finding in findings:
            print(f"{path}:{finding.line}: {finding.rule} ({finding.severity}, column {finding.column}) {finding.message}")
    if not options.json:
        print(f"Checked {len(report)} files, {errors} errors, {reviews} review.")
    return int(errors > 0 or (options.strict and reviews > 0))


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors=stream.errors)
    options = _parse(sys.argv[1:])
    try:
        paths = select(ROOT, options.paths, options.changed)
        report = _scan(paths)
        if options.archive is not None:
            archive = options.archive.resolve(strict=True)
            report[archive] = list(archive_findings(ROOT, archive))
        return _report(options, report)
    except (OSError, subprocess.SubprocessError, ValueError, BadZipFile) as error:
        print(f"Lint failed: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

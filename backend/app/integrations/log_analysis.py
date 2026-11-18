"""Heuristic log scanning: find errors, warnings and failed steps in CI console output.

Deterministic and fast - it gives both the UI and the LLM a compact index into very large logs.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# Jenkins hides console notes like ESC[8mha:////...ESC[0m - strip them.
JENKINS_NOTE = re.compile(r"\x1b\[8mha:[^\x1b]*\x1b\[0m")

ERROR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("build_failure", re.compile(r"\b(BUILD FAILED|BUILD FAILURE|Finished: FAILURE|FAILED: )", re.I)),
    ("exception", re.compile(r"\b([A-Z][A-Za-z0-9]*(Exception|Error))\b(:|\s+at\b)")),
    ("python_traceback", re.compile(r"^Traceback \(most recent call last\)")),
    ("error", re.compile(r"(^|\s|\[)(ERROR|FATAL|CRITICAL)(\]|:|\s)", re.I)),
    ("npm", re.compile(r"^npm ERR!")),
    ("exit_code", re.compile(r"(exit code|exited with|returned non-zero exit status|script returned exit code)\s*[:=]?\s*[1-9]\d*", re.I)),
    ("test_failure", re.compile(r"(Tests? run:.*Failures: [1-9]|\d+ failed|FAILED tests?|AssertionError|FAIL:)", re.I)),
    ("docker", re.compile(r"(failed to solve|error building image|denied: requested access|manifest unknown|pull access denied)", re.I)),
    ("k8s", re.compile(r"(ImagePullBackOff|CrashLoopBackOff|ErrImagePull|OOMKilled|Forbidden:|admission webhook .* denied)", re.I)),
    ("auth", re.compile(r"(authentication failed|permission denied|unauthorized|403 Forbidden|401 Unauthorized)", re.I)),
    ("network", re.compile(r"(connection refused|timed out|could not resolve host|no route to host|TLS handshake)", re.I)),
    ("compile", re.compile(r"(compilation error|cannot find symbol|SyntaxError|error TS\d+|undefined reference)", re.I)),
]
WARNING_PATTERN = re.compile(r"(^|\s|\[)(WARN|WARNING|DEPRECATED|deprecation)(\]|:|\s)", re.I)
STAGE_PATTERN = re.compile(r"\[Pipeline\] \{ \((.+?)\)")


@dataclass
class LogFinding:
    line: int
    category: str
    text: str


def clean(text: str) -> str:
    text = JENKINS_NOTE.sub("", text)
    return ANSI.sub("", text)


def analyse_log(text: str, max_findings: int = 200, context: int = 3) -> dict:
    """Return counts, findings (with line numbers), a stage map and excerpts around the first errors."""
    lines = clean(text).splitlines()
    errors: list[LogFinding] = []
    warnings: list[LogFinding] = []
    stages: list[dict] = []
    for i, raw in enumerate(lines, start=1):
        line = raw.rstrip()
        m = STAGE_PATTERN.search(line)
        if m:
            stages.append({"stage": m.group(1), "line": i})
        for cat, pat in ERROR_PATTERNS:
            if pat.search(line):
                if len(errors) < max_findings:
                    errors.append(LogFinding(i, cat, line[:500]))
                break
        else:
            if WARNING_PATTERN.search(line) and len(warnings) < max_findings:
                warnings.append(LogFinding(i, "warning", line[:500]))

    # Stage in which the first error occurred
    failed_stage = None
    if errors and stages:
        first = errors[0].line
        for st in stages:
            if st["line"] <= first:
                failed_stage = st["stage"]

    # Context excerpts around up to 5 distinct error clusters
    excerpts: list[dict] = []
    last_end = 0
    for f in errors:
        if len(excerpts) >= 5:
            break
        if f.line <= last_end:
            continue
        start = max(1, f.line - context)
        end = min(len(lines), f.line + context)
        excerpts.append({"start_line": start, "end_line": end, "text": "\n".join(lines[start - 1 : end])})
        last_end = end

    return {
        "total_lines": len(lines),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": [asdict(e) for e in errors],
        "warnings": [asdict(w) for w in warnings[:50]],
        "stages": stages,
        "failed_stage_guess": failed_stage,
        "error_excerpts": excerpts,
        "tail": "\n".join(lines[-40:]),
    }


def slice_lines(text: str, start: int = 1, count: int = 500) -> dict:
    lines = clean(text).splitlines()
    start = max(1, start)
    chunk = lines[start - 1 : start - 1 + count]
    return {
        "total_lines": len(lines),
        "start_line": start,
        "end_line": start + len(chunk) - 1,
        "has_more": start - 1 + count < len(lines),
        "text": "\n".join(chunk),
    }

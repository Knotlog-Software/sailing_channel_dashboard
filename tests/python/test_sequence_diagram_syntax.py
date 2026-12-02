"""Regression tests for sequence-diagram syntax (KNO-10 / PR #2).

The 4/5 review at ``7cc0522`` accepted the control-flow fix but could not
reproduce the PlantUML ``-checkonly`` result cited in the PR body, so syntax
validity at the reviewed head stayed unverified. This module ties that check
to the checkout:

* Always-on static guards catch the two constructs that abort PlantUML
  sequence rendering: ``elseif`` used as a branch separator and ``stop``
  inside a group fragment. They need no Java and run in every checkout.
* When PlantUML is available (``PLANTUML_JAR`` plus ``java``, ``PLANTUML_BIN``,
  or ``plantuml`` on ``PATH``), every ``.puml`` file is run through
  ``plantuml -checkonly``. Set ``REQUIRE_PLANTUML=1`` to make a missing
  runner a failure instead of a skip.

Run directly (no pytest required)::

    python3 tests/python/test_sequence_diagram_syntax.py

    REQUIRE_PLANTUML=1 PLANTUML_JAR=/path/to/plantuml.jar \
        python3 tests/python/test_sequence_diagram_syntax.py

or under pytest::

    python3 -m pytest tests/python/test_sequence_diagram_syntax.py
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
SEQ_DIR = os.path.join(REPO_ROOT, "docs", "use_cases", "sequence_diagrams")

FRAGMENT_KEYWORDS = (
    "alt",
    "opt",
    "loop",
    "par",
    "group",
    "critical",
    "break",
)
_FRAGMENT_RE = re.compile(
    r"^(" + "|".join(FRAGMENT_KEYWORDS) + r")\b", re.IGNORECASE
)
_ELSEIF_RE = re.compile(r"^elseif\b", re.IGNORECASE)
_STOP_RE = re.compile(r"^stop\b", re.IGNORECASE)
_END_RE = re.compile(r"^end\s*$", re.IGNORECASE)
_NOTE_START_RE = re.compile(r"^note\b", re.IGNORECASE)
_NOTE_END_RE = re.compile(r"^end\s*note\b|^endnote\b", re.IGNORECASE)
_PLANTUML_TIMEOUT_SECONDS = 120


def _iter_code_lines(text):
    """Yield ``(line_no, line)`` for diagram statements, skipping comments/notes."""
    in_note = False
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if in_note:
            if _NOTE_END_RE.match(line):
                in_note = False
            continue
        if line.startswith("'"):
            continue
        if _NOTE_START_RE.match(line):
            in_note = True
            continue
        if line.startswith("@startuml") or line.startswith("@enduml"):
            continue
        yield line_no, line


def _scan_file(path):
    """Return ``(elseif_hits, stop_in_fragment_hits)`` for one diagram."""
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()

    elseif_hits = []
    stop_hits = []
    fragment_depth = 0

    for line_no, line in _iter_code_lines(text):
        if _FRAGMENT_RE.match(line):
            fragment_depth += 1
            continue
        if _ELSEIF_RE.match(line):
            elseif_hits.append((line_no, line))
            continue
        if _STOP_RE.match(line):
            if fragment_depth > 0:
                stop_hits.append((line_no, line))
            continue
        if _END_RE.match(line) and fragment_depth > 0:
            fragment_depth -= 1

    return elseif_hits, stop_hits


def _all_puml_files():
    paths = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [name for name in dirs if name != ".git"]
        for name in files:
            if name.endswith(".puml"):
                paths.append(os.path.join(root, name))
    return sorted(paths)


def _sequence_diagram_files():
    return sorted(
        os.path.join(SEQ_DIR, name)
        for name in os.listdir(SEQ_DIR)
        if name.endswith(".puml")
    )


def _format(path, hits, kind):
    lines = []
    for line_no, text in hits:
        rel = os.path.relpath(path, REPO_ROOT)
        lines.append(f"{rel}:{line_no}: {kind}: {text}")
    return "\n".join(lines)


def test_no_elseif_branch_separator_in_sequence_diagrams():
    """``elseif`` is activity syntax and aborts a sequence diagram (KNO-2)."""
    failures = []
    for path in _sequence_diagram_files():
        hits, _ = _scan_file(path)
        if hits:
            failures.append(_format(path, hits, "elseif branch separator"))
    assert not failures, (
        "Sequence diagrams use `else`, never `elseif`:\n"
        + "\n".join(failures)
    )


def test_no_stop_inside_fragment_in_sequence_diagrams():
    """``stop`` inside ``alt``/``else`` is invalid and aborts rendering (KNO-2)."""
    failures = []
    for path in _sequence_diagram_files():
        _, hits = _scan_file(path)
        if hits:
            failures.append(_format(path, hits, "stop inside fragment"))
    assert not failures, (
        "A fragment must terminate at its boundary, not with `stop`:\n"
        + "\n".join(failures)
    )


def test_static_checks_are_sensitive():
    """Positive control: the static guards flag scratch copies of both defects."""
    with tempfile.TemporaryDirectory() as tmpdir:
        stop_fixture = os.path.join(tmpdir, "stop_inside_fragment.puml")
        with open(stop_fixture, "w", encoding="utf-8") as handle:
            handle.write(
                "@startuml\n"
                "A -> B : request\n"
                "alt rejected\n"
                "  B --> A : no\n"
                "  stop\n"
                "else accepted\n"
                "  B --> A : yes\n"
                "end\n"
                "@enduml\n"
            )
        elseif_fixture = os.path.join(tmpdir, "elseif_branch.puml")
        with open(elseif_fixture, "w", encoding="utf-8") as handle:
            handle.write(
                "@startuml\n"
                "alt first\n"
                "  A -> B : one\n"
                "elseif second\n"
                "  A -> B : two\n"
                "end\n"
                "@enduml\n"
            )

        _, stop_hits = _scan_file(stop_fixture)
        assert stop_hits, "static check missed `stop` inside a fragment"
        assert stop_hits[0][0] == 5
        elseif_hits, _ = _scan_file(elseif_fixture)
        assert elseif_hits, "static check missed an `elseif` branch separator"
        assert elseif_hits[0][0] == 4


def _find_plantuml():
    """Return the ``-checkonly`` command prefix, or ``None`` when unavailable."""
    jar = os.environ.get("PLANTUML_JAR")
    if jar:
        java = os.environ.get("JAVA") or shutil.which("java")
        if java and os.path.isfile(jar):
            return [java, "-Djava.awt.headless=true", "-jar", jar, "-checkonly"]
        return None
    binary = os.environ.get("PLANTUML_BIN") or shutil.which("plantuml")
    if binary:
        return [binary, "-checkonly"]
    return None


def _require_plantuml():
    return os.environ.get("REQUIRE_PLANTUML") == "1"


def _run_plantuml(command, path):
    return subprocess.run(
        command + [path],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=_PLANTUML_TIMEOUT_SECONDS,
    )


def test_plantuml_checkonly_accepts_all_diagrams():
    """Real PlantUML parse of every diagram, tied to the checked-out commit."""
    command = _find_plantuml()
    if command is None:
        message = (
            "PlantUML runner not found. Set PLANTUML_JAR (with java on PATH) "
            "or PLANTUML_BIN, or install `plantuml`. Set REQUIRE_PLANTUML=1 "
            "to fail instead of skip."
        )
        if _require_plantuml():
            raise AssertionError(message)
        raise unittest.SkipTest(message)

    failures = []
    for path in _all_puml_files():
        result = _run_plantuml(command, path)
        if result.returncode != 0:
            rel = os.path.relpath(path, REPO_ROOT)
            output = (result.stdout or "").strip()
            failures.append(
                f"{rel}: exit={result.returncode}\n{output}"
            )
    assert not failures, (
        f"{len(failures)} diagram(s) failed PlantUML -checkonly:\n"
        + "\n".join(failures)
    )


def test_plantuml_checkonly_rejects_stop_inside_fragment():
    """Negative control: real PlantUML still rejects the original defect."""
    command = _find_plantuml()
    if command is None:
        message = "PlantUML runner not found; skipping real-check sensitivity."
        if _require_plantuml():
            raise AssertionError(message)
        raise unittest.SkipTest(message)

    with tempfile.TemporaryDirectory() as tmpdir:
        fixture = os.path.join(tmpdir, "stop_inside_fragment.puml")
        with open(fixture, "w", encoding="utf-8") as handle:
            handle.write(
                "@startuml\n"
                "A -> B : request\n"
                "alt rejected\n"
                "  B --> A : no\n"
                "  stop\n"
                "else accepted\n"
                "  B --> A : yes\n"
                "end\n"
                "@enduml\n"
            )
        result = _run_plantuml(command, fixture)
        assert result.returncode != 0, (
            "PlantUML accepted `stop` inside a fragment; the render gate is "
            "not sensitive to the KNO-2 defect."
        )


def _main():
    tests = [
        value
        for name, value in sorted(globals().items())
        if name.startswith("test_") and callable(value)
    ]
    passed = skipped = failed = 0
    for test in tests:
        try:
            test()
        except unittest.SkipTest as exc:
            skipped += 1
            print(f"SKIP {test.__name__}: {exc}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}\n{exc}\n")
        else:
            passed += 1
            print(f"PASS {test.__name__}")
    print(f"\n{passed} passed, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_main())

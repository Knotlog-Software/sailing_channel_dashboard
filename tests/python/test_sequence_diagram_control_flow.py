"""Regression tests for sequence-diagram control flow (KNO-8 / PR #2).

PlantUML ``-checkonly`` proves a diagram parses; it says nothing about
whether the *meaning* is preserved.  This module guards the semantic
invariant that KNO-2 broke when it deleted ``stop`` from inside ``alt``
fragments:

    A rejection / exception branch in an ``alt`` fragment must not fall
    through into a later business step.

In a sequence diagram a branch that reaches the ``end`` of its fragment
continues into whatever messages follow that ``end``.  Rejection branches
(``Failure(...)``, errors, "not found", "already ...", "does not confirm",
...) therefore must be the last thing executed on that path: the shared
success steps have to live inside the success branch, not after the
fragment.

The checker below parses each ``docs/use_cases/sequence_diagrams/*.puml``
file into a fragment tree, then reports every rejection branch that can
still reach a later business message.  ``activate``/``deactivate``/notes/
declarations are lifecycle noise, not business steps, and are ignored.

Run directly (no pytest required)::

    python3 tests/python/test_sequence_diagram_control_flow.py

or under pytest::

    python3 -m pytest tests/python/test_sequence_diagram_control_flow.py
"""

import os
import re
import sys

REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
SEQ_DIR = os.path.join(
    REPO_ROOT, "docs", "use_cases", "sequence_diagrams"
)

FRAGMENT_KEYWORDS = (
    "alt",
    "opt",
    "loop",
    "par",
    "group",
    "critical",
    "break",
)
_DECLARATION_RE = re.compile(
    r"^(actor|participant|database|boundary|control|entity|"
    r"collections|queue)\b",
    re.IGNORECASE,
)
_FRAGMENT_RE = re.compile(
    r"^(" + "|".join(FRAGMENT_KEYWORDS) + r")\b(.*)$",
    re.IGNORECASE,
)
_ELSE_RE = re.compile(r"^(elseif|else)\b(.*)$", re.IGNORECASE)

# Strong terminal wording used on fragment branch labels (EF/AF flows).
_LABEL_REJECTION_RE = re.compile(
    r"("
    r"invalid|not\s+found|already|does\s+not\s+confirm|decline|"
    r"cannot|denied|no\s+matching|self-elevation|validation\s+failed|"
    r"no\s+valid|\bfailed\b"
    r")",
    re.IGNORECASE,
)

# Terminal outcome carried by a message between two *different* participants.
# Self-messages such as "report quota error with resolved rows" are reporting
# steps on a continuing path, not terminal rejections, so they are excluded.
_MESSAGE_REJECTION_RE = re.compile(
    r"(Failure\(|\breject\b|\berror\b|\bdenied\b|\binvalid\b|"
    r"not\s+found|\balready\b|\bdecline\b)",
    re.IGNORECASE,
)
_MESSAGE_RE = re.compile(r"^\s*(\S+)\s*-+>\s*(\S+)\s*:")


class Branch:
    """One branch of a fragment (the first branch or an ``else`` branch)."""

    def __init__(self, label, line_no):
        self.label = label
        self.line_no = line_no
        self.children = []


class Fragment:
    """A group fragment (``alt``/``opt``/``loop``/...) with its branches."""

    def __init__(self, kind, label, line_no):
        self.kind = kind
        self.line_no = line_no
        self.branches = [Branch(label, line_no)]


class Statement:
    """A plain sequence line (message, activate/deactivate, ...)."""

    def __init__(self, text, line_no):
        self.text = text
        self.line_no = line_no


def _parse(text):
    """Parse a PlantUML sequence diagram into a tree of branches/fragments."""
    root = Branch("<root>", 0)
    branch_stack = [root]
    fragment_stack = []
    in_note = False

    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        low = line.lower()

        if in_note:
            if low == "end note" or low == "endnote":
                in_note = False
            continue
        if low.startswith("note"):
            in_note = True
            continue
        if low.startswith("@startuml") or low.startswith("@enduml"):
            continue
        if (
            low.startswith("title")
            or low.startswith("!theme")
            or low.startswith("skinparam")
            or low.startswith("hide")
            or low.startswith("autonumber")
        ):
            continue
        if _DECLARATION_RE.match(low) and "->" not in line:
            continue

        match = _FRAGMENT_RE.match(line)
        if match:
            kind = match.group(1).lower()
            label = match.group(2).strip()
            fragment = Fragment(kind, label, line_no)
            branch_stack[-1].children.append(fragment)
            fragment_stack.append(fragment)
            branch_stack.append(fragment.branches[-1])
            continue

        match = _ELSE_RE.match(line)
        if match:
            if not fragment_stack:
                raise ValueError(f"line {line_no}: 'else' outside a fragment")
            fragment = fragment_stack[-1]
            branch = Branch(match.group(2).strip(), line_no)
            fragment.branches.append(branch)
            branch_stack[-1] = branch
            continue

        if low == "end":
            if not fragment_stack:
                raise ValueError(f"line {line_no}: 'end' without a fragment")
            fragment_stack.pop()
            branch_stack.pop()
            continue

        branch_stack[-1].children.append(Statement(line, line_no))

    if fragment_stack:
        raise ValueError(
            f"{len(fragment_stack)} unclosed fragment(s): "
            f"{[f.kind for f in fragment_stack]}"
        )
    return root


def _is_business(node):
    """True for an actual message step, including self-messages."""
    return isinstance(node, Statement) and "->" in node.text


def _first_business_after(nodes, index):
    for node in nodes[index + 1:]:
        if _is_business(node):
            return node
    return None


def _is_rejection(branch):
    if _LABEL_REJECTION_RE.search(branch.label):
        return True
    for child in branch.children:
        if not isinstance(child, Statement):
            continue
        match = _MESSAGE_RE.match(child.text)
        if not match:
            continue
        source, target = match.group(1), match.group(2)
        if source == target:
            continue
        if _MESSAGE_REJECTION_RE.search(child.text):
            return True
    return False


def _analyze(fragment, inherited_continuation, nodes, index, path):
    """Return violations for ``fragment`` and all fragments nested in it."""
    violations = []
    continuation = _first_business_after(nodes, index) or inherited_continuation

    for branch in fragment.branches:
        if continuation is not None and _is_rejection(branch):
            violations.append(
                {
                    "file": path,
                    "fragment_kind": fragment.kind,
                    "fragment_label": fragment.branches[0].label,
                    "fragment_line": fragment.line_no,
                    "branch_label": branch.label,
                    "branch_line": branch.line_no,
                    "falls_through_to": continuation.text,
                    "falls_through_line": continuation.line_no,
                }
            )

    for branch in fragment.branches:
        children = branch.children
        # Do not descend into a rejection branch: a nested fragment there is
        # already covered by the outer finding (it inherits the same defect).
        if continuation is not None and _is_rejection(branch):
            continue
        for i, child in enumerate(children):
            if isinstance(child, Fragment):
                violations.extend(
                    _analyze(child, continuation, children, i, path)
                )
    return violations


def analyze_file(path):
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    root = _parse(text)
    violations = []
    for index, child in enumerate(root.children):
        if isinstance(child, Fragment):
            violations.extend(
                _analyze(child, None, root.children, index, path)
            )
    return violations


def all_sequence_diagrams():
    return sorted(
        os.path.join(SEQ_DIR, name)
        for name in os.listdir(SEQ_DIR)
        if name.endswith(".puml")
    )


def _format(violations):
    lines = []
    for item in violations:
        rel = os.path.relpath(item["file"], REPO_ROOT)
        lines.append(
            f"{rel}:{item['branch_line']} rejection branch "
            f"{item['branch_label']!r} in {item['fragment_kind']} "
            f"{item['fragment_label']!r} (opened line {item['fragment_line']}) "
            f"falls through to {item['falls_through_to']!r} "
            f"(line {item['falls_through_line']})"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------

def test_sequence_diagrams_parse():
    """Every sequence diagram can be parsed into a balanced fragment tree."""
    for path in all_sequence_diagrams():
        analyze_file(path)


def test_uc_2_2_invalid_handle_does_not_fall_through_to_youtube():
    """KNO-8 finding 1: an invalid handle must not reach the YouTube resolve."""
    path = os.path.join(SEQ_DIR, "UC-2.2_add_channel.puml")
    hits = [
        v for v in analyze_file(path)
        if v["fragment_label"].startswith("Handle invalid")
    ]
    assert not hits, _format(hits)


def test_uc_2_2_api_failure_does_not_fall_through_to_duplicate_check():
    """KNO-8 finding 2: a failed API call must not reach the BigQuery check."""
    path = os.path.join(SEQ_DIR, "UC-2.2_add_channel.puml")
    hits = [
        v for v in analyze_file(path)
        if v["fragment_label"].startswith("API call failed")
    ]
    assert not hits, _format(hits)


def test_uc_2_2_existing_active_does_not_fall_through_to_insert():
    """KNO-8 finding 3: an active duplicate must not reach the insert/audit."""
    path = os.path.join(SEQ_DIR, "UC-2.2_add_channel.puml")
    hits = [
        v for v in analyze_file(path)
        if v["fragment_label"].startswith("Existing active record")
    ]
    assert not hits, _format(hits)


def test_uc_2_2_declined_reactivation_does_not_fall_through_to_commit():
    """KNO-8 finding 4: declining reactivation must not reach the commit path."""
    path = os.path.join(SEQ_DIR, "UC-2.2_add_channel.puml")
    hits = [
        v for v in analyze_file(path)
        if v["fragment_label"].startswith("Confirms reactivation")
    ]
    assert not hits, _format(hits)


def _hits_for(filename, *label_prefixes):
    """Return violations for fragments whose label starts with any prefix."""
    path = os.path.join(SEQ_DIR, filename)
    return [
        v
        for v in analyze_file(path)
        if any(
            v["fragment_label"].startswith(prefix)
            for prefix in label_prefixes
        )
    ]


def test_uc_2_3_rejections_do_not_fall_through_to_details():
    """KNO-8 same-class finding: deactivation rejections must end at the alt."""
    hits = _hits_for(
        "UC-2.3_deactivate_channel.puml",
        "Channel not found",
        "Channel already inactive",
    )
    assert not hits, _format(hits)


def test_uc_2_4_rejections_do_not_fall_through_to_details():
    """KNO-8 same-class finding: reactivation rejections must end at the alt."""
    hits = _hits_for(
        "UC-2.4_reactivate_channel.puml",
        "Channel not found",
        "Channel already active",
    )
    assert not hits, _format(hits)


def test_uc_2_5_rejections_do_not_fall_through_to_parsing():
    """KNO-8 same-class finding: import-format rejections must not continue."""
    hits = _hits_for(
        "UC-2.5_bulk_import.puml",
        "Invalid file format",
        "Spreadsheet has no valid rows",
    )
    assert not hits, _format(hits)


def test_uc_2_6_rejections_do_not_fall_through_to_review():
    """KNO-8 same-class finding: an all-invalid import must not reach review."""
    hits = _hits_for(
        "UC-2.6_review_import.puml",
        "All rows invalid or duplicates",
        "Does not confirm",
    )
    assert not hits, _format(hits)


def test_no_rejection_branch_falls_through_in_any_diagram():
    """KNO-8 finding 5 scope: the same defect class must not recur anywhere."""
    violations = []
    for path in all_sequence_diagrams():
        violations.extend(analyze_file(path))
    assert not violations, (
        f"{len(violations)} rejection branch(es) fall through to a later "
        "business step:\n" + _format(violations)
    )


def _main():
    tests = [
        value
        for name, value in sorted(globals().items())
        if name.startswith("test_") and callable(value)
    ]
    failed = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}\n{exc}\n")
        else:
            print(f"PASS {test.__name__}")
    print(f"\n{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_main())

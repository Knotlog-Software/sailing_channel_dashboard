"""Regression tests for PlantUML CI-gate integrity (KNO-14 / PR #2).

Dorothy's 4/5 review at ``5c4ea551`` flagged that the secret-free
``plantuml`` job downloads ``plantuml-1.2026.10.jar`` with ``curl`` and
executes it with ``java`` without any SHA-256 verification. The
``actions/cache`` entry is keyed only on the version string, so a restored
jar is trusted without verification too. The same review noted the
``(KNO-11, 2026-12-02)`` decision sentence lacks a terminal period.

These checks are static (no Java, no network, no credentials). They pin the
digest of the actual v1.2026.10 release asset, so a typo'd or unverified pin
fails:

    e9bc9e6b2eb715e8c0c929f3dcb5fc1923be13f37599b09c293c66d354e88686

Run directly (no pytest required)::

    python3 tests/python/test_plantuml_ci_integrity.py

or under pytest::

    python3 -m pytest tests/python/test_plantuml_ci_integrity.py
"""

import os
import re
import sys

REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
WORKFLOW_PATH = os.path.join(
    REPO_ROOT, ".github", "workflows", "deploy.yml"
)
DECISIONS_PATH = os.path.join(REPO_ROOT, "agents", "decisions.md")

EXPECTED_SHA256 = (
    "e9bc9e6b2eb715e8c0c929f3dcb5fc1923be13f37599b09c293c66d354e88686"
)
JAR_NAME = "plantuml-1.2026.10.jar"
KNO11_MARKER = "(KNO-11, 2026-12-02)"

_HEX64_RE = re.compile(r"\b[0-9a-fA-F]{64}\b")
_VERIFY_RE = re.compile(
    r"\b(?:sha256sum|shasum\s+-a\s+256|openssl\s+dgst\s+-sha256)\b"
)
_DOWNLOAD_IF_RE = re.compile(r"if\s+\[\s*!\s*-f\s+\"?\$jar\b")
_JOB_START_RE = re.compile(
    r"^  ([A-Za-z0-9][A-Za-z0-9_-]*):\s*(?:#.*)?$"
)


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _strip_comments(text):
    """Drop full-line YAML/shell comments so comment text cannot satisfy a check."""
    return "\n".join(
        line
        for line in text.splitlines()
        if not line.lstrip().startswith("#")
    )


def _job_block(text, name):
    """Return the text of a top-level ``jobs`` entry, or ``None``."""
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        match = _JOB_START_RE.match(line)
        if match and match.group(1) == name:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _JOB_START_RE.match(lines[index]):
            end = index
            break
    return "\n".join(lines[start:end])


def _pinned_digests(text):
    """64-hex digests in the PlantUML job (falling back to the whole workflow)."""
    job = _job_block(text, "plantuml")
    scope = _strip_comments(job if job is not None else text)
    return {digest.lower() for digest in _HEX64_RE.findall(scope)}


def _verification_line_indices(text):
    """Line indices of SHA-256 verification commands outside comments."""
    indices = []
    for index, line in enumerate(text.splitlines()):
        if line.lstrip().startswith("#"):
            continue
        if _VERIFY_RE.search(line):
            indices.append(index)
    return indices


def _download_if_span(text):
    """Inclusive ``(start, end)`` of the ``if [ ! -f "$jar" ]`` block, if any."""
    lines = text.splitlines()
    start = None
    depth = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if start is None:
            if _DOWNLOAD_IF_RE.search(line):
                start = index
                depth = 1
            continue
        if re.match(r"^if\b", stripped):
            depth += 1
        elif re.match(r"^fi\b", stripped):
            depth -= 1
            if depth == 0:
                return start, index
    return (start, len(lines) - 1) if start is not None else (None, None)


def _bullet_containing(text, marker):
    """Collapse the markdown bullet that contains ``marker`` into one line."""
    lines = text.splitlines()
    index = next(
        (i for i, line in enumerate(lines) if marker in line), None
    )
    if index is None:
        return None
    start = index
    while start > 0 and not lines[start].lstrip().startswith("- "):
        if not lines[start - 1].strip():
            break
        start -= 1
    end = index
    while end + 1 < len(lines):
        following = lines[end + 1]
        if not following.strip() or following.lstrip().startswith("- "):
            break
        end += 1
    return re.sub(r"\s+", " ", " ".join(lines[start:end + 1])).strip()


def _workflow_text():
    return _read(WORKFLOW_PATH)


def test_plantuml_job_exists():
    """Sanity: the reviewed head actually ships the secret-free plantuml job."""
    job = _job_block(_workflow_text(), "plantuml")
    assert job is not None, (
        "deploy.yml has no top-level `plantuml:` job; the KNO-11 CI gate is missing."
    )
    assert JAR_NAME in job or "plantuml" in job.lower(), (
        "the `plantuml:` job does not reference PlantUML."
    )


def test_plantuml_jar_digest_is_pinned_to_the_release():
    """The v1.2026.10 jar's SHA-256 must be pinned in the workflow."""
    digests = _pinned_digests(_workflow_text())
    assert EXPECTED_SHA256 in digests, (
        "PlantUML jar integrity is unpinned: expected SHA-256 "
        f"{EXPECTED_SHA256} for {JAR_NAME} was not found in the plantuml job. "
        "Add the digest next to the download so the gate cannot execute an "
        "unverified third-party binary."
    )


def test_plantuml_jar_is_verified_with_sha256():
    """A SHA-256 verification command must exist for the jar."""
    text = _workflow_text()
    indices = _verification_line_indices(text)
    assert indices, (
        "No SHA-256 verification command found in deploy.yml. Verify the jar "
        "with `echo \"<sha256>  $jar\" | sha256sum -c -` (or shasum -a 256 -c) "
        "before `scripts/check_puml.sh` runs it."
    )
    lines = text.splitlines()
    targeted = [
        lines[i]
        for i in indices
        if "$jar" in lines[i] or JAR_NAME in lines[i] or "plantuml" in lines[i].lower()
    ]
    assert targeted, (
        "SHA-256 verification does not reference the PlantUML jar "
        "(expected `$jar`, the jar filename, or `plantuml` on the verification line):\n"
        + "\n".join(lines[i] for i in indices)
    )


def test_verification_runs_on_cache_restore_not_only_on_download():
    """Verification must run after an actions/cache restore, not only on download."""
    text = _workflow_text()
    indices = _verification_line_indices(text)
    assert indices, (
        "No SHA-256 verification command found; a cached jar would be trusted "
        "unverified."
    )
    start, end = _download_if_span(text)
    if start is None:
        return
    inside = [i for i in indices if start <= i <= end]
    assert not inside, (
        "SHA-256 verification is nested inside the `if [ ! -f \"$jar\" ]` "
        "download block, so an `actions/cache` restore skips it. Move the "
        "check outside the block so it runs on every cache hit and miss."
    )


def test_verification_precedes_plantuml_execution():
    """The digest check must run before `scripts/check_puml.sh` executes Java."""
    text = _workflow_text()
    indices = _verification_line_indices(text)
    check_offset = text.find("check_puml.sh")
    if check_offset < 0:
        check_offset = text.find("PLANTUML_JAR")
    assert check_offset >= 0, (
        "deploy.yml never invokes `scripts/check_puml.sh` (or PLANTUML_JAR)."
    )
    assert indices, "No SHA-256 verification command found in deploy.yml."
    lines = text.splitlines(keepends=True)
    verify_offset = sum(len(line) for line in lines[: min(indices)])
    assert verify_offset < check_offset, (
        "PlantUML is executed before its SHA-256 is verified."
    )


def test_kno11_decision_sentence_ends_with_period():
    """The new Documentation & UML decision sentence needs a terminal period."""
    bullet = _bullet_containing(_read(DECISIONS_PATH), KNO11_MARKER)
    assert bullet is not None, (
        f"agents/decisions.md has no bullet containing {KNO11_MARKER}."
    )
    assert bullet.endswith("."), (
        "The KNO-11 decision sentence must end with a terminal period for "
        f"consistency with the preceding KNO-7 sentence: {bullet!r}"
    )


def test_integrity_checks_are_sensitive():
    """Positive control: the predicates accept a verified fixture and reject a bare one."""
    verified = (
        "jobs:\n"
        "  plantuml:\n"
        "    steps:\n"
        "      - name: Download PlantUML\n"
        "        run: |\n"
        f"          expected=\"{EXPECTED_SHA256}\"\n"
        "          jar=\"$HOME/.cache/plantuml/plantuml-1.2026.10.jar\"\n"
        "          mkdir -p \"$HOME/.cache/plantuml\"\n"
        "          if [ ! -f \"$jar\" ]; then\n"
        "            curl -fsSL -o \"$jar\" https://example.invalid/plantuml.jar\n"
        "          fi\n"
        "          echo \"$expected  $jar\" | sha256sum -c -\n"
        "      - name: Check PlantUML syntax\n"
        "        run: PLANTUML_JAR=\"$jar\" bash scripts/check_puml.sh\n"
    )
    bare = verified.replace(
        f"          expected=\"{EXPECTED_SHA256}\"\n", ""
    ).replace(
        "          echo \"$expected  $jar\" | sha256sum -c -\n", ""
    )

    assert EXPECTED_SHA256 in _pinned_digests(verified)
    assert _verification_line_indices(verified)
    start, end = _download_if_span(verified)
    assert not [i for i in _verification_line_indices(verified) if start <= i <= end]

    assert EXPECTED_SHA256 not in _pinned_digests(bare)
    assert not _verification_line_indices(bare)

    nested = verified.replace(
        "          echo \"$expected  $jar\" | sha256sum -c -\n", ""
    ).replace(
        "          fi\n",
        "            echo \"$expected  $jar\" | sha256sum -c -\n          fi\n",
    )
    start, end = _download_if_span(nested)
    assert [i for i in _verification_line_indices(nested) if start <= i <= end], (
        "sensitivity control: verification nested inside the download if was not detected"
    )


def main():
    tests = sorted(
        (name, value)
        for name, value in globals().items()
        if name.startswith("test_") and callable(value)
    )
    failures = []
    for name, test in tests:
        try:
            test()
        except AssertionError as error:
            failures.append((name, str(error)))
            print(f"FAIL {name}: {error}")
        else:
            print(f"PASS {name}")
    print(f"PASS={len(tests) - len(failures)} FAIL={len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

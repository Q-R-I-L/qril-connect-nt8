"""Documentation hygiene: the machine-readable surfaces must not lie.

`llms.txt` and the skills are read by agents that will not notice a broken link. A dead path
in there is worse than a dead path in a README, because nobody clicks it.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]

LINK = re.compile(r"\[[^\]]+\]\((?P<target>[^)]+)\)")


def _front_matter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}
    block = text[4:end]
    out: dict[str, str] = {}
    for line in block.splitlines():
        if ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            out[key.strip()] = value.strip().strip('"')
    return out


def test_llms_txt_links_resolve():
    text = (REPO / "llms.txt").read_text(encoding="utf-8")
    targets = LINK.findall(text)
    assert targets, "llms.txt has no links at all"
    missing = [target for target in targets if not (REPO / target).exists()]
    assert missing == [], f"llms.txt points at paths that do not exist: {missing}"


def test_llms_txt_states_the_boundaries():
    text = (REPO / "llms.txt").read_text(encoding="utf-8")
    for phrase in ("PASS", "FAIL", "UNKNOWN", "pre-release", "not part of this release"):
        assert phrase in text, f"llms.txt no longer mentions {phrase!r}"


def test_every_skill_has_front_matter_and_a_command():
    skills = sorted((REPO / "skills").glob("*/SKILL.md"))
    assert len(skills) == 3, f"expected three skills, found {[s.parent.name for s in skills]}"
    for path in skills:
        text = path.read_text(encoding="utf-8")
        meta = _front_matter(text)
        assert meta.get("name"), f"{path} has no name in its front matter"
        assert meta.get("description"), f"{path} has no description"
        assert "qrconnect " in text, f"{path} shows no command"
        assert path.parent.name == meta["name"], f"{path} name does not match its directory"


def test_readme_claims_map_to_real_tests():
    """Every `tests/…::test_…` the README cites must exist."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    cited = set(re.findall(r"`(tests/[\w/]+\.py)::(\w+)`", readme))
    assert cited, "the README no longer cites any test"
    problems: list[str] = []
    for file_part, test_name in sorted(cited):
        path = REPO / "packages/sdk-python" / file_part
        if not path.exists():
            problems.append(f"{file_part} does not exist")
            continue
        if f"def {test_name}(" not in path.read_text(encoding="utf-8"):
            problems.append(f"{test_name} is not defined in {file_part}")
    assert problems == [], problems


def test_openapi_spec_matches_the_served_paths():
    spec = json.loads(
        (
            REPO / "packages/sdk-python/src/qril_connect/openapi.json"
        ).read_text(encoding="utf-8")
    )
    assert spec["openapi"].startswith("3.1")
    assert {"/v1/health", "/v1/datasets", "/v1/jobs", "/v1/sources"} <= set(spec["paths"])
    # Reads everywhere, and exactly one path that writes: the export queue.
    writes = {
        path
        for path, methods in spec["paths"].items()
        if {"post", "put", "patch", "delete"} & set(methods)
    }
    assert writes == {
        "/v1/jobs",
        "/v1/jobs/{job_id}/cancel",
        "/v1/jobs/{job_id}/resume",
        "/v1/orders",
    }, f"the specification declares a write path nobody reviewed: {writes}"


def test_the_release_process_only_names_commands_that_exist():
    """A process document pointing at a command the tool does not have is worse than none."""
    import contextlib
    import io

    from qril_connect.cli import build_parser

    text = (REPO / "docs/RELEASE-PROCESS.md").read_text(encoding="utf-8")
    commands = sorted(set(re.findall(r"qrconnect ([a-z][a-z0-9-]*)", text)))
    assert len(commands) >= 6, f"the process names only {commands}"
    for name in commands:
        with pytest.raises(SystemExit) as exit_info, contextlib.redirect_stdout(io.StringIO()):
            build_parser().parse_args([name, "--help"])
        assert exit_info.value.code == 0, f"docs/RELEASE-PROCESS.md names unknown command {name!r}"


def test_the_content_plan_only_cites_claims_that_exist():
    """An article may only promise what the claims file can prove."""
    text = (REPO / "docs/CONTENT-PLAN.md").read_text(encoding="utf-8")
    cited = set(re.findall(r"`([a-z0-9-]+)`", text))
    claims = json.loads((REPO / "website/claims.json").read_text(encoding="utf-8"))["claims"]
    known = {claim["id"] for claim in claims}
    unknown = sorted(cited - known)
    assert unknown == [], f"docs/CONTENT-PLAN.md cites claims that do not exist: {unknown}"



MATRIX = REPO / "docs/TEST-MATRIX.md"
REFERENCE = re.compile(r"(?P<path>tests/test_[a-z0-9_]+\.py)::(?P<name>test_[a-z0-9_]+)")


def test_the_test_matrix_names_only_tests_that_exist() -> None:
    """Master plan §17 asks for levels, cases and gates — and a matrix that rots is a false claim.

    Every `tests/test_x.py::test_y` in `docs/TEST-MATRIX.md` has to resolve to a real function.
    Renaming a test without updating the matrix fails here, which is the point: the document is
    the inventory a reviewer reads instead of the suite.
    """
    text = MATRIX.read_text(encoding="utf-8")
    references = {(m.group("path"), m.group("name")) for m in REFERENCE.finditer(text)}
    assert references, "the matrix references no tests at all"

    # The matrix names tests relative to the Python package, which is where they live.
    suite = REPO / "packages/sdk-python"
    missing: list[str] = []
    for path, name in sorted(references):
        source = suite / path
        if not source.exists():
            missing.append(f"{path} (file)")
            continue
        if not re.search(rf"^def {name}\(", source.read_text(encoding="utf-8"), re.MULTILINE):
            missing.append(f"{path}::{name}")
    assert missing == [], f"the test matrix points at tests that do not exist: {missing}"


def test_the_test_matrix_covers_every_section_of_17() -> None:
    """Thirteen levels, sixteen cases, nine gates — the plan's own count, not a summary of it."""
    text = MATRIX.read_text(encoding="utf-8")

    def rows(section: str) -> int:
        start = text.index(section)
        body = text[start:].split("\n## ", 1)[0]
        return sum(1 for line in body.splitlines() if line.startswith("| ") and not line.startswith("| ---") and not line.startswith("| Level") and not line.startswith("| Case") and not line.startswith("| Gate"))

    assert rows("## §17.1 Test levels") == 13
    assert rows("## §17.2 Critical cases") == 16
    assert rows("## §17.3 Release gates") == 9
    assert "open" in text, "an inventory with nothing open would be the suspicious part"

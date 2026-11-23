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
    assert {"/v1/health", "/v1/datasets"} <= set(spec["paths"])
    for path, methods in spec["paths"].items():
        assert set(methods) <= {"get"}, f"{path} declares a non-read method in a read-only API"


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


"""The generated bindings are a second expression of the same contract.

The schemas say what a record is; the bindings say it in a language a consumer compiles. The only
thing that keeps those two from drifting is a test that would fail the moment they disagree — so
every assertion here compares the generated code against the schema, not against a snapshot of the
generated code.

Measured facts, not intentions: which fields are required, which enum values exist, which nested
object got its own declaration, and whether two runs produce the same bytes (a generator with a
timestamp or a set iteration in it is not a gate).
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import pytest

from qril_connect import contracts, contractsgen
from qril_connect.cli import main

REPO = pathlib.Path(__file__).resolve().parents[3]
SCHEMA_DIR = REPO / "packages/data-contracts/schema"
PY_TARGET = REPO / contractsgen.PYTHON_TARGET
TS_TARGET = REPO / contractsgen.TYPESCRIPT_TARGET


def schemas() -> list[tuple[str, dict[str, Any]]]:
    return contractsgen.load_schemas(SCHEMA_DIR)


def schema_names() -> dict[str, dict[str, Any]]:
    return {contractsgen.type_name(name): doc for name, doc in schemas()}


def ts_interface(name: str) -> str:
    text = TS_TARGET.read_text(encoding="utf-8")
    match = re.search(rf"export interface {name} \{{\n(.*?)\n\}}", text, re.DOTALL)
    assert match, f"no TypeScript interface named {name}"
    return match.group(1)


def ts_fields(body: str) -> list[tuple[str, bool]]:
    """(name, optional) per field, ignoring comment lines."""
    out: list[tuple[str, bool]] = []
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("/**", "*")):
            continue
        match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)(\??): ", stripped)
        assert match, f"unparseable field line: {stripped!r}"
        out.append((match.group(1), match.group(2) == "?"))
    return out


# --------------------------------------------------------------------------- coverage of names


def test_every_schema_has_a_python_binding() -> None:
    expected = set(schema_names())
    generated = {name for name in dir(contracts) if isinstance(getattr(contracts, name), type)}
    missing = expected - generated
    assert not missing, f"schemas without a Python binding: {sorted(missing)}"


def test_every_schema_has_a_typescript_interface() -> None:
    text = TS_TARGET.read_text(encoding="utf-8")
    for name in schema_names():
        assert f"export interface {name} {{" in text, f"missing TypeScript interface {name}"


# --------------------------------------------------------------------------- required vs optional


@pytest.mark.parametrize("file_name", [name for name, _ in contractsgen.load_schemas(SCHEMA_DIR)])
def test_required_fields_are_required(file_name: str) -> None:
    name = contractsgen.type_name(file_name)
    document = json.loads((SCHEMA_DIR / file_name).read_text(encoding="utf-8"))
    binding = getattr(contracts, name)

    assert set(binding.__required_keys__) == set(document["required"]), (
        f"{name}: required keys drifted from the schema"
    )
    optional = set(document["properties"]) - set(document["required"])
    assert set(binding.__optional_keys__) == optional, f"{name}: optional keys drifted from the schema"


@pytest.mark.parametrize("file_name", [name for name, _ in contractsgen.load_schemas(SCHEMA_DIR)])
def test_typescript_optional_markers_match_the_schema(file_name: str) -> None:
    name = contractsgen.type_name(file_name)
    document = json.loads((SCHEMA_DIR / file_name).read_text(encoding="utf-8"))
    required = set(document["required"])

    fields = ts_fields(ts_interface(name))
    assert {field for field, _ in fields} == set(document["properties"])
    assert {field for field, optional in fields if not optional} == required


# --------------------------------------------------------------------------- value semantics


def test_enum_becomes_a_closed_literal() -> None:
    """A value outside the enum must not type-check; ``str`` would accept anything."""
    document = json.loads((SCHEMA_DIR / "bar.schema.json").read_text(encoding="utf-8"))
    values = document["properties"]["timestamp_semantics"]["enum"]
    rendered = ", ".join(json.dumps(v) for v in values)
    assert f"timestamp_semantics: Literal[{rendered}]" in PY_TARGET.read_text(encoding="utf-8")
    assert f'timestamp_semantics: {" | ".join(json.dumps(v) for v in values)};' in ts_interface("Bar")


def test_const_becomes_a_literal_not_a_string() -> None:
    """``schema_version`` is fixed: a consumer must not be able to write ``"1.0.1"``."""
    assert 'schema_version: Literal["1.0.0"]' in PY_TARGET.read_text(encoding="utf-8")


def test_nullable_field_keeps_the_null() -> None:
    """``session`` is ``["string", "null"]``; a plain ``str`` would hide a real state."""
    source = PY_TARGET.read_text(encoding="utf-8")
    assert re.search(r"^    session: str \| None$", source, re.MULTILINE)
    assert re.search(r"^  session\?: string \| null;$", ts_interface("Bar"), re.MULTILINE)


def test_nested_object_gets_its_own_declaration() -> None:
    """A session's segments and holidays are records too, not ``Any``."""
    assert "class SessionSegmentsItemRequired(TypedDict):" in PY_TARGET.read_text(encoding="utf-8")
    assert "export interface SessionSegmentsItem {" in TS_TARGET.read_text(encoding="utf-8")


def test_an_unknown_type_is_visible_not_guessed() -> None:
    document = {
        "title": "synthetic",
        "type": "object",
        "additionalProperties": False,
        "required": ["mystery"],
        "properties": {"mystery": {"description": "a type this generator does not know"}},
    }
    text = contractsgen.generate([("synthetic.schema.json", document)], "python")
    assert "mystery: Any" in text
    # The import must follow the usage, or the generated module fails on an unused import.
    assert "from typing import Any, TypedDict" in text

    typescript = contractsgen.generate([("synthetic.schema.json", document)], "typescript")
    assert "mystery: unknown;" in typescript


# --------------------------------------------------------------------------- determinism and gate


def test_generation_is_deterministic() -> None:
    once = contractsgen.generate(schemas(), "python")
    twice = contractsgen.generate(schemas(), "python")
    assert once == twice
    assert "20" not in once.split('"""')[0], "the header must not carry a date"
    assert contractsgen.generate(schemas(), "typescript") == contractsgen.generate(schemas(), "typescript")


def test_checked_in_bindings_match_the_schemas() -> None:
    """The build gate: a schema change without regenerating the bindings fails here."""
    assert contractsgen.check_outputs(REPO, schemas()) == []


def test_check_reports_a_stale_binding(tmp_path: pathlib.Path) -> None:
    for target, text in (
        (tmp_path / contractsgen.PYTHON_TARGET, contractsgen.generate(schemas(), "python")),
        (tmp_path / contractsgen.TYPESCRIPT_TARGET, contractsgen.generate(schemas(), "typescript")),
    ):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    assert contractsgen.check_outputs(tmp_path, schemas()) == []

    stale = tmp_path / contractsgen.PYTHON_TARGET
    stale.write_text(stale.read_text(encoding="utf-8") + "\n# edited by hand\n", encoding="utf-8")
    problems = contractsgen.check_outputs(tmp_path, schemas())
    assert len(problems) == 1
    assert problems[0].startswith("stale:")
    assert problems[0].endswith("contracts.py")


def test_cli_check_passes_for_the_repository() -> None:
    assert main(["types", "--check", "--root", str(REPO)]) == 0


def test_cli_check_finds_the_repository_root_without_being_told(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--root` defaults to the checkout the schemas live in, not to the current directory.

    Run from `packages/sdk-python` the old default resolved `packages/...` twice and reported both
    bindings missing while they sat in the tree — a false failure that looks like stale code.
    """
    monkeypatch.chdir(REPO / "packages/sdk-python")
    assert main(["types", "--check"]) == 0
    assert "both bindings match" in capsys.readouterr().out


def test_cli_check_fails_for_a_stale_tree(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["types", "--check", "--root", str(tmp_path)]) == 1
    assert "missing:" in capsys.readouterr().out


def test_cli_writes_both_bindings(tmp_path: pathlib.Path) -> None:
    assert main(["types", "--root", str(tmp_path)]) == 0
    assert (tmp_path / contractsgen.PYTHON_TARGET).is_file()
    assert (tmp_path / contractsgen.TYPESCRIPT_TARGET).is_file()
    assert main(["types", "--check", "--root", str(tmp_path)]) == 0


def test_missing_schema_dir_is_an_error_not_an_empty_generation(tmp_path: pathlib.Path) -> None:
    with pytest.raises(FileNotFoundError):
        contractsgen.find_schema_dir(tmp_path / "nope")
    (tmp_path / "empty").mkdir()
    with pytest.raises(FileNotFoundError):
        contractsgen.load_schemas(tmp_path / "empty")

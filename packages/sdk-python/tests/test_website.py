"""The public site refuses to publish a claim it cannot prove.

Every test here is a way a marketing page goes wrong: a claim without evidence, evidence that points
at a test that does not exist, a "planned" feature quietly dressed as shipped, a hostile string in a
claim, or a page that loads something from somewhere.
"""

from __future__ import annotations

import html
import json
import pathlib
import re

import pytest

from qril_connect import cli, website
from qril_connect.model import UsageError

REPO = pathlib.Path(__file__).resolve().parents[3]


def _claims(tmp_path: pathlib.Path, claims: list[dict]) -> pathlib.Path:
    path = tmp_path / "claims.json"
    path.write_text(json.dumps({"version": 1, "claims": claims}), encoding="utf-8")
    return path


def _claim(**over) -> dict:
    base = {
        "id": "example",
        "group": "Historical data",
        "status": "shipped",
        "text": "A claim that is true.",
        "evidence": {
            "kind": "test",
            "ref": "packages/sdk-python/tests/test_integrity.py::test_two_exports_are_byte_identical",
        },
    }
    base.update(over)
    return base


def test_the_repository_claims_all_resolve():
    claims = website.load_claims(REPO)
    assert website.check_claims(claims, REPO) == []
    assert any(claim["status"] == "planned" for claim in claims), "a roadmap claim keeps the site honest"


def test_building_writes_five_self_contained_pages(tmp_path):
    summary = website.build(tmp_path / "site", root=REPO)
    pages = [entry for entry in summary["written"] if entry["path"].endswith(".html")]
    images = [entry for entry in summary["written"] if entry["path"].startswith("shots/")]
    assert len(pages) == 5
    # Die Bilder kommen aus dem Baum, sonst zeigt die Seite auf Dateien, die es im Repo nicht gibt.
    assert images, "keine Screenshots mitkopiert"
    for entry in images:
        assert (tmp_path / "site" / entry["path"]).is_file()
    for entry in pages:
        page = (tmp_path / "site" / entry["path"]).read_text(encoding="utf-8")
        assert "<script" not in page
        # Bilder sind erlaubt, solange sie aus dem eigenen Verzeichnis kommen: ein Screenshot der
        # laufenden Oberfläche ist kein Fremdladen. Verboten bleibt jede externe Quelle.
        assert 'src="http' not in page and "src='http" not in page
        assert "@import" not in page
        assert "url(" not in page
        # The only external reference is the source link in the footer.
        assert page.count("https://") == 1 and website.REPO_URL in page
        # Jedes gezeigte Bild liegt auch im Baum: kein Verweis auf ein Asset, das nur im
        # Deployment existiert.
        for ref in re.findall(r'src="(shots/[^"]+)"', page):
            assert (tmp_path / "site" / ref).is_file(), ref


def test_the_lead_form_posts_to_this_origin_and_needs_no_script(tmp_path):
    """A form is the one write path a script-less page can have — so it is checked like one.

    Three properties: the CSP allows exactly the same origin (never `*`, never none — a form that
    is blocked or posts nowhere is worse than no form), the action is a relative path, and the
    honeypot is present so a bot that fills everything writes nothing.
    """
    website.build(tmp_path / "site", root=REPO)
    page = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")

    assert 'form-action \'self\'' in page
    assert "form-action 'none'" not in page
    assert "<form" in page and page.count("<form") == 1
    assert 'method="post"' in page
    assert 'action="/api/auth/waitlist/form"' in page
    assert 'name="website"' in page  # the honeypot the server refuses on
    assert 'name="consent"' in page and "required" in page
    assert "<script" not in page


def test_every_shipped_claim_appears_with_its_evidence(tmp_path):
    website.build(tmp_path / "site", root=REPO)
    page = (tmp_path / "site" / "features.html").read_text(encoding="utf-8")
    for claim in website.load_claims(REPO):
        if claim["status"] != "shipped":
            continue
        assert html.escape(claim["text"]) in page
        reference = claim["evidence"]["ref"]
        assert reference.split("::")[-1] in page


def test_a_shipped_claim_without_evidence_stops_the_build(tmp_path):
    path = _claims(tmp_path, [_claim(evidence=None)])
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "shipped claims need evidence" in str(error.value)
    assert not (tmp_path / "site").exists()


def test_evidence_that_points_at_a_missing_test_stops_the_build(tmp_path):
    path = _claims(
        tmp_path,
        [_claim(evidence={"kind": "test", "ref": "packages/sdk-python/tests/test_integrity.py::test_does_not_exist"})],
    )
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "defines no test_does_not_exist" in str(error.value)


def test_evidence_that_points_at_a_missing_file_stops_the_build(tmp_path):
    path = _claims(tmp_path, [_claim(evidence={"kind": "test", "ref": "tests/nope.py::test_x"})])
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "no such test file" in str(error.value)


def test_a_run_evidence_must_be_a_command_of_this_tool(tmp_path):
    path = _claims(tmp_path, [_claim(evidence={"kind": "run", "ref": "curl https://example.com"})])
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "qrconnect command" in str(error.value)


def test_a_planned_claim_cannot_carry_evidence(tmp_path):
    path = _claims(tmp_path, [_claim(status="planned")])
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "must not carry evidence" in str(error.value)


def test_a_hostile_claim_stays_text(tmp_path):
    payload = '<script>alert(1)</script> & "quoted"'
    path = _claims(tmp_path, [_claim(text=payload)])
    website.build(tmp_path / "site", root=REPO, claims_path=path)
    page = (tmp_path / "site" / "features.html").read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_the_build_is_deterministic(tmp_path):
    first = website.build(tmp_path / "a", root=REPO)
    second = website.build(tmp_path / "b", root=REPO)
    assert [entry["sha256"] for entry in first["written"]] == [entry["sha256"] for entry in second["written"]]


def test_check_only_validates_without_writing(tmp_path):
    summary = website.build(tmp_path / "site", root=REPO, check_only=True)
    assert summary["checked_only"] is True
    assert not (tmp_path / "site").exists()


def test_a_missing_claims_file_is_an_error_not_an_empty_site(tmp_path):
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=tmp_path)
    assert "no claims file" in str(error.value)


def test_unknown_status_is_refused(tmp_path):
    path = _claims(tmp_path, [_claim(status="marketing")])
    with pytest.raises(UsageError) as error:
        website.build(tmp_path / "site", root=REPO, claims_path=path)
    assert "expected one of" in str(error.value)


def test_the_command_reports_what_it_checked(tmp_path, capsys):
    assert cli.main(["site", "--root", str(REPO), "--check"]) == 0
    out = capsys.readouterr().out
    assert "checked" in out
    assert "features.html" in out

    code = cli.main(["site", "--root", str(REPO), "--out", str(tmp_path / "site")])
    assert code == 0
    assert (tmp_path / "site" / "index.html").is_file()

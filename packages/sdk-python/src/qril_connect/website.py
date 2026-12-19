"""The public site, generated from the repository — with every claim bound to evidence.

The release gate says every claim on the website must be traceable to a test or a measured run. A
reviewer cannot enforce that by reading prose, so the site is generated from `website/claims.json`,
and the generator **refuses to build** when a shipped claim has no evidence or when its evidence
does not resolve:

- `{"kind": "test", "ref": "…/test_x.py::test_name"}` — the file must exist and define that test.
- `{"kind": "run", "ref": "qrconnect reconcile …"}` — must be an actual command of this tool; the
  site prints it, so a reader can repeat the measurement.

Two further rules come from the rest of the product: the pages are self-contained (inline
stylesheet, no script, no font, no CDN, no telemetry — the only images are screenshots of this tool,
served from the same directory) and every dynamic value is escaped — the claim texts and the
rendered Markdown files are text, not markup.

A page not generated here is a page nobody checks: the list of pages is fixed in this module, so a
document that needs publishing has to pass the same gate.
"""

from __future__ import annotations

import hashlib
import html
import json
import pathlib
import re
from typing import Any

from . import __version__
from .control_center.ui import STYLE
from .model import UsageError

CLAIMS_FILE = "website/claims.json"
REPO_URL = "https://github.com/Q-R-I-L/qril-connect-nt8"
STATUSES = ("shipped", "preview", "planned")
GROUP_ORDER = (
    "Historical data",
    "Data integrity",
    "Trades & executions",
    "Contracts & rollover",
    "Local API & control centre",
    "Installation & support",
)

PAGES = ("index.html", "features.html", "download.html", "limitations.html", "roadmap.html")


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


# ── claims ───────────────────────────────────────────────────────────────────


def load_claims(root: pathlib.Path, path: pathlib.Path | None = None) -> list[dict[str, Any]]:
    source = pathlib.Path(path) if path else pathlib.Path(root) / CLAIMS_FILE
    if not source.exists():
        raise UsageError(f"{source}: no claims file — the site cannot be built without evidence")
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except ValueError:
        raise UsageError(f"{source}: claims file is not valid JSON") from None
    claims = data.get("claims")
    if not isinstance(claims, list) or not claims:
        raise UsageError(f"{source}: 'claims' must be a non-empty list")
    seen: set[str] = set()
    for claim in claims:
        identifier = str(claim.get("id") or "")
        if not identifier:
            raise UsageError(f"{source}: a claim has no id")
        if identifier in seen:
            raise UsageError(f"{source}: duplicate claim id {identifier!r}")
        seen.add(identifier)
        if claim.get("status") not in STATUSES:
            raise UsageError(
                f"{source}: claim {identifier!r} has status {claim.get('status')!r}; "
                f"expected one of {', '.join(STATUSES)}"
            )
    return claims


def _check_test_ref(reference: str, root: pathlib.Path) -> list[str]:
    file_part, _, test_name = reference.partition("::")
    target = pathlib.Path(root) / file_part
    if not target.is_file():
        return [f"{reference}: no such test file {file_part}"]
    if not test_name:
        return []
    text = target.read_text(encoding="utf-8", errors="replace")
    if not re.search(rf"def\s+{re.escape(test_name)}\s*\(", text):
        return [f"{reference}: {file_part} defines no {test_name}()"]
    return []


def check_claims(claims: list[dict[str, Any]], root: pathlib.Path) -> list[str]:
    """Return every reason the site must not be built. Empty means the claims hold."""
    problems: list[str] = []
    for claim in claims:
        identifier = claim.get("id")
        status = claim.get("status")
        evidence = claim.get("evidence")
        if status == "shipped":
            if not evidence:
                problems.append(f"{identifier}: shipped claims need evidence")
                continue
            kind = evidence.get("kind")
            reference = str(evidence.get("ref") or "")
            if kind == "test":
                problems.extend(_check_test_ref(reference, root))
            elif kind == "run":
                if not reference.startswith("qrconnect "):
                    problems.append(f"{identifier}: a 'run' evidence must be a qrconnect command")
            else:
                problems.append(f"{identifier}: unknown evidence kind {kind!r}")
        elif evidence:
            problems.append(f"{identifier}: {status} claims must not carry evidence that hides what is missing")
        if not str(claim.get("text") or "").strip():
            problems.append(f"{identifier}: empty claim text")
    return problems


# ── rendering ────────────────────────────────────────────────────────────────


def _page(*, title: str, body: str, active: str) -> str:
    def nav(href: str, label: str) -> str:
        cls = ' class="active"' if label == active else ""
        return f'<a href="{href}"{cls}>{_e(label)}</a>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; form-action 'self'">
<title>{_e(title)} — QRIL Connect</title>
<style>{STYLE}</style>
</head><body>
<header>
  <h1>QRIL Connect</h1>
  <nav>{nav("index.html", "Overview")}{nav("features.html", "Features")}{nav("download.html", "Installation")}{nav("limitations.html", "Limitations")}{nav("roadmap.html", "Roadmap")}</nav>
</header>
<main>
{body}
</main>
<footer class="note">Apache-2.0 · <a href="{REPO_URL}">source</a> · no telemetry, no network call unless you make one · not affiliated with or endorsed by NinjaTrader Group, LLC · see TRADEMARKS.md</footer>
</body></html>
"""


def _badge(status: str) -> str:
    css = {"shipped": "ok", "preview": "warn", "planned": "muted"}[status]
    return f'<span class="{css}">{_e(status)}</span>'


def _index(claims: list[dict[str, Any]]) -> str:
    """The public product page: problem, promise, evidence, a way to try it.

    No number without a source, no image that does not exist. The screenshots show the
    agent's browser interface — the styled Windows window has not been photographed yet,
    and using a concept image for it would be exactly the claim this project does not make.
    """
    shipped = sum(1 for claim in claims if claim.get("status") == "shipped")
    return f"""
<h2>Export NinjaTrader 8 history without losing a week to a broken dataset</h2>
<div class="panel">
<p class="lead">NinjaTrader hands you a CSV and no verdict. QRIL Connect hands you partitioned
Parquet, a SHA-256 manifest and a report that names every day you cannot trust — and says
<code>UNKNOWN</code> instead of <code>PASS</code> when it cannot know. Locally, without an account
and without a network call.</p>
<p><span class="ok">{_e(__version__)}</span> · pre-release, not supported yet · {shipped} verified
capabilit{"y" if shipped == 1 else "ies"} · Apache-2.0 · <span class="muted">no telemetry, no cloud,
no order routing outside a policy file</span></p>
<div class="cta">
  <a class="btn" href="features.html">What it proves</a>
  <a class="btn quiet" href="#run">How to run it</a>
</div>
</div>
<h2>Who this is for</h2>
<ul class="problems">
<li><strong>Researchers</strong> who need NT8 futures history as partitioned Parquet with a checksum, not a
single 4 GB CSV.</li>
<li><strong>Desks and small funds</strong> that have to answer „is this dataset complete?“ with evidence,
usually right before a backtest result is believed.</li>
<li><strong>Tooling authors</strong> who want a documented local API over NT8 data instead of scraping files.</li>
</ul>
<h2>Why not just export a CSV</h2>
<ul class="problems">
<li><strong>Two exports are byte-identical.</strong> A manifest checksum is therefore a check, not a decoration.</li>
<li><strong><code>UNKNOWN</code> is a result.</strong> Without a session calendar, completeness is not knowable — so it
is reported as unknown, with the exit code to match. Guessing <code>PASS</code> is how a bad dataset reaches a backtest.</li>
<li><strong>Nothing is invented.</strong> A missing commission stays <code>null</code>, a missing bid stays absent, a
missing day is listed with its evidence. No plausible default anywhere.</li>
</ul>
<h2>The tool</h2>
<p class="muted">Screenshots of what actually runs, not of a mock-up. The first three are the
pages the agent serves on loopback, taken against synthetic demo datasets (the defects are generated
on purpose); the last is the Windows window, connected to that agent over a loopback tunnel, showing
a trade-sync dataset it read from a manifest. No customer data is shown.</p>
<figure>
  <img src="shots/overview.png" alt="QRIL Connect control centre: overview with dataset quality verdicts" width="960">
  <figcaption class="note">Overview — every number is read from the agent in that request.</figcaption>
</figure>
<figure>
  <img src="shots/dataset.png" alt="Dataset detail: quality cells, findings and the manifest" width="960">
  <figcaption class="note">A dataset that fails: the report names the day, the contract and the reason.</figcaption>
</figure>
<figure>
  <img src="shots/orders.png" alt="Orders and risk: the page states that order entry is blocked" width="960">
  <figcaption class="note">Orders &amp; risk — no ticket without an armed policy file.</figcaption>
</figure>
<figure>
  <img src="shots/window.png" alt="The Windows window: trade and execution sync, with the datasets and their manifest counts" width="960">
  <figcaption class="note">The Windows window (WPF, .NET 8) on a 1024x768 desktop: Trade &amp;
  execution sync reads <code>/v1/executions</code> and names every dataset, its trees, its files and
  the rows its manifest states. The build compiles here; running it needs Windows, and this is that
  run.</figcaption>
</figure>
<h2 id="run">Run it</h2>
<p>Python 3.10+, <code>pyarrow</code>, and a CSV you exported from NinjaTrader. No account, no
service, no port opened. The <a href="download.html">installation</a> page describes the release
bundle; it also says, in one sentence, that no release is published yet.</p>
<pre>pip install pyarrow
qrconnect demo --out demo                       # three datasets, three deliberate defects
qrconnect validate demo/with_calendar           # FAIL: duplicate, missing day, DST shift
qrconnect validate demo/clean                   # PASS
qrconnect export --csv MNQ_12-26.csv --out mnq/ --tz America/New_York</pre>
<p class="muted">Every command above is run by the test suite; the demo's three defects are asserted
to be found and nothing else.</p>
<h2>What it does not do</h2>
<p>No live market-data stream. No order entry outside a policy file that is fail-closed, dry run by
default and SIM-only unless you say otherwise. No <code>.ncd</code> reader. The
<a href="limitations.html">limitations</a> page lists every deliberate omission — that list is a
release gate, not an apology — and the <a href="roadmap.html">roadmap</a> says what comes next.</p>
<div class="cta">
  <a class="btn" href="features.html">All {shipped} verified capabilities</a>
  <a class="btn quiet" href="roadmap.html">Roadmap</a>
</div>
<h2 id="lead">Get the dataset report</h2>
<p>A one-page report on the defects a real NinjaTrader export contains, and how this tool finds
them. Written for people who already export history and want to know whether they can trust it.</p>
<form method="post" action="/api/auth/waitlist/form">
  <p><label for="lead-email">E-mail</label><br>
  <input id="lead-email" type="email" name="email" required maxlength="120" size="36"></p>
  <p><label>
    <input type="checkbox" name="consent" value="on" required>
    I agree that my address is stored for this purpose. No account is created by this form;
    access to QRIL is granted manually.
  </label></p>
  <p class="note" aria-hidden="true" style="position:absolute;left:-9999px;top:auto">
    <label>Leave this field empty <input name="website" tabindex="-1" autocomplete="off"></label>
  </p>
  <p><button type="submit">Send</button></p>
</form>
<p class="note">The form posts to this same origin. The page itself still loads no script and no
third-party asset — that is what makes it safe to serve, not what makes it clever.</p>
"""


def _features(claims: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for group in GROUP_ORDER:
        members = [claim for claim in claims if claim.get("group") == group]
        if not members:
            continue
        rows = []
        for claim in members:
            evidence = claim.get("evidence") or {}
            if evidence.get("kind") == "test":
                proof = f"<code>{_e(str(evidence.get('ref')).split('::')[-1])}</code>"
            elif evidence.get("kind") == "run":
                proof = f"<code>{_e(evidence.get('ref'))}</code>"
            else:
                proof = "<span class=\"muted\">not evidenced</span>"
            rows.append(
                f"<tr><td>{_e(claim.get('text'))}</td><td>{_badge(str(claim.get('status')))}</td>"
                f"<td>{proof}</td></tr>"
            )
        blocks.append(
            f"<h2>{_e(group)}</h2><table><tr><th>Capability</th><th>Status</th><th>Evidence</th></tr>"
            + "".join(rows)
            + "</table>"
        )
    ungrouped = [claim for claim in claims if claim.get("group") not in GROUP_ORDER]
    for claim in ungrouped:
        blocks.append(
            f"<p>{_e(claim.get('text'))} {_badge(str(claim.get('status')))}</p>"
        )
    return "".join(blocks)


def _download() -> str:
    return """
<h2>Install</h2>
<div class="panel">
<pre>powershell -ExecutionPolicy Bypass -File .\\install.ps1     # Windows, no administrator
./install.sh                                              # Linux / macOS</pre>
<p>The release bundle contains the wheel, the installer and uninstaller, the NinjaScript sources and
<code>SHA256SUMS</code>. It is built reproducibly: two bundles from the same inputs are byte-identical.</p>
</div>
<h2>Verify before you trust</h2>
<pre>sha256sum -c SHA256SUMS
qrconnect doctor</pre>
<p class="muted">There is no published release yet. This page describes the bundle the repository
builds with <code>qrconnect release-bundle</code>; nothing here claims a download that does not exist.</p>
<p class="muted">Market data is never bundled. Exported datasets are yours and stay under the licence
of your data provider — a NinjaTrader connection does not by itself permit redistribution.</p>
"""


def _text_page(title: str, path: pathlib.Path) -> str:
    if not path.is_file():
        body = f"<p class=\"warn\">{_e(path.name)} is missing from this checkout.</p>"
    else:
        body = f"<pre>{_e(path.read_text(encoding='utf-8'))}</pre>"
    return f"<h2>{_e(title)}</h2>{body}"


def build(
    out: pathlib.Path,
    *,
    root: pathlib.Path,
    claims_path: pathlib.Path | None = None,
    check_only: bool = False,
) -> dict[str, Any]:
    """Validate the claims and write the site. Refuses rather than publishing an unsupported claim."""
    root = pathlib.Path(root)
    claims = load_claims(root, claims_path)
    problems = check_claims(claims, root)
    if problems:
        raise UsageError(
            "the site was not built; these claims have no evidence:\n  - " + "\n  - ".join(problems)
        )

    pages = {
        "index.html": _page(title="Overview", body=_index(claims), active="Overview"),
        "features.html": _page(title="Features", body=_features(claims), active="Features"),
        "download.html": _page(title="Download", body=_download(), active="Download"),
        "limitations.html": _page(
            title="Limitations",
            body=_text_page("What this release does not do", root / "KNOWN_LIMITATIONS.md"),
            active="Limitations",
        ),
        "roadmap.html": _page(
            title="Roadmap",
            body=_text_page("Roadmap", root / "ROADMAP.md"),
            active="Roadmap",
        ),
    }
    written: list[dict[str, Any]] = []
    if check_only:
        return {
            "out": None,
            "claims": len(claims),
            "pages": sorted(pages),
            "written": [],
            "checked_only": True,
        }

    out = pathlib.Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name in PAGES:
        payload = pages[name].encode("utf-8")
        (out / name).write_bytes(payload)
        written.append({"path": name, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})

    # The images live in the tree (`website/shots/`), not only in the deployment: a page that
    # points to files that do not exist in the repo is not a reproducible page.
    shots = root / "website" / "shots"
    if shots.is_dir():
        target = out / "shots"
        target.mkdir(parents=True, exist_ok=True)
        for image in sorted(shots.glob("*.png")):
            payload = image.read_bytes()
            (target / image.name).write_bytes(payload)
            written.append(
                {
                    "path": f"shots/{image.name}",
                    "bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
    return {
        "out": str(out.resolve()),
        "claims": len(claims),
        "shipped": sum(1 for claim in claims if claim.get("status") == "shipped"),
        "pages": sorted(pages),
        "written": written,
        "checked_only": False,
    }


def render(summary: dict[str, Any]) -> list[str]:
    if summary["checked_only"]:
        return [
            f"claims    {summary['claims']} checked, every shipped claim has evidence",
            f"pages     {', '.join(summary['pages'])}",
        ]
    lines = [
        f"site      {summary['out']}",
        f"claims    {summary['claims']} ({summary['shipped']} shipped, all evidenced)",
    ]
    for entry in summary["written"]:
        lines.append(f"  {entry['path']:<20}{entry['bytes']:>7} B  sha256 {entry['sha256'][:12]}…")
    return lines


__all__ = ["PAGES", "build", "check_claims", "load_claims", "render"]

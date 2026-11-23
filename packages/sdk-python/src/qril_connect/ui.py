"""The local control centre: server-rendered pages, one self-contained stylesheet.

Why server-rendered: the API token is a credential, and a page that fetches `/v1/...` from
JavaScript has to hold it somewhere — a variable, localStorage, or a URL. None of those are
better than a cookie the browser never exposes to script. Every value on these pages comes from
the same functions the JSON API uses, so a number shown here is a number the API can prove.

What the pages refused to do, deliberately:

- No area lists a metric the store does not have. "Live latency", "order flow" and "account
  balance" have no source in this release, so they are named in *Limits* instead of rendered as
  a zero.
- No external asset, no font, no CDN, no telemetry: the page works offline and can be saved.
- Every dynamic string is `html.escape`d. Dataset names come from the file system and contract
  names from third-party exports; both are untrusted input in a page the user opens.
"""

from __future__ import annotations

import html
from typing import Any

STYLE = """
:root { color-scheme: dark light; --bg:#0d1117; --panel:#161b22; --line:#30363d; --fg:#e6edf3;
        --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --bad:#f85149; --accent:#58a6ff; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:14px/1.5 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
header { border-bottom:1px solid var(--line); padding:14px 22px; display:flex; gap:22px;
         align-items:baseline; flex-wrap:wrap; }
header h1 { font-size:16px; margin:0; letter-spacing:.02em; }
header nav a { color:var(--muted); text-decoration:none; margin-right:16px; }
header nav a:hover, header nav a.active { color:var(--fg); }
main { padding:22px; max-width:1100px; }
h2 { font-size:13px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted);
     margin:26px 0 10px; }
table { border-collapse:collapse; width:100%; }
th, td { text-align:left; padding:7px 10px; border-bottom:1px solid var(--line); vertical-align:top; }
th { color:var(--muted); font-weight:500; font-size:12px; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; }
code, .mono { font-family:"SF Mono", ui-monospace, Menlo, Consolas, monospace; font-size:12.5px; }
.panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:16px 18px; }
.tiles { display:flex; gap:14px; flex-wrap:wrap; }
.tile { background:var(--panel); border:1px solid var(--line); border-radius:8px;
        padding:14px 18px; min-width:150px; }
.tile .n { font-size:24px; font-variant-numeric:tabular-nums; }
.tile .l { color:var(--muted); font-size:12px; text-transform:uppercase; letter-spacing:.06em; }
.ok { color:var(--ok); } .warn { color:var(--warn); } .bad { color:var(--bad); }
.muted { color:var(--muted); } a { color:var(--accent); }
.note { color:var(--muted); font-size:12.5px; margin-top:10px; }

/* Light mode is a token swap, not a second stylesheet: the same page has to pass the same
   contrast floor in both schemes, and a test computes it rather than trusting the palette. */
@media (prefers-color-scheme: light) {
  :root { --bg:#ffffff; --panel:#f6f8fa; --line:#d0d7de; --fg:#1f2328; --muted:#59636e;
          --ok:#116329; --warn:#7d4e00; --bad:#a40e26; --accent:#0550ae; }
}
"""


def _e(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def _status_class(status: str | None) -> str:
    return {"PASS": "ok", "FAIL": "bad", "UNKNOWN": "warn"}.get(status or "", "muted")


def _page(title: str, body: str, *, active: str) -> str:
    def nav(href: str, label: str) -> str:
        cls = ' class="active"' if label == active else ""
        return f'<a href="{href}"{cls}>{_e(label)}</a>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>QRIL Connect — {_e(title)}</title>
<style>{STYLE}</style>
</head><body>
<header>
  <h1>QRIL Connect</h1>
  <nav>{nav("/ui", "Overview")}{nav("/ui/datasets", "Datasets")}{nav("/ui/jobs", "Jobs")}{nav("/ui/limits", "Limits")}</nav>
</header>
<main>
{body}
</main>
</body></html>
"""


def overview(
    *,
    version: str,
    root: str,
    datasets: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
    state_dir: str,
) -> str:
    by_quality = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0, "none": 0}
    for entry in datasets:
        by_quality[entry.get("quality_status") or "none"] = (
            by_quality.get(entry.get("quality_status") or "none", 0) + 1
        )
    job_states: dict[str, int] = {}
    for job in jobs:
        job_states[job.get("state", "?")] = job_states.get(job.get("state", "?"), 0) + 1

    tiles = [
        ("datasets", len(datasets)),
        ("quality PASS", by_quality["PASS"]),
        ("quality FAIL", by_quality["FAIL"]),
        ("quality UNKNOWN", by_quality["UNKNOWN"]),
        ("jobs in queue", job_states.get("QUEUED", 0)),
        ("jobs running", job_states.get("RUNNING", 0)),
    ]
    tile_html = "".join(
        f'<div class="tile"><div class="n">{_e(count)}</div><div class="l">{_e(label)}</div></div>'
        for label, count in tiles
    )
    rows = "".join(
        f"<tr><td><a href=\"/ui/datasets/{_e(entry['name'])}\">{_e(entry['name'])}</a></td>"
        f"<td class=\"mono\">{_e(entry.get('dataset_id') or '—')}</td>"
        f"<td class=\"num\">{_e(entry.get('exported_rows') if entry.get('exported_rows') is not None else '—')}</td>"
        f"<td class=\"{_status_class(entry.get('quality_status'))}\">{_e(entry.get('quality_status') or 'not validated')}</td></tr>"
        for entry in datasets
    ) or '<tr><td colspan="4" class="muted">no datasets in this root</td></tr>'

    body = f"""
<h2>This server</h2>
<div class="panel">
<table>
<tr><th>version</th><td class="mono">qril-connect {_e(version)}</td></tr>
<tr><th>dataset root</th><td class="mono">{_e(root)}</td></tr>
<tr><th>job state</th><td class="mono">{_e(state_dir)}</td></tr>
</table>
<div class="note">Read-only. No live market data, no order routing, no network calls: this page
is served from the loopback API with the same token every <code>/v1</code> path requires.</div>
</div>

<h2>Quality at a glance</h2>
<div class="tiles">{tile_html}</div>

<h2>Datasets</h2>
<div class="panel">
<table>
<tr><th>name</th><th>dataset id</th><th class="num">rows</th><th>quality</th></tr>
{rows}
</table>
</div>
"""
    return _page("Overview", body, active="Overview")


def dataset_list(datasets: list[dict[str, Any]]) -> str:
    rows = "".join(
        f"<tr><td><a href=\"/ui/datasets/{_e(entry['name'])}\">{_e(entry['name'])}</a></td>"
        f"<td class=\"mono\">{_e(entry.get('dataset_id') or '—')}</td>"
        f"<td class=\"num\">{_e(entry.get('exported_rows') if entry.get('exported_rows') is not None else '—')}</td>"
        f"<td class=\"{_status_class(entry.get('status'))}\">{_e(entry.get('status') or '—')}</td>"
        f"<td class=\"{_status_class(entry.get('quality_status'))}\">{_e(entry.get('quality_status') or 'not validated')}</td></tr>"
        for entry in datasets
    ) or '<tr><td colspan="5" class="muted">no datasets in this root</td></tr>'
    body = f"""
<h2>Datasets</h2>
<div class="panel">
<table>
<tr><th>name</th><th>dataset id</th><th class="num">rows</th><th>export status</th><th>quality</th></tr>
{rows}
</table>
<div class="note">Export status is what the manifest says. Quality is what the last validation
said; a dataset that was never validated shows <code>not validated</code>, not PASS.</div>
</div>
"""
    return _page("Datasets", body, active="Datasets")


def dataset_detail(
    *,
    name: str,
    manifest: dict[str, Any] | None,
    quality: dict[str, Any] | None,
) -> str:
    if manifest is None and quality is None:
        body = f'<h2>Dataset {_e(name)}</h2><div class="panel">No manifest and no quality report in this directory.</div>'
        return _page(name, body, active="Datasets")

    manifest_rows = ""
    if manifest is not None:
        counts = manifest.get("counts") or {}
        coverage = manifest.get("coverage") or {}
        period = manifest.get("requested_period") or {}
        files = manifest.get("files") or []
        manifest_rows = f"""
<tr><th>dataset id</th><td class="mono">{_e(manifest.get('dataset_id'))}</td></tr>
<tr><th>export job</th><td class="mono">{_e(manifest.get('export_job_id') or '—')}</td></tr>
<tr><th>created</th><td class="mono">{_e(manifest.get('created_at'))}</td></tr>
<tr><th>requested period</th><td class="mono">{_e(period.get('start') or 'open')} … {_e(period.get('end') or 'open')}</td></tr>
<tr><th>rows / files</th><td class="num">{_e(counts.get('exported_rows'))} / {_e(len(files))}</td></tr>
<tr><th>coverage</th><td class="{_status_class(coverage.get('status'))}">{_e(coverage.get('status'))}</td></tr>
"""
    findings = ""
    if quality is not None:
        summary = quality.get("summary") or {}
        cells = quality.get("cells") or []
        failures = [c for c in cells if c.get("status") == "FAIL"]
        findings = f"""
<h2>Validation</h2>
<div class="panel">
<table>
<tr><th>status</th><td class="{_status_class(summary.get('status'))}">{_e(summary.get('status'))}</td></tr>
<tr><th>cells</th><td>{_e(summary.get('cells_total'))} total · {_e(summary.get('cells_pass'))} pass · {_e(summary.get('cells_fail'))} fail · {_e(summary.get('cells_unknown'))} unknown</td></tr>
<tr><th>findings</th><td>{_e(summary.get('findings_total'))}</td></tr>
</table>
</div>"""
        if failures:
            finding_rows = "".join(
                f"<tr><td class=\"mono\">{_e(cell.get('day'))}</td><td>{_e(cell.get('contract'))}</td>"
                f"<td class=\"bad\">{_e(cell.get('status'))}</td><td>{_e(cell.get('reason'))}</td></tr>"
                for cell in failures[:50]
            )
            findings += f"""
<h2>Failing cells</h2>
<div class="panel"><table>
<tr><th>day</th><th>contract</th><th>status</th><th>reason</th></tr>
{finding_rows}
</table></div>"""

    body = f"""
<h2>Dataset {_e(name)}</h2>
<div class="panel">
<table>
{manifest_rows or '<tr><td class="muted">no manifest: this directory is not an export</td></tr>'}
</table>
<div class="note">Checksums are in the manifest and verified by <code>qrconnect manifest</code>;
this page does not re-hash files on every request.</div>
</div>
{findings}
"""
    return _page(name, body, active="Datasets")


def jobs_page(jobs: list[dict[str, Any]], state_dir: str) -> str:
    rows = "".join(
        f"<tr><td class=\"mono\">{_e(job.get('job_id'))}</td><td>{_e(job.get('state'))}</td>"
        f"<td>{_e(job.get('kind'))}</td><td class=\"mono\">{_e(job.get('source'))}</td>"
        f"<td class=\"num\">{_e(job.get('rows') if job.get('rows') is not None else '—')}</td>"
        f"<td>{_e(job.get('error') or '')}</td></tr>"
        for job in jobs
    ) or '<tr><td colspan="6" class="muted">the queue is empty</td></tr>'
    body = f"""
<h2>Jobs</h2>
<div class="panel">
<table>
<tr><th>job</th><th>state</th><th>kind</th><th>source</th><th class="num">rows</th><th>error</th></tr>
{rows}
</table>
<div class="note">State directory: <span class="mono">{_e(state_dir)}</span>. A job is queued
before any work starts, and a cancelled or interrupted job never reads as complete.</div>
</div>
"""
    return _page("Jobs", body, active="Jobs")


def limits_page(version: str) -> str:
    items = [
        ("Live streaming", "Not offered. The platform's delivery path adds tens of seconds; a product that calls that live is lying."),
        ("Order routing", "Not in this release. The order path is gated and SIM-only, and no released build exposes it."),
        (".ncd reader", "Not implemented. The format is undocumented and the data rights are unclear."),
        ("Telemetry", "None. This page and the agent make no network call of their own."),
        ("Completeness", "Judged only against a session calendar; without one the verdict is UNKNOWN, never PASS."),
    ]
    rows = "".join(f"<tr><th>{_e(name)}</th><td>{_e(text)}</td></tr>" for name, text in items)
    body = f"""
<h2>What this release does not do</h2>
<div class="panel">
<table>{rows}</table>
<div class="note">qril-connect {_e(version)} — the same limits are in KNOWN_LIMITATIONS.md.</div>
</div>
"""
    return _page("Limits", body, active="Limits")


__all__ = ["dataset_detail", "dataset_list", "jobs_page", "limits_page", "overview"]

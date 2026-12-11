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
import pathlib
from typing import Any

from .. import policy as policy_module

STYLE = """
:root { color-scheme: dark light; --bg:#0d1117; --panel:#161b22; --line:#30363d; --fg:#e6edf3;
        --muted:#8b949e; --ok:#3fb950; --warn:#d29922; --bad:#f85149; --accent:#58a6ff; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg);
       font:14px/1.5 -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
header { border-bottom:1px solid var(--line); padding:14px 22px; display:flex; gap:22px;
         align-items:baseline; flex-wrap:wrap; }
header h1 { font-size:16px; margin:0; letter-spacing:.02em; }
header nav { display:flex; flex-wrap:wrap; gap:2px 16px; }
/* Ein Label, das mitten im Wort umbricht ("API &" / "developer"), sieht wie ein Fehler aus.
   Umgebrochen wird zwischen den Einträgen, nie innerhalb eines Eintrags. */
header nav a { color:var(--muted); text-decoration:none; white-space:nowrap; }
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
/* A finding list, not a bulleted paragraph: the problems sit under the table they belong to. */
ul.problems { list-style:none; padding:0; margin:10px 0 0; font-size:12.5px; }
ul.problems li { padding:2px 0; }
/* Zwei Knöpfe für die Produktseite: einer führt zum Download, einer zu den Belegen. */
.cta { display:flex; gap:10px; flex-wrap:wrap; margin:16px 0 2px; }
.btn { display:inline-block; padding:9px 16px; border-radius:7px; text-decoration:none;
       background:#1f6feb; color:#fff; font-weight:600; border:1px solid #1f6feb; }
.btn.quiet { background:transparent; color:var(--fg); border:1px solid var(--line); }
.btn:hover { background:#2f80ed; }
.btn.quiet:hover { background:var(--panel); }
.lead { font-size:15px; }
figure { margin:18px 0; }
figure img { max-width:100%; height:auto; border:1px solid var(--line); border-radius:8px; display:block; }
figcaption { margin-top:6px; }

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


def _level_class(level: Any) -> str:
    return {"debug": "muted", "info": "", "warning": "warn", "error": "bad"}.get(str(level), "muted")


def _num(value: Any) -> str:
    """A number that is not there stays a dash: a measured zero is still printed as zero."""
    if value is None or isinstance(value, bool):
        return "—"
    return str(value)


def _bytes(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


#: The twelve areas of master plan §10.2, in that order, each with the state this build can
#: honestly give. An area without a source is a page that says so — not a missing link, and
#: certainly not a tile with a zero in it.
NAV: tuple[tuple[str, str], ...] = (
    ("/ui", "Overview"),
    ("/ui/connections", "Connections"),
    ("/ui/datasets", "Historical data"),
    ("/ui/integrity", "Integrity"),
    ("/ui/quotes", "Quotes"),
    ("/ui/orders", "Orders & risk"),
    ("/ui/api", "API & developer"),
    ("/ui/qril", "QRIL"),
    ("/ui/jobs", "Jobs"),
    ("/ui/diagnostics", "Diagnostics"),
    ("/ui/settings", "Settings"),
    ("/ui/limits", "Limits"),
)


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
  <nav>{"".join(nav(href, label) for href, label in NAV)}</nav>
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
        f"<td class=\"num\">{_e(f'{rows_written:,}' if (rows_written := entry.get('exported_rows')) is not None else '—')}</td>"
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
<div class="note">Read-only. No live market data, no order form, no network calls: this page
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
    return _page("Datasets", body, active="Historical data")


def dataset_detail(
    *,
    name: str,
    manifest: dict[str, Any] | None,
    quality: dict[str, Any] | None,
) -> str:
    if manifest is None and quality is None:
        body = f'<h2>Dataset {_e(name)}</h2><div class="panel">No manifest and no quality report in this directory.</div>'
        return _page(name, body, active="Historical data")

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
    return _page(name, body, active="Historical data")


def _partition_cell(job: dict[str, Any]) -> str:
    """`2 / 3`, or the bare count when the agent did not state a total.

    A percentage without an exact denominator would be invented; the agent knows the total after it
    has read the source, so this page prints it as a count over a count.
    """
    done = job.get("partitions")
    total = job.get("partitions_total")
    if done is None:
        return "—"
    if isinstance(total, int) and total > 0:
        return f"{done:,} / {total:,}"
    return f"{done:,}"


def jobs_page(jobs: list[dict[str, Any]], state_dir: str) -> str:
    rows = "".join(
        f"<tr><td class=\"mono\">{_e(job.get('job_id'))}</td><td>{_e(job.get('state'))}</td>"
        f"<td>{_e(job.get('kind'))}</td><td class=\"mono\">{_e(job.get('source'))}</td>"
        f"<td class=\"num\">{_e(_partition_cell(job))}</td>"
        f"<td class=\"num\">{_e(job.get('rows') if job.get('rows') is not None else '—')}</td>"
        f"<td>{_e(job.get('error') or '')}</td></tr>"
        for job in jobs
    ) or '<tr><td colspan="7" class="muted">the queue is empty</td></tr>'
    body = f"""
<h2>Jobs</h2>
<div class="panel">
<table>
<tr><th>job</th><th>state</th><th>kind</th><th>source</th><th class="num">partitions</th><th class="num">rows</th><th>error</th></tr>
{rows}
</table>
<div class="note">State directory: <span class="mono">{_e(state_dir)}</span>. A job is queued
before any work starts, and a cancelled or interrupted job never reads as complete. The partition
column reads <span class="mono">written / total</span>; the total is exact, because the export counts
the partitions it will write after reading the source — ticks do not state one, so they show a single
number.</div>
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


# -- §10.2 areas that have a source in this release --------------------------------


def connections_page(report: dict[str, Any]) -> str:
    """What the pipe answers — and what this page cannot see (OB-01, terminal half)."""
    addon = report.get("addon") or {}
    status = report.get("status") or "UNKNOWN"
    rows = [
        ("pipe", report.get("pipe")),
        ("status", status),
        ("reason", report.get("reason")),
    ]
    if addon:
        rows += [
            ("add-on", f"{addon.get('product')} {addon.get('version')}"),
            ("NT8", addon.get("nt_version") or "not reported"),
            ("protocol", addon.get("protocol")),
            ("capabilities", ", ".join(addon.get("features") or []) or "not reported (older add-on)"),
        ]
        if addon.get("unknown_features"):
            rows.append(("newer than this agent", ", ".join(addon["unknown_features"])))
    agent = report.get("agent") or {}
    rows.append(("agent", f"{agent.get('version')} (protocol {agent.get('protocol')})"))
    body_rows = "".join(
        f'<tr><th>{_e(name)}</th><td class="{_status_class(value) if name == "status" else "mono"}">{_e(value)}</td></tr>'
        for name, value in rows
    )
    body = f"""
<h2>Connections</h2>
<div class="panel">
<table>{body_rows}</table>
<div class="note">This is what the add-on reports about itself when asked — a greeting, not a
promise. If it is <code>NOT_CONNECTED</code>, start NinjaTrader with the add-on installed and
reload this page.</div>
<div class="note">Not visible from here, and deliberately not shown as an empty table: the NT8
installations on disk, connected trading accounts, heartbeat history and reconnect events. Those
need a Windows host with the add-on running.</div>
</div>
"""
    return _page("Connections", body, active="Connections")


def integrity_page(rows: list[dict[str, Any]]) -> str:
    """The integrity laboratory as a list: what each dataset's last validation found."""
    table = "".join(
        f"<tr><td><a href=\"/ui/datasets/{_e(row['name'])}\">{_e(row['name'])}</a></td>"
        f"<td class=\"{_status_class(row.get('status'))}\">{_e(row.get('status') or 'not validated')}</td>"
        f"<td class=\"num\">{_e(row.get('cells_total') if row.get('cells_total') is not None else '—')}</td>"
        f"<td class=\"num\">{_e(row.get('cells_fail') if row.get('cells_fail') is not None else '—')}</td>"
        f"<td class=\"num\">{_e(row.get('findings_total') if row.get('findings_total') is not None else '—')}</td>"
        f"<td class=\"mono\">{_e(row.get('top_codes') or '—')}</td></tr>"
        for row in rows
    ) or '<tr><td colspan="6" class="muted">no dataset in this root</td></tr>'
    body = f"""
<h2>Data integrity</h2>
<div class="panel">
<table>
<tr><th>dataset</th><th>verdict</th><th class="num">cells</th><th class="num">failing</th>
    <th class="num">findings</th><th>most frequent codes</th></tr>
{table}
</table>
<div class="note">A dataset that was never validated says <code>not validated</code>. This page
reads the reports that exist; it does not run a validation on every request, because that would
turn a page view into a full pass over the data.</div>
</div>
"""
    return _page("Integrity", body, active="Integrity")


def executions_page(
    *,
    name: str,
    counts: dict[str, Any],
    trees: dict[str, dict[str, Any]],
    error: str | None = None,
) -> str:
    """Trades and executions as they were written: native and derived kept apart."""
    if error:
        body = f'<h2>{_e(name)} — trades & executions</h2><div class="panel">{_e(error)}</div>'
        return _page(name, body, active="Historical data")

    count_rows = "".join(
        f'<tr><th>{_e(key)}</th><td class="num">{_e(value)}</td></tr>'
        for key, value in counts.items()
    ) or '<tr><td class="muted">the manifest records no counts for this dataset</td></tr>'
    tree_blocks = ""
    for label, tree in trees.items():
        files = tree.get("files") or []
        listing = "".join(
            f'<tr><td class="mono">{_e(item.get("name"))}</td>'
            f'<td class="num">{_e(item.get("bytes"))}</td></tr>'
            for item in files[:40]
        ) or '<tr><td colspan="2" class="muted">no file in this tree</td></tr>'
        more = (
            f'<div class="note">{len(files) - 40} more files not listed.</div>'
            if len(files) > 40
            else ""
        )
        tree_blocks += f"""
<h2>{_e(label)}</h2>
<div class="panel">
<table>
<tr><th>file</th><th class="num">bytes</th></tr>
{listing}
</table>
{more}
<div class="note">{_e(tree.get("note") or "")}</div>
</div>
"""
    body = f"""
<h2>{_e(name)} — trades &amp; executions</h2>
<div class="panel">
<table>{count_rows}</table>
<div class="note">The counts above are what the manifest records for this dataset — bars, fills or
snapshots, depending on what it holds. Where it holds fills, native ones are what the broker
reported and derived round-trips were computed from them; the two trees are never merged, so a
consumer can ignore <code>trades/</code> entirely.</div>
</div>
{tree_blocks}
"""
    return _page(name, body, active="Historical data")


def quotes_page(
    *,
    instrument: str = "",
    contract: str = "",
    max_age: float = 60.0,
    quote: dict[str, Any] | None = None,
    verdict: dict[str, Any] | None = None,
    error: str | None = None,
) -> str:
    """A snapshot on demand: one price, its age, and a verdict."""
    result = ""
    if error:
        result = f'<div class="panel"><span class="bad">{_e(error)}</span></div>'
    elif quote and verdict:
        verdict_class = _status_class({"FRESH": "PASS", "STALE": "FAIL"}.get(str(verdict.get("status")), "UNKNOWN"))
        result = f"""
<div class="panel">
<table>
<tr><th>instrument</th><td class="mono">{_e(quote.get('instrument'))} {_e(quote.get('contract'))}</td></tr>
<tr><th>last</th><td class="mono">{_e(quote.get('last'))}</td></tr>
<tr><th>price age</th><td class="num">{float(verdict.get('age_seconds') or 0):.1f} s</td></tr>
<tr><th>bid / ask</th><td class="mono">{_e(quote.get('bid') or 'not reported')} / {_e(quote.get('ask') or 'not reported')}</td></tr>
<tr><th>verdict</th><td class="{verdict_class}">{_e(verdict.get('status'))}</td></tr>
<tr><th>reason</th><td>{_e(verdict.get('reason'))}</td></tr>
</table>
<div class="note">A snapshot, not a stream: reload to ask again. `FRESH` means the price was
usable when it was taken, not that it is current now.</div>
</div>
"""
    body = f"""
<h2>Quotes</h2>
<div class="panel">
<form method="get" action="/ui/quotes">
  <table>
  <tr><th>instrument</th><td><input name="instrument" value="{_e(instrument)}" placeholder="ES"></td></tr>
  <tr><th>contract</th><td><input name="contract" value="{_e(contract)}" placeholder="ES 12-26"></td></tr>
  <tr><th>max age (s)</th><td><input name="max_age" value="{_e(max_age)}"></td></tr>
  <tr><th></th><td><button type="submit">ask the add-on</button></td></tr>
  </table>
</form>
<div class="note">Answers only while the add-on is running. Without one the page says so instead
of showing a stale number.</div>
</div>
{result}
"""
    return _page("Quotes", body, active="Quotes")


def rolls_page(*, name: str, plan: dict[str, Any] | None, error: str | None = None) -> str:
    """Contracts and rollover: which contract is active when, and why."""
    if error:
        body = f'<h2>{_e(name)} — contracts &amp; rollover</h2><div class="panel">{_e(error)}</div>'
        return _page(name, body, active="Historical data")
    plan = plan or {}
    contracts = plan.get("contracts") or []
    contract_rows = "".join(
        f'<tr><td class="mono">{_e(item.get("contract"))}</td><td class="num">{_e(item.get("bars"))}</td>'
        f'<td class="num">{_e(item.get("sessions"))}</td>'
        f'<td class="mono">{_e(item.get("first_day"))}</td><td class="mono">{_e(item.get("last_day"))}</td>'
        f'<td class="num">{_e(item.get("volume"))}</td></tr>'
        for item in contracts
    ) or '<tr><td colspan="6" class="muted">no contract in this dataset</td></tr>'
    rolls = plan.get("rolls") or []
    roll_rows = "".join(
        f'<tr><td class="mono">{_e(item.get("day"))}</td><td class="mono">{_e(item.get("from"))}</td>'
        f'<td class="mono">{_e(item.get("to"))}</td></tr>'
        for item in rolls[:200]
    ) or '<tr><td colspan="3" class="muted">no roll decided in this window</td></tr>'
    body = f"""
<h2>{_e(name)} — contracts &amp; rollover</h2>
<div class="panel">
<table>
<tr><th>contract</th><th class="num">bars</th><th class="num">sessions</th><th>first day</th>
    <th>last day</th><th class="num">volume</th></tr>
{contract_rows}
</table>
<div class="note">Rule: <code>{_e(plan.get("rule") or "volume")}</code> · zone
<code>{_e(plan.get("zone") or "—")}</code>. Same two rule functions as the derivation, so the plan
and a continuous series cannot disagree.</div>
</div>
<h2>Roll decisions</h2>
<div class="panel">
<table>
<tr><th>day</th><th>from</th><th>to</th></tr>
{roll_rows}
</table>
<div class="note">{_e(plan.get("note") or "A plan, not a series: nothing was written.")}</div>
</div>
"""
    return _page(name, body, active="Historical data")


def diagnostics_page(
    *,
    lines: list[str],
    root: str,
    version: str,
    resources: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    log: dict[str, Any] | None = None,
) -> str:
    rows = "".join(f'<tr><td class="mono">{_e(line)}</td></tr>' for line in lines)

    resource_block = ""
    if resources is not None:
        process = resources.get("process") or {}
        disk = resources.get("disk") or {}
        exports = resources.get("exports") or {}
        if process.get("available"):
            process_rows = [
                ("resident now", _bytes(process.get("rss_bytes"))),
                ("resident peak", _bytes(process.get("peak_rss_bytes"))),
                ("cpu user / system", f"{_num(process.get('cpu_user_seconds'))} s / {_num(process.get('cpu_system_seconds'))} s"),
                ("threads", _num(process.get("threads"))),
                ("open files", _num(process.get("open_files"))),
            ]
            process_html = "".join(
                f'<tr><th>{_e(name)}</th><td class="num">{_e(value)}</td></tr>'
                for name, value in process_rows
            )
        else:
            process_html = (
                f'<tr><th>process</th><td class="muted">not measurable here: '
                f"{_e(process.get('reason') or 'no source')}</td></tr>"
            )
        disk_rows = "".join(
            f'<tr><td class="mono">{_e(entry.get("path"))}</td>'
            f'<td class="num">{_e(_bytes(entry.get("bytes")))}</td>'
            f'<td class="num">{_e(entry.get("files"))}</td>'
            f'<td>{"at least" if entry.get("truncated") else "complete"}</td></tr>'
            for entry in disk.get("paths") or []
        ) or '<tr><td colspan="4" class="muted">no path was measured</td></tr>'
        export_rows = "".join(
            f'<tr><td class="mono">{_e(entry.get("name"))}</td>'
            f'<td class="num">{_e(_num(entry.get("rows")))}</td>'
            f'<td class="num">{_e(entry.get("files"))}</td>'
            f'<td>{_e(entry.get("kind") or "—")}</td>'
            f'<td class="{_status_class(entry.get("quality_status"))}">'
            f'{_e(entry.get("quality_status") or "not validated")}</td></tr>'
            for entry in exports.get("datasets") or []
        ) or '<tr><td colspan="5" class="muted">no dataset with a manifest in this root</td></tr>'
        resource_block = f"""
<h2>Resources</h2>
<div class="panel">
<table>{process_html}</table>
<div class="note">Measured by the operating system ({_e(process.get("mechanism") or "no mechanism")}),
not estimated. A value without a source stays <code>—</code> and the reason is named.</div>
</div>
<div class="panel">
<table>
<tr><th>path</th><th class="num">bytes</th><th class="num">files</th><th>walk</th></tr>
{disk_rows}
</table>
<div class="note">A walk stops at {_e(disk.get("limits", {}).get("max_files"))} files or
{_e(disk.get("limits", {}).get("deadline_seconds"))} s; a truncated row says <em>at least</em>,
because a page that blocks on a full disk scan is not a page.</div>
</div>
<div class="panel">
<table>
<tr><th>dataset</th><th class="num">rows</th><th class="num">files</th><th>kind</th><th>quality</th></tr>
{export_rows}</table>
<div class="note">Counts come from the manifests: {_e(exports.get("rows_total"))} row(s) recorded in
this root. No price is read for this table.</div>
</div>"""

    config_block = ""
    if config is not None:
        config_rows = "".join(
            f'<tr><th>{_e(key)}</th><td class="mono">{_e(item.get("value") if item.get("value") is not None else "—")}</td>'
            f'<td>{_e(item.get("source"))}</td></tr>'
            for key, item in sorted((config.get("values") or {}).items())
        )
        problems = config.get("problems") or []
        problem_html = (
            "".join(f'<li class="bad">{_e(problem)}</li>' for problem in problems)
            if problems
            else '<li class="ok">no problems: every declared key is understood and in range</li>'
        )
        config_block = f"""
<h2>Configuration</h2>
<div class="panel">
<table>
<tr><th>key</th><th>effective value</th><th>source</th></tr>
{config_rows}
</table>
<div class="note">File: <span class="mono">{_e(config.get("path"))}</span>
({"found" if config.get("exists") else "not present, defaults apply"}). Precedence: argument, then
environment, then file, then default.</div>
<ul class="problems">{problem_html}</ul>
</div>"""

    log_block = ""
    if log is not None:
        log_rows = "".join(
            f'<tr><td class="mono">{_e(str(record.get("ts") or "")[:23].replace("T", " "))}</td>'
            f'<td class="{_level_class(record.get("level"))}">{_e(record.get("level"))}</td>'
            f'<td class="mono">{_e(record.get("event"))}</td>'
            f'<td>{_e(record.get("message"))}</td></tr>'
            for record in log.get("events") or []
        ) or '<tr><td colspan="4" class="muted">no event logged yet in this state directory</td></tr>'
        log_block = f"""
<h2>Recent events</h2>
<div class="panel">
<table>
<tr><th>when (UTC)</th><th>level</th><th>event</th><th>message</th></tr>
{log_rows}
</table>
<div class="note">Newest {_e(log.get("count"))} of {_e(log.get("scanned_lines"))} line(s) read from
<span class="mono">{_e(log.get("directory"))}</span>; token and paths are redacted before the line is
written. <a href="/ui/logs">All events and filters</a>.</div>
</div>"""

    body = f"""
<h2>Diagnostics</h2>
<div class="panel">
<table>{rows}</table>
<div class="note">Dataset root: <span class="mono">{_e(root)}</span> · qril-connect {_e(version)}.
The same lines are what <code>qrconnect doctor</code> prints and what a support bundle carries
(metadata only, no data rows).</div>
</div>
{resource_block}
{config_block}
{log_block}
"""
    return _page("Diagnostics", body, active="Diagnostics")


def logs_page(
    report: dict[str, Any],
    *,
    level: str | None = None,
) -> str:
    """Every event, filterable by severity through links — no script, no form."""
    filters = [("all", None), *[(name, name) for name in ("debug", "info", "warning", "error")]]
    # Built without a backslash inside an f-string: this package supports Python 3.10, where a
    # backslash in the expression part is a syntax error, not a style question.
    links: list[str] = []
    for label, name in filters:
        href = "/ui/logs" if name is None else f"/ui/logs?level={name}"
        css = ' class="active"' if (level or None) == name else ""
        links.append(f'<a href="{href}"{css}>{_e(label)}</a>')
    filter_html = " · ".join(links)
    rows = "".join(
        f'<tr><td class="mono">{_e(str(record.get("ts") or "")[:23].replace("T", " "))}</td>'
        f'<td class="{_level_class(record.get("level"))}">{_e(record.get("level"))}</td>'
        f'<td class="mono">{_e(record.get("event"))}</td>'
        f'<td>{_e(record.get("message"))}'
        + "".join(
            f'<div class="muted mono">{_e(name)}={_e(value)}</div>'
            for name, value in sorted((record.get("fields") or {}).items())
        )
        + "</td></tr>"
        for record in report.get("events") or []
    ) or '<tr><td colspan="4" class="muted">no event in this state directory yet</td></tr>'
    damaged = (
        f'<div class="note warn">{_e(report.get("malformed_lines"))} damaged line(s) skipped — '
        "a write was cut off mid-line; the rest of the log is intact.</div>"
        if report.get("malformed_lines")
        else ""
    )
    more = (
        '<div class="note">Only the newest entries are shown; ask with a higher '
        "<code>--tail</code> on the command line for more.</div>"
        if report.get("truncated")
        else ""
    )
    body = f"""
<h2>Event log</h2>
<div class="panel">
<div class="note">level: {filter_html}</div>
<table>
<tr><th>when (UTC)</th><th>level</th><th>event</th><th>message</th></tr>
{rows}
</table>
<div class="note"><span class="mono">{_e(report.get("directory"))}</span> ·
{_e(len(report.get("files") or []))} file(s) ·
{_e(report.get("count"))} entr(y/ies) · level floor {_e(level or "debug")}</div>
{damaged}
{more}
<div class="note">Redaction happens when the line is written, not when it is read: the API token,
the home directory and the configured roots never reach the file. Fields whose name sounds like a
secret are dropped without looking at their value. No price and no dataset row is ever logged.</div>
</div>
"""
    return _page("Event log", body, active="Diagnostics")


def settings_page(facts: list[tuple[str, str]], version: str) -> str:
    rows = "".join(
        f'<tr><th>{_e(name)}</th><td class="mono">{_e(value)}</td></tr>' for name, value in facts
    )
    body = f"""
<h2>Settings</h2>
<div class="panel">
<table>{rows}</table>
<div class="note">Read-only. This build changes nothing from a page — a click that rewrites
configuration is a write path, and there is no authenticated write path in this release. Paths come
from the command line and the environment; the add-on's own switch is
<code>C:\\qril\\connect.json</code>.</div>
</div>
"""
    return _page("Settings", body, active="Settings")


def api_page(
    endpoints: list[tuple[str, str]],
    version: str,
    writes: list[tuple[str, str]] | None = None,
) -> str:
    rows = "".join(
        f'<tr><td class="mono">{_e(path)}</td><td>{_e(text)}</td></tr>' for path, text in endpoints
    )
    write_rows = "".join(
        f'<tr><td class="mono">{_e(path)}</td><td>{_e(text)}</td></tr>'
        for path, text in (writes or [])
    )
    write_block = (
        f"""
<div class="panel">
<h3>Write paths</h3>
<table>
<tr><th>path</th><th>what it does</th></tr>
{write_rows}
</table>
<div class="note">A write needs the bearer token in the <code>Authorization</code> header — the
browser cookie is refused here on purpose, so a page that happens to be open cannot queue work on
this machine. Creating a job is the only write this API has: nothing here can place, change or
cancel an order.</div>
</div>"""
        if write_rows
        else ""
    )
    body = f"""
<h2>API &amp; developer</h2>
<div class="panel">
<table>
<tr><th>path</th><th>what it answers</th></tr>
{rows}
</table>
<div class="note">Every path needs the bearer token, including <code>/v1/health</code>, and the
server binds to loopback only. The full schema is at <a href="/openapi.json">/openapi.json</a>;
this page is a map, not a second contract.</div>
<div class="note">qril-connect {_e(version)}. The Python SDK is the reference implementation: the
CLI and the API are built from the same functions, so a number here is a number the API can
prove.</div>
</div>{write_block}
"""
    return _page("API & developer", body, active="API & developer")


def orders_page(version: str, policy: dict[str, Any] | None = None) -> str:
    """Orders & risk: the policy that would decide, and the reason nothing can be sent yet.

    The page shows *state*, never a disabled button: the guard's verdict plus its limits. It
    reads the policy file; it cannot write it — arming the order path is `qrconnect guard write`
    and a deliberate act, not a click in a read-only control centre.
    """
    if policy is None:
        try:
            values, problems, consulted = policy_module.read(None)
            present = pathlib.Path(consulted).exists()
        except policy_module.PolicyError as exc:
            values, problems, consulted, present = {}, [str(exc)], str(policy_module.default_policy_path()), True
        policy = {"values": values, "problems": problems, "path": consulted, "exists": present}

    values = policy["values"]
    problems = policy["problems"]
    verdict = policy_module.verdict(values, problems)

    def shown(value: Any) -> str:
        if isinstance(value, list):
            return ", ".join(str(item) for item in value) if value else "—"
        if isinstance(value, bool):
            return "true" if value else "false"
        return "—" if value is None else str(value)

    rows = "".join(
        f'<tr><th>{_e(key)}</th><td class="mono">{_e(shown(values[key]))}</td></tr>'
        for key in policy_module.KEYS
        if key in values
    )
    path_note = "" if policy["exists"] else " (not present)"
    path_line = f'<tr><th>policy file</th><td class="mono">{_e(policy["path"])}{path_note}</td></tr>'
    problems_html = (
        "<ul>" + "".join(f"<li>{_e(problem)}</li>" for problem in problems) + "</ul>"
        if problems
        else '<div class="note">No problems: the file is understood and every value is in range.</div>'
    )

    body = f"""
<h2>Orders &amp; risk</h2>
<div class="panel">
<p><strong>{_e(verdict)}</strong></p>
<table>
{path_line}
{rows}
</table>
{problems_html}
<div class="note">Order routing is not in this release. The gate exists in the code and is
fail-closed and SIM-only, and no released build exposes an order endpoint — master plan §17.3
requires a passed SIM order matrix and a separate security review before one may be written to.
Until then this area shows state instead of a disabled button, because a disabled button is an
invitation to ask why. This page reads the policy; it never writes it.</div>
<div class="note">qril-connect {_e(version)}.</div>
</div>
"""
    return _page("Orders & risk", body, active="Orders & risk")


def qril_page(status: dict[str, Any]) -> str:
    paired = bool(status.get("paired"))
    rows = "".join(
        f'<tr><th>{_e(key)}</th><td class="mono">{_e(value)}</td></tr>'
        for key, value in status.items()
        if key not in {"paired", "token"}
    )
    state = '<span class="ok">paired</span>' if paired else '<span class="muted">not paired</span>'
    body = f"""
<h2>QRIL integration</h2>
<div class="panel">
<table>
<tr><th>membership</th><td>{state}</td></tr>
{rows}
</table>
<div class="note">Optional and off by default. The pairing record is scoped and expiring, and
<code>qrconnect pair revoke</code> deletes it offline; no request is ever made from here, and no
token is shown — only its fingerprint. Staging a dataset for the DataVault writes files and sends
nothing.</div>
</div>
"""
    return _page("QRIL", body, active="QRIL")


__all__ = [
    "NAV",
    "api_page",
    "connections_page",
    "dataset_detail",
    "dataset_list",
    "diagnostics_page",
    "executions_page",
    "integrity_page",
    "jobs_page",
    "limits_page",
    "logs_page",
    "orders_page",
    "overview",
    "qril_page",
    "quotes_page",
    "rolls_page",
    "settings_page",
]

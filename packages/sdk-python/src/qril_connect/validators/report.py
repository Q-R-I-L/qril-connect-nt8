"""The HTML quality report: one file, no network, no script, everything escaped.

Two properties matter more than looks:

1. **Every value is escaped.** A report is built from third-party data: contract names, provider
   strings and finding details all originate outside this tool. A `<` in a contract name must be text
   in a browser, not markup — an unescaped report is a stored-XSS waiting for the first person who
   opens it. This module has no `innerHTML` equivalent and builds no HTML from raw values.
2. **It is self-contained.** No external stylesheet, no font, no image, no `http(s)://` reference and
   no `<script>`. A quality report about "your data stays local" that phones a CDN is a contradiction.

The rule appendix comes from the registry (`rules.py`), so a reader learns what a code means without
hunting through source.
"""

from __future__ import annotations

import html
from typing import Any

from ..model import FAIL, PASS, UNKNOWN
from .rules import RULES

STATUS_COLOUR = {PASS: "#16a34a", FAIL: "#dc2626", UNKNOWN: "#d97706"}
DEFAULT_COLOUR = "#475569"
MAX_CELLS = 5000
MAX_FINDINGS = 1000

STYLE = """
body{font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#0b1120;color:#e2e8f0;margin:0;padding:32px}
main{max-width:1100px;margin:0 auto}
h1{font-size:20px;margin:0 0 6px;font-weight:650}
h2{font-size:15px;margin:28px 0 8px;font-weight:650;letter-spacing:.01em}
.muted{color:#94a3b8}
.badge{display:inline-block;padding:4px 10px;border-radius:6px;color:#fff;font-weight:650;letter-spacing:.02em}
table{border-collapse:collapse;width:100%;margin:8px 0 0;font-size:13px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #1e293b;vertical-align:top}
th{color:#94a3b8;font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.05em}
code{color:#93c5fd;font-size:12px;word-break:break-all}
.sev-error{color:#fca5a5}.sev-warn{color:#fcd34d}.sev-info{color:#93c5fd}
footer{margin-top:32px;padding-top:12px;border-top:1px solid #1e293b;font-size:12px}
"""


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _colour(status: str) -> str:
    return STATUS_COLOUR.get(status, DEFAULT_COLOUR)


def _cell_rows(cells: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for cell in cells[:MAX_CELLS]:
        status = str(cell.get("status", ""))
        out.append(
            "<tr>"
            f"<td>{_esc(cell.get('instrument'))}</td>"
            f"<td>{_esc(cell.get('contract'))}</td>"
            f"<td>{_esc(cell.get('day'))}</td>"
            f"<td>{_esc(cell.get('expected'))}</td>"
            f"<td>{_esc(cell.get('rows'))}</td>"
            f"<td style=\"color:{_colour(status)};font-weight:650\">{_esc(status)}</td>"
            f"<td class=\"muted\">{_esc(cell.get('reason'))}</td>"
            "</tr>"
        )
    if len(cells) > MAX_CELLS:
        out.append(
            f"<tr><td colspan=\"7\" class=\"muted\">… {_esc(len(cells) - MAX_CELLS)} further cells are in "
            "quality_report.json</td></tr>"
        )
    return "\n".join(out)


def _finding_rows(findings: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for finding in findings[:MAX_FINDINGS]:
        severity = str(finding.get("severity", ""))
        out.append(
            "<tr>"
            f"<td><code>{_esc(finding.get('code'))}</code></td>"
            f"<td class=\"sev-{_esc(severity)}\">{_esc(severity)}</td>"
            f"<td>{_esc(finding.get('contract'))}</td>"
            f"<td>{_esc(finding.get('day'))}</td>"
            f"<td>{_esc(finding.get('detail'))}</td>"
            f"<td><code>{_esc(finding.get('evidence'))}</code></td>"
            "</tr>"
        )
    if len(findings) > MAX_FINDINGS:
        out.append(
            f"<tr><td colspan=\"6\" class=\"muted\">… {_esc(len(findings) - MAX_FINDINGS)} further findings "
            "are in quality_report.json</td></tr>"
        )
    return "\n".join(out)


def _rule_appendix(findings: list[dict[str, Any]]) -> str:
    seen: list[str] = []
    for finding in findings:
        code = str(finding.get("code", ""))
        if code in RULES and code not in seen:
            seen.append(code)
    if not seen:
        return '<p class="muted">No rule fired, so there is nothing to explain.</p>'
    rows = "\n".join(
        "<tr>"
        f"<td><code>{_esc(code)}</code></td>"
        f"<td>{_esc(RULES[code].severity)}</td>"
        f"<td>{_esc(RULES[code].title)}</td>"
        f"<td>{_esc(RULES[code].description)}</td>"
        "</tr>"
        for code in seen
    )
    return (
        "<table><thead><tr><th>Code</th><th>Severity</th><th>Rule</th><th>What it means</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )


def render_html(report: dict[str, Any]) -> str:
    """Render a `quality_report` as one self-contained, fully escaped HTML page."""
    summary = report["summary"]
    status = str(summary["status"])
    cells = report.get("cells") or []
    findings = report.get("findings") or []
    calendar = report.get("calendar") or {}

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>QRIL Connect quality report — {_esc(report.get('dataset_id'))}</title>
<style>{STYLE}</style>
</head><body><main>
<h1>QRIL Connect — data quality report</h1>
<div class="muted">dataset {_esc(report.get('dataset_id'))} · ruleset {_esc(report.get('ruleset_version'))}
 · generated {_esc(report.get('generated_at'))} · calendar {_esc(calendar.get('name') or '— (completeness unknown)')}</div>
<p style="margin:14px 0 0"><span class="badge" style="background:{_colour(status)}">{_esc(status)}</span>
<span class="muted"> {_esc(summary.get('cells_pass'))} pass · {_esc(summary.get('cells_fail'))} fail ·
{_esc(summary.get('cells_unknown'))} unknown · {_esc(summary.get('findings_total'))} findings</span></p>
<h2>Findings</h2>
<table><thead><tr><th>Code</th><th>Severity</th><th>Contract</th><th>Day</th><th>Detail</th><th>Evidence</th></tr></thead>
<tbody>{_finding_rows(findings) or '<tr><td colspan="6" class="muted">none</td></tr>'}</tbody></table>
<h2>Coverage</h2>
<table><thead><tr><th>Instrument</th><th>Contract</th><th>Day</th><th>Expected</th><th>Rows</th><th>Status</th><th>Reason</th></tr></thead>
<tbody>{_cell_rows(cells)}</tbody></table>
<h2>Rules</h2>
{_rule_appendix(findings)}
<footer class="muted">Generated by QRIL Connect. This file contains no script, no external asset and no
network reference; it can be opened offline and archived as evidence. Verdicts are reproducible with
<code>qrconnect validate</code> against the same dataset and ruleset {_esc(report.get('ruleset_version'))}.</footer>
</main></body></html>
"""

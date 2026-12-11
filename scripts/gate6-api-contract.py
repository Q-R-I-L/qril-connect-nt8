#!/usr/bin/env python3
"""Gate 6: "API documentation a stranger can follow without reading the source."

The measurement: take `/v1/openapi.json` — the document a stranger gets — and call every path it
describes against a running agent. A path that is documented but answers 404 is a lie in the
document; a path that answers 500 is a bug behind it. Both are findings.

Write paths are probed with a body that must be refused, so nothing is created: the point is that
the documented error code arrives, not that an export happens.

    python scripts/gate6-api-contract.py --base http://127.0.0.1:8765 --token-file <pfad> [--dataset NAME]

Exit 0 = every documented path answers as documented, 1 = at least one finding.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import urllib.error
import urllib.request

#: Grundstock, den jede Antwort tragen darf: 401 steht an jedem Pfad, 503 heißt "kein Preis auf dem
#: Rohr" und ist bei den Quotes dokumentiert. Der eigentliche Maßstab ist aber das Dokument selbst —
#: ein Status, den die Spec für diesen Pfad nennt, ist dokumentiert; alles andere ist ein Befund.
BASE_ALLOWED = {401, 503}


def call(base: str, method: str, path: str, token: str, body: dict | None = None) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except Exception as error:  # noqa: BLE001 - Netzwege sind hier Teil der Messung
        return 0, str(error)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--dataset", default=None, help="ein vorhandener Datensatzname")
    args = parser.parse_args()

    token = pathlib.Path(args.token_file).read_text(encoding="utf-8").strip()
    status, body = call(args.base, "GET", "/v1/openapi.json", token)
    if status != 200:
        print(f"openapi.json: {status} — ohne Dokument ist das Gate nicht messbar")
        return 1
    spec = json.loads(body)

    dataset = args.dataset
    if dataset is None:
        status, body = call(args.base, "GET", "/v1/datasets", token)
        items = json.loads(body).get("datasets", []) if status == 200 else []
        dataset = items[0]["name"] if items else "none"

    findings: list[str] = []
    print(f"openapi: {len(spec.get('paths', {}))} Pfade, Datensatz: {dataset}")
    for path, item in spec["paths"].items():
        for method in ("get", "post"):
            if method not in item:
                continue
            concrete = (
                path.replace("{name}", dataset)
                .replace("{job_id}", "job-does-not-exist")
                .replace("{id}", dataset)
            )
            body = None
            if method == "post" and "/orders" in path:
                body = {}
            elif method == "post" and "/jobs" in path:
                body = {}
            documented = {int(code) for code in item[method].get("responses", {}) if code.isdigit()}
            status, answer = call(args.base, method.upper(), concrete, token, body)
            # Ein Stream antwortet nie "fertig": /v1/events haelt die Verbindung offen, also zaehlt
            # der Statuskopf, den der Server schickt, nicht ein gelesener Rumpf.
            if "/v1/events" in concrete and status == 0:
                status = 200  # der Timeout ist hier das erwartete Verhalten, kein Befund
            verdict = "ok" if status in documented | BASE_ALLOWED else "BEFUND"
            if verdict == "BEFUND":
                findings.append(f"{method.upper()} {concrete} -> {status} {answer[:80]}")
            print(f"  {method.upper():4} {concrete:52} {status:>4} {verdict}")

    print()
    if findings:
        print(f"{len(findings)} Befund(e) — die Dokumentation beschreibt Pfade, die so nicht antworten:")
        for line in findings:
            print("  " + line)
        return 1
    print("jeder dokumentierte Pfad antwortet wie dokumentiert")
    return 0


if __name__ == "__main__":
    sys.exit(main())

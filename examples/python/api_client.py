#!/usr/bin/env python3
"""Talk to the local API from Python, without the SDK's own client.

    qrconnect serve demo --port 8765        # prints a pairing link and a token path
    python examples/python/api_client.py --token-file ~/.local/state/qril-connect/api-token

What this shows: the token travels in a header (never the query string), paging follows
`next_after` and stops on `has_more: false`, and an error answer is read, not guessed. The same
three rules the TypeScript client enforces are visible here in ten lines of urllib.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import urllib.error
import urllib.request


def get(base: str, path: str, token: str) -> dict:
    request = urllib.request.Request(base + path)
    # The only place the token appears. A `?token=` would end up in a browser history.
    request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        raise SystemExit(f"{error.code} on {path}: {body}") from error
    except urllib.error.URLError as error:
        raise SystemExit(f"cannot reach {base}: {error.reason}") from error


def read_token(path: pathlib.Path | None) -> str:
    if path is None:
        default = pathlib.Path.home() / ".local" / "state" / "qril-connect" / "api-token"
        path = default
    if not path.exists():
        raise SystemExit(f"no token at {path}: start `qrconnect serve` once, or pass --token-file")
    return path.read_text(encoding="utf-8").strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8765", help="loopback address of the API")
    parser.add_argument("--token-file", default=None, help="file with the bearer token")
    parser.add_argument("--dataset", default=None, help="also page the ticks of this dataset")
    args = parser.parse_args()

    token = read_token(pathlib.Path(args.token_file) if args.token_file else None)
    health = get(args.base, "/v1/health", token)
    print(f"server       {health.get('tool')} {health.get('version')}")

    datasets = get(args.base, "/v1/datasets", token).get("datasets", [])
    print(f"datasets     {len(datasets)}")
    for entry in datasets:
        rows = entry.get("exported_rows")
        print(
            f"  {entry.get('name'):<24} {rows if rows is not None else '—':>10} rows  "
            f"quality {entry.get('quality_status') or 'not validated'}"
        )

    if not args.dataset:
        print("\npass --dataset NAME to page ticks")
        return 0

    printed = 0
    after = None
    pages = 0
    while pages < 5:
        query = f"?limit=100{'' if after is None else f'&after={after}'}"
        page = get(args.base, f"/v1/datasets/{args.dataset}/ticks{query}", token)
        pages += 1
        rows = page.get("ticks", [])
        for row in rows[:3]:
            print(f"  tick {row.get('utc_us')}  last={row.get('last')}")
            printed += 1
        if not page.get("has_more"):
            break
        # `next_after` is exclusive: asking with the last stamp of the page returns the next row,
        # not that row again. Paging on `count` repeats rows on a timestamp tie.
        after = page.get("next_after")
        if after is None:
            raise SystemExit("the server said has_more but gave no cursor")
    print(f"pages read   {pages}, ticks shown {printed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

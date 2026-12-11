"""The optional QRIL integration: a pairing record, and a staging directory. No transport.

The master plan makes the QRIL connection **optional, explicit and revocable** (OB-11) and forbids
automatic uploads (§15.2, §17.3). This module implements the half of that which needs no agreement
with a server, and says plainly where the other half is missing:

- **The pairing record.** Endpoint, device id, scopes, token fingerprint, expiry — written to a
  file with mode 600 in the user state directory, never into a dataset. The token itself is stored
  there because a bearer token that cannot be read is not a credential but a souvenir; what the
  status output prints is its fingerprint, never the value.
- **Revocation that does not depend on the network.** `revoke` deletes the record first and only
  then, in a later release, would tell the server. A revocation that fails because the network is
  down is not a revocation.
- **No transport.** There is no endpoint contract yet, so `pair` refuses instead of inventing a
  handshake. A test proves that the commands which should not touch the network do not — by
  replacing the socket layer, not by reading the code.
- **Membership is the gate.** The QRIL connection exists for registered qril.io members: a pairing
  record without an account is not created, an endpoint that is not qril.io (or a subdomain) is
  refused, and `prepare` — the step that turns a dataset into something the DataVault would accept —
  requires an active member pairing. The tool cannot verify a membership offline; it refuses to
  pretend it did, and reports the state as *unverified until the QRIL API answers*.
- **Staging instead of uploading.** `prepare` writes what a DataVault import would need: the
  dataset's identity, its files with checksums, and a manifest excerpt — metadata only unless the
  operator asks for the data. Nothing is sent, and the README it writes says so in the first line.

The scope allowlist is deliberately short: `datasets:read`. Anything that could move money is not a
scope this release knows, so a token issued for it cannot be stored here.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import shutil
from typing import Any

from ..model import SCHEMA_VERSION, TOOL_VERSION, UsageError

PAIRING_FILE = "pairing.json"
STATE_ENV = "QRCONNECT_STATE"
SCOPES = ("datasets:read",)
# One federation target: pairing is a qril.io membership feature, not a generic remote.
ALLOWED_HOST = "qril.io"
MEMBER_ONLY = (
    "the QRIL connection is available to registered qril.io members only; "
    "an account and a token issued by qril.io are required"
)
# A pairing that never expires is a credential nobody rotates. 90 days, renewable by pairing again.
DEFAULT_TTL_DAYS = 90


def state_dir(state: pathlib.Path | None = None) -> pathlib.Path:
    """Where the pairing record lives — the same user state directory as token and queue."""
    if state is not None:
        return pathlib.Path(state)
    override = os.environ.get(STATE_ENV)
    if override:
        return pathlib.Path(override)
    base = os.environ.get("XDG_STATE_HOME")
    root = pathlib.Path(base) if base else pathlib.Path.home() / ".local" / "state"
    return root / "qril-connect"


def pairing_path(state: pathlib.Path | None = None) -> pathlib.Path:
    return state_dir(state) / PAIRING_FILE


def fingerprint(token: str) -> str:
    """What may be printed: enough to tell two tokens apart, not enough to use one."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _check_endpoint(endpoint: str, *, dev: bool = False) -> tuple[str, str]:
    """Return (endpoint, endpoint_kind). Only qril.io, or loopback for development."""
    from urllib.parse import urlparse

    value = endpoint.strip().rstrip("/")
    if not value:
        raise UsageError("an endpoint is required")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host in ("127.0.0.1", "localhost") and dev:
        return value, "local-dev"
    if parsed.scheme != "https":
        # A pairing token over plain HTTP to a remote host is a credential on the wire.
        raise UsageError(
            f"refusing {value!r}: pairing needs https:// (http is accepted only on loopback with --dev)"
        )
    if not (host == ALLOWED_HOST or host.endswith("." + ALLOWED_HOST)):
        raise UsageError(
            f"refusing {value!r}: the QRIL connection talks to {ALLOWED_HOST} only. "
            + MEMBER_ONLY
        )
    return value, "qril.io"


def read_token_file(path: pathlib.Path) -> str:
    """Read a token the operator obtained out of band. Never from argv, where it lands in history."""
    path = pathlib.Path(path)
    if not path.is_file():
        raise UsageError(f"{path}: no such token file")
    token = path.read_text(encoding="utf-8").strip()
    if len(token) < 16:
        raise UsageError(f"{path}: the token is too short to be a credential")
    return token


def adopt(
    *,
    endpoint: str,
    token: str,
    account_id: str,
    scopes: tuple[str, ...] = ("datasets:read",),
    ttl_days: int = DEFAULT_TTL_DAYS,
    dev: bool = False,
    state: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Store an out-of-band token for a registered member. Scoped, expiring, not an upload."""
    account = account_id.strip()
    if len(account) < 3 or any(character.isspace() for character in account):
        raise UsageError("an account id is required: pairing is a qril.io membership feature")
    endpoint, endpoint_kind = _check_endpoint(endpoint, dev=dev)
    unknown = [scope for scope in scopes if scope not in SCOPES]
    if unknown:
        raise UsageError(
            f"scope(s) {', '.join(unknown)} are not known in this release; allowed: {', '.join(SCOPES)}"
        )
    if not token.strip():
        raise UsageError("empty token")
    if ttl_days <= 0:
        raise UsageError("a pairing must expire; use a positive --ttl-days")

    created = _now()
    record = {
        "tool": "qril-connect",
        "tool_version": TOOL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "pairing_format": 1,
        "endpoint": endpoint,
        "endpoint_kind": endpoint_kind,
        "account_id": account,
        "membership": "local-dev" if endpoint_kind == "local-dev" else "unverified",
        "device_id": f"dev-{hashlib.sha256(os.urandom(16)).hexdigest()[:12]}",
        "scopes": sorted(set(scopes)),
        "token": token,
        "token_fingerprint": fingerprint(token),
        "created_at": created.isoformat(),
        "expires_at": (created + dt.timedelta(days=ttl_days)).isoformat(),
        "transport": "not implemented in this release: no request was sent",
    }

    directory = state_dir(state)
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    path = pairing_path(state)
    # Write-then-rename so a crash cannot leave half a credential on disk.
    temporary = path.with_suffix(".json.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")
    temporary.replace(path)
    path.chmod(0o600)
    return status(state=state)


def load(state: pathlib.Path | None = None) -> dict[str, Any] | None:
    path = pairing_path(state)
    if not path.exists():
        return None
    try:
        record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise UsageError(f"{path}: pairing record is not valid JSON; run `qrconnect pair revoke`") from None
    return record


def _expiry_problem(record: dict[str, Any]) -> str | None:
    raw = str(record.get("expires_at") or "")
    try:
        expires = dt.datetime.fromisoformat(raw)
    except ValueError:
        return f"unreadable expiry {raw!r}"
    if expires <= _now():
        return f"expired on {expires.date().isoformat()}"
    return None


def status(*, state: pathlib.Path | None = None) -> dict[str, Any]:
    """What is true right now. Unknown modes are reported, not repaired."""
    path = pairing_path(state)
    record = load(state)
    if record is None:
        return {
            "paired": False,
            "state_dir": str(path.parent),
            "path": str(path),
            "transport": "not implemented in this release",
            "note": "off by default: nothing is sent and no endpoint is configured",
        }
    problem = _expiry_problem(record)
    mode = None
    if path.exists():
        mode = oct(path.stat().st_mode & 0o777)
    return {
        "paired": problem is None,
        "state_dir": str(path.parent),
        "path": str(path),
        "endpoint": record.get("endpoint"),
        "endpoint_kind": record.get("endpoint_kind"),
        "account_id": record.get("account_id"),
        "membership": record.get("membership") or "unverified",
        "device_id": record.get("device_id"),
        "scopes": record.get("scopes"),
        "token_fingerprint": record.get("token_fingerprint"),
        "created_at": record.get("created_at"),
        "expires_at": record.get("expires_at"),
        "file_mode": mode,
        "problem": problem,
        "transport": record.get("transport") or "not implemented in this release",
    }


def revoke(*, state: pathlib.Path | None = None) -> dict[str, Any]:
    """Delete the record. Local first: a revocation that fails offline is not a revocation."""
    path = pairing_path(state)
    existed = path.exists()
    if existed:
        path.unlink()
    result = status(state=state)
    result["revoked"] = existed
    result["server_notified"] = False
    result["note"] = (
        "the local record was removed; this release has no revoke route to call. If a token was "
        "issued, revoke it in the QRIL account as well."
    )
    return result


def require_member(
    *, state: pathlib.Path | None = None, purpose: str = "the QRIL DataVault"
) -> dict[str, Any]:
    """Refuse unless an active, non-development pairing exists. The local membership gate."""
    record = status(state=state)
    if not record.get("paired"):
        problem = record.get("problem")
        raise UsageError(
            f"{MEMBER_ONLY}. For {purpose} nothing can be staged without an active pairing"
            + (f" ({problem})" if problem else "")
            + " — run `qrconnect pair adopt --endpoint https://api.qril.io --account ID "
            "--token-file FILE`."
        )
    if record.get("membership") == "local-dev":
        raise UsageError(
            f"{purpose} requires a member pairing; this record points at a local development "
            "endpoint and cannot be used for it."
        )
    return record


# ── staging for a DataVault import ───────────────────────────────────────────


def _sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


PREPARE_README = """QRIL DataVault staging — nothing has been sent
===============================================

This directory was written by `qrconnect qril-prepare`. It contains metadata about one dataset:
its identity, its files with SHA-256 checksums, and the parts of the manifest a QRIL import needs.

What is here:  prepare.json, README.txt{data_line}
What is not:   credentials, pairing tokens, other datasets, and any network activity.

Uploading is a separate, explicit act in a later release. If this directory is shared by hand, the
recipient can verify every file against prepare.json before reading it.
"""


def prepare(
    dataset: pathlib.Path,
    out: pathlib.Path,
    *,
    include_data: bool = False,
    state: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Stage a dataset for the QRIL DataVault. Members only; metadata unless `include_data`."""
    pairing = require_member(state=state)
    dataset = pathlib.Path(dataset)
    out = pathlib.Path(out)
    manifest_path = dataset / "manifest.json"
    if not manifest_path.exists():
        raise UsageError(f"{dataset}: no manifest.json — only datasets this tool wrote can be prepared")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if out.resolve() == dataset.resolve():
        raise UsageError("refusing to write the staging directory into the dataset")
    if out.exists() and any(out.iterdir()):
        raise UsageError(f"{out} is not empty: staging gets its own directory")

    entries: list[dict[str, Any]] = []
    roots = [dataset / "bars", dataset / "executions", dataset / "trades"]
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            entries.append(
                {
                    "path": str(path.relative_to(dataset)),
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
    if not entries:
        raise UsageError(f"{dataset}: no partition files found (bars/, executions/, trades/)")

    record: dict[str, Any] = {
        "tool": "qril-connect",
        "tool_version": TOOL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "prepare_format": 1,
        "dataset": {
            "dataset_id": manifest.get("dataset_id"),
            "export_status": manifest.get("export_status"),
            "source": manifest.get("source"),
            "timestamp_semantics": manifest.get("timestamp_semantics"),
            "coverage": manifest.get("coverage"),
            "counts": manifest.get("counts"),
            "created_at": manifest.get("created_at"),
            "derived": manifest.get("derived"),
        },
        "manifest_sha256": _sha256(manifest_path),
        "files": entries,
        "quality_report": (dataset / "quality_report.json").exists(),
        "data_included": include_data,
        "intended_for": "QRIL DataVault (import contract not fixed in this release)",
        "account_id": pairing.get("account_id"),
        "membership": pairing.get("membership"),
        "sent": False,
    }

    out.mkdir(parents=True, exist_ok=True)
    (out / "prepare.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    copied: list[str] = []
    if include_data:
        for entry in entries:
            source = dataset / entry["path"]
            target = out / "data" / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if _sha256(target) != entry["sha256"]:
                raise UsageError(f"{entry['path']}: the copy does not match its checksum")
            copied.append(entry["path"])

    (out / "README.txt").write_text(
        PREPARE_README.format(
            data_line=", data/ with the partitions (copied, checksums verified)" if include_data else ""
        ),
        encoding="utf-8",
    )
    return {
        "staging": str(out.resolve()),
        "dataset_id": record["dataset"]["dataset_id"],
        "files": len(entries),
        "bytes": sum(entry["bytes"] for entry in entries),
        "data_included": include_data,
        "copied": copied,
        "sent": False,
    }


def render_status(status_record: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if not status_record.get("paired") and not status_record.get("endpoint"):
        lines.append("pairing   none (off by default: no endpoint, no token, no request)")
        lines.append(f"state     {status_record['state_dir']}")
        lines.append(f"transport {status_record['transport']}")
        return lines
    lines.append(f"endpoint  {status_record['endpoint']}")
    lines.append(f"account   {status_record.get('account_id') or '—'}")
    membership = status_record.get("membership") or "unverified"
    if membership == "local-dev":
        lines.append("member    local development pairing — not usable for the DataVault")
    elif membership == "unverified":
        lines.append("member    unverified until the QRIL API answers (no transport in this release)")
    else:
        lines.append(f"member    {membership}")
    lines.append(f"device    {status_record['device_id']}")
    lines.append(f"scopes    {', '.join(status_record.get('scopes') or [])}")
    lines.append(f"token     sha256:{status_record.get('token_fingerprint')} (value not printed)")
    lines.append(f"expires   {status_record.get('expires_at')}   file {status_record.get('file_mode')}")
    if status_record.get("problem"):
        lines.append(f"status    NOT USABLE — {status_record['problem']}")
    else:
        lines.append("status    paired (local only)")
    lines.append(f"transport {status_record['transport']}")
    return lines


def render_prepare(summary: dict[str, Any]) -> list[str]:
    return [
        f"staging   {summary['staging']}  (nothing sent)",
        f"dataset   {summary['dataset_id']}   {summary['files']} file(s), {summary['bytes'] / 1024:.1f} KiB",
        f"data      {'copied and verified' if summary['data_included'] else 'metadata only'}",
    ]


__all__ = [
    "SCOPES",
    "adopt",
    "fingerprint",
    "load",
    "pairing_path",
    "prepare",
    "read_token_file",
    "render_prepare",
    "render_status",
    "revoke",
    "state_dir",
    "status",
]

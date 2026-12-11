"""The rule registry: every finding code this tool can emit, with its meaning.

Why a registry and not a set of string literals: a code is part of the output contract. A user reads
`TIME_SHIFT_DST` on a report, an agent quotes it in a bug report, and a filter matches it in a
dashboard. A typo that quietly produces a new code breaks all three. `quality.py` therefore goes
through `finding()` below, which refuses a code that is not registered here.

Adding a rule is a **minor** version bump of `RULESET_VERSION`; changing the meaning of an existing
code is a **major** bump, because every report ever produced becomes ambiguous otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..model import ERROR, INFO, RULESET_VERSION, WARN


@dataclass(frozen=True)
class Rule:
    code: str
    severity: str
    title: str
    description: str
    since: str = "1.0.0"


RULES: dict[str, Rule] = {
    "MISSING_DAY": Rule(
        "MISSING_DAY",
        ERROR,
        "Session day absent",
        "The session calendar expects a trading session on that day and the dataset has no rows for "
        "it. A day the calendar does not expect is never reported with this code.",
    ),
    "UNEXPECTED_DAY": Rule(
        "UNEXPECTED_DAY",
        ERROR,
        "Rows on a non-session day",
        "The dataset contains rows for a day the calendar marks as closed. Either the calendar is "
        "wrong or the data belongs to another session; both are worth stopping for.",
    ),
    "SESSION_GAP": Rule(
        "SESSION_GAP",
        ERROR,
        "Gap inside a session",
        "The day's first and last bar leave a hole larger than the timeframe allows. Market-wide "
        "halts are not modelled in ruleset 1.0.0 and appear as gaps as well.",
    ),
    "OUTSIDE_SESSION": Rule(
        "OUTSIDE_SESSION",
        WARN,
        "Row outside the session window",
        "A bar's timestamp falls outside the session the calendar defines for that day. A single "
        "minute of tolerance is applied at both edges.",
    ),
    "TIME_SHIFT_DST": Rule(
        "TIME_SHIFT_DST",
        ERROR,
        "Timestamps shifted by a fixed offset",
        "The first bar of a day sits one whole hour off the expected session start after a daylight "
        "saving change: the source stamped wall-clock times with a fixed UTC offset.",
    ),
    "DUPLICATE_RECORD": Rule(
        "DUPLICATE_RECORD",
        ERROR,
        "Duplicate rows",
        "Bars share `(contract, bar_utc_us)`, or ticks repeat `(contract, price_type, utc_us, price, "
        "volume)` exactly. A repeated timestamp alone is not a duplicate: several trades legitimately "
        "share one microsecond.",
    ),
    "NON_MONOTONIC_TIME": Rule(
        "NON_MONOTONIC_TIME",
        ERROR,
        "Time runs backwards",
        "Timestamps inside one file do not strictly increase. Ordering is part of the format, not a "
        "detail the reader can repair.",
    ),
    "ROW_COUNT_MISMATCH": Rule(
        "ROW_COUNT_MISMATCH",
        ERROR,
        "Manifest does not match the file",
        "The manifest states a row count or checksum that the partition does not reproduce. This is "
        "the defect the manifest exists for.",
    ),
    "OHLC_INCONSISTENT": Rule(
        "OHLC_INCONSISTENT",
        ERROR,
        "Impossible OHLC",
        "`high < max(open, close)`, `low > min(open, close)` or `high < low`. A schema cannot express "
        "this; a validator must.",
    ),
    "INVALID_PRICE": Rule(
        "INVALID_PRICE",
        ERROR,
        "Price not usable",
        "A price that is not a positive number. Not judged as zero, because zero is its own defect "
        "(`ZERO_PRICE`) and deserves its own line in a report.",
    ),
    "ZERO_PRICE": Rule(
        "ZERO_PRICE",
        ERROR,
        "Price is zero",
        "A stored price of 0 is never a market price. It is a placeholder that survived into the data, "
        "and it silently flattens every return computed from it.",
    ),
    "NEGATIVE_VOLUME": Rule(
        "NEGATIVE_VOLUME",
        ERROR,
        "Negative volume",
        "Volume below zero. A corrector may need it, a dataset never should.",
    ),
    "CALENDAR_MISSING": Rule(
        "CALENDAR_MISSING",
        INFO,
        "No session calendar supplied",
        "Completeness cannot be judged, so every coverage cell is UNKNOWN. This is a statement about "
        "what the tool can see, not a defect in the data.",
    ),
    "COVERAGE_UNKNOWN": Rule(
        "COVERAGE_UNKNOWN",
        WARN,
        "Coverage not judged",
        "Days are present but completeness was not judged, because no calendar covers them. Present "
        "is not the same as complete.",
    ),
    "DUPLICATE_TICK": Rule(
        "DUPLICATE_TICK",
        ERROR,
        "Duplicate tick",
        "Two ticks repeat `(contract, price_type, utc_us, price, volume)` exactly. A shared timestamp "
        "alone is not a duplicate: several trades legitimately print in one microsecond.",
    ),
    "DUPLICATE_SEQUENCE": Rule(
        "DUPLICATE_SEQUENCE",
        ERROR,
        "Sequence number repeated",
        "The source's own sequence number appears twice within one session day. Sequence numbering may "
        "restart per session, and a restart is not a duplicate.",
    ),
    "QUOTE_WITH_VOLUME": Rule(
        "QUOTE_WITH_VOLUME",
        WARN,
        "Quote carries volume",
        "A `bid` or `ask` tick has a non-zero volume. A quote has no traded size; the value either "
        "belongs to a trade that was mislabelled or to a provider that reuses the field.",
    ),
    "DUPLICATE_EXECUTION": Rule(
        "DUPLICATE_EXECUTION",
        INFO,
        "Duplicate execution collapsed",
        "The same `(account, execution_id)` arrived twice with identical content, so it was counted "
        "once. Reported as an information, because a sync that re-delivers is normal and silence "
        "about it would hide how much was collapsed.",
    ),
    "DUPLICATE_EXECUTION_CONFLICT": Rule(
        "DUPLICATE_EXECUTION_CONFLICT",
        ERROR,
        "Two different fills under one id",
        "The same `(account, execution_id)` arrived with different price, size or timestamp. One of the "
        "two is wrong and the tool cannot tell which, so the first is kept, the conflict is reported "
        "and the dataset is not `PASS`.",
    ),
    "MISSING_COMMISSION": Rule(
        "MISSING_COMMISSION",
        WARN,
        "Commission not reported",
        "At least one execution of this account carries no commission. Net P&L stays null for the "
        "affected round-trips: an unknown fee is not zero, and a net number built on a guess is worse "
        "than no number.",
    ),
    "INVALID_EXECUTION": Rule(
        "INVALID_EXECUTION",
        ERROR,
        "Execution record unusable",
        "A row that cannot become an execution record: missing account or id, a non-positive size or "
        "price, an unknown side, or a timestamp that is not usable. Counted and reported, never "
        "silently dropped.",
    ),
    "UNCLOSED_TRADE": Rule(
        "UNCLOSED_TRADE",
        INFO,
        "Position still open at the end",
        "The derived round-trip series ends with an open quantity. That is a fact about the requested "
        "window, not a defect: the exit happened before it or has not happened yet.",
    ),
    "RECONCILE_MISSING_FILL": Rule(
        "RECONCILE_MISSING_FILL",
        ERROR,
        "Statement lists a fill the dataset lacks",
        "The broker's own statement names an execution that the dataset does not hold. The dataset is "
        "incomplete for the reconciled period; the importer or the export has lost a fill.",
    ),
    "RECONCILE_UNMATCHED_FILL": Rule(
        "RECONCILE_UNMATCHED_FILL",
        INFO,
        "Dataset fill not on the statement",
        "The dataset holds an execution the statement does not list. Statements are usually exported "
        "for a window, so this is information — until the operator declares the statement complete "
        "for the dataset's period, at which point the same code is emitted as an error.",
    ),
    "RECONCILE_FIELD_DIFF": Rule(
        "RECONCILE_FIELD_DIFF",
        ERROR,
        "Fill fields disagree",
        "The same execution id carries different side, quantity, price or fill time on the two sides. "
        "Both values and the delta are recorded; the tool does not decide which record is right.",
    ),
    "RECONCILE_UNSETTLED": Rule(
        "RECONCILE_UNSETTLED",
        WARN,
        "Net figure cannot be settled",
        "Commission or fill time cannot be compared (one side is silent, or the values differ beyond "
        "the tolerance). The verdict stays `UNKNOWN`: a net number built on a rounded fee is worse "
        "than no number.",
    ),
    "ROLL_MANIFEST_INCONSISTENT": Rule(
        "ROLL_MANIFEST_INCONSISTENT",
        ERROR,
        "Declared roll does not match the files",
        "The continuous manifest names a roll day or contract that the partitions do not show, or "
        "the dataset holds several contracts and declares no roll at all. The manifest is derived "
        "data too; when it disagrees with the bars, the series cannot be trusted.",
    ),
    "ROLL_DOUBLE_COVERED_DAY": Rule(
        "ROLL_DOUBLE_COVERED_DAY",
        ERROR,
        "Two contracts cover one day",
        "One day holds bars of two contracts in a series that claims a single active contract per "
        "day. Any per-day volume or return computed on it counts one day twice.",
    ),
    "ROLL_INTO_THIN_VOLUME": Rule(
        "ROLL_INTO_THIN_VOLUME",
        WARN,
        "Calendar roll into less volume",
        "On a calendar roll the new contract traded less than the old one that day. The rule is "
        "documented as 'N sessions before expiry', so this is not a defect — but the days after the "
        "roll are less liquid than the series implies, and a researcher must know that.",
    ),
    "ROLL_GAP_LARGE": Rule(
        "ROLL_GAP_LARGE",
        WARN,
        "Unadjusted price gap at the roll",
        "The price difference across the seam exceeds the caller's threshold. The series is never "
        "back-adjusted, so the gap is the data, not an artefact; the code exists so a large seam is "
        "named rather than discovered later in a backtest.",
    ),
    "RECONCILE_DUPLICATE_STATEMENT_ROW": Rule(
        "RECONCILE_DUPLICATE_STATEMENT_ROW",
        ERROR,
        "Statement lists one execution twice",
        "Two statement rows share the same key. One of them is not a fill, or the statement is not "
        "de-duplicated; either way it cannot be matched one-to-one.",
    ),
    "SNAPSHOT_ROW_REJECTED": Rule(
        "SNAPSHOT_ROW_REJECTED",
        ERROR,
        "Snapshot row refused",
        "A position or account row lacks a field its schema requires. It is counted and named "
        "instead of written, because a required field has no honest placeholder — and because a "
        "position that quietly vanishes from an export is more dangerous than a refused export.",
        since="1.2.0",
    ),
    "SNAPSHOT_IN_FUTURE": Rule(
        "SNAPSHOT_IN_FUTURE",
        ERROR,
        "Snapshot timestamped in the future",
        "The moment the snapshot claims to describe lies more than five minutes ahead. That is a "
        "wrong zone or a clock skew — either way the timestamp is not the moment it names.",
        since="1.2.0",
    ),
    "SNAPSHOT_DUPLICATE": Rule(
        "SNAPSHOT_DUPLICATE",
        ERROR,
        "Two account snapshots for one moment",
        "Account rows share `(account_id, as_of_utc_us)`. Identical rows are collapsed and counted; "
        "rows that disagree mean one of them is not a snapshot of that moment, and the surviving "
        "one is a choice rather than a fact.",
        since="1.2.0",
    ),
    "POSITION_DUPLICATE_SNAPSHOT": Rule(
        "POSITION_DUPLICATE_SNAPSHOT",
        ERROR,
        "Two position snapshots for one moment",
        "Position rows share `(account_id, contract, as_of_utc_us)`. Collapsing them changes the "
        "position count only if they were identical; if they disagree, the export keeps one and "
        "loses the other, which must be seen rather than resolved silently.",
        since="1.2.0",
    ),
    "POSITION_SIGN_CONFLICT": Rule(
        "POSITION_SIGN_CONFLICT",
        ERROR,
        "Reported direction contradicts the sign",
        "`market_position` says long while the quantity is negative, or the other way round. The "
        "schema keeps both fields on purpose: a disagreement between a sign and a flag is a defect "
        "worth stopping for, not something a reader should resolve by preferring one.",
        since="1.2.0",
    ),
    "POSITION_FLAT_WITH_PRICE": Rule(
        "POSITION_FLAT_WITH_PRICE",
        WARN,
        "Flat position carries a price",
        "A flat position (quantity 0) still reports an average price. The schema wants null there, "
        "so the source is quoting a stale average; any P&L computed from it starts from a price "
        "that is no longer held.",
        since="1.2.0",
    ),
    "ACCOUNT_VALUES_EMPTY": Rule(
        "ACCOUNT_VALUES_EMPTY",
        WARN,
        "No account measure in the snapshot",
        "The row names an account and a moment but carries none of the known measures. Nothing "
        "failed, but there is nothing to judge: the verdict is UNKNOWN rather than PASS.",
        since="1.2.0",
    ),
    "ACCOUNT_MODE_UNKNOWN": Rule(
        "ACCOUNT_MODE_UNKNOWN",
        INFO,
        "Simulation or live not reported",
        "The source does not state whether the account is simulated. The record says null and the "
        "consumer must treat it as live — the safe direction, because a simulation misread as live "
        "only causes caution, while the reverse causes real orders.",
        since="1.2.0",
    ),
}


def describe(code: str) -> Rule:
    """The rule behind a code. Unknown codes are an error, here and everywhere."""
    try:
        return RULES[code]
    except KeyError:  # pragma: no cover - defensive, exercised by the registry test
        raise KeyError(f"unregistered finding code {code!r}") from None


def codes() -> tuple[str, ...]:
    return tuple(sorted(RULES))


def severity_of(code: str) -> str:
    return describe(code).severity


__all__ = ["RULES", "RULESET_VERSION", "Rule", "codes", "describe", "severity_of"]

"""Loads the fixture files and shifts every date so the data is always "current".

The files in fixtures/ are written relative to the instant in anchor.json. Loading
them at a later time moves each timestamp, date and usage month forward by the
same amount, so a case that is 49 hours old in the fixtures is 49 hours old when
the mocks start, whatever the date.
"""

import csv
import io
import json
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from platform_api.clock import parse_utc, utc_iso

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


@dataclass
class Fixtures:
    cases: list[dict]
    entitlements_csv: str
    entitlement_feed_xml: str
    usage_db: sqlite3.Connection


def load_fixtures(now: datetime, fixtures_dir: Path = DEFAULT_FIXTURES_DIR) -> Fixtures:
    anchor = parse_utc(json.loads((fixtures_dir / "anchor.json").read_text())["now"])
    shift = _Shift(
        exact=now - anchor,
        days=(now.date() - anchor.date()).days,
        months=(now.year - anchor.year) * 12 + (now.month - anchor.month),
    )
    return Fixtures(
        cases=_load_cases(fixtures_dir / "cases.json", shift),
        entitlements_csv=_load_csv(fixtures_dir / "entitlements.csv", shift),
        entitlement_feed_xml=_load_xml(fixtures_dir / "entitlement_feed.xml", shift),
        usage_db=_load_usage(fixtures_dir / "usage_warehouse.sql", shift),
    )


@dataclass(frozen=True)
class _Shift:
    exact: timedelta  # for timestamps: preserves ages to the second
    days: int  # for calendar dates
    months: int  # for usage months

    def timestamp(self, value: str) -> str:
        return utc_iso(parse_utc(value) + self.exact)

    def day(self, value: str) -> str:
        return (date.fromisoformat(value) + timedelta(days=self.days)).isoformat()

    def month(self, value: str) -> str:
        year, month = (int(part) for part in value.split("-"))
        index = year * 12 + (month - 1) + self.months
        return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _load_cases(path: Path, shift: _Shift) -> list[dict]:
    cases = json.loads(path.read_text())
    for case in cases:
        case["openedAt"] = shift.timestamp(case["openedAt"])
        for comment in case["Comments"]:
            comment["at"] = shift.timestamp(comment["at"])
        if "escalation" in case:
            case["escalation"]["at"] = shift.timestamp(case["escalation"]["at"])
    return cases


def _load_csv(path: Path, shift: _Shift) -> str:
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        rows = list(reader)

    for row in rows:
        try:
            row["contract_end"] = shift.day(row["contract_end"])
        except ValueError:
            # A deliberately malformed row: leave it for the API to cope with.
            pass

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def _load_xml(path: Path, shift: _Shift) -> str:
    root = ET.fromstring(path.read_text())
    for renewal in root.iter("renewal"):
        renewal.text = shift.day(renewal.text or "")
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def _load_usage(path: Path, shift: _Shift) -> sqlite3.Connection:
    # One connection shared by the server's worker threads; the mock only reads from it.
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.executescript(path.read_text())

    rows = connection.execute(
        "SELECT account_id, month, protected_tb, api_calls, active_users FROM usage_monthly"
    ).fetchall()
    connection.execute("DELETE FROM usage_monthly")
    connection.executemany(
        "INSERT INTO usage_monthly VALUES (?, ?, ?, ?, ?)",
        [(account, shift.month(month), tb, calls, users) for account, month, tb, calls, users in rows],
    )
    connection.commit()
    connection.execute("PRAGMA query_only = ON")
    return connection

"""Sorting and cursor pagination for case searches.

Keyset pagination: the cursor records the sort key of the last item returned,
and the next page is "everything after that key". Unlike an offset, a page is
not shifted or repeated when cases are added or removed between requests.

Every sort order is expressed as a key that sorts ascending, ending in the case
ID so that no two cases share a key:

    opened_at    (opened, id)            oldest first
    -opened_at   (-opened, id)           newest first
    priority     (priority, opened, id)  P1 first, then oldest first
    -priority    (-priority, opened, id) P4 first, then oldest first

The cursor is opaque to clients but not secret: it holds a position, not data.
It also holds a fingerprint of the filters and sort, so a cursor cannot be
replayed against a different search.
"""

import base64
import binascii
import hashlib
import json
from typing import Any

from platform_api.errors import ProblemError, validation_problem
from platform_api.upstreams.cases import CaseRecord

SORT_ORDERS = ("opened_at", "-opened_at", "priority", "-priority")

SortKey = tuple[int | str, ...]


def sort_key(case: CaseRecord, sort: str) -> SortKey:
    opened = int(case.opened_at.timestamp())
    priority = int(case.priority[1:])
    if sort == "opened_at":
        return (opened, case.id)
    if sort == "-opened_at":
        return (-opened, case.id)
    if sort == "priority":
        return (priority, opened, case.id)
    if sort == "-priority":
        return (-priority, opened, case.id)
    raise ValueError(f"unknown sort order: {sort}")


def search_fingerprint(filters: dict[str, Any], sort: str) -> str:
    canonical = json.dumps({"filters": filters, "sort": sort}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def encode_cursor(key: SortKey, fingerprint: str) -> str:
    payload = json.dumps({"k": list(key), "f": fingerprint}, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def decode_cursor(cursor: str, fingerprint: str, sort: str) -> SortKey:
    """Return the sort key the cursor points at, or raise a validation problem."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        key, cursor_fingerprint = payload["k"], payload["f"]
    except (binascii.Error, ValueError, KeyError, TypeError) as error:
        raise _invalid("The cursor is not valid.") from error

    if cursor_fingerprint != fingerprint:
        raise _invalid("The cursor belongs to a search with different filters or sort order.")

    # Shape check: all integers, then the case ID. Guards the tuple comparison below.
    expected_length = 2 if sort.endswith("opened_at") else 3
    if (
        not isinstance(key, list)
        or len(key) != expected_length
        or not all(type(part) is int for part in key[:-1])
        or not isinstance(key[-1], str)
    ):
        raise _invalid("The cursor is not valid.")
    return tuple(key)


def paginate(
    cases: list[CaseRecord], sort: str, limit: int, after: SortKey | None
) -> tuple[list[CaseRecord], SortKey | None]:
    """Return one page and the key to continue from (None on the last page)."""
    keyed = sorted(((sort_key(case, sort), case) for case in cases), key=lambda pair: pair[0])
    if after is not None:
        keyed = [pair for pair in keyed if pair[0] > after]
    page = keyed[:limit]
    has_more = len(keyed) > limit
    return [case for _, case in page], (page[-1][0] if has_more and page else None)


def _invalid(message: str) -> ProblemError:
    return validation_problem([{"field": "query.cursor", "message": message}])

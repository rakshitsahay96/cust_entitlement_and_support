"""Prints the most recent audit-log rows, newest first. Development only.

    python -m devtools.audit [--limit 20]
"""

import argparse
import json
import sys

from platform_api.config import get_settings
from platform_api.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show recent platform API audit-log rows.")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)

    path = get_settings().database_path
    if not path.exists():
        print(f"No database at {path} yet. Start the API and make a request first.", file=sys.stderr)
        return 1

    store = Store(path)
    try:
        for row in store.audit_recent(args.limit):
            who = row["actor"] + (f" via {row['agent']}" if row["agent"] else "")
            resource = f"{row['resource_type']}:{row['resource_id']}" if row["resource_id"] else "-"
            detail = json.dumps(row["detail"]) if row["detail"] else ""
            print(
                f"{row['occurred_at']}  {row['status_code']} {row['outcome']:<8} {row['action']:<17}"
                f" {resource:<16} {who:<28} {row['correlation_id']}  {detail}"
            )
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

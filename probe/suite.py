"""Helper CLI to print summary tables from PostgreSQL analytics views."""

from __future__ import annotations

import argparse
from typing import Optional

from probe import db


def print_report(dsn: Optional[str] = None) -> None:
    db.init_schema(dsn)
    with db.get_connection(dsn) as conn:
        with conn.cursor() as cur:
            print("\n=== Load Capacity Summary ===")
            cur.execute("SELECT * FROM v_load_capacity_summary ORDER BY started_at DESC;")
            for row in cur.fetchall():
                print(row)

            print("\n=== Repeat Variation Summary ===")
            cur.execute("SELECT * FROM v_repeat_variation_summary;")
            for row in cur.fetchall():
                print(row)

            print("\n=== Fuzz Survival Summary ===")
            cur.execute("SELECT * FROM v_fuzz_summary;")
            for row in cur.fetchall():
                print(row)

            print("\n=== Latency Percentiles ===")
            cur.execute("SELECT * FROM v_latency_percentiles;")
            for row in cur.fetchall():
                print(row)


def main() -> None:
    parser = argparse.ArgumentParser(description="Print BlockProbe SQL analytics report")
    parser.add_argument("--dsn", default=None)
    args = parser.parse_args()
    print_report(args.dsn)


if __name__ == "__main__":
    main()

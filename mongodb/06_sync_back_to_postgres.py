"""
mongodb/06_sync_back_to_postgres.py  (Eman - Member 3)
Flow 4: run the per-flight aggregation in MongoDB and write review_count, avg_rating and
photo_like_total into mainline_carrier.flight, using the exact UPDATE agreed with Member 1
and the restricted login flow4_writer (it can update only these three columns).

    python mongodb/06_sync_back_to_postgres.py

Only flights whose values changed are updated, in one transaction. The flight.updated_at trigger
fires for them, so the next Databricks Sync (Flow 1) carries the new values into dim_flight.
"""
from __future__ import annotations

import feedback as fb


def main() -> None:
    db = fb.mongo_db()
    with fb.pg_connect(write=True) as pg:
        result = fb.sync_back(db, pg)
    for c in result["changes"][:15]:
        b = c["before"]
        print(f"  flight {c['flight_id']:>3}: reviews {b[0]} -> {c['review_count']}, "
              f"avg {b[1]} -> {c['avg_rating']}, likes {b[2]} -> {c['photo_like_total']}")
    if len(result["changes"]) > 15:
        print(f"  ... and {len(result['changes']) - 15} more")


if __name__ == "__main__":
    main()

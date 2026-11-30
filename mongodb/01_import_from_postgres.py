"""
mongodb/01_import_from_postgres.py  (Eman - Member 3)
Flow 2, step 1 of the two-step population: copy the core records of every mainline ticket
from PostgreSQL into MongoDB collection passenger_feedback, keeping the original
ticket_id, booking_id, passenger_id and flight_id.

    python mongodb/01_import_from_postgres.py

Safe to re-run: _id = ticket_id, so existing documents are refreshed (core fields only)
and new bookings made on dashboard page 1 are added. Reviews and likes are never touched.
Reads PostgreSQL with the restricted flow4_writer login ([flow4] url), which can only read
mainline_carrier and update three columns of flight.
"""
from __future__ import annotations

import feedback as fb


def main() -> None:
    db = fb.mongo_db()
    with fb.pg_connect() as pg:
        rows = fb.read_core_records(pg)
    fb.import_core_records(db, rows)
    mismatched = fb.check_ids_preserved(db, rows)
    print(f"ID check: {len(rows) - mismatched} of {len(rows)} documents carry exactly the PostgreSQL "
          f"ticket_id, booking_id, passenger_id and flight_id" + (f" ({mismatched} differ!)" if mismatched else ""))
    sample = db[fb.FEEDBACK].find_one({}, {"_id": 1, "ticket_id": 1, "booking_id": 1, "passenger_id": 1,
                                         "flight_id": 1, "core.passenger_name": 1, "core.flight_number": 1})
    print("Sample document:", sample)


if __name__ == "__main__":
    main()

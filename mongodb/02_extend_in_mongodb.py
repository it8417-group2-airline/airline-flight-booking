"""
mongodb/02_extend_in_mongodb.py  (Eman - Member 3)
Flow 3, step 2 of the two-step population: add data that exists ONLY in MongoDB to the
imported documents:
  * reviews[]       embedded array of { review_id, rating, comment, date, source }
  * photo_likes     a counter per document
  * baggage_events  a separate collection: CHECKED_IN -> LOADED -> ... -> CLAIMED (or DELAYED / LOST)

    python mongodb/02_extend_in_mongodb.py           # extend documents not extended yet
    python mongodb/02_extend_in_mongodb.py --reset   # regenerate the seed data (keeps dashboard reviews)

Only passengers who actually flew get reviews and bags (departed flight, ticket not refunded/void).
Ratings follow the real delay copied in Flow 2, and the generator is seeded per ticket, so every
run produces the same data.
"""
from __future__ import annotations

import argparse

import feedback as fb


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="remove generated reviews/likes/bags first")
    args = parser.parse_args()
    db = fb.mongo_db()
    if db[fb.FEEDBACK].count_documents({}) == 0:
        raise SystemExit("passenger_feedback is empty - run 01_import_from_postgres.py first (Flow 2).")
    fb.extend_documents(db, reset=args.reset)
    total = sum(len(d.get("reviews", [])) for d in db[fb.FEEDBACK].find({}, {"reviews.review_id": 1}))
    print(f"Now: {db[fb.FEEDBACK].count_documents({})} documents, {total} reviews, "
          f"{db[fb.BAGGAGE].count_documents({})} baggage events")
    print("Example extended document:",
          db[fb.FEEDBACK].find_one({"reviews.0": {"$exists": True}},
                                   {"ticket_id": 1, "flight_id": 1, "reviews": 1, "photo_likes": 1}))


if __name__ == "__main__":
    main()

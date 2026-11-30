"""
mongodb/03_crud.py  (Eman - Member 3)
CRUD on the EXTENDED documents, step by step, printing the document after each step:
  CREATE  insert a review             ($push into reviews[])
  READ    read a passenger's feedback (find by passenger_id, sorted by booking_id)
  UPDATE  change that review's rating ($set with the positional $ operator)
  UPDATE  increment photo_likes       ($inc, atomic)
  DELETE  delete the review           ($pull)

    python mongodb/03_crud.py               # uses the first flown ticket
    python mongodb/03_crud.py --ticket 12

The demo cleans up after itself: the review is deleted and the like is taken back at the end.
"""
from __future__ import annotations

import argparse

import feedback as fb


def show(db, ticket_id: int, title: str) -> None:
    doc = db[fb.FEEDBACK].find_one({"_id": ticket_id}, {"reviews": 1, "photo_likes": 1})
    print(f"\n{title}\n  photo_likes = {doc['photo_likes']}")
    for r in doc["reviews"]:
        print(f"  review {r['review_id']}: {r['rating']}/5  {r['comment'][:70]}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ticket", type=int, help="ticket_id (_id) of the document to use")
    args = parser.parse_args()
    db = fb.mongo_db()
    doc = (db[fb.FEEDBACK].find_one({"_id": args.ticket}) if args.ticket else
           db[fb.FEEDBACK].find_one({"core.flight_status": {"$in": sorted(fb.DEPARTED)},
                                     "core.ticket_status": {"$nin": sorted(fb.NO_REVIEW_TICKETS)}}))
    if not doc:
        raise SystemExit("No document found - run 01 and 02 first.")
    tid = doc["_id"]
    print(f"Using ticket {tid}: {doc['core']['passenger_name']}, flight {doc['core']['flight_number']} "
          f"{doc['core']['route']} (passenger_id {doc['passenger_id']}, booking_id {doc['booking_id']})")
    show(db, tid, "0. Before")

    review = fb.add_review(db, tid, 4, "CRUD demo: friendly crew, the seat was a bit narrow.", source="crud_demo")
    show(db, tid, f"1. CREATE  review {review['review_id']} added")

    docs = fb.passenger_feedback(db, doc["passenger_id"])
    print(f"\n2. READ    passenger {doc['passenger_id']} has {len(docs)} document(s):")
    for d in docs:
        print(f"  ticket {d['_id']} booking {d['booking_id']} flight {d['core']['flight_number']} "
              f"{d['core']['route']}: {len(d['reviews'])} review(s), {d['photo_likes']} likes")

    fb.update_rating(db, review["review_id"], 2)
    show(db, tid, "3. UPDATE  rating of the demo review changed 4 -> 2")

    likes = fb.like_photo(db, tid)
    show(db, tid, f"4. UPDATE  photo_likes incremented to {likes}")

    fb.delete_review(db, review["review_id"])
    fb.like_photo(db, tid, by=-1)
    show(db, tid, "5. DELETE  demo review removed (and the demo like taken back)")


if __name__ == "__main__":
    main()

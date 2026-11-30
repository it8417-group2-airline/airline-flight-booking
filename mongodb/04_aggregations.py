"""
mongodb/04_aggregations.py  (Eman - Member 3)
Aggregation pipelines on the extended data:
  1. average rating, review count and photo likes per flight  (the numbers Flow 4 syncs back)
  2. average rating per delay band                              (do late flights get worse reviews?)
  3. baggage: where every bag ended up (latest event per bag)

    python mongodb/04_aggregations.py
The pipelines themselves are in feedback.py (RATING_PER_FLIGHT, RATING_BY_DELAY, BAGGAGE_BY_STATUS).
"""
from __future__ import annotations

import json

import feedback as fb


def main() -> None:
    db = fb.mongo_db()
    print("Pipeline 1 - RATING_PER_FLIGHT:\n" + json.dumps(fb.RATING_PER_FLIGHT, indent=1))
    rows = [r for r in fb.rating_per_flight(db) if r["review_count"]]
    rows.sort(key=lambda r: (-r["review_count"], r["flight_id"]))
    print(f"\n{'flight':>6} {'number':<7} {'route':<11} {'reviews':>7} {'avg':>5} {'likes':>6}")
    for r in rows[:15]:
        print(f"{r['flight_id']:>6} {r['flight_number']:<7} {r['route']:<11} {r['review_count']:>7} "
              f"{r['avg_rating']:>5.2f} {r['photo_like_total']:>6}")
    print(f"... {len(rows)} flights have reviews")

    print("\nPipeline 2 - RATING_BY_DELAY:")
    for r in fb.rating_by_delay(db):
        print(f"  {r['delay_band']:<20} {r['reviews']:>4} reviews, average {r['avg_rating']}")

    print("\nPipeline 3 - BAGGAGE_BY_STATUS (latest event per bag):")
    for r in fb.baggage_by_status(db):
        print(f"  {r['status']:<10} {r['bags']:>4} bags ({r['events']} events)")


if __name__ == "__main__":
    main()

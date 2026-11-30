"""
mongodb/feedback.py  (Eman - Member 3)
Shared logic for the MongoDB role. The numbered scripts in this folder and dashboard
page 3 all call these functions, so the CLI and the dashboard always behave the same.

    Flow 2  import_core_records()   PostgreSQL -> MongoDB, original IDs preserved
    Flow 3  extend_documents()      reviews[], photo_likes and baggage_events added in MongoDB
    CRUD    add_review(), passenger_feedback(), update_rating(), like_photo(), delete_review()
    Agg.    rating_per_flight(), baggage_by_status(), rating_by_delay()
    Index   ensure_indexes(), explain_summary()
    Flow 4  sync_back()             MongoDB aggregates -> mainline_carrier.flight

Collections (database "airline" by default)
    passenger_feedback  one document per mainline ticket = one passenger on one flight
        _id                 ticket_id (the PostgreSQL primary key, so re-imports update, never duplicate)
        ticket_id, booking_id, passenger_id, flight_id   original PostgreSQL IDs (Flow 2)
        core { ... }        copied from PostgreSQL: names, flight, route, times, cabin, status
        imported_at         when Flow 2 last refreshed the core fields
        reviews [ { review_id, rating, comment, date, source } ]   MongoDB only (Flow 3)
        photo_likes         MongoDB only (Flow 3)
        extended_at         when Flow 3 extended the document
    baggage_events      one document per bag event (CHECKED_IN, LOADED, IN_TRANSIT, ARRIVED, CLAIMED;
                        a delayed bag ends DELAYED -> ARRIVED -> DELIVERED, a lost one ends LOST)

Settings (environment variable first, then .streamlit/secrets.toml)
    MongoDB      MONGO_URI / MONGO_DB        or [mongo] uri / db        (same as Flow 5)
    PostgreSQL   FLOW4_URL                   or [flow4] url             restricted login (13_flow4_writer_role.sql)
                 DATABASE_URL                or [postgres] url          fallback for reading only
"""
from __future__ import annotations

import datetime as dt
import os
import random
import sys
import tomllib
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FEEDBACK = "passenger_feedback"
BAGGAGE = "baggage_events"
UTC = dt.timezone.utc
DEPARTED = {"LANDED", "DELAYED", "DIVERTED"}       # flights a passenger actually flew on
NO_REVIEW_TICKETS = {"REFUNDED", "VOID"}            # these passengers did not travel

try:                                                # routes contain "→"; the Windows console needs UTF-8
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass


# ------------------------------------------------------------------------------------------
# Settings and connections
# ------------------------------------------------------------------------------------------
def _secrets_file() -> dict:
    """.streamlit/secrets.toml read directly, so the CLI scripts work without `streamlit run`."""
    for path in (REPO / ".streamlit" / "secrets.toml", REPO / "dashboard" / ".streamlit" / "secrets.toml"):
        if path.is_file():
            with path.open("rb") as f:
                return tomllib.load(f)
    return {}


def _streamlit_secrets() -> dict:
    try:
        import streamlit as st
        return {k: (dict(v) if hasattr(v, "keys") else v) for k, v in st.secrets.items()}
    except Exception:
        return {}


def setting(env: str, section: str, key: str, default: str | None = None) -> str | None:
    """Environment variable, then Streamlit secrets, then the secrets.toml file. Never printed."""
    if os.getenv(env):
        return os.getenv(env)
    for source in (_streamlit_secrets(), _secrets_file()):
        if env in source and source[env]:
            return str(source[env])
        if isinstance(source.get(section), dict) and source[section].get(key):
            return str(source[section][key])
    return default


def mongo_db(client=None):
    """The airline database on MongoDB Atlas. Pass a client to reuse one (the dashboard caches it)."""
    if client is None:
        uri = setting("MONGO_URI", "mongo", "uri")
        if not uri:
            raise RuntimeError("MongoDB is not configured: add [mongo] uri to .streamlit/secrets.toml "
                               "or set MONGO_URI (see README.md, NoSQL role).")
        from pymongo import MongoClient
        client = MongoClient(uri, serverSelectionTimeoutMS=10000, tz_aware=True)
    return client[setting("MONGO_DB", "mongo", "db", "airline")]


def pg_url(write: bool = False) -> str:
    """PostgreSQL connection string. Writing (Flow 4) needs the restricted flow4_writer login."""
    url = setting("FLOW4_URL", "flow4", "url")
    if not url and not write:
        url = setting("DATABASE_URL", "postgres", "url")
    if not url:
        raise RuntimeError("PostgreSQL is not configured: add [flow4] url (the flow4_writer login from "
                           "sql/postgres/13_flow4_writer_role.sql) to .streamlit/secrets.toml or set FLOW4_URL.")
    return url


def pg_connect(write: bool = False):
    import psycopg
    conn = psycopg.connect(pg_url(write), connect_timeout=15, prepare_threshold=None)
    conn.execute("SET TIME ZONE 'UTC'")
    return conn


# ------------------------------------------------------------------------------------------
# Flow 2: import core records from PostgreSQL, preserving the original IDs
# ------------------------------------------------------------------------------------------
IMPORT_SQL = """
SELECT t.ticket_id, t.booking_id, b.passenger_id, t.flight_id,
       t.ticket_number, t.seat_number, t.ticket_status, c.cabin_code, c.cabin_name,
       b.booking_reference, b.booking_status, b.booking_date,
       p.first_name, p.last_name, p.nationality,
       f.flight_number, f.origin_code, f.destination_code, o.city AS origin_city, d.city AS destination_city,
       f.scheduled_departure, f.actual_departure, f.flight_status
FROM mainline_carrier.ticket t
JOIN mainline_carrier.booking     b ON b.booking_id = t.booking_id
JOIN mainline_carrier.passenger   p ON p.passenger_id = b.passenger_id
JOIN mainline_carrier.flight      f ON f.flight_id = t.flight_id
JOIN mainline_carrier.cabin_class c ON c.cabin_class_id = t.cabin_class_id
JOIN mainline_carrier.airport     o ON o.airport_code = f.origin_code
JOIN mainline_carrier.airport     d ON d.airport_code = f.destination_code
ORDER BY t.ticket_id
"""


def delay_minutes(scheduled: dt.datetime | None, actual: dt.datetime | None) -> int | None:
    """Departure delay in whole minutes, early = 0, no actual time (cancelled / not flown) = None."""
    if scheduled is None or actual is None:
        return None
    return max(0, round((actual - scheduled).total_seconds() / 60))


def core_from_row(row: dict) -> dict:
    """The PostgreSQL fields copied into MongoDB for one ticket (names kept close to the source)."""
    return {
        "ticket_number": row["ticket_number"],
        "seat_number": row["seat_number"],
        "ticket_status": row["ticket_status"],
        "cabin": row["cabin_name"], "cabin_code": row["cabin_code"],
        "booking_reference": row["booking_reference"],
        "booking_status": row["booking_status"],
        "booking_date": row["booking_date"],
        "passenger_name": f"{row['first_name']} {row['last_name']}".strip(),
        "nationality": row["nationality"],
        "flight_number": row["flight_number"],
        "route": f"{row['origin_code']} → {row['destination_code']}",
        "origin": row["origin_code"], "destination": row["destination_code"],
        "origin_city": row["origin_city"], "destination_city": row["destination_city"],
        "scheduled_departure": row["scheduled_departure"],
        "flight_status": row["flight_status"],
        "delay_min": delay_minutes(row["scheduled_departure"], row["actual_departure"]),
    }


def read_core_records(pg_conn) -> list[dict]:
    with pg_conn.cursor() as cur:
        cur.execute(IMPORT_SQL)
        names = [d.name for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def import_core_records(db, rows: list[dict], log=print) -> dict:
    """Upsert one document per ticket. _id = ticket_id, so running it again updates the core fields
    and never touches reviews or photo_likes (they only exist in MongoDB)."""
    from pymongo import UpdateOne
    now = dt.datetime.now(UTC)
    ops = [UpdateOne(
        {"_id": r["ticket_id"]},
        {"$set": {"ticket_id": r["ticket_id"], "booking_id": r["booking_id"], "passenger_id": r["passenger_id"],
                  "flight_id": r["flight_id"], "core": core_from_row(r), "imported_at": now},
         "$setOnInsert": {"reviews": [], "photo_likes": 0}},
        upsert=True) for r in rows]
    before = db[FEEDBACK].count_documents({})
    result = db[FEEDBACK].bulk_write(ops, ordered=False) if ops else None
    after = db[FEEDBACK].count_documents({})
    stats = {"source_rows": len(rows), "inserted": result.upserted_count if result else 0,
             "updated": result.modified_count if result else 0, "documents_before": before,
             "documents_after": after}
    log(f"Flow 2: {stats['source_rows']} tickets read from PostgreSQL -> {stats['inserted']} new documents, "
        f"{stats['updated']} refreshed ({before} -> {after} documents in {FEEDBACK})")
    return stats


def check_ids_preserved(db, rows: list[dict]) -> int:
    """How many imported documents do NOT match their PostgreSQL row on all four IDs (should be 0)."""
    by_id = {d["_id"]: d for d in db[FEEDBACK].find({}, {"ticket_id": 1, "booking_id": 1, "passenger_id": 1,
                                                        "flight_id": 1})}
    bad = 0
    for r in rows:
        d = by_id.get(r["ticket_id"])
        if not d or any(d.get(k) != r[k] for k in ("ticket_id", "booking_id", "passenger_id", "flight_id")):
            bad += 1
    return bad


# ------------------------------------------------------------------------------------------
# Flow 3: extend the documents directly in MongoDB
# ------------------------------------------------------------------------------------------
GOOD = ["Smooth flight and friendly crew, we even landed a little early.",
        "Comfortable seat, tasty meal and very helpful cabin crew.",
        "Boarding was quick and the flight left right on time.",
        "Clean cabin, good entertainment and a calm landing in {dest}.",
        "Great service from check-in at {orig} to arrival in {dest}."]
OK = ["A short delay at {orig}, but the crew kept us informed the whole time.",
      "Departure was about {delay} minutes late; otherwise a pleasant flight.",
      "Average flight. The seat was fine but the food ran out before our row.",
      "We waited on the apron for a while, though the landing in {dest} was smooth."]
BAD = ["We left {orig} {delay} minutes late and nobody explained why.",
       "Long delay at {orig} and I missed my connection in {dest}.",
       "The delay was over an hour; the airline should have offered meal vouchers.",
       "Very late departure, the gate changed twice and the information screens were wrong."]
DIVERTED = ["We were diverted and arrived hours late; the crew stayed calm but the ground handling was chaotic.",
            "The flight diverted because of the weather and we had to wait at another airport for a long time."]

BAG_PATH = ["CHECKED_IN", "LOADED", "IN_TRANSIT", "ARRIVED", "CLAIMED"]


def _seeded(ticket_id: int, salt: str) -> random.Random:
    return random.Random(f"{ticket_id}-{salt}")       # same ticket -> same data on every run


def can_review(doc: dict) -> bool:
    core = doc.get("core") or {}
    return core.get("flight_status") in DEPARTED and core.get("ticket_status") not in NO_REVIEW_TICKETS


def seed_review(doc: dict) -> dict | None:
    """A realistic review for a flown ticket, or None (not every passenger writes one).
    The rating follows the real delay: on time -> 4-5, under an hour -> 3-4, worse -> 1-2."""
    core = doc["core"]
    rng = _seeded(doc["_id"], "review")
    if rng.random() > 0.7:                             # about 70 % of passengers leave a review
        return None
    delay = core.get("delay_min")
    if core.get("flight_status") == "DIVERTED":
        rating, texts = rng.choice([1, 2]), DIVERTED
    elif delay is None or delay <= 15:
        rating, texts = rng.choice([4, 5, 5]), GOOD
    elif delay <= 60:
        rating, texts = rng.choice([3, 3, 4]), OK
    else:
        rating, texts = rng.choice([1, 2, 2]), BAD
    comment = rng.choice(texts).format(orig=core.get("origin_city") or core.get("origin"),
                                       dest=core.get("destination_city") or core.get("destination"),
                                       delay=delay or 0)
    flown = core["scheduled_departure"]
    if flown.tzinfo is None:
        flown = flown.replace(tzinfo=UTC)
    written = flown + dt.timedelta(hours=rng.randint(6, 72))
    return {"review_id": f"seed-{doc['_id']}", "rating": rating, "comment": comment,
            "date": min(written, dt.datetime.now(UTC)), "source": "seed"}


def seed_baggage(doc: dict) -> list[dict]:
    """Bag events for a flown ticket: 0-2 bags, each CHECKED_IN -> ... -> CLAIMED, a few DELAYED or LOST."""
    core = doc["core"]
    rng = _seeded(doc["_id"], "bags")
    dep = core["scheduled_departure"]
    if dep.tzinfo is None:
        dep = dep.replace(tzinfo=UTC)
    dep += dt.timedelta(minutes=core.get("delay_min") or 0)
    events = []
    for bag in range(rng.choice([0, 1, 1, 1, 2])):
        tag = f"DM{doc['_id']:05d}{bag + 1}"
        fate = rng.random()                            # ~87 % normal, ~10 % delayed, ~3 % lost
        path = BAG_PATH if fate > 0.13 else (BAG_PATH[:3] + ["DELAYED", "ARRIVED", "DELIVERED"] if fate > 0.03
                                             else BAG_PATH[:2] + ["LOST"])
        when = dep - dt.timedelta(minutes=rng.randint(70, 150))
        for status in path:
            location = core["origin"] if status in ("CHECKED_IN", "LOADED") else core["destination"]
            events.append({"booking_id": doc["booking_id"], "ticket_id": doc["_id"], "flight_id": doc["flight_id"],
                           "passenger_id": doc["passenger_id"], "bag_tag": tag, "status": status,
                           "location": location, "timestamp": when, "source": "seed"})
            when += dt.timedelta(minutes=rng.randint(20, 240) if status in ("IN_TRANSIT", "DELAYED") else
                                 rng.randint(5, 50))
    return events


def extend_documents(db, reset: bool = False, log=print) -> dict:
    """Add MongoDB-only data to the imported documents. Safe to re-run: documents that were already
    extended are skipped, and reviews written on the dashboard (source = 'dashboard') are never removed."""
    from pymongo import UpdateOne
    col = db[FEEDBACK]
    if reset:
        col.update_many({}, {"$pull": {"reviews": {"source": "seed"}}, "$unset": {"extended_at": ""},
                             "$set": {"photo_likes": 0}})
        db[BAGGAGE].delete_many({"source": "seed"})
        log("Flow 3: --reset removed the generated reviews, likes and bag events")
    todo = list(col.find({"extended_at": {"$exists": False}}))
    ops, bags, reviews = [], [], 0
    now = dt.datetime.now(UTC)
    for doc in todo:
        update = {"$set": {"extended_at": now}}
        if can_review(doc):
            review = seed_review(doc)
            if review:
                update["$push"] = {"reviews": review}
                reviews += 1
            update["$set"]["photo_likes"] = _seeded(doc["_id"], "likes").choice([0, 0, 1, 2, 3, 5, 8, 12, 20, 35])
            bags += seed_baggage(doc)
        ops.append(UpdateOne({"_id": doc["_id"]}, update))
    if ops:
        col.bulk_write(ops, ordered=False)
    if bags:
        db[BAGGAGE].insert_many(bags, ordered=False)
    stats = {"documents_extended": len(todo), "reviews_added": reviews, "bag_events_added": len(bags)}
    log(f"Flow 3: extended {len(todo)} documents -> +{reviews} reviews, photo likes set, "
        f"+{len(bags)} baggage events")
    return stats


# ------------------------------------------------------------------------------------------
# CRUD on the extended documents (used by 03_crud.py and the dashboard form)
# ------------------------------------------------------------------------------------------
def add_review(db, ticket_id: int, rating: int, comment: str, source: str = "dashboard") -> dict:
    """CREATE: push a new review onto one passenger's document."""
    from bson import ObjectId
    if not 1 <= int(rating) <= 5:
        raise ValueError("rating must be 1-5")
    review = {"review_id": str(ObjectId()), "rating": int(rating), "comment": comment.strip(),
              "date": dt.datetime.now(UTC), "source": source}
    result = db[FEEDBACK].update_one({"_id": int(ticket_id)}, {"$push": {"reviews": review}})
    if result.matched_count == 0:
        raise LookupError(f"no passenger_feedback document for ticket {ticket_id} - run Flow 2 first")
    return review


def passenger_feedback(db, passenger_id: int) -> list[dict]:
    """READ: every document of one passenger (uses the passenger_id + booking_id index)."""
    return list(db[FEEDBACK].find({"passenger_id": int(passenger_id)}).sort([("booking_id", 1)]))


def update_rating(db, review_id: str, rating: int) -> int:
    """UPDATE: change the rating of one review inside the reviews array (positional $ operator)."""
    if not 1 <= int(rating) <= 5:
        raise ValueError("rating must be 1-5")
    return db[FEEDBACK].update_one({"reviews.review_id": review_id},
                                   {"$set": {"reviews.$.rating": int(rating)}}).modified_count


def like_photo(db, ticket_id: int, by: int = 1) -> int:
    """UPDATE: increment photo_likes atomically and return the new count."""
    from pymongo import ReturnDocument
    doc = db[FEEDBACK].find_one_and_update({"_id": int(ticket_id)}, {"$inc": {"photo_likes": int(by)}},
                                           projection={"photo_likes": 1}, return_document=ReturnDocument.AFTER)
    if doc is None:
        raise LookupError(f"no passenger_feedback document for ticket {ticket_id}")
    return doc["photo_likes"]


def delete_review(db, review_id: str) -> int:
    """DELETE: remove one review from its document ($pull)."""
    return db[FEEDBACK].update_one({"reviews.review_id": review_id},
                                   {"$pull": {"reviews": {"review_id": review_id}}}).modified_count


# ------------------------------------------------------------------------------------------
# Aggregation pipelines
# ------------------------------------------------------------------------------------------
RATING_PER_FLIGHT = [
    # 1. per document: how many reviews, the sum of their ratings, and the likes
    {"$project": {"flight_id": 1, "flight_number": "$core.flight_number", "route": "$core.route",
                  "photo_likes": 1, "n": {"$size": "$reviews"}, "rating_sum": {"$sum": "$reviews.rating"}}},
    # 2. per flight: add them up
    {"$group": {"_id": "$flight_id", "flight_number": {"$first": "$flight_number"}, "route": {"$first": "$route"},
                "review_count": {"$sum": "$n"}, "rating_sum": {"$sum": "$rating_sum"},
                "photo_like_total": {"$sum": "$photo_likes"}}},
    # 3. average = sum / count (no reviews -> null, which PostgreSQL stores as NULL)
    {"$project": {"_id": 0, "flight_id": "$_id", "flight_number": 1, "route": 1, "review_count": 1,
                  "photo_like_total": 1,
                  "avg_rating": {"$cond": [{"$gt": ["$review_count", 0]},
                                           {"$divide": ["$rating_sum", "$review_count"]}, None]}}},
    {"$sort": {"flight_id": 1}},
]


def rating_per_flight(db) -> list[dict]:
    """Average rating, review count and photo likes per flight - the numbers Flow 4 syncs back.
    No $unwind, so flights whose passengers left likes but no reviews still appear (count 0)."""
    return list(db[FEEDBACK].aggregate(RATING_PER_FLIGHT))


BAGGAGE_BY_STATUS = [
    {"$sort": {"bag_tag": 1, "timestamp": 1}},
    {"$group": {"_id": "$bag_tag", "last_status": {"$last": "$status"}, "events": {"$sum": 1}}},
    {"$group": {"_id": "$last_status", "bags": {"$sum": 1}, "events": {"$sum": "$events"}}},
    {"$project": {"_id": 0, "status": "$_id", "bags": 1, "events": 1}},
    {"$sort": {"bags": -1}},
]


def baggage_by_status(db) -> list[dict]:
    """Where every bag ended up (its latest event), e.g. CLAIMED / DELAYED / LOST."""
    return list(db[BAGGAGE].aggregate(BAGGAGE_BY_STATUS))


RATING_BY_DELAY = [
    {"$unwind": "$reviews"},
    {"$bucket": {"groupBy": {"$ifNull": ["$core.delay_min", 0]}, "boundaries": [0, 16, 61, 100000],
                 "default": "unknown",
                 "output": {"reviews": {"$sum": 1}, "avg_rating": {"$avg": "$reviews.rating"}}}},
]


def rating_by_delay(db) -> list[dict]:
    """Average rating per delay band (0-15 min, 16-60 min, over 60 min)."""
    labels = {0: "On time (0-15 min)", 16: "16-60 min late", 61: "Over 60 min late"}
    return [{"delay_band": labels.get(r["_id"], str(r["_id"])), "reviews": r["reviews"],
             "avg_rating": round(r["avg_rating"], 2)} for r in db[FEEDBACK].aggregate(RATING_BY_DELAY)]


# ------------------------------------------------------------------------------------------
# Indexing strategy (each index matches a query the dashboard runs)
# ------------------------------------------------------------------------------------------
INDEXES = {
    FEEDBACK: [
        ("flight_id_1", [("flight_id", 1)],
         "Page 3 flight filter and the per-flight aggregation (Flow 4) look documents up by flight_id."),
        ("passenger_id_1_booking_id_1", [("passenger_id", 1), ("booking_id", 1)],
         "'Read a passenger's feedback' filters on passenger_id and sorts by booking_id: one compound index "
         "serves both, and also any query on passenger_id alone (left prefix)."),
        ("reviews.review_id_1", [("reviews.review_id", 1)],
         "Update and delete of one review find it by review_id inside the array (multikey index)."),
    ],
    BAGGAGE: [
        ("booking_id_1_timestamp_1", [("booking_id", 1), ("timestamp", 1)],
         "Page 3 shows one booking's bag timeline in time order: equality on booking_id, then sorted by timestamp."),
        ("status_1", [("status", 1)],
         "The baggage KPI counts events per status (e.g. LOST)."),
    ],
}

def explain_queries(db) -> list[tuple]:
    """The dashboard's MongoDB queries, filled with values that exist in the data, so explain() shows
    real work: flight_id and passenger_id from a document with reviews, its first review_id, and a
    booking_id from the first baggage event. Returns [(collection, label, filter, sort), ...]."""
    doc = db[FEEDBACK].find_one({"reviews.0": {"$exists": True}},
                                {"flight_id": 1, "passenger_id": 1, "reviews.review_id": 1}) or {}
    bag = db[BAGGAGE].find_one({}, {"booking_id": 1}) or {}
    review_id = (doc.get("reviews") or [{}])[0].get("review_id", "none")
    return [
        (FEEDBACK, "documents of one flight", {"flight_id": doc.get("flight_id", 0)}, None),
        (FEEDBACK, "one passenger's feedback", {"passenger_id": doc.get("passenger_id", 0)}, [("booking_id", 1)]),
        (FEEDBACK, "one review by review_id", {"reviews.review_id": review_id}, None),
        (BAGGAGE, "bag timeline of one booking", {"booking_id": bag.get("booking_id", 0)}, [("timestamp", 1)]),
        (BAGGAGE, "lost bags", {"status": "LOST"}, None),
    ]


def ensure_indexes(db, log=print) -> None:
    for collection, specs in INDEXES.items():
        for name, keys, why in specs:
            db[collection].create_index(keys, name=name)
            log(f"  index {collection}.{name}: {why}")


def drop_custom_indexes(db) -> None:
    for collection, specs in INDEXES.items():
        existing = db[collection].index_information()
        for name, _keys, _why in specs:
            if name in existing:
                db[collection].drop_index(name)


def _stages(plan: dict) -> list[str]:
    out = [plan.get("stage", "?")]
    for child in ("inputStage", "queryPlan"):
        if isinstance(plan.get(child), dict):
            out += _stages(plan[child])
    for c in plan.get("inputStages", []) or []:
        out += _stages(c)
    return out


def explain_summary(db, collection: str, flt: dict, sort=None) -> dict:
    """Winning plan and work done for one query (explain('executionStats'))."""
    cursor = db[collection].find(flt)
    if sort:
        cursor = cursor.sort(sort)
    ex = cursor.explain()
    stats = ex.get("executionStats", {})
    stages = _stages(ex.get("queryPlanner", {}).get("winningPlan", {}))
    return {"plan": " <- ".join(stages),
            "index": "IXSCAN" in stages or "EXPRESS_IXSCAN" in stages or "IDHACK" in stages,
            "returned": stats.get("nReturned"), "keys_examined": stats.get("totalKeysExamined"),
            "docs_examined": stats.get("totalDocsExamined"), "ms": stats.get("executionTimeMillis")}


# ------------------------------------------------------------------------------------------
# Flow 4: sync the aggregates back into PostgreSQL
# ------------------------------------------------------------------------------------------
SYNC_SQL = """
UPDATE mainline_carrier.flight
SET    review_count     = COALESCE(%(review_count)s, 0),
       avg_rating       = %(avg_rating)s,
       photo_like_total = COALESCE(%(photo_like_total)s, 0)
WHERE  flight_id = %(flight_id)s
"""   # the exact statement agreed with Member 1 (docs/schema_design.md, "Contract for Member 3")


def round_rating(value) -> Decimal | None:
    """NULL or 1.00-5.00 with 2 decimals, as the avg_rating CHECK constraint requires."""
    if value is None:
        return None
    return min(max(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), Decimal("1.00")),
               Decimal("5.00"))


def plan_sync(aggregates: list[dict], current: dict[int, tuple]) -> list[dict]:
    """Rows to update: every flight whose PostgreSQL values differ from MongoDB's.
    Flights without any feedback document go back to 0 / NULL / 0. Unknown flight_ids are ignored."""
    wanted = {a["flight_id"]: (int(a.get("review_count") or 0), round_rating(a.get("avg_rating")),
                               int(a.get("photo_like_total") or 0)) for a in aggregates}
    changes = []
    for flight_id, now in sorted(current.items()):
        target = wanted.get(flight_id, (0, None, 0))
        now = (int(now[0] or 0), None if now[1] is None else Decimal(str(now[1])), int(now[2] or 0))
        if target != now:
            changes.append({"flight_id": flight_id, "review_count": target[0], "avg_rating": target[1],
                            "photo_like_total": target[2], "before": now})
    return changes


def sync_back(db, pg_conn, log=print) -> dict:
    """Run the aggregation in MongoDB and write the results into mainline_carrier.flight in one
    transaction. Only changed flights are updated, so updated_at moves only when something changed."""
    aggregates = rating_per_flight(db)
    with pg_conn.cursor() as cur:
        cur.execute("SELECT flight_id, review_count, avg_rating, photo_like_total FROM mainline_carrier.flight")
        current = {r[0]: (r[1], r[2], r[3]) for r in cur.fetchall()}
    unknown = sorted({a["flight_id"] for a in aggregates} - set(current))
    changes = plan_sync(aggregates, current)
    with pg_conn.transaction():
        with pg_conn.cursor() as cur:
            cur.executemany(SYNC_SQL, [{k: c[k] for k in ("flight_id", "review_count", "avg_rating",
                                                          "photo_like_total")} for c in changes])
    if unknown:
        log(f"  ! {len(unknown)} flight_ids in MongoDB are not in mainline_carrier.flight and were skipped: {unknown}")
    log(f"Flow 4: {len(aggregates)} flights aggregated in MongoDB -> {len(changes)} rows updated in "
        f"mainline_carrier.flight ({len(current) - len(changes)} already up to date)")
    return {"aggregated": len(aggregates), "updated": len(changes), "unchanged": len(current) - len(changes),
            "unknown": unknown, "changes": changes}

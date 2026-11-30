"""
dashboard/pages/3_Passenger_Feedback.py  (Eman - Member 3)
Page 3: the MongoDB role, live from MongoDB Atlas.

  * Imported + extended data side by side: the PostgreSQL IDs and core fields copied in Flow 2
    next to the reviews, photo likes and bags that only exist in MongoDB (Flow 3)
  * Passenger feedback form: submit a review, like a photo, delete your review -> MongoDB CRUD,
    the counts update immediately
  * Aggregation pipelines: rating per flight, rating per delay band, where the bags ended up
  * Flow 4 button: sync review_count / avg_rating / photo_like_total back into PostgreSQL,
    with a before/after table
  * Flow 2 button: import new bookings (e.g. one made on page 1) from PostgreSQL

All MongoDB logic lives in mongodb/feedback.py, shared with the command-line scripts.
Secrets: [mongo] uri / db, and [flow4] url for the PostgreSQL steps (see README).
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import altair as alt
import pandas as pd
import pydeck as pdk
import streamlit as st

import ui
from db import flow4_conn, mongo_client, mongo_db

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mongodb"))
import feedback as fb  # noqa: E402

BAHRAIN = dt.timezone(dt.timedelta(hours=3), "Bahrain")

st.set_page_config(page_title="Passenger feedback", page_icon="💬", layout="wide")
ui.apply_theme()
ui.hero("Passenger feedback",
        "MongoDB is the airline's feedback store. Every mainline ticket from PostgreSQL becomes one document "
        "with its original IDs (Flow 2), passengers add reviews, photo likes and bag tracking that exist only "
        "here (Flow 3), and the ratings flow back to PostgreSQL (Flow 4).",
        eyebrow="Page 3 · MongoDB Atlas · Flows 2, 3 and 4",
        chips=["MongoDB Atlas", "passenger_feedback", "baggage_events", "Flow 4 → PostgreSQL"])


# ------------------------------------------------------------------------------------------
# Connection (shared module dashboard/db.py)
# ------------------------------------------------------------------------------------------
client = mongo_client()
if client is None:
    st.error("MongoDB is not configured: add a [mongo] section with uri and db to .streamlit/secrets.toml "
             "(or Streamlit Cloud → Settings → Secrets). See README → NoSQL role.")
    st.stop()
db = mongo_db()


# ------------------------------------------------------------------------------------------
# Read-only queries, cached for 5 minutes so the page reloads fast (Atlas is far away).
# Every write on this page calls refresh(), so a new review, like or import shows at once.
# ------------------------------------------------------------------------------------------
CACHE = dict(ttl=300, show_spinner=False)


@st.cache_data(**CACHE)
def mongo_ok() -> bool:
    client.admin.command("ping")
    return True


@st.cache_data(**CACHE)
def snapshot() -> dict:
    """Everything the page-wide sections need, in one cached call."""
    totals = next(db[fb.FEEDBACK].aggregate([
        {"$project": {"n": {"$size": "$reviews"}, "s": {"$sum": "$reviews.rating"}, "photo_likes": 1,
                      "ext": {"$cond": [{"$ifNull": ["$extended_at", False]}, 1, 0]}}},
        {"$group": {"_id": None, "reviews": {"$sum": "$n"}, "rating_sum": {"$sum": "$s"},
                    "likes": {"$sum": "$photo_likes"}, "extended": {"$sum": "$ext"}}}]), None)
    return {
        "n_docs": db[fb.FEEDBACK].count_documents({}),
        "totals": totals or {"reviews": 0, "rating_sum": 0, "likes": 0, "extended": 0},
        "bags": fb.baggage_by_status(db),
        "n_events": db[fb.BAGGAGE].count_documents({}),
        # one light query for the pickers (only the fields they need); full documents are read per flight
        "docs": list(db[fb.FEEDBACK].find({}, {"flight_id": 1, "passenger_id": 1, "booking_id": 1, "core": 1,
                                               "reviews.review_id": 1}).sort([("flight_id", 1), ("_id", 1)])),
        "per_flight": fb.rating_per_flight(db),
        "by_delay": fb.rating_by_delay(db),
        "bag_bookings": sorted(db[fb.BAGGAGE].distinct("booking_id")),
        "lost_bookings": db[fb.BAGGAGE].distinct("booking_id", {"status": "LOST"}),
        "indexes": {c: list(db[c].index_information()) for c in fb.INDEXES},
        # star distribution (5 ★ ... 1 ★), the newest reviews, and the average rating per route
        "stars": {r["_id"]: r["n"] for r in db[fb.FEEDBACK].aggregate([
            {"$unwind": "$reviews"}, {"$group": {"_id": "$reviews.rating", "n": {"$sum": 1}}}])},
        "latest": list(db[fb.FEEDBACK].aggregate([
            {"$unwind": "$reviews"}, {"$sort": {"reviews.date": -1}}, {"$limit": 6},
            {"$project": {"_id": 0, "name": "$core.passenger_name", "flight": "$core.flight_number",
                          "route": "$core.route", "cabin": "$core.cabin", "likes": "$photo_likes",
                          "rating": "$reviews.rating", "comment": "$reviews.comment", "date": "$reviews.date"}}])),
        "routes": list(db[fb.FEEDBACK].aggregate([
            {"$unwind": "$reviews"},
            {"$group": {"_id": {"o": "$core.origin", "d": "$core.destination"}, "reviews": {"$sum": 1},
                        "avg": {"$avg": "$reviews.rating"}}}])),
    }


@st.cache_data(**CACHE)
def flight_docs_for(flight_id: int) -> list:
    return list(db[fb.FEEDBACK].find({"flight_id": flight_id}).sort("_id", 1))   # uses index flight_id_1


@st.cache_data(**CACHE)
def ticket_doc(ticket_id: int) -> dict:
    return db[fb.FEEDBACK].find_one({"_id": ticket_id})


@st.cache_data(**CACHE)
def passenger_history(passenger_id: int) -> list:
    return fb.passenger_feedback(db, passenger_id)     # uses index passenger_id_1_booking_id_1


@st.cache_data(**CACHE)
def bag_events(booking_id: int) -> list:
    return list(db[fb.BAGGAGE].find({"booking_id": booking_id}, {"_id": 0}).sort("timestamp", 1))


def refresh() -> None:
    """Drop this page's cached reads after a write (only page 3's caches, not other pages')."""
    for f in (snapshot, flight_docs_for, ticket_doc, passenger_history, bag_events):
        f.clear()


try:
    mongo_ok()
except Exception as exc:  # network access list, wrong password, cluster paused ...
    st.error(f"Could not reach MongoDB Atlas ({exc.__class__.__name__}). Check the connection string and that "
             "Atlas → Network Access allows this app.")
    st.stop()


def local(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(BAHRAIN).strftime("%d %b %Y %H:%M")


def flash(key: str, kind: str, text: str) -> None:
    st.session_state[key] = (kind, text)


def show_flash(key: str) -> None:
    if key in st.session_state:
        kind, text = st.session_state.pop(key)
        getattr(st, kind)(text)


# ------------------------------------------------------------------------------------------
# KPIs
# ------------------------------------------------------------------------------------------
snap = snapshot()
n_docs = snap["n_docs"]
if n_docs == 0:
    st.warning("passenger_feedback is empty. Run Flow 2 below (or `python mongodb/01_import_from_postgres.py`), "
               "then Flow 3 (`python mongodb/02_extend_in_mongodb.py`).")

totals = snap["totals"]
avg = totals["rating_sum"] / totals["reviews"] if totals["reviews"] else None
bags = pd.DataFrame(snap["bags"], columns=["status", "bags", "events"])
n_bags = int(bags["bags"].sum())
n_lost = int(bags.loc[bags["status"] == "LOST", "bags"].sum())
ui.kpi_row([
    ui.Kpi("Tickets in MongoDB", f"{n_docs:,}", "one document per mainline ticket (Flow 2)", "🎫"),
    ui.Kpi("Reviews", f"{totals['reviews']:,}", "embedded in reviews[] (Flow 3)", "💬", accent="teal"),
    ui.Kpi("Average rating", f"{avg:.2f} ★" if avg else "—", "across all reviews, out of 5", "⭐"),
    ui.Kpi("Photo likes", f"{totals['likes']:,}", "photo_likes counters (Flow 3)", "👍", accent="teal"),
    ui.Kpi("Bags tracked", f"{n_bags:,}", f"{n_lost} lost · {snap['n_events']:,} scan events", "🧳"),
])

docs = snap["docs"]
if not docs:
    st.stop()

# the three aggregation pipelines, run once and used by the insights below and the charts in section 3
per_flight = pd.DataFrame(snap["per_flight"])
by_delay = pd.DataFrame(snap["by_delay"])
rated = per_flight[per_flight["review_count"] > 0].copy() if not per_flight.empty else per_flight
if not rated.empty:
    rated["label"] = rated["flight_number"] + "  " + rated["route"] + "  (#" + rated["flight_id"].astype(str) + ")"


def insight(col, key: str, icon: str, title: str, text: str) -> None:
    with col, ui.card_container(key):
        st.markdown(f"<div style='font-size:13px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;"
                    f"color:{ui.MUTED}'>{icon}&nbsp; {title}</div>"
                    f"<div style='font-size:15.5px;line-height:1.5;margin-top:6px;color:{ui.NAVY}'>{text}</div>",
                    unsafe_allow_html=True)


i1, i2, i3 = st.columns(3, gap="medium")
if len(by_delay) >= 2:
    first, last = by_delay.iloc[0], by_delay.iloc[-1]
    insight(i1, "ins_delay", "⏱️", "Delays hurt ratings",
            f"On-time flights average <b>{first['avg_rating']:.2f} ★</b>, flights {last['delay_band'].lower()} "
            f"only <b>{last['avg_rating']:.2f} ★</b>.")
else:
    insight(i1, "ins_delay", "⏱️", "Delays and ratings", "Not enough reviews yet to compare delay bands.")
if not rated.empty:
    best = rated[rated["review_count"] >= 2].sort_values("avg_rating", ascending=False)
    best = (best if not best.empty else rated.sort_values("avg_rating", ascending=False)).iloc[0]
    insight(i2, "ins_best", "🏆", "Best-rated flight",
            f"<b>{best['flight_number']} {best['route']}</b> with <b>{best['avg_rating']:.2f} ★</b> from "
            f"{int(best['review_count'])} reviews, out of {len(rated)} reviewed flights.")
else:
    insight(i2, "ins_best", "🏆", "Best-rated flight", "No reviews yet.")
if n_bags:
    insight(i3, "ins_bags", "🧳", "Baggage handling",
            f"<b>{int(bags.loc[bags['status'].isin(['CLAIMED', 'DELIVERED']), 'bags'].sum())} of {n_bags}</b> "
            f"bags were claimed or delivered; <b>{n_lost}</b> ({n_lost / n_bags:.1%}) are still marked lost.")
else:
    insight(i3, "ins_bags", "🧳", "Baggage handling", "No baggage events yet (Flow 3).")

# ------------------------------------------------------------------------------------------
# Page-3 styling (scoped "fb-" classes, same design tokens as dashboard/ui.py)
# ------------------------------------------------------------------------------------------
GOOD, WARN, BAD = (ui.STATUS[k][0] for k in ("good", "warn", "bad"))
st.markdown(f"""<style>
.fb-stars {{ display:flex; flex-direction:column; gap:9px; margin-top:4px; }}
.fb-star-row {{ display:grid; grid-template-columns:44px 1fr 36px; align-items:center; gap:10px;
  font-size:13.5px; color:{ui.NAVY}; }}
.fb-star-row b {{ color:{ui.GOLD}; }}
.fb-star-track {{ height:10px; border-radius:6px; background:#EEF2F7; overflow:hidden; }}
.fb-star-fill {{ height:100%; border-radius:6px; background:linear-gradient(90deg,{ui.GOLD},{ui.MAINLINE}); }}
.fb-star-n {{ text-align:right; color:{ui.MUTED}; font-variant-numeric:tabular-nums; }}
.fb-big {{ display:flex; align-items:baseline; gap:10px; margin:2px 0 10px; }}
.fb-big span:first-child {{ font-size:40px; font-weight:800; color:{ui.NAVY}; line-height:1; }}
.fb-big span:last-child {{ color:{ui.GOLD}; font-size:20px; letter-spacing:2px; }}
.fb-feed {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:14px; }}
.fb-review {{ background:{ui.CARD}; border:1px solid {ui.LINE}; border-radius:14px; padding:16px 18px;
  box-shadow:0 1px 2px rgba(11,31,58,.04),0 6px 18px rgba(11,31,58,.06); }}
.fb-review__head {{ display:flex; align-items:center; gap:12px; }}
.fb-avatar {{ width:40px; height:40px; border-radius:50%; display:flex; align-items:center; justify-content:center;
  font-weight:800; color:#fff; background:linear-gradient(135deg,{ui.BLUE},{ui.REGIONAL}); flex:none; }}
.fb-review__name {{ font-weight:700; color:{ui.NAVY}; font-size:14.5px; }}
.fb-review__meta {{ color:{ui.MUTED}; font-size:12.5px; }}
.fb-review__stars {{ color:{ui.GOLD}; letter-spacing:1px; margin:10px 0 4px; font-size:15px; }}
.fb-review__stars i {{ color:#D6DEE9; font-style:normal; }}
.fb-review__text {{ color:{ui.NAVY}; font-size:14px; line-height:1.5; min-height:42px; }}
.fb-review__foot {{ display:flex; justify-content:space-between; color:{ui.MUTED}; font-size:12.5px; margin-top:10px; }}
.fb-journey {{ display:flex; flex-direction:column; gap:18px; }}
.fb-bag__tag {{ font-weight:700; color:{ui.NAVY}; font-size:14px; margin-bottom:10px; }}
.fb-steps {{ display:flex; align-items:flex-start; overflow-x:auto; padding-bottom:4px; }}
.fb-step {{ flex:1; min-width:112px; text-align:center; position:relative; }}
.fb-step:not(:last-child)::after {{ content:""; position:absolute; top:11px; left:calc(50% + 14px);
  right:calc(-50% + 14px); height:3px; border-radius:2px; background:{ui.LINE}; }}
.fb-dot {{ width:24px; height:24px; border-radius:50%; margin:0 auto 6px; display:flex; align-items:center;
  justify-content:center; color:#fff; font-size:12px; font-weight:800; box-shadow:0 0 0 4px #fff; position:relative;
  z-index:1; }}
.fb-step__label {{ font-weight:700; font-size:12.5px; color:{ui.NAVY}; }}
.fb-step__meta {{ font-size:11.5px; color:{ui.MUTED}; }}
.fb-idx {{ width:100%; border-collapse:collapse; font-size:13.5px; color:{ui.NAVY}; }}
.fb-idx th {{ text-align:left; font-size:12px; text-transform:uppercase; letter-spacing:.05em; color:{ui.MUTED};
  padding:8px 10px; border-bottom:1px solid {ui.LINE}; }}
.fb-idx td {{ padding:10px; border-bottom:1px solid {ui.LINE}; vertical-align:top; line-height:1.45; }}
.fb-idx td:last-child {{ width:46%; }}
.fb-idx tr:last-child td {{ border-bottom:none; }}
.fb-idx code {{ white-space:nowrap; }}
</style>""", unsafe_allow_html=True)

RATING_COLOR = alt.Scale(domain=[1, 3, 5], range=[BAD, WARN, GOOD])
BAG_COLOR = {"CLAIMED": GOOD, "DELIVERED": ui.REGIONAL, "LOST": BAD}
STARS = alt.Axis(values=[0, 1, 2, 3, 4, 5], format="d", grid=True)
AIRPORTS = {  # lon, lat, city (the airports in the mainline network)
    "BAH": (50.63, 26.27, "Manama"), "DXB": (55.36, 25.25, "Dubai"), "DOH": (51.61, 25.27, "Doha"),
    "RUH": (46.70, 24.96, "Riyadh"), "JED": (39.16, 21.68, "Jeddah"), "KWI": (47.97, 29.24, "Kuwait"),
    "MCT": (58.28, 23.59, "Muscat"), "LHR": (-0.45, 51.47, "London"), "CDG": (2.55, 49.01, "Paris"),
    "IST": (28.74, 41.26, "Istanbul"), "CAI": (31.41, 30.12, "Cairo"), "BOM": (72.87, 19.09, "Mumbai"),
}


def chart_title(question: str, pipeline: str, caption: str) -> None:
    st.markdown(f"**{question}**  \n`{pipeline}` · {caption}")


def stars_html(rating: int) -> str:
    return "★" * rating + f"<i>{'★' * (5 - rating)}</i>"


def ago(value) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    days = (dt.datetime.now(dt.timezone.utc) - value).days
    return "today" if days < 1 else "yesterday" if days < 2 else f"{days} days ago" if days < 60 \
        else local(value)[:11]


def rating_rgb(value: float) -> list[int]:
    """1 ★ red → 3 ★ amber → 5 ★ green, as RGB for the map arcs."""
    stops = [(1, (179, 38, 30)), (3, (194, 132, 26)), (5, (30, 127, 74))]
    value = min(max(value, 1), 5)
    (a, ca), (b, cb) = (stops[0], stops[1]) if value <= 3 else (stops[1], stops[2])
    t = (value - a) / (b - a)
    return [round(ca[i] + (cb[i] - ca[i]) * t) for i in range(3)] + [175]


tab_overview, tab_reviews, tab_bags, tab_compare, tab_manage = st.tabs(
    ["✈️ Overview", "💬 Reviews", "🧳 Baggage", "🔀 PostgreSQL ↔ MongoDB", "🛠️ Manage data"])

# ------------------------------------------------------------------------------------------
# Tab 1 · Overview: route map, star distribution, the rating pipelines
# ------------------------------------------------------------------------------------------
with tab_overview:
    m1, m2 = st.columns([3, 2], gap="medium")
    with m1, ui.card_container("map"):
        chart_title("How is each route rated?", "aggregate · $unwind reviews → $group by route",
                    "arc colour = average rating")
        routes = [r for r in snap["routes"] if r["_id"]["o"] in AIRPORTS and r["_id"]["d"] in AIRPORTS]
        if not routes:
            st.info("No reviews yet.")
        else:
            arcs = pd.DataFrame([{
                "route": f"{r['_id']['o']} → {r['_id']['d']}", "reviews": r["reviews"], "avg": round(r["avg"], 2),
                "from": list(AIRPORTS[r["_id"]["o"]][:2]), "to": list(AIRPORTS[r["_id"]["d"]][:2]),
                "color": rating_rgb(r["avg"]), "width": 1.5 + r["reviews"] * 0.45} for r in routes])
            used = sorted({c for r in routes for c in (r["_id"]["o"], r["_id"]["d"])})
            nudge = {"BAH": [-4, -16], "DOH": [6, 15], "DXB": [22, -6], "KWI": [-4, -15], "RUH": [-2, 16]}
            ports = pd.DataFrame([{"code": c, "city": AIRPORTS[c][2], "pos": list(AIRPORTS[c][:2]),
                                   "offset": nudge.get(c, [0, -16])} for c in used])
            st.pydeck_chart(pdk.Deck(
                layers=[
                    pdk.Layer("ArcLayer", arcs, get_source_position="from", get_target_position="to",
                              get_source_color="color", get_target_color="color", get_width="width",
                              get_height=0.3, pickable=True, auto_highlight=True),
                    pdk.Layer("ScatterplotLayer", ports, get_position="pos", get_radius=38000,
                              get_fill_color=[11, 31, 58, 230], get_line_color=[255, 255, 255],
                              line_width_min_pixels=2, stroked=True, pickable=False),
                    pdk.Layer("TextLayer", ports, get_position="pos", get_text="code", get_size=12,
                              get_color=[11, 31, 58], get_pixel_offset="offset", font_weight=700,
                              background=True, get_background_color=[255, 255, 255, 235],
                              background_padding=[4, 2, 4, 2]),
                ],
                initial_view_state=pdk.ViewState(latitude=34, longitude=37, zoom=2.1, pitch=35),
                map_provider="carto", map_style="light",
                tooltip={"text": "{route}\n{avg} ★ from {reviews} review(s)"}), height=360)
            st.caption("Bahrain (BAH) is the hub · thicker arc = more reviews · hover an arc for its numbers")
    with m2, ui.card_container("stars"):
        chart_title("How do passengers rate us?", "aggregate · $unwind reviews → $group by rating",
                    "all reviews")
        counts = snap["stars"]
        total = sum(counts.values())
        if not total:
            st.info("No reviews yet.")
        else:
            rows = "".join(
                f'<div class="fb-star-row"><span><b>{s} ★</b></span><div class="fb-star-track">'
                f'<div class="fb-star-fill" style="width:{counts.get(s, 0) / total * 100:.1f}%"></div></div>'
                f'<span class="fb-star-n">{counts.get(s, 0)}</span></div>' for s in (5, 4, 3, 2, 1))
            st.markdown(f'<div class="fb-big"><span>{avg:.2f}</span><span>{"★" * round(avg)}</span></div>'
                        f'<div style="color:{ui.MUTED};font-size:13px;margin:-6px 0 12px">{total} reviews · '
                        f'{sum(counts.get(s, 0) for s in (4, 5)) / total:.0%} rate 4 ★ or more</div>'
                        f'<div class="fb-stars">{rows}</div>', unsafe_allow_html=True)

    c1, c2 = st.columns([2, 3], gap="medium")
    with c1, ui.card_container("agg_delay"):
        chart_title("Does a delay hurt the rating?", "RATING_BY_DELAY", "reviews by departure delay ($bucket)")
        if by_delay.empty:
            st.info("No reviews yet.")
        else:
            base = alt.Chart(by_delay).encode(
                y=alt.Y("delay_band:N", title=None, sort=None, axis=alt.Axis(labelLimit=220, labelFontSize=12)),
                x=alt.X("avg_rating:Q", title="Average rating (★)", scale=alt.Scale(domain=[0, 5.4]), axis=STARS))
            bars = base.mark_bar(cornerRadiusTopRight=5, cornerRadiusBottomRight=5, height=28).encode(
                color=alt.Color("avg_rating:Q", scale=RATING_COLOR, legend=None),
                tooltip=[alt.Tooltip("delay_band:N", title="Delay"), alt.Tooltip("reviews:Q", title="Reviews"),
                         alt.Tooltip("avg_rating:Q", title="Average", format=".2f")])
            text = base.mark_text(align="left", dx=6, color=ui.NAVY, fontWeight="bold").encode(
                text=alt.Text("avg_rating:Q", format=".2f"))
            st.altair_chart((bars + text).properties(height=300), width="stretch")
    with c2, ui.card_container("agg_flight"):
        chart_title("Which flights do passengers rate best?", "RATING_PER_FLIGHT",
                    "the per-flight values Flow 4 writes to mainline_carrier.flight")
        if rated.empty:
            st.info("No reviews yet.")
        else:
            top = rated.sort_values(["review_count", "avg_rating"], ascending=False).head(10)
            base = alt.Chart(top).encode(
                y=alt.Y("label:N", sort="-x", title=None, axis=alt.Axis(labelLimit=260, labelFontSize=12)),
                x=alt.X("avg_rating:Q", title="Average rating (★)", scale=alt.Scale(domain=[0, 5.4]), axis=STARS))
            st.altair_chart((base.mark_bar(cornerRadiusTopRight=5, cornerRadiusBottomRight=5).encode(
                color=alt.Color("avg_rating:Q", scale=RATING_COLOR, legend=None),
                tooltip=[alt.Tooltip("label:N", title="Flight"), alt.Tooltip("review_count:Q", title="Reviews"),
                         alt.Tooltip("avg_rating:Q", title="Average", format=".2f"),
                         alt.Tooltip("photo_like_total:Q", title="Photo likes")])
                + base.mark_text(align="left", dx=6, color=ui.NAVY).encode(
                    text=alt.Text("review_count:Q", format="d"))).properties(height=300), width="stretch")
            st.caption("Top 10 flights by number of reviews · colour = average rating (red 1 ★ → green 5 ★) · "
                       "number = reviews")

# ------------------------------------------------------------------------------------------
# Tab 2 · Reviews: newest reviews feed + the feedback form (CRUD on the extended documents)
# ------------------------------------------------------------------------------------------
with tab_reviews:
    ui.section("Latest reviews", "The newest entries in reviews[], straight from MongoDB", icon="🗨️")
    if snap["latest"]:
        cards = "".join(
            f'<div class="fb-review"><div class="fb-review__head">'
            f'<div class="fb-avatar">{ui._e(r["name"][:1])}</div><div>'
            f'<div class="fb-review__name">{ui._e(r["name"])}</div>'
            f'<div class="fb-review__meta">✈ {ui._e(r["flight"])} · {ui._e(r["route"])} · {ui._e(r["cabin"])}</div>'
            f'</div></div><div class="fb-review__stars">{stars_html(int(r["rating"]))}</div>'
            f'<div class="fb-review__text">{ui._e(r["comment"])}</div>'
            f'<div class="fb-review__foot"><span>👍 {r.get("likes") or 0} photo likes</span>'
            f'<span>{ago(r["date"])}</span></div></div>' for r in snap["latest"])
        st.markdown(f'<div class="fb-feed">{cards}</div>', unsafe_allow_html=True)
    else:
        st.info("No reviews yet: write the first one below.")

    ui.section("Passenger feedback form",
               "Write a review or like a photo: MongoDB is updated at once and every count on the page follows",
               icon="📝")
    reviewable = [d for d in docs if fb.can_review(d)]
    show_flash("fb_msg")
    if not reviewable:
        st.info("No passenger has flown yet on the imported flights.")
    else:
        labels = {d["_id"]: f"{d['core']['passenger_name']}  ·  {d['core']['flight_number']} {d['core']['route']}"
                            f"  ·  ticket {d['_id']}" for d in reviewable}
        left, right = st.columns([3, 2], gap="large")
        with left, ui.card_container("form"):
            tid = st.selectbox("Passenger and flight (flown tickets only)", list(labels), format_func=labels.get,
                               key="fb_ticket")
            with st.form("review_form", clear_on_submit=True):
                rating = st.select_slider("Rating", options=[1, 2, 3, 4, 5], value=4,
                                          format_func=lambda r: "⭐" * r)
                comment = st.text_area("Comment", max_chars=500,
                                       placeholder="e.g. Friendly crew, but we waited 40 minutes at the gate.")
                if st.form_submit_button("Submit review", type="primary", icon=":material/send:"):
                    if not comment.strip():
                        st.warning("Please write a short comment.")
                    else:
                        before = len(db[fb.FEEDBACK].find_one({"_id": tid}, {"reviews": 1})["reviews"])
                        review = fb.add_review(db, tid, rating, comment)
                        refresh()
                        flash("fb_msg", "success", f"Review {review['review_id']} saved in MongoDB: this "
                                                   f"passenger's reviews went {before} → {before + 1}.")
                        st.rerun()
        with right, ui.card_container("likes"):
            doc = ticket_doc(tid)
            st.markdown(f"**{doc['core']['passenger_name']}**  ·  {doc['core']['flight_number']} "
                        f"{doc['core']['route']}")
            last = st.session_state.get("fb_like_before")
            ui.compare_row([("Photo likes", str(last[1]) if last and last[0] == tid else str(doc["photo_likes"]),
                             str(doc["photo_likes"]),
                             f"+{doc['photo_likes'] - last[1]}" if last and last[0] == tid else "")])
            if st.button("👍 Like this passenger's photo", key="fb_like", width="stretch"):
                st.session_state["fb_like_before"] = (tid, doc["photo_likes"])
                fb.like_photo(db, tid)
                refresh()
                st.rerun()
            history = passenger_history(doc["passenger_id"])
            st.caption(f"This passenger in MongoDB: {len(history)} ticket(s), "
                       f"{sum(len(h.get('reviews') or []) for h in history)} review(s), "
                       f"{sum(h.get('photo_likes', 0) for h in history)} photo likes")
            mine = [r for r in doc.get("reviews") or [] if r.get("source") == "dashboard"]
            if doc.get("reviews"):
                st.caption("Reviews on this document")
                st.dataframe(pd.DataFrame([{"rating": "⭐" * r["rating"], "comment": r["comment"],
                                            "written": local(r["date"]), "source": r.get("source", "")}
                                           for r in sorted(doc["reviews"], key=lambda r: r["date"], reverse=True)]),
                             hide_index=True, width="stretch")
            if mine:
                gone = st.selectbox("Delete a review written here", [r["review_id"] for r in mine],
                                    format_func=lambda i: next(f"{'⭐' * r['rating']} {r['comment'][:40]}"
                                                               for r in mine if r["review_id"] == i), key="fb_del")
                if st.button("Delete review", key="fb_delete", icon=":material/delete:"):
                    fb.delete_review(db, gone)
                    refresh()
                    flash("fb_msg", "info", "Review deleted from MongoDB ($pull).")
                    st.rerun()

# ------------------------------------------------------------------------------------------
# Tab 3 · Baggage: where the bags ended up + one booking's bag journey
# ------------------------------------------------------------------------------------------
STEP_COLOR = {"CHECKED_IN": ui.BLUE, "LOADED": ui.BLUE, "IN_TRANSIT": ui.REGIONAL, "ARRIVED": ui.REGIONAL,
              "DELAYED": WARN, "CLAIMED": GOOD, "DELIVERED": GOOD, "LOST": BAD}
STEP_ICON = {"CHECKED_IN": "✓", "LOADED": "↑", "IN_TRANSIT": "✈", "ARRIVED": "↓", "DELAYED": "!",
             "CLAIMED": "✓", "DELIVERED": "✓", "LOST": "✕"}
with tab_bags:
    b1, b2 = st.columns([2, 3], gap="medium")
    with b1, ui.card_container("agg_bags"):
        chart_title("Where did the bags end up?", "BAGGAGE_BY_STATUS", "latest scan of every bag")
        if bags.empty:
            st.info("No baggage events yet (Flow 3).")
        else:
            bag_chart = alt.Chart(bags).encode(
                y=alt.Y("status:N", title=None, sort="-x", axis=alt.Axis(labelFontSize=12)),
                x=alt.X("bags:Q", title="Bags", scale=alt.Scale(domain=[0, int(bags["bags"].max() * 1.15) + 1])))
            st.altair_chart((bag_chart.mark_bar(cornerRadiusTopRight=5, cornerRadiusBottomRight=5, height=28).encode(
                color=alt.Color("status:N", scale=alt.Scale(
                    domain=list(bags["status"]), range=[BAG_COLOR.get(s, ui.BEFORE) for s in bags["status"]]),
                    legend=None),
                tooltip=[alt.Tooltip("status:N", title="Status"), alt.Tooltip("bags:Q", title="Bags"),
                         alt.Tooltip("events:Q", title="Scan events")])
                + bag_chart.mark_text(align="left", dx=6, color=ui.NAVY, fontWeight="bold").encode(text="bags:Q"))
                .properties(height=220), width="stretch")
            st.caption(f"{n_bags} bags · {snap['n_events']} scan events in baggage_events · "
                       f"{n_lost} still lost")
    with b2, ui.card_container("bag_journey"):
        chart_title("Follow a bag", "baggage_events · index booking_id + timestamp",
                    "every scan of one booking's bags, in time order")
        booking_ids = snap["bag_bookings"]
        if not booking_ids:
            st.info("No baggage events yet (Flow 3).")
        else:
            lost_first = sorted(booking_ids, key=lambda b: b not in {e for e in snap.get("lost_bookings", [])})
            bid = st.selectbox("Booking", lost_first, key="fb_bag_booking")
            events = bag_events(bid)
            by_bag: dict[str, list] = {}
            for e in events:
                by_bag.setdefault(e["bag_tag"], []).append(e)
            journeys = "".join(
                f'<div><div class="fb-bag__tag">🧳 Bag {ui._e(tag)}</div><div class="fb-steps">' + "".join(
                    f'<div class="fb-step"><div class="fb-dot" style="background:{STEP_COLOR.get(e["status"], ui.BEFORE)}">'
                    f'{STEP_ICON.get(e["status"], "•")}</div>'
                    f'<div class="fb-step__label">{ui._e(e["status"].replace("_", " ").title())}</div>'
                    f'<div class="fb-step__meta">{ui._e(e["location"])} · {local(e["timestamp"])[:-6]}</div>'
                    f'<div class="fb-step__meta">{local(e["timestamp"])[-5:]}</div></div>' for e in steps)
                + "</div></div>" for tag, steps in by_bag.items())
            st.markdown(f'<div class="fb-journey">{journeys}</div>', unsafe_allow_html=True)

# ------------------------------------------------------------------------------------------
# Tab 4 · PostgreSQL ↔ MongoDB: imported and extended data, side by side
# ------------------------------------------------------------------------------------------
with tab_compare:
    ui.section("Imported and extended data, side by side",
               "🐘 = copied from PostgreSQL with the original IDs (Flow 2) · 🍃 = exists only in MongoDB (Flow 3)",
               icon="🔀")
    flights = {}
    for d in docs:
        c = d["core"]
        flights.setdefault(d["flight_id"], f"{c['flight_number']}  {c['route']}  ·  "
                                           f"{local(c['scheduled_departure'])}  ·  {c['flight_status'].title()}")
    flown = [fid for fid in flights if any(d["flight_id"] == fid and d.get("reviews") for d in docs)]
    with ui.card_container("side_by_side"):
        fid = st.selectbox("Flight", list(flights), format_func=lambda f: f"#{f}  {flights[f]}",
                           index=list(flights).index(flown[0]) if flown else 0, key="fb_flight")
        flight_docs = flight_docs_for(fid)
        rows = []
        for d in flight_docs:
            c, reviews = d["core"], d.get("reviews") or []
            latest = max(reviews, key=lambda r: r["date"]) if reviews else None
            rows.append({
                "🐘 ticket_id": d["ticket_id"], "🐘 booking_id": d["booking_id"],
                "🐘 passenger_id": d["passenger_id"], "🐘 flight_id": d["flight_id"],
                "🐘 passenger": c["passenger_name"], "🐘 booking": c["booking_reference"],
                "🐘 cabin": c["cabin"], "🐘 ticket status": c["ticket_status"],
                "🍃 reviews": len(reviews), "🍃 latest rating": latest["rating"] if latest else None,
                "🍃 latest comment": latest["comment"] if latest else "",
                "🍃 photo likes": d.get("photo_likes", 0),
            })
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                     column_config={"🍃 latest rating": st.column_config.NumberColumn(format="%d ⭐")},
                     column_order=["🐘 passenger", "🐘 ticket_id", "🐘 booking_id", "🐘 passenger_id", "🐘 flight_id",
                                   "🐘 booking", "🐘 cabin", "🐘 ticket status", "🍃 reviews", "🍃 latest rating",
                                   "🍃 latest comment", "🍃 photo likes"])
        with st.expander("Show one raw MongoDB document"):
            pick = st.selectbox("Ticket", [r["🐘 ticket_id"] for r in rows], key="fb_raw")
            st.json(next(d for d in flight_docs if d["_id"] == pick), expanded=2)

# ------------------------------------------------------------------------------------------
# Tab 5 · Manage data: Flow 4 (MongoDB -> PostgreSQL), Flow 2 (PostgreSQL -> MongoDB), indexes
# ------------------------------------------------------------------------------------------
with tab_manage:
    ui.section("Sync between the databases",
               "Flow 4 writes the aggregates into mainline_carrier.flight · Flow 2 imports new bookings", icon="🔁")
    show_flash("fb_sync")
    s1, s2 = st.columns(2, gap="medium")
    with s1, ui.card_container("flow4"):
        st.markdown("**Flow 4 · MongoDB → PostgreSQL**  \nreview_count, avg_rating and photo_like_total per flight, "
                    "written with the restricted `flow4_writer` login.")
        if st.button("Sync ratings to PostgreSQL", type="primary", icon=":material/sync:", key="fb_flow4"):
            try:
                with st.spinner("Aggregating in MongoDB and updating PostgreSQL…"), flow4_conn(write=True) as pg:
                    result = fb.sync_back(db, pg, log=lambda *_: None)
                st.session_state["fb_flow4_result"] = result
            except Exception as exc:
                flash("fb_sync", "error", f"Flow 4 failed: {exc}")
            st.rerun()
        result = st.session_state.get("fb_flow4_result")
        if result:
            ui.compare_row([("Flights updated in PostgreSQL", "—", str(result["updated"]),
                             f"{result['updated']} rows"),
                            ("Already up to date", "—", str(result["unchanged"]), "")])
            if result["changes"]:
                st.dataframe(pd.DataFrame([{
                    "flight_id": c["flight_id"],
                    "review_count": f"{c['before'][0]} → {c['review_count']}",
                    "avg_rating": f"{c['before'][1] if c['before'][1] is not None else 'NULL'} → "
                                  f"{c['avg_rating'] if c['avg_rating'] is not None else 'NULL'}",
                    "photo_like_total": f"{c['before'][2]} → {c['photo_like_total']}"} for c in result["changes"]]),
                    hide_index=True, width="stretch")
            st.caption("Next: Sync now on page 2 carries these columns into dim_flight (Flow 1).")
    with s2, ui.card_container("flow2"):
        st.markdown("**Flow 2 · PostgreSQL → MongoDB**  \nImports tickets that are not in MongoDB yet (for example a "
                    "booking made on page 1), keeping their IDs. Existing reviews and likes are never touched.")
        if st.button("Import new bookings", icon=":material/download:", key="fb_flow2"):
            try:
                with st.spinner("Reading PostgreSQL…"), flow4_conn() as pg:
                    rows_pg = fb.read_core_records(pg)
                stats = fb.import_core_records(db, rows_pg, log=lambda *_: None)
                fb.extend_documents(db, log=lambda *_: None)      # marks the new documents as extended
                refresh()
                flash("fb_sync", "success", f"Flow 2: {stats['inserted']} new documents, {stats['updated']} "
                                            f"refreshed ({stats['documents_before']} → {stats['documents_after']} "
                                            f"documents).")
            except Exception as exc:
                flash("fb_sync", "error", f"Flow 2 failed: {exc}")
            st.rerun()

    ui.section("Indexing strategy", "Created by mongodb/05_indexes.py · every index serves a query on this page",
               icon="⚡")
    with ui.card_container("indexes"):
        existing = snap["indexes"]
        body = "".join(
            f"<tr><td><code>{ui._e(c)}</code></td><td><code>{ui._e(name)}</code></td>"
            f"<td>{ui._e(', '.join(k for k, _ in keys))}</td>"
            f"<td>{ui.badge_html('created', 'good') if name in existing[c] else ui.badge_html('run 05_indexes.py', 'bad')}"
            f"</td><td>{ui._e(why)}</td></tr>"
            for c, specs in fb.INDEXES.items() for name, keys, why in specs)
        st.markdown(f'<table class="fb-idx"><thead><tr><th>Collection</th><th>Index</th><th>Keys</th><th>Status</th>'
                    f'<th>Query it serves</th></tr></thead><tbody>{body}</tbody></table>', unsafe_allow_html=True)

ui.footer()

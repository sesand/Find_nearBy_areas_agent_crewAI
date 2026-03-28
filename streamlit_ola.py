import os
import json
import hashlib
import urllib.parse
import datetime as dt
from datetime import timedelta, datetime
from dataclasses import dataclass
from typing import Dict, Any, List, Optional, Tuple
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import pandas as pd
from sqlalchemy import create_engine, text
import streamlit as st
from math import radians, sin, cos, asin, sqrt
from dotenv import load_dotenv

# Optional map (Leaflet via OSM)
try:
    from streamlit_folium import st_folium
    import folium
    HAS_FOLIUM = True
except Exception:
    HAS_FOLIUM = False

# Scheduler
try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.date import DateTrigger
    HAS_SCHED = True
except Exception:
    HAS_SCHED = False

# ========= ENV / CONFIG =========
ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

st.set_page_config(page_title="Smart Rider Chooser", layout="wide")

OLAMAPS_API_KEY = os.getenv("OLAMAPS_API_KEY", "")
UBER_CLIENT_ID = os.getenv("UBER_CLIENT_ID", "").strip()
APP_TZ = ZoneInfo(os.getenv("APP_TZ", "Asia/Kolkata"))

if not OLAMAPS_API_KEY:
    st.error(f"OLAMAPS_API_KEY missing. Create {ENV_PATH} with OLAMAPS_API_KEY=... and run again.")
    st.stop()

DB_URL = "sqlite:///rides.db"
engine = create_engine(DB_URL)

# ========= DB BOOTSTRAP =========
with engine.begin() as conn:
    conn.execute(text("""
    CREATE TABLE IF NOT EXISTS ride_search_log(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts TEXT, pickup TEXT, dropoff TEXT,
      pickup_lat REAL, pickup_lng REAL, drop_lat REAL, drop_lng REAL,
      when_time TEXT, budget_max REAL,
      choice_provider TEXT, choice_product TEXT,
      est_price REAL, est_eta_sec INTEGER, note TEXT
    )"""))
    conn.execute(text("""
    CREATE TABLE IF NOT EXISTS ride_bookings(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts TEXT, provider TEXT, request_payload TEXT, response_payload TEXT
    )"""))

# ========= ROUTING / GEO =========
def geocode_ola(query: str) -> Optional[Tuple[float, float, str]]:
    if not query.strip():
        return None
    url = "https://api.olamaps.io/places/v1/geocode"
    params = {"address": query, "api_key": OLAMAPS_API_KEY}
    r = requests.get(url, params=params, timeout=12)
    r.raise_for_status()
    data = r.json()
    items = data.get("geocodingResults") or []
    if not items:
        return None
    item = items[0]
    lat = item["geometry"]["location"]["lat"]
    lng = item["geometry"]["location"]["lng"]
    addr = item.get("formatted_address", query)
    return lat, lng, addr

def haversine_km(a: Tuple[float,float], b: Tuple[float,float]) -> float:
    lat1, lon1 = a; lat2, lon2 = b
    R = 6371.0
    dlat = radians(lat2 - lat1)
    dlon = radians(lat2 - lon1)
    y = sin(dlat/2)**2 + cos(radians(lat1))*cos(radians(lat2))*sin(dlon/2)**2
    return 2 * R * asin(sqrt(y))

def get_directions_ola(pickup: Tuple[float,float], drop: Tuple[float,float]) -> Tuple[float, int, Optional[List[Tuple[float,float]]], Dict[str,Any]]:
    """Return (distance_km, duration_sec, polyline_points, raw_json). Falls back to haversine."""
    lat1, lng1 = pickup; lat2, lng2 = drop
    url = "https://api.olamaps.io/routing/v1/directions"
    params = {
        "origin": f"{lat1},{lng1}",
        "destination": f"{lat2},{lng2}",
        "overview": "full",
        "steps": "false",
        "traffic_metadata": "true",
        "api_key": OLAMAPS_API_KEY,
    }
    try:
        r = requests.get(url, params=params, timeout=15)
        r.raise_for_status()
        data = r.json()

        distance_m, duration_s, poly_pts = None, None, None
        route = None
        if isinstance(data, dict) and data.get("routes"):
            route = data["routes"][0]

        if route:
            distance_m = route.get("distance") or route.get("distance_meters")
            duration_s = route.get("duration") or route.get("duration_seconds")
            if (distance_m is None or duration_s is None) and "legs" in route:
                dm = 0; ds = 0
                for leg in route["legs"]:
                    if isinstance(leg, dict):
                        d_leg = leg.get("distance")
                        t_leg = leg.get("duration")
                        if d_leg is None and isinstance(leg.get("distance"), dict):
                            d_leg = leg["distance"].get("value")
                        if t_leg is None and isinstance(leg.get("duration"), dict):
                            t_leg = leg["duration"].get("value")
                        dm += (d_leg or 0); ds += (t_leg or 0)
                distance_m = distance_m or (dm if dm > 0 else None)
                duration_s = duration_s or (ds if ds > 0 else None)

            geom = route.get("geometry")
            if isinstance(geom, dict) and "coordinates" in geom:
                coords = geom["coordinates"]  # [[lng,lat],...]
                poly_pts = [(lat, lng) for lng, lat in coords]

        if distance_m is None:
            distance_km = haversine_km(pickup, drop)
            distance_m = distance_km * 1000
        if duration_s is None:
            duration_s = int((distance_m / 1000) / 25 * 3600)  # ~25 km/h fallback

        return round(distance_m/1000, 2), int(duration_s), poly_pts, data

    except Exception:
        distance_km = haversine_km(pickup, drop)
        est_sec = int(distance_km / 25 * 3600)
        return round(distance_km, 2), est_sec, None, {"fallback": "haversine"}

def estimate_via_route(origin: dict, dest: dict) -> Dict[str, Any]:
    """Return route dict: distance_km, eta_min (drive), poly_pts, raw."""
    km, sec, poly, raw = get_directions_ola((origin["lat"], origin["lng"]), (dest["lat"], dest["lng"]))
    return {"distance_km": km, "eta_min": int((sec or 0) / 60), "poly_pts": poly, "raw": raw}

def _fmt_hhmm(minutes: int) -> str:
    h = minutes // 60
    m = minutes % 60
    return f"{h}h {m:02d}m" if h else f"{m}m"

# ========= YOUR PRICING / CATALOG =========
def provider_catalog() -> List[dict]:
    return [
        # Uber
        {"provider": "uber", "vehicle": "bike",        "base": 25, "per_km": 9.0,  "pickup_eta_guess_min": 6},
        {"provider": "uber", "vehicle": "auto",        "base": 35, "per_km": 10.0, "pickup_eta_guess_min": 6},
        {"provider": "uber", "vehicle": "cab economy", "base": 45, "per_km": 13.0, "pickup_eta_guess_min": 7},
        {"provider": "uber", "vehicle": "auto plus",   "base": 45, "per_km": 12.0, "pickup_eta_guess_min": 7},
        {"provider": "uber", "vehicle": "cab premium", "base": 70, "per_km": 18.0, "pickup_eta_guess_min": 9},
        # Ola
        {"provider": "ola",  "vehicle": "bike",        "base": 20, "per_km": 8.5,  "pickup_eta_guess_min": 5},
        {"provider": "ola",  "vehicle": "auto",        "base": 30, "per_km": 9.5,  "pickup_eta_guess_min": 5},
        {"provider": "ola",  "vehicle": "cab economy", "base": 40, "per_km": 12.0, "pickup_eta_guess_min": 6},
        {"provider": "ola",  "vehicle": "auto plus",   "base": 42, "per_km": 11.5, "pickup_eta_guess_min": 6},
        {"provider": "ola",  "vehicle": "cab premium", "base": 65, "per_km": 17.0, "pickup_eta_guess_min": 8},
    ]

def price_inr(km: float, base: float, per_km: float) -> int:
    surge = 1.0  # hook for future
    return int(round((base + km * per_km) * surge))

def uber_build_deeplink(origin: dict, dest: dict, client_id: str = "") -> str:
    base = "https://m.uber.com/ul/"
    q = {
        "action": "setPickup",
        "pickup[latitude]": f"{origin['lat']}",
        "pickup[longitude]": f"{origin['lng']}",
        "dropoff[latitude]": f"{dest['lat']}",
        "dropoff[longitude]": f"{dest['lng']}",
    }
    if client_id:
        q["client_id"] = client_id
    return f"{base}?{urllib.parse.urlencode(q)}"

def ola_build_deeplink(origin: dict, dest: dict) -> str:
    base = "https://olawebcdn.com/app/locator"
    q = {
        "lat": f"{origin['lat']}",
        "lng": f"{origin['lng']}",
        "drop_lat": f"{dest['lat']}",
        "drop_lng": f"{dest['lng']}",
    }
    return f"{base}?{urllib.parse.urlencode(q)}"

def availability_guess(vehicle: str, km: float) -> bool:
    if vehicle == "bike":
        return km <= 15
    if vehicle in ("auto", "auto plus"):
        return km <= 20
    if vehicle in ("cab economy", "cab premium"):
        return km <= 200
    return True

def evaluate_catalog(origin: dict, dest: dict, desired_pickup_dt: datetime, budget: int = 0) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    est = estimate_via_route(origin, dest)
    km = est["distance_km"]
    trip_eta = est["eta_min"]

    rows = []
    for item in provider_catalog():
        est_price = price_inr(km, item["base"], item["per_km"])
        avail = availability_guess(item["vehicle"], km)
        link = uber_build_deeplink(origin, dest, client_id=UBER_CLIENT_ID) if item["provider"] == "uber" \
               else ola_build_deeplink(origin, dest)
        arrive_by_dt = desired_pickup_dt + timedelta(minutes=trip_eta)
        total_time_min = item["pickup_eta_guess_min"] + trip_eta

        rows.append({
            "Provider": item["provider"].title(),
            "Vehicle": item["vehicle"].title(),
            "Distance (km)": km,
            "Trip ETA (min)": trip_eta,
            "Trip Time": _fmt_hhmm(trip_eta),
            "Pickup ETA (min)": item["pickup_eta_guess_min"],
            "Total Time (min)": total_time_min,
            "Arrive By": arrive_by_dt.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"),
            "Est. Price (₹)": est_price,
            "Available": avail,
            "Within Budget": (budget == 0) or (est_price <= budget),
            "Action": link,
        })

    df = pd.DataFrame(rows)
    df = df.sort_values(
        by=["Available", "Within Budget", "Est. Price (₹)"],
        ascending=[False, True, True]
    ).reset_index(drop=True)
    return df, est  # also return overall est for summary

def pick_best_option(df: pd.DataFrame) -> Optional[dict]:
    available = df[df["Available"] == True]
    if available.empty:
        return None
    best = available.sort_values(
        by=["Within Budget", "Est. Price (₹)", "Pickup ETA (min)"],
        ascending=[False, True, True]
    ).iloc[0]
    return best.to_dict()

def mock_receipt(origin: dict, dest: dict, provider: str, vehicle: str, rider: str, phone: str) -> dict:
    seed = f"{origin['lat']},{origin['lng']}|{dest['lat']},{dest['lng']}|{provider}|{vehicle}|{rider}|{phone}"
    trip_id = hashlib.sha1(seed.encode()).hexdigest()[:12]
    est = estimate_via_route(origin, dest)
    return {"trip_id": trip_id, "provider": provider, "vehicle": vehicle, **est}

# ---------------- Scheduler ----------------
if HAS_SCHED:
    scheduler = BackgroundScheduler(timezone=str(APP_TZ))
    scheduler.start()
else:
    scheduler = None

def schedule_auto_action(job: dict, trigger_dt_local: datetime):
    if not HAS_SCHED:
        st.warning("Scheduler not installed; run `pip install apscheduler` to enable.")
        return
    trigger = DateTrigger(run_date=trigger_dt_local)

    def _runner():
        df, _ = evaluate_catalog(job["origin"], job["dest"], desired_pickup_dt=job["desired_dt"], budget=job["budget"])
        best = pick_best_option(df)
        if not best:
            print("[NO OPTION AVAILABLE]", json.dumps({
                "message": "No available options at trigger time.",
                "pickup": job["origin"], "drop": job["dest"]
            }, ensure_ascii=False))
            return
        if job["budget"] > 0 and best["Est. Price (₹)"] > job["budget"]:
            min_workable = int(df[df["Available"] == True]["Est. Price (₹)"].min())
            print("[BUDGET TOO LOW AT TRIGGER]", json.dumps({
                "minimum_workable_budget": min_workable,
                "best_option_price": int(best["Est. Price (₹)"]),
            }, ensure_ascii=False))
            return
        if job["mode"] == "mock":
            receipt = mock_receipt(job["origin"], job["dest"], best["Provider"], best["Vehicle"], job["rider_name"], job["rider_phone"])
            print("[MOCK BOOKED]", json.dumps({"pickup": job["origin"], "drop": job["dest"], **receipt}, ensure_ascii=False))
        else:
            print("[READY TO CONFIRM]", json.dumps({
                "provider": best["Provider"],
                "vehicle": best["Vehicle"],
                "link": best["Action"],
                "pickup_eta_guess_min": int(best["Pickup ETA (min)"]),
                "est_price_inr": int(best["Est. Price (₹)"]),
            }, ensure_ascii=False))
    scheduler.add_job(_runner, trigger=trigger)

# ========= UI =========
st.title("Automatic rider search and smart chooser")

with st.form("ride"):
    col1, col2 = st.columns(2)
    with col1:
        pickup_text = st.text_input("Pickup", "Chennai Central")
        when_choice = st.selectbox("When", ["Now", "Schedule time"])
        budget_max = st.number_input("Budget cap (₹, 0 = no cap)", min_value=0, value=0, step=50)
    with col2:
        drop_text = st.text_input("Drop", "Chennai Airport")
        _default_dt = dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=6)
        date_val = st.date_input("Pick date", value=_default_dt.date())
        time_val = st.time_input("Pick time", value=_default_dt.time())
        schedule_dt = dt.datetime.combine(date_val, time_val).replace(tzinfo=APP_TZ)

    provider_filter = st.multiselect(
        "Filter providers/vehicles (optional)",
        [f"{c['provider'].title()} • {c['vehicle'].title()}" for c in provider_catalog()],
        default=[]
    )

    rider_name = st.text_input("Rider name (for mock receipt)", "")
    rider_phone = st.text_input("Rider phone (for mock receipt)", "")

    go = st.form_submit_button("Search")

if go:
    with st.spinner("Finding route and evaluating options…"):
        pu = geocode_ola(pickup_text)
        do = geocode_ola(drop_text)
        if not pu or not do:
            st.error("Could not geocode pickup or drop")
            st.stop()

        plat, plng, paddr = pu
        dlat, dlng, daddr = do

        origin = {"lat": plat, "lng": plng}
        dest = {"lat": dlat, "lng": dlng}

        # desired pickup datetime:
        if when_choice == "Now":
            desired_pickup_dt = dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=6)  # generic guess
        else:
            desired_pickup_dt = schedule_dt

        df, est = evaluate_catalog(origin, dest, desired_pickup_dt=desired_pickup_dt, budget=budget_max)

        # optional filter
        if provider_filter:
            mask = df.apply(lambda r: f"{r['Provider']} • {r['Vehicle']}" in provider_filter, axis=1)
            df = df[mask].reset_index(drop=True)

        best = pick_best_option(df)
        if best is None:
            st.warning("No available options for this route based on the availability rules.")
        else:
            # Persist for reruns
            st.session_state["result"] = {
                "pickup": {"lat": plat, "lng": plng, "addr": paddr},
                "drop": {"lat": dlat, "lng": dlng, "addr": daddr},
                "route": est,
                "table": df.to_dict(orient="list"),
                "best": best,
                "when_choice": when_choice,
                "desired_pickup_dt": desired_pickup_dt.isoformat(),
                "budget": budget_max
            }

# ========= RESULTS =========
if "result" in st.session_state:
    R = st.session_state["result"]
    route = R["route"]
    df = pd.DataFrame(R["table"])
    best = R["best"]
    desired_pickup_dt = dt.datetime.fromisoformat(R["desired_pickup_dt"])

    # Header
    st.markdown(f"### From: **{R['pickup']['addr']}** → To: **{R['drop']['addr']}**")

    # Budget warning
    if R["budget"] and int(best["Est. Price (₹)"]) > int(R["budget"]):
        over = int(best["Est. Price (₹)"]) - int(R["budget"])
        st.warning(f"No option met the budget ₹{R['budget']}. Showing the best available (over by ₹{over}).")

    # Estimates table
    with st.expander("All options", expanded=True):
        st.dataframe(df, use_container_width=True)

    # Best card
    st.success(
        f"Best: {best['Provider']} • {best['Vehicle']} • "
        f"₹{int(best['Est. Price (₹)'])} • "
        f"Pickup ETA ~{int(best['Pickup ETA (min)'])} min • "
        f"Trip {route['distance_km']} km ≈ {route['eta_min']} min"
    )

    # Action links
    plat, plng = R["pickup"]["lat"], R["pickup"]["lng"]
    dlat, dlng = R["drop"]["lat"], R["drop"]["lng"]
    gmaps_link = f"https://www.google.com/maps/dir/?api=1&origin={plat},{plng}&destination={dlat},{dlng}&travelmode=driving"
    st.markdown(f"[Open in Google Maps →]({gmaps_link})  |  [Open {best['Provider']} →]({best['Action']})")

    # Map
    if HAS_FOLIUM:
        mid_lat = (plat + dlat) / 2; mid_lng = (plng + dlng) / 2
        m = folium.Map(location=[mid_lat, mid_lng], zoom_start=12, tiles="OpenStreetMap")
        folium.Marker([plat, plng], tooltip=R["pickup"]["addr"]).add_to(m)
        folium.Marker([dlat, dlng], tooltip=R["drop"]["addr"]).add_to(m)
        poly_pts = route.get("poly_pts")
        if poly_pts:
            folium.PolyLine(poly_pts, weight=6, opacity=0.85).add_to(m)
        else:
            folium.PolyLine([[plat, plng], [dlat, dlng]], weight=4, opacity=0.6).add_to(m)
        st_folium(m, width=None, height=420)

    # Trip summary
    pickup_eta_guess = int(best["Pickup ETA (min)"])
    pickup_time = (dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=pickup_eta_guess)) if R["when_choice"] == "Now" else desired_pickup_dt
    arrival_time = pickup_time + dt.timedelta(minutes=route["eta_min"])

    st.subheader("Trip summary")
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Distance", f"{route['distance_km']} km")
    c2.metric("Drive time", f"{route['eta_min']} min")
    c3.metric("Pickup time", pickup_time.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"))
    c4.metric("Arrival time", arrival_time.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"))
    c5.metric("Est. Price", f"₹{int(best['Est. Price (₹)'])}")

    # Actions
    cA, cB, cC = st.columns(3)
    if cA.button("Book (open provider)"):
        st.write({"open": best["Action"]})
    if cB.button("Save mock booking"):
        payload = {
            "pickup": R["pickup"]["addr"], "drop": R["drop"]["addr"],
            "provider": best["Provider"], "vehicle": best["Vehicle"],
            "price_inr": int(best["Est. Price (₹)"]), "deeplink": best["Action"]
        }
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO ride_bookings(ts,provider,request_payload,response_payload) VALUES (:ts,:pr,:rq,:rs)"),
                {"ts": dt.datetime.now().isoformat(), "pr": best["Provider"],
                 "rq": "mock_save", "rs": json.dumps(payload)}
            )
        st.success("Saved booking record (mock).")

    # Schedule auto-choose (optional)
    if cC.button("Schedule auto-choose at the picked time"):
        if scheduler is None:
            st.error("Scheduler not available. Install `apscheduler` to enable scheduling.")
        else:
            job = {
                "origin": {"lat": R["pickup"]["lat"], "lng": R["pickup"]["lng"]},
                "dest": {"lat": R["drop"]["lat"], "lng": R["drop"]["lng"]},
                "desired_dt": desired_pickup_dt,
                "budget": int(R["budget"] or 0),
                "mode": "mock",
                "rider_name": "",
                "rider_phone": ""
            }
            schedule_auto_action(job, trigger_dt_local=desired_pickup_dt)
            st.info(f"Auto-choose scheduled for {desired_pickup_dt.astimezone(APP_TZ).strftime('%Y-%m-%d %H:%M')}.")

st.divider()
st.subheader("Recent searches")
with engine.begin() as conn:
    dfh = pd.read_sql(
        "SELECT ts,pickup,dropoff,when_time,budget_max,choice_provider,choice_product,est_price,est_eta_sec,note "
        "FROM ride_search_log ORDER BY id DESC LIMIT 10", conn)
st.dataframe(dfh, use_container_width=True)

import os, re, json, hashlib, urllib.parse
import datetime as dt
from datetime import timedelta, datetime
from typing import Dict, Any, List, Optional, Tuple
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import pandas as pd
from sqlalchemy import create_engine, text
import streamlit as st
from math import radians, sin, cos, asin, sqrt
from dotenv import load_dotenv

# Map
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

# ===== env =====
ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(ENV_PATH)

st.set_page_config(page_title="Smart Rider Chooser", layout="wide")

OLAMAPS_API_KEY = os.getenv("OLAMAPS_API_KEY", "").strip()
UBER_CLIENT_ID  = os.getenv("UBER_CLIENT_ID", "").strip()
APP_TZ          = ZoneInfo(os.getenv("APP_TZ", "Asia/Kolkata"))

if not OLAMAPS_API_KEY:
    st.error("OLAMAPS_API_KEY missing in .env")
    st.stop()

DB_URL = "sqlite:///rides.db"
engine = create_engine(DB_URL)

# ===== DB bootstrap =====
with engine.begin() as conn:
    conn.execute(text("""
    CREATE TABLE IF NOT EXISTS ride_bookings(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts TEXT, provider TEXT, request_payload TEXT, response_payload TEXT
    )"""))

# ===== geo/routing =====
def geocode_ola(text_query: str) -> Optional[Tuple[float,float,str]]:
    if not text_query.strip():
        return None
    url = "https://api.olamaps.io/places/v1/geocode"
    r = requests.get(url, params={"address": text_query, "api_key": OLAMAPS_API_KEY}, timeout=12)
    r.raise_for_status()
    js = r.json()
    items = js.get("geocodingResults") or []
    if not items: return None
    it = items[0]
    lat = it["geometry"]["location"]["lat"]
    lng = it["geometry"]["location"]["lng"]
    addr = it.get("formatted_address", text_query)
    return lat, lng, addr

def haversine_km(a: Tuple[float,float], b: Tuple[float,float]) -> float:
    lat1, lon1 = a; lat2, lon2 = b
    R=6371.0
    dlat=radians(lat2-lat1); dlon=radians(lon2-lon1)
    y=sin(dlat/2)**2+cos(radians(lat1))*cos(radians(lat2))*sin(dlon/2)**2
    return 2*R*asin(sqrt(y))

def _num_from_any(v):
    if v is None: return None
    if isinstance(v,(int,float)): return float(v)
    if isinstance(v,dict):
        if isinstance(v.get("value"),(int,float)): return float(v["value"])
        t=str(v.get("text","")).lower()
        m=re.search(r"([\d.]+)\s*(km|m|meter|meters|s|sec|second|seconds)?",t)
        if m:
            val=float(m.group(1)); unit=(m.group(2) or "").lower()
            if unit.startswith("km"): return val*1000
            if unit in ("m","meter","meters"): return val
            if unit in ("s","sec","second","seconds"): return val
            return val
    try: return float(v)
    except: return None

def parse_duration_traffic(route: dict) -> Tuple[Optional[float], Optional[float]]:
    """Return (base_seconds, traffic_seconds) from many possible shapes."""
    base = _num_from_any(route.get("duration") or route.get("duration_seconds"))
    # traffic variants that different providers use
    candidates = [
        "duration_in_traffic", "durationInTraffic", "duration_with_traffic",
        "traffic_duration", "durationWithTraffic"
    ]
    traffic = None
    for key in candidates:
        if key in route:
            traffic = _num_from_any(route.get(key))
            break
    # sometimes traffic lives inside advisory / metadata
    if traffic is None:
        adv = route.get("travelAdvisory") or route.get("advisory") or {}
        for key in candidates:
            if key in adv:
                traffic = _num_from_any(adv.get(key))
                break
    # sum legs if needed
    if (base is None or traffic is None) and isinstance(route.get("legs"), list):
        bsum, tsum = 0.0, 0.0; have_b=False; have_t=False
        for leg in route["legs"]:
            if not isinstance(leg, dict): continue
            b = _num_from_any(leg.get("duration"))
            t = None
            for key in candidates:
                if key in leg: t = _num_from_any(leg.get(key)); break
            if b: bsum += b; have_b=True
            if t: tsum += t; have_t=True
        if base is None and have_b: base = bsum
        if traffic is None and have_t: traffic = tsum
    return base, traffic

def get_directions_ola(pickup: Tuple[float,float], drop: Tuple[float,float]) -> Tuple[float,int,int,Optional[List[Tuple[float,float]]],Dict[str,Any]]:
    """
    Returns (distance_km, base_drive_sec, traffic_drive_sec, polyline, raw)
    - distance normalized to km
    - durations in seconds
    """
    lat1,lng1=pickup; lat2,lng2=drop
    url="https://api.olamaps.io/routing/v1/directions"
    params={
        "origin":f"{lat1},{lng1}",
        "destination":f"{lat2},{lng2}",
        "overview":"full",
        "steps":"false",
        "traffic_metadata":"true",
        "api_key":OLAMAPS_API_KEY,
    }
    try:
        r=requests.get(url,params=params,timeout=15); r.raise_for_status(); js=r.json()
        route=None
        if isinstance(js,dict) and js.get("routes"): route=js["routes"][0]
        dist_km=None; base_sec=None; traffic_sec=None; poly=None
        if route:
            # distance
            dist_m = _num_from_any(route.get("distance") or route.get("distance_meters"))
            if dist_m is None and isinstance(route.get("legs"),list):
                dm=0.0
                for leg in route["legs"]:
                    d=_num_from_any(leg.get("distance")); 
                    if d: dm += d
                if dm>0: dist_m = dm
            if dist_m is None or dist_m<=0:
                dist_km = haversine_km(pickup, drop)
            else:
                dist_km = dist_m if (0<dist_m<1000) else dist_m/1000.0
            if dist_km>1000: dist_km = haversine_km(pickup, drop)  # insane guard
            # duration
            base_sec, traffic_sec = parse_duration_traffic(route)
            if base_sec is None:
                base_sec = int((dist_km/25.0)*3600)
            if traffic_sec is None:
                traffic_sec = base_sec
            # geometry
            geom = route.get("geometry")
            if isinstance(geom,dict) and "coordinates" in geom:
                poly=[(lat,lng) for (lng,lat) in geom["coordinates"]]
        else:
            dist_km = haversine_km(pickup, drop)
            base_sec = int((dist_km/25.0)*3600)
            traffic_sec = base_sec
        return round(dist_km,2), int(base_sec), int(traffic_sec), poly, js
    except Exception:
        dist_km = haversine_km(pickup, drop)
        sec = int((dist_km/25.0)*3600)
        return round(dist_km,2), sec, sec, None, {"fallback":"haversine"}

# ===== time-of-day speed profile (fallback for scheduled trips) =====
def speed_profile_kmph(local_dt: datetime) -> float:
    h = local_dt.hour
    wd = local_dt.weekday()  # 0=Mon
    weekend = wd >= 5
    if 8 <= h <= 11 or 17 <= h <= 21:  # peak
        return 18 if not weekend else 22
    if 6 <= h < 8 or 12 <= h <= 16 or h == 22:
        return 24 if not weekend else 28
    # night / early morning
    return 32 if not weekend else 35

def predict_drive_sec(distance_km: float, when: str, desired_dt: datetime,
                      base_drive_sec: int, traffic_drive_sec: int, buffer_pct: int) -> int:
    """Pick the best duration: traffic now > base > profile fallback; then buffer."""
    if when == "Now" and traffic_drive_sec:
        core = traffic_drive_sec
    elif base_drive_sec:
        core = base_drive_sec
    else:
        v = max(15.0, speed_profile_kmph(desired_dt))
        core = int(distance_km / v * 3600)
    core = max(2*60, core)  # minimum 2 minutes
    buff = int(core * (buffer_pct/100))
    return core + buff

# ===== price guardrails =====
PRICE_LIMITS = {
    "bike":        {"min_fare": 40,  "min_bill_km": 1.5, "max_per_km": 20, "booking_fee": 0,  "night_mult": 1.3, "max_surge": 2.0, "max_total": 600},
    "auto":        {"min_fare": 55,  "min_bill_km": 1.8, "max_per_km": 22, "booking_fee": 0,  "night_mult": 1.4, "max_surge": 2.0, "max_total": 900},
    "auto plus":   {"min_fare": 65,  "min_bill_km": 2.0, "max_per_km": 24, "booking_fee": 0,  "night_mult": 1.4, "max_surge": 2.0, "max_total": 1100},
    "cab economy": {"min_fare": 90,  "min_bill_km": 2.0, "max_per_km": 28, "booking_fee": 10, "night_mult": 1.5, "max_surge": 2.5, "max_total": 4500},
    "cab premium": {"min_fare": 150, "min_bill_km": 2.5, "max_per_km": 45, "booking_fee": 20, "night_mult": 1.6, "max_surge": 2.5, "max_total": 8000},
}
def is_night(dt_obj: datetime) -> bool:
    return dt_obj.hour >= 22 or dt_obj.hour < 5

def bounded_price(km: float, vehicle: str, base: float, per_km: float, *,
                  surge: float, pickup_dt: datetime) -> Dict[str, Any]:
    vkey = vehicle.lower()
    lim = PRICE_LIMITS.get(vkey, PRICE_LIMITS["auto"])
    bill_km = max(km, lim["min_bill_km"])
    mult = min(surge * (lim["night_mult"] if is_night(pickup_dt) else 1.0), lim["max_surge"])
    raw = (base + per_km * bill_km + lim.get("booking_fee", 0)) * mult
    min_total = lim["min_fare"]
    max_total = min(lim["max_total"], lim["max_per_km"] * bill_km + lim.get("booking_fee", 0))
    point = max(min_total, min(raw, max_total))
    band = 0.10
    low  = max(min_total, int(round(point * (1 - band))))
    high = min(int(round(point * (1 + band))), int(round(max_total)))
    return {"price": int(round(point)), "low": low, "high": high}

# ===== your catalog =====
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

# deeplinks
def uber_build_deeplink(origin: dict, dest: dict, client_id: str="") -> str:
    base="https://m.uber.com/ul/"
    q={"action":"setPickup","pickup[latitude]":f"{origin['lat']}","pickup[longitude]":f"{origin['lng']}",
       "dropoff[latitude]":f"{dest['lat']}","dropoff[longitude]":f"{dest['lng']}"}
    if client_id: q["client_id"]=client_id
    return f"{base}?{urllib.parse.urlencode(q)}"

def ola_build_deeplink(origin: dict, dest: dict) -> str:
    base="https://olawebcdn.com/app/locator"
    q={"lat":f"{origin['lat']}","lng":f"{origin['lng']}","drop_lat":f"{dest['lat']}","drop_lng":f"{dest['lng']}"}
    return f"{base}?{urllib.parse.urlencode(q)}"

# core evaluation
def evaluate_catalog(origin: dict, dest: dict, when: str, desired_pickup_dt: datetime,
                     budget: int, surge: float, buffer_pct: int) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    # route raw values
    dist_km, base_sec, traffic_sec, poly, raw = get_directions_ola((origin["lat"],origin["lng"]), (dest["lat"],dest["lng"]))
    # predict drive sec with traffic/profile + buffer
    drive_sec = predict_drive_sec(dist_km, when, desired_pickup_dt, base_sec, traffic_sec, buffer_pct)
    drive_min = int(round(drive_sec/60))
    route = {"distance_km": round(dist_km,2), "drive_min": drive_min, "poly_pts": poly,
             "raw_base_sec": base_sec, "raw_traffic_sec": traffic_sec}

    rows=[]
    for item in provider_catalog():
        price = bounded_price(dist_km, item["vehicle"], item["base"], item["per_km"], surge=surge, pickup_dt=desired_pickup_dt)
        avail = (dist_km <= 15 if item["vehicle"]=="bike" else
                 dist_km <= 20 if item["vehicle"] in ("auto","auto plus") else dist_km <= 200)
        link = uber_build_deeplink(origin,dest,client_id=UBER_CLIENT_ID) if item["provider"]=="uber" else ola_build_deeplink(origin,dest)
        arrive_by = desired_pickup_dt + timedelta(minutes=drive_min)
        total_time = item["pickup_eta_guess_min"] + drive_min

        rows.append({
            "Provider": item["provider"].title(),
            "Vehicle": item["vehicle"].title(),
            "Distance (km)": route["distance_km"],
            "Drive time (min)": drive_min,
            "Pickup ETA (min)": item["pickup_eta_guess_min"],
            "Total Time (min)": total_time,
            "Arrive By": arrive_by.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"),
            "Est. Price (₹)": price["price"],
            "Low (₹)": price["low"],
            "High (₹)": price["high"],
            "Available": avail,
            "Within Budget": (budget==0) or (price["price"]<=budget),
            "Action": link
        })

    df = pd.DataFrame(rows)
    df = df.sort_values(by=["Available","Within Budget","Est. Price (₹)"], ascending=[False,True,True]).reset_index(drop=True)
    return df, route

def pick_best_option(df: pd.DataFrame) -> Optional[dict]:
    avail = df[df["Available"]==True]
    if avail.empty: return None
    return avail.sort_values(by=["Within Budget","Est. Price (₹)","Pickup ETA (min)"], ascending=[False,True,True]).iloc[0].to_dict()

# Scheduler (optional)
if HAS_SCHED:
    scheduler = BackgroundScheduler(timezone=str(APP_TZ)); scheduler.start()
else:
    scheduler = None

def schedule_auto_action(job: dict, trigger_dt_local: datetime):
    if scheduler is None:
        st.warning("Install `apscheduler` to enable scheduling.")
        return
    def _runner():
        df,_=evaluate_catalog(job["origin"], job["dest"], "Schedule time", job["desired_dt"], job["budget"], job.get("surge",1.0), job.get("buffer_pct",10))
        best=pick_best_option(df)
        print(json.dumps({"best":best}, ensure_ascii=False))
    scheduler.add_job(_runner, trigger=DateTrigger(run_date=trigger_dt_local))

# ===== UI =====
st.title("Automatic rider search and smart chooser")

with st.form("ride"):
    col1,col2 = st.columns(2)
    with col1:
        pickup_text = st.text_input("Pickup", "Chennai Central")
        when = st.selectbox("When", ["Now","Schedule time"])
        budget = st.number_input("Budget cap (₹, 0 = no cap)", min_value=0, value=0, step=50)
    with col2:
        drop_text = st.text_input("Drop", "Chennai Airport")
        _def = dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=6)
        date_val = st.date_input("Pick date", value=_def.date())
        time_val = st.time_input("Pick time", value=_def.time())
        schedule_dt = dt.datetime.combine(date_val, time_val).replace(tzinfo=APP_TZ)
    surge = st.slider("Surge multiplier", 1.0, 2.5, 1.0, 0.1)
    buffer_pct = st.slider("Drive-time buffer %", 0, 40, 10, 1)
    go = st.form_submit_button("Search")

if go:
    pu = geocode_ola(pickup_text); do = geocode_ola(drop_text)
    if not pu or not do:
        st.error("Could not geocode pickup or drop"); st.stop()
    plat,plng,paddr=pu; dlat,dlng,daddr=do
    origin={"lat":plat,"lng":plng}; dest={"lat":dlat,"lng":dlng}
    desired_dt = dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=6) if when=="Now" else schedule_dt

    with st.spinner("Calculating distance and trip minutes…"):
        df, route = evaluate_catalog(origin, dest, when, desired_dt, budget, surge, buffer_pct)
        best = pick_best_option(df)
        st.session_state["result"] = {
            "pickup":{"lat":plat,"lng":plng,"addr":paddr},
            "drop":{"lat":dlat,"lng":dlng,"addr":daddr},
            "table": df.to_dict(orient="list"),
            "route": route,
            "best": None if best is None else dict(best),
            "when": when, "desired_dt": desired_dt.isoformat(),
            "budget": budget
        }

# ===== results =====
if "result" in st.session_state:
    R = st.session_state["result"]
    df = pd.DataFrame(R["table"]); route = R["route"]; best = R["best"]
    desired_dt = datetime.fromisoformat(R["desired_dt"])

    st.markdown(f"### From: **{R['pickup']['addr']}** → To: **{R['drop']['addr']}**")

    with st.expander("Debug route numbers", expanded=False):
        st.write({
            "distance_km": route["distance_km"],
            "drive_min (with buffer)": route["drive_min"],
        })

    with st.expander("All options", expanded=True):
        st.dataframe(df, use_container_width=True)

    if best is None:
        st.warning("No available options based on availability rules.")
    else:
        if R["budget"] and int(best["Est. Price (₹)"]) > int(R["budget"]):
            over = int(best["Est. Price (₹)"]) - int(R["budget"])
            st.warning(f"No option met the budget ₹{R['budget']}. Showing the best (over by ₹{over}).")

        st.success(
            f"Best: {best['Provider']} • {best['Vehicle']} • "
            f"₹{int(best['Low (₹)'])} – ₹{int(best['High (₹)'])} (est.) • "
            f"Drive {route['distance_km']} km ≈ {route['drive_min']} min"
        )

        # Links
        plat,plng = R["pickup"]["lat"], R["pickup"]["lng"]
        dlat,dlng = R["drop"]["lat"], R["drop"]["lng"]
        gmaps = f"https://www.google.com/maps/dir/?api=1&origin={plat},{plng}&destination={dlat},{dlng}&travelmode=driving"
        st.markdown(f"[Open in Google Maps →]({gmaps})  |  [Open {best['Provider']} →]({best['Action']})")

    # Map
    if HAS_FOLIUM:
        plat,plng = R["pickup"]["lat"], R["pickup"]["lng"]
        dlat,dlng = R["drop"]["lat"], R["drop"]["lng"]
        mid_lat=(plat+dlat)/2; mid_lng=(plng+dlng)/2
        m=folium.Map(location=[mid_lat,mid_lng], zoom_start=12, tiles="OpenStreetMap")
        folium.Marker([plat,plng], tooltip=R["pickup"]["addr"]).add_to(m)
        folium.Marker([dlat,dlng], tooltip=R["drop"]["addr"]).add_to(m)
        if route.get("poly_pts"):
            folium.PolyLine(route["poly_pts"], weight=6, opacity=0.85).add_to(m)
        else:
            folium.PolyLine([[plat,plng],[dlat,dlng]], weight=4, opacity=0.6).add_to(m)
        st_folium(m, width=None, height=420)

    # Trip summary (pickup ETA + drive)
    if best is not None:
        pickup_eta = int(best["Pickup ETA (min)"])
        pickup_time = (dt.datetime.now(tz=APP_TZ) + dt.timedelta(minutes=pickup_eta)) if R["when"]=="Now" else desired_dt
        arrival_time = pickup_time + dt.timedelta(minutes=route["drive_min"])

        st.subheader("Trip summary")
        c1,c2,c3,c4,c5 = st.columns(5)
        c1.metric("Distance", f"{route['distance_km']} km")
        c2.metric("Drive time", f"{route['drive_min']} min")
        c3.metric("Pickup time", pickup_time.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"))
        c4.metric("Arrival time", arrival_time.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M"))
        c5.metric("Est. Price", f"₹{int(best['Est. Price (₹)'])}")

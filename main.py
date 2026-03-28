# #!/usr/bin/env python3
# """
# MCP Server: Cab Booking Assistant (MVP) — OSM Nominatim Edition

# What it provides:
# - Tools:
#     geocode(text)
#     quote(provider, origin, dest, pickup_time_iso)
#     plan_booking(origin_text, dest_text, pickup_time_iso, budget_inr, preference)
#     build_deeplink(provider, origin, dest, pickup_time_iso)
# - Resources:
#     cab-policy://booking-rules
# - Prompts:
#     booking-summary

# Geocoding:
# - Uses OpenStreetMap Nominatim (no key, no card) with polite User-Agent.
# - Falls back to small mock presets for common test places.

# Quotes/ETAs:
# - Stubbed but deterministic; replace with real provider APIs when ready.
# """

# import os
# import math
# import json
# import urllib.parse
# from datetime import datetime, timedelta, timezone
# from typing import Dict, Any, List, Optional

# from mcp.server.fastmcp import FastMCP

# import requests  # required for Nominatim

# mcp = FastMCP("CabBookingAssistant")

# # ---------------------------- Config / Constants -----------------------------

# PROVIDERS = {
#     "redtaxi":  {"base": 40, "per_km": 14, "min": 80},
#     "ola":      {"base": 35, "per_km": 15, "min": 90},
#     "uber":     {"base": 30, "per_km": 16, "min": 100},
#     "rapido":   {"base": 20, "per_km": 11, "min": 60},
# }

# SPEED_KMPH = {
#     "redtaxi": 28,
#     "ola":     30,
#     "uber":    30,
#     "rapido":  32,
# }

# DEFAULT_PREBOOK_BUFFER_MIN = 30

# def surge_multiplier(dt: datetime) -> float:
#     hr = dt.hour
#     if 7 <= hr <= 9 or 18 <= hr <= 21:
#         return 1.25
#     if 0 <= hr <= 5:
#         return 1.05
#     return 1.10

# # ---------------------------- Helpers ----------------------------------------

# def _parse_time(iso_str: str) -> datetime:
#     try:
#         dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
#     except Exception:
#         dt = datetime.strptime(iso_str, "%Y-%m-%dT%H:%M:%S")
#     if dt.tzinfo is None:
#         ist = timezone(timedelta(hours=5, minutes=30))  # Asia/Kolkata
#         dt = dt.replace(tzinfo=ist)
#     return dt

# def _km_distance(a: Dict[str, float], b: Dict[str, float]) -> float:
#     # Haversine
#     R = 6371.0
#     lat1, lon1 = math.radians(a["lat"]), math.radians(a["lng"])
#     lat2, lon2 = math.radians(b["lat"]), math.radians(b["lng"])
#     dlat = lat2 - lat1
#     dlon = lon2 - lon1
#     h = (math.sin(dlat/2)**2 +
#          math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2)
#     return 2 * R * math.asin(math.sqrt(h))

# def _eta_minutes(provider: str, km: float) -> int:
#     speed = SPEED_KMPH.get(provider, 28)
#     hours = km / max(speed, 1.0)
#     mins = int(round(hours * 60)) + 5  # +5 pickup buffer
#     return max(mins, 4)

# def _fare_estimate(provider: str, km: float, when: datetime) -> int:
#     model = PROVIDERS.get(provider)
#     if not model:
#         return 0
#     base = model["base"]
#     per_km = model["per_km"]
#     mn = model["min"]
#     raw = base + per_km * km
#     surged = raw * surge_multiplier(when)
#     return int(round(max(surged, mn)))

# def _is_latlng_text(s: str) -> bool:
#     try:
#         lat, lng = [float(x.strip()) for x in s.split(",")]
#         return -90 <= lat <= 90 and -180 <= lng <= 180
#     except Exception:
#         return False

# def _now_ist() -> datetime:
#     return datetime.now(timezone(timedelta(hours=5, minutes=30)))

# # ---------------------------- Geocoding (OSM Nominatim) ----------------------

# def _geocode_nominatim(text: str) -> Optional[Dict[str, Any]]:
#     """
#     Free, no card. Respect usage policy:
#     - Set a descriptive User-Agent
#     - Keep request rate low (<= 1 rps for public instance)
#     """
#     try:
#         url = "https://nominatim.openstreetmap.org/search"
#         params = {"q": text, "format": "json", "limit": 1}
#         headers = {
#             "User-Agent": "CabBookingMCP/1.0 (contact: youremail@example.com)"
#         }
#         r = requests.get(url, params=params, headers=headers, timeout=6)
#         r.raise_for_status()
#         data = r.json()
#         if not data:
#             return None
#         lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
#         label = data[0].get("display_name", text)
#         return {"lat": lat, "lng": lon, "label": label}
#     except Exception:
#         return None

# def _geocode_mock(text: str) -> Optional[Dict[str, Any]]:
#     presets = {
#         "home":    {"lat": 11.0168, "lng": 76.9558, "label": "Home, Coimbatore"},
#         "office":  {"lat": 11.0180, "lng": 76.9725, "label": "Office, Coimbatore"},
#         "airport": {"lat": 11.0292, "lng": 77.0434, "label": "CJB Airport, Coimbatore"},
#         "townhall":{"lat": 11.0017, "lng": 76.9628, "label": "Town Hall, Coimbatore"},
#     }
#     key = text.strip().lower()
#     if _is_latlng_text(text):
#         lat, lng = [float(x.strip()) for x in text.split(",")]
#         return {"lat": lat, "lng": lng, "label": f"({lat:.5f}, {lng:.5f})"}
#     return presets.get(key)

# # ---------------------------- Tools ------------------------------------------

# @mcp.tool()
# def geocode(text: str) -> dict:
#     """
#     Geocode a free-text place into lat/lng using OSM Nominatim.
#     Falls back to mock presets if not found.

#     Returns: { ok, place: {lat,lng,label} } or { ok: False, error }
#     """
#     if not text or not text.strip():
#         return {"ok": False, "error": "Empty text"}
#     place = _geocode_nominatim(text) or _geocode_mock(text)
#     if not place:
#         return {"ok": False, "error": "Place not found via Nominatim and no mock match."}
#     return {"ok": True, "place": place}

# @mcp.tool()
# def quote(provider: str, origin: dict, dest: dict, pickup_time_iso: str) -> dict:
#     """
#     Return a stubbed fare/ETA quote for a provider between origin/dest at pickup_time.
#     origin/dest -> {lat, lng, label?}
#     """
#     provider = provider.lower().strip()
#     if provider not in PROVIDERS:
#         return {"ok": False, "error": f"Unknown provider '{provider}'."}
#     if not all(k in origin for k in ("lat", "lng")) or not all(k in dest for k in ("lat", "lng")):
#         return {"ok": False, "error": "origin/dest must include lat and lng."}

#     when = _parse_time(pickup_time_iso)
#     km = _km_distance(origin, dest)
#     fare = _fare_estimate(provider, km, when)
#     eta = _eta_minutes(provider, km)
#     return {
#         "ok": True,
#         "provider": provider,
#         "estimate": {
#             "fare_inr": fare,
#             "eta_min": eta,
#             "distance_km": round(km, 2),
#             "currency": "INR",
#             "surge": surge_multiplier(when),
#         },
#     }

# @mcp.tool()
# def build_deeplink(provider: str, origin: dict, dest: dict, pickup_time_iso: str) -> dict:
#     """
#     Build a deep link / URL to open the provider app/site with pickup/dropoff.
#     This is sufficient for MVP testing (no API onboarding needed).
#     """
#     provider = provider.lower().strip()
#     if not all(k in origin for k in ("lat", "lng")) or not all(k in dest for k in ("lat", "lng")):
#         return {"ok": False, "error": "origin/dest must include lat and lng."}

#     olat, olng = origin["lat"], origin["lng"]
#     dlat, dlng = dest["lat"], dest["lng"]

#     if provider == "uber":
#         base = "https://m.uber.com/ul/"
#         q = {
#             "action": "setPickup",
#             "pickup[latitude]": f"{olat}",
#             "pickup[longitude]": f"{olng}",
#             "dropoff[latitude]": f"{dlat}",
#             "dropoff[longitude]": f"{dlng}",
#         }
#         url = f"{base}?{urllib.parse.urlencode(q)}"
#     elif provider == "ola":
#         base = "https://olawebcdn.com/app/locator"
#         q = {"lat": f"{olat}", "lng": f"{olng}", "drop_lat": f"{dlat}", "drop_lng": f"{dlng}"}
#         url = f"{base}?{urllib.parse.urlencode(q)}"
#     elif provider == "redtaxi":
#         base = "https://www.redtaxi.co.in/book"
#         q = {"pl": f"{olat},{olng}", "dl": f"{dlat},{dlng}"}
#         url = f"{base}?{urllib.parse.urlencode(q)}"
#     elif provider == "rapido":
#         base = "https://www.rapido.bike/book"
#         q = {"pickup": f"{olat},{olng}", "drop": f"{dlat},{dlng}"}
#         url = f"{base}?{urllib.parse.urlencode(q)}"
#     else:
#         return {"ok": False, "error": f"Unknown provider '{provider}'."}

#     return {"ok": True, "provider": provider, "deeplink": url}

# @mcp.tool()
# def plan_booking(
#     origin_text: str,
#     dest_text: str,
#     pickup_time_iso: str,
#     budget_inr: int,
#     preference: List[str],
# ) -> dict:
#     """
#     Plan a booking:
#       - geocode origin/dest
#       - get quotes for all providers in 'preference' order
#       - pick the best option under budget honoring preference
#       - compute prebook time (pickup - DEFAULT_PREBOOK_BUFFER_MIN)
#       - build deeplinks for all providers
#     """
#     if not origin_text or not dest_text:
#         return {"ok": False, "error": "origin_text and dest_text are required."}

#     og = geocode(origin_text)
#     dg = geocode(dest_text)
#     if not og.get("ok"):
#         return {"ok": False, "error": f"Geocode failed for origin: {og.get('error')}"}
#     if not dg.get("ok"):
#         return {"ok": False, "error": f"Geocode failed for destination: {dg.get('error')}"}

#     origin = og["place"]
#     dest = dg["place"]
#     when = _parse_time(pickup_time_iso)
#     prebook = when - timedelta(minutes=DEFAULT_PREBOOK_BUFFER_MIN)
#     prebook_iso = prebook.isoformat()

#     quotes: List[Dict[str, Any]] = []
#     rejected: List[Dict[str, Any]] = []
#     links: Dict[str, str] = {}

#     for p in preference:
#         p = p.lower().strip()
#         q = quote(p, origin, dest, pickup_time_iso)
#         if not q.get("ok"):
#             rejected.append({"provider": p, "reason": q.get("error", "quote failed")})
#             continue
#         quotes.append({"provider": p, **q["estimate"]})

#         dl = build_deeplink(p, origin, dest, pickup_time_iso)
#         if dl.get("ok"):
#             links[p] = dl["deeplink"]

#     best: Optional[Dict[str, Any]] = None
#     alternates: List[Dict[str, Any]] = []

#     for p in preference:
#         cand = next((q for q in quotes if q["provider"] == p), None)
#         if not cand:
#             continue
#         if cand["fare_inr"] <= budget_inr and not best:
#             best = cand
#         else:
#             alternates.append(cand)

#     if not best and quotes:
#         cheapest = min(quotes, key=lambda x: x["fare_inr"])
#         best = {**cheapest, "note": "Cheapest exceeded budget; showing anyway."}
#         alternates = [q for q in quotes if q is not cheapest]

#     if best:
#         best["deeplink"] = links.get(best["provider"])
#     for a in alternates:
#         a["deeplink"] = links.get(a["provider"])

#     return {
#         "ok": True,
#         "origin": origin,
#         "dest": dest,
#         "pickup_time_iso": when.isoformat(),
#         "prebook_time_iso": prebook_iso,
#         "best": best,
#         "alternates": alternates,
#         "rejected": rejected,
#         "budget_inr": budget_inr,
#         "preference": preference,
#     }

# # ---------------------------- Resource(s) -------------------------------------

# @mcp.resource("cab-policy://booking-rules")
# def booking_rules_resource() -> str:
#     return (
#         "## Cab Booking Rules (MVP)\n"
#         "- Use OSM Nominatim for geocoding (respect usage policy, low request rate).\n"
#         "- Respect user budget when choosing providers.\n"
#         "- Preference order decides tie-breaks: e.g., RedTaxi → Ola → Uber → Rapido.\n"
#         "- Prebook by default **30 minutes** before pickup time.\n"
#         "- Morning/evening peaks use a **surge multiplier** in estimates.\n"
#         "- If all providers exceed budget, return the cheapest with a clear note.\n"
#         "- Use deep links for app handoff until partner APIs are approved.\n"
#     )

# # ---------------------------- Prompt(s) ---------------------------------------

# @mcp.prompt("booking-summary")
# def booking_summary_prompt(plan: dict):
#     """
#     Provide a ready-to-use summary prompt for the model given the output of plan_booking.
#     Pass the **raw plan_booking result** as 'plan'.
#     """
#     if not plan or not plan.get("ok"):
#         return {
#             "messages": [
#                 {"role": "system", "content": "You are a helpful cab booking assistant."},
#                 {"role": "user", "content": "The plan is not available. Apologize and ask the user to try again."},
#             ]
#         }

#     best = plan.get("best") or {}
#     alts = plan.get("alternates") or []
#     summary = {
#         "pickup_time": plan.get("pickup_time_iso"),
#         "prebook_time": plan.get("prebook_time_iso"),
#         "origin": plan.get("origin"),
#         "dest": plan.get("dest"),
#         "best": best,
#         "alternates": alts[:3],
#         "budget_inr": plan.get("budget_inr"),
#         "preference": plan.get("preference"),
#     }
#     pretty = json.dumps(summary, indent=2)
#     return {
#         "messages": [
#             {"role": "system", "content": "You are a concise, professional cab booking assistant. Do not use emojis."},
#             {"role": "user", "content":
#                 "Create a short booking summary from this planning result. "
#                 "Explain which provider was chosen and why (budget + preference), "
#                 "show fare, ETA, and the prebook time. Include a single deep link for the chosen provider. "
#                 "If budget is exceeded, mention it clearly and suggest alternatives.\n\n"
#                 f"PLAN:\n{pretty}"
#             },
#         ]
#     }

# # ------------------------------- Run -----------------------------------------
# if __name__ == "__main__":
#     mcp.run()






#!/usr/bin/env python3
"""
MCP Server: Ola Cab Assistant (MVP)
- "ola_deeplink" mode: real Ola Maps geocoding/ETA + deep link handoff (user taps in Ola app)
- "mock" mode: fully simulated booking receipt (for demos, no external APIs needed)
"""

import os, json, math, time, urllib.parse, hashlib
from typing import Dict, Any, Optional
import requests
from mcp.server.fastmcp import FastMCP
from dotenv import load_dotenv

load_dotenv()
mcp = FastMCP("OlaCabAssistant")

# -------------------- ENV --------------------
BOOKING_MODE = os.getenv("BOOKING_MODE", "ola_deeplink").lower()   # ola_deeplink | mock

# Use either API key OR OAuth (client credentials). API key is simplest.
OLAMAPS_API_KEY       = os.getenv("OLAMAPS_API_KEY", "")
OLAMAPS_PROJECT_ID    = os.getenv("OLAMAPS_PROJECT_ID", "")
OLAMAPS_CLIENT_ID     = os.getenv("OLAMAPS_CLIENT_ID", "")
OLAMAPS_CLIENT_SECRET = os.getenv("OLAMAPS_CLIENT_SECRET", "")

NOMINATIM_HEADERS = {"User-Agent": "OlaCabAssistant/1.0 (contact: you@example.com)"}

# -------------------- OAuth token (optional) --------------------
_token = {"val": None, "exp": 0.0}

def _ola_get_token() -> Optional[str]:
    if not (OLAMAPS_CLIENT_ID and OLAMAPS_CLIENT_SECRET):
        return None
    now = time.time()
    if _token["val"] and now < _token["exp"] - 60:
        return _token["val"]
    r = requests.post(
        "https://api.olamaps.io/oauth2/token",
        data={"grant_type": "client_credentials"},
        auth=(OLAMAPS_CLIENT_ID, OLAMAPS_CLIENT_SECRET),
        timeout=10,
    )
    r.raise_for_status()
    data = r.json()
    _token["val"] = data["access_token"]
    _token["exp"] = now + int(data.get("expires_in", 3600))
    return _token["val"]

def _ola_headers() -> Dict[str, str]:
    tok = _ola_get_token()
    return {"Authorization": f"Bearer {tok}"} if tok else {}

# -------------------- Helpers --------------------
def _is_latlng_text(s: str) -> bool:
    try:
        lat, lng = [float(x.strip()) for x in s.split(",")]
        return -90 <= lat <= 90 and -180 <= lng <= 180
    except Exception:
        return False

def _km(a: Dict[str, float], b: Dict[str, float]) -> float:
    R = 6371.0
    la1, lo1 = math.radians(a["lat"]), math.radians(a["lng"])
    la2, lo2 = math.radians(b["lat"]), math.radians(b["lng"])
    dlat, dlon = la2 - la1, lo2 - lo1
    h = (math.sin(dlat/2)**2 + math.cos(la1)*math.cos(la2)*math.sin(dlon/2)**2)
    return 2 * R * math.asin(math.sqrt(h))

# -------------------- Geocoding (Ola Maps → fallback OSM) --------------------
def _olamaps_geocode(text: str) -> Optional[Dict[str, Any]]:
    base = "https://api.olamaps.io/places/v1/geocode"
    params = {"text": text, "limit": 1}
    if not _ola_get_token():  # if no OAuth, send api_key
        params["api_key"] = OLAMAPS_API_KEY
    try:
        r = requests.get(base, params=params, headers=_ola_headers(), timeout=8)
        if r.status_code != 200:
            return None
        data = r.json() or {}
        results = data.get("results") or data.get("geocodingResults") or []
        if not results:
            return None
        top = results[0]
        lat = top.get("lat") or top.get("latitude")
        lng = top.get("lon") or top.get("lng") or top.get("longitude")
        label = top.get("formattedAddress") or top.get("display_name") or text
        if lat is None or lng is None:
            return None
        return {"lat": float(lat), "lng": float(lng), "label": label}
    except Exception:
        return None

def _nominatim_geocode(text: str) -> Optional[Dict[str, Any]]:
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": text, "format": "json", "limit": 1},
            headers=NOMINATIM_HEADERS,
            timeout=10,
        )
        r.raise_for_status()
        arr = r.json()
        if not arr:
            return None
        return {
            "lat": float(arr[0]["lat"]),
            "lng": float(arr[0]["lon"]),
            "label": arr[0].get("display_name", text),
        }
    except Exception:
        return None

def _geocode(text: str) -> Optional[Dict[str, Any]]:
    if _is_latlng_text(text):
        lat, lng = [float(x.strip()) for x in text.split(",")]
        return {"lat": lat, "lng": lng, "label": f"({lat:.5f},{lng:.5f})"}
    return _olamaps_geocode(text) or _nominatim_geocode(text)

# -------------------- Routing / ETA --------------------
def _olamaps_route(origin: Dict[str,float], dest: Dict[str,float]) -> Optional[Dict[str, Any]]:
    url = "https://api.olamaps.io/routes/v1/directions"
    params = {
        "origin": f"{origin['lat']},{origin['lng']}",
        "destination": f"{dest['lat']},{dest['lng']}",
        "mode": "driving",
    }
    if not _ola_get_token():
        params["api_key"] = OLAMAPS_API_KEY
    try:
        r = requests.get(url, params=params, headers=_ola_headers(), timeout=10)
        if r.status_code != 200:
            return None
        data = r.json() or {}
        route = (data.get("routes") or [None])[0]
        if not route:
            return None
        dist_m = route.get("distance") or route.get("summary", {}).get("distance")
        dur_s  = route.get("duration") or route.get("summary", {}).get("duration")
        return {
            "distance_m": float(dist_m) if dist_m else None,
            "duration_s": float(dur_s) if dur_s else None,
            "raw": data
        }
    except Exception:
        return None

# -------------------- Ola deep link --------------------
def _ola_deeplink(origin: Dict[str,float], dest: Dict[str,float]) -> str:
    base = "https://olawebcdn.com/app/locator"
    q = {
        "lat": f"{origin['lat']}",
        "lng": f"{origin['lng']}",
        "drop_lat": f"{dest['lat']}",
        "drop_lng": f"{dest['lng']}",
    }
    return f"{base}?{urllib.parse.urlencode(q)}"

# -------------------- Mock auto-book (optional demo) --------------------
def _mock_estimate_inr(distance_km: float) -> int:
    base = 35
    per_km = 12
    return int(base + distance_km * per_km)

def _mock_book(origin: Dict[str, float], dest: Dict[str, float],
               pickup_time_iso: Optional[str], rider_name: str, phone: str,
               budget_inr: Optional[float]) -> Dict[str, Any]:
    # compute distance/ETA (fallback calculation)
    route = _olamaps_route(origin, dest)
    if route and route.get("distance_m"):
        km = route["distance_m"] / 1000.0
        eta_min = int(round((route["duration_s"] or (km/28*3600)) / 60))
    else:
        km = _km(origin, dest)
        eta_min = int(round(km/28*60)) + 5

    est = _mock_estimate_inr(km)
    if budget_inr is not None and est > float(budget_inr):
        return {"ok": False, "error": f"Estimated ₹{est} exceeds budget ₹{budget_inr}"}

    seed = f"{origin['lat']},{origin['lng']}|{dest['lat']},{dest['lng']}|{pickup_time_iso or ''}|{phone}"
    trip_id = hashlib.sha1(seed.encode()).hexdigest()[:12]

    return {
        "ok": True,
        "provider": "mock",
        "trip_id": trip_id,
        "pickup_time": pickup_time_iso,
        "estimate_inr": est,
        "eta_min": eta_min,
        "rider": {"name": rider_name, "phone": phone},
    }

# -------------------- MCP TOOLS --------------------
@mcp.tool()
def geocode(text: str) -> dict:
    """Geocode a place name or 'lat,lng' into coordinates and label."""
    if not text or not text.strip():
        return {"ok": False, "error": "Empty text"}
    p = _geocode(text)
    return {"ok": True, "place": p} if p else {"ok": False, "error": "Geocode failed"}

@mcp.tool()
def route_eta(origin: dict, dest: dict) -> dict:
    """Return distance (km) and ETA (minutes) using Ola Directions or fallback."""
    if "lat" not in origin or "lng" not in origin or "lat" not in dest or "lng" not in dest:
        return {"ok": False, "error": "origin/dest require lat,lng"}
    route = _olamaps_route(origin, dest)
    if route and route.get("distance_m") is not None:
        km = route["distance_m"] / 1000.0
        eta_min = int(round((route["duration_s"]/60.0) if route.get("duration_s") else km/28*60))
        return {"ok": True, "distance_km": round(km,2), "eta_min": eta_min, "source": "ola_maps"}
    km = _km(origin, dest)
    eta_min = int(round(km/28*60)) + 5
    return {"ok": True, "distance_km": round(km,2), "eta_min": eta_min, "source": "haversine"}

@mcp.tool()
def auto_plan_and_book(origin_text: str,
                       dest_text: str,
                       budget_inr: float = None,
                       rider_name: str = "Guest User",
                       rider_phone: str = "+911234567890",
                       pickup_time_iso: str = None) -> dict:
    """
    Plan an Ola ride:
      - If BOOKING_MODE=ola_deeplink → returns deep link to confirm in Ola app.
      - If BOOKING_MODE=mock        → returns a simulated 'booked' receipt.
    """
    og = _geocode(origin_text)
    if not og: return {"ok": False, "error": f"Origin geocode failed: {origin_text}"}
    dg = _geocode(dest_text)
    if not dg: return {"ok": False, "error": f"Destination geocode failed: {dest_text}"}

    # compute ETA and rough estimate for display
    eta = route_eta(og, dg)
    km = eta.get("distance_km", 0.0)
    est_price = _mock_estimate_inr(km)  # simple PoC heuristic
    within_budget = (budget_inr is None) or (est_price <= float(budget_inr))

    if BOOKING_MODE == "mock":
        booked = _mock_book(og, dg, pickup_time_iso, rider_name, rider_phone, budget_inr)
        if not booked.get("ok"):
            return {"ok": False, "error": booked.get("error")}
        return {
            "ok": True,
            "mode": "mock",
            "origin": og, "dest": dg,
            "eta": eta, "est_price_inr": est_price, "within_budget": within_budget,
            "booking": booked
        }

    # default: ola_deeplink
    link = _ola_deeplink(og, dg)
    note = "Tap the deep link to confirm in the Ola app. (API auto-booking requires Ola partner access.)"
    return {
        "ok": True,
        "mode": "ola_deeplink",
        "origin": og, "dest": dg,
        "eta": eta, "est_price_inr": est_price, "within_budget": within_budget,
        "deeplink": link, "note": note
    }

# -------------------- Resource & Prompt --------------------
@mcp.resource("cab-policy://ola-handbook")
def policy() -> str:
    return (
        "## Ola Cab Assistant (MVP)\n"
        "- Geocoding: Ola Maps (fallback OSM).\n"
        "- Routing/ETA: Ola Directions if enabled; otherwise haversine.\n"
        "- Booking:\n"
        "  * ola_deeplink → opens Ola app with pickup/drop prefilled.\n"
        "  * mock → simulated booking receipt; for demos only.\n"
        "- True Ola API auto-booking requires partner access + OAuth scopes.\n"
    )

@mcp.prompt("booking-summary")
def booking_summary(payload: dict):
    pretty = json.dumps(payload or {}, indent=2)
    return {
        "messages": [
            {"role": "system", "content": "You are a concise cab-booking assistant."},
            {"role": "user", "content":
                "Summarize provider mode, pickup/drop labels, distance/ETA, estimated price, "
                "and if available: deep link (ola_deeplink) or simulated trip id (mock). "
                "Keep it under 7 lines.\n\n" + pretty}
        ]
    }

# -------------------- Run --------------------
if __name__ == "__main__":
    print(f"[OlaCabAssistant] Mode={BOOKING_MODE.upper()} — ready.")
    mcp.run()

import os
import time
import urllib.parse
import requests
import streamlit as st

# -----------------------------
# Configuration
# -----------------------------
OLA_BASE = "https://api.olamaps.io"
API_KEY = os.getenv("OLAMAPS_API_KEY")  # ← set OLA_MAPS_API_KEY in your env
REQUEST_ID = "demo-" + str(int(time.time()))  # arbitrary request-id for tracing

HEADERS = {
    "X-Request-Id": REQUEST_ID
}

# -----------------------------
# Lightweight Ola client
# -----------------------------
class OlaError(Exception):
    pass

class OlaClient:
    def __init__(self, api_key: str, base: str = OLA_BASE):
        if not api_key:
            raise OlaError("Missing OLA_MAPS_API_KEY env var.")
        self.api_key = api_key
        self.base = base

    # ---- Geocoding by free text (preferred: Text Search) ----
    def textsearch(self, query: str):
        """
        Tries Ola Places Text Search to resolve a free-text place into coordinates.
        Endpoint pattern commonly used by Ola Maps:
            GET /places/v1/textsearch?query=...&api_key=...
        Returns (lat, lng, display_name) for the top hit.
        """
        url = f"{self.base}/places/v1/textsearch"
        params = {"query": query, "api_key": self.api_key}
        r = requests.get(url, params=params, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            raise OlaError(f"Text Search failed ({r.status_code}): {r.text}")
        data = r.json() if r.text else {}
        # Expected structure (typical for "textsearch"): { "results": [ { "geometry": { "location": { "lat":.., "lng":.. }}, "name": ...}, ... ] }
        results = (data or {}).get("results") or (data or {}).get("data") or []
        if not results:
            raise OlaError(f"No results for '{query}'")
        top = results[0]
        name = top.get("name") or top.get("formatted_address") or query
        # Some variants return geometry/location; some return lat/lon directly. Try both.
        if "geometry" in top and "location" in top["geometry"]:
            lat = top["geometry"]["location"].get("lat")
            lng = top["geometry"]["location"].get("lng")
        else:
            lat = top.get("lat") or top.get("latitude")
            lng = top.get("lng") or top.get("longitude")
        if lat is None or lng is None:
            raise OlaError(f"Could not read coordinates for '{query}'. Raw: {top}")
        return float(lat), float(lng), str(name)

    def geocode_fallback(self, address: str):
        """
        Fallback to Geocoding API if your account has it enabled:
            GET /geocoding/v1/geocode?address=...&api_key=...
        """
        url = f"{self.base}/geocoding/v1/geocode"
        params = {"address": address, "api_key": self.api_key}
        r = requests.get(url, params=params, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            raise OlaError(f"Geocoding failed ({r.status_code}): {r.text}")
        data = r.json() if r.text else {}
        # Expected similar to: { "results": [ { "geometry": { "location": { "lat":.., "lng":.. }}, "formatted_address": ... } ] }
        results = (data or {}).get("results") or []
        if not results:
            raise OlaError(f"No geocoding results for '{address}'")
        top = results[0]
        name = top.get("formatted_address") or address
        if "geometry" in top and "location" in top["geometry"]:
            lat = top["geometry"]["location"].get("lat")
            lng = top["geometry"]["location"].get("lng")
        else:
            lat = top.get("lat") or top.get("latitude")
            lng = top.get("lng") or top.get("longitude")
        if lat is None or lng is None:
            raise OlaError(f"Could not read coordinates for '{address}'. Raw: {top}")
        return float(lat), float(lng), str(name)

    def resolve_location(self, text: str):
        """
        Resolve free-text to (lat, lng, display_name).
        Try Text Search first; if that fails, try Geocoding fallback.
        """
        try:
            return self.textsearch(text)
        except Exception as e_text:
            # Try fallback geocoding if available on your account
            try:
                return self.geocode_fallback(text)
            except Exception as e_geo:
                raise OlaError(f"Could not resolve location '{text}'. TextSearch err: {e_text} | Geocode err: {e_geo}")

    # ---- Directions (POST with api_key in query, as per your sample) ----
    def directions(self, origin_lat, origin_lng, dest_lat, dest_lng):
        """
            POST /routing/v1/directions?origin=lat,lng&destination=lat,lng&api_key=...
        """
        params = {
            "origin": f"{origin_lat},{origin_lng}",
            "destination": f"{dest_lat},{dest_lng}",
            "api_key": self.api_key
        }
        url = f"{self.base}/routing/v1/directions"
        r = requests.post(url, params=params, headers=HEADERS, timeout=60)
        if r.status_code != 200:
            raise OlaError(f"Directions failed ({r.status_code}): {r.text}")
        return r.json() if r.text else {}

    # ---- Distance Matrix (GET with api_key in query, as per your sample) ----
    def distance_matrix(self, origins, destinations, mode=None):
        """
            GET /routing/v1/distanceMatrix?origins=lat,lng|...&destinations=lat,lng|...&api_key=...
            origins, destinations: list of (lat, lng)
        """
        def pack(points):
            return "|".join([f"{lat},{lng}" for (lat, lng) in points])
        params = {
            "origins": pack(origins),
            "destinations": pack(destinations),
            "api_key": self.api_key
        }
        if mode:
            params["mode"] = mode
        url = f"{self.base}/routing/v1/distanceMatrix"
        r = requests.get(url, params=params, headers=HEADERS, timeout=60)
        if r.status_code != 200:
            raise OlaError(f"Distance Matrix failed ({r.status_code}): {r.text}")
        return r.json() if r.text else {}

    # ---- Route Optimizer (POST with api_key in query, as per your sample) ----
    def route_optimizer(self, locations):
        """
            POST /routing/v1/routeOptimizer?locations=lat,lng|lat,lng|...&api_key=...
            locations: list of (lat, lng) in visit order (the API will optimize this order).
        """
        packed = "|".join([f"{lat},{lng}" for (lat, lng) in locations])
        params = {
            "locations": packed,
            "api_key": self.api_key
        }
        url = f"{self.base}/routing/v1/routeOptimizer"
        r = requests.post(url, params=params, headers=HEADERS, timeout=60)
        if r.status_code != 200:
            raise OlaError(f"Route Optimizer failed ({r.status_code}): {r.text}")
        return r.json() if r.text else {}

# -----------------------------
# Streamlit UI
# -----------------------------
st.set_page_config(page_title="Ola Maps – Routing Demo", page_icon="🗺️", layout="centered")
st.title("🗺️ Ola Maps – Directions, Distance Matrix & Route Optimizer")

with st.expander("Configuration", expanded=False):
    st.write("Reads your key from **OLA_MAPS_API_KEY** env var.")
    st.code('setx OLA_MAPS_API_KEY "YOUR_KEY_HERE"  # Windows PowerShell\n# open a NEW terminal after setting', language="bash")
    st.write(f"Detected key? **{'✅' if bool(API_KEY) else '❌'}**")

from_text = st.text_input("From (any place text)", "Saibaba Colony, Coimbatore")
to_text   = st.text_input("To (any place text)",   "Coimbatore Junction")

col1, col2 = st.columns(2)
with col1:
    run_btn = st.button("Run All (Directions + DistanceMatrix + RouteOptimizer)", type="primary")
with col2:
    just_geocode = st.button("Test Geocoding only")

if not API_KEY:
    st.error("Missing OLA_MAPS_API_KEY. Set it, then restart this app.")
    st.stop()

client = OlaClient(API_KEY)

def safe_json(label, payload):
    st.subheader(label)
    try:
        st.json(payload)
    except Exception:
        st.write(payload)

def do_geocode(label, text):
    st.write(f"Resolving **{label}**: `{text}` …")
    lat, lng, name = client.resolve_location(text)
    st.success(f"{label}: {name} → ({lat}, {lng})")
    return lat, lng, name

if just_geocode:
    try:
        o_lat, o_lng, o_name = do_geocode("From", from_text)
        d_lat, d_lng, d_name = do_geocode("To", to_text)
    except Exception as e:
        st.error(str(e))

if run_btn:
    try:
        # 1) Resolve inputs to coordinates
        o_lat, o_lng, o_name = do_geocode("From", from_text)
        d_lat, d_lng, d_name = do_geocode("To", to_text)

        st.divider()

        # 2) Directions
        st.header("1) Directions")
        directions = client.directions(o_lat, o_lng, d_lat, d_lng)
        safe_json("Directions Response", directions)

        st.divider()

        # 3) Distance Matrix (single origin → single destination)
        st.header("2) Distance Matrix")
        dm = client.distance_matrix([(o_lat, o_lng)], [(d_lat, d_lng)])
        safe_json("Distance Matrix Response", dm)

        st.divider()

        # 4) Route Optimizer (using just the two points; you can add waypoints)
        st.header("3) Route Optimizer")
        ro = client.route_optimizer([(o_lat, o_lng), (d_lat, d_lng)])
        safe_json("Route Optimizer Response", ro)

    except Exception as e:
        # Show raw HTTP body if it's an HTTP error wrapped in OlaError
        st.error(str(e))

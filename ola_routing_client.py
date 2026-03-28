# ola_client.py
from __future__ import annotations
import os
import uuid
import typing as t
import requests


class OlaError(RuntimeError):
    pass


def _fmt_pair(lat: float, lng: float) -> str:
    return f"{lat},{lng}"


def _join_pairs(pairs: t.Iterable[tuple[float, float]]) -> str:
    return "|".join(_fmt_pair(a, b) for a, b in pairs)


def _extract_lat_lng(obj: dict) -> tuple[float, float] | None:
    """
    Be tolerant to slightly different response shapes.
    Tries common locations for lat/lng in Places/Geocoding responses.
    """
    # places -> items[0].geometry.location.{lat,lng}
    g = obj.get("geometry")
    if isinstance(g, dict):
        loc = g.get("location") or g.get("coord") or g.get("coordinates")
        if isinstance(loc, dict) and "lat" in loc and "lng" in loc:
            return float(loc["lat"]), float(loc["lng"])
        if isinstance(loc, (list, tuple)) and len(loc) >= 2:
            # assume [lng, lat] or [lat, lng]. If first looks like lon range, swap.
            a, b = float(loc[0]), float(loc[1])
            if -90 <= a <= 90 and -180 <= b <= 180:
                return a, b
            return b, a

    # flat shape: obj.location.{lat,lng}
    loc = obj.get("location")
    if isinstance(loc, dict) and "lat" in loc and "lng" in loc:
        return float(loc["lat"]), float(loc["lng"])

    # direct fields
    if "lat" in obj and "lng" in obj:
        return float(obj["lat"]), float(obj["lng"])

    return None


class OlaClient:
    """
    - Text → coords:  primary via Places Text Search, fallback to Geocoding.
    - Routing:
        * POST /routing/v1/directions?origin=..&destination=..&api_key=..
        * GET  /routing/v1/distanceMatrix?origins=..&destinations=..&api_key=..
        * POST /routing/v1/routeOptimizer?locations=..&api_key=..
    """

    def __init__(self, api_key: str | None = None, base_url: str = "https://api.olamaps.io", timeout: int = 25):
        self.api_key = api_key or os.getenv("OLA_MAPS_API_KEY")
        if not self.api_key:
            raise OlaError("Missing OLA_MAPS_API_KEY (env var) or api_key parameter.")
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    # ---------------- core HTTP ----------------
    def _headers(self, request_id: str | None) -> dict[str, str]:
        return {"X-Request-Id": request_id or str(uuid.uuid4()), "Accept": "application/json"}

    def _get(self, path: str, params: dict, request_id: str | None) -> dict:
        r = requests.get(f"{self.base}{path}", params=params, headers=self._headers(request_id), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, params: dict, request_id: str | None) -> dict:
        # match the cURL samples: POST with query params (no JSON body)
        r = requests.post(f"{self.base}{path}", params=params, headers=self._headers(request_id), timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    # --------------- geocoding -----------------
    def geocode_text(self, query: str, request_id: str | None = None) -> tuple[float, float, str]:
        """
        Try Places Text Search first; fallback to Geocoding if available on your tenant.
        Returns (lat, lng, display_name).
        """
        # 1) Places Text Search
        try:
            data = self._get("/places/v1/textsearch", {"query": query, "api_key": self.api_key}, request_id)
            items = data.get("places") or data.get("results") or data.get("items") or []
            if items:
                first = items[0]
                coords = _extract_lat_lng(first) or _extract_lat_lng(first.get("geometry", {}))  # be tolerant
                if coords:
                    name = first.get("formattedAddress") or first.get("displayName") or first.get("name") or query
                    return coords[0], coords[1], str(name)
        except requests.HTTPError:
            pass  # fall through to geocoding

        # 2) Geocoding (some tenants use this path)
        try:
            data = self._get("/geocoding/v1/geocode", {"address": query, "api_key": self.api_key}, request_id)
            results = data.get("results") or data.get("items") or []
            if results:
                first = results[0]
                coords = _extract_lat_lng(first) or _extract_lat_lng(first.get("geometry", {}))
                if coords:
                    name = first.get("formatted_address") or first.get("formattedAddress") or query
                    return coords[0], coords[1], str(name)
        except requests.HTTPError:
            pass

        raise OlaError(f"Could not geocode: {query}")

    # --------------- routing -------------------
    def directions(self, origin: tuple[float, float], destination: tuple[float, float], request_id: str | None = None) -> dict:
        params = {"origin": _fmt_pair(*origin), "destination": _fmt_pair(*destination), "api_key": self.api_key}
        return self._post("/routing/v1/directions", params, request_id)

    def distance_matrix(
        self,
        origins: list[tuple[float, float]],
        destinations: list[tuple[float, float]],
        request_id: str | None = None,
    ) -> dict:
        params = {"origins": _join_pairs(origins), "destinations": _join_pairs(destinations), "api_key": self.api_key}
        return self._get("/routing/v1/distanceMatrix", params, request_id)

    def route_optimizer(self, locations: list[tuple[float, float]], request_id: str | None = None) -> dict:
        params = {"locations": _join_pairs(locations), "api_key": self.api_key}
        return self._post("/routing/v1/routeOptimizer", params, request_id)

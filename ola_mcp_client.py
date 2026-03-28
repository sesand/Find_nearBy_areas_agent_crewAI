# # D:\cab_booking_agent\ola_mcp_client.py
# import os, asyncio
# from contextlib import AsyncExitStack
# from mcp.client.stdio import stdio_client, StdioServerParameters
# from mcp.client.session import ClientSession

# UA = "CabBookingAssistant/1.0 (contact: you@example.com)"

# async def main():
#     os.environ.setdefault("OLA_MAPS_API_KEY", "OLAMAPS_API_KEY")
#     os.environ.setdefault("OLA_MAPS_BASE", "https://api.olamaps.io")
#     os.environ.setdefault("OLA_MAPS_AUTH_STYLE", "header")
#     os.environ.setdefault("OLA_MAPS_HEADER", "X-API-Key")

#     async with AsyncExitStack() as stack:
#         params = StdioServerParameters(
#             command="uvx",
#             args=["ola-maps-mcp-server"],
#             env={
#                 "OLA_MAPS_API_KEY": os.environ["OLAMAPS_API_KEY"],
#                 "OLA_MAPS_BASE": os.environ["OLA_MAPS_BASE"],
#                 "OLA_MAPS_AUTH_STYLE": os.environ["OLA_MAPS_AUTH_STYLE"],
#                 "OLA_MAPS_HEADER": os.environ["OLA_MAPS_HEADER"],
#             },
#         )
#         stdio = await stack.enter_async_context(stdio_client(params))
#         session = await stack.enter_async_context(ClientSession(*stdio))
#         await session.initialize()

#         # --- 1) get_geocode ---
#         geo_args = {
#             "address": "Ganapathy, Coimbatore",
#             "user_agent": UA,
#             "user_query": "Find the coordinates for Ganapathy, Coimbatore"
#         }
#         geo = await session.call_tool("get_geocode", geo_args)
#         print("get_geocode:", geo.content)

#         # --- 2) get_directions ---
#         # origin/destination must be strings like "lat,lng" or full address strings,
#         # depending on your server’s implementation. We'll use lat,lng strings:
#         dir_args = {
#             "origin": "11.0168,76.9558",
#             "destination": "11.0420,76.9840",
#             "mode": "driving",          # optional per schema
#             "alternatives": "false",    # optional; schema type string/nullable in your dump
#             "user_agent": UA,
#             "user_query": "Driving route from Town Hall to RS Puram"
#         }
#         route = await session.call_tool("get_directions", dir_args)
#         print("get_directions:", route.content)

#         # --- 3) distanceMatrix ---
#         # Your schema shows type=string (not array). Most APIs expect a pipe-separated string.
#         dm_args = {
#             "origins": "11.0168,76.9558",          # single or "lat1,lng1|lat2,lng2"
#             "destinations": "11.0420,76.9840",     # single or pipe-separated list
#             "mode": "driving",                     # optional
#             "user_agent": UA,
#             "user_query": "Distance matrix from origin to destination"
#         }
#         dm = await session.call_tool("distanceMatrix", dm_args)
#         print("distanceMatrix:", dm.content)

# if __name__ == "__main__":
#     asyncio.run(main())






# D:\cab_booking_agent\ola_mcp_client.py
import os, asyncio, ast, math, json, pathlib
from contextlib import AsyncExitStack
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.session import ClientSession

UA = "CabBookingAssistant/1.0 (contact: you@example.com)"
OUT_DIR = pathlib.Path("maps_out"); OUT_DIR.mkdir(exist_ok=True)

def get_text_content(resp):
    # MCP responses are a list of Content; we want the first TextContent.text
    for c in resp.content:
        if getattr(c, "type", None) == "text":
            return c.text
    return None

def parse_pythonish(text):
    """
    Your server returns Python-like lists/dicts in text (single quotes).
    Safely parse to Python objects.
    """
    try:
        return ast.literal_eval(text)
    except Exception:
        # if it already looks like JSON, try json.loads
        try:
            return json.loads(text)
        except Exception:
            return None

def ms_to_km(m): return round(float(m)/1000.0, 2)
def s_to_min(s): return round(float(s)/60.0, 1)

async def main():
    # ---- connect ----
    os.environ.setdefault("OLA_MAPS_API_KEY", "OLAMAPS_API_KEY")
    os.environ.setdefault("OLA_MAPS_BASE", "https://api.olamaps.io")
    os.environ.setdefault("OLA_MAPS_AUTH_STYLE", "header")
    os.environ.setdefault("OLA_MAPS_HEADER", "X-API-Key")

    async with AsyncExitStack() as stack:
        params = StdioServerParameters(
            command="uvx",
            args=["ola-maps-mcp-server"],
            env={
                "OLA_MAPS_API_KEY": os.environ["OLAMAPS_API_KEY"],
                "OLA_MAPS_BASE": os.environ["OLA_MAPS_BASE"],
                "OLA_MAPS_AUTH_STYLE": os.environ["OLA_MAPS_AUTH_STYLE"],
                "OLA_MAPS_HEADER": os.environ["OLA_MAPS_HEADER"],
            },
        )
        stdio = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(*stdio))
        await session.initialize()

        origin = "11.0168,76.9558"
        dest   = "11.0420,76.9840"

        # --- Geocode (nice address echo) ---
        g = await session.call_tool("get_geocode", {
            "address": "Ganapathy, Coimbatore",
            "user_agent": UA,
            "user_query": "Find the coordinates for Ganapathy, Coimbatore"
        })
        print("get_geocode raw:", get_text_content(g))

        # --- Directions (summary) ---
        r = await session.call_tool("get_directions", {
            "origin": origin,
            "destination": dest,
            "mode": "driving",
            "alternatives": "false",
            "user_agent": UA,
            "user_query": "Driving route from origin to destination"
        })
        rtxt = get_text_content(r)
        route = parse_pythonish(rtxt) or []
        # route is usually a list with one item -> legs -> first leg has distance/duration
        summary = {}
        if route and isinstance(route, list):
            first = route[0]
            legs = first.get("legs", [])
            poly = first.get("overview_polyline")
            if legs:
                d_m = legs[0].get("distance", 0)
                dur_s = legs[0].get("duration", 0)
                summary = {
                    "distance_km": ms_to_km(d_m),
                    "duration_min": s_to_min(dur_s),
                    "polyline": poly
                }
        print("Route summary:", summary)

        # --- Distance Matrix (cross-check) ---
        dm = await session.call_tool("distanceMatrix", {
            "origins": origin,
            "destinations": dest,
            "mode": "driving",
            "user_agent": UA,
            "user_query": "Distance/Duration check"
        })
        dmtxt = get_text_content(dm)
        dmobj = parse_pythonish(dmtxt) or []
        if dmobj and isinstance(dmobj, list) and dmobj[0].get("elements"):
            elem = dmobj[0]["elements"][0]
            print("Matrix check:",
                  {"distance_km": ms_to_km(elem.get("distance", 0)),
                   "duration_min": s_to_min(elem.get("duration", 0))})

        # --- Optional: render a route map via server (if tool exists) ---
        if summary.get("polyline"):
            html_resp = await session.call_tool("show_map_html_for_route",
                                                {"polyline_str": summary["polyline"]})
            html = get_text_content(html_resp)
            if html:
                out_file = OUT_DIR / "route_map.html"
                out_file.write_text(html, encoding="utf-8")
                print(f"Saved route map → {out_file.resolve()}")

if __name__ == "__main__":
    asyncio.run(main())

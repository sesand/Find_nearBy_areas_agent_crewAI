// D:\cab_booking_agent\ola-maps-mcp.js
import fetch from "node-fetch";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";

// --- Config via env (adjust if your console says differently)
const API_KEY   = process.env.OLAMAPS_API_KEY || "";
const PROJECT_ID = process.env.OLAMAPS_PROJECT_ID || ""; // optional
const BASE = process.env.OLAMAPS_BASE || "https://api.olamaps.io";
const AUTH_STYLE = (process.env.OLAMAPS_AUTH_STYLE || "header").toLowerCase(); 
// "header" => X-API-Key: <key>, "query" => ?api_key=<key>, "bearer" => Authorization: Bearer <key>
// If your docs show a different header name, set OLAMAPS_HEADER="X-Ola-Api-Key"
const HEADER_NAME = process.env.OLAMAPS_HEADER || "X-API-Key";

if (!API_KEY) { console.error("OLAMAPS_API_KEY missing"); process.exit(1); }

function result(json) { return { content: [{ type: "json", json }] }; }
function fail(where, err, extra = null) {
  console.error(`[ola-maps] ${where}:`, err);
  return result({ ok: false, where, error: String(err), details: extra });
}

function buildAuth(init = {}) {
  const h = { ...(init.headers || {}) };
  if (AUTH_STYLE === "header")      h[HEADER_NAME] = API_KEY;
  else if (AUTH_STYLE === "bearer") h["Authorization"] = `Bearer ${API_KEY}`;
  return { ...init, headers: h };
}

async function callJSON(path, params = {}) {
  const url = new URL(path, BASE);
  if (PROJECT_ID) params.project_id = PROJECT_ID;
  for (const [k, v] of Object.entries(params)) if (v != null) url.searchParams.set(k, String(v));

  // 1) header/bearer if selected
  if (AUTH_STYLE === "header" || AUTH_STYLE === "bearer") {
    let res = await fetch(url.toString(), buildAuth({}));
    if (res.status === 401 || res.status === 403) {
      // 2) fallback to query param
      url.searchParams.set("api_key", API_KEY);
      res = await fetch(url.toString());
    }
    const txt = await res.text();
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${txt.slice(0, 400)}`);
    return JSON.parse(txt);
  }

  // query style
  url.searchParams.set("api_key", API_KEY);
  const res = await fetch(url.toString());
  const txt = await res.text();
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${txt.slice(0, 400)}`);
  return JSON.parse(txt);
}

const server = new McpServer({ name: "ola-maps-mcp", version: "0.3.0" });

// ---- Health (ping)
server.registerTool("health",
  { title: "Health", description: "MCP server health", inputSchema: { type: "object", properties: {} } },
  async () => result({ ok: true, mcp: "alive", base: BASE, auth: AUTH_STYLE })
);

// ---- OSM fallback (proves networking)
server.registerTool("geocode_osm",
  {
    title: "OSM Geocode",
    description: "OpenStreetMap Nominatim geocoding",
    inputSchema: { type: "object",
      properties: { text: { type: "string", minLength: 1 }, limit: { type: "integer", minimum: 1, maximum: 5, default: 1 } },
      required: ["text"], additionalProperties: false }
  },
  async ({ text, limit = 1 }) => {
    try {
      const u = new URL("https://nominatim.openstreetmap.org/search");
      u.searchParams.set("q", text);
      u.searchParams.set("format", "json");
      u.searchParams.set("limit", String(limit));
      const res = await fetch(u.toString(), { headers: { "User-Agent": "CabMCP/1.0" } });
      const txt = await res.text();
      if (!res.ok) throw new Error(`HTTP ${res.status}: ${txt.slice(0,400)}`);
      return result({ ok: true, source: "osm", results: JSON.parse(txt) });
    } catch (e) {
      return fail("geocode_osm", e);
    }
  }
);

// ---- Ola Maps: Geocode
server.registerTool("geocode",
  {
    title: "Ola Maps Geocode",
    description: "Forward geocoding via Ola Maps",
    inputSchema: { type: "object",
      properties: { text: { type: "string", minLength: 1 }, limit: { type: "integer", minimum: 1, maximum: 10, default: 1 } },
      required: ["text"], additionalProperties: false }
  },
  async ({ text, limit = 1 }) => {
    try {
      const json = await callJSON("/places/v1/geocode", { text, limit });
      return result({ ok: true, source: "olamaps", result: json });
    } catch (e) {
      return fail("geocode", e);
    }
  }
);

// ---- Ola Maps: Directions
server.registerTool("directions",
  {
    title: "Ola Maps Directions",
    description: "Routes/ETA via Ola Maps",
    inputSchema: { type: "object",
      properties: {
        origin_lat:{type:"number"}, origin_lng:{type:"number"},
        dest_lat:{type:"number"},   dest_lng:{type:"number"},
        mode:{type:"string", enum:["driving","walking","bicycling"], default:"driving"}
      },
      required:["origin_lat","origin_lng","dest_lat","dest_lng"], additionalProperties:false }
  },
  async ({ origin_lat, origin_lng, dest_lat, dest_lng, mode = "driving" }) => {
    try {
      const json = await callJSON("/routes/v1/directions", {
        origin: `${origin_lat},${origin_lng}`,
        destination: `${dest_lat},${dest_lng}`,
        mode
      });
      return result({ ok: true, source: "olamaps", result: json });
    } catch (e) {
      return fail("directions", e);
    }
  }
);

// ---- Ola Maps: Autocomplete
server.registerTool("place_search",
  {
    title: "Ola Maps Autocomplete",
    description: "Text search/autocomplete via Ola Maps",
    inputSchema: { type: "object",
      properties: { text:{type:"string",minLength:1}, limit:{type:"integer",minimum:1,maximum:10,default:5} },
      required:["text"], additionalProperties:false }
  },
  async ({ text, limit = 5 }) => {
    try {
      const json = await callJSON("/places/v1/autocomplete", { text, limit });
      return result({ ok: true, source: "olamaps", result: json });
    } catch (e) {
      return fail("place_search", e);
    }
  }
);

await server.connect(new StdioServerTransport());
process.on("uncaughtException", e => console.error("uncaughtException:", e));
process.on("unhandledRejection", e => console.error("unhandledRejection:", e));

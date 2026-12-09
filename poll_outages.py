#!/usr/bin/env python3
"""
Northeast + Mid-Atlantic power outage archiver.

Every run polls the public outage maps of the region's major electric
utilities, converts everything to county level, and saves:

  data/YYYY/MM/YYYY-MM-DD.csv              counties with outages (all utilities added up)
  data/YYYY/MM/YYYY-MM-DD_by_utility.csv   same, split by utility
  data/YYYY/MM/runs.csv                    which utilities worked on each run
  data/latest.csv                          every county, latest run only
  data/maps/region.svg, data/maps/XX.svg   color-coded maps (shown in README)

States: ME NH VT MA RI CT NY NJ PA DE MD DC VA.
Standard library only (Python 3.9+). Exits with status 1 if any utility
failed, after saving everything that worked.
"""

import argparse
import csv
import json
import math
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
COUNTY_SHAPES = os.path.join(HERE, "region_counties.geojson")

USER_AGENT = os.environ.get(
    "OUTAGE_ARCHIVER_UA",
    "Mozilla/5.0 (compatible; ne-outage-archiver/2.0; personal research)",
)
KUBRA = "https://kubra.io"

STATES = ["ME", "NH", "VT", "MA", "RI", "CT", "NY", "NJ", "PA", "DE", "MD", "DC", "VA"]
STATE_FIPS = {"ME": "23", "NH": "33", "VT": "50", "MA": "25", "RI": "44", "CT": "09",
              "NY": "36", "NJ": "34", "PA": "42", "DE": "10", "MD": "24", "DC": "11",
              "VA": "51"}
STATE_NAMES = {
    "MAINE": "ME", "NEW HAMPSHIRE": "NH", "VERMONT": "VT", "MASSACHUSETTS": "MA",
    "RHODE ISLAND": "RI", "CONNECTICUT": "CT", "NEW YORK": "NY", "NEW JERSEY": "NJ",
    "PENNSYLVANIA": "PA", "DELAWARE": "DE", "MARYLAND": "MD",
    "DISTRICT OF COLUMBIA": "DC", "WEST VIRGINIA": "WV", "OHIO": "OH", "VIRGINIA": "VA",
}
STATE_TITLES = {"ME": "Maine", "NH": "New Hampshire", "VT": "Vermont", "MA": "Massachusetts",
                "RI": "Rhode Island", "CT": "Connecticut", "NY": "New York", "NJ": "New Jersey",
                "PA": "Pennsylvania", "DE": "Delaware", "MD": "Maryland", "DC": "District of Columbia",
                "VA": "Virginia"}

# Names utilities use that differ from Census county names.
COUNTY_ALIASES = {
    "NY": {"BROOKLYN": "KINGS", "MANHATTAN": "NEW YORK", "STATEN ISLAND": "RICHMOND",
           "ROCKAWAY PENINSULA": "QUEENS", "ROCKAWAYS": "QUEENS"},
    "MD": {"BALTIMORE COUNTY": "BALTIMORE", "BALTIMORE CITY": "BALTIMORE CITY"},
}

# --------------------------------------------------------------------------- #
# Utilities. Feeds found Dec 2026 from each utility's public outage map.
#   kubra         current Kubra StormCenter (county reports)
#   kubra_legacy  older Kubra StormCenter files; level "county" or "town"
#   omap          PPL-style OMAP feed (PPL, Rhode Island Energy)
#   gmp           Green Mountain Power town list
# --------------------------------------------------------------------------- #
UTILITIES = [
    # New Jersey
    {"id": "PSEG", "name": "PSE&G", "type": "kubra", "state": "NJ",
     "stormcenter": "79d82478-c10a-4956-a045-89de3cda618c", "view": "bdb7f5be-1c1a-46fa-862e-ebdf21851d2e"},
    {"id": "JCPL", "name": "Jersey Central Power & Light", "type": "kubra", "state": "NJ",
     "stormcenter": "6c715f0e-bbec-465f-98cc-0b81623744be", "view": "fcd7c23d-de37-4471-8ca3-37c3260f94fa"},
    {"id": "ACE", "name": "Atlantic City Electric", "type": "kubra", "state": "NJ",
     "stormcenter": "4b4c1b8f-d2fe-4d2a-877d-a704f764db98", "view": "f9accd4d-75d9-4e7a-ad5b-d81abd62b2ed"},
    {"id": "ORU", "name": "Orange & Rockland / Rockland Electric", "type": "kubra_legacy", "level": "county",
     "base": "https://outagemap.oru.com/resources/data/external/interval_generation_data/",
     "reports": {"report_nj.json": "NJ", "report_ny.json": "NY"}},
    # Pennsylvania
    {"id": "PECO", "name": "PECO", "type": "kubra", "state": "PA",
     "stormcenter": "39e6d9f3-fdea-4539-848f-b8631945da6f", "view": "789577bd-d2c6-42b8-af4b-b51ae6f52b6c"},
    {"id": "PPL", "name": "PPL Electric Utilities", "type": "omap", "state": "PA",
     "url": "https://omap.prod.pplweb.com/OMAP/api/Omap/Outage/Tabular"},
    {"id": "FE-PA", "name": "FirstEnergy PA (Met-Ed, Penelec, Penn Power, West Penn)", "type": "kubra", "state": "PA",
     "stormcenter": "6c715f0e-bbec-465f-98cc-0b81623744be", "view": "8587e451-e258-4692-b5e8-28010506d51a"},
    # Maryland, DC, Delaware
    {"id": "BGE", "name": "BGE", "type": "kubra", "state": "MD",
     "stormcenter": "3db5fd35-4a88-465f-8985-8db3eb760b61", "view": "1b43510f-b947-437b-9879-c0bd8f6d7816"},
    {"id": "PEPCO", "name": "Pepco", "type": "kubra", "state": "MD",
     "county_state": {"DISTRICT OF COLUMBIA": "DC"},
     "stormcenter": "bac68083-1c42-44ee-bb3c-6d1c1c026f52", "view": "8300abbf-e4dc-4d99-8453-821fd49e2e32"},
    {"id": "DPL", "name": "Delmarva Power", "type": "kubra", "state": "DE",
     "stormcenter": "b3e5379d-7d75-4ea0-a978-b42bab577210", "view": "a28ec240-54f7-4799-9440-6806d7f2da21"},
    {"id": "FE-MD", "name": "Potomac Edison (FirstEnergy MD)", "type": "kubra", "state": "MD",
     "reports": {"report_mdmuni.json": "MD"},
     "stormcenter": "6c715f0e-bbec-465f-98cc-0b81623744be", "view": "5ed3ddf1-3a6f-4cfd-8957-eba54b5baaad"},
    # New York
    {"id": "CONED", "name": "Con Edison", "type": "kubra_legacy", "level": "county",
     "base": "https://outagemap.coned.com/resources/data/external/interval_generation_data/",
     "reports": {"report_nyc.json": "NY", "report_westchester.json": "NY"}},
    {"id": "NGRID-NY", "name": "National Grid (Upstate NY)", "type": "kubra", "state": "NY",
     "stormcenter": "9cb2e5b7-d321-4575-a552-4ae7078cbc31", "view": "1b69b604-7588-4753-8591-9f135a962a2f"},
    {"id": "PSEGLI", "name": "PSEG Long Island", "type": "kubra", "state": "NY",
     "stormcenter": "48006d55-45bb-40a4-99a6-1289326f0d0d", "view": "fb50e444-70e5-4b69-b868-28463b5dbd19"},
    {"id": "CHGE", "name": "Central Hudson", "type": "kubra", "state": "NY",
     "stormcenter": "d19170d4-3357-4f67-bc30-e88f85fc85c8", "view": "7e22d4b2-8c3d-4625-adc1-ffcdd2944de0"},
    # New England
    {"id": "NGRID-MA", "name": "National Grid (Massachusetts)", "type": "kubra", "state": "MA",
     "stormcenter": "9cb2e5b7-d321-4575-a552-4ae7078cbc31", "view": "ec79df5b-2c54-4fb9-a86a-b20775678236"},
    {"id": "EVERSOURCE", "name": "Eversource (CT, MA, NH)", "type": "kubra_legacy", "level": "town",
     "base": "https://outagemap.eversource.com/resources/data/external/interval_generation_data/",
     "reports": {"report_conn.json": None, "report_east.json": None,
                 "report_west.json": None, "report_hampshire.json": None}},
    {"id": "RIE", "name": "Rhode Island Energy", "type": "omap", "state": "RI",
     "url": "https://outagemap.rienergy.com/OMAP/api/Omap/Outage/Tabular"},
    {"id": "GMP", "name": "Green Mountain Power", "type": "gmp", "state": "VT",
     "url": "https://api.greenmountainpower.com/api/v2/outages/incidents/towns"},
    # Virginia
    {"id": "DOMINION", "name": "Dominion Energy Virginia", "type": "kubra", "state": "VA",
     "stormcenter": "9c691bb6-767e-4532-b00e-286ac9adc223", "view": "38b5394c-8bca-4dfd-ac59-b321615446bd"},
    {"id": "VERSANT", "name": "Versant Power", "type": "kubra", "state": "ME",
     "stormcenter": "6abd095a-98f2-40a2-bb75-d51133d0c2c8", "view": "05bfafbb-0ad1-4ff1-8287-d32fd1ed7fce"},
]

TOWN_LOOKUP_STATES = ["ME", "NH", "VT", "MA", "RI", "CT"]
CENSUS_COUSUB = "https://www2.census.gov/geo/docs/reference/codes2020/cousub/st{fips}_{st}_cousub2020.txt"

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def get_json(url, retries=2, timeout=30):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                       "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


def get_text(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def norm(name):
    s = (name or "").upper().replace("&", " AND ")
    s = re.sub(r"[.'’`]", "", s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    s = re.sub(r"\bSAINT\b", "ST", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s.endswith(" COUNTY"):
        s = s[: -len(" COUNTY")]
    return s


TOWN_SUFFIXES = [" TOWN CITY", " CITY", " TOWN", " PLANTATION", " PLT", " VILLAGE", " TOWNSHIP", " TWP", " UT"]


def strip_town(s):
    for suf in TOWN_SUFFIXES:
        if s.endswith(suf) and len(s) > len(suf):
            return s[: -len(suf)]
    return s


def to_state(name):
    s = (name or "").strip().upper()
    if s in STATE_FIPS or len(s) == 2:
        return s
    return STATE_NAMES.get(s)


def as_int(v):
    if isinstance(v, dict):
        v = v.get("val")
    try:
        return int(str(v).replace(",", "")) if v not in (None, "") else 0
    except ValueError:
        return 0


def cust_a(node):
    ca = node.get("cust_a")
    masked = bool(ca.get("mask")) if isinstance(ca, dict) else False
    return as_int(ca), masked


# --------------------------------------------------------------------------- #
# Reference data: counties and towns
# --------------------------------------------------------------------------- #

class Geo:
    def __init__(self, shapes_path, town_csv=None):
        with open(shapes_path, encoding="utf-8") as f:
            self.shapes = json.load(f)
        self.county = {}        # fips -> {"state","name"}
        self.by_name = {}       # (state, norm name) -> fips
        for feat in self.shapes["features"]:
            p = feat["properties"]
            self.county[p["fips"]] = {"state": p["state"], "name": p["name"]}
            self.by_name[(p["state"], norm(p["name"]))] = p["fips"]
        self.towns = {}         # (state, key) -> set(fips)
        if town_csv and os.path.exists(town_csv):
            with open(town_csv, encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    for key in {norm(r["town"]), strip_town(norm(r["town"]))}:
                        self.towns.setdefault((r["state"], key), set()).add(r["county_fips"])

    def county_fips(self, state, name):
        n = norm(name)
        n = COUNTY_ALIASES.get(state, {}).get(n, n)
        hit = self.by_name.get((state, n))
        if hit or state != "VA":
            return hit
        # Virginia's independent cities are stored as "<Name> city" (e.g. "Richmond city",
        # separate from Richmond County). Accept "City of Richmond" and plain names like
        # "Virginia Beach" that only exist as a city.
        if n.startswith("CITY OF "):
            return self.by_name.get((state, n[len("CITY OF "):] + " CITY"))
        return self.by_name.get((state, n + " CITY"))

    def town_fips(self, state, town):
        n = norm(town)
        for key in (n, strip_town(n)):
            hits = self.towns.get((state, key))
            if hits and len(hits) == 1:
                return next(iter(hits))
        return None


def ensure_town_lookup(path):
    """Build town -> county table from Census county-subdivision files (once)."""
    if os.path.exists(path):
        return
    rows = []
    for st in TOWN_LOOKUP_STATES:
        text = get_text(CENSUS_COUSUB.format(fips=STATE_FIPS[st], st=st.lower()))
        for line in text.splitlines()[1:]:
            parts = line.split("|")
            if len(parts) < 7 or parts[4] == "00000":
                continue
            rows.append({"state": parts[0], "town": parts[6], "county_fips": parts[1] + parts[2]})
    if len(rows) < 1000:
        raise RuntimeError(f"town lookup looks incomplete ({len(rows)} rows)")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["state", "town", "county_fips"])
        w.writeheader()
        w.writerows(rows)
    print(f"[info] built town lookup: {len(rows)} towns")


# --------------------------------------------------------------------------- #
# Fetchers -> list of records {state, county|town, out, masked, served}
# --------------------------------------------------------------------------- #

def _walk_kubra(areas, state, u, out):
    for node in areas or []:
        key = (node.get("key") or "").lower()
        name = node.get("name") or node.get("area_name") or ""
        if key == "state":
            st = to_state(name)
            if st in STATE_FIPS:
                _walk_kubra(node.get("areas"), st, u, out)
            continue
        if key == "county":
            st = u.get("county_state", {}).get(norm(name), state)
            o, m = cust_a(node)
            out.append({"state": st, "county": name, "out": o, "masked": m,
                        "served": as_int(node.get("cust_s"))})
        else:
            _walk_kubra(node.get("areas"), state, u, out)


def fetch_kubra(u):
    base = f"{KUBRA}/stormcenter/api/v1/stormcenters/{u['stormcenter']}/views/{u['view']}"
    state = get_json(f"{base}/currentState?preview=false")
    data_path = state["data"]["interval_generation_data"]
    config = get_json(f"{base}/configuration/{state['stormcenterDeploymentId']}?preview=false")
    reports = (config.get("config", {}).get("reports", {}).get("data", {})
               .get("interval_generation_data", []))
    if not reports:
        raise RuntimeError("no reports in Kubra configuration")
    wanted = u.get("reports")
    records = []
    for rep in reports:
        payload = get_json(f"{KUBRA}/{data_path}/{rep['source']}")
        title = payload.get("file_title")
        if wanted is not None and title not in wanted:
            continue
        default_state = wanted[title] if wanted else u["state"]
        found = []
        _walk_kubra(payload.get("file_data", {}).get("areas"), default_state, u, found)
        records.extend(found)
    if not records:
        raise RuntimeError("no county-level areas found in any report")
    return _dedupe(records)


def _dedupe(records):
    seen, out = set(), []
    for r in records:
        k = (r["state"], norm(r.get("county") or r.get("town")), "town" in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _legacy_leaves(nodes, state, out):
    for n in nodes or []:
        name = n.get("area_name") or n.get("name") or ""
        st = state
        if norm(name) in STATE_FIPS:
            st = norm(name)
        kids = n.get("areas")
        if kids:
            _legacy_leaves(kids, st, out)
        elif name and st in STATE_FIPS:
            o, m = cust_a(n)
            out.append({"state": st, "town": name, "out": o, "masked": m,
                        "served": as_int(n.get("cust_s"))})


def fetch_kubra_legacy(u):
    meta = get_json(u["base"] + "metadata.json")
    directory = meta["directory"]
    records = []
    for report, st in u["reports"].items():
        payload = get_json(f"{u['base']}{directory}/{report}")
        areas = payload.get("file_data", {}).get("areas") or []
        if u["level"] == "town":
            _legacy_leaves(areas, st, records)
            continue
        nodes = areas
        if len(nodes) == 1 and not nodes[0].get("area_name") and nodes[0].get("areas"):
            nodes = nodes[0]["areas"]
        for c in nodes:
            if not c.get("area_name"):
                continue
            o, m = cust_a(c)
            records.append({"state": st, "county": c["area_name"], "out": o, "masked": m,
                            "served": as_int(c.get("cust_s"))})
    if not records:
        raise RuntimeError("no areas found in legacy reports")
    return _dedupe(records)


def fetch_omap(u):
    payload = get_json(u["url"])
    rows = payload.get("data")
    if rows is None:
        raise RuntimeError("OMAP response has no 'data'")
    return [{"state": u["state"], "county": r.get("nm"), "out": as_int(r.get("nc")),
             "masked": False, "served": as_int(r.get("tc"))} for r in rows]


def fetch_gmp(u):
    rows = get_json(u["url"])
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("GMP town list empty")
    return [{"state": u["state"], "town": r.get("town_name"), "out": as_int(r.get("customers_affected")),
             "masked": False, "served": as_int(r.get("total_customers"))} for r in rows]


FETCHERS = {"kubra": fetch_kubra, "kubra_legacy": fetch_kubra_legacy,
            "omap": fetch_omap, "gmp": fetch_gmp}


# --------------------------------------------------------------------------- #
# Aggregation
# --------------------------------------------------------------------------- #

def to_counties(records, geo):
    """Records -> {fips: {"out","served","masked"}}, plus unmatched names."""
    agg, unmatched = {}, []
    for r in records:
        if r["state"] not in STATE_FIPS:
            continue
        if "town" in r:
            fips = geo.town_fips(r["state"], r["town"])
            name = r["town"]
        else:
            fips = geo.county_fips(r["state"], r["county"])
            name = r["county"]
        if not fips:
            unmatched.append((r["state"], name, r["out"]))
            continue
        a = agg.setdefault(fips, {"out": 0, "served": 0, "masked": False})
        a["out"] += r["out"]
        a["served"] += r["served"]
        a["masked"] = a["masked"] or r["masked"]
    return agg, unmatched


def build_totals(results, coverage, geo):
    """Add up utilities per county, filling 0 for counties a working utility
    serves but didn't list this run (some feeds only list counties with outages)."""
    totals = {}
    failed = {uid for uid, res in results.items() if res is None}
    for uid, cov in coverage.items():
        res = results.get(uid)
        for fips, served in cov.items():
            t = totals.setdefault(fips, {"out": 0, "served": 0, "utils": set(), "failed": set()})
            if res is None:
                if uid in failed:
                    t["failed"].add(uid)
                continue
            cur = res.get(fips)
            t["out"] += cur["out"] if cur else 0
            t["served"] += (cur["served"] if cur and cur["served"] else served)
            t["utils"].add(uid)
    return totals


def pct(out, served):
    return round(100 * out / served, 3) if served else 0.0


# --------------------------------------------------------------------------- #
# Maps
# --------------------------------------------------------------------------- #

MAP_SCALE = [
    (0.0, "#e8f0e8", "No outages"),
    (0.1, "#fde9a9", "Under 0.1%"),
    (1.0, "#fdb863", "0.1% to 1%"),
    (5.0, "#f46d43", "1% to 5%"),
    (15.0, "#d73027", "5% to 15%"),
    (float("inf"), "#7f0000", "15% or more"),
]
NO_DATA = "#cfcfcf"


def map_color(p):
    for limit, color, _ in MAP_SCALE:
        if p <= limit:
            return color
    return MAP_SCALE[-1][1]


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _pct_label(p):
    return "<0.01" if 0 < p < 0.01 else f"{p:.2f}"


def _eastern(now):
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("America/New_York")).strftime("%b %d, %Y %I:%M %p ET")
    except Exception:  # noqa: BLE001
        return now.strftime("%b %d, %Y %H:%M UTC")


def _rings(geom):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    for poly in polys:
        for ring in poly:
            yield ring


def draw_map(path, features, totals, geo, title, subtitle, table_title, table_rows,
             map_w=560, extra_tables=None):
    lons = [p[0] for f in features for ring in _rings(f["geometry"]) for p in ring]
    lats = [p[1] for f in features for ring in _rings(f["geometry"]) for p in ring]
    lon0, lon1, lat0, lat1 = min(lons), max(lons), min(lats), max(lats)
    k = math.cos(math.radians((lat0 + lat1) / 2))
    scale = map_w / ((lon1 - lon0) * k)
    map_h = (lat1 - lat0) * scale
    if map_h > 760:  # very tall states: shrink to fit
        scale *= 760 / map_h
        map_h = 760
    pad, top = 20, 72

    def xy(pt):
        return pad + (pt[0] - lon0) * k * scale, top + (lat1 - pt[1]) * scale

    parts_map = []
    for f in features:
        fips = f["properties"]["fips"]
        name = f"{f['properties']['name']}, {f['properties']['state']}"
        t = totals.get(fips)
        if t and t["utils"]:
            p = pct(t["out"], t["served"])
            color = map_color(p)
            tip = f"{name}: {t['out']:,} out of {t['served']:,} ({_pct_label(p)}%)"
        else:
            color, tip = NO_DATA, f"{name}: no data"
        d = "".join("M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in map(xy, ring)) + "Z"
                    for ring in _rings(f["geometry"]))
        parts_map.append(f'<path d="{d}" fill="{color}" stroke="#ffffff" stroke-width="0.6">'
                         f'<title>{_esc(tip)}</title></path>')

    px = pad + map_w + 36
    panel = []
    y = top + 6
    panel.append(f'<text x="{px}" y="{y}" font-size="14" font-weight="bold" fill="#222">% of customers out</text>')
    y += 14
    for _, color, label in MAP_SCALE:
        panel.append(f'<rect x="{px}" y="{y}" width="16" height="12" fill="{color}" stroke="#999" stroke-width=".5"/>'
                     f'<text x="{px + 24}" y="{y + 10}" font-size="12" fill="#333">{label}</text>')
        y += 18
    panel.append(f'<rect x="{px}" y="{y}" width="16" height="12" fill="{NO_DATA}"/>'
                 f'<text x="{px + 24}" y="{y + 10}" font-size="12" fill="#333">No data (not covered or feed failed)</text>')
    y += 22

    def table(title_text, rows, y):
        y += 22
        panel.append(f'<text x="{px}" y="{y}" font-size="13" font-weight="bold" fill="#222">{_esc(title_text)}</text>')
        y += 18
        panel.append(f'<text x="{px + 16}" y="{y}" font-size="11" fill="#666">Area</text>'
                     f'<text x="{px + 250}" y="{y}" font-size="11" fill="#666" text-anchor="end">Out</text>'
                     f'<text x="{px + 310}" y="{y}" font-size="11" fill="#666" text-anchor="end">%</text>')
        for label, out, p in rows:
            y += 17
            panel.append(f'<rect x="{px}" y="{y - 10}" width="10" height="10" fill="{map_color(p)}"/>'
                         f'<text x="{px + 16}" y="{y}" font-size="12" fill="#333">{_esc(label)}</text>'
                         f'<text x="{px + 250}" y="{y}" font-size="12" fill="#333" text-anchor="end">{out:,}</text>'
                         f'<text x="{px + 310}" y="{y}" font-size="12" fill="#333" text-anchor="end">{_esc(_pct_label(p))}</text>')
        if not rows:
            y += 17
            panel.append(f'<text x="{px + 16}" y="{y}" font-size="12" fill="#333">No outages reported</text>')
        return y

    for t_title, t_rows in (extra_tables or []):
        y = table(t_title, t_rows, y)
    y = table(table_title, table_rows, y)

    width = px + 330
    height = int(max(top + map_h + pad, y + 24))
    svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
           f'viewBox="0 0 {width} {height}" font-family="Helvetica, Arial, sans-serif">',
           f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
           f'<text x="{pad}" y="32" font-size="22" font-weight="bold" fill="#222">{_esc(title)}</text>',
           f'<text x="{pad}" y="55" font-size="13" fill="#555">{_esc(subtitle)}</text>',
           *parts_map, *panel, "</svg>"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(svg))


def write_maps(out_dir, totals, geo, now, failed):
    feats = geo.shapes["features"]
    stamp = _eastern(now)
    fail_note = f" · feeds down: {', '.join(sorted(failed))}" if failed else ""

    def rows_for(fipses, limit):
        rows = []
        for f in fipses:
            t = totals.get(f)
            if t and t["out"] > 0:
                c = geo.county[f]
                rows.append((f"{c['name']}, {c['state']}", t["out"], pct(t["out"], t["served"])))
        rows.sort(key=lambda r: (-r[1], r[0]))
        return rows[:limit]

    state_rows = []
    for st in STATES:
        fs = [f for f, c in geo.county.items() if c["state"] == st and f in totals and totals[f]["utils"]]
        out = sum(totals[f]["out"] for f in fs)
        served = sum(totals[f]["served"] for f in fs)
        if served:
            state_rows.append((STATE_TITLES[st], out, pct(out, served)))
    total_out = sum(t["out"] for t in totals.values())
    draw_map(os.path.join(out_dir, "maps", "region.svg"), feats, totals, geo,
             "Northeast & Mid-Atlantic power outages",
             f"{stamp} · {total_out:,} customers out{fail_note}",
             "Hardest-hit counties", rows_for(geo.county.keys(), 15),
             map_w=600, extra_tables=[("By state", state_rows)])

    for st in STATES:
        if st == "DC":
            continue
        group = ["MD", "DC"] if st == "MD" else [st]
        sf = [f for f in feats if f["properties"]["state"] in group]
        fipses = [f["properties"]["fips"] for f in sf]
        out = sum(totals[f]["out"] for f in fipses if f in totals)
        label = "Maryland & DC" if st == "MD" else STATE_TITLES[st]
        draw_map(os.path.join(out_dir, "maps", f"{st}.svg"), sf, totals, geo,
                 f"{label} power outages", f"{stamp} · {out:,} customers out{fail_note}",
                 "Counties with outages", rows_for(fipses, 30), map_w=520)


# --------------------------------------------------------------------------- #
# Main run
# --------------------------------------------------------------------------- #

def append_csv(path, fields, rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def run(out_dir, utilities=UTILITIES, now=None, workers=8):
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    ref = os.path.join(out_dir, "reference")
    town_csv = os.path.join(ref, "town_county.csv")
    town_error = None
    try:
        ensure_town_lookup(town_csv)
    except Exception as e:  # noqa: BLE001
        town_error = f"town lookup unavailable: {e}"
        print(f"[warn] {town_error}", file=sys.stderr)
    geo = Geo(COUNTY_SHAPES, town_csv)

    cov_path = os.path.join(ref, "coverage.json")
    coverage = {}
    if os.path.exists(cov_path):
        with open(cov_path, encoding="utf-8") as f:
            coverage = json.load(f)

    def work(u):
        try:
            return u, FETCHERS[u["type"]](u), None
        except Exception as e:  # noqa: BLE001
            return u, None, str(e)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(work, utilities))

    results, runs, by_util_rows, unmatched_rows, errors = {}, [], [], [], []
    for u, records, err in outcomes:
        uid = u["id"]
        if err is None:
            uses_towns = any("town" in r for r in records)
            if uses_towns and not geo.towns:
                err = town_error or "town lookup missing"
        if err is not None:
            results[uid] = None
            coverage.setdefault(uid, {})
            runs.append({"timestamp_utc": ts, "utility": uid, "status": "FAILED", "counties": 0,
                         "customers_out": "", "unmatched": "", "error": err[:300]})
            errors.append(f"{ts}\t{uid}\t{err}")
            print(f"[FAIL] {uid}: {err}", file=sys.stderr)
            continue
        agg, unmatched = to_counties(records, geo)
        results[uid] = agg
        cov = coverage.setdefault(uid, {})
        for fips, a in agg.items():
            if a["served"]:
                cov[fips] = a["served"]
            else:
                cov.setdefault(fips, 0)
        for st, name, o in unmatched:
            unmatched_rows.append({"utility": uid, "state": st, "name": name, "customers_out": o})
        for fips, a in agg.items():
            if a["out"] > 0:
                c = geo.county[fips]
                by_util_rows.append({"timestamp_utc": ts, "utility": uid, "state": c["state"],
                                     "county": c["name"], "fips": fips, "customers_out": a["out"],
                                     "customers_out_masked": int(a["masked"]),
                                     "customers_served": a["served"]})
        total = sum(a["out"] for a in agg.values())
        runs.append({"timestamp_utc": ts, "utility": uid, "status": "ok", "counties": len(agg),
                     "customers_out": total, "unmatched": len(unmatched), "error": ""})
        print(f"[ok]   {uid}: {len(agg)} counties, {total:,} out"
              + (f", {len(unmatched)} unmatched names" if unmatched else ""))

    totals = build_totals(results, coverage, geo)
    failed = {uid for uid, r in results.items() if r is None}

    total_rows, latest_rows = [], []
    for fips in sorted(totals, key=lambda f: (geo.county[f]["state"], geo.county[f]["name"])):
        t = totals[fips]
        c = geo.county[fips]
        row = {"timestamp_utc": ts, "state": c["state"], "county": c["name"], "fips": fips,
               "customers_out": t["out"], "customers_served": t["served"],
               "pct_out": pct(t["out"], t["served"]), "utilities": "|".join(sorted(t["utils"])),
               "partial": int(bool(t["failed"]))}
        latest_rows.append(row)
        if t["out"] > 0:
            total_rows.append(row)

    day_dir = os.path.join(out_dir, now.strftime("%Y"), now.strftime("%m"))
    day = now.strftime("%Y-%m-%d")
    total_fields = ["timestamp_utc", "state", "county", "fips", "customers_out",
                    "customers_served", "pct_out", "utilities", "partial"]
    append_csv(os.path.join(day_dir, f"{day}.csv"), total_fields, total_rows)
    append_csv(os.path.join(day_dir, f"{day}_by_utility.csv"),
               ["timestamp_utc", "utility", "state", "county", "fips", "customers_out",
                "customers_out_masked", "customers_served"], by_util_rows)
    append_csv(os.path.join(day_dir, "runs.csv"),
               ["timestamp_utc", "utility", "status", "counties", "customers_out", "unmatched", "error"], runs)

    os.makedirs(ref, exist_ok=True)
    with open(os.path.join(out_dir, "latest.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=total_fields)
        w.writeheader()
        w.writerows(latest_rows)
    with open(cov_path, "w", encoding="utf-8") as f:
        json.dump(coverage, f, indent=0, sort_keys=True)
    with open(os.path.join(ref, "unmatched_names.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["utility", "state", "name", "customers_out"])
        w.writeheader()
        w.writerows(unmatched_rows)
    if errors:
        with open(os.path.join(out_dir, "errors.log"), "a", encoding="utf-8") as f:
            f.write("\n".join(errors) + "\n")

    write_maps(out_dir, totals, geo, now, failed)
    return totals, errors


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="data", help="output directory (default: ./data)")
    args = p.parse_args()
    _, errors = run(args.out)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()

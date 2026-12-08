#!/usr/bin/env python3
"""
NJ power outage archiver.

Polls the public outage maps of New Jersey's four investor-owned utilities
and appends county-level customer outage counts to monthly CSV files.

  PSE&G, JCP&L, Atlantic City Electric  -> Kubra StormCenter (current API)
  Rockland Electric (Orange & Rockland) -> Kubra StormCenter (legacy files)

Usage:
  python poll_outages.py                 # poll once, write CSVs under ./data
  python poll_outages.py --save-raw      # also keep gzipped raw responses
  python poll_outages.py --out /path     # write somewhere else

Standard library only (Python 3.8+). Exits with status 1 if any utility
failed, after saving whatever succeeded, so a scheduler can alert you.
"""

import argparse
import csv
import gzip
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

# Contact info helps utilities reach you instead of blocking you.
USER_AGENT = os.environ.get(
    "OUTAGE_ARCHIVER_UA",
    "nj-outage-archiver/1.0 (personal research; set OUTAGE_ARCHIVER_UA to add contact)",
)

KUBRA = "https://kubra.io"

UTILITIES = [
    {
        "id": "PSEG",
        "name": "PSE&G",
        "type": "kubra",
        "stormcenter": "79d82478-c10a-4956-a045-89de3cda618c",
        "view": "bdb7f5be-1c1a-46fa-862e-ebdf21851d2e",
    },
    {
        "id": "JCPL",
        "name": "Jersey Central Power & Light",
        "type": "kubra",
        "stormcenter": "6c715f0e-bbec-465f-98cc-0b81623744be",
        "view": "fcd7c23d-de37-4471-8ca3-37c3260f94fa",
    },
    {
        "id": "ACE",
        "name": "Atlantic City Electric",
        "type": "kubra",
        "stormcenter": "4b4c1b8f-d2fe-4d2a-877d-a704f764db98",
        "view": "f9accd4d-75d9-4e7a-ad5b-d81abd62b2ed",
    },
    {
        "id": "RECO",
        "name": "Rockland Electric (O&R)",
        "type": "kubra_legacy",
        "base": "https://outagemap.oru.com/resources/data/external/interval_generation_data/",
        "report": "report_nj.json",
    },
]

DETAIL_FIELDS = [
    "timestamp_utc", "utility", "county", "customers_out",
    "customers_out_masked", "customers_served", "source_updated",
]
TOTAL_FIELDS = [
    "timestamp_utc", "county", "customers_out", "customers_served",
    "pct_out", "utilities_reporting",
]


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

def get_json(url, retries=2, timeout=30):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #

def _cust_a(node):
    """Return (customers_out, masked) from a Kubra cust_a field.

    Kubra sometimes hides small counts: {"val": 4, "mask": 5} means the map
    shows "<5". We keep the reported val and flag it.
    """
    ca = node.get("cust_a")
    if isinstance(ca, dict):
        return int(ca.get("val") or 0), bool(ca.get("mask"))
    return int(ca or 0), False


def _norm_county(name):
    name = (name or "").strip().upper()
    if name.endswith(" COUNTY"):
        name = name[: -len(" COUNTY")]
    return name


def find_kubra_counties(areas):
    """Recursively collect nodes whose key is 'county' (current Kubra format).

    Skips any state node that is not New Jersey, in case a feed covers
    several states.
    """
    out = []
    for node in areas or []:
        key = (node.get("key") or "").lower()
        if key == "state" and _norm_county(node.get("name")) not in ("NEW JERSEY", "NJ"):
            continue
        if key == "county":
            out.append(node)
        else:
            out.extend(find_kubra_counties(node.get("areas")))
    return out


def legacy_counties(areas):
    """Legacy Kubra report: optional unnamed state node -> counties -> towns."""
    nodes = areas or []
    if len(nodes) == 1 and not nodes[0].get("area_name") and nodes[0].get("areas"):
        nodes = nodes[0]["areas"]
    return [n for n in nodes if n.get("area_name")]


# --------------------------------------------------------------------------- #
# Fetchers -> (rows, raw_payload)
# --------------------------------------------------------------------------- #

def fetch_kubra(u):
    base = f"{KUBRA}/stormcenter/api/v1/stormcenters/{u['stormcenter']}/views/{u['view']}"
    state = get_json(f"{base}/currentState?preview=false")
    deployment = state["stormcenterDeploymentId"]
    data_path = state["data"]["interval_generation_data"]
    config = get_json(f"{base}/configuration/{deployment}?preview=false")

    reports = (
        config.get("config", {}).get("reports", {}).get("data", {})
        .get("interval_generation_data", [])
    )
    if not reports:
        raise RuntimeError("no reports listed in Kubra configuration")

    source_updated = ""
    try:
        summary = get_json(f"{KUBRA}/{data_path}/public/summary-1/data.json")
        source_updated = summary.get("summaryFileData", {}).get("date_generated", "")
    except Exception:  # noqa: BLE001 - timestamp is nice-to-have
        pass

    for rep in reports:
        payload = get_json(f"{KUBRA}/{data_path}/{rep['source']}")
        counties = find_kubra_counties(payload.get("file_data", {}).get("areas"))
        if counties:
            rows = []
            for c in counties:
                out, masked = _cust_a(c)
                rows.append({
                    "county": _norm_county(c.get("name")),
                    "customers_out": out,
                    "customers_out_masked": int(masked),
                    "customers_served": int(c.get("cust_s") or 0),
                    "source_updated": source_updated,
                })
            return rows, payload
    raise RuntimeError("no report with county-level areas found")


def fetch_kubra_legacy(u):
    meta = get_json(u["base"] + "metadata.json")
    directory = meta["directory"]
    source_updated = ""
    try:
        d = get_json(f"{u['base']}{directory}/data.json")
        source_updated = d.get("summaryFileData", {}).get("date_generated", "")
    except Exception:  # noqa: BLE001
        pass
    payload = get_json(f"{u['base']}{directory}/{u['report']}")
    counties = legacy_counties(payload.get("file_data", {}).get("areas"))
    if not counties:
        raise RuntimeError("no county-level areas in legacy report")
    rows = []
    for c in counties:
        out, masked = _cust_a(c)
        rows.append({
            "county": _norm_county(c.get("area_name")),
            "customers_out": out,
            "customers_out_masked": int(masked),
            "customers_served": int(c.get("cust_s") or 0),
            "source_updated": source_updated,
        })
    return rows, payload


FETCHERS = {"kubra": fetch_kubra, "kubra_legacy": fetch_kubra_legacy}


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def append_csv(path, fields, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


def county_totals(detail_rows, ts):
    agg = {}
    for r in detail_rows:
        a = agg.setdefault(r["county"], {"out": 0, "served": 0, "utils": set()})
        a["out"] += r["customers_out"]
        a["served"] += r["customers_served"]
        a["utils"].add(r["utility"])
    rows = []
    for county in sorted(agg):
        a = agg[county]
        pct = round(100 * a["out"] / a["served"], 3) if a["served"] else ""
        rows.append({
            "timestamp_utc": ts,
            "county": county,
            "customers_out": a["out"],
            "customers_served": a["served"],
            "pct_out": pct,
            "utilities_reporting": "|".join(sorted(a["utils"])),
        })
    return rows


COUNTY_SHAPES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nj_counties.geojson")

# (upper bound of % customers out, fill color, legend label)
MAP_SCALE = [
    (0.0, "#e8f0e8", "No outages"),
    (0.1, "#fde9a9", "Under 0.1%"),
    (1.0, "#fdb863", "0.1% to 1%"),
    (5.0, "#f46d43", "1% to 5%"),
    (15.0, "#d73027", "5% to 15%"),
    (float("inf"), "#7f0000", "15% or more"),
]


def _map_color(pct):
    for limit, color, label in MAP_SCALE:
        if pct <= limit:
            return color, label
    return MAP_SCALE[-1][1], MAP_SCALE[-1][2]


def write_map(out_dir, totals, ts):
    """Write data/latest_map.geojson. GitHub draws .geojson files as a map."""
    if not os.path.exists(COUNTY_SHAPES):
        print(f"[warn] {COUNTY_SHAPES} not found; skipping map", file=sys.stderr)
        return
    with open(COUNTY_SHAPES, encoding="utf-8") as f:
        shapes = json.load(f)
    by_county = {r["county"]: r for r in totals}
    features = []
    for feat in shapes["features"]:
        county = feat["properties"]["county"]
        r = by_county.get(county)
        if r and r["customers_served"]:
            pct = float(r["pct_out"] or 0)
            color, label = _map_color(pct)
            props = {
                "County": county.title(),
                "Customers out": f"{r['customers_out']:,}",
                "Customers served": f"{r['customers_served']:,}",
                "Percent out": f"{pct:.2f}%",
                "Level": label,
                "Utilities": r["utilities_reporting"].replace("|", ", "),
            }
        else:
            color = "#bdbdbd"
            props = {"County": county.title(), "Level": "No data this run"}
        props["Updated (UTC)"] = ts
        props.update({"fill": color, "fill-opacity": 0.75, "stroke": "#555555",
                      "stroke-width": 1, "stroke-opacity": 0.8})
        features.append({"type": "Feature", "properties": props, "geometry": feat["geometry"]})
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "latest_map.geojson"), "w", encoding="utf-8") as f:
        json.dump({"type": "FeatureCollection", "features": features}, f, separators=(",", ":"))


def _esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _eastern(now):
    try:
        from zoneinfo import ZoneInfo
        return now.astimezone(ZoneInfo("America/New_York")).strftime("%b %d, %Y %I:%M %p ET")
    except Exception:  # noqa: BLE001
        return now.strftime("%b %d, %Y %H:%M UTC")


def _pct_label(pct):
    return "<0.01" if 0 < pct < 0.01 else f"{pct:.2f}"


def write_svg_map(out_dir, totals, now):
    """Write data/latest_map.svg: colored county map, legend and county table."""
    import math
    if not os.path.exists(COUNTY_SHAPES):
        return
    with open(COUNTY_SHAPES, encoding="utf-8") as f:
        shapes = json.load(f)
    by_county = {r["county"]: r for r in totals}

    # Simple projection: longitude scaled by cos(latitude) so NJ isn't squashed.
    lon0, lon1, lat0, lat1 = -75.62, -73.88, 38.90, 41.38
    k = math.cos(math.radians(40.1))
    map_w, pad, top = 400, 20, 70
    scale = map_w / ((lon1 - lon0) * k)
    map_h = (lat1 - lat0) * scale

    def xy(pt):
        return (pad + (pt[0] - lon0) * k * scale, top + (lat1 - pt[1]) * scale)

    paths = []
    for feat in shapes["features"]:
        county = feat["properties"]["county"]
        geom = feat["geometry"]
        polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        d = ""
        for poly in polys:
            for ring in poly:
                pts = [xy(p) for p in ring]
                d += "M" + "L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + "Z"
        r = by_county.get(county)
        if r and r["customers_served"]:
            color, _ = _map_color(float(r["pct_out"] or 0))
            tip = f"{county.title()}: {r['customers_out']:,} out of {r['customers_served']:,} ({float(r['pct_out'] or 0):.2f}%)"
        else:
            color, tip = "#bdbdbd", f"{county.title()}: no data this run"
        paths.append(f'<path d="{d}" fill="{color}" stroke="#ffffff" stroke-width="1">'
                     f'<title>{_esc(tip)}</title></path>')

    width = pad + map_w + 40 + 300
    height = int(max(top + map_h + pad, 640))
    px = pad + map_w + 40  # right panel x
    total_out = sum(r["customers_out"] for r in totals)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="Helvetica, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{pad}" y="32" font-size="22" font-weight="bold" fill="#222">NJ power outages by county</text>',
        f'<text x="{pad}" y="54" font-size="13" fill="#555">{_esc(_eastern(now))} · '
        f'{total_out:,} customers out statewide (PSE&amp;G, JCP&amp;L, ACE, RECO)</text>',
        *paths,
        f'<text x="{px}" y="{top + 8}" font-size="14" font-weight="bold" fill="#222">% of customers out</text>',
    ]
    y = top + 22
    for _, color, label in MAP_SCALE:
        parts.append(f'<rect x="{px}" y="{y}" width="16" height="12" fill="{color}" stroke="#999" stroke-width=".5"/>')
        parts.append(f'<text x="{px + 24}" y="{y + 10}" font-size="12" fill="#333">{label}</text>')
        y += 18
    parts.append(f'<rect x="{px}" y="{y}" width="16" height="12" fill="#bdbdbd"/>')
    parts.append(f'<text x="{px + 24}" y="{y + 10}" font-size="12" fill="#333">No data this run</text>')

    y += 38
    parts.append(f'<text x="{px}" y="{y}" font-size="12" font-weight="bold" fill="#222">County</text>')
    parts.append(f'<text x="{px + 190}" y="{y}" font-size="12" font-weight="bold" fill="#222" text-anchor="end">Out</text>')
    parts.append(f'<text x="{px + 260}" y="{y}" font-size="12" font-weight="bold" fill="#222" text-anchor="end">%</text>')
    y += 6
    rows = sorted(by_county.values(), key=lambda r: (-r["customers_out"], r["county"]))
    for r in rows:
        y += 18
        color, _ = _map_color(float(r["pct_out"] or 0))
        parts.append(f'<rect x="{px}" y="{y - 10}" width="10" height="10" fill="{color}"/>')
        parts.append(f'<text x="{px + 16}" y="{y}" font-size="12" fill="#333">{_esc(r["county"].title())}</text>')
        parts.append(f'<text x="{px + 190}" y="{y}" font-size="12" fill="#333" text-anchor="end">{r["customers_out"]:,}</text>')
        parts.append(f'<text x="{px + 260}" y="{y}" font-size="12" fill="#333" text-anchor="end">{_esc(_pct_label(float(r["pct_out"] or 0)))}</text>')
    parts.append("</svg>")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "latest_map.svg"), "w", encoding="utf-8") as f:
        f.write("\n".join(parts))


def run(out_dir, save_raw=False, utilities=UTILITIES, now=None):
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    month_dir = os.path.join(out_dir, now.strftime("%Y-%m"))

    detail, errors = [], []
    for u in utilities:
        try:
            rows, raw = FETCHERS[u["type"]](u)
            for r in rows:
                r["timestamp_utc"] = ts
                r["utility"] = u["id"]
            detail.extend(rows)
            if save_raw:
                raw_dir = os.path.join(out_dir, "raw", now.strftime("%Y/%m/%d"))
                os.makedirs(raw_dir, exist_ok=True)
                fn = os.path.join(raw_dir, f"{u['id']}_{now.strftime('%H%M%S')}Z.json.gz")
                with gzip.open(fn, "wt", encoding="utf-8") as f:
                    json.dump(raw, f)
            print(f"[ok]   {u['id']}: {len(rows)} counties, "
                  f"{sum(r['customers_out'] for r in rows)} customers out")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{ts}\t{u['id']}\t{e}")
            print(f"[FAIL] {u['id']}: {e}", file=sys.stderr)

    if detail:
        append_csv(os.path.join(month_dir, "county_outages_by_utility.csv"), DETAIL_FIELDS, detail)
        totals = county_totals(detail, ts)
        append_csv(os.path.join(month_dir, "county_outages_nj.csv"), TOTAL_FIELDS, totals)
        write_map(out_dir, totals, ts)
        write_svg_map(out_dir, totals, now)
    if errors:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "errors.log"), "a", encoding="utf-8") as f:
            f.write("\n".join(errors) + "\n")
    return detail, errors


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="data", help="output directory (default: ./data)")
    p.add_argument("--save-raw", action="store_true", help="also save gzipped raw responses")
    args = p.parse_args()
    _, errors = run(args.out, save_raw=args.save_raw)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()

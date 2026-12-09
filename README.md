# Northeast & Mid-Atlantic power outage archiver

![Latest regional outage map](data/maps/region.svg)

**State maps:** [Maine](data/maps/ME.svg) · [New Hampshire](data/maps/NH.svg) · [Vermont](data/maps/VT.svg) · [Massachusetts](data/maps/MA.svg) · [Rhode Island](data/maps/RI.svg) · [Connecticut](data/maps/CT.svg) · [New York](data/maps/NY.svg) · [New Jersey](data/maps/NJ.svg) · [Pennsylvania](data/maps/PA.svg) · [Delaware](data/maps/DE.svg) · [Maryland & DC](data/maps/MD.svg) · [Virginia](data/maps/VA.svg)

Every 15 minutes this collects customer outage counts from the public outage maps of the region's major electric utilities, converts them to county level, and saves them here. Open a map and hover over a county to see its numbers.

## Utilities covered (21 feeds)

| State | Utilities |
|---|---|
| NJ | PSE&G, JCP&L, Atlantic City Electric, Rockland Electric |
| NY | Con Edison, National Grid, PSEG Long Island, Central Hudson, Orange & Rockland |
| PA | PECO, PPL, FirstEnergy PA (Met-Ed, Penelec, Penn Power, West Penn) |
| MD / DC | BGE, Pepco, Delmarva, Potomac Edison |
| DE | Delmarva |
| VA | Dominion Energy |
| MA | National Grid, Eversource |
| CT | Eversource |
| NH | Eversource |
| VT | Green Mountain Power |
| ME | Versant Power |
| RI | Rhode Island Energy |

**Not covered:**
- NYSEG, RG&E, Central Maine Power and United Illuminating. Their parent company's outage data requires an access key.
- Duquesne Light (Pittsburgh), Unitil and Liberty. Their maps use systems I couldn't confirm a usable feed for.
- Appalachian Power (southwest Virginia), not added yet.
- Co-ops and municipal utilities.

Counties served mainly by these utilities show as gray ("no data") or will undercount. That includes much of upstate NY around Rochester and Binghamton, southern Maine, New Haven, and Pittsburgh.

## Output files

| File | What it is |
|---|---|
| `data/YYYY/MM/YYYY-MM-DD.csv` | Each run's counties **with outages**, all utilities added up |
| `data/YYYY/MM/YYYY-MM-DD_by_utility.csv` | The same, split by utility |
| `data/YYYY/MM/runs.csv` | Every utility on every run: ok or FAILED, with the error |
| `data/latest.csv` | Every covered county from the latest run, including zeros |
| `data/maps/*.svg` | The maps |
| `data/reference/` | Lookup tables the script builds and maintains (see below) |

The daily files only list counties with at least one customer out, which keeps the repo small. A county missing from a run had 0 outages, as long as its utilities show `ok` in `runs.csv` for that run.

Columns:
- `partial=1` means a utility serving that county failed on that run, so the number is too low.
- `customers_out_masked=1` means the utility hid a small count; Atlantic City Electric and PSEG Long Island show "<5".

## How counties are worked out

- Most utilities report by county directly.
- Eversource and Green Mountain Power report by town. The script maps each town to its county using the Census Bureau's list of towns, which it downloads once into `data/reference/town_county.csv`.
- Town or county names that can't be matched are listed in `data/reference/unmatched_names.csv`. If that file fills up, those names need adding to the lookup.
- Some feeds (PPL, for example) only list counties that currently have outages. `data/reference/coverage.json` remembers which counties each utility serves, so those counties correctly show 0 instead of "no data".
- Connecticut uses its 8 historical counties, not the 2022 planning regions.
- Virginia's independent cities are separate from counties, e.g. "Richmond city" vs Richmond County.

## When a utility breaks

Utilities change their maps from time to time. Check `runs.csv` or `data/errors.log` to see which one failed. For Kubra-based maps (most of them), open the utility's outage map in Chrome and press F12. Go to Network, reload the page, and find the request containing `stormcenters/<id>/views/<id>/currentState`. Copy those two IDs into that utility's entry in `UTILITIES` in `poll_outages.py`.

## Running it on your own computer

```bash
python3 poll_outages.py --out data
```

Requires Python 3.9 or newer. There are no packages to install.

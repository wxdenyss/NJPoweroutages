# NJ power outage archiver

![Latest NJ outage map](data/latest_map.svg)

*The map updates on every run. Open [data/latest_map.svg](data/latest_map.svg) and hover over a county to see its numbers.*

Every 15 minutes this saves county-level customer outage counts from New Jersey's four investor-owned utilities:

| ID | Utility | Source |
|----|---------|--------|
| PSEG | PSE&G | Kubra StormCenter (outagecenter.pseg.com) |
| JCPL | Jersey Central Power & Light | Kubra StormCenter (outages-nj.firstenergycorp.com) |
| ACE | Atlantic City Electric | Kubra StormCenter (atlanticcityelectric.com outage map) |
| RECO | Rockland Electric (O&R) | Legacy Kubra files (outagemap.oru.com) |

Not covered: municipal utilities (for example Vineland, Butler, Madison) and Sussex Rural Electric Co-op. Together they serve a small share of NJ customers.

## Output

The script writes one folder per month under `data/`:

- `county_outages_nj.csv` has one row per county per poll. It adds up all utilities serving that county: `customers_out`, `customers_served`, `pct_out`, and `utilities_reporting`.
- `county_outages_by_utility.csv` has the same data split by utility. `customers_out_masked=1` means the utility hid a small count (ACE shows "<5" on its map). The stored number is the value the feed reported.
- `errors.log` records any failed polls.

The script also writes `data/latest_map.svg`, which is replaced on every run and shown at the top of this page. It's a county map colored by percent of customers out, with a table of counties. Gray means no data came in for that county on the last run. `data/latest_map.geojson` holds the same numbers for use in GIS tools such as QGIS. This needs `nj_counties.geojson` (county boundaries from the US Census, through Plotly's datasets) in the same folder as the script.

If a utility fails on a run, that run's county totals will be missing its customers. Check `utilities_reporting` before comparing runs.

With `--save-raw`, the script also keeps the gzipped raw feed responses under `data/raw/`. This roughly adds 1–2 GB a year, which is too big for a GitHub repo, so use it only on your own machine or a server.

## Option A: GitHub Actions (free, no computer needed)

1. Create a new GitHub repository (private is fine) and upload these files, including `.github/workflows/poll.yml`.
2. Go to **Settings → Actions → General → Workflow permissions** and choose **Read and write permissions**.
3. Go to the **Actions** tab, open **Poll NJ outages**, and click **Run workflow** to test it. Check that `data/` appears in the repo.

After that it runs on its own. If any utility fails, the run is marked failed, and GitHub emails you by default.

Things to know:
- GitHub often delays scheduled runs by 5–20 minutes when it's busy, and sometimes skips them. Each row has its own timestamp, so you can see where the gaps are.
- GitHub turns off scheduled workflows in public repos after 60 days with no activity. The data commits count as activity, so this normally isn't a problem.

## Option B: your own computer or server

Requires Python 3.8 or newer. There are no packages to install.

```bash
python3 poll_outages.py --out data --save-raw
```

To run it every 15 minutes with cron (Mac/Linux), use `crontab -e`:

```
*/15 * * * * cd /path/to/nj-outage-archiver && /usr/bin/python3 poll_outages.py --save-raw >> poll.log 2>&1
```

On Windows, create a Task Scheduler task that repeats every 15 minutes.

## When it breaks

Utilities sometimes move their maps. If a utility starts failing:

1. Open its outage map in Chrome and press F12. Go to Network, choose Fetch/XHR, and reload the page.
2. For Kubra maps, find the request containing `stormcenters/<id>/views/<id>/currentState`. Copy those two IDs into `UTILITIES` in `poll_outages.py`.

Set the `OUTAGE_ARCHIVER_UA` environment variable to a User-Agent that includes your contact info. Keep the 15-minute interval. The utilities' own data only updates about that often anyway.

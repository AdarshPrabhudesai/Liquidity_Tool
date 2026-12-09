"""Write data/wrds_summary.json: per-ticker WRDS summary statistics (spread/depth profiles by
30-minute bucket, square-root impact fit, Kyle's lambda, venue shares) for every ticker in
data/wrds/. No raw trades, quotes or per-day series go into it.

Use it to run the app somewhere the raw extracts aren't (e.g. upload it to Render as a Secret File).

    python -m wrds_tools.export_summary [--out PATH]
"""
import argparse

from backend import wrds_store


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=None, help="output path (default data/wrds_summary.json)")
    r = wrds_store.export_summaries(ap.parse_args().out)
    print(f"wrote {r['tickers']} tickers, {r['bytes'] / 1024:.0f} KB -> {r['path']}")
    for tk, e in r["errors"].items():
        print(f"  skipped {tk}: {e}")


if __name__ == "__main__":
    main()

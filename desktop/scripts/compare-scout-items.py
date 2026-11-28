"""Compare two POE2 Scout SnapshotPairs captures from the SAME league (offline).

Reports newly observed and no-longer-observed currency IDs, not game additions
or removals. Supply the matching build's local_base_price_coverage.csv to
distinguish an observed upstream item from a displayed local quote.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "物价补丁/tools"))
from build_poe2scout_price_patch import choose_best_prices, collect_price_observations


def snapshot(path):
    pairs = json.loads(path.read_bytes())
    if not isinstance(pairs, list) or not pairs:
        raise ValueError(f"Not a nonempty SnapshotPairs capture: {path}")
    items = {}
    for pair in pairs:
        for side in ("CurrencyOne", "CurrencyTwo"):
            item = pair[side]
            key = item["ApiId"]
            identity = (item["Text"], item.get("BaseItemTypeId") or "")
            if key in items and items[key] != identity:
                raise ValueError(f"Ambiguous item identity: {key}")
            items[key] = identity
    return items, choose_best_prices(collect_price_observations(pairs), [])


def compare(before, after, coverage):
    previous, _ = snapshot(before)
    current, quotes = snapshot(after)
    with coverage.open(encoding="utf-8-sig", newline="") as f:
        local = {row["metadata_path"]: row for row in csv.DictReader(f)}
    added = []
    for key in sorted(current.keys() - previous.keys()):
        name, path = current[key]
        row = local.get(path, {})
        quote = quotes.get(key)
        added.append({"id": key, "name": name, "metadata_path": path,
                      "snapshot_relative_price": str(quote.price_exalted) if quote else None,
                      "local_status": row.get("status", "not_in_local_base_inventory"),
                      "local_price": row.get("price") or None, "local_source": row.get("source_pair") or None})
    return {"before_ids": len(previous), "after_ids": len(current), "newly_observed": added,
            "not_observed_now": sorted(previous.keys() - current.keys())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "coverage", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    report = compare(args.before, args.after, args.coverage)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

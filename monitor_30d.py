#!/usr/bin/env python3
"""Independent 30-day Open Field snapshots; no positional API assumptions."""
import json
import time
from pathlib import Path
from urllib.error import HTTPError

from combat_source import fetch_page_snapshot, save_run_status
from monitor_inf import PAIRS as INF, utc_now
from monitor_cav import PAIRS as CAV
from monitor_archer import PAIRS as ARCH

ROOT = Path(__file__).resolve().parent
SCENARIO = "30d/openField"
SOURCE_RANGE = "1m"
GROUPS = {"inf": INF, "cav": CAV, "archer": ARCH}


def collect():
    denied = None
    for group, pairs in GROUPS.items():
        path = ROOT / "data" / f"trades_{group}_30d.json"
        report = ROOT / f"REPORT_{group.upper()}_30D.md"
        store = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if store.get("scenario") != SCENARIO:
            store = {"scenario": SCENARIO, "snapshots": {}, "history": []}
        store["sourceRange"] = SOURCE_RANGE
        now = utc_now()
        results = {}
        for name, p, s, *_ in pairs:
            key = f"{p}-{s}"
            prior = store["snapshots"].get(key)
            if prior and (prior.get("primary"), prior.get("secondary")) != (p, s):
                prior = None
            snapshot, error, status = None, None, "error"
            if denied:
                error = denied
            else:
                try:
                    snapshot = fetch_page_snapshot(p, s, window_key=SOURCE_RANGE)
                    if prior and snapshot["generatedAtMs"] < prior["generatedAtMs"]:
                        raise ValueError("Source older than stored snapshot")
                    if prior and snapshot["generatedAtMs"] == prior["generatedAtMs"]:
                        if "buildQuality" not in snapshot and "buildQuality" in prior:
                            snapshot["buildQuality"] = prior["buildQuality"]
                        status = "revised" if any(prior.get(k) != v for k, v in snapshot.items()) else "unchanged"
                    else:
                        status = "new"
                except HTTPError as exc:
                    snapshot = None
                    error = f"HTTP {exc.code}"
                    if exc.code in (401, 403, 429):
                        denied = f"Collection stopped after HTTP {exc.code}"
                except Exception as exc:
                    snapshot = None
                    error = f"{type(exc).__name__}: {str(exc)[:400]}"
                time.sleep(1)
            if snapshot:
                snapshot["checkedAtUTC"] = now
                if status == "new":
                    store["history"].append({"pairing": name, **snapshot})
                store["snapshots"][key] = snapshot
            results[key] = {"ok": bool(snapshot), "snapshot": snapshot or prior, "status": status, "error": error}
            print(f"30d {name}: {status} | {error or snapshot['tradePercent']}", flush=True)
        store["lastCheckedAtUTC"] = now
        save_run_status(store, results)
        store["history"] = store["history"][-2000:]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(store, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        lines = ["# RoK Combat Lab — 30 Days / Open Field", "", f"Checked: {now}", "Source range: 1m / Open Field", "",
                 f"Successful retrievals: {store['lastRunSuccessCount']}/{len(pairs)}", "",
                 "| Pairing | Trade | Battles | Status |", "|---|---:|---:|---|"]
        for name, p, s, *_ in pairs:
            r = results[f"{p}-{s}"]
            snap = r["snapshot"]
            lines.append(f"| {name} | {str(snap['tradePercent']) + '%' if snap else 'N/A'} | {snap['battles'] if snap else 'N/A'} | {r['status']} |")
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    collect()

#!/usr/bin/env python3
"""Shared retrieval and source-freshness logic for the 7d/Open Field monitors.

A successful HTTP request is not proof that rokbattles.com generated new data.
Never replace a verified snapshot with a response carrying an older generation time.
"""
import json
import math
import time
from html.parser import HTMLParser
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

MAX_FRESH_AGE_HOURS = 8
MAX_HTML_BYTES = 32 * 1024 * 1024
ENDPOINT = "https://rokbattles.com/proxy/v2/global/combat-lab"



class _FlightScripts(HTMLParser):
    """Collect all Flight string chunks, including chunks split inside JSON."""
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        self.in_script = tag == "script"

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False

    def handle_data(self, data):
        if not self.in_script:
            return
        marker = "self.__next_f.push("
        decoder = json.JSONDecoder()
        cursor = 0
        while True:
            start = data.find(marker, cursor)
            if start < 0:
                break
            cursor = start + len(marker)
            try:
                flight, stop = decoder.raw_decode(data, cursor)
                cursor = stop
            except ValueError:
                continue
            if (isinstance(flight, list) and len(flight) >= 2
                    and flight[0] == 1 and isinstance(flight[1], str)):
                self.chunks.append(flight[1])


def _flight_records(chunks):
    """Decode JSON Flight rows independently; ignore non-JSON protocol rows."""
    records = {}
    decoder = json.JSONDecoder()
    # Some server-rendered pages send complete records without a trailing
    # newline; others split a record across multiple chunks.
    for stream in ["".join(chunks), *chunks]:
        for line in stream.splitlines():
            key, sep, body = line.partition(":")
            if not sep or not key or any(c not in "0123456789abcdefABCDEF" for c in key):
                continue
            try:
                obj, _ = decoder.raw_decode(body.lstrip())
            except ValueError:
                continue
            records.setdefault(key, obj)
    return records


def _resolve(value, records):
    seen = set()
    while isinstance(value, str) and value.startswith("$"):
        key = value[1:]
        if key in seen or key not in records:
            break
        seen.add(key)
        value = records[key]
    return value


def _objects(value):
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(v for v in item.values() if isinstance(v, (dict, list)))
        elif isinstance(item, list):
            stack.extend(v for v in item if isinstance(v, (dict, list)))


def _parse_fragmented_page_snapshot(html, primary, secondary):
    """Find exact pairing + 7d/Open Field summary in any JSON Flight row."""
    finder = _FlightScripts()
    finder.feed(html)
    records = _flight_records(finder.chunks)
    matches = []
    for tree in records.values():
        for data in _objects(tree):
            if "generatedAtMs" not in data or "pairing" not in data or "ranges" not in data:
                continue
            try:
                pairing = _resolve(data["pairing"], records)
                if (int(pairing["primaryCommanderId"]), int(pairing["secondaryCommanderId"])) != (primary, secondary):
                    continue
                ranges = _resolve(data["ranges"], records)
                window = _resolve(ranges["7d"], records)
                scenarios = _resolve(window["scenarios"], records)
                scenario = _resolve(scenarios["openField"], records)
                summary = _resolve(scenario["summary"], records)
                stamp = int(data["generatedAtMs"])
                gained, lost = int(summary["killPointsGained"]), int(summary["killPointsLost"])
                trade = round(float(summary["weightedTradePercent"]), 4)
                battles, governors = int(summary["battles"]), int(summary["uniqueGovernors"])
                if stamp <= 0 or gained < 0 or lost <= 0 or battles < 0 or governors < 0:
                    continue
                if not math.isfinite(trade) or abs(trade - gained / lost * 100) >= .2:
                    continue
                rates = {k: round(float(summary[k]), 3) for k in ("dps", "sps", "tps", "hps")}
                if not all(math.isfinite(v) and v >= 0 for v in rates.values()):
                    continue
                matches.append({
                    "generatedAtMs": stamp,
                    "generatedAtUTC": datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    "primary": primary, "secondary": secondary,
                    "battles": battles, "uniqueGovernors": governors,
                    "killPointsGained": gained, "killPointsLost": lost,
                    "tradePercent": trade, **rates,
                })
            except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                continue
    if matches:
        return max(matches, key=lambda x: x["generatedAtMs"])
    # Log structure only, not raw HTML, tokens, or any unrelated payload.
    pairs = set()
    windows = set()
    scenarios_found = set()
    matched_pairs = 0
    summaries_found = 0
    for tree in records.values():
        for obj in _objects(tree):
            pairing = _resolve(obj.get("pairing", {}), records)
            if not isinstance(pairing, dict):
                continue
            try:
                ids = (int(pairing["primaryCommanderId"]), int(pairing["secondaryCommanderId"]))
            except (KeyError, TypeError, ValueError):
                continue
            pairs.add(f"{ids[0]}-{ids[1]}")
            if ids != (primary, secondary):
                continue
            matched_pairs += 1
            ranges = _resolve(obj.get("ranges", {}), records)
            if not isinstance(ranges, dict):
                continue
            windows.update(str(k) for k in ranges if k in ("7d", "30d", "180d", "365d", "1y", "6m", "1m"))
            window = _resolve(ranges.get("7d", {}), records)
            if not isinstance(window, dict):
                continue
            scenarios = _resolve(window.get("scenarios", {}), records)
            if not isinstance(scenarios, dict):
                continue
            scenarios_found.update(str(k) for k in scenarios if k in ("all", "openField", "swarming", "rally", "garrison"))
            scenario = _resolve(scenarios.get("openField", {}), records)
            if isinstance(scenario, dict) and isinstance(_resolve(scenario.get("summary"), records), dict):
                summaries_found += 1
    raise ValueError(
        f"No matching 7d/Open field data: {len(finder.chunks)} chunks, {len(records)} JSON rows; "
        f"pairs={','.join(sorted(pairs)[:8]) or 'none'}; target={matched_pairs}; "
        f"windows={','.join(sorted(windows)) or 'none'}; "
        f"scenarios={','.join(sorted(scenarios_found)) or 'none'}; summaries={summaries_found}"
    )


class _LegacyFlightScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.scripts = []
    def handle_starttag(self, tag, attrs):
        self.in_script = tag == "script"
    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
    def handle_data(self, data):
        if self.in_script and "self.__next_f.push(" in data and "generatedAtMs" in data:
            self.scripts.append(data)


def _parse_legacy_page_snapshot(html, primary, secondary):
    """Read the exact 7d/Open field summary embedded in Next.js Flight HTML."""
    finder = _LegacyFlightScripts()
    finder.feed(html)
    for script in finder.scripts:
        start = script.find("self.__next_f.push(")
        raw = script[start + len("self.__next_f.push("):].rstrip()
        if not raw.endswith(")"):
            continue
        flight = json.loads(raw[:-1])
        if not isinstance(flight, list) or len(flight) < 2 or not isinstance(flight[1], str):
            continue
        payload = flight[1]
        if ":" not in payload:
            continue
        tree = json.loads(payload.split(":", 1)[1])
        if not isinstance(tree, list) or len(tree) < 4 or not isinstance(tree[3], dict):
            continue
        data = tree[3].get("data", {})
        pairing = data.get("pairing", {})
        if (pairing.get("primaryCommanderId"), pairing.get("secondaryCommanderId")) != (primary, secondary):
            continue
        summary = data["ranges"]["7d"]["scenarios"]["openField"]["summary"]
        stamp = int(data["generatedAtMs"])
        if stamp <= 0:
            raise ValueError("Invalid site generation timestamp")
        gained, lost = int(summary["killPointsGained"]), int(summary["killPointsLost"])
        trade = round(float(summary["weightedTradePercent"]), 4)
        return {
            "generatedAtMs": stamp,
            "generatedAtUTC": datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "primary": primary, "secondary": secondary,
            "battles": int(summary["battles"]),
            "uniqueGovernors": int(summary["uniqueGovernors"]),
            "killPointsGained": gained, "killPointsLost": lost,
            "tradePercent": trade,
            "dps": round(float(summary["dps"]), 3),
            "sps": round(float(summary["sps"]), 3),
            "tps": round(float(summary["tps"]), 3),
            "hps": round(float(summary["hps"]), 3),
        }
    raise ValueError("No matching 7d/Open field Next.js data found")


def parse_page_snapshot(html, primary, secondary):
    """Preserve the previously proven per-script parser before trying fragments."""
    try:
        return _parse_legacy_page_snapshot(html, primary, secondary)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        return _parse_fragmented_page_snapshot(html, primary, secondary)


def fetch_page_snapshot(primary, secondary):
    url = "https://rokbattles.com/combat-lab?" + urlencode({"primary": primary, "secondary": secondary})
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; RoKCombatTradesMonitor/4.0)", "Accept": "text/html", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=35) as response:
        if response.status != 200:
            raise ValueError(f"HTML HTTP {response.status}")
        # Large pair pages can exceed 8 MiB inside a single Flight script.
        # Read through EOF, with a bounded limit and an explicit overflow error.
        raw = response.read(MAX_HTML_BYTES + 1)
        if len(raw) > MAX_HTML_BYTES:
            raise ValueError(f"HTML response exceeds {MAX_HTML_BYTES} bytes; refusing truncated JSON")
        html = raw.decode("utf-8")
    return parse_page_snapshot(html, primary, secondary)

def site_age_hours(generated_ms):
    return max(0.0, (time.time() * 1000 - generated_ms) / 3_600_000)


def is_fresh(snapshot):
    return bool(snapshot and site_age_hours(snapshot["generatedAtMs"]) <= MAX_FRESH_AGE_HOURS)


def fetch_snapshot(primary, secondary, previous_generated_ms, parser, previous_snapshot=None):
    """Return (verified snapshot, status, error). Status: new, revised, unchanged, error.

    Try up to three requests with unique cache-busting URLs after the first.
    A stale source timestamp or unchanged generation time triggers retries, but
    cannot be refreshed forcibly by query parameters. No data is invented.
    """
    issues = []
    best = None
    for html_attempt in range(2):
        try:
            page_snapshot = fetch_page_snapshot(primary, secondary)
            if previous_generated_ms is None or page_snapshot['generatedAtMs'] >= previous_generated_ms:
                status = 'new' if previous_generated_ms is None or page_snapshot['generatedAtMs'] > previous_generated_ms else ('revised' if isinstance(previous_snapshot, dict) and any(page_snapshot.get(k) != previous_snapshot.get(k) for k in page_snapshot) else 'unchanged')
                return page_snapshot, status, None
            issues.append('HTML page snapshot older than stored data')
        except HTTPError as exc:
            issues.append(f'HTML source: HTTP {exc.code}')
            if exc.code in (401, 403, 429):
                return None, "error", "; ".join(issues)
        except Exception as exc:
            issues.append(f'HTML source attempt {html_attempt + 1}: {type(exc).__name__}: {str(exc)[:400]}')
        if html_attempt == 0:
            time.sleep(2)
    previous_core = ({k: v for k, v in previous_snapshot.items() if k not in ("checkedAtUTC",)}
                     if isinstance(previous_snapshot, dict) else None)
    for attempt in range(3):
        params = {"primary": primary, "secondary": secondary}
        if attempt:
            params["_cb"] = f"{time.time_ns()}-{attempt}"
        url = ENDPOINT + "?" + urlencode(params)
        try:
            request = Request(url, headers={
                "Accept": "application/json",
                "User-Agent": "RoKCombatTradesMonitor/3.0",
                "Cache-Control": "no-cache, no-store, max-age=0",
                "Pragma": "no-cache",
            })
            with urlopen(request, timeout=25) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                payload = json.loads(response.read(12 * 1024 * 1024))
            snapshot = parser(payload, primary, secondary)
            stamp = snapshot["generatedAtMs"]
            if previous_generated_ms is not None and stamp < previous_generated_ms:
                issues.append(f"attempt {attempt + 1}: source older than stored snapshot")
            else:
                if best is None or stamp > best["generatedAtMs"]:
                    best = snapshot
                if previous_generated_ms is not None and stamp == previous_generated_ms:
                    issues.append(f"attempt {attempt + 1}: source generation unchanged")
                if not is_fresh(snapshot):
                    issues.append(f"attempt {attempt + 1}: source generation older than {MAX_FRESH_AGE_HOURS}h")
                if is_fresh(snapshot) and (previous_generated_ms is None or stamp > previous_generated_ms):
                    return snapshot, "new", None
        except HTTPError as exc:
            issues.append(f"attempt {attempt + 1}: HTTP {exc.code}")
            if exc.code in (401, 403, 429):
                break
        except Exception as exc:
            issues.append(f"attempt {attempt + 1}: {type(exc).__name__}: {str(exc)[:160]}")
        if attempt < 2:
            time.sleep(2)

    if best is not None:
        changed = previous_generated_ms is None or best["generatedAtMs"] > previous_generated_ms
        revised = (not changed and previous_core is not None and best != previous_core)
        return best, "new" if changed else "revised" if revised else "unchanged", None
    return None, "error", "; ".join(issues) or "No valid 7d/openField response"


def status_label(status, snapshot):
    if not snapshot:
        return "UNVERIFIED (no valid source data)"
    suffix = "STALE (>8h)" if not is_fresh(snapshot) else "within 8h"
    if status == "error":
        return f"Retained last verified snapshot; retrieval failed; {suffix}"
    if status == "revised":
        return f"Source values REVISED at same generation timestamp; {suffix}"
    if status == "unchanged":
        return f"Site-generated snapshot UNCHANGED; {suffix}"
    return f"Distinct site-generated snapshot; {suffix}"


def save_run_status(store, results):
    """Track retrieval, distinct generation, source age, and errors separately."""
    store["lastRunSuccessCount"] = sum(bool(x["ok"]) for x in results.values())
    store["lastRunNewCount"] = sum(x["status"] == "new" for x in results.values())
    store["lastRunRevisedCount"] = sum(x["status"] == "revised" for x in results.values())
    store["lastRunUnchangedCount"] = sum(x["status"] == "unchanged" for x in results.values())
    store["lastRunFailureCount"] = sum(x["status"] == "error" for x in results.values())
    store["lastRunFreshCount"] = sum(bool(x["ok"] and is_fresh(x["snapshot"])) for x in results.values())
    store["lastRunStaleCount"] = sum(bool(x["snapshot"] and not is_fresh(x["snapshot"])) for x in results.values())
    store["lastErrors"] = {key: x["error"] for key, x in results.items() if x["error"]}
    store["lastWarnings"] = {
        key: status_label(x["status"], x["snapshot"])
        for key, x in results.items()
        if x["status"] in ("unchanged", "revised") or (x["snapshot"] and not is_fresh(x["snapshot"]))
    }
    store["lastRunStatuses"] = {key: x["status"] for key, x in results.items()}


def report_status_summary(results):
    total = len(results)
    ok = sum(bool(x["ok"]) for x in results.values())
    new = sum(x["status"] == "new" for x in results.values())
    unchanged = sum(x["status"] == "unchanged" for x in results.values())
    revised = sum(x["status"] == "revised" for x in results.values())
    fresh = sum(bool(x["ok"] and is_fresh(x["snapshot"])) for x in results.values())
    stale = sum(bool(x["snapshot"] and not is_fresh(x["snapshot"])) for x in results.values())
    return (f"API checks: {ok}/{total}; distinct site snapshots: {new}/{total}; "
            f"revised at same timestamp: {revised}/{total}; unchanged: {unchanged}/{total}; fresh site timestamps (<=8h): {fresh}/{total}; "
            f"stale site timestamps: {stale}/{total}")

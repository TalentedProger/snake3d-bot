"""Summarize an offline Snake3D replay archive without a game token."""

import argparse
import gzip
import json
from collections import Counter
from datetime import datetime
from pathlib import Path


def read_archive(path):
    fences = None
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            item = json.loads(line)
            state = item["state"]
            if "fences" in state:
                fences = state["fences"]
            elif fences is not None:
                state["fences"] = fences
            else:
                raise ValueError("Archive starts without the fence map")
            yield state, item["telemetry"]


def summarize(path):
    decisions = Counter()
    pickups = Counter()
    credits = Counter()
    loops = []
    deaths = Counter()
    prior_deaths = {}
    unattributed = 0
    ticks = 0
    first = last = None
    for state, row in read_archive(path):
        if first is None:
            first = row
        last = row
        ticks += 1
        for metric in row.get("snake_metrics", []):
            slot = metric["slot"]
            if metric.get("pickup") is not None:
                pickups[slot] += 1
            credits[slot] += metric.get("credited_points") or 0
            key = metric["id"]
            if metric["death_count"] > prior_deaths.get(key, metric["death_count"]):
                deaths[slot] += metric["death_count"] - prior_deaths[key]
            prior_deaths[key] = metric["death_count"]
        if (row.get("third_policy") or {}).get("loop"):
            loops.append(state["turn"])
        if row.get("planning_fallback"):
            decisions["fallback"] += 1
        if row.get("edge_allowed"):
            decisions["edge_allowed"] += 1
        unattributed += row.get("unattributed_score_delta") or 0
    if ticks == 0:
        return {"file": str(path), "ticks": 0}
    elapsed = (datetime.fromisoformat(last["time"]) -
               datetime.fromisoformat(first["time"])).total_seconds() / 60
    return {"file": str(path), "ticks": ticks, "first_turn": first["turn"],
            "last_turn": last["turn"], "minutes": round(elapsed, 2),
            "team_score_delta": last["points"] - first["points"],
            "team_points_per_min": round((last["points"] - first["points"]) / elapsed, 1)
            if elapsed > 0 else None,
            "pickups_by_slot": dict(pickups), "credited_points_by_slot": dict(credits),
            "unattributed_score": unattributed,
            "third_loop_ticks": len(loops), "third_loop_first": loops[:10],
            "planning_fallbacks": decisions["fallback"],
            "edge_allowed_ticks": decisions["edge_allowed"],
            "deaths_by_slot": dict(deaths)}


def inspect_turn(path, turn, context=8):
    """Show compact third-snake decisions around a death or missed pickup."""
    events = []
    for state, row in read_archive(path):
        if not turn - context <= state["turn"] <= turn + context:
            continue
        third = state["snakes"][2] if len(state.get("snakes", ())) >= 3 else None
        metric = row.get("snake_metrics", [])
        metric = metric[2] if len(metric) >= 3 else {}
        command = next((item["direction"] for item in (row.get("command") or {}).get("snakes", [])
                        if third is not None and item["id"] == third["id"]), None)
        policy = row.get("third_policy") or {}
        events.append({"turn": state["turn"], "head": metric.get("head"),
                       "length": metric.get("length"), "death_count": metric.get("death_count"),
                       "pickup": metric.get("pickup"), "credited_points": metric.get("credited_points"),
                       "goal": policy.get("goal"), "eta": policy.get("eta"),
                       "reason": policy.get("reason"), "loop": policy.get("loop"),
                       "unique_60": policy.get("unique_60"), "command": command,
                       "fallback": row.get("planning_fallback"),
                       "send_margin_ms": row.get("send_margin_ms"),
                       "status": row.get("command_status"), "errors": row.get("errors", [])})
    return events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", help="replay/<run_id>.jsonl.gz")
    parser.add_argument("--turn", type=int, help="Show decisions around this turn")
    parser.add_argument("--context", type=int, default=8, help="Ticks before and after --turn")
    args = parser.parse_args()
    if args.archive:
        paths = [Path(args.archive)]
    else:
        paths = sorted(Path(__file__).with_name("replay").glob("*.jsonl.gz"))
    if not paths:
        parser.error("No replay archives yet; restart the bot with the new version")
    for path in paths:
        print(json.dumps(summarize(path), ensure_ascii=False, indent=2))
        if args.turn is not None:
            events = inspect_turn(path, args.turn, max(0, args.context))
            if events:
                print(json.dumps(events, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Summarise logs/runs.jsonl per model: success rate, steps, step time.

    python scripts/compare.py
    python scripts/compare.py --goal "IIT Patna"    # only goals containing this text
"""

import argparse
import json
import os
import statistics
from collections import defaultdict

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "runs.jsonl")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--goal", help="filter: goal contains this text (case-insensitive)")
    p.add_argument("--log", default=LOG)
    args = p.parse_args()

    groups = defaultdict(list)
    with open(args.log, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if args.goal and args.goal.lower() not in r["goal"].lower():
                continue
            groups[f"{r['backend']} / {r['model']}"].append(r)

    print(f"{'model':40} {'runs':>4} {'rated':>5} {'success':>8} {'said done':>9} {'steps':>5} {'s/step':>6}")
    for name, runs in sorted(groups.items()):
        rated = [r for r in runs if r.get("success") is not None]
        ok = sum(r["success"] for r in rated)
        said = sum(r["result"] == "done" for r in runs)
        times = [t for r in runs for t in r.get("step_times", [])]
        steps = statistics.mean(r["steps"] for r in runs)
        rate = f"{100 * ok / len(rated):.0f}%" if rated else "-"
        med = f"{statistics.median(times):.1f}" if times else "-"
        print(f"{name:40} {len(runs):>4} {len(rated):>5} {rate:>8} {said:>9} {steps:>5.1f} {med:>6}")
    print("\n'said done' vs 'success' gap = model claiming success it didn't achieve.")


if __name__ == "__main__":
    main()

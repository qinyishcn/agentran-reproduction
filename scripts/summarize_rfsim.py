"""Summarize the live single-UE RFsim trace and fixed-cap control blocks."""

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from statistics import mean, median


INTERVAL = re.compile(r"^(\S+) \[\s*\d+\]\s+(\d+\.\d+)-(\d+\.\d+)\s+sec\s+.*?\s+"
                      r"([\d.]+)\s+([KMG]?)bits/sec\s+.*?ms\s+(\d+)/(\d+)")


def parse_iperf(path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = INTERVAL.search(line)
        if match:
            timestamp, start, end, rate, unit, lost, total = match.groups()
            duration = float(end) - float(start)
            if 0.95 <= duration <= 1.05:
                rows.append({"wall_end_s": datetime.fromisoformat(timestamp).timestamp(),
                             "duration_s": duration,
                             "mbps": float(rate) * {"": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}[unit],
                             "lost": int(lost), "total": int(total)})
    return rows


def describe(rows):
    return {"samples": len(rows), "mean_mbps": mean(row["mbps"] for row in rows),
            "min_mbps": min(row["mbps"] for row in rows), "max_mbps": max(row["mbps"] for row in rows),
            "lost_packets": sum(row["lost"] for row in rows), "total_packets": sum(row["total"] for row in rows)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path,
                        default=Path(__file__).resolve().parents[1] / "results/rfsim")
    parser.add_argument("--figure", type=Path)
    args = parser.parse_args()
    directory = args.directory
    traffic = parse_iperf(directory / "agent-traffic.log")
    caps = []
    for line in (directory / "gnb-application.log").read_text(encoding="utf-8").splitlines():
        match = re.search(r"Lua DL scheduler config: fwa_max_throughput=([13]) Mbps, mtc_max_throughput=([13]) Mbps", line)
        if match:
            assert match[1] == match[2]
            caps.append((datetime.fromisoformat(line.split()[0]).timestamp(), int(match[1])))
    assert caps[0][1] == 3 and all(a[1] != b[1] for a, b in zip(caps, caps[1:]))

    fixed = parse_iperf(directory / "fixed-traffic.log")
    fixed_gnb = [tuple(map(int, values)) for values in re.findall(
        r"Lua DL scheduler config: fwa_max_throughput=(\d+) Mbps, mtc_max_throughput=(\d+) Mbps",
        (directory / "fixed-gnb.log").read_text(encoding="utf-8"))]
    sequence = (1, 3, 3, 1, 1, 3)
    assert fixed_gnb[-len(sequence):] == [(cap, cap) for cap in sequence]
    trials, transitions = [], []
    for index, cap in enumerate(sequence, start=1):
        control = json.loads((directory / f"trial-{index}-cap-{cap}-control.json").read_text(encoding="utf-8"))
        assert control["status"] == "success" and control["config"]["fwa_value"] == control["config"]["mtc_value"] == cap
        t = control["timestamp"]
        transitions.append((t, cap))
        rows = [row for row in fixed if row["wall_end_s"] - row["duration_s"] >= t + 2 and row["wall_end_s"] <= t + 10]
        assert len(rows) >= 5, (index, cap, len(rows))
        trials.append({"trial": index, "cap_mbps": cap, **describe(rows)})
    fixed_caps = {str(cap): {"trials": 3,
                            "mean_of_trial_means_mbps": mean(row["mean_mbps"] for row in trials if row["cap_mbps"] == cap)}
                  for cap in (1, 3)}
    result = {"agent_traffic": describe(traffic), "gnb_initial_cap_mbps": caps[0][1],
              "gnb_alternating_changes": len(caps) - 1,
              "median_gnb_change_interval_s": median(b[0] - a[0] for a, b in zip(caps, caps[1:])),
              "fixed_cap_results": fixed_caps, "trials": trials}
    if args.figure:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt

        t0 = transitions[0][0]
        fig, ax = plt.subplots(figsize=(8.2, 3.6), layout="constrained")
        ax.plot([row["wall_end_s"] - t0 for row in fixed], [row["mbps"] for row in fixed],
                color="#075985", label="UE UDP receive rate")
        points = transitions + [(transitions[-1][0] + 10, transitions[-1][1])]
        ax.step([t - t0 for t, _ in points], [cap for _, cap in points], where="post",
                color="#b45309", label="Configured DL cap")
        ax.set(xlabel="Elapsed wall time (s)", ylabel="Mbit/s", xlim=(0, points[-1][0] - t0),
               title="Single-UE OAI RFsim downlink with a 10 Mbit/s UDP input")
        ax.grid(alpha=0.25)
        ax.legend(loc="center right", frameon=False)
        fig.savefig(args.figure, dpi=180)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

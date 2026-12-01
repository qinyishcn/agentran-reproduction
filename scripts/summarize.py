"""Recompute report statistics and verify internal consistency of the recorded experiments."""

import argparse
import csv
import json
from pathlib import Path
from statistics import mean, stdev

import numpy as np

from uplink import MAX_SNR, PERIOD, UES, RadioModel


ROOT = Path(__file__).resolve().parents[1] / "results"


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def summarize_factory(directory):
    rows = read_csv(directory / "factory_metrics.csv")
    log = json.loads((directory / "factory_decisions.json").read_text(encoding="utf-8"))
    assert len(log["trials"]) == 10 and len(rows) == 60
    for row in rows:
        tp, tn, fp, fn, n = (int(row[key]) for key in ("tp", "tn", "fp", "fn", "n"))
        assert tp + tn + fp + fn == n == 1300
        assert abs(float(row["accuracy"]) - (tp + tn) / n) < 1e-12
    result = {}
    for control in ("fixed", "threshold", "llm"):
        result[control] = {}
        for route in ("known", "west"):
            group = [r for r in rows if r["control"] == control and r["route"] == route]
            assert len(group) == 10 and len({row["trial_seed"] for row in group}) == 10
            data = {key: [100 * float(row[key]) for row in group if row[key]]
                    for key in ("accuracy", "recall", "false_positive_rate")}
            metrics = {key: {"mean_pct": mean(vals), "sd_pct": stdev(vals), "seeds": len(vals)}
                       for key, vals in data.items()}
            metrics["event_prevalence_pct"] = mean(
                100 * (int(row["tp"]) + int(row["fn"])) / int(row["n"]) for row in group)
            result[control][route] = metrics
    result["triggers"] = {
        control: {route: sum(trial["agent"][route]["action"] == "retrain" if control == "llm"
                            else trial["threshold_requests"][route] for trial in log["trials"])
                  for route in ("known", "west")}
        for control in ("threshold", "llm")}
    result["deployments"] = {control: sum(trial["deployed"][control] for trial in log["trials"])
                             for control in ("threshold", "llm")}
    return result


def summarize_uplink(directory):
    rows = read_csv(directory / "uplink_timeseries.csv")
    log = json.loads((directory / "uplink_decisions.json").read_text(encoding="utf-8"))
    assert len(rows) == 1800 and len(log["decisions"]) == 30
    current = {"fwa_1": 15, "fwa_2": 15, "mtc_1": 15}
    max_step = 0
    for command in log["commands"]:
        if command["type"] == "power":
            ue, target = command["ue"], command["target_snr_db"]
            step = abs(round(target * 10) - round(current[ue] * 10)) / 10
            assert -2 <= target <= 18 and step <= 3
            max_step = max(max_step, step)
            current[ue] = target
        else:
            assert all(3 <= command[k] <= 100 for k in ("embb", "mtc"))
    result = {}
    for control in ("fixed", "llm"):
        result[control] = {}
        for phase, target in (("normal", None), ("emergency", 30), ("recovery", 5)):
            group = [r for r in rows if r["control"] == control and r["phase"] == phase]
            assert len(group) == 300 and len({row["time_s"] for row in group}) == 300
            fwa = mean((float(r["fwa_1_mbps"]) + float(r["fwa_2_mbps"])) / 2 for r in group)
            result[control][phase] = {"fwa_per_ue_mbps": fwa,
                                      "mtc_mbps": mean(float(r["mtc_1_mbps"]) for r in group),
                                      "mtc_snr_db": mean(float(r["mtc_1_target_snr_db"]) for r in group),
                                      "mtc_min_snr_db": min(float(r["mtc_1_target_snr_db"]) for r in group),
                                      "mtc_qos_pct": 100 * mean(float(r["mtc_1_mbps"]) >= target - 1e-9
                                                                for r in group) if target else None}
    result["decisions"] = {"scheduler_parsed": sum(r["scheduler_proposed"] is not None for r in log["decisions"]),
                           "power_parsed": sum(r["power_proposed_db"] is not None for r in log["decisions"]),
                           "l2_parsed": sum(r["parsed"] for r in log["subintents"]),
                           "l2_attempted": len(log["subintents"]),
                           "max_power_step_db": max_step,
                           "mcp_calls": len(log["commands"])}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reruns", type=Path, help="Root used by the rerun commands in REPRODUCE.md")
    args = parser.parse_args()
    primary = args.reruns / "results" if args.reruns else ROOT
    feedback = args.reruns / "feedback-guidance/results" if args.reruns else ROOT / "feedback-guidance"
    heavy = args.reruns / "alert-heavy/results" if args.reruns else ROOT / "alert-heavy"
    model = RadioModel()
    model.caps["embb"] = 20
    model.snr = dict.fromkeys(UES, MAX_SNR)
    fading = np.random.default_rng(20261201).normal(0, 1, (3 * PERIOD + 10, len(UES)))
    reference = [model.measure(t, fading[t + 10])["mtc_1_mbps"] for t in range(PERIOD, 2 * PERIOD)]
    result = {"uplink": summarize_uplink(primary),
              "uplink_guided": summarize_uplink(feedback), "factory": summarize_factory(primary),
              "factory_alert_heavy": summarize_factory(heavy),
              "uplink_feasibility_check": {"fwa_cap_mbps": 20, "mtc_cap_mbps": 100, "snr_target_db": MAX_SNR,
                                           "emergency_mtc_mbps": mean(reference),
                                           "emergency_mtc_qos_pct": 100 * mean(bool(r >= 30) for r in reference)}}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

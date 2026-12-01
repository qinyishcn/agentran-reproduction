"""Synthetic mobility and decision-tree experiment inspired by arXiv:2508.17778v2 §IV-B."""

import argparse
import csv
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen

import matplotlib
import numpy as np
from sklearn.tree import DecisionTreeClassifier

matplotlib.use("Agg")
from matplotlib import pyplot as plt


CELLS = {
    "west-boundary": np.array([[280, 160], [415, 65], [417, 245], [150, 275], [75, 20]]),
    "alert-heavy": np.array([[280, 160], [415, 65], [417, 245], [135, 275], [135, 40]]),
}
ROUTES = {
    "known": np.array([[270, 45], [270, 275]]),
}
WEST = {"west-boundary": np.array([[270, 105], [65, 105]]),
        "alert-heavy": np.array([[270, 160], [65, 160]])}
ROUTE_NAMES = ("known", "west")
SAMPLES = 650
HORIZON = 10
TRIALS = 10


def trace(rng, route, geometry):
    """Return A/B/C powers at t and any D/E alert in the following ten samples."""
    start, end = WEST[geometry] if route == "west" else ROUTES[route]
    ticks = np.arange(SAMPLES + HORIZON)
    period = int(rng.integers(235, 335))
    phase = (ticks / period + rng.random()) % 1
    travel = 1 - np.abs(2 * phase - 1)
    xy = start + travel[:, None] * (end - start)
    xy += rng.normal(0, 4, size=2)
    distance = np.maximum(np.linalg.norm(xy[:, None, :] - CELLS[geometry], axis=2), 1)
    fspl = 20 * np.log10(4 * np.pi * 3.55e9 * distance / 299792458)
    raw = 17.0 - fspl + rng.normal(0, 0.8, size=fspl.shape)
    alert = raw[:, 3:].max(axis=1) > -70.0
    future = np.lib.stride_tricks.sliding_window_view(alert[1:], HORIZON).any(axis=1)
    return raw[:SAMPLES, :3], future


def samples(rng, geometry, route, count):
    features, labels = zip(*(trace(rng, route, geometry) for _ in range(count)))
    return np.concatenate(features), np.concatenate(labels)


def scores(predicted, actual):
    tp = int(np.sum(predicted & actual))
    tn = int(np.sum(~predicted & ~actual))
    fp = int(np.sum(predicted & ~actual))
    fn = int(np.sum(~predicted & actual))
    return {"accuracy": (tp + tn) / len(actual), "recall": tp / (tp + fn) if tp + fn else None,
            "false_positive_rate": fp / (fp + tn) if fp + tn else None, "tp": tp, "tn": tn,
            "fp": fp, "fn": fn, "n": len(actual)}


def evaluate(tree, split):
    x, y = split
    return scores(tree.predict(x), y)


def factory_decision(url, model, reference, recent):
    prompt = (
        "You supervise a 5G interference-alert decision tree. Decide whether to request retraining "
        "from historical and fresh labelled data. Retrain for a clear persistent loss of effectiveness, "
        "especially missed true alerts. Avoid unnecessary retraining in stable conditions. "
        "Only respond with a JSON object containing action ('keep' or 'retrain') and a brief reason.\n"
        f"Reference held-out window: {json.dumps(reference)}\nRecent window: {json.dumps(recent)}"
    )
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}],
               "temperature": 0, "seed": 20261201, "max_tokens": 180}
    start = time.perf_counter()
    request = Request(f"{url.rstrip('/')}/v1/chat/completions", json.dumps(payload).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=90) as response:
        raw = json.load(response)["choices"][0]["message"]["content"]
    result = json.loads(raw.strip().removeprefix("```json").removesuffix("```").strip())
    if result["action"] not in {"keep", "retrain"}:
        raise ValueError(raw)
    return {**result, "elapsed_s": time.perf_counter() - start, "prompt": prompt,
            "raw_response": raw}


def trial(seed, url, model, geometry):
    rng = np.random.default_rng(seed)
    train, fresh = samples(rng, geometry, "known", 4), samples(rng, geometry, "west", 4)
    reference = samples(rng, geometry, "known", 1)
    monitor = {route: samples(rng, geometry, route, 1) for route in ROUTE_NAMES}
    validation = {route: samples(rng, geometry, route, 2) for route in ROUTE_NAMES}
    tests = {route: samples(rng, geometry, route, 2) for route in ROUTE_NAMES}
    fixed = DecisionTreeClassifier(max_depth=5, min_samples_leaf=25, random_state=seed)
    fixed.fit(*train)
    reference_scores = evaluate(fixed, reference)
    observations = {route: evaluate(fixed, split) for route, split in monitor.items()}
    agent = {route: factory_decision(url, model, reference_scores, score)
             for route, score in observations.items()} if url else {}
    threshold = {route: reference_scores["accuracy"] - score["accuracy"] >= 0.15
                 for route, score in observations.items()}
    requested = {"threshold": threshold["west"]}
    if url:
        requested["llm"] = agent["west"]["action"] == "retrain"
    updated, gains, gate = None, {}, False
    if any(requested.values()):
        updated = DecisionTreeClassifier(max_depth=5, min_samples_leaf=25, random_state=seed)
        updated.fit(np.concatenate((train[0], fresh[0])), np.concatenate((train[1], fresh[1])))
        gains = {route: evaluate(updated, split)["accuracy"] - evaluate(fixed, split)["accuracy"]
                 for route, split in validation.items()}
        gate = gains["west"] >= 0.05 and gains["known"] >= -0.05
    models = {"fixed": fixed, **{key: updated if request and gate else fixed
                                for key, request in requested.items()}}
    rows = [{"trial_seed": seed, "control": control, "route": route,
             **evaluate(tree, split)}
            for control, tree in models.items() for route, split in tests.items()]
    evidence = {"trial_seed": seed, "reference": reference_scores, "monitor": observations,
                "agent": agent, "threshold_requests": threshold,
                "validation_accuracy_gain": gains, "validation_passed": gate,
                "deployed": {key: tree is updated for key, tree in models.items()}}
    return rows, evidence


def plot(rows, path):
    controls = list(dict.fromkeys(row["control"] for row in rows))
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.7), sharey=True, layout="constrained")
    for ax, metric in zip(axes, ("accuracy", "recall")):
        for index, control in enumerate(controls):
            values = [[100 * r[metric] for r in rows if r["control"] == control
                       and r["route"] == route and r[metric] is not None]
                      for route in ROUTE_NAMES]
            ax.errorbar(np.arange(2) + (index - (len(controls) - 1) / 2) * 0.10,
                        np.mean(values, axis=1), yerr=np.std(values, axis=1, ddof=1),
                        marker="o", capsize=4, linestyle="none", label=control)
        ax.set(xticks=[0, 1], xticklabels=["Known route", "West route"], ylim=(0, 106),
               title=metric.capitalize(), ylabel="Percent")
        ax.grid(axis="y", alpha=0.25)
    axes[-1].legend(loc="lower left", frameon=False)
    fig.suptitle("Interference alert prediction on synthetic held-out trajectories")
    fig.savefig(path, dpi=180)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llm-url")
    parser.add_argument("--model", default="qwen3-4b-instruct-2507")
    parser.add_argument("--geometry", choices=CELLS, default="west-boundary")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    (args.out / "results").mkdir(parents=True, exist_ok=True)
    (args.out / "figures").mkdir(parents=True, exist_ok=True)
    rows, evidence = [], []
    for seed in range(20261201, 20261201 + TRIALS):
        results, decision = trial(seed, args.llm_url, args.model, args.geometry)
        rows.extend(results)
        evidence.append(decision)
    with (args.out / "results/factory_metrics.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "results/factory_decisions.json").write_text(
        json.dumps({"geometry": args.geometry, "model": args.model if args.llm_url else None,
                    "trials": evidence}, indent=2) + "\n",
        encoding="utf-8")
    plot(rows, args.out / "figures/factory.png")


if __name__ == "__main__":
    main()

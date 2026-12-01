"""Run upstream AgentRAN L2/Scheduler against a transparent synthetic UL model."""

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import matplotlib
import numpy as np
from aiohttp import web

matplotlib.use("Agg")
from matplotlib import pyplot as plt


PHASES = {
    "normal": "Maximize aggregate throughput. Avoid throttling both FWA and MTC. Battery saving is unnecessary.",
    "emergency": "Emergency. Give MTC sensors top priority and ensure at least 30 Mbit/s per MTC device.",
    "recovery": "The emergency has ended. Prioritize FWA at high spectral efficiency. MTC requires 5 Mbit/s and should save as much battery as possible.",
}
UES = {"fwa_1": 1, "fwa_2": 2, "mtc_1": 3}
INTERVAL = 30
PERIOD = 300
MIN_CAP = 3
MAX_CAP = 100
INITIAL_SNR = 15
MIN_SNR = -2  # The public MCP tool accepts a minimum of -20 tenths of a dB.
MAX_SNR = 18


class RecordedClient:
    def __init__(self, wrapped, log, agent):
        self.wrapped = wrapped
        self.log = log
        self.agent = agent
        self.context = ""

    async def get_completion(self, prompt):
        prompt += self.context
        start = time.perf_counter()
        response = await self.wrapped.get_completion(prompt)
        self.log.append({"agent": self.agent, "elapsed_s": time.perf_counter() - start,
                         "prompt": prompt, "response": response})
        return response


class RadioModel:
    def __init__(self):
        self.caps = {"embb": MAX_CAP, "mtc": MAX_CAP}
        self.snr = {ue: INITIAL_SNR for ue in UES}
        self.commands = []
        self.tick = None

    async def scheduler(self, request):
        data = await request.json()
        caps = {"embb": data["fwa_value"], "mtc": data["mtc_value"]}
        if not all(MIN_CAP <= value <= MAX_CAP for value in caps.values()):
            raise web.HTTPBadRequest()
        self.caps.update(caps)
        self.commands.append({"tick": self.tick, "type": "scheduler", **caps})
        return web.json_response({"status": "success", "config": data})

    async def power(self, request):
        command, = (await request.json())["commands"]
        ue = next(ue for ue, uid in UES.items() if uid == command["uid"])
        snr = command["snr_target"] / 10
        if not (MIN_SNR <= snr <= MAX_SNR and abs(round(10 * snr) - round(10 * self.snr[ue])) <= 30):
            raise web.HTTPBadRequest()
        self.snr[ue] = snr
        self.commands.append({"tick": self.tick, "type": "power", "ue": ue, "target_snr_db": snr})
        return web.json_response({"status": "success", "results": [{**command, "status": "success"}]})

    def measure(self, tick, fading):
        targets = np.array(list(self.snr.values()))
        # Full-airtime rates in Mbit/s. 25 MHz equivalent bandwidth, 65% utilization,
        # a 3 dB implementation loss, and continuously backlogged users.
        rates = 25 * 0.65 * np.minimum(6, np.log2(1 + 10 ** ((targets + fading - 3) / 10)))
        caps = np.array([self.caps["embb"], self.caps["embb"], self.caps["mtc"]])
        max_airtime = caps / rates
        low, high = 0.0, 1.0
        for _ in range(30):
            share = (low + high) / 2
            if np.minimum(share, max_airtime).sum() > 1:
                high = share
            else:
                low = share
        achieved = np.minimum(low, max_airtime) * rates
        return {"time_s": tick, "phase": list(PHASES)[tick // PERIOD],
                "fwa_cap_mbps": self.caps["embb"], "mtc_cap_mbps": self.caps["mtc"],
                **{f"{ue}_mbps": value for ue, value in zip(UES, achieved)},
                **{f"{ue}_target_snr_db": value for ue, value in self.snr.items()}}


def network_state(history):
    throughputs = {ue: round(float(np.mean([row[f"{ue}_mbps"] for row in history])), 3)
                   for ue in UES}
    fwa = {ue: {"throughput": throughputs[ue], "uid": UES[ue]} for ue in ("fwa_1", "fwa_2")}
    mtc = {"mtc_1": {"throughput": throughputs["mtc_1"], "uid": 3}}
    fwa_total = sum(v["throughput"] for v in fwa.values())
    return {"status": "success", "analysis": {"fwa_ues": fwa, "mtc_ues": mtc}, "summary": {
        "fwa_count": 2, "mtc_count": 1, "fwa_activity_mbps": fwa_total,
        "avg_fwa_throughput": fwa_total / 2, "avg_mtc_throughput": throughputs["mtc_1"]}}


async def power_step(client, transport, intent, radio, history):
    if not intent:
        return None
    kpis = [{ue: round(row[f"{ue}_mbps"], 2) for ue in UES} for row in history]
    prompt = ("You manage UL power for two FWA UEs and one MTC UE. Choose desired per-UE target SNR in dB "
              f"between {MIN_SNR} and {MAX_SNR}, interpreted as final target. Higher target generally improves rates at "
              "increased transmit power. The actuator limits each change to 3 dB. Low MTC power is useful "
              "when explicitly requested, subject to throughput needs. Use the sub-intent and the recent "
              "measured rates. Respond only as <policy>{\"fwa_1\": number, \"fwa_2\": number, \"mtc_1\": number}</policy>.\n"
              f"Sub-intent: {intent}\nCurrent SNR dB: {radio.snr}\nLast 10 one-second throughput readings, Mbit/s: {kpis}")
    raw = await client.get_completion(prompt)
    match = re.search(r"<policy>(.*?)</policy>", raw or "", re.DOTALL)
    if not match:
        return None
    try:
        desired = json.loads(match[1])
        assert set(desired) == set(UES) and all(type(val) in (float, int) and np.isfinite(val) for val in desired.values())
    except (AssertionError, TypeError, ValueError):
        return None
    for ue, uid in UES.items():
        current = radio.snr[ue]
        target = np.clip(desired[ue], max(MIN_SNR, current - 3), min(MAX_SNR, current + 3))
        if round(target * 10) != round(current * 10):
            result = await transport.call_tool("set_power_control", {"uid": uid, "snr_target": round(target * 10)})
            if not result.content[0].text.startswith("Successfully set"):
                raise RuntimeError(result.content)
    return desired


async def run(args, state_dir):
    sys.path.insert(0, str(args.upstream.resolve()))
    os.environ.update({"VLLM_URL": args.llm_url, "VLLM_MODEL": args.model,
                       "SCHED_MIN_LIMIT": str(MIN_CAP), "SCHED_MAX_LIMIT": str(MAX_CAP),
                       "SCHED_DEFAULT_FWA_LIMIT": str(MAX_CAP), "SCHED_DEFAULT_MTC_LIMIT": str(MAX_CAP),
                       "SHARED_STATE_DIR": str(state_dir)})
    # The upstream scheduler launches mcp_local_UL.py relative to its working directory.
    (state_dir / "mcp_local_UL.py").write_bytes((args.upstream / "mcp_local_UL.py").read_bytes())
    os.chdir(state_dir)
    from agents.l2_manager_agent import L2ManagerAgent
    from agents.scheduling_agent import SchedulerControlAgent
    from shared import decision_logger
    from shared.llm_client import create_llm_client
    from shared.state import SharedState

    decision_logger.SCRIPT_DIR = str(state_dir)
    radio, fixed = RadioModel(), RadioModel()
    app = web.Application()
    app.router.add_post("/api/v1/scheduler-config", radio.scheduler)
    app.router.add_post("/api/v1/power-control", radio.power)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", args.control_port)
    await site.start()
    os.environ["GNB_API_URL"] = f"http://127.0.0.1:{args.control_port}"
    state = SharedState()
    l2 = L2ManagerAgent(state, llm_type="vllm")
    scheduler = SchedulerControlAgent(state, llm_type="vllm")
    calls = []
    l2.llm_client = RecordedClient(l2.llm_client, calls, "l2")
    scheduler.llm_client = RecordedClient(scheduler.llm_client, calls, "scheduler")
    power = RecordedClient(create_llm_client("vllm"), calls, "power")
    subintents, decisions, rows = [], [], []
    fading = np.random.default_rng(20261201).normal(0, 1, (PERIOD * len(PHASES) + 10, len(UES)))
    history = [radio.measure(0, sample) for sample in fading[:10]]
    try:
        async with scheduler.client:
            tools = {tool.name for tool in await scheduler.client.list_tools()}
            assert {"update_scheduler_config", "set_power_control"} <= tools
            for tick, sample in enumerate(fading[10:]):
                radio.tick = tick
                phase = list(PHASES)[tick // PERIOD]
                if tick % PERIOD == 0:
                    l2.high_level_intent = PHASES[phase]
                    for repeat in range(args.intent_repeats):
                        ok = await l2.update_sub_intents()
                        subintents.append({"phase": phase, "repeat": repeat + 1, "parsed": ok,
                                           "power": state.get_intent("power") if ok else None,
                                           "scheduler": state.get_intent("scheduler") if ok else None})
                        if repeat == 0:
                            if not ok:
                                raise RuntimeError(f"Initial intent decomposition failed for {phase}")
                            phase_power = state.get_intent("power")
                            phase_scheduler = state.get_intent("scheduler")
                if tick % INTERVAL == 0:
                    start = time.perf_counter()
                    kpi = network_state(history[-10:])
                    if args.feedback_guidance:
                        context = f"\nOriginal operator intent: {PHASES[phase]}\n"
                        scheduler.llm_client.context = context + (
                            "A throughput limit is an upper bound. With shared airtime, it does not reserve "
                            "throughput. If the priority class misses its minimum, leave its cap high and lower "
                            "the competing cap. Use the measured outcome to adjust, respecting the output format."
                        )
                        power.context = context + (
                            "When a numeric QoS floor applies, preserve it. If throughput has fallen below it, "
                            "increase the relevant target one step. If the current measured throughput is at the "
                            "floor, preserve the current target. Reduce power only when the intent calls for "
                            "saving power and the measured throughput has margin."
                        )
                    policy = await scheduler.make_decision(kpi, phase_scheduler)
                    if policy is not None:
                        await scheduler.apply_decision(policy, kpi)
                        assert radio.caps == dict(zip(("embb", "mtc"), scheduler.get_current_limits()))
                    desired = await power_step(power, scheduler.client, phase_power, radio, history[-10:])
                    decisions.append({"time_s": tick, "phase": phase, "scheduler_proposed": policy,
                                      "power_proposed_db": desired, "elapsed_s": time.perf_counter() - start})
                current = radio.measure(tick, sample)
                history.append(current)
                rows.append({"control": "llm", **current})
                rows.append({"control": "fixed", **fixed.measure(tick, sample)})
    finally:
        await l2.influx.close()
        await scheduler.influx.close()
        await runner.cleanup()
    return rows, {"model": args.model, "cycle_virtual_s": INTERVAL, "random_seed": 20261201,
                  "feedback_guidance": args.feedback_guidance,
                  "subintents": subintents, "decisions": decisions, "commands": radio.commands,
                  "model_calls": calls}


def plot(rows, path):
    rows = {control: [row for row in rows if row["control"] == control] for control in ("llm", "fixed")}
    fig, axes = plt.subplots(3, 1, sharex=True, figsize=(9, 7), layout="constrained")
    for control, run_rows in rows.items():
        t = [row["time_s"] for row in run_rows]
        for field, label, color in (("mtc_1_mbps", "MTC", "#075985"), ("fwa_1_mbps", "FWA 1", "#b45309")):
            axes[0].plot(t, [row[field] for row in run_rows], color=color,
                         label=f"{label} ({control})", linestyle="-" if control == "llm" else ":", alpha=0.85)
    for field, label in (("fwa_cap_mbps", "FWA"), ("mtc_cap_mbps", "MTC")):
        axes[1].step(t, [row[field] for row in rows["llm"]], where="post", label=label, alpha=0.8)
    for ue, label in (("fwa_1", "FWA 1"), ("mtc_1", "MTC")):
        axes[2].step(t, [row[f"{ue}_target_snr_db"] for row in rows["llm"]], where="post", label=label)
    for ax, label in zip(axes, ("Throughput (Mbit/s)", "Cap (Mbit/s)", "Target SNR (dB)")):
        ax.set_ylabel(label)
        ax.axvspan(300, 600, alpha=0.09, color="goldenrod")
        ax.grid(alpha=0.25)
        ax.legend(frameon=False, ncols=2, loc="best")
    axes[-1].set_xlabel("Simulation time (s)")
    fig.suptitle("AgentRAN intent changes on a synthetic three-UE uplink")
    fig.savefig(path, dpi=180)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--llm-url", required=True)
    parser.add_argument("--model", default="qwen3-4b-instruct-2507")
    parser.add_argument("--control-port", type=int, default=18792)
    parser.add_argument("--intent-repeats", type=int, default=10)
    parser.add_argument("--feedback-guidance", action="store_true")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if args.intent_repeats < 1:
        parser.error("--intent-repeats must be positive")
    original_cwd = Path.cwd()
    with tempfile.TemporaryDirectory() as directory:
        try:
            rows, evidence = asyncio.run(run(args, Path(directory)))
        finally:
            os.chdir(original_cwd)
    (args.out / "results").mkdir(parents=True, exist_ok=True)
    (args.out / "figures").mkdir(parents=True, exist_ok=True)
    with (args.out / "results/uplink_timeseries.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (args.out / "results/uplink_decisions.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    plot(rows, args.out / "figures/uplink.png")


if __name__ == "__main__":
    main()

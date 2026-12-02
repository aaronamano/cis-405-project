"""
Experiments for the EV charging route planner:
  - a hand-built example where greedy loses to the DP
  - a correctness check: DP vs branch-and-bound on random small trips
  - timing runs: runtime vs number of chargers n and vs battery levels B
All of these use synthetic trips along a straight highway, so they run in
seconds and do not need the road map.
"""

from __future__ import annotations

import random
import statistics
import time

import matplotlib.pyplot as plt

from ev_algorithms import Instance, bnb_plan, dp_plan, greedy_plan

INF = float("inf")
HIGHWAY_MPH = 65.0       # average speed for synthetic trips
DC_FAST_KW = 150.0       # typical DC fast charger
LEVEL2_KW = 7.2          # typical Level 2 charger


# ---------------------------------------------------------------------------
# Building synthetic trips
# ---------------------------------------------------------------------------

def line_instance(names, positions, power, capacity, consumption,
                  start_charge, reserve, delta=1.0, mph=HIGHWAY_MPH) -> Instance:
    """Trip along a straight highway: stops at the given mile markers."""
    n = len(positions)
    d = [[(positions[j] - positions[i]) if j > i else INF for j in range(n)]
         for i in range(n)]
    t = [[(d[i][j] / mph) if j > i else INF for j in range(n)] for i in range(n)]
    return Instance(list(names), t, d, list(power), capacity, consumption,
                    start_charge, reserve, delta)


def greedy_loses_example() -> Instance:
    """Hand-built trip where the farthest charger is a slow Level 2.

    Battery 60 kWh, 0.30 kWh/mi, starting at 54 kWh (90%), reserve 6 kWh.
    Usable range from the start = (54 - 6) / 0.30 = 160 miles.
      Charger A at mile 100: DC fast, 150 kW
      Charger B at mile 150: Level 2, 7.2 kW
      Destination at mile 260
    Greedy drives to B (the farthest reachable) and fills up slowly;
    the DP stops at A and adds only what it needs.
    """
    return line_instance(
        ["Start", "Charger A (DC fast, mile 100)", "Charger B (Level 2, mile 150)", "Destination"],
        [0, 100, 150, 260],
        [0, DC_FAST_KW, LEVEL2_KW, 0],
        capacity=60, consumption=0.30, start_charge=54, reserve=6, delta=1.0)


def random_line_instance(n_chargers: int, rng: random.Random, length_miles: float | None = None,
                         capacity: float = 60.0, consumption: float = 0.30,
                         delta: float = 1.0, dc_share: float = 0.6) -> Instance:
    """Random trip with n chargers spread along a highway.

    Chargers are placed so no gap is longer than about 70% of the usable
    range, which keeps every generated trip feasible.
    """
    reserve = 0.10 * capacity
    start = 0.90 * capacity
    usable_range = (capacity - reserve) / consumption
    max_gap = 0.7 * usable_range
    if length_miles is None:
        length_miles = max(2.5 * usable_range, 1.0 * n_chargers)

    while True:
        pos = sorted(rng.uniform(0, length_miles) for _ in range(n_chargers))
        stops = [0.0] + pos + [length_miles]
        if all(b - a <= max_gap for a, b in zip(stops, stops[1:])):
            break
        # Too big a gap: add the chargers again with a denser spread.
        length_miles = max(n_chargers * max_gap * 0.5, usable_range * 1.2)

    power = [0.0] + [DC_FAST_KW if rng.random() < dc_share else LEVEL2_KW
                     for _ in range(n_chargers)] + [0.0]
    names = ["Start"] + [f"Charger {k}" for k in range(1, n_chargers + 1)] + ["Destination"]
    return line_instance(names, stops, power, capacity, consumption,
                         start, reserve, delta)


# ---------------------------------------------------------------------------
# Correctness: the DP must match exhaustive branch-and-bound
# ---------------------------------------------------------------------------

def correctness_check(trials: int = 50, seed: int = 405) -> dict:
    """Compare DP with branch-and-bound on random small trips.

    Uses a coarse battery step (C/20) so branch-and-bound finishes quickly.
    Half the trips use a 10-minute overhead per charging stop, half use none.
    Also checks that greedy is never faster than the DP.
    """
    rng = random.Random(seed)
    matched = greedy_worse = greedy_equal = 0
    worst_gap = 0.0
    for _ in range(trials):
        n = rng.randint(3, 8)
        inst = random_line_instance(n, rng, delta=3.0)    # 60 kWh / 3 = 20 levels
        inst.stop_overhead = rng.choice([0.0, 10 / 60])
        dp, bb, gr = dp_plan(inst), bnb_plan(inst), greedy_plan(inst)
        if dp.feasible == bb.feasible and (not dp.feasible
                                           or abs(dp.total_hours - bb.total_hours) < 1e-9):
            matched += 1
        if dp.feasible and gr.feasible:
            assert gr.total_hours >= dp.total_hours - 1e-9, "greedy beat the optimum?"
            if gr.total_hours > dp.total_hours + 1e-9:
                greedy_worse += 1
                worst_gap = max(worst_gap, gr.total_hours - dp.total_hours)
            else:
                greedy_equal += 1
    return {"trials": trials, "dp_matches_bnb": matched,
            "greedy_slower": greedy_worse, "greedy_equal": greedy_equal,
            "largest_greedy_extra_hours": worst_gap}


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------

def _time_it(func, inst, repeats: int) -> float:
    """Average wall-clock seconds over several runs."""
    runs = []
    for _ in range(repeats):
        start = time.perf_counter()
        func(inst)
        runs.append(time.perf_counter() - start)
    return statistics.mean(runs)


def timing_vs_n(sizes=(10, 20, 40, 80, 160, 320), repeats: int = 5,
                seed: int = 1) -> list[dict]:
    """Runtime of greedy and the DP as the number of chargers n grows (B fixed)."""
    rng = random.Random(seed)
    rows = []
    for n in sizes:
        inst = random_line_instance(n, rng, delta=1.0)    # B = 61 levels
        rows.append({"n": n,
                     "greedy_s": _time_it(greedy_plan, inst, repeats),
                     "dp_s": _time_it(dp_plan, inst, repeats)})
    return rows


def timing_bnb(sizes=(4, 5, 6, 7, 8, 9, 10), trials: int = 20,
               node_limit: int = 300_000, seed: int = 3) -> list[dict]:
    """Branch-and-bound effort on small trips (battery step 3 kWh, B = 21).

    Its running time depends heavily on the instance, so for each n we run
    several random trips and report the median and the worst case. Each run
    is capped at node_limit search-tree nodes so one bad instance cannot
    hang the notebook; capped runs are counted in "hit_limit".
    """
    rng = random.Random(seed)
    rows = []
    for n in sizes:
        times, nodes, capped = [], [], 0
        for _ in range(trials):
            inst = random_line_instance(n, rng, delta=3.0)
            start = time.perf_counter()
            plan = bnb_plan(inst, node_limit=node_limit)
            times.append(time.perf_counter() - start)
            nodes.append(plan.nodes)
            capped += (not plan.complete)
        rows.append({"n": n,
                     "median_s": statistics.median(times), "max_s": max(times),
                     "median_nodes": statistics.median(nodes), "max_nodes": max(nodes),
                     "hit_limit": capped})
    return rows


def timing_vs_levels(n: int = 80, deltas=(6.0, 3.0, 1.5, 0.75, 0.375),
                     repeats: int = 3, seed: int = 2) -> list[dict]:
    """Runtime of the DP as the number of battery levels B grows (n fixed)."""
    rows = []
    for delta in deltas:
        inst = random_line_instance(n, random.Random(seed), delta=delta)
        rows.append({"delta_kwh": delta, "B": inst.levels + 1,
                     "dp_s": _time_it(dp_plan, inst, repeats)})
    return rows


# ---------------------------------------------------------------------------
# Plots
# ---------------------------------------------------------------------------

def plot_timing_vs_n(rows, path="results/timing_vs_n.png"):
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ns = [r["n"] for r in rows]
    ax.loglog(ns, [r["dp_s"] for r in rows], "o-", label="DP, O(n² · B)")
    ax.loglog(ns, [r["greedy_s"] for r in rows], "s-", label="Greedy, O(n²) worst case")
    n0, t0 = ns[0], rows[0]["dp_s"]
    ax.loglog(ns, [t0 * (x / n0) ** 2 for x in ns], "k--", lw=1, label="reference ∝ n²")
    ax.set_xlabel("Number of candidate chargers n")
    ax.set_ylabel("Runtime (seconds, log scale)")
    ax.set_title("Runtime vs number of chargers (B = 61)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    return fig


def plot_bnb(rows, path="results/bnb_nodes.png", node_limit: int = 300_000):
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.axhline(node_limit, color="gray", ls=":", label=f"node cap ({node_limit:,}); search stopped")
    ns = [r["n"] for r in rows]
    ax.semilogy(ns, [r["max_nodes"] for r in rows], "^-", label="worst of the trials")
    ax.semilogy(ns, [r["median_nodes"] for r in rows], "o-", label="median")
    ax.set_xlabel("Number of candidate chargers n")
    ax.set_ylabel("Search-tree nodes visited (log scale)")
    ax.set_title("Branch-and-bound effort vs n (B = 21)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    return fig


def plot_timing_vs_levels(rows, path="results/timing_vs_levels.png"):
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.plot([r["B"] for r in rows], [r["dp_s"] for r in rows], "o-")
    ax.set_xlabel("Battery levels B (= C / Δ + 1)")
    ax.set_ylabel("DP runtime (seconds)")
    ax.set_title("DP runtime vs battery levels (n fixed)")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    return fig

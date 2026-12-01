"""
EV charging route planner: the three planning algorithms.

Problem
-------
Stops are numbered 0 (start), 1..n (chargers, ordered by driving distance
from the start) and n+1 (destination). For every pair i < j we know
    t[i][j]  drive time from stop i to stop j   (hours)
    d[i][j]  drive distance from stop i to stop j (miles)
Each stop has a charging power P[i] in kW (0 at the start and destination).

The vehicle has usable battery capacity C (kWh), consumes c kWh per mile,
starts with b0 kWh and must never arrive anywhere with less than the
reserve r kWh. Battery levels are tracked in steps of delta kWh, so there
are B = C / delta + 1 possible levels (0..B-1 steps of delta). Every stop
where the car charges also costs a fixed overhead h hours (pulling off the
highway, parking, plugging in); h = 0 gives the plain model.

Goal: choose where to stop and how much to charge so that
total time = driving time + charging time is as small as possible.

Algorithms
----------
greedy_plan : "drive as far as you can, then charge to full"   O(n^2)
dp_plan     : dynamic program over (stop, battery level)       O(n^2 * B)
bnb_plan    : depth-first branch-and-bound (exact, exponential) used only
              on small instances to check that the DP is optimal.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

INF = float("inf")


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class Instance:
    """One trip-planning problem."""
    names: list[str]            # names[i] = label of stop i
    t: list[list[float]]        # drive time in hours, t[i][j] for i < j
    d: list[list[float]]        # drive distance in miles, d[i][j] for i < j
    power: list[float]          # charging power in kW (0 = cannot charge)
    capacity: float             # usable battery capacity C (kWh)
    consumption: float          # c, kWh per mile
    start_charge: float         # b0 (kWh)
    reserve: float              # r, minimum kWh on arrival anywhere
    delta: float = 1.0          # battery step size (kWh)
    stop_overhead: float = 0.0  # fixed hours lost per charging stop (exit, park, plug in)

    @property
    def n_stops(self) -> int:
        return len(self.names)

    # Battery quantities expressed as whole steps of delta.
    @property
    def levels(self) -> int:
        """Highest battery level index (a full battery)."""
        return int(round(self.capacity / self.delta))

    def level_of(self, kwh: float) -> int:
        """Largest level not above kwh (we never assume more energy than we have)."""
        return int(math.floor(kwh / self.delta + 1e-9))

    def reserve_level(self) -> int:
        """Smallest level at or above the reserve (we never go below it)."""
        return int(math.ceil(self.reserve / self.delta - 1e-9))

    def energy_steps(self, i: int, j: int) -> int:
        """Battery steps needed to drive from stop i to stop j (rounded up)."""
        return int(math.ceil(self.consumption * self.d[i][j] / self.delta - 1e-9))


@dataclass
class Stop:
    """One charging stop in a plan."""
    index: int                  # stop number in the instance
    name: str
    arrive_kwh: float
    depart_kwh: float
    charge_hours: float


@dataclass
class Plan:
    """The result of a planning algorithm."""
    feasible: bool
    total_hours: float = INF
    drive_hours: float = INF
    charge_hours: float = INF
    stops: list[Stop] = field(default_factory=list)   # charging stops only
    path: list[int] = field(default_factory=list)     # every stop visited, start to end
    nodes: int = 0              # search-tree nodes visited (branch-and-bound only)
    complete: bool = True       # False if branch-and-bound hit its node limit

    @property
    def n_stops(self) -> int:
        return len(self.stops)


# ---------------------------------------------------------------------------
# A. Greedy baseline: drive as far as possible, then charge to full
# ---------------------------------------------------------------------------

def greedy_plan(inst: Instance) -> Plan:
    """Fill-up greedy.

    From the current stop, drive to the farthest later stop that can be
    reached without dropping below the reserve; charge to full there.
    This minimizes the number of stops (when every stop fills up) but not
    the total time: it ignores charger speed and always charges to 100%.
    Time: O(n^2) (for each stop visited, scan the later stops).
    """
    last = inst.n_stops - 1
    full = inst.levels
    reserve = inst.reserve_level()

    i = 0
    b = inst.level_of(inst.start_charge)
    drive = charge = 0.0
    path, stops = [0], []

    while i != last:
        # Farthest reachable stop: stops are ordered by distance from the
        # start, so scan from the end and take the first one that fits.
        nxt = None
        for j in range(last, i, -1):
            if inst.t[i][j] < INF and b - inst.energy_steps(i, j) >= reserve:
                nxt = j
                break
        if nxt is None:
            return Plan(feasible=False)

        drive += inst.t[i][nxt]
        b -= inst.energy_steps(i, nxt)
        i = nxt
        path.append(i)

        if i != last:                                    # charge to full
            if inst.power[i] <= 0:
                return Plan(feasible=False)
            added = (full - b) * inst.delta
            hours = added / inst.power[i] + inst.stop_overhead
            stops.append(Stop(i, inst.names[i], b * inst.delta,
                              full * inst.delta, hours))
            charge += hours
            b = full

    return Plan(True, drive + charge, drive, charge, stops, path)


# ---------------------------------------------------------------------------
# B. Dynamic programming over (stop, battery level)
# ---------------------------------------------------------------------------

def dp_plan(inst: Instance) -> Plan:
    """Optimal plan by dynamic programming.

    Two tables per stop i and battery level b:
        A[i][b] = minimum time to ARRIVE at stop i with b steps
        T[i][b] = minimum time to LEAVE stop i with b steps
    Leaving:  T[i][b] = min( A[i][b],                                (no charging)
                             min over b' < b of A[i][b'] + h + (b - b') * delta / P[i] )
              computed in one upward sweep with
                  S[b] = min( S[b-1] + delta / P[i],  A[i][b] + h )
              so charging costs O(B) per stop instead of O(B^2).
    Driving:  A[j][b - e] <- T[i][b] + t[i][j]  for every later stop j,
              e = steps needed from i to j, and only if b - e >= reserve.
    Answer:   min over b of A[n+1][b].

    Stops are processed in order, so A[i] is final before it is used (the
    stop index makes the state graph a DAG). Total time O(n^2 * B).
    """
    n = inst.n_stops
    last = n - 1
    full = inst.levels
    reserve = inst.reserve_level()
    h = inst.stop_overhead

    A = [[INF] * (full + 1) for _ in range(n)]
    A_from: list[list[tuple | None]] = [[None] * (full + 1) for _ in range(n)]

    b0 = min(inst.level_of(inst.start_charge), full)
    if b0 < reserve:
        return Plan(feasible=False)
    A[0][b0] = 0.0
    T_from: list[list[int | None]] = [[None] * (full + 1) for _ in range(n)]

    for i in range(last):
        T = list(A[i])                      # leaving without charging
        p = inst.power[i]
        if p > 0 and i != 0:
            step_time = inst.delta / p
            S, S_start = INF, None          # best "charging, started at S_start"
            for b in range(full + 1):
                if S + step_time <= A[i][b] + h:
                    S = S + step_time
                else:
                    S, S_start = A[i][b] + h, b
                if S < T[b]:
                    T[b] = S
                    T_from[i][b] = S_start  # charged from S_start up to b

        for b in range(reserve, full + 1):
            here = T[b]
            if here == INF:
                continue
            for j in range(i + 1, n):
                tij = inst.t[i][j]
                if tij == INF:
                    continue
                arrive = b - inst.energy_steps(i, j)
                if arrive < reserve:
                    continue
                if here + tij < A[j][arrive]:
                    A[j][arrive] = here + tij
                    A_from[j][arrive] = (i, b)

    best_b = min(range(full + 1), key=lambda b: A[last][b])
    if A[last][best_b] == INF:
        return Plan(feasible=False)
    return _rebuild(inst, A_from, T_from, last, best_b, A[last][best_b])


def _rebuild(inst: Instance, A_from, T_from, j: int, b: int, total: float) -> Plan:
    """Walk the parent links back from (destination, b) to the start."""
    legs = []                                   # (i, b_arrive_i, b_leave_i, j)
    while A_from[j][b] is not None:
        i, b_leave = A_from[j][b]
        b_start = T_from[i][b_leave]
        b_arrive = b_leave if b_start is None else b_start
        legs.append((i, b_arrive, b_leave, j))
        j, b = i, b_arrive
    legs.reverse()

    drive = charge = 0.0
    path = [0]
    stops: list[Stop] = []
    for i, b_arr, b_leave, j in legs:
        if T_from[i][b_leave] is not None:
            hours = (b_leave - b_arr) * inst.delta / inst.power[i] + inst.stop_overhead
            charge += hours
            stops.append(Stop(i, inst.names[i], b_arr * inst.delta,
                              b_leave * inst.delta, hours))
        drive += inst.t[i][j]
        path.append(j)
    return Plan(True, total, drive, charge, stops, path)


# ---------------------------------------------------------------------------
# C. Branch-and-bound (exact; used to verify the DP on small instances)
# ---------------------------------------------------------------------------

class _NodeLimit(Exception):
    pass


def bnb_plan(inst: Instance, node_limit: int | None = None) -> Plan:
    """Depth-first branch-and-bound over (next stop, charge-to level) choices.

    Branch: at a charger, pick a target battery level; then pick the next stop.
    Bound:  time so far + direct drive time to the destination
            + time to add any missing energy at the fastest charger.
            (Valid because t and d are shortest-path values, so no route
            through intermediate stops is faster or shorter.)
    Prune:  a branch whose bound is not better than the best complete plan.
    Worst case exponential in n; intended for n of about 10 or fewer.
    node_limit stops the search after that many search-tree nodes; the plan
    returned is then the best found so far, with complete = False.
    """
    last = inst.n_stops - 1
    full = inst.levels
    reserve = inst.reserve_level()
    p_max = max((p for p in inst.power if p > 0), default=0.0)

    best = {"time": INF, "moves": None}
    count = [0]

    def lower_bound(i: int, b: int, elapsed: float) -> float:
        if inst.t[i][last] == INF:
            return elapsed
        need = inst.energy_steps(i, last) + reserve - b
        extra = (need * inst.delta / p_max) if (need > 0 and p_max > 0) else 0.0
        return elapsed + inst.t[i][last] + extra

    def search(i: int, b: int, elapsed: float, moves: list) -> None:
        count[0] += 1
        if node_limit is not None and count[0] > node_limit:
            raise _NodeLimit
        if i == last:
            if elapsed < best["time"]:
                best["time"], best["moves"] = elapsed, list(moves)
            return
        if lower_bound(i, b, elapsed) >= best["time"] - 1e-12:
            return                                   # cannot beat the best plan

        # Charge targets: stay at b, or charge up to any higher level.
        targets = [b]
        if inst.power[i] > 0 and i != 0:
            targets = list(range(full, b - 1, -1))   # try fuller first
        for target in targets:
            charge_h = ((target - b) * inst.delta / inst.power[i] + inst.stop_overhead
                        if target > b else 0.0)
            for j in range(last, i, -1):             # farther stops first
                if inst.t[i][j] == INF:
                    continue
                arrive = target - inst.energy_steps(i, j)
                if arrive < reserve:
                    continue
                moves.append((i, b, target, j))
                search(j, arrive, elapsed + charge_h + inst.t[i][j], moves)
                moves.pop()

    b0 = min(inst.level_of(inst.start_charge), full)
    complete = True
    if b0 >= reserve:
        try:
            search(0, b0, 0.0, [])
        except _NodeLimit:
            complete = False
    if best["moves"] is None:
        return Plan(feasible=False, nodes=count[0], complete=complete)

    drive = charge = 0.0
    path, stops = [0], []
    for i, b, target, j in best["moves"]:
        if target > b:
            hours = (target - b) * inst.delta / inst.power[i] + inst.stop_overhead
            charge += hours
            stops.append(Stop(i, inst.names[i], b * inst.delta,
                              target * inst.delta, hours))
        drive += inst.t[i][j]
        path.append(j)
    return Plan(True, drive + charge, drive, charge, stops, path, count[0], complete)


# ---------------------------------------------------------------------------
# Pretty printing
# ---------------------------------------------------------------------------

def format_plan(inst: Instance, plan: Plan, title: str = "") -> str:
    """Readable summary of a plan, for notebook output and screenshots."""
    lines = [title] if title else []
    if not plan.feasible:
        lines.append("  No feasible plan: some gap between chargers is longer than the range.")
        return "\n".join(lines)
    stop_word = "charging + stop overhead" if inst.stop_overhead > 0 else "charge"
    lines.append(f"  Total time : {plan.total_hours:6.2f} h  "
                 f"(drive {plan.drive_hours:.2f} h + {stop_word} {plan.charge_hours:.2f} h)")
    lines.append(f"  Stops      : {plan.n_stops}")
    for k, s in enumerate(plan.stops, 1):
        lines.append(f"    {k}. {s.name:<32} {s.arrive_kwh:5.1f} -> {s.depart_kwh:5.1f} kWh "
                     f"({inst.power[s.index]:g} kW, {s.charge_hours * 60:5.1f} min)")
    return "\n".join(lines)

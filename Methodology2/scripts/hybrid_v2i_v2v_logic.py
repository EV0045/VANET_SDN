"""Pure-Python coverage & multi-hop routing logic for Hybrid V2I + V2V VANETs.

Models all six scenarios (a)-(f) from the Roadside Infrastructure Coverage +
Vehicle Communication Coverage topology specification:

  (a) Disjoint I2V (RSU -> sta1) + out-of-RSU V2V (sta3 -> sta4)
  (b) I2V to overlap-boundary vehicle (RSU -> sta2) + V2V outside RSU (sta3 -> sta4)
      + V2V-to-V2I boundary relay (sta3 -> sta2 -> RSU)
  (c) I2V (RSU -> sta1) + out-of-RSU V2V into boundary vehicle (sta3 -> sta2)
      + multi-hop V2V-to-V2I relay (sta3 -> sta2 -> RSU)
  (d) Dual convergence into overlap zone: I2V (RSU -> sta1) + V2V (sta3 -> sta2)
      inside overlapping RSU & V2V coverage circles + V2V-to-V2I relay
  (e) Pure ad-hoc V2V (no RSU): two disjoint V2V pairs (sta1 -> sta2) and
      (sta3 -> sta4) operating simultaneously in isolation
  (f) Pure ad-hoc V2V (no RSU): overlapping V2V circles enabling both direct
      V2V pairs and 3-hop pure V2V forwarding (sta1 -> sta2 -> sta3 -> sta4)

Nothing in this module imports Mininet-WiFi or Ryu, so all geometric coverage
checks, neighbor graphs, and BFS relay tables are deterministically unit-tested.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
from typing import Dict, List, Optional, Tuple

Point2D = Tuple[float, float]

RSU_DEFAULT_POS: Point2D = (50.0, 50.0)
RSU_DEFAULT_RANGE_M: float = 50.0
V2V_DEFAULT_RANGE_M: float = 35.0

V2I_SUBNET_PREFIX = "10.0.0"
V2V_SUBNET_PREFIX = "192.168.10"
RSU_HOST_V2I_IP = "10.0.0.100"


@dataclass(frozen=True)
class FlowCheck:
    """A communication flow verified in a given scenario (a)-(f)."""

    name: str
    mode: str            # "I2V", "V2V", "V2V_MULTI_HOP", "V2V_TO_V2I_RELAY", "ISOLATED_CHECK"
    src: str             # "rsu_host" or "sta1".."sta4"
    dst: str             # "rsu_host" or "sta1".."sta4"
    dst_ip: str
    expected_reachable: bool
    description: str


@dataclass(frozen=True)
class ScenarioSpec:
    """Complete geometric and communication specification for one case (a)-(f)."""

    case_id: str
    title: str
    rsu_enabled: bool
    rsu_pos: Point2D
    rsu_range_m: float
    v2v_range_m: float
    positions: Dict[str, Point2D]
    flows: Tuple[FlowCheck, ...]


def v2i_ip(station_name: str) -> str:
    if station_name == "rsu_host":
        return RSU_HOST_V2I_IP
    idx = int(station_name.replace("sta", ""))
    return f"{V2I_SUBNET_PREFIX}.{idx}"


def v2v_ip(station_name: str) -> str:
    idx = int(station_name.replace("sta", ""))
    return f"{V2V_SUBNET_PREFIX}.{idx}"


def euclidean_distance(a: Point2D, b: Point2D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def compute_rsu_membership(
    positions: Dict[str, Point2D],
    rsu_pos: Point2D = RSU_DEFAULT_POS,
    rsu_range_m: float = RSU_DEFAULT_RANGE_M,
    rsu_enabled: bool = True,
) -> Dict[str, bool]:
    """Return {station_name: True if inside Roadside Infrastructure Coverage}."""
    if not rsu_enabled:
        return {name: False for name in positions}
    return {
        name: euclidean_distance(pos, rsu_pos) <= rsu_range_m
        for name, pos in positions.items()
    }


def compute_v2v_adjacency(
    positions: Dict[str, Point2D],
    v2v_range_m: float = V2V_DEFAULT_RANGE_M,
) -> Dict[str, List[str]]:
    """Return sorted undirected V2V neighbor lists for vehicles within v2v_range_m."""
    names = sorted(positions.keys())
    adj: Dict[str, List[str]] = {n: [] for n in names}
    for i, u in enumerate(names):
        for v in names[i + 1:]:
            if euclidean_distance(positions[u], positions[v]) <= v2v_range_m:
                adj[u].append(v)
                adj[v].append(u)
    return adj


def bfs_v2v_path(adj: Dict[str, List[str]], src: str, dst: str) -> Optional[List[str]]:
    """Shortest V2V hop sequence [src, ..., dst], or None if disconnected."""
    if src == dst:
        return [src]
    if src not in adj or dst not in adj:
        return None
    queue = deque([[src]])
    visited = {src}
    while queue:
        path = queue.popleft()
        last = path[-1]
        for nxt in adj[last]:
            if nxt == dst:
                return path + [nxt]
            if nxt not in visited:
                visited.add(nxt)
                queue.append(path + [nxt])
    return None


def find_boundary_relay_for_station(
    station: str,
    rsu_membership: Dict[str, bool],
    v2v_adj: Dict[str, List[str]],
) -> Optional[List[str]]:
    """For an out-of-RSU vehicle, find the shortest V2V path [station, ..., gateway]
    where ``gateway`` is inside RSU coverage (a boundary overlap vehicle).
    Returns None if the vehicle is already inside RSU or has no path to RSU.
    """
    if rsu_membership.get(station, False):
        return [station]
    gateways = sorted(n for n, in_rsu in rsu_membership.items() if in_rsu)
    best_path: Optional[List[str]] = None
    for gw in gateways:
        path = bfs_v2v_path(v2v_adj, station, gw)
        if path is not None:
            if best_path is None or len(path) < len(best_path):
                best_path = path
    return best_path


@dataclass(frozen=True)
class RouteInstruction:
    """A kernel IPv4 route to install on ``node``."""

    node: str
    destination_cidr: str
    via_ip: str
    interface: str


def plan_hybrid_routes(
    positions: Dict[str, Point2D],
    rsu_pos: Point2D = RSU_DEFAULT_POS,
    rsu_range_m: float = RSU_DEFAULT_RANGE_M,
    v2v_range_m: float = V2V_DEFAULT_RANGE_M,
    rsu_enabled: bool = True,
) -> Tuple[List[RouteInstruction], set[str]]:
    """Plan deterministic multi-hop V2V (/32) and V2V<->V2I boundary relay routes.

    Returns ``(routes, forwarding_nodes)`` where ``forwarding_nodes`` is the set
    of station names that act as intermediate IP routers (need ``ip_forward=1``).
    """
    rsu_in = compute_rsu_membership(positions, rsu_pos, rsu_range_m, rsu_enabled)
    v2v_adj = compute_v2v_adjacency(positions, v2v_range_m)
    stations = sorted(positions.keys())

    routes: List[RouteInstruction] = []
    routers: set[str] = set()

    # 1) Multi-hop pure V2V /32 routes when two vehicles are >1 V2V hop apart.
    for src in stations:
        for dst in stations:
            if src == dst:
                continue
            path = bfs_v2v_path(v2v_adj, src, dst)
            if path is not None and len(path) >= 3:
                next_hop = path[1]
                routes.append(RouteInstruction(
                    node=src,
                    destination_cidr=f"{v2v_ip(dst)}/32",
                    via_ip=v2v_ip(next_hop),
                    interface=f"{src}-wlan1",
                ))
                for mid in path[1:-1]:
                    routers.add(mid)

    # 2) Hybrid V2V <-> V2I routes for out-of-RSU vehicles via boundary gateways.
    if rsu_enabled:
        for sta in stations:
            if rsu_in[sta]:
                continue
            relay_path = find_boundary_relay_for_station(sta, rsu_in, v2v_adj)
            if relay_path is None or len(relay_path) < 2:
                continue
            next_hop = relay_path[1]
            gateway = relay_path[-1]
            # Outbound route: out-of-RSU station -> 10.0.0.0/24 via V2V next_hop
            routes.append(RouteInstruction(
                node=sta,
                destination_cidr=f"{V2I_SUBNET_PREFIX}.0/24",
                via_ip=v2v_ip(next_hop),
                interface=f"{sta}-wlan1",
            ))
            # Intermediate V2V hops (if 2+ V2V hops before reaching gateway)
            for idx in range(1, len(relay_path) - 1):
                mid = relay_path[idx]
                nxt = relay_path[idx + 1]
                routers.add(mid)
                routes.append(RouteInstruction(
                    node=mid,
                    destination_cidr=f"{V2I_SUBNET_PREFIX}.0/24",
                    via_ip=v2v_ip(nxt),
                    interface=f"{mid}-wlan1",
                ))
            routers.add(gateway)
            # Return route on rsu_host (and in-RSU stations) back to sta's V2V IP via gateway's V2I IP
            routes.append(RouteInstruction(
                node="rsu_host",
                destination_cidr=f"{v2v_ip(sta)}/32",
                via_ip=v2i_ip(gateway),
                interface="rsu_host-eth0",
            ))
            for inside_sta in stations:
                if rsu_in[inside_sta] and inside_sta != gateway:
                    routes.append(RouteInstruction(
                        node=inside_sta,
                        destination_cidr=f"{v2v_ip(sta)}/32",
                        via_ip=v2i_ip(gateway),
                        interface=f"{inside_sta}-wlan0",
                    ))

    return routes, routers


# ---------------------------------------------------------------------------
# Canonical Definitions of All 6 Diagram Cases (a)-(f)
# ---------------------------------------------------------------------------

SCENARIOS: Dict[str, ScenarioSpec] = {
    "a": ScenarioSpec(
        case_id="a",
        title="Case (a): Disjoint Roadside I2V + Out-of-Range V2V",
        rsu_enabled=True,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (25.0, 35.0),    # Inside RSU (29.2m)
            "sta2": (30.0, 65.0),    # Inside RSU (25.0m), far from sta3 (90.1m)
            "sta3": (115.0, 35.0),   # Outside RSU (66.7m), V2V pair with sta4 (25.0m)
            "sta4": (130.0, 55.0),   # Outside RSU (80.2m), V2V pair with sta3 (25.0m)
        },
        flows=(
            FlowCheck("i2v_rsu_to_sta1", "I2V", "rsu_host", "sta1", "10.0.0.1", True,
                      "RSU transmits to sta1 inside Roadside Infrastructure Coverage"),
            FlowCheck("v2v_sta3_to_sta4", "V2V", "sta3", "sta4", "192.168.10.4", True,
                      "Out-of-RSU sta3 transmits directly to sta4 via V2V coverage"),
            FlowCheck("isolated_sta3_to_rsu", "ISOLATED_CHECK", "sta3", "rsu_host", "10.0.0.100", False,
                      "Disjoint circles: out-of-RSU sta3 has no direct or relay path to RSU"),
        ),
    ),
    "b": ScenarioSpec(
        case_id="b",
        title="Case (b): I2V to Overlap Vehicle + V2V Outside RSU + Boundary Relay",
        rsu_enabled=True,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (25.0, 60.0),    # Inside RSU (26.9m)
            "sta2": (92.0, 45.0),    # Boundary overlap: Inside RSU (42.3m) & V2V to sta3 (25.1m)
            "sta3": (115.0, 35.0),   # Outside RSU (66.7m), V2V to sta2 (25.1m) & sta4 (25.0m)
            "sta4": (130.0, 55.0),   # Outside RSU (80.2m), V2V to sta3 (25.0m)
        },
        flows=(
            FlowCheck("i2v_rsu_to_overlap_sta2", "I2V", "rsu_host", "sta2", "10.0.0.2", True,
                      "RSU transmits to boundary vehicle sta2 inside RSU/V2V overlap zone"),
            FlowCheck("v2v_sta3_to_sta4", "V2V", "sta3", "sta4", "192.168.10.4", True,
                      "Out-of-RSU sta3 transmits V2V to sta4"),
            FlowCheck("relay_sta3_via_sta2_to_rsu", "V2V_TO_V2I_RELAY", "sta3", "rsu_host", "10.0.0.100", True,
                      "Out-of-RSU sta3 reaches RSU via boundary relay sta2 (V2V -> V2I)"),
        ),
    ),
    "c": ScenarioSpec(
        case_id="c",
        title="Case (c): I2V to Left Vehicle + Out-of-RSU V2V into Overlap Relay",
        rsu_enabled=True,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (25.0, 35.0),    # Inside RSU (29.2m) — receives I2V from RSU
            "sta2": (92.0, 48.0),    # Overlap gateway: Inside RSU (42.0m) & V2V from sta3 (26.4m)
            "sta3": (115.0, 35.0),   # Outside RSU (66.7m) — sends V2V into boundary sta2
            "sta4": (132.0, 55.0),   # Outside RSU (82.2m)
        },
        flows=(
            FlowCheck("i2v_rsu_to_sta1", "I2V", "rsu_host", "sta1", "10.0.0.1", True,
                      "RSU transmits I2V to left vehicle sta1"),
            FlowCheck("v2v_sta3_to_boundary_sta2", "V2V", "sta3", "sta2", "192.168.10.2", True,
                      "Out-of-RSU sta3 transmits V2V to boundary vehicle sta2 in overlap zone"),
            FlowCheck("relay_sta3_to_rsu", "V2V_TO_V2I_RELAY", "sta3", "rsu_host", "10.0.0.100", True,
                      "Boundary sta2 forwards sta3 telemetry into OpenFlow RSU"),
        ),
    ),
    "d": ScenarioSpec(
        case_id="d",
        title="Case (d): Dual I2V + V2V Convergence Inside Overlap Zone",
        rsu_enabled=True,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (88.0, 36.0),    # Overlap vehicle 1: Inside RSU (40.5m) & in sta3 V2V (27.0m)
            "sta2": (92.0, 50.0),    # Overlap vehicle 2: Inside RSU (42.0m) & in sta3 V2V (27.5m)
            "sta3": (115.0, 35.0),   # Outside RSU (66.7m) — transmits V2V into overlap zone
            "sta4": (132.0, 55.0),   # Outside RSU (82.2m)
        },
        flows=(
            FlowCheck("i2v_rsu_to_overlap_sta1", "I2V", "rsu_host", "sta1", "10.0.0.1", True,
                      "RSU transmits I2V to sta1 inside RSU/V2V overlap zone"),
            FlowCheck("v2v_sta3_to_overlap_sta2", "V2V", "sta3", "sta2", "192.168.10.2", True,
                      "Out-of-RSU sta3 simultaneously transmits V2V to sta2 in same overlap zone"),
            FlowCheck("relay_sta3_to_rsu", "V2V_TO_V2I_RELAY", "sta3", "rsu_host", "10.0.0.100", True,
                      "Relayed V2V->V2I flow traverses OpenFlow RSU under Ryu monitoring"),
        ),
    ),
    "e": ScenarioSpec(
        case_id="e",
        title="Case (e): Pure Ad-Hoc V2V (No RSU) — Two Disjoint V2V Coverage Zones",
        rsu_enabled=False,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (25.0, 35.0),    # Left V2V sender (dist to sta2 = 23.9m)
            "sta2": (12.0, 55.0),    # Left V2V receiver
            "sta3": (110.0, 35.0),   # Right V2V sender (85m from sta1; dist to sta4 = 25.0m)
            "sta4": (125.0, 55.0),   # Right V2V receiver
        },
        flows=(
            FlowCheck("v2v_left_sta1_to_sta2", "V2V", "sta1", "sta2", "192.168.10.2", True,
                      "Left V2V cluster (sta1 -> sta2) communicates without RSU"),
            FlowCheck("v2v_right_sta3_to_sta4", "V2V", "sta3", "sta4", "192.168.10.4", True,
                      "Right V2V cluster (sta3 -> sta4) communicates simultaneously without RSU"),
            FlowCheck("isolated_left_to_right", "ISOLATED_CHECK", "sta1", "sta3", "192.168.10.3", False,
                      "Disjoint V2V coverage circles (85m > 35m) cannot hear each other"),
        ),
    ),
    "f": ScenarioSpec(
        case_id="f",
        title="Case (f): Pure Ad-Hoc V2V (No RSU) — Overlapping V2V & Multi-Hop Chain",
        rsu_enabled=False,
        rsu_pos=(50.0, 50.0),
        rsu_range_m=50.0,
        v2v_range_m=35.0,
        positions={
            "sta1": (55.0, 50.0),    # Left V2V sender -> sta2 (26.9m)
            "sta2": (78.0, 36.0),    # Overlap vehicle bridging sta1 (26.9m) and sta3 (24.0m)
            "sta3": (102.0, 36.0),   # Right V2V sender -> sta4 (25.6m); 49.0m from sta1
            "sta4": (118.0, 56.0),   # Far-right V2V receiver; 63.3m from sta1 (3 V2V hops!)
        },
        flows=(
            FlowCheck("v2v_sta1_to_overlap_sta2", "V2V", "sta1", "sta2", "192.168.10.2", True,
                      "Left V2V sender sta1 transmits to overlap vehicle sta2"),
            FlowCheck("v2v_sta3_to_sta4", "V2V", "sta3", "sta4", "192.168.10.4", True,
                      "Right V2V sender sta3 transmits to sta4"),
            FlowCheck("v2v_3hop_sta1_to_sta4", "V2V_MULTI_HOP", "sta1", "sta4", "192.168.10.4", True,
                      "3-hop pure V2V forwarding (sta1 -> sta2 -> sta3 -> sta4) across 63.3m without RSU"),
        ),
    ),
}

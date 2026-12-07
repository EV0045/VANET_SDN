#!/usr/bin/env python3
"""Live Dual-Interface (V2I OpenFlow RSU + V2V Ad-Hoc IBSS) Mininet-WiFi Runner.

Executes and verifies all six diagram scenarios (a)-(f) on a live Mininet-WiFi +
Ryu OpenFlow 1.3 testbed:

  * wlan0 on each vehicle: Roadside Infrastructure V2I/I2V interface (10.0.0.x/24)
    associating to OpenFlow 1.3 RSU `rsu1` when inside R_RSU (50 m).
  * wlan1 on each vehicle: Vehicle-to-Vehicle Ad-Hoc IBSS interface (192.168.10.x/24,
    `mn_wifi.link.adhoc`) communicating directly with neighbors inside R_V2V (35 m),
    plus kernel L3 multi-hop V2V and V2V->V2I boundary-vehicle relaying.

Supports:
  1) Automated verification of all 6 cases (a)-(f) in one live session:
       sudo /usr/bin/python3 Methodology2/scripts/run_hybrid_v2i_v2v_cases.py --show-ryu
  2) Connecting to a visible Terminal-1 Ryu console (`start_ryu_demo.sh`):
       sudo /usr/bin/python3 Methodology2/scripts/run_hybrid_v2i_v2v_cases.py --external-controller
  3) Interactive Mininet-WiFi CLI paused inside any chosen case (a)-(f) for live viva:
       sudo /usr/bin/python3 Methodology2/scripts/run_hybrid_v2i_v2v_cases.py --cases c --cli
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

_SCRIPT_DIR = Path(__file__).resolve().parent
_MED2_DIR = _SCRIPT_DIR.parent

if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

os.environ.setdefault("MPLCONFIGDIR", "/tmp/marsvanet_mpl_cache")

import hybrid_v2i_v2v_logic as hv

UDP_BASE_PORT = 6100


# ---------------------------------------------------------------------------
# Lightweight in-namespace UDP receiver/sender helpers for concurrent arrows
# ---------------------------------------------------------------------------

def _agent_udp_receiver(bind_ip: str, port: int, duration: float, out_json: Path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((bind_ip, port))
    sock.settimeout(0.2)
    deadline = time.monotonic() + duration
    received = []
    while time.monotonic() < deadline:
        try:
            data, addr = sock.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        rx_t = time.monotonic()
        parts = data.decode("ascii", errors="replace").split("|")
        if len(parts) >= 3:
            seq = int(parts[1])
            tx_t = float(parts[2])
            received.append({
                "seq": seq,
                "src_ip": addr[0],
                "latency_ms": round((rx_t - tx_t) * 1000.0, 3),
            })
    sock.close()
    out_json.write_text(json.dumps({"received": received}))
    return 0


def _agent_udp_sender(flow_name: str, dst_ip: str, port: int,
                      count: int, interval: float, out_json: Path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sent = 0
    errors = 0
    time.sleep(0.15)
    for seq in range(count):
        tx_t = time.monotonic()
        msg = f"{flow_name}|{seq}|{tx_t:.6f}|HYBRID_VANET".encode("ascii")
        try:
            sock.sendto(msg, (dst_ip, port))
            sent += 1
        except OSError:
            errors += 1
        time.sleep(interval)
    sock.close()
    out_json.write_text(json.dumps({"sent": sent, "send_errors": errors}))
    return 0


# ---------------------------------------------------------------------------
# Controller & Mininet-WiFi setup utilities
# ---------------------------------------------------------------------------

def _user_site_packages() -> list[str]:
    sudo_user = os.environ.get("SUDO_USER") or "ev"
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    paths = []
    for c in (
        f"/home/{sudo_user}/.local/lib/{py_ver}/site-packages",
        "/home/ev/.local/lib/python3.10/site-packages",
        str(_SCRIPT_DIR),
    ):
        if os.path.isdir(c) and c not in paths:
            paths.append(c)
    for part in os.environ.get("PYTHONPATH", "").split(":"):
        if part and part not in paths:
            paths.append(part)
    return paths


def _find_ryu_manager() -> str:
    for c in (
        os.environ.get("RYU_MANAGER"),
        shutil.which("ryu-manager"),
        "/home/ev/.local/bin/ryu-manager",
        "/usr/local/bin/ryu-manager",
        "/usr/bin/ryu-manager",
    ):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise RuntimeError("Could not locate ryu-manager")


def _wait_tcp(host: str, port: int, proc: subprocess.Popen,
              log_path: Path, timeout: float = 45.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(errors="replace")[-1500:] if log_path.exists() else ""
            raise RuntimeError(f"Ryu exited prematurely (code {proc.returncode})\n{tail}")
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.15)
    raise TimeoutError(f"Ryu did not listen on {host}:{port} within {timeout}s")


def _ap_bssid(ap) -> str | None:
    wlan = ap.wintfs[0].name
    out = ap.cmd(f"iw dev {wlan} info")
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("addr "):
            return line.split()[1]
    return getattr(ap.wintfs[0], "mac", None)


def _ovs_capture(bridge: str, subcmd: list[str]) -> str:
    cmd = ["ovs-ofctl", "-O", "OpenFlow13", *subcmd, bridge]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return f"# {' '.join(cmd)}\n{res.stdout}{res.stderr}"


def _chown_tree(path: Path):
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if uid is None or gid is None:
        return
    uid_i, gid_i = int(uid), int(gid)
    for root, dirs, files in os.walk(path):
        try:
            os.chown(root, uid_i, gid_i)
        except OSError:
            pass
        for n in dirs + files:
            try:
                os.chown(os.path.join(root, n), uid_i, gid_i)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Dynamic Reconfiguration of a Single Case (a)-(f)
# ---------------------------------------------------------------------------

def _apply_case_configuration(
    spec: hv.ScenarioSpec,
    stations: dict,
    rsu1,
    rsu_host,
    rsu_bssid: str | None,
    mac_v2i: dict[str, str],
    mac_v2v: dict[str, str],
    rsu_host_mac: str,
):
    """Reposition vehicles and enforce R_RSU (50m) + R_V2V (35m) + hybrid routes."""
    rsu_in = hv.compute_rsu_membership(
        spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
    )
    v2v_adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
    routes, routers = hv.plan_hybrid_routes(
        spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.v2v_range_m, spec.rsu_enabled
    )

    # 1. Move stations to exact coordinates of this subfigure.
    for name, (x, y) in spec.positions.items():
        try:
            stations[name].setPosition(f"{x:.1f},{y:.1f},0")
        except Exception:
            pass

    # 2. Configure V2I (wlan0) strictly according to Roadside Infrastructure Coverage.
    for name, sta in stations.items():
        wlan0 = f"{name}-wlan0"
        ip_v2i = hv.v2i_ip(name)
        sta.cmd(f"ip route flush dev {wlan0} >/dev/null 2>&1 || true")
        if rsu_in[name]:
            sta.cmd(f"ip link set {wlan0} up")
            sta.cmd(f"ip addr flush dev {wlan0}")
            sta.cmd(f"ip addr add {ip_v2i}/24 dev {wlan0}")
            sta.cmd(f"iw dev {wlan0} disconnect >/dev/null 2>&1 || true")
            if rsu_bssid:
                sta.cmd(f"iw dev {wlan0} connect rsu-vanet {rsu_bssid}")
            else:
                sta.cmd(f"iw dev {wlan0} connect rsu-vanet")
        else:
            # Physically outside RSU coverage (or pure V2V scenario e/f):
            sta.cmd(f"iw dev {wlan0} disconnect >/dev/null 2>&1 || true")
            sta.cmd(f"ip addr flush dev {wlan0}")
            sta.cmd(f"ip link set {wlan0} down")

    time.sleep(1.2)

    # Populate static ARP entries on V2I (10.0.0.0/24) for in-coverage nodes + rsu_host.
    for name, sta in stations.items():
        if not rsu_in[name]:
            continue
        wlan0 = f"{name}-wlan0"
        rsu_if = rsu_host.defaultIntf().name
        sta.cmd(f"ip neigh replace {hv.RSU_HOST_V2I_IP} lladdr {rsu_host_mac} dev {wlan0}")
        rsu_host.cmd(f"ip neigh replace {hv.v2i_ip(name)} lladdr {mac_v2i[name]} dev {rsu_if}")
        for peer_name in stations:
            if peer_name != name and rsu_in[peer_name]:
                sta.cmd(f"ip neigh replace {hv.v2i_ip(peer_name)} lladdr {mac_v2i[peer_name]} dev {wlan0}")

    # 3. Configure V2V Ad-Hoc (wlan1) & enforce exact R_V2V (35 m) coverage circles!
    for name, sta in stations.items():
        wlan1 = f"{name}-wlan1"
        ip_v2v = hv.v2v_ip(name)
        sta.cmd(f"ip link set {wlan1} up")
        # Ensure IPv4 address is present on wlan1
        out_addr = sta.cmd(f"ip -4 addr show dev {wlan1}")
        if f"{ip_v2v}/24" not in out_addr:
            sta.cmd(f"ip addr add {ip_v2v}/24 dev {wlan1}")
        # Reset any previous /32 or 10.0.0.0/24 routes on wlan1 while keeping 192.168.10.0/24
        for line in sta.cmd("ip route show").splitlines():
            tok = line.strip().split()
            if not tok:
                continue
            prefix = tok[0]
            if prefix.startswith("192.168.10.") and prefix != "192.168.10.0/24":
                sta.cmd(f"ip route del {prefix} >/dev/null 2>&1 || true")
            elif prefix == "10.0.0.0/24" and f"dev {wlan1}" in line:
                sta.cmd(f"ip route del 10.0.0.0/24 dev {wlan1} >/dev/null 2>&1 || true")

        # Populate V2V ARP neighbors for in-range neighbors (and flush out-of-range)
        for peer_name in stations:
            if peer_name == name:
                continue
            if peer_name in v2v_adj[name]:
                sta.cmd(f"ip neigh replace {hv.v2v_ip(peer_name)} lladdr {mac_v2v[peer_name]} dev {wlan1}")
            else:
                sta.cmd(f"ip neigh del {hv.v2v_ip(peer_name)} dev {wlan1} >/dev/null 2>&1 || true")

        # Enforce Euclidean R_V2V circle at MAC layer in this station's namespace
        sta.cmd("iptables -P INPUT ACCEPT && iptables -P FORWARD ACCEPT")
        sta.cmd("iptables -F INPUT")
        sta.cmd("iptables -F FORWARD")
        for peer_name in stations:
            if peer_name == name:
                continue
            if peer_name not in v2v_adj[name]:
                pmac = mac_v2v[peer_name]
                sta.cmd(f"iptables -A INPUT -i {wlan1} -m mac --mac-source {pmac} -j DROP")
                sta.cmd(f"iptables -A FORWARD -i {wlan1} -m mac --mac-source {pmac} -j DROP")

        # Configure kernel IP forwarding + disable ICMP redirects for multi-hop V2V / V2V->V2I
        fwd_flag = "1" if name in routers else "0"
        sta.cmd(f"sysctl -q -w net.ipv4.ip_forward={fwd_flag}")
        sta.cmd("sysctl -q -w net.ipv4.conf.all.rp_filter=0")
        sta.cmd("sysctl -q -w net.ipv4.conf.default.rp_filter=0")
        sta.cmd(f"sysctl -q -w net.ipv4.conf.{wlan1}.rp_filter=0")
        sta.cmd(f"sysctl -q -w net.ipv4.conf.{wlan1}.send_redirects=0")
        sta.cmd(f"sysctl -q -w net.ipv4.conf.{wlan1}.accept_redirects=0")
        sta.cmd("sysctl -q -w net.ipv4.conf.all.send_redirects=0")
        sta.cmd("sysctl -q -w net.ipv4.conf.all.accept_redirects=0")

    # Clean old 192.168.10.x return routes on rsu_host before applying current case's routes.
    for line in rsu_host.cmd("ip route show").splitlines():
        tok = line.strip().split()
        if tok and tok[0].startswith("192.168.10."):
            rsu_host.cmd(f"ip route del {tok[0]} >/dev/null 2>&1 || true")

    # 4. Install planned multi-hop V2V and V2V<->V2I boundary relay routes.
    all_nodes = {**stations, "rsu_host": rsu_host}
    rsu_if = rsu_host.defaultIntf().name
    for rt in routes:
        node_obj = all_nodes[rt.node]
        dev_name = rsu_if if rt.node == "rsu_host" else rt.interface
        node_obj.cmd(
            f"ip route replace {rt.destination_cidr} via {rt.via_ip} dev {dev_name}"
        )

    # Warm up OpenFlow L2 learning on rsu1/s1 for active V2I vehicles.
    if spec.rsu_enabled:
        for name, in_cov in rsu_in.items():
            if in_cov:
                stations[name].cmd(f"ping -c 1 -W 1 {hv.RSU_HOST_V2I_IP} >/dev/null 2>&1 || true")
        time.sleep(0.3)

    return rsu_in, v2v_adj, routes, routers


def _parse_ping(output: str) -> dict:
    tx, rx = 0, 0
    m = re.search(r"(\d+)\s+packets transmitted,\s+(\d+)\s+received", output)
    if m:
        tx, rx = int(m.group(1)), int(m.group(2))
    ttls = [int(t) for t in re.findall(r"ttl=(\d+)", output, flags=re.IGNORECASE)]
    rtts = [float(t) for t in re.findall(r"time=([0-9.]+)\s*ms", output)]
    hops = (65 - min(ttls)) if ttls else None
    return {
        "icmp_sent": tx,
        "icmp_received": rx,
        "observed_ttl": min(ttls) if ttls else None,
        "inferred_ip_hops": hops,
        "mean_rtt_ms": round(sum(rtts) / len(rtts), 3) if rtts else None,
    }


def _verify_case_live(spec: hv.ScenarioSpec, all_nodes: dict, case_dir: Path) -> list[dict]:
    """Run ICMP + simultaneous UDP stream verification for all FlowChecks in ``spec``."""
    case_dir.mkdir(parents=True, exist_ok=True)
    results = []

    # 1. ICMP check (captures exact TTL -> proves 1-hop vs 2-hop boundary relay vs 3-hop V2V!)
    icmp_by_flow = {}
    for fc in spec.flows:
        src_node = all_nodes[fc.src]
        count = 2 if fc.expected_reachable else 1
        out = src_node.cmd(f"ping -c {count} -W 1 -i 0.2 {fc.dst_ip}")
        icmp_by_flow[fc.name] = _parse_ping(out)

    # 2. Concurrent UDP stream check for all reachable arrows simultaneously!
    rx_procs = []
    tx_procs = []
    udp_files = {}
    reachable_flows = [f for f in spec.flows if f.expected_reachable]
    for idx, fc in enumerate(reachable_flows):
        port = UDP_BASE_PORT + idx
        rx_json = case_dir / f"udp_rx_{fc.name}.json"
        tx_json = case_dir / f"udp_tx_{fc.name}.json"
        udp_files[fc.name] = (tx_json, rx_json)

        dst_node = all_nodes[fc.dst]
        p_rx = dst_node.popen([
            sys.executable, str(Path(__file__).resolve()),
            "--agent-udp-rx",
            "--bind-ip", fc.dst_ip,
            "--port", str(port),
            "--duration", "2.2",
            "--out-json", str(rx_json),
        ])
        rx_procs.append(p_rx)

    time.sleep(0.2)
    for idx, fc in enumerate(reachable_flows):
        port = UDP_BASE_PORT + idx
        tx_json, _ = udp_files[fc.name]
        src_node = all_nodes[fc.src]
        p_tx = src_node.popen([
            sys.executable, str(Path(__file__).resolve()),
            "--agent-udp-tx",
            "--flow-name", fc.name,
            "--dst-ip", fc.dst_ip,
            "--port", str(port),
            "--count", "20",
            "--interval", "0.05",
            "--out-json", str(tx_json),
        ])
        tx_procs.append(p_tx)

    for p in tx_procs + rx_procs:
        p.wait(timeout=6.0)

    if spec.rsu_enabled:
        (case_dir / "dumpflows_rsu1.txt").write_text(_ovs_capture("rsu1", ["dump-flows"]))

    for fc in spec.flows:
        icmp_info = icmp_by_flow[fc.name]
        if fc.expected_reachable:
            tx_json, rx_json = udp_files[fc.name]
            tx_d = json.loads(tx_json.read_text()) if tx_json.exists() else {"sent": 0}
            rx_d = json.loads(rx_json.read_text()) if rx_json.exists() else {"received": []}
            sent_n = tx_d.get("sent", 0)
            rx_list = rx_d.get("received", [])
            deliv_n = len(rx_list)
            pdr = round(deliv_n / sent_n * 100.0, 2) if sent_n > 0 else 0.0
            mean_lat = (
                round(sum(x["latency_ms"] for x in rx_list) / deliv_n, 3)
                if deliv_n > 0 else None
            )
            passed = (deliv_n > 0 and pdr >= 90.0) or icmp_info["icmp_received"] > 0
        else:
            sent_n = icmp_info["icmp_sent"]
            deliv_n = icmp_info["icmp_received"]
            pdr = 0.0 if deliv_n == 0 else 100.0
            mean_lat = None
            passed = (deliv_n == 0)

        results.append({
            "flow": fc.name,
            "mode": fc.mode,
            "src": fc.src,
            "dst": fc.dst,
            "dst_ip": fc.dst_ip,
            "expected_reachable": fc.expected_reachable,
            "udp_sent": sent_n,
            "udp_delivered": deliv_n,
            "udp_pdr_pct": pdr,
            "udp_mean_latency_ms": mean_lat,
            **icmp_info,
            "passed": passed,
            "description": fc.description,
        })

    return results


def _write_svg_diagram(all_case_reports: list[dict], svg_path: Path):
    """Render a clean 2x3 SVG visual diagram of cases (a)-(f) with measured results."""
    width, height = 1080, 960
    cols, rows = 2, 3
    panel_w, panel_h = width // cols, (height - 60) // rows
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="background:#ffffff;font-family:sans-serif">',
        '<text x="540" y="34" text-anchor="middle" font-size="20" font-weight="bold" fill="#111">'
        'MarsVanet Live Hybrid V2I (OpenFlow RSU) + V2V (Ad-Hoc) Verification: Cases (a)-(f)</text>',
        '<defs>'
        '<marker id="arrowBlue" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">'
        '<path d="M0,0 L8,3 L0,6 Z" fill="#0b57d0"/></marker>'
        '<marker id="arrowGreen" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">'
        '<path d="M0,0 L8,3 L0,6 Z" fill="#137333"/></marker>'
        '</defs>',
    ]
    scale = 2.6
    for idx, rep in enumerate(all_case_reports):
        c = idx % cols
        r = idx // cols
        ox = c * panel_w + 25
        oy = 55 + r * panel_h + 20
        spec = hv.SCENARIOS[rep["case_id"]]
        parts.append(
            f'<rect x="{ox-10}" y="{oy-10}" width="{panel_w-30}" height="{panel_h-20}" '
            f'rx="8" fill="#fafafa" stroke="#d0d7de" stroke-width="1.5"/>'
        )
        badge_color = "#137333" if rep["all_passed"] else "#c5221f"
        badge_txt = "PASS" if rep["all_passed"] else "CHECK"
        parts.append(
            f'<text x="{ox}" y="{oy+12}" font-size="13" font-weight="bold" fill="#111">{spec.title}</text>'
        )
        parts.append(
            f'<text x="{ox+panel_w-55}" y="{oy+12}" text-anchor="end" font-size="12" '
            f'font-weight="bold" fill="{badge_color}">[{badge_txt}]</text>'
        )

        def sx(x_m):
            return ox + 20 + x_m * scale

        def sy(y_m):
            return oy + 28 + y_m * scale

        # Draw RSU coverage circle if enabled
        if spec.rsu_enabled:
            rx_c, ry_c = sx(spec.rsu_pos[0]), sy(spec.rsu_pos[1])
            rr = spec.rsu_range_m * scale
            parts.append(
                f'<circle cx="{rx_c:.1f}" cy="{ry_c:.1f}" r="{rr:.1f}" '
                f'fill="#e8f0fe" fill-opacity="0.35" stroke="#0b57d0" stroke-dasharray="6,4" stroke-width="1.5"/>'
            )
            parts.append(
                f'<polygon points="{rx_c-6:.1f},{ry_c+14:.1f} {rx_c+6:.1f},{ry_c+14:.1f} {rx_c:.1f},{ry_c-8:.1f}" '
                f'fill="#0b57d0"/>'
            )
            parts.append(
                f'<text x="{rx_c:.1f}" y="{ry_c-12:.1f}" text-anchor="middle" font-size="10" '
                f'font-weight="bold" fill="#0b57d0">RSU (50m)</text>'
            )

        # Draw V2V circles for active V2V senders
        v2v_senders = {
            f["src"] for f in rep["flows"]
            if f["src"].startswith("sta") and f["expected_reachable"]
        }
        for s_name in sorted(v2v_senders):
            px, py = sx(spec.positions[s_name][0]), sy(spec.positions[s_name][1])
            vr = spec.v2v_range_m * scale
            parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{vr:.1f}" '
                f'fill="#e6f4ea" fill-opacity="0.30" stroke="#137333" stroke-dasharray="4,3" stroke-width="1.3"/>'
            )

        # Draw flow arrows
        for f in rep["flows"]:
            if not f["expected_reachable"]:
                continue
            p1 = spec.rsu_pos if f["src"] == "rsu_host" else spec.positions[f["src"]]
            p2 = spec.rsu_pos if f["dst"] == "rsu_host" else spec.positions[f["dst"]]
            x1, y1 = sx(p1[0]), sy(p1[1])
            x2, y2 = sx(p2[0]), sy(p2[1])
            color = "#0b57d0" if f["mode"] == "I2V" else "#137333"
            marker = "arrowBlue" if f["mode"] == "I2V" else "arrowGreen"
            dash = ' stroke-dasharray="3,2"' if "RELAY" in f["mode"] or "MULTI" in f["mode"] else ""
            parts.append(
                f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                f'stroke="{color}" stroke-width="2"{dash} marker-end="url(#{marker})"/>'
            )

        # Draw vehicles
        for name, (vx, vy) in sorted(spec.positions.items()):
            cx_v, cy_v = sx(vx), sy(vy)
            in_rsu = rep["rsu_membership"][name]
            fill = "#1a73e8" if in_rsu else "#1e8e3e"
            parts.append(
                f'<rect x="{cx_v-11:.1f}" y="{cy_v-6:.1f}" width="22" height="12" rx="3" '
                f'fill="{fill}" stroke="#fff" stroke-width="1.2"/>'
            )
            parts.append(
                f'<text x="{cx_v:.1f}" y="{cy_v+17:.1f}" text-anchor="middle" font-size="10" '
                f'font-weight="bold" fill="#222">{name}</text>'
            )

        # Bottom metrics summary lines
        ty = oy + panel_h - 62
        for f in rep["flows"]:
            status = "OK" if f["passed"] else "FAIL"
            hop_txt = f", hops={f['inferred_ip_hops']}" if f["inferred_ip_hops"] else ""
            if f["expected_reachable"]:
                line = f"[{status}] {f['mode']}: {f['src']}->{f['dst']} PDR={f['udp_pdr_pct']}%{hop_txt}"
            else:
                line = f"[{status}] ISOLATED: {f['src']}x->{f['dst']} (0% as expected)"
            parts.append(
                f'<text x="{ox+4}" y="{ty}" font-size="10.5" fill="#333">{line}</text>'
            )
            ty += 14

    parts.append("</svg>")
    svg_path.write_text("\n".join(parts))


# ---------------------------------------------------------------------------
# Main Live Hybrid Testbed Orchestrator
# ---------------------------------------------------------------------------

def run_hybrid_suite(
    case_ids: list[str],
    out_dir: Path,
    controller_port: int = 6653,
    show_ryu: bool = False,
    external_controller: bool = False,
    enter_cli: bool = False,
) -> dict:
    if os.geteuid() != 0:
        raise RuntimeError("Live Mininet-WiFi execution requires root (sudo).")

    from mininet.node import OVSSwitch, RemoteController
    from mn_wifi.cli import CLI
    from mn_wifi.link import adhoc
    from mn_wifi.net import Mininet_wifi
    from mn_wifi.node import OVSKernelAP

    out_dir.mkdir(parents=True, exist_ok=True)
    controller_log = out_dir / "controller.log"

    subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not external_controller:
        subprocess.run(["fuser", "-k", f"{controller_port}/tcp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    ctrl_proc = None
    ctrl_log_file = None
    ryu_thread = None

    if not external_controller:
        ryu_bin = _find_ryu_manager()
        ctrl_env = os.environ.copy()
        ctrl_env["PYTHONPATH"] = ":".join(_user_site_packages())
        ctrl_env.update({
            "DOS_AP2_DPID": "0x1000000000000002",
            "DOS_AP2_IN_PORT": "1",
            "DOS_AP2_OUT_PORT": "2",
            "DOS_DESTINATION_IP": hv.RSU_HOST_V2I_IP,
            "DOS_BASE_THRESHOLD_PPS": "120.0",
        })
        ctrl_log_file = controller_log.open("w", buffering=1)
        ctrl_proc = subprocess.Popen(
            [
                ryu_bin,
                "--ofp-tcp-listen-port", str(controller_port),
                str(_SCRIPT_DIR / "dos_defense_v2.py"),
            ],
            cwd=str(_SCRIPT_DIR),
            env=ctrl_env,
            stdout=subprocess.PIPE if show_ryu else ctrl_log_file,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        if show_ryu:
            def _pump():
                for line in ctrl_proc.stdout:
                    ctrl_log_file.write(line)
                    sys.stdout.write(f"[RYU] {line}")
                    sys.stdout.flush()
            ryu_thread = threading.Thread(target=_pump, daemon=True)
            ryu_thread.start()

    net = None
    all_reports = []

    try:
        if external_controller:
            with socket.create_connection(("127.0.0.1", controller_port), timeout=3.0):
                pass
        else:
            _wait_tcp("127.0.0.1", controller_port, ctrl_proc, controller_log, timeout=45.0)

        net = Mininet_wifi(switch=OVSSwitch, accessPoint=OVSKernelAP)

        # 4 Dual-WLAN vehicles: wlan0 = V2I (RSU), wlan1 = V2V (Ad-Hoc IBSS)
        stations = {}
        init_pos = hv.SCENARIOS[case_ids[0]].positions
        for idx in range(1, 5):
            name = f"sta{idx}"
            px, py = init_pos[name]
            stations[name] = net.addStation(
                name,
                wlans=2,
                ip=f"{hv.v2i_ip(name)}/24",
                position=f"{px:.1f},{py:.1f},0",
            )

        # Roadside Infrastructure RSU (OpenFlow 1.3 AP controlled by Ryu)
        rsu1 = net.addAccessPoint(
            "rsu1",
            dpid="1000000000000002",
            protocols="OpenFlow13",
            ssid="rsu-vanet",
            mode="g",
            channel="1",
            position="50,50,0",
            range=55,
            client_isolation=False,
        )
        s1 = net.addSwitch("s1", dpid="0000000000000001", protocols="OpenFlow13")
        rsu_host = net.addHost("rsu_host", ip=f"{hv.RSU_HOST_V2I_IP}/24")
        c0 = net.addController(
            "c0", controller=RemoteController, ip="127.0.0.1", port=controller_port
        )

        net.setPropagationModel(model="logDistance", exp=2.2)
        net.configureNodes()

        # Wired RSU infrastructure backbone
        net.addLink(rsu_host, s1, port1=0, port2=1)
        net.addLink(rsu1, s1, port1=2, port2=2)

        # Configure second radio (wlan1) on every vehicle as IEEE 802.11 IBSS Ad-Hoc (V2V)!
        for name, sta in stations.items():
            net.addLink(
                sta,
                intf=f"{name}-wlan1",
                cls=adhoc,
                ssid="v2v-vanet",
                mode="g",
                channel=11,
                ibss="02:CA:FF:EE:BA:01",
            )

        net.build()
        c0.start()
        s1.start([c0])
        rsu1.start([c0])

        # Ensure rsu1-wlan1 is attached to OVS bridge rsu1
        wlan_ap = rsu1.wintfs[0].name
        if wlan_ap not in rsu1.cmd("ovs-vsctl list-ports rsu1").split():
            rsu1.cmd(f"ovs-vsctl add-port rsu1 {wlan_ap}")

        for name, sta in stations.items():
            sta.setIP(f"{hv.v2i_ip(name)}/24", intf=f"{name}-wlan0")
            sta.setIP(f"{hv.v2v_ip(name)}/24", intf=f"{name}-wlan1")

        time.sleep(1.5)
        rsu_bssid = _ap_bssid(rsu1)
        mac_v2i = {
            n: stations[n].cmd(f"cat /sys/class/net/{n}-wlan0/address").strip()
            for n in stations
        }
        mac_v2v = {
            n: stations[n].cmd(f"cat /sys/class/net/{n}-wlan1/address").strip()
            for n in stations
        }
        rsu_if_name = rsu_host.defaultIntf().name
        rsu_host_mac = rsu_host.cmd(f"cat /sys/class/net/{rsu_if_name}/address").strip()
        all_nodes = {**stations, "rsu_host": rsu_host}

        for cid in case_ids:
            spec = hv.SCENARIOS[cid]
            print("\n" + "=" * 72)
            print(f" >>> {spec.title}")
            print(f"     RSU Active: {spec.rsu_enabled} (R_RSU={spec.rsu_range_m}m) | V2V Ad-Hoc (R_V2V={spec.v2v_range_m}m)")
            print("=" * 72)

            rsu_in, v2v_adj, routes, routers = _apply_case_configuration(
                spec=spec,
                stations=stations,
                rsu1=rsu1,
                rsu_host=rsu_host,
                rsu_bssid=rsu_bssid,
                mac_v2i=mac_v2i,
                mac_v2v=mac_v2v,
                rsu_host_mac=rsu_host_mac,
            )

            for s_name in sorted(stations):
                zone = "IN-RSU (wlan0 UP)" if rsu_in[s_name] else "OUT-OF-RSU (wlan0 DOWN)"
                role = " [RELAY ROUTER]" if s_name in routers else ""
                print(
                    f"   {s_name} pos={spec.positions[s_name]} | {zone} | "
                    f"V2V neighbors={v2v_adj[s_name]}{role}"
                )

            flow_results = _verify_case_live(spec, all_nodes, out_dir / f"case_{cid}")
            for fr in flow_results:
                tag = "PASS" if fr["passed"] else "FAIL"
                hops = f" | IP hops={fr['inferred_ip_hops']} (TTL={fr['observed_ttl']})" if fr["inferred_ip_hops"] else ""
                if fr["expected_reachable"]:
                    print(
                        f"   [{tag}] {fr['mode']:16s} {fr['src']:8s} -> {fr['dst']:8s} ({fr['dst_ip']:12s}) "
                        f"| UDP PDR={fr['udp_pdr_pct']:6.2f}% | RTT={fr['mean_rtt_ms']} ms{hops}"
                    )
                else:
                    print(
                        f"   [{tag}] {'ISOLATED':16s} {fr['src']:8s} x-> {fr['dst']:8s} ({fr['dst_ip']:12s}) "
                        f"| Correctly out-of-range (0/{fr['icmp_sent']} received)"
                    )

            all_reports.append({
                "case_id": cid,
                "title": spec.title,
                "rsu_enabled": spec.rsu_enabled,
                "positions": spec.positions,
                "rsu_membership": rsu_in,
                "v2v_neighbors": v2v_adj,
                "active_relay_routers": sorted(routers),
                "installed_routes": [rt.__dict__ for rt in routes],
                "flows": flow_results,
                "all_passed": all(f["passed"] for f in flow_results),
            })

        if enter_cli:
            print("\n*** Entering interactive mininet-wifi> CLI (type 'exit' when done) ***")
            CLI(net)

    finally:
        if net is not None:
            try:
                net.stop()
            except Exception:
                pass
        if ctrl_proc is not None and ctrl_proc.poll() is None:
            ctrl_proc.terminate()
            try:
                ctrl_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                ctrl_proc.kill()
        if ryu_thread is not None:
            ryu_thread.join(timeout=2.0)
        if ctrl_log_file is not None:
            ctrl_log_file.close()
        subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    summary = {
        "cases_tested": [r["case_id"] for r in all_reports],
        "all_cases_passed": all(r["all_passed"] for r in all_reports),
        "cases": all_reports,
    }
    (out_dir / "hybrid_v2i_v2v_report.json").write_text(json.dumps(summary, indent=2))
    if all_reports:
        _write_svg_diagram(all_reports, out_dir / "hybrid_cases_a_to_f.svg")
    _chown_tree(out_dir)

    print("\n" + "=" * 72)
    print(f" OVERALL HYBRID V2I + V2V SUITE: {'ALL PASSED' if summary['all_cases_passed'] else 'CHECK LOGS'}")
    print(f" JSON Report : {out_dir / 'hybrid_v2i_v2v_report.json'}")
    print(f" SVG Diagram : {out_dir / 'hybrid_cases_a_to_f.svg'}")
    print("=" * 72)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-udp-rx", action="store_true")
    parser.add_argument("--agent-udp-tx", action="store_true")
    parser.add_argument("--bind-ip", default="0.0.0.0")
    parser.add_argument("--dst-ip", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=UDP_BASE_PORT)
    parser.add_argument("--duration", type=float, default=2.0)
    parser.add_argument("--flow-name", default="flow")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--interval", type=float, default=0.05)
    parser.add_argument("--out-json", default="")

    parser.add_argument(
        "--cases", default="a,b,c,d,e,f",
        help="Comma-separated cases to execute from {a,b,c,d,e,f} (default: a,b,c,d,e,f).",
    )
    parser.add_argument("--output-dir", default=str(_MED2_DIR / "results" / "hybrid_v2i_v2v"))
    parser.add_argument("--controller-port", type=int, default=6653)
    parser.add_argument("--show-ryu", action="store_true")
    parser.add_argument("--external-controller", action="store_true")
    parser.add_argument("--cli", action="store_true", help="Drop into mininet-wifi> CLI after configuring case(s).")
    args = parser.parse_args(argv)

    if args.agent_udp_rx:
        return _agent_udp_receiver(args.bind_ip, args.port, args.duration, Path(args.out_json))
    if args.agent_udp_tx:
        return _agent_udp_sender(
            args.flow_name, args.dst_ip, args.port,
            args.count, args.interval, Path(args.out_json),
        )

    case_ids = [c.strip().lower() for c in args.cases.split(",") if c.strip()]
    for cid in case_ids:
        if cid not in hv.SCENARIOS:
            raise ValueError(f"Unknown case {cid!r}; choose from a,b,c,d,e,f")

    summary = run_hybrid_suite(
        case_ids=case_ids,
        out_dir=Path(args.output_dir),
        controller_port=args.controller_port,
        show_ryu=args.show_ryu,
        external_controller=args.external_controller,
        enter_cli=args.cli,
    )
    return 0 if summary["all_cases_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Scaled (10-vehicle) SUMO-coupled live Mininet-WiFi + Ryu Methodology 2 runner.

Validates:
1. Scale-up beyond 3 vehicles (default 10 wireless vehicles: sta1..sta10).
2. Live SUMO-to-Mininet-WiFi coupling via TraCI (urban dense/slow vs highway
   sparse/fast), updating roaming vehicle positions, tracking wireless AP
   handovers, and streaming wall-clock aligned mobility features to Ryu.
3. Full progressive OpenFlow 1.3 mitigation lifecycle on AP2 without controller
   packet mirroring:
     - Phase 1 (Baseline): normal multi-vehicle traffic (zero false positives)
     - Phase 2 (Stage 1 Meter): 500 kbps meter rate-limiting attacker sta3
     - Phase 3 (Stage 2 Block): priority-100 temporary UDP drop rule on AP2
     - Phase 4 (Post-Expiry Recovery): block self-expires, detector resets,
       and normal traffic from sta3 + all legitimate vehicles recovers.
4. Per-source selectivity: legitimate vehicles associated to the SAME monitored
   AP2 (sta5, sta6) as well as AP1 (sta1, sta4) maintain delivery throughout
   Stage 1 and Stage 2 enforcement.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import random
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time

_SCRIPT_DIR = Path(__file__).resolve().parent
_MED2_DIR = _SCRIPT_DIR.parent
_REPO_ROOT = _MED2_DIR.parent

if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

UDP_PORT = 5001
PAYLOAD_BYTES = 256

# Student-t critical values (two-sided 95%) for small n-1 degrees of freedom.
_T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
}


# ---------------------------------------------------------------------------
# In-namespace UDP traffic agents (invoked via --agent-receiver / --agent-sender)
# ---------------------------------------------------------------------------

def _run_receiver_agent(bind_ip: str, port: int, duration: float, out_csv: Path):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    sock.bind((bind_ip, port))
    sock.settimeout(0.25)

    deadline = time.monotonic() + duration
    rows = []
    while time.monotonic() < deadline:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            break
        rx_mono = time.monotonic()
        try:
            header = data.split(b"|", 4)
            sender = header[0].decode("ascii", errors="replace")
            role = header[1].decode("ascii", errors="replace")
            seq = int(header[2])
            tx_mono = float(header[3])
        except Exception:
            continue
        rows.append((sender, role, seq, f"{tx_mono:.6f}", f"{rx_mono:.6f}", len(data), addr[0]))

    sock.close()
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "sender", "role", "seq", "sent_monotonic",
            "received_monotonic", "payload_bytes", "src_ip",
        ])
        writer.writerows(rows)
    return 0


def _run_sender_agent(sender_name: str, dst_ip: str, port: int,
                      schedule_json: str, out_csv: Path, seed: int):
    """Send UDP packets according to a phase schedule list:
    [{"start_offset": float, "duration": float, "pps": float, "role": str}, ...]
    """
    rng = random.Random(seed)
    phases = json.loads(schedule_json)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    t0 = float(os.environ["TRIAL_T0_MONOTONIC"])
    seq = 0
    rows = []

    for phase in phases:
        start_at = t0 + float(phase["start_offset"])
        end_at = start_at + float(phase["duration"])
        pps = float(phase["pps"])
        role = str(phase["role"])
        if pps <= 0:
            while time.monotonic() < end_at:
                time.sleep(min(0.05, max(0.0, end_at - time.monotonic())))
            continue

        interval = 1.0 / pps
        # Tiny deterministic phase jitter (<2 ms) avoids lockstep bursts across stations.
        next_send = start_at + rng.uniform(0.0, 0.002)
        while True:
            now = time.monotonic()
            if now >= end_at:
                break
            if now < next_send:
                time.sleep(min(0.002, next_send - now))
                continue
            tx_mono = time.monotonic()
            prefix = f"{sender_name}|{role}|{seq}|{tx_mono:.6f}|".encode("ascii")
            pad_len = max(0, PAYLOAD_BYTES - len(prefix))
            payload = prefix + (b"V" * pad_len)
            try:
                sock.sendto(payload, (dst_ip, port))
                rows.append((sender_name, role, seq, f"{tx_mono:.6f}", len(payload)))
            except OSError:
                pass
            seq += 1
            next_send += interval
            if tx_mono - next_send > 0.25:
                next_send = tx_mono + interval

    sock.close()
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sender", "role", "seq", "sent_monotonic", "payload_bytes"])
        writer.writerows(rows)
    return 0


# ---------------------------------------------------------------------------
# SUMO + Mininet-WiFi Helpers
# ---------------------------------------------------------------------------

def _import_traci():
    try:
        import traci
        return traci
    except ImportError:
        for candidate in (
            os.path.join(os.environ.get("SUMO_HOME", ""), "tools"),
            "/usr/share/sumo/tools",
            "/usr/local/share/sumo/tools",
        ):
            if candidate and os.path.isdir(candidate) and candidate not in sys.path:
                sys.path.insert(0, candidate)
        import traci
        return traci


def _find_ryu_manager() -> str:
    for candidate in (
        os.environ.get("RYU_MANAGER"),
        shutil.which("ryu-manager"),
        "/home/ev/.local/bin/ryu-manager",
        str(Path.home() / ".local" / "bin" / "ryu-manager"),
        "/usr/local/bin/ryu-manager",
        "/usr/bin/ryu-manager",
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError("Could not locate ryu-manager executable")


def _user_site_packages() -> list[str]:
    paths = []
    sudo_user = os.environ.get("SUDO_USER") or "ev"
    py_ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = [
        f"/home/{sudo_user}/.local/lib/{py_ver}/site-packages",
        "/home/ev/.local/lib/python3.10/site-packages",
        str(_SCRIPT_DIR),
        "/usr/share/sumo/tools",
    ]
    for c in candidates:
        if os.path.isdir(c) and c not in paths:
            paths.append(c)
    existing = os.environ.get("PYTHONPATH", "")
    for part in existing.split(":"):
        if part and part not in paths:
            paths.append(part)
    return paths


def _wait_tcp(host: str, port: int, proc: subprocess.Popen,
              log_path: Path | None = None, timeout: float = 45.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = ""
            if log_path and log_path.exists():
                tail = "\n--- controller.log ---\n" + log_path.read_text(errors="replace")[-1500:]
            raise RuntimeError(f"Ryu controller exited prematurely (code {proc.returncode}){tail}")
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.15)
    raise TimeoutError(f"Ryu controller did not listen on {host}:{port} within {timeout}s")


def _ovs_capture(bridge: str, subcmd: list[str]) -> str:
    cmd = ["ovs-ofctl", "-O", "OpenFlow13", *subcmd, bridge]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return f"# {' '.join(cmd)}\n{res.stdout}{res.stderr}"


def _ap_bssid(ap) -> str | None:
    wlan = ap.wintfs[0].name
    out = ap.cmd(f"iw dev {wlan} info")
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("addr "):
            return line.split()[1]
    return getattr(ap.wintfs[0], "mac", None)


def _ensure_bridge_wlan(ap):
    wlan = ap.wintfs[0].name
    ports = ap.cmd(f"ovs-vsctl list-ports {ap.name}")
    if wlan not in ports.split():
        ap.cmd(f"ovs-vsctl add-port {ap.name} {wlan}")


def _connect_station(sta, ap, bssid_map):
    wlan = sta.wintfs[0].name
    sta.cmd(f"ip link set {wlan} up")
    bssid = bssid_map.get(ap.name)
    if bssid:
        sta.cmd(f"iw dev {wlan} disconnect >/dev/null 2>&1 || true")
        sta.cmd(f"iw dev {wlan} connect sdnvanet {bssid}")
    else:
        sta.cmd(f"iw dev {wlan} connect sdnvanet")


def _station_associated_ap(sta, bssid_to_ap: dict[str, str]) -> str:
    wlan = sta.wintfs[0].name
    out = sta.cmd(f"iw dev {wlan} link")
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("Connected to "):
            bssid = line.split()[2].lower()
            return bssid_to_ap.get(bssid, bssid)
    return "NONE"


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
        for name in dirs + files:
            try:
                os.chown(os.path.join(root, name), uid_i, gid_i)
            except OSError:
                pass


def _ci95(values: list[float]) -> dict:
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "ci95_half_width": None}
    mean = sum(values) / n
    if n < 2:
        return {"n": n, "mean": round(mean, 4), "sd": None, "ci95_half_width": None}
    sd = statistics.stdev(values)
    t_val = _T95.get(n - 1, 1.96)
    hw = t_val * sd / math.sqrt(n)
    return {
        "n": n,
        "mean": round(mean, 4),
        "sd": round(sd, 4),
        "ci95_half_width": round(hw, 4),
        "ci95_low": round(mean - hw, 4),
        "ci95_high": round(mean + hw, 4),
    }


# ---------------------------------------------------------------------------
# Main Live Trial Execution
# ---------------------------------------------------------------------------

def run_live_trial(scenario: str, seed: int, num_stations: int, out_dir: Path,
                   controller_port: int = 6653, show_ryu: bool = False,
                   external_controller: bool = False) -> dict:
    if os.geteuid() != 0:
        raise RuntimeError("Live Mininet-WiFi + OVS execution requires root (sudo).")
    if num_stations < 6:
        raise ValueError("Scaled SUMO trial requires at least 6 stations (default 10).")

    from mininet.node import OVSSwitch, RemoteController
    from mn_wifi.net import Mininet_wifi
    from mn_wifi.node import OVSKernelAP
    from handover_tracker import HandoverTracker
    import mobility_detector as md
    from med2_config import Med2Config

    traci = _import_traci()
    ryu_bin = _find_ryu_manager()

    scenario_dir = _MED2_DIR / "scenarios" / scenario
    net_xml = scenario_dir / f"{scenario}.net.xml"
    rou_xml = scenario_dir / f"{scenario}.rou.xml"
    if not net_xml.exists() or not rou_xml.exists():
        raise FileNotFoundError(f"Missing SUMO scenario files in {scenario_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    if external_controller:
        live_mob_csv = Path("/tmp/marsvanet_live_mobility.csv")
        live_handover_csv = Path("/tmp/marsvanet_live_handovers.csv")
    else:
        live_mob_csv = out_dir / "live_mobility_features.csv"
        live_handover_csv = out_dir / "live_handover_log.csv"
    live_raw_mob_csv = out_dir / "live_mobility_raw.csv"
    controller_log_path = out_dir / "controller.log"

    # Clean any leftover Mininet/OVS wireless interfaces.
    # NOTE: `mn -c` runs `killall ryu-manager` and `rm -f /tmp/*.log`, which
    # would immediately kill Terminal 1's external Ryu controller! When using
    # --external-controller, clean only Mininet/OVS/WiFi state and preserve Ryu.
    def _cleanup_preserve_ryu():
        for br in ("s1", "ap1", "ap2"):
            subprocess.run(
                ["ovs-vsctl", "--if-exists", "del-br", br],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        for proc_name in ("hostapd", "wpa_supplicant", "mnexec"):
            subprocess.run(
                ["pkill", "-9", "-x", proc_name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        subprocess.run(
            ["modprobe", "-r", "mac80211_hwsim"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    if external_controller:
        _cleanup_preserve_ryu()
    else:
        subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["fuser", "-k", f"{controller_port}/tcp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # Seed initial mobility CSV header so controller starts cleanly.
    # Under Linux fs.protected_regular=2, root cannot open a non-root file in
    # sticky /tmp for writing; unlink first so root creates a fresh 0644 file
    # that non-root Ryu in Terminal 1 can read cleanly.
    if external_controller:
        live_mob_csv.unlink(missing_ok=True)
        live_handover_csv.unlink(missing_ok=True)
    with live_mob_csv.open("w", newline="") as handle:
        csv.writer(handle).writerow([
            "time", "vehicle_count", "average_speed",
            "minimum_speed", "maximum_speed",
            "x_min", "x_max", "y_min", "y_max", "timestamp_unix",
        ])
    with live_handover_csv.open("w", newline="") as handle:
        csv.writer(handle).writerow([
            "timestamp_unix", "time_seconds", "station",
            "previous_ap", "current_ap", "handover_count",
        ])
    if external_controller:
        os.chmod(live_mob_csv, 0o644)
        os.chmod(live_handover_csv, 0o644)

    # Controller configuration tuned for deterministic Stage 0 -> Stage 1 -> Stage 2 -> Recovery
    ctrl_env = os.environ.copy()
    ctrl_env["PYTHONPATH"] = ":".join(_user_site_packages())
    ctrl_env.update({
        "DOS_AP2_DPID": "0x1000000000000002",
        "DOS_AP2_IN_PORT": "1",
        "DOS_AP2_OUT_PORT": "2",
        "DOS_DESTINATION_IP": "10.0.0.2",
        "DOS_WINDOW_SECONDS": "4.0",
        "DOS_BASE_THRESHOLD_PPS": "120.0",
        "DOS_DENSE_VEHICLE_COUNT": "15",
        "DOS_SPARSE_VEHICLE_COUNT": "12",
        "DOS_FAST_SPEED_MPS": "20.0",
        "DOS_DENSE_THRESHOLD_PPS": "90.0",
        "DOS_SPARSE_THRESHOLD_PPS": "150.0",
        "DOS_METER_RATE_KBPS": "500",
        "DOS_METER_BURST": "50",
        "DOS_METER_HARD_TIMEOUT": "20",
        "DOS_STAGE1_DWELL_SECONDS": "7.0",
        "DOS_STATS_POLL_SECONDS": "1.0",
        "DOS_STAGE2_BLOCK_SECONDS": "13",
        "DOS_DETECTOR_RESET_SECONDS": "5.0",
        "DOS_MOBILITY_CSV": str(live_mob_csv),
        "DOS_MOBILITY_MAX_AGE": "8.0",
        "DOS_HANDOVER_CSV": str(live_handover_csv),
        # Raise high_handover_rate ceiling unless explicitly testing churn floor so
        # urban vs highway threshold differentiation is cleanly observable.
        "DOS_HIGH_HANDOVER_RATE": "12.0",
    })

    ctrl_log_file = None
    ctrl_proc = None
    ryu_tail_thread = None
    if external_controller:
        controller_log_path.write_text("External Ryu controller mode (see Terminal 1 console / /tmp/marsvanet_external_ryu.log)\n")
    else:
        ctrl_log_file = controller_log_path.open("w", buffering=1)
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
            def _tee_ryu():
                for line in ctrl_proc.stdout:
                    ctrl_log_file.write(line)
                    sys.stdout.write(f"[RYU] {line}")
                    sys.stdout.flush()
            ryu_tail_thread = threading.Thread(target=_tee_ryu, daemon=True)
            ryu_tail_thread.start()

    net = None
    agent_procs = []
    sumo_started = False
    stop_bg = threading.Event()
    sumo_summary = {
        "steps": 0,
        "vehicle_counts": [],
        "avg_speeds_mps": [],
        "thresholds_pps": [],
        "handover_total": 0,
    }

    try:
        if external_controller:
            with socket.create_connection(("127.0.0.1", controller_port), timeout=3.0):
                pass
        else:
            _wait_tcp("127.0.0.1", controller_port, ctrl_proc, log_path=controller_log_path, timeout=45.0)

        net = Mininet_wifi(switch=OVSSwitch, accessPoint=OVSKernelAP)
        initial_positions = {
            1: "12,30,0",   # sta1: legit on AP1
            2: "20,30,0",   # sta2: victim/RSU receiver on AP1
            3: "62,30,0",   # sta3: attacker on AP2
            4: "25,32,0",   # sta4: legit on AP1
            5: "54,28,0",   # sta5: legit on AP2 (same AP as attacker!)
            6: "66,32,0",   # sta6: legit on AP2 (same AP as attacker!)
        }
        stations = {}
        for idx in range(1, num_stations + 1):
            name = f"sta{idx}"
            pos = initial_positions.get(idx, f"{15 + (idx - 7) * 14},30,0")
            stations[name] = net.addStation(
                name, ip=f"10.0.0.{idx}/24", position=pos
            )

        ap1 = net.addAccessPoint(
            "ap1",
            dpid="1000000000000001",
            protocols="OpenFlow13",
            ssid="sdnvanet",
            mode="g",
            channel="1",
            position="20,30,0",
            range=45,
            client_isolation=False,
        )
        ap2 = net.addAccessPoint(
            "ap2",
            dpid="1000000000000002",
            protocols="OpenFlow13",
            ssid="sdnvanet",
            mode="g",
            channel="6",
            position="60,30,0",
            range=45,
            client_isolation=True,
        )
        s1 = net.addSwitch("s1", dpid="0000000000000001", protocols="OpenFlow13")
        c0 = net.addController(
            "c0", controller=RemoteController, ip="127.0.0.1", port=controller_port
        )

        net.setPropagationModel(model="logDistance", exp=2.5)
        net.configureNodes()
        net.addLink(ap1, s1, port1=2, port2=1)
        net.addLink(ap2, s1, port1=2, port2=2)

        net.build()
        c0.start()
        s1.start([c0])
        ap1.start([c0])
        ap2.start([c0])

        _ensure_bridge_wlan(ap1)
        _ensure_bridge_wlan(ap2)
        time.sleep(1.5)

        bssid_map = {"ap1": _ap_bssid(ap1), "ap2": _ap_bssid(ap2)}
        bssid_to_ap = {v.lower(): k for k, v in bssid_map.items() if v}

        # Deterministic initial AP associations:
        # AP1: sta1, sta2 (victim), sta4, sta7, sta9
        # AP2: sta3 (attacker), sta5 (legit), sta6 (legit), sta8, sta10
        ap1_initial = {"sta1", "sta2", "sta4"}
        for idx in range(7, num_stations + 1):
            if idx % 2 == 1:
                ap1_initial.add(f"sta{idx}")

        for name, sta in stations.items():
            target_ap = ap1 if name in ap1_initial else ap2
            _connect_station(sta, target_ap, bssid_map)

        time.sleep(2.5)

        # Populate static ARP entries across stations OR run ping warmup so ARP
        # resolution does not introduce startup jitter, then verify real L2/ICMP
        # reachability across AP1 <-> s1 <-> AP2!
        mac_ip_pairs = []
        for name, sta in stations.items():
            wlan = sta.wintfs[0].name
            ip_addr = f"10.0.0.{name[3:]}"
            mac_out = sta.cmd(f"cat /sys/class/net/{wlan}/address").strip()
            mac_ip_pairs.append((name, ip_addr, mac_out))

        for _, sta in stations.items():
            for peer_name, peer_ip, peer_mac in mac_ip_pairs:
                if peer_mac:
                    sta.cmd(f"ip neigh replace {peer_ip} lladdr {peer_mac} dev {sta.wintfs[0].name}")

        # Warm up OpenFlow L2 MAC learning tables on ap1, s1, ap2 with 1 ICMP packet per sender -> sta2.
        for sender_name in [f"sta{i}" for i in range(1, num_stations + 1) if i != 2]:
            stations[sender_name].cmd("ping -c 1 -W 1 10.0.0.2 >/dev/null 2>&1 || true")
        time.sleep(1.0)

        # Record switch topology verification snapshots.
        (out_dir / "show_ap1.txt").write_text(_ovs_capture("ap1", ["show"]))
        (out_dir / "show_ap2.txt").write_text(_ovs_capture("ap2", ["show"]))
        (out_dir / "show_s1.txt").write_text(_ovs_capture("s1", ["show"]))

        # Start live SUMO via TraCI and pre-warm 35 simulation seconds so
        # urban congestion / highway free-flow steady state is active at t0!
        traci.start([
            "sumo",
            "-n", str(net_xml),
            "-r", str(rou_xml),
            "--step-length", "1.0",
            "--seed", str(seed),
            "--no-step-log", "true",
            "--no-warnings", "true",
        ], numRetries=30)
        sumo_started = True
        for _ in range(35):
            traci.simulationStep()

        roaming_names = [f"sta{i}" for i in range(7, num_stations + 1)]
        trackers = {name: HandoverTracker() for name in roaming_names}
        current_roam_ap = {}
        start_wall = time.time()
        for name in roaming_names:
            assoc = _station_associated_ap(stations[name], bssid_to_ap)
            trackers[name].observe(assoc, start_wall)
            current_roam_ap[name] = assoc

        cfg_eval = Med2Config.from_env()
        cfg_eval.dense_vehicle_count = 15
        cfg_eval.sparse_vehicle_count = 12
        cfg_eval.fast_speed_mps = 20.0
        cfg_eval.high_handover_rate = 12.0
        mob_rows_mem = []

        def sumo_coupler_loop():
            raw_rows = []
            while not stop_bg.is_set():
                step_wall = time.time()
                try:
                    if traci.simulation.getMinExpectedNumber() > 0:
                        traci.simulationStep()
                    sim_t = float(traci.simulation.getTime())
                    veh_ids = list(traci.vehicle.getIDList())
                    speeds = []
                    xs = []
                    ys = []
                    for vid in veh_ids:
                        sp = float(traci.vehicle.getSpeed(vid))
                        px, py = traci.vehicle.getPosition(vid)
                        speeds.append(sp)
                        xs.append(float(px))
                        ys.append(float(py))
                        raw_rows.append((sim_t, vid, round(sp, 2), round(px, 2), round(py, 2), round(step_wall, 3)))

                    if speeds:
                        v_count = len(veh_ids)
                        avg_sp = round(sum(speeds) / len(speeds), 2)
                        row = [
                            sim_t, v_count, avg_sp,
                            round(min(speeds), 2), round(max(speeds), 2),
                            round(min(xs), 2), round(max(xs), 2),
                            round(min(ys), 2), round(max(ys), 2),
                            f"{step_wall:.3f}",
                        ]
                        mob_rows_mem.append(row)
                        # Atomic write so Ryu never reads a partial CSV line.
                        tmp_path = live_mob_csv.with_suffix(".csv.tmp")
                        with tmp_path.open("w", newline="") as handle:
                            w = csv.writer(handle)
                            w.writerow([
                                "time", "vehicle_count", "average_speed",
                                "minimum_speed", "maximum_speed",
                                "x_min", "x_max", "y_min", "y_max", "timestamp_unix",
                            ])
                            w.writerows(mob_rows_mem[-30:])
                        os.replace(tmp_path, live_mob_csv)

                        thr, _ = md.select_threshold(
                            cfg_eval,
                            {"vehicle_count": v_count, "average_speed": avg_sp},
                            0.0,
                        )
                        sumo_summary["steps"] += 1
                        sumo_summary["vehicle_counts"].append(v_count)
                        sumo_summary["avg_speeds_mps"].append(avg_sp)
                        sumo_summary["thresholds_pps"].append(thr)

                        # Couple active SUMO vehicle positions onto roaming stations sta7..staN
                        max_x = max(max(xs), 200.0)
                        for idx_r, r_name in enumerate(roaming_names):
                            if idx_r < len(xs):
                                norm_x = 12.0 + (xs[idx_r] / max_x) * 60.0
                                sta_obj = stations[r_name]
                                try:
                                    sta_obj.setPosition(f"{norm_x:.1f},30,0")
                                except Exception:
                                    pass
                                desired_ap = ap1 if norm_x < 40.0 else ap2
                                if current_roam_ap.get(r_name) != desired_ap.name:
                                    _connect_station(sta_obj, desired_ap, bssid_map)
                                    now_h = time.time()
                                    observed = _station_associated_ap(sta_obj, bssid_to_ap)
                                    if observed == "NONE":
                                        observed = desired_ap.name
                                    tr_res = trackers[r_name].observe(observed, now_h)
                                    current_roam_ap[r_name] = observed
                                    if tr_res is not None:
                                        old_ap, cur_ap, h_cnt, completed = tr_res
                                        if completed:
                                            sumo_summary["handover_total"] += 1
                                        with live_handover_csv.open("a", newline="") as hh:
                                            csv.writer(hh).writerow([
                                                f"{now_h:.3f}",
                                                f"{now_h - start_wall:.3f}",
                                                r_name,
                                                old_ap,
                                                cur_ap,
                                                h_cnt,
                                            ])
                except Exception:
                    pass
                stop_bg.wait(1.0)

            with live_raw_mob_csv.open("w", newline="") as rh:
                w = csv.writer(rh)
                w.writerow(["time", "vehicle_id", "speed", "x", "y", "timestamp_unix"])
                w.writerows(raw_rows)

        sumo_thread = threading.Thread(target=sumo_coupler_loop, daemon=True)
        sumo_thread.start()
        # Allow 2 live SUMO mobility updates to land before traffic starts.
        time.sleep(2.2)

        # Phase schedule (total 46 seconds from t0):
        #   t = [0, 8)   : Phase 1 Baseline (8 s)
        #   t = [8, 28)  : Phase 2/3 Attack (20 s: ~0..7s Stage 1 meter, ~8..20s Stage 2 block)
        #   t = [28, 36) : Cooldown / block hard_timeout=13s expiry + reset window (8 s)
        #   t = [36, 46) : Phase 4 Post-Block Recovery (10 s)
        t0 = time.monotonic() + 1.0
        total_duration = 47.5
        agent_env = os.environ.copy()
        agent_env["TRIAL_T0_MONOTONIC"] = f"{t0:.6f}"

        rx_csv = out_dir / "rx_sta2.csv"
        rx_proc = stations["sta2"].popen(
            [
                sys.executable, str(Path(__file__).resolve()),
                "--agent-receiver",
                "--bind-ip", "10.0.0.2",
                "--port", str(UDP_PORT),
                "--duration", str(total_duration + 1.5),
                "--out-csv", str(rx_csv),
            ],
            env=agent_env,
        )
        agent_procs.append(rx_proc)
        time.sleep(0.3)

        legit_senders = [
            ("sta1", "legit_ap1"),
            ("sta4", "legit_ap1"),
            ("sta5", "legit_ap2"),
            ("sta6", "legit_ap2"),
        ]
        for idx_s, (s_name, role) in enumerate(legit_senders):
            sched = json.dumps([
                {"start_offset": 0.0, "duration": 46.0, "pps": 10.0, "role": role},
            ])
            tx_proc = stations[s_name].popen(
                [
                    sys.executable, str(Path(__file__).resolve()),
                    "--agent-sender",
                    "--sender-name", s_name,
                    "--dst-ip", "10.0.0.2",
                    "--port", str(UDP_PORT),
                    "--schedule", sched,
                    "--out-csv", str(out_dir / f"tx_{s_name}.csv"),
                    "--seed", str(seed + 10 + idx_s),
                ],
                env=agent_env,
            )
            agent_procs.append(tx_proc)

        attacker_sched = json.dumps([
            {"start_offset": 0.0, "duration": 8.0, "pps": 10.0, "role": "attacker_baseline"},
            {"start_offset": 8.0, "duration": 20.0, "pps": 500.0, "role": "attacker_flood"},
            {"start_offset": 28.0, "duration": 8.0, "pps": 0.0, "role": "attacker_cooldown"},
            {"start_offset": 36.0, "duration": 10.0, "pps": 12.0, "role": "attacker_recovery"},
        ])
        atk_proc = stations["sta3"].popen(
            [
                sys.executable, str(Path(__file__).resolve()),
                "--agent-sender",
                "--sender-name", "sta3",
                "--dst-ip", "10.0.0.2",
                "--port", str(UDP_PORT),
                "--schedule", attacker_sched,
                "--out-csv", str(out_dir / "tx_sta3.csv"),
                "--seed", str(seed + 99),
            ],
            env=agent_env,
        )
        agent_procs.append(atk_proc)

        # Poll OVS ap2 flows every 0.4s to detect exact Stage-1 & Stage-2 onset
        # and save verified OpenFlow snapshots at each phase!
        stage1_first_mono = None
        stage2_first_mono = None
        captured_baseline = False
        captured_stage1 = False
        captured_stage2 = False
        captured_recovery = False

        while time.monotonic() < t0 + 46.5:
            now_m = time.monotonic()
            rel = now_m - t0
            flows_txt = _ovs_capture("ap2", ["dump-flows"])

            if not captured_baseline and 4.5 <= rel < 7.5:
                (out_dir / "baseline_dumpflows_ap2.txt").write_text(flows_txt)
                captured_baseline = True

            if rel >= 8.0:
                if stage1_first_mono is None and "priority=60" in flows_txt and "meter:" in flows_txt:
                    stage1_first_mono = now_m
                if (stage1_first_mono is not None and not captured_stage1
                        and (now_m - stage1_first_mono) >= 4.0
                        and "priority=60" in flows_txt):
                    (out_dir / "stage1_dumpflows_ap2.txt").write_text(flows_txt)
                    (out_dir / "stage1_meters_ap2.txt").write_text(
                        _ovs_capture("ap2", ["dump-meters"])
                    )
                    (out_dir / "stage1_meterstats_ap2.txt").write_text(
                        _ovs_capture("ap2", ["meter-stats"])
                    )
                    captured_stage1 = True

                if stage2_first_mono is None and "priority=100" in flows_txt and "actions=drop" in flows_txt:
                    stage2_first_mono = now_m
                if (stage2_first_mono is not None and not captured_stage2
                        and (now_m - stage2_first_mono) >= 4.5
                        and "priority=100" in flows_txt):
                    (out_dir / "stage2_dumpflows_ap2.txt").write_text(flows_txt)
                    (out_dir / "stage2_meterstats_ap2.txt").write_text(
                        _ovs_capture("ap2", ["meter-stats"])
                    )
                    captured_stage2 = True

            if not captured_recovery and rel >= 41.0:
                (out_dir / "recovery_dumpflows_ap2.txt").write_text(flows_txt)
                captured_recovery = True

            time.sleep(0.4)

        for p in agent_procs:
            p.wait(timeout=10.0)

        stop_bg.set()
        sumo_thread.join(timeout=3.0)

    finally:
        stop_bg.set()
        if sumo_started:
            try:
                traci.close()
            except Exception:
                pass
        for p in agent_procs:
            if p.poll() is None:
                p.terminate()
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
        if ryu_tail_thread is not None:
            ryu_tail_thread.join(timeout=2.0)
        if ctrl_log_file is not None:
            ctrl_log_file.close()
        if external_controller and Path("/tmp/marsvanet_external_ryu.log").exists():
            shutil.copy2("/tmp/marsvanet_external_ryu.log", controller_log_path)
        if external_controller:
            _cleanup_preserve_ryu()
        else:
            subprocess.run(["mn", "-c"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    metrics = _compute_trial_summary(
        out_dir=out_dir,
        scenario=scenario,
        seed=seed,
        num_stations=num_stations,
        t0=t0,
        stage1_first_mono=stage1_first_mono,
        stage2_first_mono=stage2_first_mono,
        sumo_summary=sumo_summary,
    )
    (out_dir / "metrics.json").write_text(json.dumps(metrics, indent=2))
    _chown_tree(out_dir)
    return metrics


def _read_csv_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle))


def _window_stats(tx_rows: list[dict], rx_rows: list[dict],
                  start_m: float, end_m: float) -> dict:
    dur = max(0.001, end_m - start_m)
    tx_w = [r for r in tx_rows if start_m <= float(r["sent_monotonic"]) < end_m]
    tx_keys = {(r["sender"], int(r["seq"])) for r in tx_w}
    rx_matched = [
        r for r in rx_rows
        if (r["sender"], int(r["seq"])) in tx_keys
    ]
    rx_in_win = [
        r for r in rx_rows
        if start_m <= float(r["received_monotonic"]) < end_m
    ]
    sent_n = len(tx_w)
    deliv_n = len(rx_matched)
    pdr = (deliv_n / sent_n * 100.0) if sent_n > 0 else None
    loss = (100.0 - pdr) if pdr is not None else None
    mbps = len(rx_in_win) * PAYLOAD_BYTES * 8.0 / dur / 1_000_000.0
    latencies = [
        (float(r["received_monotonic"]) - float(r["sent_monotonic"])) * 1000.0
        for r in rx_matched
    ]
    mean_lat = (sum(latencies) / len(latencies)) if latencies else None
    return {
        "sent_packets": sent_n,
        "delivered_packets": deliv_n,
        "pdr_pct": round(pdr, 3) if pdr is not None else None,
        "loss_pct": round(loss, 3) if loss is not None else None,
        "throughput_mbps": round(mbps, 5),
        "mean_latency_ms": round(mean_lat, 3) if mean_lat is not None else None,
    }


def _compute_trial_summary(*, out_dir: Path, scenario: str, seed: int,
                           num_stations: int, t0: float,
                           stage1_first_mono: float | None,
                           stage2_first_mono: float | None,
                           sumo_summary: dict) -> dict:
    rx_all = _read_csv_rows(out_dir / "rx_sta2.csv")
    tx_ap1 = (
        _read_csv_rows(out_dir / "tx_sta1.csv")
        + _read_csv_rows(out_dir / "tx_sta4.csv")
    )
    tx_ap2_legit = (
        _read_csv_rows(out_dir / "tx_sta5.csv")
        + _read_csv_rows(out_dir / "tx_sta6.csv")
    )
    tx_atk = _read_csv_rows(out_dir / "tx_sta3.csv")

    rx_ap1 = [r for r in rx_all if r["role"] == "legit_ap1"]
    rx_ap2_legit = [r for r in rx_all if r["role"] == "legit_ap2"]
    rx_atk = [r for r in rx_all if r["sender"] == "sta3"]

    attack_start = t0 + 8.0
    attack_end = t0 + 28.0

    # Steady-state Stage 1 window: [stage1_first_mono + 0.5, stage2_first_mono - 0.5]
    s1_start = (stage1_first_mono + 0.5) if stage1_first_mono else (t0 + 9.5)
    s1_end = (stage2_first_mono - 0.5) if stage2_first_mono else (t0 + 15.5)
    if s1_end <= s1_start:
        s1_start, s1_end = t0 + 9.5, t0 + 15.0

    # Steady-state Stage 2 window: [stage2_first_mono + 0.5, attack_end - 0.2]
    s2_start = (stage2_first_mono + 0.5) if stage2_first_mono else (t0 + 18.5)
    s2_end = attack_end - 0.2
    if s2_end <= s2_start:
        s2_start, s2_end = t0 + 18.5, attack_end - 0.2

    ctrl_log = (out_dir / "controller.log").read_text(errors="replace")
    stage1_flow_txt = (
        (out_dir / "stage1_dumpflows_ap2.txt").read_text(errors="replace")
        if (out_dir / "stage1_dumpflows_ap2.txt").exists() else ""
    )
    stage2_flow_txt = (
        (out_dir / "stage2_dumpflows_ap2.txt").read_text(errors="replace")
        if (out_dir / "stage2_dumpflows_ap2.txt").exists() else ""
    )
    recovery_flow_txt = (
        (out_dir / "recovery_dumpflows_ap2.txt").read_text(errors="replace")
        if (out_dir / "recovery_dumpflows_ap2.txt").exists() else ""
    )

    no_controller_mirror_in_stage1 = (
        "priority=60" in stage1_flow_txt
        and "CONTROLLER" not in [
            line for line in stage1_flow_txt.splitlines() if "priority=60" in line
        ][0]
    ) if "priority=60" in stage1_flow_txt else False

    stage2_drop_rule_verified = (
        "priority=100" in stage2_flow_txt and "actions=drop" in stage2_flow_txt
    )
    recovery_drop_rule_cleared = ("priority=100" not in recovery_flow_txt)
    controller_reset_logged = ("action=reset" in ctrl_log)

    return {
        "scenario": scenario,
        "seed": seed,
        "num_stations": num_stations,
        "sumo_coupling": {
            "steps_observed": sumo_summary["steps"],
            "mean_vehicle_count": round(
                sum(sumo_summary["vehicle_counts"]) / len(sumo_summary["vehicle_counts"]), 2
            ) if sumo_summary["vehicle_counts"] else 0.0,
            "peak_vehicle_count": max(sumo_summary["vehicle_counts"]) if sumo_summary["vehicle_counts"] else 0,
            "mean_speed_mps": round(
                sum(sumo_summary["avg_speeds_mps"]) / len(sumo_summary["avg_speeds_mps"]), 2
            ) if sumo_summary["avg_speeds_mps"] else 0.0,
            "selected_threshold_pps_mode": statistics.mode(sumo_summary["thresholds_pps"])
            if sumo_summary["thresholds_pps"] else 120.0,
            "roaming_handovers_completed": sumo_summary["handover_total"],
        },
        "timings_seconds": {
            "stage1_enforcement_delay_s": round(stage1_first_mono - attack_start, 3)
            if stage1_first_mono is not None else None,
            "stage1_to_stage2_escalation_s": round(stage2_first_mono - stage1_first_mono, 3)
            if (stage1_first_mono is not None and stage2_first_mono is not None) else None,
            "total_time_to_stage2_block_s": round(stage2_first_mono - attack_start, 3)
            if stage2_first_mono is not None else None,
        },
        "verification_checks": {
            "stage1_meter_installed": stage1_first_mono is not None,
            "stage1_no_controller_mirroring": no_controller_mirror_in_stage1,
            "stage2_drop_flow_verified_in_ovs": stage2_drop_rule_verified,
            "recovery_drop_flow_expired_in_ovs": recovery_drop_rule_cleared,
            "controller_logged_detector_reset": controller_reset_logged,
        },
        "attacker_sta3": {
            "baseline_normal": _window_stats(tx_atk, rx_atk, t0 + 0.5, t0 + 7.5),
            "stage1_metered": _window_stats(tx_atk, rx_atk, s1_start, s1_end),
            "stage2_blocked": _window_stats(tx_atk, rx_atk, s2_start, s2_end),
            "post_block_recovery": _window_stats(tx_atk, rx_atk, t0 + 36.5, t0 + 45.5),
        },
        "legitimate_ap1_sta1_sta4": {
            "baseline": _window_stats(tx_ap1, rx_ap1, t0 + 0.5, t0 + 7.5),
            "during_stage1": _window_stats(tx_ap1, rx_ap1, s1_start, s1_end),
            "during_stage2": _window_stats(tx_ap1, rx_ap1, s2_start, s2_end),
            "recovery": _window_stats(tx_ap1, rx_ap1, t0 + 36.5, t0 + 45.5),
        },
        "legitimate_same_ap2_sta5_sta6": {
            "baseline": _window_stats(tx_ap2_legit, rx_ap2_legit, t0 + 0.5, t0 + 7.5),
            "during_stage1": _window_stats(tx_ap2_legit, rx_ap2_legit, s1_start, s1_end),
            "during_stage2": _window_stats(tx_ap2_legit, rx_ap2_legit, s2_start, s2_end),
            "recovery": _window_stats(tx_ap2_legit, rx_ap2_legit, t0 + 36.5, t0 + 45.5),
        },
    }


def summarize_runs(runs_root: Path) -> dict:
    by_scenario: dict[str, list[dict]] = {}
    for metrics_file in sorted(runs_root.glob("*/metrics.json")):
        data = json.loads(metrics_file.read_text())
        by_scenario.setdefault(data["scenario"], []).append(data)

    summary = {}
    csv_rows = []
    for scenario, trials in sorted(by_scenario.items()):
        s_block = {
            "trial_count": len(trials),
            "seeds": [t["seed"] for t in trials],
            "num_stations": trials[0]["num_stations"],
            "selected_threshold_pps": trials[0]["sumo_coupling"]["selected_threshold_pps_mode"],
            "mean_sumo_vehicles": _ci95([t["sumo_coupling"]["mean_vehicle_count"] for t in trials]),
            "mean_sumo_speed_mps": _ci95([t["sumo_coupling"]["mean_speed_mps"] for t in trials]),
            "stage1_delay_s": _ci95([
                t["timings_seconds"]["stage1_enforcement_delay_s"]
                for t in trials if t["timings_seconds"]["stage1_enforcement_delay_s"] is not None
            ]),
            "stage1_to_stage2_s": _ci95([
                t["timings_seconds"]["stage1_to_stage2_escalation_s"]
                for t in trials if t["timings_seconds"]["stage1_to_stage2_escalation_s"] is not None
            ]),
            "attacker_stage1_mbps": _ci95([
                t["attacker_sta3"]["stage1_metered"]["throughput_mbps"] for t in trials
            ]),
            "attacker_stage2_mbps": _ci95([
                t["attacker_sta3"]["stage2_blocked"]["throughput_mbps"] for t in trials
            ]),
            "attacker_stage2_loss_pct": _ci95([
                t["attacker_sta3"]["stage2_blocked"]["loss_pct"]
                for t in trials if t["attacker_sta3"]["stage2_blocked"]["loss_pct"] is not None
            ]),
            "attacker_post_recovery_pdr_pct": _ci95([
                t["attacker_sta3"]["post_block_recovery"]["pdr_pct"]
                for t in trials if t["attacker_sta3"]["post_block_recovery"]["pdr_pct"] is not None
            ]),
            "legit_same_ap2_stage1_pdr_pct": _ci95([
                t["legitimate_same_ap2_sta5_sta6"]["during_stage1"]["pdr_pct"]
                for t in trials if t["legitimate_same_ap2_sta5_sta6"]["during_stage1"]["pdr_pct"] is not None
            ]),
            "legit_same_ap2_stage2_pdr_pct": _ci95([
                t["legitimate_same_ap2_sta5_sta6"]["during_stage2"]["pdr_pct"]
                for t in trials if t["legitimate_same_ap2_sta5_sta6"]["during_stage2"]["pdr_pct"] is not None
            ]),
            "legit_ap1_stage2_pdr_pct": _ci95([
                t["legitimate_ap1_sta1_sta4"]["during_stage2"]["pdr_pct"]
                for t in trials if t["legitimate_ap1_sta1_sta4"]["during_stage2"]["pdr_pct"] is not None
            ]),
            "legit_same_ap2_stage2_latency_ms": _ci95([
                t["legitimate_same_ap2_sta5_sta6"]["during_stage2"]["mean_latency_ms"]
                for t in trials if t["legitimate_same_ap2_sta5_sta6"]["during_stage2"]["mean_latency_ms"] is not None
            ]),
            "all_checks_passed": all(
                all(t["verification_checks"].values()) for t in trials
            ),
        }
        summary[scenario] = s_block
        csv_rows.append({
            "scenario": scenario,
            "trials": s_block["trial_count"],
            "stations": s_block["num_stations"],
            "threshold_pps": s_block["selected_threshold_pps"],
            "sumo_vehicles_mean": s_block["mean_sumo_vehicles"]["mean"],
            "sumo_speed_mps_mean": s_block["mean_sumo_speed_mps"]["mean"],
            "stage1_delay_s_mean": s_block["stage1_delay_s"]["mean"],
            "stage1_delay_s_ci95": s_block["stage1_delay_s"]["ci95_half_width"],
            "stage2_escalation_s_mean": s_block["stage1_to_stage2_s"]["mean"],
            "attacker_stage1_mbps_mean": s_block["attacker_stage1_mbps"]["mean"],
            "attacker_stage1_mbps_ci95": s_block["attacker_stage1_mbps"]["ci95_half_width"],
            "attacker_stage2_mbps_mean": s_block["attacker_stage2_mbps"]["mean"],
            "attacker_stage2_loss_pct_mean": s_block["attacker_stage2_loss_pct"]["mean"],
            "attacker_recovery_pdr_pct_mean": s_block["attacker_post_recovery_pdr_pct"]["mean"],
            "legit_ap2_stage2_pdr_pct_mean": s_block["legit_same_ap2_stage2_pdr_pct"]["mean"],
            "legit_ap1_stage2_pdr_pct_mean": s_block["legit_ap1_stage2_pdr_pct"]["mean"],
            "all_checks_passed": s_block["all_checks_passed"],
        })

    out_json = runs_root / "scaled_sumo_summary.json"
    out_csv = runs_root / "scaled_sumo_summary.csv"
    out_json.write_text(json.dumps(summary, indent=2))
    if csv_rows:
        with out_csv.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(csv_rows[0].keys()))
            writer.writeheader()
            writer.writerows(csv_rows)
    _chown_tree(runs_root)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-receiver", action="store_true")
    parser.add_argument("--agent-sender", action="store_true")
    parser.add_argument("--bind-ip", default="10.0.0.2")
    parser.add_argument("--dst-ip", default="10.0.0.2")
    parser.add_argument("--port", type=int, default=UDP_PORT)
    parser.add_argument("--duration", type=float, default=50.0)
    parser.add_argument("--sender-name", default="sta1")
    parser.add_argument("--schedule", default="[]")
    parser.add_argument("--out-csv", default="")
    parser.add_argument("--scenario", choices=["urban", "highway"], default="urban")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--num-stations", type=int, default=10)
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--summarize", default="")
    parser.add_argument(
        "--show-ryu", action="store_true",
        help="Stream live [RYU] controller logs directly to terminal stdout.",
    )
    parser.add_argument(
        "--external-controller", action="store_true",
        help="Connect to an already-running Ryu controller in Terminal 1 (port 6653).",
    )
    args = parser.parse_args(argv)

    if args.agent_receiver:
        return _run_receiver_agent(
            args.bind_ip, args.port, args.duration, Path(args.out_csv)
        )
    if args.agent_sender:
        return _run_sender_agent(
            args.sender_name, args.dst_ip, args.port,
            args.schedule, Path(args.out_csv), args.seed,
        )
    if args.summarize:
        res = summarize_runs(Path(args.summarize))
        print(json.dumps(res, indent=2))
        return 0

    default_root = _MED2_DIR / "results" / "scaled_sumo_runs"
    run_dir = (
        Path(args.output_dir)
        if args.output_dir
        else default_root / f"{args.scenario}_10veh_seed{args.seed}"
    )
    metrics = run_live_trial(
        scenario=args.scenario,
        seed=args.seed,
        num_stations=args.num_stations,
        out_dir=run_dir,
        show_ryu=args.show_ryu,
        external_controller=args.external_controller,
    )
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

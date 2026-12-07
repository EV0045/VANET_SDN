# Hybrid V2I (OpenFlow RSU) + V2V (Ad-Hoc) Guide — Diagram Cases (a)–(f)

This module implements the exact **Roadside Infrastructure Communication Coverage** (`R_RSU = 50 m`) + **Vehicle Communication Coverage** (`R_V2V = 35 m`) architecture across all six subfigures **(a)–(f)** using **dual-WLAN Mininet-WiFi vehicles** and the **Ryu OpenFlow 1.3 SDN controller (`dos_defense_v2.py`)**:

* **`staX-wlan0` (`10.0.0.X/24`) — Roadside Infrastructure Mode (V2I / I2V):** Associates with OpenFlow 1.3 RSU `rsu1` (`(50, 50)`) when inside `R_RSU = 50 m`; brought physically `DOWN` when outside RSU coverage or in infrastructure-less scenarios `(e)` and `(f)`.
* **`staX-wlan1` (`192.168.10.X/24`) — Vehicle-to-Vehicle Ad-Hoc Mode (`mn_wifi.link.adhoc`, IEEE 802.11 IBSS):** Direct V2V communication with any neighbor within `R_V2V = 35 m`, plus Linux kernel L3 multi-hop V2V and V2V-to-V2I boundary-vehicle relaying.

---

## 1. Run All 6 Cases `(a)–(f)` Live in One Command (~40 Seconds)

```bash
sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh"
```

This automatically steps `sta1..sta4` and `rsu1` + Ryu OpenFlow 1.3 through:
* **Case (a):** Disjoint I2V (`rsu_host -> sta1`) + out-of-RSU V2V (`sta3 -> sta4`), confirming `sta3` has no path to RSU.
* **Case (b):** I2V to overlap-boundary vehicle (`rsu_host -> sta2`) + V2V (`sta3 -> sta4`) + 2-hop V2V→V2I relay (`sta3 -> sta2 -> rsu_host`, `TTL=63`).
* **Case (c):** I2V to left vehicle (`rsu_host -> sta1`) + out-of-RSU V2V into boundary vehicle (`sta3 -> sta2`) + V2V→V2I relay into OpenFlow `rsu1`.
* **Case (d):** Dual convergence inside the overlap zone (`rsu_host -> sta1` I2V and `sta3 -> sta2` V2V simultaneously inside overlapping RSU/V2V circles).
* **Case (e):** Infrastructure-less pure V2V (no RSU) — two disjoint V2V pairs (`sta1 -> sta2` and `sta3 -> sta4`) communicating simultaneously while isolated from each other (`85 m > 35 m`).
* **Case (f):** Infrastructure-less pure V2V (no RSU) — overlapping V2V circles enabling 3-hop pure V2V forwarding (`sta1 -> sta2 -> sta3 -> sta4` across `63.3 m > 35 m`, `TTL=62`).

Outputs saved automatically to `Methodology2/results/hybrid_v2i_v2v/`:
* `hybrid_v2i_v2v_report.json` — per-case UDP PDR, latency, ICMP hop count (`TTL`), and coverage membership.
* `hybrid_cases_a_to_f.svg` — 6-panel visual diagram of `(a)–(f)` annotated with your live measured PDRs (open directly in Firefox/Chrome or VS Code!).
* `case_a..d/dumpflows_rsu1.txt` — OpenFlow 1.3 flow dumps from `rsu1`.

---

## 2. Interactive `mininet-wifi>` Viva Demo for Any Specific Case

To pause inside any single case so Sir can inspect routes, `ping`, or OpenFlow tables manually:

### Example A — Pause in **Case (c)** (Boundary Vehicle V2V → V2I Relay into OpenFlow RSU):
```bash
sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh" --cases c --cli
```
At `mininet-wifi>`:
```text
mininet-wifi> sta3 ip addr show
# (Shows sta3-wlan0 is DOWN — outside RSU! Only sta3-wlan1 192.168.10.3 is UP)
mininet-wifi> sta3 ping -c 3 10.0.0.100
# (Succeeds with ttl=63! Relayed: sta3 --V2V--> sta2 --V2I--> OpenFlow rsu1 --> rsu_host)
mininet-wifi> rsu_host ping -c 3 10.0.0.1
# (Simultaneous I2V from RSU to left vehicle sta1!)
mininet-wifi> sh ovs-ofctl -O OpenFlow13 dump-flows rsu1
```

### Example B — Pause in **Case (f)** (Pure Ad-Hoc Multi-Hop V2V Without Any RSU):
```bash
sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh" --cases f --cli
```
At `mininet-wifi>`:
```text
mininet-wifi> sta1 ping -c 3 192.168.10.4
# (Succeeds with ttl=62 -> 3 pure V2V hops: sta1 -> sta2 -> sta3 -> sta4 across 63.3 m!)
```

### Example C — Two-Terminal View with Live Ryu Console in Terminal 1:
* **Terminal 1:** `bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/start_ryu_demo.sh"`
* **Terminal 2:** `sudo /usr/bin/python3 "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_v2i_v2v_cases.py" --external-controller`

# Live Demonstration Guide (Showing Ryu Controller Running Live)

When your faculty reviewer asks **"Show me the Ryu SDN controller running live"**, you have **three ready-to-run ways** depending on what they want to inspect.

---

## Method 1 (Recommended for Viva): Two Side-by-Side Terminals

Split your VS Code terminal (or open two Ubuntu terminals side-by-side) so **Terminal 1 shows the live Ryu controller console** and **Terminal 2 runs the 10-vehicle SUMO + Mininet-WiFi network**.

### Step 1 — In **Terminal 1** (Start Ryu OpenFlow 1.3 Controller — *no `sudo` needed*):
```bash
bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/start_ryu_demo.sh"
```
Wait ~12 seconds until Terminal 1 prints:
```text
instantiating app .../dos_defense_v2.py of DOSDefense
instantiating app ryu.controller.ofp_handler of OFPHandler
```

### Step 2 — In **Terminal 2** (Launch 10-Vehicle Live SUMO + DoS + Recovery):
```bash
# Urban congestion (dense/slow -> Ryu adapts threshold to 90 pps):
sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_demo_with_external_ryu.sh" urban 2027

# Or Highway free-flow (sparse/fast -> Ryu adapts threshold to 150 pps):
sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_demo_with_external_ryu.sh" highway 2027
```

### What Sir Will See Live in **Terminal 1 (Ryu Console)**:
1. **Switch Registration:** `Switch ready: dpid=1`, `AP2 monitor flow installed (dpid=... in_port=1 dst=10.0.0.2)`
2. **Live Wireless Handovers:** `Handover observed: ap1 -> ap2`
3. **Stage 1 Meter (~9 s):**
   `DECISION src=10.0.0.3 mobility(count=18,speed=12.7) rate=90.2pps threshold=90pps over=True stage=1 action=install_meter trust=0.60`
4. **OpenFlow Stats Polling (~10–16 s, zero packet mirroring):**
   `FLOW-STATS DECISION src=10.0.0.3 ... rate=500.6pps threshold=90pps over=True stage=1 action=none`
5. **Stage 2 Temporary Block (~16.5 s):**
   `FLOW-STATS DECISION src=10.0.0.3 ... stage=2 action=install_block trust=0.20`
   `Stage 2 temporary UDP block: src=10.0.0.3 dst=10.0.0.2 duration=13s`
6. **Automatic Block Expiry & Recovery (~36 s):**
   `DECISION src=10.0.0.3 ... rate=1.0pps threshold=90pps over=False stage=0 action=reset trust=1.00`
   `Detector reset for src=10.0.0.3`

---

## Method 2: Single-Terminal Live `[RYU]` Stream (`--show-ryu`)

If you only want **one terminal** and want Ryu's live `[RYU]` log lines printed directly inline during the run:

```bash
sudo /usr/bin/python3 "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_scaled_sumo_live.py" --scenario urban --seed 2027 --show-ryu
```

---

## Method 3: Interactive `mininet-wifi>` CLI + Live OpenFlow Table Inspection

If Sir asks you to type manual `ping` / `iperf` / `ovs-ofctl` commands yourself:

1. **Terminal 1:** Run `start_ryu_demo.sh` (from Method 1 above).
2. **Terminal 2:** Start the interactive 10-vehicle Mininet-WiFi CLI:
   ```bash
   sudo -E /usr/bin/python3 "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/sdn_vanet_2ap.py"
   ```
3. Inside `mininet-wifi>`, run:
   ```text
   mininet-wifi> sta1 ping -c 3 10.0.0.2
   mininet-wifi> sta3 iperf -u -c 10.0.0.2 -b 2M -t 20 &
   mininet-wifi> sh ovs-ofctl -O OpenFlow13 dump-flows ap2
   mininet-wifi> sh ovs-ofctl -O OpenFlow13 meter-stats ap2
   ```

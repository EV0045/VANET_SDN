# MED-2 Implementation Status

A concise, honest status of each MED-2 feature after this revision. Legend:

* **Done (tested here)** — implemented and verified by automated tests that ran
  in the preparation environment (Python only).
* **Done (source)** — implemented at source level but needs the live
  SDN/SUMO testbed to validate end to end; not run here.
* **Scaffolded** — configuration/scripts/commands provided; requires the
  testbed to execute.

| Area | Status | Notes |
|------|--------|-------|
| Central configuration (`med2_config.py`) | Done (tested here) | All thresholds/ports/paths configurable via env; no machine-specific hardcoded paths. |
| Mobility feature validation + fallback (`mobility_detector.load_mobility_features`, `nearest_sample`) | Done (tested here) | Schema/missing/stale handling, wall-clock `timestamp_unix` alignment for live SUMO coupling, documented base-threshold fallback. |
| Mobility-aware threshold policy (`select_threshold`) | Done (tested here) | Dense/slow lowers, sparse/fast raises, handover floor; mobility never alone implies attack. |
| Sliding-window rate (`PacketRateTracker`) | Done (tested here) | Observed-duration divisor fixes early-window underestimate. |
| Progressive-mitigation decision logic (`decide`) | Done (tested here) | Stage 0→1→2, no false escalation, block hold, reset/recovery after expiry. |
| Ryu controller wiring (`dos_defense_v2.py`) | Done (source + adapter tests) | Stage 1 forwards only to the victim (no `CONTROLLER` mirroring); cookie-scoped flow-stats polling drives Stage 2; hot-reloads live SUMO `mobility_features.csv` updates; OpenFlow `OFPP_IN_PORT` hairpin-safe. |
| Scaled two-AP topology & live SUMO runner (`sdn_vanet_2ap.py`, `run_scaled_sumo_live.py`) | Done (ready for `sudo` run) | Configurable `DOS_NUM_STATIONS` (default 10 vehicles), explicit OpenFlow 1.3 + DPIDs, TraCI live SUMO coupling, automated Stage-1/Stage-2/Recovery verification (`run_all_live_trials.sh`). |
| Connectivity / packet-path diagnosis (`connectivity_test.py`) | Done (source) | Read-only structured diagnosis of bridge membership, controller state, flows, ARP, ping path. Needs testbed. |
| Paillier crypto (`paillier_crypto.py`) | Done (tested here) | sympy dependency removed (stdlib Miller-Rabin); encode/decode, scalar add, aggregate added; input validation. |
| Privacy-preserving aggregation (`trust_aggregation.py`) | Done (tested here) | Observer/Aggregator/Decryptor roles; aggregator never decrypts; threshold applied post-decryption; bounds + overflow guard. |
| Encrypted DoS-evidence aggregation | Done (tested here) | Implemented as a documented, separately-testable pipeline (`run_privacy_preserving_aggregation`); NOT integrated into the controller fast path (documented). |
| Urban + highway scenarios (`scenarios/`) | Done (built + traced) | Built `.net.xml` with `netconvert` and collected TraCI `mobility_data.csv` + `mobility_features.csv` for both `urban` (40 vehicles, 202 steps) and `highway` (20 vehicles, 175 steps). |
| Experiment matrix (`EXPERIMENTS.md`) | Done (crypto + SUMO traces executed; live runner scripted) | Exact commands for all rows plus one-command `run_all_live_trials.sh` for 6 seeded 10-vehicle live trials. |
| Benchmarks (`results/`) | Done (2048-bit measured) | Real measured **2048-bit** Paillier micro-benchmarks, 256/1024/2048-bit scaling, and 1–20 observer aggregation written to `results/`. |
| Automated tests (`tests/`, `run_tests.sh`) | Done (tested here) | 76 unittest cases + 5 original check scripts, all passing. |

## What is explicitly NOT claimed

* No live wireless association, handover, meter enforcement, Stage 2 recovery,
  or end-to-end ping/throughput result is claimed from the preparation
  environment.
* The committed `final_evidence/final_meter_stats.txt` still shows
  `flow_count: 0`; it is historical and does not demonstrate Stage 1
  enforcement. A fresh live run is required.
* Paillier here is a didactic proof of concept with small keys; it is not
  production-grade and is not wired into the controller's packet path.

See `PENDING_WORK_AND_VALIDATION.md` for the required live validation steps.

#!/usr/bin/env bash
# ============================================================================
# TERMINAL 1: Start the Ryu SDN Controller visibly in front of Sir / Faculty!
# (No sudo needed — runs DOSDefense on OpenFlow 1.3 port 6653 and prints every
#  switch connection, handover, Stage-1 meter, Stage-2 block, and reset live!)
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export PATH="/home/ev/.local/bin:$PATH"
export PYTHONPATH="/home/ev/.local/lib/python3.10/site-packages:$SCRIPT_DIR:${PYTHONPATH:-}"

# Shared live CSVs updated in real time by Terminal 2's SUMO + Mininet-WiFi run:
echo "time,vehicle_count,average_speed,minimum_speed,maximum_speed,x_min,x_max,y_min,y_max,timestamp_unix" > /tmp/marsvanet_live_mobility.csv
echo "timestamp_unix,time_seconds,station,previous_ap,current_ap,handover_count" > /tmp/marsvanet_live_handovers.csv
: > /tmp/marsvanet_external_ryu.log

export DOS_AP2_DPID="0x1000000000000002"
export DOS_AP2_IN_PORT="1"
export DOS_AP2_OUT_PORT="2"
export DOS_DESTINATION_IP="10.0.0.2"
export DOS_WINDOW_SECONDS="4.0"
export DOS_BASE_THRESHOLD_PPS="120.0"
export DOS_DENSE_VEHICLE_COUNT="15"
export DOS_SPARSE_VEHICLE_COUNT="12"
export DOS_FAST_SPEED_MPS="20.0"
export DOS_DENSE_THRESHOLD_PPS="90.0"
export DOS_SPARSE_THRESHOLD_PPS="150.0"
export DOS_METER_RATE_KBPS="500"
export DOS_METER_BURST="50"
export DOS_METER_HARD_TIMEOUT="20"
export DOS_STAGE1_DWELL_SECONDS="7.0"
export DOS_STATS_POLL_SECONDS="1.0"
export DOS_STAGE2_BLOCK_SECONDS="13"
export DOS_DETECTOR_RESET_SECONDS="5.0"
export DOS_MOBILITY_CSV="/tmp/marsvanet_live_mobility.csv"
export DOS_MOBILITY_MAX_AGE="8.0"
export DOS_HANDOVER_CSV="/tmp/marsvanet_live_handovers.csv"
export DOS_HIGH_HANDOVER_RATE="12.0"

echo "================================================================"
echo " [TERMINAL 1] Starting Ryu OpenFlow 1.3 Controller (DOSDefense)"
echo " Listening on 127.0.0.1:6653 — now start Terminal 2!"
echo "================================================================"

/home/ev/.local/bin/ryu-manager --ofp-tcp-listen-port 6653 "$SCRIPT_DIR/dos_defense_v2.py" 2>&1 | tee /tmp/marsvanet_external_ryu.log

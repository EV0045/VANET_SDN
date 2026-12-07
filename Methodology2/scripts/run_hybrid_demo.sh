#!/usr/bin/env bash
# ============================================================================
# Execute All 6 Hybrid V2I (OpenFlow RSU) + V2V (Ad-Hoc) Cases (a)-(f) Live!
#
# Usage:
#   # Run all 6 cases (a)-(f) automatically with live [RYU] logs (~40 seconds):
#   sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh"
#
#   # Or open interactive mininet-wifi> CLI in a specific case, e.g. Case (c) or (f):
#   sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh" --cases c --cli
#   sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_hybrid_demo.sh" --cases f --cli
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export PATH="/home/ev/.local/bin:$PATH"
export PYTHONPATH="/home/ev/.local/lib/python3.10/site-packages:$SCRIPT_DIR:${PYTHONPATH:-}"
export MPLCONFIGDIR="/tmp/marsvanet_mpl_cache"

/usr/bin/python3 "$SCRIPT_DIR/run_hybrid_v2i_v2v_cases.py" --show-ryu "$@"

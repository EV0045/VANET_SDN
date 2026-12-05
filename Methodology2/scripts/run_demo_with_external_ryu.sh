#!/usr/bin/env bash
# ============================================================================
# TERMINAL 2: Connect 10-Vehicle SUMO + Mininet-WiFi to Terminal 1's Live Ryu!
# Run AFTER `start_ryu_demo.sh` prints `instantiating app ... DOSDefense`.
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCENARIO="${1:-urban}"
SEED="${2:-2027}"

export PATH="/home/ev/.local/bin:$PATH"
export PYTHONPATH="/home/ev/.local/lib/python3.10/site-packages:/usr/share/sumo/tools:$SCRIPT_DIR:${PYTHONPATH:-}"
export SUMO_HOME="${SUMO_HOME:-/usr/share/sumo}"

echo "================================================================"
echo " [TERMINAL 2] 10-Vehicle SUMO ($SCENARIO) + Mininet-WiFi Demo"
echo " Connected to Terminal 1's Live Ryu Controller on 127.0.0.1:6653"
echo "================================================================"

/usr/bin/python3 "$SCRIPT_DIR/run_scaled_sumo_live.py" \
    --scenario "$SCENARIO" \
    --seed "$SEED" \
    --num-stations 10 \
    --external-controller \
    --output-dir "$SCRIPT_DIR/../results/live_demo_${SCENARIO}_seed${SEED}"

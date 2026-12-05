#!/usr/bin/env bash
# Run 6 live 10-vehicle SUMO-coupled OpenFlow trials (3 Urban + 3 Highway seeds)
# and compute 95% Student-t confidence intervals.
#
# Usage (enter your sudo password once in your terminal):
#   sudo bash "/home/ev/MarsVanet-main_MED2 (1)/MarsVanet-main/Methodology2/scripts/run_all_live_trials.sh"
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MED2_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
RUNS_DIR="$MED2_DIR/results/scaled_sumo_runs"

export PATH="/home/ev/.local/bin:$PATH"
export PYTHONPATH="/home/ev/.local/lib/python3.10/site-packages:/usr/share/sumo/tools:${PYTHONPATH:-}"
export SUMO_HOME="${SUMO_HOME:-/usr/share/sumo}"

echo "================================================================"
echo " MarsVanet Methodology 2: 10-Vehicle Live SUMO + OpenFlow Suite"
echo " Output directory: $RUNS_DIR"
echo "================================================================"

for SCENARIO in urban highway; do
    for SEED in 2026 2027 2028; do
        echo ""
        echo ">>> Running live 10-vehicle SUMO-coupled trial: scenario=$SCENARIO seed=$SEED ..."
        /usr/bin/python3 "$SCRIPT_DIR/run_scaled_sumo_live.py" \
            --scenario "$SCENARIO" \
            --seed "$SEED" \
            --num-stations 10 \
            --show-ryu
    done
done

echo ""
echo ">>> Computing multi-seed 95% confidence-interval summary..."
/usr/bin/python3 "$SCRIPT_DIR/run_scaled_sumo_live.py" --summarize "$RUNS_DIR"

echo ""
echo "ALL 6 LIVE TRIALS COMPLETED. Summary written to:"
echo "  $RUNS_DIR/scaled_sumo_summary.json"
echo "  $RUNS_DIR/scaled_sumo_summary.csv"

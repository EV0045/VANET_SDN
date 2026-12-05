"""Measure Paillier performance across 256, 1024, and 2048-bit keys.

Writes real measured timings to Methodology2/results/paillier_keysize_comparison.csv
(override with BENCH_OUTPUT).
"""

import csv
import os
from pathlib import Path

from save_paillier_results import benchmark

_METHODOLOGY2 = Path(__file__).resolve().parents[1]
OUTPUT = Path(
    os.environ.get(
        "BENCH_OUTPUT",
        str(_METHODOLOGY2 / "results" / "paillier_keysize_comparison.csv"),
    )
)

KEY_SIZES = [(256, 20), (1024, 20), (2048, 20)]


def main():
    rows = []
    for requested_bits, iterations in KEY_SIZES:
        row = benchmark(requested_bits, iterations)
        row = {"requested_key_bits": requested_bits, **row}
        rows.append(row)
        print(row)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print("Saved key-size comparison to:", OUTPUT)


if __name__ == "__main__":
    main()

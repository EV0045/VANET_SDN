"""Unit tests for the scaled SUMO-coupled live runner analytics & CI summary."""

import json
from pathlib import Path
import tempfile
import unittest

import _bootstrap  # noqa: F401
import run_scaled_sumo_live as runner


class ScaledSumoAnalyticsTest(unittest.TestCase):
    def test_window_stats_computes_pdr_throughput_and_latency(self):
        tx = [
            {"sender": "sta5", "role": "legit_ap2", "seq": "0", "sent_monotonic": "10.0", "payload_bytes": "256"},
            {"sender": "sta5", "role": "legit_ap2", "seq": "1", "sent_monotonic": "10.5", "payload_bytes": "256"},
        ]
        rx = [
            {
                "sender": "sta5", "role": "legit_ap2", "seq": "0",
                "sent_monotonic": "10.0", "received_monotonic": "10.004",
                "payload_bytes": "256", "src_ip": "10.0.0.5",
            },
        ]
        stats = runner._window_stats(tx, rx, 10.0, 11.0)
        self.assertEqual(stats["sent_packets"], 2)
        self.assertEqual(stats["delivered_packets"], 1)
        self.assertAlmostEqual(stats["pdr_pct"], 50.0, places=2)
        self.assertAlmostEqual(stats["loss_pct"], 50.0, places=2)
        self.assertAlmostEqual(stats["mean_latency_ms"], 4.0, places=2)

    def test_summarize_runs_computes_95pct_confidence_intervals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for idx, (seed, s1_mbps) in enumerate([(2026, 0.46), (2027, 0.47), (2028, 0.45)]):
                d = root / f"urban_10veh_seed{seed}"
                d.mkdir()
                sample = {
                    "scenario": "urban",
                    "seed": seed,
                    "num_stations": 10,
                    "sumo_coupling": {
                        "mean_vehicle_count": 20.0 + idx,
                        "mean_speed_mps": 12.1,
                        "selected_threshold_pps_mode": 90.0,
                    },
                    "timings_seconds": {
                        "stage1_enforcement_delay_s": 0.42,
                        "stage1_to_stage2_escalation_s": 7.6,
                    },
                    "verification_checks": {
                        "stage1_meter_installed": True,
                        "stage1_no_controller_mirroring": True,
                        "stage2_drop_flow_verified_in_ovs": True,
                        "recovery_drop_flow_expired_in_ovs": True,
                        "controller_logged_detector_reset": True,
                    },
                    "attacker_sta3": {
                        "stage1_metered": {"throughput_mbps": s1_mbps},
                        "stage2_blocked": {"throughput_mbps": 0.0, "loss_pct": 100.0},
                        "post_block_recovery": {"pdr_pct": 100.0},
                    },
                    "legitimate_same_ap2_sta5_sta6": {
                        "during_stage1": {"pdr_pct": 100.0},
                        "during_stage2": {"pdr_pct": 100.0, "mean_latency_ms": 1.2},
                    },
                    "legitimate_ap1_sta1_sta4": {
                        "during_stage2": {"pdr_pct": 100.0},
                    },
                }
                (d / "metrics.json").write_text(json.dumps(sample))

            summary = runner.summarize_runs(root)
            self.assertIn("urban", summary)
            self.assertEqual(summary["urban"]["trial_count"], 3)
            self.assertTrue(summary["urban"]["all_checks_passed"])
            self.assertAlmostEqual(
                summary["urban"]["attacker_stage1_mbps"]["mean"], 0.46, places=3
            )
            self.assertIsNotNone(
                summary["urban"]["attacker_stage1_mbps"]["ci95_half_width"]
            )
            self.assertTrue((root / "scaled_sumo_summary.csv").exists())


if __name__ == "__main__":
    unittest.main()

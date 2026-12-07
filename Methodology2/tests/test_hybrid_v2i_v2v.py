"""Unit tests for all 6 Hybrid V2I + V2V VANET scenarios (a)-(f)."""

import unittest

import _bootstrap  # noqa: F401
import hybrid_v2i_v2v_logic as hv


class HybridV2IV2VLogicTest(unittest.TestCase):
    def test_all_six_scenarios_registered(self):
        self.assertEqual(sorted(hv.SCENARIOS.keys()), ["a", "b", "c", "d", "e", "f"])

    def test_case_a_disjoint_rsu_and_v2v(self):
        spec = hv.SCENARIOS["a"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        self.assertTrue(rsu_in["sta1"])
        self.assertFalse(rsu_in["sta3"])
        self.assertFalse(rsu_in["sta4"])
        self.assertIn("sta4", adj["sta3"])
        self.assertIsNone(hv.find_boundary_relay_for_station("sta3", rsu_in, adj))

    def test_case_b_overlap_boundary_vehicle_relays_to_rsu(self):
        spec = hv.SCENARIOS["b"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        # sta2 sits inside BOTH RSU coverage and sta3's V2V coverage
        self.assertTrue(rsu_in["sta2"])
        self.assertFalse(rsu_in["sta3"])
        self.assertIn("sta2", adj["sta3"])
        self.assertEqual(
            hv.find_boundary_relay_for_station("sta3", rsu_in, adj),
            ["sta3", "sta2"],
        )
        routes, routers = hv.plan_hybrid_routes(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.v2v_range_m, spec.rsu_enabled
        )
        self.assertIn("sta2", routers)
        self.assertTrue(any(
            r.node == "sta3" and r.destination_cidr == "10.0.0.0/24" and r.via_ip == "192.168.10.2"
            for r in routes
        ))
        self.assertTrue(any(
            r.node == "rsu_host" and r.destination_cidr == "192.168.10.3/32" and r.via_ip == "10.0.0.2"
            for r in routes
        ))

    def test_case_c_i2v_left_and_v2v_into_boundary_relay(self):
        spec = hv.SCENARIOS["c"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        self.assertTrue(rsu_in["sta1"])
        self.assertTrue(rsu_in["sta2"])
        self.assertFalse(rsu_in["sta3"])
        self.assertIn("sta2", adj["sta3"])

    def test_case_d_two_vehicles_in_overlap_zone(self):
        spec = hv.SCENARIOS["d"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        # Both sta1 and sta2 are inside RSU coverage AND within sta3's V2V range
        self.assertTrue(rsu_in["sta1"])
        self.assertTrue(rsu_in["sta2"])
        self.assertFalse(rsu_in["sta3"])
        self.assertIn("sta1", adj["sta3"])
        self.assertIn("sta2", adj["sta3"])

    def test_case_e_pure_v2v_disjoint_clusters(self):
        spec = hv.SCENARIOS["e"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        self.assertFalse(any(rsu_in.values()))
        self.assertIn("sta2", adj["sta1"])
        self.assertIn("sta4", adj["sta3"])
        self.assertIsNone(hv.bfs_v2v_path(adj, "sta1", "sta3"))
        self.assertIsNone(hv.bfs_v2v_path(adj, "sta2", "sta4"))

    def test_case_f_pure_v2v_overlapping_multihop_chain(self):
        spec = hv.SCENARIOS["f"]
        rsu_in = hv.compute_rsu_membership(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.rsu_enabled
        )
        adj = hv.compute_v2v_adjacency(spec.positions, spec.v2v_range_m)
        self.assertFalse(any(rsu_in.values()))
        # Direct distance sta1 -> sta4 exceeds V2V range (63.3m > 35m)
        self.assertGreater(
            hv.euclidean_distance(spec.positions["sta1"], spec.positions["sta4"]),
            spec.v2v_range_m,
        )
        self.assertEqual(
            hv.bfs_v2v_path(adj, "sta1", "sta4"),
            ["sta1", "sta2", "sta3", "sta4"],
        )
        routes, routers = hv.plan_hybrid_routes(
            spec.positions, spec.rsu_pos, spec.rsu_range_m, spec.v2v_range_m, spec.rsu_enabled
        )
        self.assertIn("sta2", routers)
        self.assertIn("sta3", routers)
        self.assertTrue(any(
            r.node == "sta1" and r.destination_cidr == "192.168.10.4/32" and r.via_ip == "192.168.10.2"
            for r in routes
        ))


if __name__ == "__main__":
    unittest.main()

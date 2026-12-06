"""覆盖反解、跨设置误用、重复验证及不可辨识的数值退化。"""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from suggest_drag import suggest


class SuggestDragTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("example.json").read_text(encoding="utf-8"))

    def test_known_inverse(self):
        result = suggest(self.data)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["start"], [262, 187])
        self.assertEqual(result["end"], [302, 212])
        self.assertEqual(result["verification_max_edge_errors_px"], [0, 0])

    def test_new_setting_needs_its_own_measurements(self):
        self.data["request"]["context"]["settings"] = "400%"
        self.assertEqual(suggest(self.data)["reason"], "context_mismatch")

    def test_original_trajectory_cannot_verify_itself(self):
        sample = self.data["calibration"]["samples"][0]
        self.data["verification"]["samples"][0] = deepcopy(sample)
        self.assertEqual(suggest(self.data)["reason"], "verification_not_independent")

    def test_observed_drift_blocks_reuse(self):
        self.data["verification"]["samples"][0]["box"][0] -= 4
        result = suggest(self.data)
        self.assertEqual(result["reason"], "verification_failed")
        self.assertNotIn("start", result)

    def test_constrained_aspect_ratio_rejects_inverse(self):
        for section in ("calibration", "verification"):
            for sample in self.data[section]["samples"]:
                x, y = sample["start"]
                size = sample["end"][0] - x
                sample["box"] = [x, y, x + size, y + size]
        self.assertEqual(suggest(self.data)["reason"], "uncontrollable_extents")

    def test_thin_target_and_reversed_samples(self):
        self.data["request"]["target_box"] = [220, 160, 227, 213]
        self.assertEqual(suggest(self.data)["reason"], "outside_calibrated_range")
        sample = self.data["calibration"]["samples"][0]
        sample["start"], sample["end"] = sample["end"], sample["start"]
        self.assertEqual(suggest(self.data)["reason"], "unsupported_direction")


if __name__ == "__main__":
    unittest.main()

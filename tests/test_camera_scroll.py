import importlib.util
from pathlib import Path
import unittest

import numpy as np

spec = importlib.util.spec_from_file_location(
    "scroll", Path(__file__).resolve().parents[1] / "src/artifact_editor/chapter/scroll.py"
)
scroll = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scroll)


class CameraScrollTests(unittest.TestCase):
    def test_constant_speed_has_no_startup_lag_or_late_catchup(self):
        frames = np.arange(1001)
        offsets = scroll.scroll_offsets(frames, [(0, 20), (1000, 2020)], 25)
        np.testing.assert_allclose(offsets, 20 + 2 * frames)

    def test_pause_and_resume_are_smoothed_locally(self):
        keys = [(25, 0), (125, 400), (225, 400), (325, 800)]
        offsets = scroll.scroll_offsets(range(351), keys, 25)
        self.assertTrue(np.all(np.diff(offsets) >= -1e-10))
        self.assertLess(offsets[125], 400)
        self.assertGreater(offsets[225], 400)
        np.testing.assert_allclose(offsets[[0, 75, 175, 275, 350]], [0, 200, 400, 600, 800])

    def test_short_clips_keep_endpoints(self):
        np.testing.assert_allclose(scroll.scroll_offsets([0, 1], [(0, 10), (1, 50)], 25), [10, 50])
        np.testing.assert_allclose(scroll.scroll_offsets([5], [(5, 10)], 25), [10])

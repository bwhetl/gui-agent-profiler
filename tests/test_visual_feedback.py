import sys
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime/app"))
from visual_feedback import signature, VisualFeedback, RegionFeedback


class SamplingTests(unittest.TestCase):
    def setUp(self):
        self.base = Image.new("RGB", (480, 270), "white")
        self.changed = self.base.copy()
        ImageDraw.Draw(self.changed).rectangle((10, 20, 80, 65), fill="blue")
        self.sampler = VisualFeedback(signature(self.base), 1)

    def test_result_area_must_change_and_settle(self):
        base = Image.new("RGB", (2560, 1440))
        changed = base.copy()
        changed.paste("white", (50, 10, 100, 45))
        sampler = RegionFeedback(base, 1, [1500, 900, 1700, 1000])
        for t in (.1, .4, 1.0):
            self.assertIsNone(sampler.sample(changed, 1, t, True))
        changed.paste("white", (1530, 921, 1533, 924))
        self.assertIsNone(sampler.sample(changed, 1, 1.1, True))
        changed.paste("red", (1530, 921, 1533, 924))
        self.assertIsNone(sampler.sample(changed, 1, 1.3, True))
        self.assertEqual(sampler.sample(changed, 1, 1.62, True)['state'], 'settled')
        idle = RegionFeedback(base, 1, [1, 1, 10, 10])
        self.assertEqual(idle.sample(base, 1, 2.6, True)['state'], 'no_change_observed')

    def test_metadata_can_precede_pixels(self):
        for t in (0.02, 0.17, 0.31):
            self.assertIsNone(self.sampler.sample(self.base, 2, t, True))
        self.assertIsNone(self.sampler.sample(self.changed, 2, 0.45, True))
        result = self.sampler.sample(self.changed, 2, 0.58, True)
        self.assertEqual(result["state"], "settled")
        self.assertEqual(
            result["series_ms_window_pixels_motion_coherent"][2], [310, 1, 0, 0, 1]
        )

    def test_no_change_deadline(self):
        self.assertIsNone(self.sampler.sample(self.base, 1, .02, True))
        self.assertIsNone(self.sampler.sample(self.base, 1, 0.1, True))
        self.assertEqual(
            self.sampler.sample(self.base, 1, 0.54, True)["state"], "no_change_observed"
        )

    def test_background_animation_is_excluded_only_in_focus_region(self):
        region = (0, 0, 100, 100)
        for t in (0.05, 0.2):
            frame = self.base.copy()
            ImageDraw.Draw(frame).rectangle((200, 100, 250, 150), fill="red")
            self.assertIsNone(self.sampler.sample(frame, 2, t, True, region))
        self.assertIsNone(self.sampler.sample(self.changed, 2, 0.35, True, region))
        frame = self.changed.copy()
        ImageDraw.Draw(frame).rectangle((200, 100, 250, 150), fill="blue")
        self.assertEqual(
            self.sampler.sample(frame, 2, 0.48, True, region)["state"], "settled"
        )

    def test_animation_deadline_and_incoherent_frame(self):
        for i in range(8):
            picture = self.changed if i % 2 else self.base
            self.assertIsNone(self.sampler.sample(picture, 1, i * 0.1, True))
        self.assertIsNone(self.sampler.sample(self.base, 2, 0.87, False))
        self.assertEqual(
            self.sampler.sample(self.changed, 2, 0.99, True)["state"], "deadline"
        )
    def test_caret_flash_does_not_finish_early(self):
        caret = self.base.copy()
        ImageDraw.Draw(caret).line((20,10,20,17),fill='black')
        for t in (.04,.20):
            self.assertIsNone(self.sampler.sample(caret,1,t,True))

    def test_late_first_paint_can_settle_after_window_match_deadline(self):
        sampler=VisualFeedback(signature(self.base),{'id':1},True)
        for t in (.5, 2.49):
            self.assertIsNone(sampler.sample(self.base,{'id':2},t,True))
        self.assertIsNone(sampler.sample(self.changed,{'id':2},2.65,True))
        self.assertTrue(sampler.sample(self.changed,{'id':2},2.85,True)['window_ready'])

    def test_launch_guard_waits_through_transient_shell_window(self):
        initial={'id':1,'app':'notepad.exe'}
        shell={'id':2,'app':'explorer.exe','title':'Program Manager'}
        paint={'id':3,'app':r'C:\Windows\mspaint.exe','title':'Map'}
        sampler=VisualFeedback(signature(self.base),initial,{'app':'MSPaint.exe','title':'map'})
        for t in (.1,.5,3.0):
            self.assertIsNone(sampler.sample(self.changed,shell,t,True))
        self.assertIsNone(sampler.sample(self.changed,paint,3.2,True))
        self.assertTrue(sampler.sample(self.changed,paint,3.4,True)['window_ready'])

    def test_expected_window_takes_precedence_over_early_visual_stability(self):
        editor={'id':1,'title':'文档'}
        dialog={'id':2,'title':'另存为'}
        sampler=VisualFeedback(signature(self.base),editor,'另存为')
        for t in (.1,.4,1.2):
            self.assertIsNone(sampler.sample(self.changed,editor,t,True))
        self.assertIsNone(sampler.sample(self.changed,dialog,1.4,True))
        self.assertTrue(sampler.sample(self.changed,dialog,1.6,True)['window_ready'])

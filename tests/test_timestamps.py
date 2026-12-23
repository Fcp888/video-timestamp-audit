from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from video_timestamp_audit.probe import analyze_timestamps, probe_video
from video_timestamp_audit.report import html_report


class TimestampAuditTests(unittest.TestCase):
    def test_bframe_reordering_is_not_flagged_as_vfr_or_corruption(self):
        # Decode order has B-frames jumping backwards in pts_time, presentation order is exact 30fps!
        pts_order = [0, 3, 1, 2, 6, 4, 5, 9, 7, 8, 12, 10, 11]
        packets = [{"pts_time": f"{i / 30:.6f}", "dts_time": f"{idx / 30:.6f}"} for idx, i in enumerate(pts_order)]
        v_stream = {"codec_name": "h264", "width": 1920, "height": 1080, "r_frame_rate": "30/1", "avg_frame_rate": "30/1", "start_time": "0.0", "duration": "0.433"}
        a_stream = {"start_time": "0.0", "duration": "0.440"}
        res = analyze_timestamps(packets, v_stream, a_stream, source="bframes.mp4")
        self.assertEqual(res["cadence"], "CFR")
        self.assertEqual(res["findings"], [])
        self.assertGreater(res["decode_reorders_bframes"], 0)

    def test_detects_vfr_spikes_duplicate_pts_and_av_delta(self):
        pts = [0.000, 0.033, 0.066, 0.099, 0.099, 0.250, 0.283, 0.316, 0.349, 0.500, 0.533]
        packets = [{"pts_time": f"{t:.6f}"} for t in pts]
        v_stream = {"codec_name": "h264", "width": 1280, "height": 720, "r_frame_rate": "30/1", "avg_frame_rate": "22/1", "start_time": "0.0", "duration": "1.000"}
        a_stream = {"start_time": "0.0", "duration": "1.250"}
        res = analyze_timestamps(packets, v_stream, a_stream, source="<script>bad.mp4")
        codes = {f["code"] for f in res["findings"]}
        self.assertIn("vfr_detected", codes)
        self.assertIn("interval_spikes", codes)
        self.assertIn("duplicate_pts", codes)
        self.assertIn("av_duration_delta", codes)
        html = html_report([res])
        self.assertIn("default-src 'none'", html)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;bad.mp4", html)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_real_ffmpeg_cfr_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "cfr.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "2",
                    "-c:a", "aac", "-shortest", str(clip),
                ],
                check=True,
            )
            res = probe_video(clip)
            self.assertEqual(res["cadence"], "CFR")
            self.assertEqual(res["gaps"], [])
            self.assertGreater(res["decode_reorders_bframes"], 0)


if __name__ == "__main__":
    unittest.main()

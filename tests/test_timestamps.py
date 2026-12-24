from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import csv
from html import escape
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from video_timestamp_audit import __version__
from video_timestamp_audit.cli import main
from video_timestamp_audit.probe import analyze_timestamps, probe_video
from video_timestamp_audit.report import html_report, terminal


class TimestampAuditTests(unittest.TestCase):
    def test_ntsc_cfr_rounding(self):
        packets = [{"pts_time": f"{i * 1001 / 30000:.6f}"} for i in range(3001)]
        stream = {"r_frame_rate": "30000/1001", "avg_frame_rate": "30000/1001"}
        result = analyze_timestamps(packets, stream, None, source="ntsc.mp4")
        self.assertEqual(result["declared_fps"], 29.97)
        self.assertEqual(result["cadence"], "CFR")
        self.assertEqual(result["variable_pct"], 0)
        self.assertEqual(result["findings"], [])
        self.assertIsNone(result["suggested_cfr_command"])
        self.assertNotIn("-fps_mode", terminal([result]) + html_report([result]))

    def test_missing_pts_uses_dts_before_sorting(self):
        packets = [
            {"pts_time": "0.080", "dts_time": "-0.040"},
            {"dts_time": "0"},
            {"pts_time": "N/A", "dts_time": "0.040"},
            {"pts_time": "", "dts_time": "N/A"},
        ]
        rows = []
        result = analyze_timestamps(packets, {}, None, source="fallback.mp4",
                                    on_frame=lambda *row: rows.append(row))
        self.assertEqual(result["missing_pts"], 3)
        self.assertEqual(result["packet_count"], 3)
        self.assertEqual([row[2] for row in rows], [0, 0.04, 0.08])
        self.assertEqual([row[3] for row in rows], [None, 40, 40])
        self.assertEqual([f["code"] for f in result["findings"]], ["missing_pts"])
        self.assertIn("Used dts_time for 2, skipped 1", result["findings"][0]["detail"])
        self.assertIsNone(result["suggested_cfr_command"])

    def test_vfr_without_spikes_quotes_both_paths(self):
        source = """Sam's "take 1" & $draft.mov"""
        output = """Sam's "take 1" & $draft_cfr.mp4"""
        packets = [{"pts_time": t} for t in ("0", ".04", ".08", ".13", ".17")]
        result = analyze_timestamps(packets, {"r_frame_rate": "30000/1001"}, None, source=source)
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["cadence"], "HEAVY_VFR")
        command = result["suggested_cfr_command"]
        options = "-fps_mode cfr -r 30 -c:v libx264 -crf 18 -c:a copy"
        if os.name == "nt":
            self.assertEqual(command, "ffmpeg -i 'Sam''s \"take 1\" & $draft.mov' " + options
                             + " 'Sam''s \"take 1\" & $draft_cfr.mp4'")
        else:
            self.assertEqual(shlex.split(command), ["ffmpeg", "-i", source, *options.split(), output])
        self.assertIn(command, terminal([result]))
        self.assertIn(escape(command), html_report([result]))
        self.assertIn("FFmpeg <5.1", terminal([result]))
        self.assertIn("-vsync cfr", html_report([result]))

    def test_isolated_spike_on_cfr_uses_median_when_rate_unavailable(self):
        packets = [{"pts_time": str(i / 25)} for i in range(101) if i != 50]
        result = analyze_timestamps(packets, {"r_frame_rate": "0/0"}, None, source="gap.mp4")
        self.assertEqual(result["cadence"], "CFR")
        self.assertEqual(len(result["gaps"]), 1)
        self.assertIn("-fps_mode cfr -r 25 ", result["suggested_cfr_command"])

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


class FileTests(unittest.TestCase):
    def setUp(self):
        # Inherit workspace permissions on Windows, including for cleanup.
        self.folder = ROOT / f"test-media-{uuid4().hex}"
        self.folder.mkdir()
        self.addCleanup(shutil.rmtree, self.folder)

    def scan(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["scan", *map(str, args), "--json"])
        return status, json.loads(output.getvalue())

    @patch("video_timestamp_audit.probe.shutil.which", return_value="ffprobe")
    @patch("video_timestamp_audit.probe.subprocess.run")
    def test_csv_folder_and_overwrite_guard(self, run, which):
        first = self.folder / "A, Sam's 录屏.mp4"
        second = self.folder / "B.mov"
        first.touch()
        second.touch()
        dest = self.folder / "exports" / "frames.csv"
        report = self.folder / "report.html"
        streams = {"streams": [{"codec_type": "video", "index": 0}]}
        packets = {"packets": [{"pts_time": ".16"}, {"dts_time": "0"}, {"pts_time": ".04"},
                               {"pts_time": ".08"}, {"pts_time": ".08"}]}
        data = [streams, packets, streams, {"packets": [{"pts_time": "1"}]}]
        run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(d)) for d in data * 2]
        args = (self.folder, "--csv", dest, "--report", report)
        status, results = self.scan(*args)
        self.assertEqual(status, 1)
        command = results[0]["suggested_cfr_command"]
        self.assertIn("-fps_mode cfr -r 25 ", command)
        self.assertIn(escape(command), report.read_text(encoding="utf-8"))
        with dest.open(encoding="utf-8", newline="") as exported:
            rows = list(csv.reader(exported))
        self.assertEqual(rows[0], ["source", "frame_index", "pts_time", "delta_ms", "is_spike"])
        self.assertEqual([row[0] for row in rows[1:]], [str(first)] * 5 + [str(second)])
        self.assertEqual([row[1:] for row in rows[1:]], [
            ["0", "0.000000", "", "0"], ["1", "0.040000", "40.000", "0"],
            ["2", "0.080000", "40.000", "0"], ["3", "0.080000", "0.000", "0"],
            ["4", "0.160000", "80.000", "1"], ["0", "1.000000", "", "0"],
        ])
        dest.write_text("keep me", encoding="utf-8")
        status, error = self.scan(self.folder, "--csv", dest)
        self.assertEqual(status, 2)
        self.assertIn("--force", error["error"])
        self.assertEqual(dest.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(self.scan(*args, "--force")[0], 1)
        self.assertTrue(dest.read_text(encoding="utf-8").startswith("source,"))

    def test_force_cannot_overwrite_input_or_share_report_path(self):
        clip = self.folder / "clip.mp4"
        clip.write_bytes(b"media")
        dest = self.folder / "out.csv"
        self.assertEqual(self.scan(clip, "--force", "--csv", clip)[0], 2)
        self.assertEqual(self.scan(clip, "--force", "--csv", dest, "--report", dest)[0], 2)
        self.assertEqual(clip.read_bytes(), b"media")
        self.assertFalse(dest.exists())

    def test_csv_includes_spikes_beyond_json_limit_and_escapes_quotes(self):
        clip = self.folder / "long.mp4"
        clip.touch()
        dest = self.folder / "frames.csv"
        source = 'camera, "take 2"\nclip.mp4'
        # 102 groups with 101 three-tick gaps. Two-tick intervals stay below the custom threshold.
        packets = [{"pts_time": str(i)} for i in range(7 * 102) if i % 7 in (0, 1, 2, 4)]

        def scan_packets(path, **kwargs):
            return analyze_timestamps(packets, {}, None, source=source, **kwargs)

        with patch("video_timestamp_audit.cli.probe_video", side_effect=scan_packets):
            status, results = self.scan(clip, "--csv", dest, "--gap-factor", 2.5)
        self.assertEqual(status, 1)
        self.assertEqual(len(results[0]["gaps"]), 100)
        with dest.open(encoding="utf-8", newline="") as exported:
            rows = list(csv.DictReader(exported))
        self.assertEqual(len(rows), len(packets))
        self.assertEqual(rows[-1]["source"], source)
        self.assertEqual(sum(int(r["is_spike"]) for r in rows), 101)

    @patch("video_timestamp_audit.cli.probe_video", side_effect=ValueError("probe failed"))
    def test_failed_scan_preserves_existing_csv(self, probe):
        dest = self.folder / "frames.csv"
        dest.write_bytes(b"previous")
        clip = self.folder / "clip.mp4"
        clip.touch()
        self.assertEqual(self.scan(clip, "--csv", dest, "--force")[0], 2)
        self.assertEqual(dest.read_bytes(), b"previous")
        self.assertEqual(set(self.folder.iterdir()), {dest, clip})

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
    def test_real_ffmpeg_cfr_fixture(self):
        clip = self.folder / "cfr.mp4"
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

    def test_non_finite_pts_and_dts_treated_as_missing(self):
        packets = [
            {"pts_time": "nan", "dts_time": "0.000"},
            {"pts_time": "inf", "dts_time": "0.040"},
            {"pts_time": "-inf", "dts_time": "nan"},
            {"pts_time": "0.080"},
        ]
        result = analyze_timestamps(packets, {}, None, source="nonfinite.mp4")
        self.assertEqual(result["missing_pts"], 3)
        self.assertEqual(result["packet_count"], 3)
        self.assertIn("Used dts_time for 2, skipped 1", result["findings"][0]["detail"])

    def test_leading_dash_cfr_output_prefixed_with_dot_slash(self):
        packets = [{"pts_time": str(i / 25)} for i in range(60) if i != 30]
        result = analyze_timestamps(packets, {"r_frame_rate": "25/1"}, None, source="-weird.mp4")
        expected = "'./-weird_cfr.mp4'" if os.name == "nt" else "./-weird_cfr.mp4"
        self.assertTrue(result["suggested_cfr_command"].endswith(f" {expected}"))

    def test_terminal_next_steps_and_has_audio_distinction(self):
        clean_silent = analyze_timestamps(
            [{"pts_time": f"{i / 30:.6f}"} for i in range(30)],
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1"},
            None,
            source="silent.mp4",
        )
        clean_audio_no_dur = analyze_timestamps(
            [{"pts_time": f"{i / 30:.6f}"} for i in range(30)],
            {"r_frame_rate": "30/1", "avg_frame_rate": "30/1"},
            {},
            source="nodur.mp4",
        )
        term_clean = terminal([clean_silent, clean_audio_no_dur])
        self.assertIn("NEXT STEPS", term_clean)
        self.assertIn("Safe to edit directly", term_clean)
        self.assertIn("No audio stream detected.", term_clean)
        self.assertIn("Audio stream present; container start_time/duration unavailable.", term_clean)
        self.assertNotIn("-fps_mode", term_clean)

        html_clean = html_report([clean_silent, clean_audio_no_dur])
        self.assertIn("No audio stream detected.", html_clean)
        self.assertIn("Audio stream present; container start_time/duration unavailable.", html_clean)
        self.assertIn("overflow-x:auto", html_clean)
        self.assertIn("@media(max-width:640px)", html_clean)
        self.assertIn("@media print", html_clean)

        vfr = analyze_timestamps(
            [{"pts_time": t} for t in ("0", ".03", ".07", ".10", ".25")],
            {"r_frame_rate": "30/1"},
            None,
            source="obs.mp4",
        )
        term_vfr = terminal([vfr])
        self.assertIn("NEXT STEPS", term_vfr)
        self.assertIn("Premiere Pro / DaVinci Resolve", term_vfr)
        self.assertIn(vfr["suggested_cfr_command"], term_vfr)
        self.assertEqual(term_vfr.count(vfr["suggested_cfr_command"]), 1)

    def test_version_and_help_examples(self):
        for flag in ("-V", "--version"):
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
                main([flag])
            self.assertEqual(ctx.exception.code, 0)
            self.assertEqual(out.getvalue().strip(), f"video-timestamp-audit {__version__}")

        for argv in (["--help"], ["scan", "--help"]):
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                main(argv)
            self.assertEqual(ctx.exception.code, 0)
            help_text = out.getvalue()
            self.assertIn("Examples:", help_text)
            self.assertIn("screen recording.mp4", help_text)
            self.assertIn("--report timeline.html", help_text)
            self.assertIn("--json", help_text)

    @patch("video_timestamp_audit.probe.shutil.which", return_value=None)
    def test_missing_ffprobe_gives_install_guidance_without_breaking_json(self, which):
        clip = self.folder / "clip.mp4"
        clip.touch()
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(["scan", str(clip)])
        self.assertEqual(status, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("winget install Gyan.FFmpeg", err.getvalue())
        self.assertIn("brew install ffmpeg", err.getvalue())
        self.assertIn("apt install ffmpeg", err.getvalue())

        status, payload = self.scan(clip)
        self.assertEqual(status, 2)
        self.assertIn("winget install Gyan.FFmpeg", payload["error"])

    def test_missing_target_and_empty_folder_and_appledouble_skip(self):
        missing = self.folder / "does-not-exist.mp4"
        status, payload = self.scan(missing)
        self.assertEqual(status, 2)
        self.assertIn("Target not found", payload["error"])

        appledouble = self.folder / "._clip.mp4"
        appledouble.touch()
        status, payload = self.scan(self.folder)
        self.assertEqual(status, 2)
        self.assertIn("No video files found", payload["error"])

        real = self.folder / "clip.mp4"
        real.touch()
        streams = {"streams": [{"codec_type": "video", "index": 0, "r_frame_rate": "30/1"}]}
        packets = {"packets": [{"pts_time": f"{i / 30:.6f}"} for i in range(10)]}
        with patch("video_timestamp_audit.probe.shutil.which", return_value="ffprobe"), \
             patch("video_timestamp_audit.probe.subprocess.run", side_effect=[
                 subprocess.CompletedProcess([], 0, json.dumps(streams)),
                 subprocess.CompletedProcess([], 0, json.dumps(packets)),
             ]) as run:
            status, results = self.scan(self.folder)
        self.assertEqual(status, 0)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source"], str(real.resolve()))
        self.assertEqual(run.call_count, 2)

    @patch("video_timestamp_audit.probe.shutil.which", return_value="ffprobe")
    @patch("video_timestamp_audit.probe.subprocess.run")
    def test_ffprobe_timeout_bad_json_and_unreadable_stream(self, run, which):
        clip = self.folder / "broken.mp4"
        clip.touch()

        run.side_effect = subprocess.TimeoutExpired(cmd="ffprobe", timeout=60)
        with self.assertRaisesRegex(ValueError, "timed out"):
            probe_video(clip)

        run.side_effect = [subprocess.CompletedProcess([], 0, "{not json")]
        with self.assertRaisesRegex(ValueError, "unreadable JSON"):
            probe_video(clip)

        run.side_effect = [subprocess.CompletedProcess([], 1, "", "Invalid data found")]
        with self.assertRaisesRegex(ValueError, "Cannot read media metadata"):
            probe_video(clip)

        run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps({"streams": [{"codec_type": "audio"}]}))]
        with self.assertRaisesRegex(ValueError, "No readable video stream"):
            probe_video(clip)

    def test_directory_output_path_rejected_before_force_hint(self):
        clip = self.folder / "clip.mp4"
        clip.touch()
        out_dir = self.folder / "existing-dir"
        out_dir.mkdir()
        status, payload = self.scan(clip, "--report", out_dir)
        self.assertEqual(status, 2)
        self.assertIn("not a file", payload["error"])


if __name__ == "__main__":
    unittest.main()

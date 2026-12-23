"""FFprobe packet/stream timestamp extraction and pure-Python timing analysis."""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import json
import os
from pathlib import Path
import shlex
import shutil
import statistics
import subprocess

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts", ".mts"}
FrameSink = Callable[[str, int, float, float | None, bool], None]
CFR_SHELL = "PowerShell" if os.name == "nt" else "POSIX shell"
CFR_NOTE = f"Copy into {CFR_SHELL}. For FFmpeg <5.1, replace -fps_mode cfr with -vsync cfr."


def _quote_path(path: str) -> str:
    if os.name != "nt":
        return shlex.quote(path)
    # PowerShell also recognizes typographic single quotes as delimiters.
    return "'" + "".join(c * 2 if c in "'\u2018\u2019\u201a\u201b" else c for c in path) + "'"


def _cfr_command(source: str, fps: float) -> str:
    path = Path(source)
    output = path.with_name(path.stem + "_cfr.mp4")
    out_str = str(output)
    if out_str.startswith("-"):
        out_str = "./" + out_str
    return (
        f"ffmpeg -i {_quote_path(source)} -fps_mode cfr -r {max(1, round(fps))} "
        f"-c:v libx264 -crf 18 -c:a copy {_quote_path(out_str)}"
    )


def parse_rate(raw: str | None) -> float | None:
    if not raw or raw in ("0/0", "N/A"):
        return None
    try:
        val = float(Fraction(raw))
        return val if val > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def analyze_timestamps(
    raw_packets: list[dict],
    video_stream: dict,
    audio_stream: dict | None,
    *,
    source: str,
    gap_factor: float = 1.75,
    on_frame: FrameSink | None = None,
) -> dict:
    """Analyze packet timestamps in presentation order (B-frame reordering safe)."""
    pts_values: list[float] = []
    missing_pts = 0
    decode_reorders = 0
    prev_raw_pts: float | None = None

    for pkt in raw_packets:
        pts_raw = pkt.get("pts_time")
        dts_raw = pkt.get("dts_time")
        val: float | None = None
        if pts_raw not in (None, "N/A", ""):
            try:
                val = float(pts_raw)
            except ValueError:
                val = None
        if val is None:
            missing_pts += 1
            if dts_raw not in (None, "N/A", ""):
                try:
                    val = float(dts_raw)
                except ValueError:
                    val = None
        if val is None:
            continue
        if prev_raw_pts is not None and val < prev_raw_pts:
            # Normal with B-frames in decode order; counted for transparency, NOT flagged as error.
            decode_reorders += 1
        prev_raw_pts = val
        pts_values.append(val)

    pts_sorted = sorted(pts_values)
    deltas_ms: list[float] = []
    duplicate_pts: list[float] = []
    for i in range(1, len(pts_sorted)):
        d_ms = (pts_sorted[i] - pts_sorted[i - 1]) * 1000.0
        if d_ms <= 0.001:
            duplicate_pts.append(round(pts_sorted[i], 4))
        deltas_ms.append(d_ms)

    pos_deltas = [d for d in deltas_ms if d > 0.001]
    r_fps = parse_rate(video_stream.get("r_frame_rate"))
    avg_fps = parse_rate(video_stream.get("avg_frame_rate"))
    median_ms = statistics.median(pos_deltas) if pos_deltas else 0.0
    min_ms = min(pos_deltas) if pos_deltas else 0.0
    max_ms = max(pos_deltas) if pos_deltas else 0.0
    stdev_ms = statistics.pstdev(pos_deltas) if len(pos_deltas) > 1 else 0.0
    cv = (stdev_ms / median_ms) if median_ms > 0 else 0.0

    # Classify frame-rate regularity using relative deviation from median (ignores 29.97/23.976 rounding).
    variable_count = sum(1 for d in pos_deltas if abs(d - median_ms) / median_ms > 0.05) if median_ms > 0 else 0
    variable_pct = (100.0 * variable_count / len(pos_deltas)) if pos_deltas else 0.0
    if not pos_deltas or variable_pct <= 2.0:
        cadence = "CFR"
    elif variable_pct <= 15.0:
        cadence = "MILD_VFR"
    else:
        cadence = "HEAVY_VFR"

    gap_threshold_ms = median_ms * gap_factor if median_ms > 0 else 0.0
    gaps: list[dict] = []
    if on_frame is not None and pts_sorted:
        on_frame(source, 0, pts_sorted[0], None, False)
    for i, d_ms in enumerate(deltas_ms, start=1):
        spike = gap_threshold_ms > 0 and d_ms > gap_threshold_ms
        if on_frame is not None:
            on_frame(source, i, pts_sorted[i], d_ms, spike)
        if spike:
            gaps.append({
                "frame_index": i,
                "pts_s": round(pts_sorted[i - 1], 4),
                "gap_ms": round(d_ms, 2),
                "ratio": round(d_ms / median_ms, 2),
            })

    def _flt(d: dict | None, key: str) -> float | None:
        if not d or d.get(key) in (None, "N/A", ""):
            return None
        try:
            return float(d[key])
        except ValueError:
            return None

    v_start = _flt(video_stream, "start_time")
    v_dur = _flt(video_stream, "duration")
    a_start = _flt(audio_stream, "start_time")
    a_dur = _flt(audio_stream, "duration")
    av_offset = None
    if v_start is not None and a_start is not None and v_dur is not None and a_dur is not None:
        av_offset = {
            "start_delta_ms": round((a_start - v_start) * 1000.0, 2),
            "duration_delta_ms": round((a_dur - v_dur) * 1000.0, 2),
            "note": "Container timestamp offset only — does not prove perceptual lip-sync error.",
        }

    findings: list[dict] = []
    if missing_pts:
        skipped = len(raw_packets) - len(pts_values)
        detail = (f"{missing_pts} packet(s) missing pts_time. Used dts_time for "
                  f"{missing_pts - skipped}, skipped {skipped} without usable timestamps.")
        findings.append({"level": "WARN", "code": "missing_pts", "detail": detail})
    if duplicate_pts:
        findings.append({"level": "WARN", "code": "duplicate_pts", "detail": f"{len(duplicate_pts)} duplicate/non-increasing presentation timestamp(s)."})
    if cadence != "CFR":
        findings.append({"level": "WARN", "code": "vfr_detected", "detail": f"{cadence}: {variable_pct:.1f}% of frame intervals deviate >5% from median {median_ms:.2f} ms."})
    if gaps:
        findings.append({"level": "WARN", "code": "interval_spikes", "detail": f"{len(gaps)} frame gap spike(s) exceed {gap_factor:.2f}x median ({gap_threshold_ms:.2f} ms); max {max_ms:.2f} ms."})
    if av_offset and abs(av_offset["duration_delta_ms"]) > 100:
        findings.append({"level": "WARN", "code": "av_duration_delta", "detail": f"Audio/video container duration differs by {av_offset['duration_delta_ms']:+.1f} ms."})

    # Sample up to 600 points evenly for lightweight inline SVG plotting
    plot_points: list[dict] = []
    if deltas_ms:
        step = max(1, len(deltas_ms) // 600)
        for i in range(0, len(deltas_ms), step):
            chunk = deltas_ms[i : i + step]
            plot_points.append({
                "t": round(pts_sorted[i], 3),
                "ms": round(max(chunk), 2),
                "spike": max(chunk) > gap_threshold_ms if gap_threshold_ms > 0 else False,
            })

    command = None
    if cadence != "CFR" or gaps:
        command = _cfr_command(source, r_fps or 1000.0 / median_ms)

    return {
        "source": source,
        "suggested_cfr_command": command,
        "suggested_cfr_note": CFR_NOTE if command else None,
        "packet_count": len(pts_values),
        "decode_reorders_bframes": decode_reorders,
        "missing_pts": missing_pts,
        "duplicate_pts_count": len(duplicate_pts),
        "codec": video_stream.get("codec_name"),
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "r_frame_rate": video_stream.get("r_frame_rate"),
        "avg_frame_rate": video_stream.get("avg_frame_rate"),
        "declared_fps": round(r_fps, 3) if r_fps else None,
        "average_fps": round(avg_fps, 3) if avg_fps else None,
        "median_interval_ms": round(median_ms, 2),
        "median_fps": round(1000.0 / median_ms, 3) if median_ms > 0 else None,
        "min_interval_ms": round(min_ms, 2),
        "max_interval_ms": round(max_ms, 2),
        "cv": round(cv, 4),
        "variable_pct": round(variable_pct, 2),
        "cadence": cadence,
        "gap_threshold_ms": round(gap_threshold_ms, 2),
        "gaps": gaps[:100],
        "has_audio": audio_stream is not None,
        "av_offset": av_offset,
        "findings": findings,
        "plot_points": plot_points,
    }


def probe_video(path: Path, *, gap_factor: float = 1.75, on_frame: FrameSink | None = None) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise ValueError("ffprobe not found on PATH. Install FFmpeg to inspect media files.")
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError(f"file not found: {path}")

    try:
        streams_raw = subprocess.run(
            [ffprobe, "-v", "error", "-of", "json", "-show_streams", str(path)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"ffprobe timed out on {path.name}") from exc
    if streams_raw.returncode != 0:
        raise ValueError(f"ffprobe failed on {path.name}: {streams_raw.stderr.strip()[-500:]}")
    streams = json.loads(streams_raw.stdout).get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError(f"no video stream found in {path.name}")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    try:
        pkts_raw = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                f"{video['index']}",
                "-show_entries",
                "packet=pts_time,dts_time",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"ffprobe packet scan timed out on {path.name}") from exc
    if pkts_raw.returncode != 0:
        raise ValueError(f"ffprobe packet scan failed on {path.name}: {pkts_raw.stderr.strip()[-500:]}")
    packets = json.loads(pkts_raw.stdout).get("packets", [])
    return analyze_timestamps(packets, video, audio, source=str(path), gap_factor=gap_factor, on_frame=on_frame)

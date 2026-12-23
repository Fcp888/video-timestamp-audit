"""Pure-Python presentation-order timestamp analysis, cadence classification, and CFR guidance."""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
import math
import os
from pathlib import Path
import shlex
import statistics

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


def _parse_float(raw: object) -> float | None:
    if raw in (None, "N/A", ""):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def parse_rate(raw: str | None) -> float | None:
    if not raw or raw in ("0/0", "N/A"):
        return None
    try:
        val = float(Fraction(raw))
        return val if math.isfinite(val) and val > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def _extract_pts(raw_packets: list[dict]) -> tuple[list[float], int, int]:
    pts_values: list[float] = []
    missing_pts = 0
    decode_reorders = 0
    prev_raw_pts: float | None = None

    for pkt in raw_packets:
        val = _parse_float(pkt.get("pts_time"))
        if val is None:
            missing_pts += 1
            val = _parse_float(pkt.get("dts_time"))
        if val is None:
            continue
        if prev_raw_pts is not None and val < prev_raw_pts:
            # Normal with B-frames in decode order; counted for transparency, NOT flagged as error.
            decode_reorders += 1
        prev_raw_pts = val
        pts_values.append(val)
    return pts_values, missing_pts, decode_reorders


def _compute_av_offset(video_stream: dict, audio_stream: dict | None) -> dict | None:
    v_start = _parse_float(video_stream.get("start_time"))
    v_dur = _parse_float(video_stream.get("duration"))
    a_start = _parse_float(audio_stream.get("start_time")) if audio_stream else None
    a_dur = _parse_float(audio_stream.get("duration")) if audio_stream else None
    if None in (v_start, a_start, v_dur, a_dur):
        return None
    return {
        "start_delta_ms": round((a_start - v_start) * 1000.0, 2),
        "duration_delta_ms": round((a_dur - v_dur) * 1000.0, 2),
        "note": "Container timestamp offset only — does not prove perceptual lip-sync error.",
    }


def _classify_cadence(pos_deltas: list[float], median_ms: float) -> tuple[str, float]:
    if not pos_deltas or median_ms <= 0:
        return "CFR", 0.0
    # Relative deviation from median ignores standard 29.97/23.976 broadcast rounding.
    variable_count = sum(1 for d in pos_deltas if abs(d - median_ms) / median_ms > 0.05)
    variable_pct = 100.0 * variable_count / len(pos_deltas)
    if variable_pct <= 2.0:
        return "CFR", variable_pct
    if variable_pct <= 15.0:
        return "MILD_VFR", variable_pct
    return "HEAVY_VFR", variable_pct


def _build_findings(
    *,
    raw_packet_count: int,
    usable_packet_count: int,
    missing_pts: int,
    duplicate_count: int,
    cadence: str,
    variable_pct: float,
    median_ms: float,
    gap_count: int,
    gap_factor: float,
    gap_threshold_ms: float,
    max_ms: float,
    av_offset: dict | None,
) -> list[dict]:
    findings: list[dict] = []
    if missing_pts:
        skipped = raw_packet_count - usable_packet_count
        detail = (
            f"{missing_pts} packet(s) missing pts_time. Used dts_time for "
            f"{missing_pts - skipped}, skipped {skipped} without usable timestamps."
        )
        findings.append({"level": "WARN", "code": "missing_pts", "detail": detail})
    if duplicate_count:
        findings.append({
            "level": "WARN",
            "code": "duplicate_pts",
            "detail": f"{duplicate_count} duplicate/non-increasing presentation timestamp(s).",
        })
    if cadence != "CFR":
        findings.append({
            "level": "WARN",
            "code": "vfr_detected",
            "detail": f"{cadence}: {variable_pct:.1f}% of frame intervals deviate >5% from median {median_ms:.2f} ms.",
        })
    if gap_count:
        findings.append({
            "level": "WARN",
            "code": "interval_spikes",
            "detail": f"{gap_count} frame gap spike(s) exceed {gap_factor:.2f}x median ({gap_threshold_ms:.2f} ms); max {max_ms:.2f} ms.",
        })
    if av_offset and abs(av_offset["duration_delta_ms"]) > 100:
        findings.append({
            "level": "WARN",
            "code": "av_duration_delta",
            "detail": f"Audio/video container duration differs by {av_offset['duration_delta_ms']:+.1f} ms.",
        })
    return findings


def _sample_plot_points(pts_sorted: list[float], deltas_ms: list[float], gap_threshold_ms: float) -> list[dict]:
    # Sample up to 600 points evenly for lightweight inline SVG plotting.
    if not deltas_ms:
        return []
    step = max(1, len(deltas_ms) // 600)
    points: list[dict] = []
    for i in range(0, len(deltas_ms), step):
        peak = max(deltas_ms[i : i + step])
        points.append({
            "t": round(pts_sorted[i], 3),
            "ms": round(peak, 2),
            "spike": peak > gap_threshold_ms if gap_threshold_ms > 0 else False,
        })
    return points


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
    pts_values, missing_pts, decode_reorders = _extract_pts(raw_packets)
    pts_sorted = sorted(pts_values)
    deltas_ms: list[float] = []
    duplicate_count = 0
    for i in range(1, len(pts_sorted)):
        d_ms = (pts_sorted[i] - pts_sorted[i - 1]) * 1000.0
        if d_ms <= 0.001:
            duplicate_count += 1
        deltas_ms.append(d_ms)

    pos_deltas = [d for d in deltas_ms if d > 0.001]
    r_fps = parse_rate(video_stream.get("r_frame_rate"))
    avg_fps = parse_rate(video_stream.get("avg_frame_rate"))
    median_ms = statistics.median(pos_deltas) if pos_deltas else 0.0
    min_ms = min(pos_deltas) if pos_deltas else 0.0
    max_ms = max(pos_deltas) if pos_deltas else 0.0
    stdev_ms = statistics.pstdev(pos_deltas) if len(pos_deltas) > 1 else 0.0
    cv = (stdev_ms / median_ms) if median_ms > 0 else 0.0
    cadence, variable_pct = _classify_cadence(pos_deltas, median_ms)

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

    av_offset = _compute_av_offset(video_stream, audio_stream)
    findings = _build_findings(
        raw_packet_count=len(raw_packets),
        usable_packet_count=len(pts_values),
        missing_pts=missing_pts,
        duplicate_count=duplicate_count,
        cadence=cadence,
        variable_pct=variable_pct,
        median_ms=median_ms,
        gap_count=len(gaps),
        gap_factor=gap_factor,
        gap_threshold_ms=gap_threshold_ms,
        max_ms=max_ms,
        av_offset=av_offset,
    )
    command = _cfr_command(source, r_fps or 1000.0 / median_ms) if (cadence != "CFR" or gaps) else None

    return {
        "source": source,
        "suggested_cfr_command": command,
        "suggested_cfr_note": CFR_NOTE if command else None,
        "packet_count": len(pts_values),
        "decode_reorders_bframes": decode_reorders,
        "missing_pts": missing_pts,
        "duplicate_pts_count": duplicate_count,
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
        "plot_points": _sample_plot_points(pts_sorted, deltas_ms, gap_threshold_ms),
    }

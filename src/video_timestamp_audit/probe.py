"""FFprobe subprocess wrapper for reading stream metadata and packet timestamps."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

from .analysis import CFR_NOTE, CFR_SHELL, FrameSink, analyze_timestamps, parse_rate

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts", ".mts"}

FFPROBE_INSTALL_HINT = (
    "ffprobe not found on PATH. Install FFmpeg (includes ffprobe and ffmpeg), then reopen your terminal:\n"
    "  Windows : winget install Gyan.FFmpeg\n"
    "  macOS   : brew install ffmpeg\n"
    "  Ubuntu  : sudo apt install ffmpeg"
)

__all__ = [
    "CFR_NOTE",
    "CFR_SHELL",
    "FFPROBE_INSTALL_HINT",
    "FrameSink",
    "VIDEO_EXTENSIONS",
    "analyze_timestamps",
    "parse_rate",
    "probe_video",
]


def _run_ffprobe_json(
    ffprobe: str,
    args: list[str],
    *,
    path: Path,
    stage: str,
    timeout: int,
) -> dict:
    try:
        completed = subprocess.run(
            [ffprobe, "-v", "error", *args, str(path)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"ffprobe {stage} timed out on {path.name} after {timeout}s.") from exc
    except OSError as exc:
        raise ValueError(f"Unable to run ffprobe ({exc}).\n{FFPROBE_INSTALL_HINT}") from exc

    if completed.returncode != 0:
        detail = completed.stderr.strip()[-500:]
        suffix = f" Details: {detail}" if detail else ""
        raise ValueError(
            f"Cannot read {stage} from {path.name}. Check that the file is not corrupted, "
            f"incomplete, or still being recorded.{suffix}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"ffprobe returned unreadable JSON while reading {stage} from {path.name}. "
            "The file may be truncated or unsupported."
        ) from exc


def probe_video(path: Path, *, gap_factor: float = 1.75, on_frame: FrameSink | None = None) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise ValueError(FFPROBE_INSTALL_HINT)
    path = Path(path).resolve()
    if not path.exists():
        raise ValueError(f"File not found: {path} (check the path and wrap spaces in quotes).")
    if not path.is_file():
        raise ValueError(f"Not a file: {path} (expected a video file path, not a directory or special file).")

    streams = _run_ffprobe_json(
        ffprobe,
        ["-of", "json", "-show_streams"],
        path=path,
        stage="media metadata",
        timeout=60,
    ).get("streams", [])
    video = next(
        (s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    if not video:
        raise ValueError(
            f"No readable video stream found in {path.name} (it may be audio-only, cover art only, or unsupported)."
        )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    packets = _run_ffprobe_json(
        ffprobe,
        ["-select_streams", f"{video['index']}", "-show_entries", "packet=pts_time,dts_time", "-of", "json"],
        path=path,
        stage="video packet timestamps",
        timeout=120,
    ).get("packets", [])
    return analyze_timestamps(packets, video, audio, source=str(path), gap_factor=gap_factor, on_frame=on_frame)

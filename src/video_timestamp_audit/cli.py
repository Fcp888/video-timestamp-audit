"""CLI entrypoint for video-timestamp-audit."""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

from . import __version__
from .probe import VIDEO_EXTENSIONS, probe_video
from .report import html_report, terminal


def _check_outputs(files: list[Path], report: Path | None, frames: Path | None, force: bool) -> None:
    if report and frames and (
        report.resolve() == frames.resolve()
        or (report.exists() and frames.exists() and report.samefile(frames))
    ):
        raise ValueError("--report and --csv require different paths")
    for name, path in (("report", report), ("csv", frames)):
        if not path or not path.exists():
            continue
        if not force:
            raise ValueError(f"{name} already exists (use --force): {path}")
        if not path.is_file() or any(path.samefile(video) for video in files):
            raise ValueError(f"unsafe {name} output path: {path}")


def _scan_csv(files: list[Path], path: Path, gap_factor: float, force: bool) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Stage rows on disk so a failed folder scan leaves any previous export intact.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", newline="", dir=path.parent) as staged:
        writer = csv.writer(staged)
        writer.writerow(("source", "frame_index", "pts_time", "delta_ms", "is_spike"))

        def write_frame(source: str, index: int, pts: float, delta: float | None, spike: bool) -> None:
            writer.writerow((source, index, f"{pts:.6f}", "" if delta is None else f"{delta:.3f}", int(spike)))

        results = [probe_video(f, gap_factor=gap_factor, on_frame=write_frame) for f in files]
        staged.seek(0)
        with path.open("w" if force else "x", encoding="utf-8", newline="") as output:
            shutil.copyfileobj(staged, output)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="video-timestamp-audit",
        description="Audit video presentation timestamps, VFR cadence, interval spikes, and A/V track offsets using ffprobe.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan a video file or folder of videos")
    scan.add_argument("target", type=Path)
    scan.add_argument("--gap-factor", type=float, default=1.75, help="Flag intervals > factor * median (default 1.75)")
    scan.add_argument("--report", type=Path, help="Write standalone offline HTML SVG report")
    scan.add_argument("--csv", type=Path, help="Export all frame timestamps in presentation order")
    scan.add_argument("--force", action="store_true", help="Allow overwriting --report and --csv")
    scan.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.gap_factor) or args.gap_factor <= 1.0:
            raise ValueError("--gap-factor must be a finite number > 1.0")
        target = args.target
        if target.is_file():
            files = [target]
        elif target.is_dir():
            files = sorted(
                p for p in target.iterdir()
                if p.is_file() and not p.name.startswith("._") and p.suffix.lower() in VIDEO_EXTENSIONS
            )
        else:
            raise ValueError(f"target not found: {target}")
        if not files:
            raise ValueError(f"no video files found in {target}")

        _check_outputs(files, args.report, args.csv, args.force)
        if args.csv:
            results = _scan_csv(files, args.csv, args.gap_factor, args.force)
        else:
            results = [probe_video(f, gap_factor=args.gap_factor) for f in files]
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            with args.report.open("w" if args.force else "x", encoding="utf-8") as report:
                report.write(html_report(results))

        if args.json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            print(terminal(results))
        return 1 if any(r["findings"] for r in results) else 0
    except (ValueError, OSError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2

"""CLI entrypoint for video-timestamp-audit."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .probe import VIDEO_EXTENSIONS, probe_video
from .report import html_report, terminal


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
    scan.add_argument("--force", action="store_true", help="Allow overwriting --report")
    scan.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.gap_factor <= 1.0:
            raise ValueError("--gap-factor must be > 1.0")
        target = args.target
        if target.is_file():
            files = [target]
        elif target.is_dir():
            files = sorted(p for p in target.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)
        else:
            raise ValueError(f"target not found: {target}")
        if not files:
            raise ValueError(f"no video files found in {target}")

        results = [probe_video(f, gap_factor=args.gap_factor) for f in files]
        if args.report:
            if args.report.exists() and not args.force:
                raise ValueError(f"report already exists (use --force): {args.report}")
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(html_report(results), encoding="utf-8")

        if args.json:
            print(json.dumps(results, ensure_ascii=False, indent=2))
        else:
            print(terminal(results))
        return 1 if any(r["findings"] for r in results) else 0
    except (ValueError, OSError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2

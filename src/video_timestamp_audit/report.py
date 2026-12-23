"""Terminal output and standalone offline HTML SVG interval timeline report."""

from __future__ import annotations

from html import escape

_EDITOR_NOTES = (
    ("vfr_detected", "Variable frame rate (VFR) can cause audio drift and choppy scrubbing in Premiere Pro / DaVinci Resolve."),
    ("interval_spikes", "Frame-gap spikes usually mean dropped or stalled frames (common in OBS, game, or phone screen recordings)."),
    ("duplicate_pts", "Duplicate or non-increasing timestamps can confuse frame-accurate cuts and slow down editing timelines."),
    ("missing_pts", "Missing PTS timestamps forced fallback to DTS (or skipped packets); double-check playback around cuts."),
    ("av_duration_delta", "Container audio/video durations differ by >100 ms; verify lip sync in your editor before exporting."),
)


def _av_summary(r: dict) -> str:
    if r["av_offset"]:
        av = r["av_offset"]
        return f"start {av['start_delta_ms']:+.1f} ms · duration {av['duration_delta_ms']:+.1f} ms ({av['note']})"
    if r.get("has_audio"):
        return "Audio stream present; container start_time/duration unavailable."
    return "No audio stream detected."


def _next_steps(results: list[dict]) -> str:
    codes = {f["code"] for r in results for f in r["findings"]}
    if not codes:
        return (
            "NEXT STEPS\n"
            f"  Safe to edit directly: all {len(results)} clip(s) have uniform presentation timestamps "
            "and no interval spikes or major container drift."
        )

    lines = ["NEXT STEPS"]
    for code, explanation in _EDITOR_NOTES:
        if code in codes:
            lines.append(f"  - {explanation}")

    commands = [r for r in results if r.get("suggested_cfr_command")]
    if commands:
        note = commands[0]["suggested_cfr_note"]
        lines.append(
            f"  - Suggested CFR conversion (creates a new _cfr.mp4 copy; original stays untouched) · {note}"
        )
        for r in commands:
            lines.append(f"    {r['suggested_cfr_command']}")
        lines.append("    Need ffmpeg? Windows: winget install Gyan.FFmpeg | macOS: brew install ffmpeg | Ubuntu: sudo apt install ffmpeg")
    return "\n".join(lines)


def terminal(results: list[dict]) -> str:
    blocks: list[str] = []
    for r in results:
        lines = [
            f"VIDEO TIMESTAMP AUDIT   {r['source']}",
            f"  Stream : {r['codec']} {r['width']}x{r['height']} · r_fps={r['r_frame_rate']} avg_fps={r['avg_frame_rate']} · median={r['median_fps']} fps",
            f"  Cadence: {r['cadence']} ({r['variable_pct']:.1f}% >5% deviation) · packets={r['packet_count']} · B-frame reorders={r['decode_reorders_bframes']}",
            f"  Deltas : min={r['min_interval_ms']:.2f} ms · median={r['median_interval_ms']:.2f} ms · max={r['max_interval_ms']:.2f} ms",
            f"  A/V    : {_av_summary(r)}",
        ]
        for f in r["findings"]:
            lines.append(f"  [{f['level']}] {f['code']}: {f['detail']}")
        if not r["findings"]:
            lines.append("  [PASS] Uniform presentation timestamps; no interval spikes or track mismatch.")
        blocks.append("\n".join(lines))
    blocks.append(_next_steps(results))
    return "\n\n".join(blocks)


def _svg_chart(r: dict) -> str:
    pts = r["plot_points"]
    if not pts:
        return '<p class="muted">No packet intervals available to plot.</p>'
    w, h, pad_l, pad_r, pad_t, pad_b = 980, 210, 52, 20, 18, 28
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b
    max_ms = max(r["max_interval_ms"], r["gap_threshold_ms"] * 1.15, 1.0)
    t_min, t_max = pts[0]["t"], pts[-1]["t"]
    span = max(t_max - t_min, 0.001)

    def sx(t: float) -> float:
        return pad_l + ((t - t_min) / span) * iw

    def sy(ms: float) -> float:
        return pad_t + ih - (ms / max_ms) * ih

    med_y = sy(r["median_interval_ms"])
    thr_y = sy(r["gap_threshold_ms"])
    bars = []
    bar_w = max(2.0, min(14.0, iw / max(len(pts), 1) - 1))
    for p in pts:
        x = sx(p["t"])
        y = sy(p["ms"])
        color = "#f56565" if p["spike"] else "#4fd1c5"
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(1.5, pad_t + ih - y):.1f}" '
            f'rx="1.5" fill="{color}"><title>t={p["t"]:.3f}s · {p["ms"]:.2f} ms</title></rect>'
        )
    return (
        f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Frame presentation interval chart">'
        f'<line x1="{pad_l}" y1="{med_y:.1f}" x2="{w - pad_r}" y2="{med_y:.1f}" stroke="#68d391" stroke-dasharray="4 3" stroke-width="1"/>'
        f'<text x="{pad_l - 6}" y="{med_y + 4:.1f}" fill="#68d391" font-size="10" text-anchor="end">{r["median_interval_ms"]:.0f}ms</text>'
        f'<line x1="{pad_l}" y1="{thr_y:.1f}" x2="{w - pad_r}" y2="{thr_y:.1f}" stroke="#f6ad55" stroke-dasharray="4 3" stroke-width="1"/>'
        f'<text x="{w - pad_r}" y="{thr_y - 4:.1f}" fill="#f6ad55" font-size="10" text-anchor="end">Spike {r["gap_threshold_ms"]:.0f}ms</text>'
        + "".join(bars)
        + f'<text x="{pad_l}" y="{h - 8}" fill="#8fa3bf" font-size="10">{t_min:.2f}s</text>'
        f'<text x="{w - pad_r}" y="{h - 8}" fill="#8fa3bf" font-size="10" text-anchor="end">{t_max:.2f}s</text>'
        f'</svg>'
    )


def html_report(results: list[dict]) -> str:
    def e(v: object) -> str:
        return escape(str(v), quote=True)

    cards = []
    for r in results:
        badge_cls = "warn" if r["findings"] else "ok"
        gap_rows = "".join(
            f'<tr><td>#{g["frame_index"]}</td><td>{g["pts_s"]:.3f} s</td><td>{g["gap_ms"]:.2f} ms</td><td>{g["ratio"]:.2f}×</td></tr>'
            for g in r["gaps"][:30]
        )
        gaps_html = (
            '<div class="scroll"><table><thead><tr><th>Frame</th><th>Gap start</th><th>Interval</th><th>vs median</th></tr></thead>'
            f'<tbody>{gap_rows}</tbody></table></div>'
            if gap_rows
            else '<p class="ok-line">No interval spikes above threshold.</p>'
        )
        suggestion = ""
        if r.get("suggested_cfr_command"):
            suggestion = (
                '<h3>Suggested CFR conversion</h3>'
                f'<pre><code>{e(r["suggested_cfr_command"])}</code></pre>'
                f'<div class="muted">{e(r["suggested_cfr_note"])}</div>'
            )
        cards.append(
            f'<section class="card">'
            f'<div class="head"><h2><code>{e(r["source"])}</code></h2><span class="badge {badge_cls}">{e(r["cadence"])}</span></div>'
            f'<p class="muted">{e(r["codec"])} · {r["width"]}×{r["height"]} · declared {e(r["r_frame_rate"])} · '
            f'median {r["median_fps"]} fps ({r["median_interval_ms"]:.2f} ms) · max {r["max_interval_ms"]:.2f} ms · '
            f'B-frame decode reorders ignored: {r["decode_reorders_bframes"]}</p>'
            f'{_svg_chart(r)}<p class="muted">A/V offset: {e(_av_summary(r))}</p>{gaps_html}{suggestion}'
            f'</section>'
        )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Video Timestamp Audit · Timeline Report</title>
<style>
:root{{color-scheme:dark;--bg:#0c1220;--card:#141d2e;--line:#25334a;--fg:#e8eef8;--muted:#93a6c2}}
*{{box-sizing:border-box}}
body{{margin:0;padding:28px 32px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,sans-serif}}
header,main,footer{{max-width:1100px;margin:0 auto}}
.kicker{{color:#4fd1c5;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}}
h1{{margin:6px 0 4px;font-size:26px}}
.muted{{color:var(--muted);font-size:13px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-top:16px}}
.head{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}}
h2{{margin:0;font-size:16px;overflow-wrap:anywhere}}
h3{{margin:18px 0 6px;font-size:14px}}
pre{{margin:0 0 6px;padding:12px;background:#0f1727;color:#81e6d9;border-radius:8px;white-space:pre-wrap;overflow-wrap:anywhere;user-select:all}}
.badge{{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:700}}
.badge.ok{{background:rgba(104,211,145,.16);color:#9ae6b4}}
.badge.warn{{background:rgba(246,173,85,.18);color:#fbd38d}}
svg{{width:100%;height:auto;margin:10px 0;background:#0f1727;border-radius:8px;border:1px solid var(--line)}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}}
th,td{{text-align:left;padding:7px 10px;border-top:1px solid var(--line)}}
th{{color:var(--muted);border-top:none}}
.ok-line{{color:#9ae6b4;font-size:13px}}
.scroll{{overflow-x:auto}}
@media(max-width:640px){{body{{padding:16px 14px}}}}
@media print{{body{{background:#fff;color:#111;padding:12px}}.card{{background:#fff;border-color:#ccc}}pre{{background:#f4f6f8;color:#111}}svg{{background:#fff;border-color:#ccc}}}}
</style>
</head>
<body>
<header>
  <div class="kicker">video-timestamp-audit · offline report</div>
  <h1>Presentation Timestamp Timeline</h1>
  <p class="muted">Sorted in presentation order (pts_time) so normal B-frame decode reordering is never flagged as corruption. Zero external requests.</p>
</header>
<main>{"".join(cards)}</main>
<footer><p class="muted">Generated locally with ffprobe packet metadata. Paths may be private — review before sharing.</p></footer>
</body>
</html>
"""

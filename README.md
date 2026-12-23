# video-timestamp-audit

[![CI](https://github.com/Fcp888/video-timestamp-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/Fcp888/video-timestamp-audit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Spot hidden Variable Frame Rate (VFR), dropped-frame interval spikes, and A/V container offsets before editing.** Reads FFprobe packet metadata in **presentation order** (`pts_time`) so normal B-frame decode reordering is never misreported as corruption. Generates a standalone offline HTML report with an inline SVG interval timeline. Zero Python runtime dependencies.

**导入剪辑软件前一键排查伪 30fps（VFR）、异常卡顿间隔与音视频容器时长偏差。** 按显示时间顺序（`pts_time`）分析，绝不把正常 B 帧解码重排误判为坏帧；输出零外链离线 HTML 时间轴 SVG 图。

[English](#english) · [中文说明](#中文说明) · [MIT](LICENSE)

![video-timestamp-audit offline SVG frame-interval timeline](docs/report.png)

## English

### Quick start

Requires Python 3.10+ and `ffprobe` on PATH:

```sh
python -m pip install .
video-timestamp-audit scan clip.mp4 --report timeline.html
video-timestamp-audit scan ./footage --gap-factor 1.75 --json
```

Exit codes: `0` = uniform CFR with no findings, `1` = VFR / spikes / duplicate PTS / A/V delta flagged, `2` = CLI or `ffprobe` error.

### What it measures (and does not claim)

- **B-frame safe**: Sorts packet `pts_time` into display order before computing frame deltas. Normal decode-order jumps are counted for transparency and ignored as defects.
- **Cadence & spikes**: Classifies `CFR` vs `MILD_VFR` vs `HEAVY_VFR` by share of intervals deviating >5% from the median (avoids false positives on 23.976/29.97 fps broadcast rates), and pinpoints every frame interval exceeding `--gap-factor × median`.
- **Honest A/V metric**: Reports container `start_time` and `duration` deltas only — never claims to prove perceptual lip-sync error.

## 中文说明

```powershell
python -m pip install .
video-timestamp-audit scan .\录屏.mp4 --report 时间轴.html
```

- **不误判 B 帧**：先按 `pts_time` 排序还原显示顺序，再统计帧间隔；无须完整解码像素，大文件扫描很快。
- **区分 VFR 与偶发卡顿**：相对中位数的偏离比例区分 `CFR` / `MILD_VFR` / `HEAVY_VFR`，并在 SVG 柱状图中标红所有超过 `--gap-factor × 中位间隔` 的异常跳帧。
- **诚实提示音画偏移**：仅报告容器层轨道起止时长差，不声称已证明口型不同步。退出码 `0` 正常、`1` 有异常、`2` 参数或 `ffprobe` 错误。

## Development / 测试

```sh
python -m unittest discover -s tests -v
```

CI runs pure-Python tests on Ubuntu & Windows across Python 3.10–3.13; the real FFmpeg/B-frame integration test runs automatically wherever `ffmpeg` and `ffprobe` are installed.

[MIT](LICENSE) © Fcp888

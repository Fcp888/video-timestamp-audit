# video-timestamp-audit

[![CI](https://github.com/Fcp888/video-timestamp-audit/actions/workflows/ci.yml/badge.svg)](https://github.com/Fcp888/video-timestamp-audit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)

**Spot variable frame rate (VFR), long frame intervals and A/V track offsets before editing.** Inspect the offline SVG timeline or export every timestamp to CSV. When cadence varies or intervals spike, v0.2.0 suggests an FFmpeg command for a constant frame rate (CFR) copy. Zero third-party Python runtime dependencies.

**剪辑前排查可变帧率（VFR）、帧间隔尖峰与音视频轨道偏移。** v0.2.0 支持离线 HTML 时间轴和逐帧 CSV 导出。检测到 VFR 或间隔尖峰时，还会给出可复制的 FFmpeg 恒定帧率（CFR）转换命令。无需第三方 Python 运行时依赖。

[English](#english) · [中文说明](#中文说明) · [MIT](LICENSE)

![video-timestamp-audit offline SVG frame-interval timeline](docs/report.png)

## English

### Quick start

Use Python 3.10+ with `ffprobe` on PATH. Only conversion requires `ffmpeg`.

```sh
python -m pip install .
video-timestamp-audit scan clip.mp4 --report timeline.html --csv frames.csv
video-timestamp-audit scan ./footage --gap-factor 1.75 --csv batch.csv --json
```

Exit code `0` means no findings, `1` means the scan completed with findings and `2` means an input, output or probe error.

### Frame CSV

`--csv <path>` writes one UTF-8 file for the scan, with standard CSV quoting. Existing CSV and HTML files require `--force`. Use distinct paths for inputs and outputs.

```csv
source,frame_index,pts_time,delta_ms,is_spike
"/video/take, 1.mp4",0,0.000000,,0
"/video/take, 1.mp4",1,0.033367,33.367,0
"/video/take, 1.mp4",2,0.133467,100.100,1
```

Indexes restart at zero for each source in presentation order. Times are in seconds. Missing PTS triggers a warning and falls back to DTS. Packets missing both are skipped. The first delta is blank. A `1` marks the frame **after** a gap greater than `--gap-factor × median`. CSV includes all usable timestamps, even beyond the JSON summary’s first 100 gaps.

### Suggested CFR conversion

VFR **or** a spike triggers a command in the terminal and HTML. With `--json`, read `suggested_cfr_command` and `suggested_cfr_note` (both `null` otherwise). Copy it into PowerShell on Windows or a POSIX shell on macOS/Linux. The scanner never runs it.

```sh
ffmpeg -i 'take 1.mov' -fps_mode cfr -r 30 -c:v libx264 -crf 18 -c:a copy 'take 1_cfr.mp4'
```

The target is the nearest integer to the nominal rate (`r_frame_rate`), falling back to the median-derived rate. Check it against your timeline before encoding. FFmpeg may drop or duplicate frames. The command copies audio, which must be MP4-compatible. For FFmpeg <5.1 replace [`-fps_mode cfr`](https://ffmpeg.org/ffmpeg.html#Advanced-options) with `-vsync cfr`.

### What it measures (and does not claim)

- **B-frame safe**: Sorts packet `pts_time` into display order before computing frame deltas. Normal decode-order jumps are counted for transparency and ignored as defects.
- **Cadence & spikes**: Classifies `CFR` vs `MILD_VFR` vs `HEAVY_VFR` by share of intervals deviating >5% from the median (avoids false positives on 23.976/29.97 fps broadcast rates), and pinpoints every frame interval exceeding `--gap-factor × median`.
- **Honest A/V metric**: Reports container `start_time` and `duration` deltas only — never claims to prove perceptual lip-sync error.

## 中文说明

需要 Python 3.10+，并将 `ffprobe` 加入 PATH。只有执行转换命令时才需要 `ffmpeg`。

```powershell
python -m pip install .
video-timestamp-audit scan .\录屏.mp4 --report 时间轴.html --csv 逐帧.csv
video-timestamp-audit scan .\素材 --gap-factor 1.75 --csv 汇总.csv --json
```

- **逐帧 CSV**　`--csv <路径>` 将单个视频或整个目录的结果写入一个 UTF-8 文件，自动转义逗号和引号。覆盖已有 CSV 或 HTML 需加 `--force`，输入与各输出须使用不同路径。
- **字段含义**　`source` 为源文件路径，`frame_index` 按显示顺序从 0 开始，每个视频重新计数。`pts_time` 单位为秒，缺失时告警并回退到 `dts_time`，两者都缺失则跳过。`delta_ms` 是与上一帧的间隔，首帧留空。`is_spike=1` 标记长间隔之后的那一帧。CSV 保留全部有效时间戳，JSON 最多列出前 100 个尖峰。
- **转换建议**　检测到 VFR 或单个间隔尖峰时，终端和 HTML 会显示命令。JSON 的 `suggested_cfr_command` 和 `suggested_cfr_note` 分别提供命令与说明，无需建议时均为 `null`。Windows 使用 PowerShell，macOS/Linux 使用 POSIX shell。工具不会自动转码。
- **转换参数**　优先将标称帧率四舍五入为整数，缺失时按帧间隔中位数推算。执行前核对目标帧率和 MP4 音频兼容性。FFmpeg 可能补帧或丢帧，音频直接复制，输出为同目录的 `原名_cfr.mp4`。低于 5.1 的 FFmpeg 请将 `-fps_mode cfr` 换为 `-vsync cfr`。
- **不误判 B 帧**：先按 `pts_time` 排序还原显示顺序，再统计帧间隔；无须完整解码像素，大文件扫描很快。
- **区分 VFR 与偶发卡顿**：相对中位数的偏离比例区分 `CFR` / `MILD_VFR` / `HEAVY_VFR`，并在 SVG 柱状图中标红所有超过 `--gap-factor × 中位间隔` 的异常跳帧。
- **诚实提示音画偏移**：仅报告容器层轨道起止时长差，不声称已证明口型不同步。退出码 `0` 正常、`1` 有异常、`2` 参数或 `ffprobe` 错误。

## Development / 测试

```sh
python -m unittest discover -s tests -v
python -m unittest -v
```

CI runs pure-Python tests on Ubuntu & Windows across Python 3.10–3.13; the real FFmpeg/B-frame integration test runs automatically wherever `ffmpeg` and `ffprobe` are installed.

[MIT](LICENSE) © Fcp888

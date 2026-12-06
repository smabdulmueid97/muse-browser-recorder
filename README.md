# Muse Browser Recorder

Records a Chromium browser running in Muse's workspace — video and audio
together — at up to 4K (3840×2160), and saves the result in common video and
audio formats.

## What it records

The recorder starts its own Chromium on a virtual 4K screen (Xvfb), routes the
browser's sound through a PulseAudio null sink, and captures both with ffmpeg.
Chromium's DevTools port (CDP, `127.0.0.1:9222`) stays open during recording,
so Muse can navigate and drive the page while it records.

Note: Muse's cloud browser sessions do not expose a video feed that code can
record. This tool records the browser running in the workspace, which Muse
controls directly.

## Setup (for Muse)

```bash
git clone <this-repo-url>
cd muse-browser-recorder
./setup.sh
```

`setup.sh` installs ffmpeg, Xvfb and PulseAudio, downloads Chrome for Testing
if no Chromium is present, then runs `record.py --check` to verify every
piece. A healthy setup ends with `ALL CHECKS PASSED`.

## Record

```bash
# 30 seconds of a page, default 4K MP4 + MP3 audio
./record.sh --url https://example.com --duration 30

# WebM video + WAV audio, 60 seconds
./record.sh --url https://example.com --duration 60 --format webm --audio-format wav

# Record until stopped (Ctrl+C), custom name and folder
./record.sh --url https://example.com --name my-video --out ~/recordings
```

Files land in `recordings/` by default: `<name>.mp4` and `<name>.mp3`.

## Formats

- Video: `mp4` (default), `mkv`, `webm`, `mov`, `avi`
- Audio (extracted from the same recording): `mp3` (default), `wav`, `m4a`,
  `flac`, `ogg`, or `none`

Recording is captured first as H.264 + AAC in an MKV intermediate, so MP4/MOV
output is a fast stream copy with no quality loss. WebM and AVI re-encode;
WebM (VP9) at 4K is slow on small machines.

## Options

| Option | Default | Meaning |
|---|---|---|
| `--url` | `about:blank` | Page to open and record |
| `--duration` | `0` | Seconds to record; `0` records until stopped |
| `--wait` | `3` | Seconds to wait after load before recording |
| `--width` / `--height` | `3840` / `2160` | Capture size (4K) |
| `--fps` | `30` | Capture frame rate |
| `--crf` | `18` | H.264 quality (lower = better, bigger file) |
| `--format` | `mp4` | Output video format |
| `--audio-format` | `mp3` | Extracted audio format |
| `--out` | `recordings` | Output directory |
| `--name` | timestamp | Output file base name |
| `--cdp-port` | `9222` | Chromium DevTools port |
| `--keep-intermediate` | off | Keep the raw MKV capture too |
| `--check` | — | Verify the setup and exit |

## Driving the page while recording

While a recording runs, Chromium answers DevTools requests on
`http://127.0.0.1:9222`. For example, open a new tab:

```bash
curl -X PUT "http://127.0.0.1:9222/json/new?https://example.com"
```

## Test page

`test/test.html` shows moving graphics and plays a test tone, so both the
video and audio tracks can be verified:

```bash
./record.sh --url "file://$PWD/test/test.html" --duration 6 --name test
```

## Requirements

Ubuntu/Debian Linux with Python 3. `setup.sh` handles the rest. 4K capture is
CPU-heavy; on a small machine lower `--fps` or the capture size if frames drop.

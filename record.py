#!/usr/bin/env python3
"""Record a Chromium browser running in this workspace, with audio, at up to 4K.

Pipeline: Xvfb (virtual 4K screen) + PulseAudio null sink (browser audio)
+ Chromium (kiosk, CDP port open) + ffmpeg x11grab/pulse capture.

The recording is captured to an intermediate MKV (H.264 + AAC), then converted
to the requested video format, and the audio track is extracted to the
requested audio format.

Supported video formats: mp4, mkv, webm, mov, avi
Supported audio formats: mp3, wav, m4a, flac, ogg, none

Usage:
  python3 record.py --url https://example.com --duration 30
  python3 record.py --url https://example.com --format webm --audio-format wav
  python3 record.py --check
"""

import argparse
import json
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

VIDEO_FORMATS = ["mp4", "mkv", "webm", "mov", "avi"]
AUDIO_FORMATS = ["mp3", "wav", "m4a", "flac", "ogg", "none"]
SINK_NAME = "muse_rec"


def log(msg):
    print(f"[recorder] {msg}", flush=True)


def find_chrome():
    env = os.environ.get("CHROME_BIN")
    if env and Path(env).exists():
        return env
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    candidates = [
        Path("/opt/muse-browser-recorder/chrome-for-testing/chrome-linux64/chrome"),
        Path.home() / ".cache/muse-browser-recorder/chrome-for-testing/chrome-linux64/chrome",
        Path(__file__).resolve().parent / ".chrome/chrome-linux64/chrome",
        Path("/tmp/muse-browser-recorder/chrome-for-testing/chrome-linux64/chrome"),
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


class Session:
    """Holds the Xvfb / PulseAudio / Chromium / ffmpeg processes for one run."""

    def __init__(self, width, height, cdp_port):
        self.width = width
        self.height = height
        self.cdp_port = cdp_port
        self.display = None
        self.procs = []
        self.ffmpeg = None
        self.stop_requested = False

        # PulseAudio and Chromium refuse to run well as root, so when we are
        # root we run them as "nobody" with a private home/runtime dir.
        self.as_root = os.geteuid() == 0
        if self.as_root:
            self.base = Path("/tmp/muse-browser-recorder")
            self.home = self.base / "home"
            self.runtime = self.base / "runtime"
            self.profile = self.base / "profile"
            self.work = self.base / "work"
            nobody = pwd.getpwnam("nobody")
            for d in (self.base, self.home, self.runtime, self.profile, self.work):
                d.mkdir(parents=True, exist_ok=True)
                os.chown(d, nobody.pw_uid, nobody.pw_gid)
            os.chmod(self.runtime, 0o700)
            self.prefix = ["runuser", "-u", "nobody", "--", "env",
                           f"HOME={self.home}",
                           f"XDG_RUNTIME_DIR={self.runtime}",
                           f"PULSE_SERVER=unix:{self.runtime}/pulse/native",
                           f"PULSE_SINK={SINK_NAME}"]
        else:
            self.base = Path("/tmp/muse-browser-recorder")
            self.work = self.base / "work"
            self.profile = self.base / "profile"
            self.work.mkdir(parents=True, exist_ok=True)
            self.profile.mkdir(parents=True, exist_ok=True)
            self.prefix = []

    def env(self):
        e = dict(os.environ)
        if self.display is not None:
            e["DISPLAY"] = f":{self.display}"
        if self.as_root:
            e["HOME"] = str(self.home)
            e["XDG_RUNTIME_DIR"] = str(self.runtime)
            e["PULSE_SERVER"] = f"unix:{self.runtime}/pulse/native"
        return e

    def run_as_user(self, cmd, **kw):
        return subprocess.run(self.prefix + cmd, env=self.env(), **kw)

    def popen_as_user(self, cmd, **kw):
        return subprocess.Popen(self.prefix + cmd, env=self.env(), **kw)

    # -- Xvfb -------------------------------------------------------------
    def start_xvfb(self):
        for n in range(99, 130):
            if not Path(f"/tmp/.X{n}-lock").exists():
                self.display = n
                break
        if self.display is None:
            raise RuntimeError("no free X display number")
        cmd = ["Xvfb", f":{self.display}", "-screen", "0",
               f"{self.width}x{self.height}x24", "-ac",
               "+extension", "GLX", "+render", "-noreset"]
        log(f"starting Xvfb on :{self.display} at {self.width}x{self.height}")
        self.procs.append(subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        sock = Path(f"/tmp/.X11-unix/X{self.display}")
        for _ in range(100):
            if sock.exists():
                return
            time.sleep(0.1)
        raise RuntimeError("Xvfb did not start")

    # -- PulseAudio -------------------------------------------------------
    def start_pulse(self):
        log("starting PulseAudio with a null sink for browser audio")
        self.procs.append(self.popen_as_user(
            ["pulseaudio", "--exit-idle-time=-1", "--log-target=stderr"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(100):
            r = self.run_as_user(["pactl", "info"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            if r.returncode == 0:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("PulseAudio did not start")
        sinks = self.run_as_user(["pactl", "list", "short", "sinks"],
                                 capture_output=True, text=True)
        if SINK_NAME not in sinks.stdout:
            self.run_as_user(
                ["pactl", "load-module", "module-null-sink",
                 f"sink_name={SINK_NAME}",
                 "sink_properties=device.description=MuseRecorder"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.run_as_user(["pactl", "set-default-sink", SINK_NAME],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # -- Chromium ---------------------------------------------------------
    def start_chrome(self, chrome, url):
        log(f"launching Chromium: {url}")
        args = [
            chrome,
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--use-angle=swiftshader",
            "--no-first-run",
            "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required",
            f"--window-size={self.width},{self.height}",
            "--window-position=0,0",
            "--kiosk",
            f"--remote-debugging-port={self.cdp_port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self.profile}",
            url,
        ]
        self.procs.append(self.popen_as_user(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for _ in range(150):
            try:
                with socket.create_connection(("127.0.0.1", self.cdp_port), 0.2):
                    log(f"Chromium CDP ready on 127.0.0.1:{self.cdp_port}")
                    return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("Chromium did not start")

    # -- ffmpeg -----------------------------------------------------------
    def start_ffmpeg(self, fps, crf, intermediate):
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning", "-y",
            "-f", "x11grab",
            "-video_size", f"{self.width}x{self.height}",
            "-framerate", str(fps),
            "-draw_mouse", "1",
            "-i", f":{self.display}",
            "-f", "pulse", "-i", f"{SINK_NAME}.monitor",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-crf", str(crf), "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            str(intermediate),
        ]
        log(f"recording to {intermediate}")
        self.ffmpeg = self.popen_as_user(
            cmd, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return self.ffmpeg

    def stop_ffmpeg(self):
        if self.ffmpeg and self.ffmpeg.poll() is None:
            try:
                self.ffmpeg.stdin.write(b"q")
                self.ffmpeg.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            try:
                self.ffmpeg.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.ffmpeg.terminate()
                self.ffmpeg.wait(timeout=10)

    def shutdown(self):
        self.stop_ffmpeg()
        for p in reversed(self.procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()


def convert_video(intermediate, out_path, fmt):
    if fmt == "mkv":
        shutil.move(str(intermediate), str(out_path))
        return
    if fmt in ("mp4", "mov"):
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(intermediate), "-c", "copy",
               "-movflags", "+faststart", str(out_path)]
    elif fmt == "webm":
        log("WebM needs a VP9 re-encode; at 4K this can take a while")
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(intermediate),
               "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "30", "-row-mt", "1",
               "-c:a", "libopus", "-b:a", "160k", str(out_path)]
    elif fmt == "avi":
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(intermediate),
               "-c:v", "mpeg4", "-q:v", "3",
               "-c:a", "libmp3lame", "-b:a", "192k", str(out_path)]
    else:
        raise ValueError(f"unsupported video format: {fmt}")
    subprocess.run(cmd, check=True)


def extract_audio(intermediate, out_path, fmt):
    codecs = {
        "mp3": ["-c:a", "libmp3lame", "-b:a", "320k"],
        "wav": ["-c:a", "pcm_s16le"],
        "m4a": ["-c:a", "copy"],
        "flac": ["-c:a", "flac"],
        "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    }
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(intermediate), "-vn"] + codecs[fmt] + [str(out_path)]
    subprocess.run(cmd, check=True)


def probe(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,r_frame_rate",
         "-show_entries", "format=duration,size", "-of", "json", str(path)],
        capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return json.loads(r.stdout)


def check():
    ok = True

    def report(name, passed, detail=""):
        nonlocal ok
        print(f"{'PASS' if passed else 'FAIL'}  {name}  {detail}")
        ok = ok and passed

    ffmpeg = shutil.which("ffmpeg")
    report("ffmpeg", bool(ffmpeg), ffmpeg or "missing - run ./setup.sh")
    if ffmpeg:
        enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                             capture_output=True, text=True).stdout
        for codec in ("libx264", "libvpx-vp9", "libmp3lame", "aac",
                      "flac", "libvorbis", "libopus", "mpeg4"):
            report(f"encoder {codec}", codec in enc)
        dev = subprocess.run(["ffmpeg", "-hide_banner", "-devices"],
                             capture_output=True, text=True).stdout
        report("capture x11grab", "x11grab" in dev)
        report("capture pulse", "pulse" in dev)
    report("ffprobe", bool(shutil.which("ffprobe")))
    report("Xvfb", bool(shutil.which("Xvfb")))
    report("pulseaudio", bool(shutil.which("pulseaudio")))
    report("pactl", bool(shutil.which("pactl")))
    chrome = find_chrome()
    report("chromium", bool(chrome), chrome or "missing - run ./setup.sh")
    if chrome:
        v = subprocess.run([chrome, "--version"], capture_output=True, text=True)
        report("chromium runs", v.returncode == 0, v.stdout.strip())
    print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED - run ./setup.sh")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="Record the workspace Chromium browser with audio.")
    ap.add_argument("--url", default="about:blank", help="page to open and record")
    ap.add_argument("--duration", type=float, default=0,
                    help="seconds to record; 0 = until Ctrl+C / stop signal")
    ap.add_argument("--wait", type=float, default=3,
                    help="seconds to wait after page load before recording")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--width", type=int, default=3840)
    ap.add_argument("--height", type=int, default=2160)
    ap.add_argument("--crf", type=int, default=18, help="x264 quality (lower = better)")
    ap.add_argument("--format", default="mp4", choices=VIDEO_FORMATS,
                    help="output video format")
    ap.add_argument("--audio-format", default="mp3", choices=AUDIO_FORMATS,
                    help="extracted audio format, or none")
    ap.add_argument("--out", default="recordings", help="output directory")
    ap.add_argument("--name", default=None, help="output file base name")
    ap.add_argument("--cdp-port", type=int, default=9222)
    ap.add_argument("--keep-intermediate", action="store_true")
    ap.add_argument("--check", action="store_true", help="verify setup and exit")
    args = ap.parse_args()

    if args.check:
        return check()

    chrome = find_chrome()
    if not chrome:
        print("Chromium not found. Run ./setup.sh first.", file=sys.stderr)
        return 1
    for tool in ("ffmpeg", "ffprobe", "Xvfb", "pulseaudio", "pactl"):
        if not shutil.which(tool):
            print(f"{tool} not found. Run ./setup.sh first.", file=sys.stderr)
            return 1

    name = args.name or time.strftime("muse-recording-%Y%m%d-%H%M%S")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    video_out = out_dir / f"{name}.{args.format}"
    audio_out = out_dir / f"{name}.{args.audio_format}" if args.audio_format != "none" else None

    session = Session(args.width, args.height, args.cdp_port)

    def on_signal(signum, frame):
        session.stop_requested = True
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    intermediate = session.work / f"{name}.intermediate.mkv"
    url = args.url
    if url.startswith("file://"):
        # Chromium may run as an unprivileged user that cannot read files
        # under the caller's home directory, so stage local files first.
        src = Path(unquote(urlparse(url).path))
        if src.exists():
            staged = session.work / src.name
            shutil.copyfile(src, staged)
            os.chmod(staged, 0o644)
            if session.as_root:
                nobody = pwd.getpwnam("nobody")
                os.chown(staged, nobody.pw_uid, nobody.pw_gid)
            url = staged.as_uri()
    try:
        session.start_xvfb()
        session.start_pulse()
        session.start_chrome(chrome, url)
        if args.wait > 0:
            time.sleep(args.wait)
        session.start_ffmpeg(args.fps, args.crf, intermediate)
        started = time.time()
        while not session.stop_requested:
            if session.ffmpeg.poll() is not None:
                raise RuntimeError("ffmpeg stopped unexpectedly")
            if args.duration > 0 and time.time() - started >= args.duration:
                break
            time.sleep(0.2)
        log("stopping recording")
        session.stop_ffmpeg()
    finally:
        session.shutdown()

    if not intermediate.exists() or intermediate.stat().st_size == 0:
        print("Recording failed: no output captured.", file=sys.stderr)
        return 1

    if audio_out:
        extract_audio(intermediate, audio_out, args.audio_format)
        log(f"audio saved: {audio_out}")
    convert_video(intermediate, video_out, args.format)
    log(f"video saved: {video_out}")
    if args.keep_intermediate and intermediate.exists():
        kept = out_dir / intermediate.name
        shutil.move(str(intermediate), str(kept))
        log(f"intermediate kept: {kept}")
    elif intermediate.exists():
        intermediate.unlink()

    info = probe(video_out)
    if info:
        streams = info.get("streams", [])
        v = next((s for s in streams if s.get("codec_type") == "video"), {})
        a = next((s for s in streams if s.get("codec_type") == "audio"), {})
        fmt = info.get("format", {})
        log(f"verified: {v.get('width')}x{v.get('height')} {v.get('codec_name')} "
            f"@ {v.get('r_frame_rate')} fps, audio {a.get('codec_name')}, "
            f"duration {fmt.get('duration')}s, size {fmt.get('size')} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())

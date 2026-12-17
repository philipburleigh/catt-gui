"""A small window for casting local media to a Chromecast, built on catt."""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import DND_FILES, TkinterDnD

VIDEO_SUFFIXES = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi"}
AUDIO_SUFFIXES = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg"}
MEDIA_SUFFIXES = VIDEO_SUFFIXES | AUDIO_SUFFIXES
SUBTITLE_SUFFIXES = {".srt", ".vtt"}

# What every Chromecast plays, including 1080p-only models.
CHROMECAST_CONTAINER_SUFFIXES = {".mp4", ".m4v", ".webm"}
CHROMECAST_VIDEO_CODECS = {"h264", "vp8"}
CHROMECAST_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis", "flac"}
CHROMECAST_PIXEL_FORMATS = {"yuv420p", "yuvj420p"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
MAX_WIDTH_PX = 1920
MAX_HEIGHT_PX = 1080
CONVERTED_SUFFIX = "-chromecast.mp4"

# 4K models also play HEVC, VP9 and HDR. Model names come from `catt scan`; the 4K Chromecast with
# Google TV and the old 1080p Chromecasts both just say "Chromecast", so those stay "unknown".
FOUR_K_MODEL_NAMES = ("chromecast ultra", "google tv streamer")
HD_ONLY_MODEL_NAMES = ("chromecast hd",)
CHROMECAST_4K_VIDEO_CODECS = CHROMECAST_VIDEO_CODECS | {"hevc", "vp9"}
MAX_4K_WIDTH_PX = 3840
MAX_4K_HEIGHT_PX = 2160

# Apps opened from Finder get a minimal PATH, so also look where Homebrew installs.
HOMEBREW_BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin"]
FFMPEG_DOWNLOAD_URL = "https://ffmpeg.org/download.html"

SKIP_SECONDS = 30
VOLUME_STEP = 10
STATUS_POLL_MS = 2000
RESULT_POLL_MS = 100
CATT_TIMEOUT_S = 30
PROBE_TIMEOUT_S = 60
NO_PLAYBACK_WARNING_S = 20
DROP_HINT = "Drop a video here\nor click to choose one"
RUN_CATT_FLAG = "--run-catt"


def find_catt_command() -> list[str] | None:
    """How to run catt: the bundled app runs itself in catt mode; otherwise find the catt script."""
    if getattr(sys, "frozen", False):
        return [sys.executable, RUN_CATT_FLAG]
    candidates = [Path(sys.executable).with_name("catt"), shutil.which("catt"), Path.home() / ".local/bin/catt"]
    return next(([str(c)] for c in candidates if c and Path(c).is_file()), None)


def get_search_path() -> str:
    return os.pathsep.join([os.environ.get("PATH", ""), *HOMEBREW_BIN_DIRS])


def find_tool(name: str) -> str | None:
    return shutil.which(name, path=get_search_path())


def parse_devices(scan_output: str) -> dict[str, str]:
    """Model by device name. `catt scan` prints lines like '192.168.0.179 - Living Room - Google Inc. Chromecast'."""
    model_by_name = {}
    for line in scan_output.splitlines():
        parts = line.strip().split(" - ")
        if len(parts) >= 3:
            model_by_name[" - ".join(parts[1:-1])] = parts[-1]
    return model_by_name


def get_device_resolution(model: str) -> str:
    """'4k', '1080p', or 'unknown' when the model name doesn't say."""
    model = model.lower()
    if any(name in model for name in FOUR_K_MODEL_NAMES):
        return "4k"
    if any(name in model for name in HD_ONLY_MODEL_NAMES):
        return "1080p"
    return "unknown"


def parse_status(status_output: str) -> dict[str, str]:
    """`catt status` prints 'Key: value' lines."""
    status = {}
    for line in status_output.splitlines():
        key, separator, value = line.partition(": ")
        if separator:
            status[key.strip()] = value.strip()
    return status


def get_progress_percent(status: dict[str, str]) -> int:
    match = re.search(r"\((\d+)%\)", status.get("Time", ""))
    return int(match.group(1)) if match else 0


# ---- checking and converting media ----------------------------------------------


def probe_media(ffprobe: str, path: Path) -> dict | None:
    command = [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    return json.loads(completed.stdout) if completed.returncode == 0 else None


def find_stream(probe: dict, codec_type: str) -> dict | None:
    """The first real stream of a type; cover art counts as a video stream, so skip it."""
    return next(
        (s for s in probe.get("streams", []) if s.get("codec_type") == codec_type and not s.get("disposition", {}).get("attached_pic")),
        None,
    )


def get_video_problems(video: dict, is_4k_device: bool = False) -> list[str]:
    problems = []
    codecs = CHROMECAST_4K_VIDEO_CODECS if is_4k_device else CHROMECAST_VIDEO_CODECS
    if video.get("codec_name") not in codecs:
        problems.append(f"uses {video.get('codec_name', 'unknown').upper()} video")
    if is_4k_device:
        if video.get("width", 0) > MAX_4K_WIDTH_PX or video.get("height", 0) > MAX_4K_HEIGHT_PX:
            problems.append("is larger than 4K")
        return problems
    if video.get("width", 0) > MAX_WIDTH_PX or video.get("height", 0) > MAX_HEIGHT_PX:
        problems.append("is larger than 1080p")
    if video.get("color_transfer") in HDR_TRANSFERS:
        problems.append("is HDR")
    elif video.get("pix_fmt", "yuv420p") not in CHROMECAST_PIXEL_FORMATS:
        problems.append("uses 10-bit colour")
    return problems


def get_audio_problems(audio: dict) -> list[str]:
    if audio.get("codec_name") in CHROMECAST_AUDIO_CODECS:
        return []
    return [f"has {audio.get('codec_name', 'unknown').upper()} audio"]


def get_conversion_reasons(path: Path, probe: dict, is_4k_device: bool = False) -> list[str]:
    """Why a video may not play on a Chromecast; empty when it should play."""
    video, audio = find_stream(probe, "video"), find_stream(probe, "audio")
    reasons = [] if path.suffix.lower() in CHROMECAST_CONTAINER_SUFFIXES else [f"is a {path.suffix.lower()} file"]
    reasons += get_video_problems(video, is_4k_device) if video else []
    reasons += get_audio_problems(audio) if audio else []
    return reasons


def get_converted_path(source: Path) -> Path:
    return source.with_name(source.stem + CONVERTED_SUFFIX)


def build_convert_command(ffmpeg: str, source: Path, target: Path, probe: dict, platform: str, is_4k_device: bool = False) -> list[str]:
    """An ffmpeg command for an MP4 the Chromecast plays, re-encoding only the streams that need it.

    A 4K device keeps 4K/HEVC/HDR video as it is; any video that does need re-encoding becomes 1080p H.264.
    """
    video, audio = find_stream(probe, "video"), find_stream(probe, "audio")
    input_args, video_args = [], ["-c:v", "copy"]
    if video and get_video_problems(video, is_4k_device):
        width_px = min(int(video.get("width") or MAX_WIDTH_PX), MAX_WIDTH_PX)
        if platform == "darwin":
            # VideoToolbox decodes, scales and maps HDR to normal colour on the GPU.
            input_args = ["-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld"]
            video_args = [
                "-vf", f"scale_vt=w={width_px}:h=-2:color_matrix=bt709:color_primaries=bt709:color_transfer=bt709",
                "-c:v", "h264_videotoolbox", "-b:v", "6M", "-profile:v", "high",
            ]
        else:
            # ponytail: no HDR tone mapping off macOS, so HDR looks washed out there; add zscale+tonemap if anyone needs it.
            video_args = ["-vf", f"scale={width_px}:-2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    audio_args = ["-c:a", "aac", "-ac", "2", "-b:a", "192k"] if audio and get_audio_problems(audio) else ["-c:a", "copy"]
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-y",
        *input_args, "-i", str(source),
        "-map", "0:v:0?", "-map", "0:a:0?", *video_args, *audio_args,
        "-sn", "-movflags", "+faststart", str(target),
    ]


def join_reasons(reasons: list[str]) -> str:
    return reasons[0] if len(reasons) == 1 else ", ".join(reasons[:-1]) + " and " + reasons[-1]


class App:
    def __init__(self, root: tk.Tk, catt_command: list[str]):
        self.root = root
        self.catt_command = catt_command
        self.media_path: Path | None = None
        self.subtitle_path: Path | None = None
        self.cast_device = ""
        self.cast_process: subprocess.Popen | None = None
        self.cast_output: list[str] = []
        self.cast_started_at = 0.0
        self.has_warned_no_playback = False
        self.is_status_pending = False
        self.is_muted = False
        self.is_checking_media = False
        self.checked_media: tuple[Path, bool] | None = None  # (video, is_4k_device) last checked
        self.model_by_device_name: dict[str, str] = {}
        self.is_scanning = False
        self.task_process: subprocess.Popen | None = None  # ffmpeg converting, or Homebrew installing ffmpeg
        self.task_title = ""
        self.is_cancelling_task = False
        self.partial_path: Path | None = None
        self.results: queue.Queue = queue.Queue()

        self.build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.drain_results()
        self.scan_devices()

    # ---- layout -------------------------------------------------------------

    def build_ui(self) -> None:
        self.root.title("Cast")
        self.root.minsize(460, 0)
        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)

        self.drop_zone = tk.Label(main, text=DROP_HINT, relief="groove", borderwidth=2, height=6, cursor="hand2", wraplength=400)
        self.drop_zone.pack(fill="x")
        self.drop_zone.bind("<Button-1>", lambda _event: self.choose_media())
        self.drop_zone.drop_target_register(DND_FILES)
        self.drop_zone.dnd_bind("<<Drop>>", self.on_drop)

        subtitle_row = ttk.Frame(main)
        subtitle_row.pack(fill="x", pady=(12, 0))
        ttk.Label(subtitle_row, text="Subtitles:").pack(side="left")
        self.subtitle_label = ttk.Label(subtitle_row, text="none")
        self.subtitle_label.pack(side="left", padx=6)
        self.remove_subtitles_button = ttk.Button(subtitle_row, text="Remove", command=self.remove_subtitles)
        self.remove_subtitles_button.pack(side="right")
        self.add_subtitles_button = ttk.Button(subtitle_row, text="Add…", command=self.choose_subtitles)
        self.add_subtitles_button.pack(side="right")

        device_row = ttk.Frame(main)
        device_row.pack(fill="x", pady=(12, 0))
        ttk.Label(device_row, text="Cast to:").pack(side="left")
        self.device_box = ttk.Combobox(device_row, state="readonly")
        self.device_box.pack(side="left", fill="x", expand=True, padx=6)
        self.device_box.bind("<<ComboboxSelected>>", lambda _event: self.on_device_changed())
        self.refresh_button = ttk.Button(device_row, text="Refresh", command=self.scan_devices)
        self.refresh_button.pack(side="right")

        self.cast_button = ttk.Button(main, text="Cast", command=self.start_cast)
        self.cast_button.pack(fill="x", pady=(16, 0))

        self.message_label = ttk.Label(main, text="", wraplength=420)
        self.message_label.pack(fill="x", pady=(8, 0))

        self.task_frame = ttk.Frame(main)
        self.task_label = ttk.Label(self.task_frame, text="")
        self.task_label.pack(fill="x")
        task_row = ttk.Frame(self.task_frame)
        task_row.pack(fill="x", pady=(4, 0))
        ttk.Button(task_row, text="Cancel", command=self.cancel_task).pack(side="right")
        self.task_bar = ttk.Progressbar(task_row, maximum=100)
        self.task_bar.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.controls = ttk.Frame(main)
        self.status_label = ttk.Label(self.controls, text="Starting…")
        self.status_label.pack(fill="x")
        self.progress_bar = ttk.Progressbar(self.controls, maximum=100)
        self.progress_bar.pack(fill="x", pady=(4, 8))
        transport_row = ttk.Frame(self.controls)
        transport_row.pack(fill="x")
        volume_row = ttk.Frame(self.controls)
        volume_row.pack(fill="x", pady=(6, 0))
        for row, buttons in (
            (transport_row, [
                (f"⏪ {SKIP_SECONDS}s", lambda: self.send("rewind", str(SKIP_SECONDS))),
                ("Play / Pause", lambda: self.send("play_toggle")),
                (f"{SKIP_SECONDS}s ⏩", lambda: self.send("ffwd", str(SKIP_SECONDS))),
                ("Stop", self.stop_cast),
            ]),
            (volume_row, [
                ("Volume −", lambda: self.send("volumedown", str(VOLUME_STEP))),
                ("Volume +", lambda: self.send("volumeup", str(VOLUME_STEP))),
                ("Mute", self.toggle_mute),
            ]),
        ):
            for text, command in buttons:
                ttk.Button(row, text=text, command=command).pack(side="left", fill="x", expand=True)

        self.refresh_widgets()

    def refresh_widgets(self) -> None:
        is_casting = self.cast_process is not None
        is_working = self.task_process is not None or self.is_checking_media
        has_device = bool(self.device_box.get()) and self.device_box.get() in self.device_box["values"]

        def set_enabled(widget, is_enabled: bool) -> None:
            widget.state(["!disabled"] if is_enabled else ["disabled"])

        set_enabled(self.add_subtitles_button, self.media_path is not None and not is_casting)
        set_enabled(self.remove_subtitles_button, self.subtitle_path is not None and not is_casting)
        set_enabled(self.refresh_button, not is_casting)
        set_enabled(self.device_box, not is_casting)
        set_enabled(self.cast_button, self.media_path is not None and has_device and not is_casting and not is_working)
        self.device_box.state(["readonly"])

        self.drop_zone.config(text=f"🎬  {self.media_path.name}\n\n(drop or click to change)" if self.media_path else DROP_HINT)
        self.subtitle_label.config(text=self.subtitle_path.name if self.subtitle_path else "none")
        for frame, is_shown in ((self.task_frame, self.task_process is not None), (self.controls, is_casting)):
            if is_shown:
                frame.pack(fill="x", pady=(12, 0))
            else:
                frame.pack_forget()

    def show_message(self, text: str) -> None:
        self.message_label.config(text=text)

    # ---- choosing files -----------------------------------------------------

    def can_change_media(self) -> bool:
        return self.cast_process is None and self.task_process is None

    def on_drop(self, event) -> None:
        self.accept_paths(self.root.tk.splitlist(event.data))

    def choose_media(self) -> None:
        if not self.can_change_media():
            return
        patterns = " ".join(f"*{suffix}" for suffix in sorted(MEDIA_SUFFIXES))
        path = filedialog.askopenfilename(title="Choose a video", filetypes=[("Media", patterns), ("All files", "*")])
        if path:
            self.accept_paths([path])

    def choose_subtitles(self) -> None:
        patterns = " ".join(f"*{suffix}" for suffix in sorted(SUBTITLE_SUFFIXES))
        initial_dir = self.media_path.parent if self.media_path else None
        path = filedialog.askopenfilename(title="Choose subtitles", initialdir=initial_dir, filetypes=[("Subtitles", patterns)])
        if path:
            self.accept_paths([path])

    def accept_paths(self, paths) -> None:
        if not self.can_change_media():
            return
        self.show_message("")
        new_media_path = new_subtitle_path = None
        for path in map(Path, paths):
            suffix = path.suffix.lower()
            if suffix in MEDIA_SUFFIXES:
                new_media_path = path
            elif suffix in SUBTITLE_SUFFIXES:
                new_subtitle_path = path
            else:
                self.show_message(f"Can't cast {path.name}: unsupported file type.")
        if new_media_path:
            self.media_path = new_media_path
            self.subtitle_path = None  # subtitles belong to the previous video
        if new_subtitle_path:
            if self.media_path:
                self.subtitle_path = new_subtitle_path
            else:
                self.show_message("Choose a video first, then add subtitles.")
        self.refresh_widgets()
        if new_media_path:
            self.check_media()

    def remove_subtitles(self) -> None:
        self.subtitle_path = None
        self.refresh_widgets()

    # ---- checking and converting ---------------------------------------------

    def get_device_resolution(self) -> str:
        return get_device_resolution(self.model_by_device_name.get(self.device_box.get(), ""))

    def is_4k_device(self) -> bool:
        return self.get_device_resolution() == "4k"

    def on_device_changed(self) -> None:
        """A 4K device plays more, so check the video again when the device changes what it can play."""
        self.refresh_widgets()
        if self.media_path and self.can_change_media() and not self.is_checking_media and self.checked_media != (self.media_path, self.is_4k_device()):
            self.check_media()

    def check_media(self) -> None:
        source = self.media_path
        if source.suffix.lower() not in VIDEO_SUFFIXES or source.name.endswith(CONVERTED_SUFFIX):
            return
        if self.is_scanning:
            self.show_message("Finding your Chromecast before checking the video…")
            return  # on_scan_done checks it, knowing what the device plays
        is_4k_device = self.is_4k_device()
        self.checked_media = (source, is_4k_device)
        ffprobe = find_tool("ffprobe")
        if not ffprobe:
            # Without ffprobe only the file type tells us anything.
            if source.suffix.lower() not in CHROMECAST_CONTAINER_SUFFIXES:
                self.offer_conversion(source, [f"is a {source.suffix.lower()} file"])
            return
        self.is_checking_media = True
        self.show_message("Checking whether this video plays on a Chromecast…")
        self.refresh_widgets()

        def work() -> None:
            self.post(self.on_media_checked, source, probe_media(ffprobe, source), is_4k_device)

        threading.Thread(target=work, daemon=True).start()

    def on_media_checked(self, source: Path, probe: dict | None, is_4k_device: bool) -> None:
        self.is_checking_media = False
        self.refresh_widgets()
        if source != self.media_path:
            return
        if probe is None:
            self.show_message("Couldn't read this video, so it may not play.")
            return
        reasons = get_conversion_reasons(source, probe, is_4k_device)
        if reasons:
            self.offer_conversion(source, reasons)
        else:
            self.show_message("Ready to cast.")
        self.on_device_changed()  # the device may have changed during the check

    def offer_conversion(self, source: Path, reasons: list[str]) -> None:
        target = get_converted_path(source)
        if target.exists():
            self.use_converted(source, target, f"Using the converted copy, {target.name}.")
            return
        resolution = self.get_device_resolution()
        device_text = {"4k": "a 4K Chromecast", "1080p": "your Chromecast"}.get(resolution, "every Chromecast")
        question = (
            f"{source.name} {join_reasons(reasons)}, so it may not play on {device_text}.\n\n"
            "Convert it to an MP4 that will play? This takes a few minutes, and the original file is kept."
        )
        if resolution == "unknown":
            question += "\n\nIf your Chromecast supports 4K, choose No to try the original first."
        if messagebox.askyesno("Convert video?", question, parent=self.root):
            self.ensure_ffmpeg(lambda: self.start_conversion(source))
        else:
            self.show_message("Casting the original. If the TV stays black, choose the file again to convert it.")

    def ensure_ffmpeg(self, then) -> None:
        if find_tool("ffmpeg") and find_tool("ffprobe"):
            then()
            return
        brew = find_tool("brew")
        if not brew:
            message = "Converting needs ffmpeg, a free video tool, and it isn't installed.\n\nOpen the ffmpeg download page?"
            if messagebox.askyesno("ffmpeg needed", message, parent=self.root):
                webbrowser.open(FFMPEG_DOWNLOAD_URL)
            return
        message = "Converting needs ffmpeg, a free video tool. Install it now with Homebrew? This can take a few minutes."
        if not messagebox.askyesno("Install ffmpeg?", message, parent=self.root):
            return

        def on_installed(is_ok: bool, is_cancelled: bool, error: str) -> None:
            if is_ok:
                then()
            elif not is_cancelled:
                self.show_message(f"Couldn't install ffmpeg: {error}")

        self.start_task("Installing ffmpeg…", [brew, "install", "ffmpeg"], on_installed)

    def start_conversion(self, source: Path) -> None:
        probe = probe_media(find_tool("ffprobe"), source)
        if probe is None:
            self.show_message("Couldn't read this video, so it can't be converted.")
            return
        target = get_converted_path(source)
        self.partial_path = target.with_name(target.stem + ".part.mp4")
        command = build_convert_command(find_tool("ffmpeg"), source, self.partial_path, probe, sys.platform, self.is_4k_device())

        def on_converted(is_ok: bool, is_cancelled: bool, error: str) -> None:
            if is_ok:
                self.partial_path.replace(target)
                self.use_converted(source, target, "Converted. Ready to cast.")
            else:
                self.partial_path.unlink(missing_ok=True)
                self.show_message("Conversion cancelled." if is_cancelled else f"Conversion failed: {error}")
            self.partial_path = None

        duration_s = float(probe.get("format", {}).get("duration") or 0)
        self.start_task(f"Converting {source.name}…", command, on_converted, duration_s)

    def use_converted(self, source: Path, target: Path, message: str) -> None:
        if self.media_path == source:
            self.media_path = target  # same film, so keep its subtitles
        self.show_message(message)
        self.refresh_widgets()

    # ---- long-running tasks (ffmpeg, Homebrew) ----------------------------------

    def start_task(self, title: str, command: list[str], on_done, duration_s: float = 0.0) -> None:
        """Run a long command with a progress bar; on_done(is_ok, is_cancelled, error) runs on the UI thread."""
        environment = {**os.environ, "PATH": get_search_path()}
        self.task_process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=environment)
        self.task_title = title
        self.is_cancelling_task = False
        self.task_label.config(text=title)
        if duration_s:
            self.task_bar.config(mode="determinate", value=0)
        else:
            self.task_bar.config(mode="indeterminate")
            self.task_bar.start()
        self.show_message("")
        self.refresh_widgets()
        threading.Thread(target=self.follow_task, args=(self.task_process, duration_s, on_done), daemon=True).start()

    def follow_task(self, process: subprocess.Popen, duration_s: float, on_done) -> None:
        last_line = ""
        for line in process.stdout:
            line = line.strip()
            if line.startswith("out_time_us=") and duration_s:
                time_us = line.partition("=")[2]
                if time_us.isdigit():
                    self.post(self.on_task_progress, int(time_us) / 1e6 / duration_s * 100)
            elif line and not re.match(r"^\w+=", line):  # skip ffmpeg's other progress fields
                last_line = line
        process.wait()
        self.post(self.on_task_done, process.returncode == 0, last_line, on_done)

    def on_task_progress(self, percent: float) -> None:
        self.task_bar["value"] = min(percent, 100)
        self.task_label.config(text=f"{self.task_title} {min(percent, 100):.0f}%")

    def on_task_done(self, is_ok: bool, last_line: str, on_done) -> None:
        self.task_bar.stop()
        self.task_process = None
        self.refresh_widgets()
        on_done(is_ok, self.is_cancelling_task, last_line or "unknown error")

    def cancel_task(self) -> None:
        if self.task_process:
            self.is_cancelling_task = True
            self.task_process.terminate()

    # ---- running catt ---------------------------------------------------------

    def post(self, callback, *args) -> None:
        """Run callback(*args) on the UI thread; safe to call from worker threads."""
        self.results.put((callback, args))

    def run_catt(self, args: list[str], on_done=None) -> None:
        """Run a short catt command off the UI thread; on_done(is_ok, output) runs on the UI thread."""
        def work() -> None:
            try:
                completed = subprocess.run([*self.catt_command, *args], capture_output=True, text=True, timeout=CATT_TIMEOUT_S)
                result = (completed.returncode == 0, completed.stdout + completed.stderr)
            except subprocess.TimeoutExpired:
                result = (False, f"catt {args[-1]} timed out")
            if on_done:
                self.post(on_done, *result)

        threading.Thread(target=work, daemon=True).start()

    def drain_results(self) -> None:
        while not self.results.empty():
            callback, args = self.results.get_nowait()
            callback(*args)
        self.root.after(RESULT_POLL_MS, self.drain_results)

    def send(self, command: str, *args: str, on_done=None) -> None:
        self.run_catt(["-d", self.cast_device, command, *args], on_done)

    def scan_devices(self) -> None:
        self.is_scanning = True
        self.refresh_button.state(["disabled"])
        self.device_box.set("Searching for devices…")
        self.run_catt(["scan"], self.on_scan_done)

    def on_scan_done(self, is_ok: bool, output: str) -> None:
        self.is_scanning = False
        self.model_by_device_name = parse_devices(output) if is_ok else {}
        names = list(self.model_by_device_name)
        previous_name = self.device_box.get()
        self.device_box["values"] = names
        self.device_box.set(previous_name if previous_name in names else (names[0] if names else ""))
        if not names:
            self.show_message("No Chromecasts found. Check that this Mac is on the same Wi‑Fi, then press Refresh.")
        self.on_device_changed()

    # ---- casting --------------------------------------------------------------

    def start_cast(self) -> None:
        self.cast_device = self.device_box.get()
        subtitle_args = ["-s", str(self.subtitle_path)] if self.subtitle_path else []
        command = [*self.catt_command, "-d", self.cast_device, "cast", *subtitle_args, str(self.media_path)]
        # catt keeps running while it serves the file to the Chromecast.
        self.cast_process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if sys.platform == "darwin":
            subprocess.Popen(["caffeinate", "-i", "-w", str(self.cast_process.pid)])
        self.cast_output = []
        threading.Thread(target=self.collect_cast_output, args=(self.cast_process,), daemon=True).start()
        self.cast_started_at = time.monotonic()
        self.has_warned_no_playback = False
        self.is_status_pending = False
        self.status_label.config(text=f"Starting on {self.cast_device}…")
        self.progress_bar["value"] = 0
        self.show_message("")
        self.refresh_widgets()
        self.root.after(STATUS_POLL_MS, self.poll_status)

    def collect_cast_output(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            self.cast_output.append(line.strip())

    def poll_status(self) -> None:
        if not self.cast_process:
            return
        if self.cast_process.poll() is not None:
            self.on_cast_ended()
            return
        if not self.is_status_pending:
            self.is_status_pending = True
            self.send("status", on_done=self.on_status)
        self.root.after(STATUS_POLL_MS, self.poll_status)

    def on_status(self, is_ok: bool, output: str) -> None:
        self.is_status_pending = False
        if not self.cast_process:
            return
        status = parse_status(output) if is_ok else {}
        self.is_muted = status.get("Volume muted") == "True"
        volume_text = f"Volume {status.get('Volume', '?')}%" + (" (muted)" if self.is_muted else "")
        if "Time" in status:
            state = status.get("State", "").replace("_", " ").capitalize()
            self.status_label.config(text=f"{state} · {status['Time'].split(' (')[0]} · {volume_text}")
            self.progress_bar["value"] = get_progress_percent(status)
            self.show_message("")
        elif time.monotonic() - self.cast_started_at > NO_PLAYBACK_WARNING_S:
            self.status_label.config(text=f"Waiting for {self.cast_device}… · {volume_text}")
            if not self.has_warned_no_playback:
                self.has_warned_no_playback = True
                self.offer_conversion_after_no_playback()

    def offer_conversion_after_no_playback(self) -> None:
        source = self.media_path
        if source.name.endswith(CONVERTED_SUFFIX) or source.suffix.lower() not in VIDEO_SUFFIXES:
            self.show_message("The Chromecast hasn't started playing. Check that the TV is on, then stop and cast again.")
            return
        question = "The Chromecast hasn't started playing. It may not support this video's format.\n\nStop casting and convert the video?"
        if messagebox.askyesno("Not playing?", question, parent=self.root):
            self.stop_cast()
            self.ensure_ffmpeg(lambda: self.start_conversion(source))

    def stop_cast(self) -> None:
        self.send("stop", on_done=lambda *_: self.end_cast_process())

    def end_cast_process(self) -> None:
        if self.cast_process and self.cast_process.poll() is None:
            self.cast_process.terminate()

    def on_cast_ended(self) -> None:
        exit_code = self.cast_process.returncode
        self.cast_process = None
        if exit_code not in (0, -15) and self.cast_output:
            self.show_message(f"catt stopped: {self.cast_output[-1]}")
        self.refresh_widgets()

    def toggle_mute(self) -> None:
        self.is_muted = not self.is_muted
        self.send("volumemute", str(self.is_muted))

    def close(self) -> None:
        if self.cast_process:
            subprocess.run([*self.catt_command, "-d", self.cast_device, "stop"], capture_output=True, timeout=CATT_TIMEOUT_S)
            self.end_cast_process()
        if self.task_process:
            self.task_process.terminate()
            self.task_process.wait()
            if self.partial_path:
                self.partial_path.unlink(missing_ok=True)
        self.root.destroy()


def main() -> None:
    if sys.argv[1:2] == [RUN_CATT_FLAG]:
        # The bundled app has no separate catt script, so it runs catt itself.
        from catt.cli import main as run_catt

        sys.argv = ["catt", *sys.argv[2:]]
        run_catt()
        return

    root = TkinterDnD.Tk()
    catt_command = find_catt_command()
    if not catt_command:
        root.withdraw()
        messagebox.showerror("Cast", "catt isn't installed. Install it with: pipx install catt")
        return
    App(root, catt_command)
    root.mainloop()


if __name__ == "__main__":
    main()

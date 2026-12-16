"""A small window for casting local media to a Chromecast, built on catt."""

from __future__ import annotations

import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from tkinterdnd2 import DND_FILES, TkinterDnD

MEDIA_SUFFIXES = {".mp4", ".m4v", ".mkv", ".webm", ".mov", ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg"}
SUBTITLE_SUFFIXES = {".srt", ".vtt"}
SKIP_SECONDS = 30
VOLUME_STEP = 10
STATUS_POLL_MS = 2000
RESULT_POLL_MS = 100
CATT_TIMEOUT_S = 30
NO_PLAYBACK_WARNING_S = 20
DROP_HINT = "Drop a video here\nor click to choose one"
RUN_CATT_FLAG = "--run-catt"


def find_catt_command() -> list[str] | None:
    """How to run catt: the bundled app runs itself in catt mode; otherwise find the catt script."""
    if getattr(sys, "frozen", False):
        return [sys.executable, RUN_CATT_FLAG]
    candidates = [Path(sys.executable).with_name("catt"), shutil.which("catt"), Path.home() / ".local/bin/catt"]
    return next(([str(c)] for c in candidates if c and Path(c).is_file()), None)


def parse_device_names(scan_output: str) -> list[str]:
    """`catt scan` prints lines like '192.168.0.179 - Living Room - Google Inc. Chromecast'."""
    names = []
    for line in scan_output.splitlines():
        parts = line.strip().split(" - ")
        if len(parts) >= 3:
            names.append(" - ".join(parts[1:-1]))
    return names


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
        self.is_status_pending = False
        self.is_muted = False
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
        self.device_box.bind("<<ComboboxSelected>>", lambda _event: self.refresh_widgets())
        self.refresh_button = ttk.Button(device_row, text="Refresh", command=self.scan_devices)
        self.refresh_button.pack(side="right")

        self.cast_button = ttk.Button(main, text="Cast", command=self.start_cast)
        self.cast_button.pack(fill="x", pady=(16, 0))

        self.message_label = ttk.Label(main, text="", wraplength=420)
        self.message_label.pack(fill="x", pady=(8, 0))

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
        has_device = bool(self.device_box.get()) and self.device_box.get() in self.device_box["values"]

        def set_enabled(widget, is_enabled: bool) -> None:
            widget.state(["!disabled"] if is_enabled else ["disabled"])

        set_enabled(self.add_subtitles_button, self.media_path is not None and not is_casting)
        set_enabled(self.remove_subtitles_button, self.subtitle_path is not None and not is_casting)
        set_enabled(self.refresh_button, not is_casting)
        set_enabled(self.device_box, not is_casting)
        set_enabled(self.cast_button, self.media_path is not None and has_device and not is_casting)
        self.device_box.state(["readonly"])

        self.drop_zone.config(text=f"🎬  {self.media_path.name}\n\n(drop or click to change)" if self.media_path else DROP_HINT)
        self.subtitle_label.config(text=self.subtitle_path.name if self.subtitle_path else "none")
        if is_casting:
            self.controls.pack(fill="x", pady=(12, 0))
        else:
            self.controls.pack_forget()

    def show_message(self, text: str) -> None:
        self.message_label.config(text=text)

    # ---- choosing files -----------------------------------------------------

    def on_drop(self, event) -> None:
        self.accept_paths(self.root.tk.splitlist(event.data))

    def choose_media(self) -> None:
        if self.cast_process:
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
        if self.cast_process:
            return
        self.show_message("")
        new_subtitle_path = None
        for path in map(Path, paths):
            suffix = path.suffix.lower()
            if suffix in MEDIA_SUFFIXES:
                self.media_path = path
                self.subtitle_path = None  # subtitles belong to the previous video
            elif suffix in SUBTITLE_SUFFIXES:
                new_subtitle_path = path
            else:
                self.show_message(f"Can't cast {path.name}: unsupported file type.")
        if new_subtitle_path:
            if self.media_path:
                self.subtitle_path = new_subtitle_path
            else:
                self.show_message("Choose a video first, then add subtitles.")
        self.refresh_widgets()

    def remove_subtitles(self) -> None:
        self.subtitle_path = None
        self.refresh_widgets()

    # ---- running catt ---------------------------------------------------------

    def run_catt(self, args: list[str], on_done=None) -> None:
        """Run a short catt command off the UI thread; on_done(is_ok, output) runs on the UI thread."""
        def work() -> None:
            try:
                completed = subprocess.run([*self.catt_command, *args], capture_output=True, text=True, timeout=CATT_TIMEOUT_S)
                result = (completed.returncode == 0, completed.stdout + completed.stderr)
            except subprocess.TimeoutExpired:
                result = (False, f"catt {args[-1]} timed out")
            if on_done:
                self.results.put((on_done, result))

        threading.Thread(target=work, daemon=True).start()

    def drain_results(self) -> None:
        while not self.results.empty():
            on_done, result = self.results.get_nowait()
            on_done(*result)
        self.root.after(RESULT_POLL_MS, self.drain_results)

    def send(self, command: str, *args: str, on_done=None) -> None:
        self.run_catt(["-d", self.cast_device, command, *args], on_done)

    def scan_devices(self) -> None:
        self.refresh_button.state(["disabled"])
        self.device_box.set("Searching for devices…")
        self.run_catt(["scan"], self.on_scan_done)

    def on_scan_done(self, is_ok: bool, output: str) -> None:
        names = parse_device_names(output) if is_ok else []
        previous_name = self.device_box.get()
        self.device_box["values"] = names
        self.device_box.set(previous_name if previous_name in names else (names[0] if names else ""))
        if not names:
            self.show_message("No Chromecasts found. Check that this Mac is on the same Wi‑Fi, then press Refresh.")
        self.refresh_widgets()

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
            self.show_message(
                "The Chromecast hasn't started playing. It may not support this file's format "
                "(4K, HEVC/H.265 or MKV often fail). Convert it to a 1080p H.264 MP4 and try again."
            )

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

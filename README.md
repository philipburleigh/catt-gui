<img src="icon/icon.svg" width="128" alt="">

# catt-gui

A small window for casting local videos to a Chromecast, so you don't need the command line.

1. Drop a video on the window, or click to choose one.
2. Optionally add subtitles (`.srt` or `.vtt`): press **Add…**, or drop the file on the window.
3. Pick a Chromecast and press **Cast**.
4. While it plays: rewind/forward 30 s, play/pause, stop, volume and mute.

It is a thin wrapper around [catt](https://github.com/skorokithakis/catt), which does the actual casting.

## Download (macOS, Apple Silicon)

1. Download `Cast-macOS-arm64.zip` from the [latest release](https://github.com/philipburleigh/catt-gui/releases/latest) and unzip it.
2. Move `Cast.app` to Applications and open it.
3. The app isn't signed by Apple, so macOS blocks it the first time. Open **System Settings → Privacy & Security**,
   scroll down and press **Open Anyway** next to "Cast". Or run once in Terminal:
   `xattr -dr com.apple.quarantine /Applications/Cast.app`
4. Allow access to devices on your local network when macOS asks; that's how it finds your Chromecast.

## Install with Python (any OS)

Needs Python 3.10+ with Tk. On macOS with Homebrew Python: `brew install python-tk`.

```sh
pipx install git+https://github.com/philipburleigh/catt-gui
catt-gui
```

## Make a release

Push a version tag; GitHub Actions builds `Cast.app` and attaches it to a new release:

```sh
git tag v0.1.1 && git push origin v0.1.1
```

Keep the window open while you watch: catt serves the file from your computer to the Chromecast.
On macOS the app stops the computer from sleeping while it casts.

## If the TV shows nothing

Chromecasts only play some formats. 4K, HEVC/H.265 or MKV files often fail without an error.
Convert to a 1080p H.264 MP4 with [ffmpeg](https://ffmpeg.org) first, for example on a Mac:

```sh
ffmpeg -hwaccel videotoolbox -hwaccel_output_format videotoolbox_vld -i input.mkv \
  -map 0:v:0 -map 0:a:0 \
  -vf "scale_vt=w=1920:h=-2:color_matrix=bt709:color_primaries=bt709:color_transfer=bt709" \
  -c:v h264_videotoolbox -b:v 6M -c:a aac -ac 2 -b:a 160k -movflags +faststart output.mp4
```

## Licenses

catt-gui is MIT licensed. Its dependencies, which `Cast.app` bundles, keep their own licenses:

| Package | License |
|---|---|
| catt | BSD-2-Clause |
| tkinterdnd2 | MIT (bundles tkdnd, BSD-style) |
| pychromecast, ifaddr, casttube, urllib3, charset-normalizer | MIT |
| click, protobuf, idna | BSD-3-Clause |
| requests | Apache-2.0 |
| certifi | MPL-2.0 |
| yt-dlp | Unlicense |
| zeroconf | LGPL-2.1-or-later ([source](https://github.com/python-zeroconf/python-zeroconf)); the app keeps it as separate, replaceable files |
| Python, Tcl/Tk | PSF License, Tcl/Tk license (BSD-style) |

The app is built with PyInstaller, whose bootloader license allows bundling apps under any license.

<img src="icon/icon.svg" width="128" alt="">

# catt-gui

A small window for casting local videos to a Chromecast, so you don't need the command line.

1. Drop a video on the window, or click to choose one. If it won't play on a Chromecast, the app offers to convert it.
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

## Converting videos

Chromecasts only play some formats, and 4K, HDR, HEVC/H.265, MKV or Dolby audio often fail without an error.
When you choose a video, the app checks it with [ffmpeg](https://ffmpeg.org) and offers to convert it to an MP4 that
plays on any Chromecast (H.264 up to 1080p, AAC audio). Only the parts that need it are re-encoded, so a file with
just the wrong audio converts in seconds. The copy is saved next to the original as `<name>-chromecast.mp4` and
reused next time.

- What needs converting depends on the Chromecast. 4K models (Chromecast Ultra, Google TV Streamer) also play
  4K, HEVC and HDR, so for them only the file type and audio are fixed and the video stays 4K. The 4K Chromecast with
  Google TV reports the same model name as the old 1080p Chromecasts, so the app can't tell them apart: it offers to
  convert, and you can choose **No** to try the original first.
- ffmpeg isn't bundled. If it's missing, the app offers to install it with Homebrew, or opens the ffmpeg download page.
- Subtitles inside the video aren't kept; add a separate `.srt` or `.vtt` file instead.
- HDR is converted to normal colour on macOS only; on other systems HDR videos look washed out after converting.
- If a video still doesn't start on the TV after 20 seconds, the app offers to stop and convert it.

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

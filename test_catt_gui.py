from pathlib import Path

from catt_gui import (
    build_convert_command,
    get_conversion_reasons,
    get_device_resolution,
    get_progress_percent,
    join_reasons,
    parse_devices,
    parse_status,
)

HDR_4K_PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 1608, "pix_fmt": "yuv420p10le", "color_transfer": "smpte2084"},
        {"codec_type": "audio", "codec_name": "eac3"},
    ],
}
FRIENDLY_PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},  # cover art, ignored
        {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 804, "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "ac3"},
    ],
}


def test_parse_devices():
    output = "Scanning Chromecasts...\n192.168.0.179 - Fjernsyn i Stue - Google Inc. Chromecast HD\n10.0.0.2 - Den - TV - Google Inc. Chromecast Ultra\n"
    model_by_name = parse_devices(output)
    assert model_by_name == {"Fjernsyn i Stue": "Google Inc. Chromecast HD", "Den - TV": "Google Inc. Chromecast Ultra"}
    assert get_device_resolution(model_by_name["Fjernsyn i Stue"]) == "1080p"
    assert get_device_resolution(model_by_name["Den - TV"]) == "4k"
    assert get_device_resolution("Google Inc. Chromecast") == "unknown"
    assert get_device_resolution("") == "unknown"


def test_parse_status():
    output = "Title: tetris-1080p\nTime: 00:30:54 / 01:57:46 (26%)\nState: PLAYING\nVolume: 100\nVolume muted: False\n"
    status = parse_status(output)
    assert status["State"] == "PLAYING"
    assert status["Volume muted"] == "False"
    assert get_progress_percent(status) == 26
    assert get_progress_percent({}) == 0


def test_get_conversion_reasons():
    assert get_conversion_reasons(Path("film.mkv"), HDR_4K_PROBE) == [
        "is a .mkv file", "uses HEVC video", "is larger than 1080p", "is HDR", "has EAC3 audio",
    ]
    assert get_conversion_reasons(Path("film.mp4"), FRIENDLY_PROBE) == ["has AC3 audio"]
    assert get_conversion_reasons(Path("film.mp4"), {"streams": [FRIENDLY_PROBE["streams"][1]]}) == []
    assert join_reasons(["a", "b", "c"]) == "a, b and c"
    # A 4K device plays the 4K HEVC HDR video; only the container and audio are a problem.
    assert get_conversion_reasons(Path("film.mkv"), HDR_4K_PROBE, is_4k_device=True) == ["is a .mkv file", "has EAC3 audio"]


def test_build_convert_command_only_reencodes_what_is_needed():
    command = build_convert_command("ffmpeg", Path("in.mp4"), Path("out.mp4"), FRIENDLY_PROBE, "darwin")
    assert command[command.index("-c:v") + 1] == "copy"
    assert command[command.index("-c:a") + 1] == "aac"

    command = build_convert_command("ffmpeg", Path("in.mkv"), Path("out.mp4"), HDR_4K_PROBE, "darwin")
    assert command[command.index("-c:v") + 1] == "h264_videotoolbox"
    assert "scale_vt=w=1920:h=-2" in command[command.index("-vf") + 1]

    command = build_convert_command("ffmpeg", Path("in.mkv"), Path("out.mp4"), HDR_4K_PROBE, "darwin", is_4k_device=True)
    assert command[command.index("-c:v") + 1] == "copy"

    command = build_convert_command("ffmpeg", Path("in.mkv"), Path("out.mp4"), HDR_4K_PROBE, "linux")
    assert command[command.index("-c:v") + 1] == "libx264"

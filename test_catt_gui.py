from catt_gui import get_progress_percent, parse_device_names, parse_status


def test_parse_device_names():
    output = "Scanning Chromecasts...\n192.168.0.179 - Fjernsyn i Stue - Google Inc. Chromecast HD\n10.0.0.2 - Den - TV - Google Inc. Chromecast\n"
    assert parse_device_names(output) == ["Fjernsyn i Stue", "Den - TV"]


def test_parse_status():
    output = "Title: tetris-1080p\nTime: 00:30:54 / 01:57:46 (26%)\nState: PLAYING\nVolume: 100\nVolume muted: False\n"
    status = parse_status(output)
    assert status["State"] == "PLAYING"
    assert status["Volume muted"] == "False"
    assert get_progress_percent(status) == 26
    assert get_progress_percent({}) == 0

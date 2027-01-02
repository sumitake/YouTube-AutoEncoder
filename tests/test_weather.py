# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture
def app(load_script, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "bin"))
    monkeypatch.setenv("YTA_MODE", "transcode")
    monkeypatch.setenv("YTA_WEATHER_ENABLED", "1")
    monkeypatch.setenv("YTA_WEATHER_INTERFACE", "eth0")
    monkeypatch.setenv("YTA_TEMPEST_SERIAL", "ST-00000512")
    for font in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ):
        if Path(font).is_file():
            monkeypatch.setenv("YTA_WEATHER_FONT", font)
            break
    return load_script("youtube-autoencoder", "weather_app")


@pytest.fixture
def weather(app, monkeypatch):
    import yta_weather

    monkeypatch.setattr(yta_weather.socket, "SO_BINDTODEVICE", 25, raising=False)
    return yta_weather


def sample(w, **changes):
    return w.Reading(
        **(dict(wind=3.6, gust=5.8, direction=315, temperature=16.7, rain=False, lightning=False) | changes)
    )


def test_default_off_and_copy_have_no_listener(app, monkeypatch, weather):
    monkeypatch.setattr(weather, "overlay", lambda _: pytest.fail("weather must be opt-in and transcode only"))
    for mode, flag in (("copy", "1"), ("transcode", "")):
        monkeypatch.setenv("YTA_MODE", mode)
        monkeypatch.setenv("YTA_WEATHER_ENABLED", flag)
        with app.weather_layer() as layer:
            assert layer is None
        args = app.ffmpeg_args("file", "out", rtsp_timeout_supported=False)
        assert "-filter_complex" not in args and args.count("-map") == 2


@pytest.mark.parametrize(
    "key,value",
    [
        ("YTA_TEMPEST_SERIAL", ""),
        ("YTA_WEATHER_INTERFACE", ""),
        ("YTA_WEATHER_INTERFACE", "a" * 16),
        ("YTA_WEATHER_DESTINATION", "0.0.0.0"),
        ("YTA_WEATHER_DESTINATION", "224.0.0.1"),
        ("YTA_WEATHER_DESTINATION", "not-an-ip"),
        ("YTA_WEATHER_DESTINATION", "::1"),
        ("YTA_WEATHER_WIDTH", "10000000"),
        ("YTA_WEATHER_FONT", "/missing.ttf"),
        ("YTA_WEATHER_CORNER", "x=42"),
        ("YTA_WEATHER_FIELDS", "lightning"),
        ("YTA_WEATHER_ACCENT", "fff"),
        ("YTA_WEATHER_UNITS", "unknown"),
    ],
)
def test_invalid_setup_still_runs_plain_video(app, weather, monkeypatch, key, value, capsys):
    monkeypatch.setenv(key, value)
    with app.weather_layer() as layer:
        assert layer is None
    assert "continuing without overlay" in capsys.readouterr().out


def test_no_dependency_and_no_suppressed_encoder_exception(app, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "yta_weather", None)
    with pytest.raises(RuntimeError, match="codec"), app.weather_layer() as layer:
        assert layer is None
        raise RuntimeError("codec")


@pytest.mark.parametrize("encoder", ["libx264", "h264_vaapi"])
def test_map_and_formats(app, weather, monkeypatch, encoder):
    monkeypatch.setattr(app, "rtsp_options", lambda _: {"allowed_media_types"})
    monkeypatch.setenv("YTA_TRANSCODE_ENCODER", encoder)
    for layer in (None, (Path("/tmp/test %.png"), weather.CORNERS["lower-left"])):
        args = app.ffmpeg_args("rtsp://cam", "out", weather=layer)
        assert args.index("-allowed_media_types") < args.index("-i")
        assert [args[i + 1] for i, x in enumerate(args) if x == "-map"] == [
            "[composite]" if layer else "0:v:0",
            "1:a:0",
        ]
        filters = args[args.index("-filter_complex" if layer else "-vf") + 1]
        assert ("-vf" in args) == (not layer)
        if layer:
            assert filters.count("setpts=PTS-STARTPTS") == 2
            assert args.index(str(layer[0])) < args.index("-map")
            assert args[args.index("-pattern_type") + 1] == "none"
            assert "repeatlast=0" in filters
        gpu = encoder == "h264_vaapi"
        assert ("format=nv12,hwupload" in filters) == gpu
        assert ("-vaapi_device" in args) == gpu
        assert ("-pix_fmt" in args) != gpu


def test_panel_and_alerts(weather, monkeypatch):
    p = weather.Panel()
    assert p.values(sample(weather)) == {"wind": "8 mph NW", "gust": "13 mph", "air": "62°F"}
    assert p.values(sample(weather, wind=0))["wind"] == "Calm"
    assert p.values(sample(weather, direction=359))["wind"].endswith(" N")
    assert p.draw(None).getbbox() is None
    assert p.draw(sample(weather)).getbbox()[1] > 0
    assert p.draw(sample(weather, rain=True, lightning=True)).getbbox()[1] == 0
    monkeypatch.setenv("YTA_WEATHER_UNITS", "metric")
    monkeypatch.setenv("YTA_WEATHER_FIELDS", "wind,air")
    monkeypatch.setenv("YTA_WEATHER_CORNER", "upper-right")
    p = weather.Panel()
    assert p.columns == ["wind", "air"]
    assert p.values(sample(weather))["wind"] == "13 km/h NW"
    assert p.draw(sample(weather, lightning=True)).tobytes() == p.draw(sample(weather)).tobytes()
    assert p.draw(sample(weather, temperature=-90, direction=337, wind=100, gust=100)).getbbox()


def test_expire_recover_and_failed_write(weather, tmp_path, monkeypatch):
    display = weather.Display(tmp_path, weather.Panel())
    blank = display.path.read_bytes()
    for _ in range(2):
        display.update(sample(weather))
        assert display.path.read_bytes() != blank
        with monkeypatch.context() as m:
            m.setattr(Image.Image, "save", lambda *_: (_ for _ in ()).throw(OSError("full")))
            with pytest.raises(OSError):
                display.update(sample(weather, wind=4.0))
            display.update(None)
            assert display.path.read_bytes() == blank


def test_udp_lifecycle(app, weather, monkeypatch):
    calls = []

    class FakeSocket:
        def setsockopt(self, level, key, value):
            if key == weather.socket.SO_BINDTODEVICE:
                calls.append(value)

        def setblocking(self, value):
            assert not value

        def bind(self, address):
            calls.append(address)

        def recv(self, limit):
            if len(calls) == 2:
                calls.append(limit)
                return json.dumps(
                    {
                        "type": "obs_st",
                        "serial_number": "ST-00000512",
                        "obs": [[int(time.time()), 0, 3, 5, 315, 3, 1001, 20, 55, 1, 1, 1, 0, 0, 0, 0, 2.5, 1]],
                    }
                ).encode()
            raise BlockingIOError

    from contextlib import nullcontext

    monkeypatch.setattr(weather.socket, "socket", lambda *_: nullcontext(FakeSocket()))
    with app.weather_layer() as layer:
        png, _ = layer
        end = time.monotonic() + 3
        while time.monotonic() < end:
            with Image.open(png) as im:
                if im.getbbox():
                    break
            time.sleep(0.02)
        else:
            pytest.fail("panel never appeared")
        assert calls == [b"eth0", ("255.255.255.255", 50222), 4097]
    assert not png.exists()


def test_failed_bind_and_backoff_interrupt(weather, tmp_path, monkeypatch):
    d = weather.Display(tmp_path, weather.Panel())
    d.update(sample(weather))
    stop = threading.Event()

    def fail(*args):
        stop.set()
        raise OSError()

    monkeypatch.setattr(weather.socket, "socket", fail)
    weather.listen(stop, None, d, lambda msg: None, b"eth0", "255.255.255.255")
    assert d.last is None


def test_temp_cleanup_recovers_blank(weather, tmp_path):
    d = weather.Display(tmp_path, weather.Panel())
    blank = d.path.read_bytes()
    d.update(sample(weather))
    d.blank.unlink()
    d.update(None)
    assert d.path.read_bytes() == d.blank.read_bytes() == blank


def test_device_binding_is_required(app, weather, monkeypatch):
    monkeypatch.delattr(weather.socket, "SO_BINDTODEVICE")
    with app.weather_layer() as layer:
        assert layer is None


def test_real_filtered_frames(app, weather, monkeypatch, tmp_path):
    """Exercise the production graph against a paced, finite source with a changing overlay."""
    binary = os.getenv("TEST_FFMPEG") or shutil.which("ffmpeg")
    if not binary:
        pytest.skip("install ffmpeg for visual regression test")
    monkeypatch.setenv("YTA_TRANSCODE_SCALE", "640:360")
    monkeypatch.setenv("YTA_FPS", "10")
    monkeypatch.setenv("YTA_WEATHER_WIDTH", "300")
    panel = weather.Panel()
    display = weather.Display(tmp_path, panel)
    args = app.ffmpeg_args("source", "unused", rtsp_timeout_supported=False, weather=(display.path, panel.position))
    # Supply a test camera, retain the silent audio input and encode the resulting frames as checksums.
    graph = args[args.index("source") + 1 : args.index("-map")]
    cmd = [
        binary,
        "-nostdin",
        "-loglevel",
        "error",
        "-re",
        "-f",
        "lavfi",
        "-i",
        "color=black:s=640x360:r=10:d=12",
        *graph,
        "-map",
        "[composite]",
        "-f",
        "framemd5",
        "-",
    ]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            time.sleep(2)
            display.update(sample(weather))
            time.sleep(4)
            display.update(None)
            output, errors = proc.communicate(timeout=15)
        finally:
            if proc.poll() is None:
                proc.kill()
    assert proc.returncode == 0, errors
    frames = [row.rsplit(",", 1)[-1].strip() for row in output.splitlines() if row and not row.startswith("#")]
    assert len(frames) == 120 and frames[0] == frames[-1]
    changed = [i for i, value in enumerate(frames) if value != frames[0]]
    assert changed and 10 <= min(changed) < 65 and 50 <= max(changed) < 115

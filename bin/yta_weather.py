# SPDX-License-Identifier: MPL-2.0
"""Optional local weather panel. No camera, network client or publishing credentials."""

from __future__ import annotations

import contextlib
import ipaddress
import os
import socket
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from yta_tempest import Reading, Station

CORNERS = {
    "lower-left": "W*0.032:H*0.89-h",
    "lower-right": "W*0.968-w:H*0.89-h",
    "upper-left": "W*0.032:H*0.05",
    "upper-right": "W*0.968-w:H*0.05",
}
DIRECTIONS = "N NNE NE ENE E ESE SE SSE S SSW SW WSW W WNW NW NNW".split()


def color(key: str, default: str) -> tuple[int, int, int]:
    rgb = bytes.fromhex(os.getenv(key, default))
    if len(rgb) != 3:
        raise ValueError(key)
    return tuple(rgb)


class Panel:
    def __init__(self):
        corner = os.getenv("YTA_WEATHER_CORNER", "lower-left")
        self.position = CORNERS[corner]
        self.lower = corner.startswith("lower")
        self.fields = os.getenv("YTA_WEATHER_FIELDS", "wind,gust,air,rain,lightning").split(",")
        self.metric = {"metric": True, "imperial": False}[os.getenv("YTA_WEATHER_UNITS", "imperial")]
        self.background = (*color("YTA_WEATHER_BACKGROUND", "06342D"), 230)
        self.gold = color("YTA_WEATHER_ACCENT", "FFDA81")
        self.columns = [key for key in ("wind", "gust", "air") if key in self.fields]
        if not self.columns or set(self.fields) - {"wind", "gust", "air", "rain", "lightning"}:
            raise ValueError("invalid weather fields")
        self.width = int(os.getenv("YTA_WEATHER_WIDTH", "480"))
        if not 280 <= self.width <= 1200:
            raise ValueError("invalid panel width")
        self.unit = self.width / 500
        self.font = os.getenv("YTA_WEATHER_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        self.fonts = {n: ImageFont.truetype(self.font, round(n * self.unit)) for n in (15, 17, 19, 22, 28, 33)}

    def values(self, r: Reading) -> dict[str, str]:
        factor, unit = (3.6, "km/h") if self.metric else (2.236936, "mph")
        direction = DIRECTIONS[int(r.direction / 22.5 + 0.5) % 16]
        speed = round(r.wind * factor)
        return {
            "wind": f"{speed} {unit} {direction}" if speed else "Calm",
            "gust": f"{round(r.gust * factor)} {unit}",
            "air": f"{r.temperature:.0f}°C" if self.metric else f"{r.temperature * 1.8 + 32:.0f}°F",
        }

    def draw(self, report: Reading | None) -> Image.Image:
        u = self.unit
        image = Image.new("RGBA", (self.width, round(140 * u)))
        if report is None:
            return image
        draw = ImageDraw.Draw(image)
        top = 44 * u if self.lower else 0
        draw.rounded_rectangle(
            (0, top, self.width - 1, top + 95 * u), 16 * u, self.background, outline=(190, 222, 215, 150)
        )
        # Wind mark. Every value is derived from a number or a fixed label.
        pen = max(2, round(4 * u))
        for y, end, up in ((36, 42, True), (48, 61, True), (60, 49, False)):
            cy = top + y * u
            draw.line((18 * u, cy, end * u, cy), self.gold, pen)
            arc_top = cy - 19 * u if up else cy - pen / 2
            draw.arc(
                ((end - 10) * u, arc_top, (end + 10) * u, arc_top + 20 * u),
                180 if up else 270,
                450 if up else 540,
                self.gold,
                pen,
            )
        values = self.values(report)
        weights = {"wind": 185, "gust": 126, "air": 108}
        total = sum(weights[key] for key in self.columns)
        left = 73 * u
        for i, key in enumerate(self.columns):
            width = 424 * u * weights[key] / total
            if i:
                draw.line((left, top + 18 * u, left, top + 78 * u), (160, 191, 178, 145), max(1, round(u)))
            x = left + width / 2
            draw.text((x, top + 26 * u), key.upper(), self.gold, self.fonts[17], anchor="mm")
            value, space, suffix = values[key].partition(" ")
            for big, small in ((33, 22), (28, 19), (22, 17), (19, 15)):
                number = draw.textlength(value, self.fonts[big])
                length = number + draw.textlength(space + suffix, self.fonts[small])
                if length <= width - 18 * u:
                    break
            start = x - length / 2
            draw.text((start, top + 74 * u), value, "white", self.fonts[big], anchor="ls")
            draw.text((start + number, top + 74 * u), space + suffix, "white", self.fonts[small], anchor="ls")
            left += width
        flags = []
        if report.rain and "rain" in self.fields:
            flags.append("RAIN")
        if report.lightning and "lightning" in self.fields:
            flags.append("RECENT LIGHTNING")
        if flags:
            y = 0 if top else 101 * u
            label = "   /   ".join(flags)
            w = draw.textlength(label, self.fonts[17]) + 31 * u
            draw.rounded_rectangle((0, y, w, y + 37 * u), 10 * u, self.gold)
            draw.text((w / 2, y + 18 * u), label, "#132524", self.fonts[17], anchor="mm")
        return image


class Display:
    """Replace complete frames only. Keep a preallocated transparent frame for expiry."""

    def __init__(self, directory: Path, panel: Panel):
        self.panel = panel
        self.path = directory / "panel.png"
        self.blank = directory / "blank.png"
        self.next = directory / "next.png"
        self.last = None
        panel.draw(None).save(self.blank)
        os.link(self.blank, self.path)

    def update(self, report: Reading | None):
        if self.last == report:
            return
        self.next.unlink(missing_ok=True)
        if report is None:
            if not self.blank.exists():
                # A temporary-file cleaner can remove an unused reserve on a long run.
                self.panel.draw(None).save(self.next)
                self.next.replace(self.blank)
            os.link(self.blank, self.next)
        else:
            self.panel.draw(report).save(self.next)
        self.next.replace(self.path)
        self.last = report


def listen(stop, station, display, log, interface, destination):
    warned = False
    while not stop.is_set():
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
                udp.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface)
                udp.bind((destination, 50222))
                udp.setblocking(False)
                log("weather listening for local Tempest observations")
                next_frame = 0.0
                while not stop.is_set():
                    # Bound parsing and rendering work even on a busy LAN.
                    for _ in range(16):
                        try:
                            data = udp.recv(4097)
                        except BlockingIOError:
                            break
                        station.feed(data, time.time(), time.monotonic())
                        if stop.is_set():
                            return
                    now = time.monotonic()
                    if now >= next_frame:
                        report = station.current(time.time(), now)
                        visible = display.last is not None
                        display.update(report)
                        if visible != (report is not None):
                            log("weather visible" if report else "weather expired")
                        next_frame = now + 1
                        warned = False
                    stop.wait(0.1)
        except Exception as exc:
            if not warned:
                log(f"weather unavailable ({type(exc).__name__}), retrying in 15s")
                warned = True
            try:
                display.update(None)
            except OSError:
                log("weather panel could not be cleared")
            stop.wait(15)


@contextlib.contextmanager
def overlay(log):
    interface = os.environ["YTA_WEATHER_INTERFACE"].encode("ascii")
    destination = ipaddress.IPv4Address(os.getenv("YTA_WEATHER_DESTINATION", "255.255.255.255"))
    if not 1 <= len(interface) <= 15 or b"\0" in interface or not hasattr(socket, "SO_BINDTODEVICE"):
        raise ValueError("expected a Linux network interface")
    if destination.is_unspecified or destination.is_multicast:
        raise ValueError("expected an IPv4 broadcast destination")
    station = Station(os.environ["YTA_TEMPEST_SERIAL"])
    panel = Panel()
    with tempfile.TemporaryDirectory(prefix="yta-weather-", ignore_cleanup_errors=True) as directory:
        display = Display(Path(directory), panel)
        stop = threading.Event()
        thread = threading.Thread(
            target=listen, args=(stop, station, display, log, interface, str(destination)), daemon=True
        )
        thread.start()
        try:
            yield display.path, panel.position
        finally:
            stop.set()
            thread.join(timeout=1)

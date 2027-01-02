# SPDX-License-Identifier: MPL-2.0
"""Parse local Tempest UDP JSON into a frozen weather reading."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace

_SERIAL_RE = re.compile(r"ST-[0-9]{8}")
_MAX_PACKET = 4096
_MAX_DEPTH = 4
_OBS_TTL = 180.0
_LIGHTNING_TTL = 1800.0
_LIGHTNING_KM = 16.0
_OBS_LEN = 18


@dataclass(frozen=True)
class Reading:
    wind: float
    gust: float
    direction: float
    temperature: float
    rain: bool
    lightning: bool


def _reject_constant(_value: str) -> None:
    raise ValueError("nonfinite")


def _parse_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite")
    return value


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate")
        out[key] = value
    return out


def _depth_ok(value: object, depth: int = 1) -> bool:
    if depth > _MAX_DEPTH:
        return False
    if isinstance(value, dict):
        return all(_depth_ok(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return all(_depth_ok(item, depth + 1) for item in value)
    return True


def _load_packet(packet: object) -> dict[str, object] | None:
    if not isinstance(packet, (bytes, bytearray)):
        return None
    if len(packet) == 0 or len(packet) > _MAX_PACKET:
        return None
    try:
        text = bytes(packet).decode("utf-8")
        payload = json.loads(
            text,
            parse_constant=_reject_constant,
            parse_float=_parse_float,
            object_pairs_hook=_no_duplicates,
        )
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or not _depth_ok(payload):
        return None
    return payload


def _numeric(value: object) -> bool:
    # Bound integers before float conversion (very large JSON integers can overflow).
    return type(value) in (int, float) and -1e15 < value < 1e15


class Station:
    def __init__(self, serial: str) -> None:
        if not isinstance(serial, str) or _SERIAL_RE.fullmatch(serial) is None:
            raise ValueError("invalid serial")
        self._serial = serial
        self._reading: Reading | None = None
        self._last = {"obs_st": -1.0, "evt_strike": -1.0}
        self._weather_until = self._lightning_until = (0.0, 0.0)
        self._wall = self._mono = 0.0

    def _clock_ok(self, now: float, mono: float) -> bool:
        if not _numeric(now) or not _numeric(mono):
            return False
        rollback = now < self._wall or mono < self._mono
        self._wall, self._mono = now, mono
        if rollback:
            self._reading = None
            self._lightning_until = (0.0, 0.0)
        return not rollback

    def current(self, now: float, mono: float) -> Reading | None:
        if not self._clock_ok(now, mono) or self._reading is None:
            return None
        wall_deadline, mono_deadline = self._weather_until
        if now >= wall_deadline or mono >= mono_deadline:
            self._reading = None
            return None
        wall_deadline, mono_deadline = self._lightning_until
        return replace(self._reading, lightning=now < wall_deadline and mono < mono_deadline)

    def feed(self, packet: bytes, now: float, mono: float) -> None:
        if not self._clock_ok(now, mono):
            return
        payload = _load_packet(packet)
        if payload is None or payload.get("serial_number") != self._serial:
            return
        kind = payload.get("type")
        if kind == "obs_st":
            obs = payload.get("obs")
            if not isinstance(obs, list) or len(obs) != 1 or not isinstance(obs[0], list):
                return
            row = obs[0]
            # Only weather fields used below are required. Other sensors can report null.
            if len(row) < _OBS_LEN or not all(_numeric(row[i]) for i in (0, 2, 3, 4, 7, 12, 13, 15)):
                return
            epoch, _, wind, gust, direction = row[:5]
            temperature = row[7]
            rain_mm, precip, distance, count = row[12:16]
            if distance is None and count == 0:
                distance = 0
            if not _numeric(distance):
                return
            if not (0 <= wind <= gust <= 150 and 0 <= direction <= 360 and -100 <= temperature <= 100):
                return
            if not (0 <= rain_mm <= 1000 and precip in (0, 1, 2, 3) and 0 <= count <= 100000 and count == int(count)):
                return
        elif kind == "evt_strike":
            event = payload.get("evt")
            if not isinstance(event, list) or len(event) != 3 or not all(map(_numeric, event)):
                return
            epoch, distance, energy = event
            if energy < 0:
                return
            count = 1
        else:
            return

        age = now - epoch
        if not 0 <= age < _OBS_TTL or not 0 <= distance <= 1000 or epoch <= self._last[kind]:
            return
        self._last[kind] = epoch
        if kind == "obs_st":
            self._reading = Reading(wind, gust, direction, temperature, rain_mm > 0 or precip in (1, 3), False)
            self._weather_until = (epoch + _OBS_TTL, mono + _OBS_TTL - age)
        if count and distance <= _LIGHTNING_KM and epoch + _LIGHTNING_TTL > self._lightning_until[0]:
            self._lightning_until = (epoch + _LIGHTNING_TTL, mono + _LIGHTNING_TTL - age)

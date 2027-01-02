from __future__ import annotations

import json
import math
from dataclasses import FrozenInstanceError

import pytest

SERIAL = "ST-00001234"
NOW = 1_700_000_000.0
MONO = 50.0


def load_tempest(load_script):
    return load_script("yta_tempest.py", "tempest")


def station(load_script, serial=SERIAL):
    return load_tempest(load_script).Station(serial)


def obs_row(**overrides):
    row = [
        NOW,
        1.0,
        2.5,
        4.0,
        180.0,
        3.0,
        1012.0,
        12.5,
        40.0,
        1000.0,
        1.0,
        200.0,
        0.0,
        0.0,
        0.0,
        0.0,
        2.7,
        1.0,
    ]
    for index, value in overrides.items():
        row[int(index)] = value
    return row


def obs_packet(serial=SERIAL, row=None, **extra):
    payload = {"serial_number": serial, "type": "obs_st", "obs": [row or obs_row()]}
    payload.update(extra)
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def strike_packet(serial=SERIAL, epoch=NOW, km=3.0, energy=12.0):
    payload = {"serial_number": serial, "type": "evt_strike", "evt": [epoch, km, energy]}
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


@pytest.mark.parametrize(
    "serial",
    ["ST-00001234", "ST-99999999"],
)
def test_station_accepts_full_serial(load_script, serial):
    load_tempest(load_script).Station(serial)


@pytest.mark.parametrize(
    "serial",
    ["ST-1234", "st-00001234", "ST-00001234x", "HB-00001234", "ST-0000123a", "", 123, None],
)
def test_station_rejects_invalid_serial(load_script, serial):
    with pytest.raises(ValueError):
        load_tempest(load_script).Station(serial)


def test_current_none_without_data(load_script):
    assert station(load_script).current(NOW, MONO) is None


def test_valid_observation_returns_frozen_si_reading(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    reading = st.current(NOW, MONO)
    assert reading is not None
    assert reading.wind == 2.5
    assert reading.gust == 4.0
    assert reading.direction == 180.0
    assert reading.temperature == 12.5
    assert reading.rain is False
    assert reading.lightning is False
    with pytest.raises(FrozenInstanceError):
        reading.wind = 9.0


def test_rain_true_from_precip_type_or_amount(load_script):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"12": 0.2, "13": 1})), NOW, MONO)
    assert st.current(NOW, MONO).rain is True
    st.feed(obs_packet(row=obs_row(**{"0": NOW + 1, "12": 0.4, "13": 0})), NOW + 1, MONO + 1)
    assert st.current(NOW + 1, MONO + 1).rain is True


def test_wrong_serial_and_unknown_type_are_ignored(load_script):
    st = station(load_script)
    st.feed(obs_packet(serial="ST-00009999"), NOW, MONO)
    st.feed(json.dumps({"serial_number": SERIAL, "type": "rapid_wind", "obs": [obs_row()]}).encode(), NOW, MONO)
    assert st.current(NOW, MONO) is None


@pytest.mark.parametrize(
    "packet",
    [
        b"",
        b"x" * 4097,
        b"\xff\xfe{}",
        b"{",
        b"[]",
        b'{"serial_number":"ST-00001234","type":"obs_st","obs":[',
        b'{"a":' * 8 + b"1" + b"}" * 8,
        b'{"serial_number":"ST-00001234","serial_number":"ST-00001234","type":"obs_st","obs":[]}',
        b'{"serial_number":"ST-00001234","type":"obs_st","obs":[[NaN]]}',
        b'{"serial_number":"ST-00001234","type":"obs_st","n":Infinity}',
        b'{"serial_number":"ST-00001234","type":"obs_st","n":-Infinity}',
        "not-bytes",
        None,
    ],
)
def test_feed_ignores_invalid_packets_without_raising(load_script, packet):
    st = station(load_script)
    st.feed(packet, NOW, MONO)
    assert st.current(NOW, MONO) is None


def test_packet_of_4096_bytes_can_be_accepted(load_script):
    st = station(load_script)
    payload = {"serial_number": SERIAL, "type": "obs_st", "obs": [obs_row()], "pad": ""}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    payload["pad"] = "a" * (4096 - len(raw))
    raw = json.dumps(payload, separators=(",", ":")).encode()
    assert len(raw) == 4096
    st.feed(raw, NOW, MONO)
    assert st.current(NOW, MONO) is not None


@pytest.mark.parametrize(
    "row",
    [
        obs_row()[:17],
        obs_row(**{"2": True}),
        obs_row(**{"2": 10, "3": 4}),
        obs_row(**{"7": 101}),
        obs_row(**{"7": -101}),
        obs_row(**{"14": None, "15": 1}),
        obs_row(**{"2": "2.5"}),
        obs_row(**{"3": False}),
        obs_row(**{"4": 360.1}),
        obs_row(**{"4": -0.1}),
        obs_row(**{"7": None}),
        obs_row(**{"12": -0.1}),
        obs_row(**{"13": 4}),
        obs_row(**{"13": 1.5}),
        obs_row(**{"14": -1}),
        obs_row(**{"15": 1.2}),
        obs_row(**{"2": -0.1}),
        obs_row(**{"0": NOW + 1}),
        obs_row(**{"0": NOW - 180}),
        obs_row(**{"0": NOW - 181}),
    ],
)
def test_invalid_observation_fields_are_ignored(load_script, row):
    st = station(load_script)
    st.feed(obs_packet(row=row), NOW, MONO)
    assert st.current(NOW, MONO) is None


@pytest.mark.parametrize("obs", [[], [obs_row(), obs_row()], obs_row(), {"0": NOW}])
def test_obs_must_be_exactly_one_list(load_script, obs):
    st = station(load_script)
    packet = json.dumps({"serial_number": SERIAL, "type": "obs_st", "obs": obs}).encode()
    st.feed(packet, NOW, MONO)
    assert st.current(NOW, MONO) is None


def test_direction_bounds_are_inclusive(load_script):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"4": 0})), NOW, MONO)
    assert st.current(NOW, MONO).direction == 0.0
    st.feed(obs_packet(row=obs_row(**{"0": NOW + 1, "4": 360})), NOW + 1, MONO + 1)
    assert st.current(NOW + 1, MONO + 1).direction == 360.0


def test_repeated_and_out_of_order_observations_are_rejected(load_script):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"2": 2.5})), NOW, MONO)
    st.feed(obs_packet(row=obs_row(**{"2": 9.0})), NOW, MONO)
    st.feed(obs_packet(row=obs_row(**{"0": NOW - 1, "2": 8.0})), NOW, MONO)
    assert st.current(NOW, MONO).wind == 2.5
    st.feed(obs_packet(row=obs_row(**{"0": NOW + 1, "2": 3.5})), NOW + 1, MONO + 1)
    assert st.current(NOW + 1, MONO + 1).wind == 3.5


def test_stale_packet_rejected_after_expiry(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    later = NOW + 180
    assert st.current(later, MONO + 180) is None
    st.feed(obs_packet(), later, MONO + 180)
    assert st.current(later, MONO + 180) is None
    st.feed(obs_packet(row=obs_row(**{"0": later - 10, "2": 1.1})), later, MONO + 180)
    assert st.current(later, MONO + 180).wind == 1.1


def test_packet_age_shortens_monotonic_deadline(load_script):
    st = station(load_script)
    epoch = NOW - 50
    st.feed(obs_packet(row=obs_row(**{"0": epoch})), NOW, MONO)
    assert st.current(NOW + 129, MONO + 129) is not None
    assert st.current(NOW + 130, MONO + 130) is None


def test_expiry_by_wall_or_monotonic_clock(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(NOW + 179.9, MONO + 10) is not None
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(NOW + 10, MONO + 180) is None
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(NOW + 180, MONO + 10) is None


def test_wall_rollback_expires_reading(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(NOW - 1, MONO + 1) is None
    assert st.current(NOW + 1, MONO + 2) is None


def test_nearby_observation_lightning_and_distance_limit(load_script):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"14": 16, "15": 2})), NOW, MONO)
    assert st.current(NOW, MONO).lightning is True
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"14": 16.1, "15": 2})), NOW, MONO)
    assert st.current(NOW, MONO).lightning is False
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"14": 3, "15": 0})), NOW, MONO)
    assert st.current(NOW, MONO).lightning is False


def test_strike_sets_lightning_without_creating_weather(load_script):
    st = station(load_script)
    st.feed(strike_packet(), NOW, MONO)
    assert st.current(NOW, MONO) is None
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(NOW, MONO).lightning is True


def test_strike_does_not_extend_weather_freshness(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    st.feed(strike_packet(epoch=NOW + 100), NOW + 100, MONO + 100)
    reading = st.current(NOW + 100, MONO + 100)
    assert reading is not None
    assert reading.lightning is True
    assert st.current(NOW + 180, MONO + 180) is None


def test_lightning_expires_after_thirty_minutes(load_script):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"14": 4, "15": 1})), NOW, MONO)
    later = NOW + 1700
    st.feed(obs_packet(row=obs_row(**{"0": later, "14": 0, "15": 0})), later, MONO + 1700)
    assert st.current(later, MONO + 1700).lightning is True
    expired = NOW + 1800
    st.feed(obs_packet(row=obs_row(**{"0": expired, "14": 0, "15": 0})), expired, MONO + 1800)
    assert st.current(expired, MONO + 1800).lightning is False


def test_far_or_invalid_strikes_do_not_set_lightning(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    st.feed(strike_packet(epoch=NOW + 1, km=16.1), NOW + 1, MONO + 1)
    assert st.current(NOW + 1, MONO + 1).lightning is False
    st.feed(strike_packet(epoch=NOW + 2, km=-1), NOW + 2, MONO + 2)
    st.feed(b'{"serial_number":"ST-00001234","type":"evt_strike","evt":[true,1,1]}', NOW + 2, MONO + 2)
    st.feed(strike_packet(epoch=NOW + 2, km=1, energy="x"), NOW + 2, MONO + 2)
    assert st.current(NOW + 2, MONO + 2).lightning is False


def test_repeated_strike_timestamp_is_rejected(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    st.feed(strike_packet(epoch=NOW, km=20), NOW, MONO)
    st.feed(strike_packet(epoch=NOW, km=2), NOW, MONO)
    assert st.current(NOW, MONO).lightning is False


def test_nonfinite_clocks_are_ignored(load_script):
    st = station(load_script)
    st.feed(obs_packet(), math.nan, MONO)
    st.feed(obs_packet(), NOW, math.inf)
    assert st.current(NOW, MONO) is None
    st.feed(obs_packet(), NOW, MONO)
    assert st.current(math.nan, MONO) is None


@pytest.mark.parametrize("bad", [10**600, 1e300, -1, 160, True, "12"])
def test_extreme_speed_cannot_replace_valid_reading(load_script, bad):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    st.feed(obs_packet(row=obs_row(**{"0": NOW + 1, "2": bad, "3": bad})), NOW + 1, MONO + 1)
    assert st.current(NOW + 1, MONO + 1).wind == 2.5


def test_duplicate_keys_depth_and_nonfinite_reject_otherwise_valid_packet(load_script):
    st = station(load_script)
    good = obs_packet()
    for extra in (
        b'"type":"obs_st"',
        b'"a":1e10000',
        b'"a":NaN',
        b'"a":[[[[0]]]]',
        b'"a":' + b"[" * 1200 + b"]" * 1200,
    ):
        st.feed(good[:-1] + b"," + extra + b"}", NOW, MONO)
        assert st.current(NOW, MONO) is None


def test_stale_observation_cannot_be_revived_by_fresh_strikes_or_clock_changes(load_script):
    st = station(load_script)
    st.feed(obs_packet(), NOW, MONO)
    st.feed(strike_packet(epoch=NOW + 170), NOW + 170, MONO + 170)
    st.feed(obs_packet(), NOW + 171, MONO + 171)
    assert st.current(NOW + 174, MONO + 180) is None
    st.feed(obs_packet(), NOW + 175, MONO + 181)
    assert st.current(NOW + 175, MONO + 181) is None
    st.feed(obs_packet(row=obs_row(**{"0": NOW + 176})), NOW + 176, MONO + 182)
    assert st.current(NOW + 176, MONO + 182).lightning is True


@pytest.mark.parametrize("kind", [1, 3])
def test_rain_without_accumulation_and_unused_nulls(load_script, kind):
    st = station(load_script)
    st.feed(obs_packet(row=obs_row(**{"6": None, "11": None, "13": kind, "14": None})), NOW, MONO)
    assert st.current(NOW, MONO).rain
    st.feed(strike_packet(energy=-1), NOW, MONO)
    assert not st.current(NOW, MONO).lightning
    assert st.current(NOW + 1, MONO - 1) is None

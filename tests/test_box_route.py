"""Upload box: straight to the NAS at home, through Tailscale elsewhere."""

from __future__ import annotations

import subprocess

import pytest

from tests.box_helpers import FakeClock
from upload_box import route as route_module
from upload_box.route import AVOID_SECONDS, Route, local_address, tailscale_ping

NAS = "http://nas.tail0.ts.net:8080"
AT_HOME = "pong from nas (100.64.0.1) via 192.168.1.20:41641 in 11ms\n"
RELAYED = "pong from nas (100.64.0.1) via DERP(fra) in 30ms\n"
ELSEWHERE = "pong from nas (100.64.0.1) via 8.8.4.4:41641 in 20ms\n"


@pytest.mark.parametrize("pongs, address", [
    (AT_HOME, "192.168.1.20"),
    (RELAYED + AT_HOME, "192.168.1.20"),   # found after the first ping
    (RELAYED * 5, None),
    (ELSEWHERE, None),                     # direct, but across the internet
    (AT_HOME + ELSEWHERE, None),           # the latest answer counts
    ("pong from nas (100.64.0.1) via 100.64.0.9:41641 in 9ms\n", None),
    ("pong from nas (100.64.0.1) via [2a02:1::5]:41641 in 9ms\n", None),
    ("pong from nas (100.64.0.1) via peer-relay(192.168.1.9:7:vni:1) in 9ms\n",
     None),
    ("pong from nas (100.64.0.1) via 192.168.1.999:41641 in 9ms\n", None),
    ("no matching peer\n", None),
    ("", None),
])
def test_only_a_proven_private_address_counts(pongs, address) -> None:
    assert local_address(pongs) == address


def make_route(url=NAS, *, pongs=AT_HOME, answers=True, clock=None):
    asked = []
    made = Route(
        url, ping=lambda host: asked.append(host) or pongs,
        answers=lambda url: answers, clock=clock or FakeClock())
    return made, asked


def test_at_home_the_same_port_is_used_directly() -> None:
    made, asked = make_route()
    assert made.pick() == "http://192.168.1.20:8080"
    assert asked == ["nas.tail0.ts.net"]


@pytest.mark.parametrize("url", [
    "https://nas.tail0.ts.net", "https://nas.tail0.ts.net:8080"])
def test_https_stays_on_the_name_of_the_certificate(url) -> None:
    made, asked = make_route(url)
    assert made.pick() == url
    assert asked == []


def test_tailscale_if_the_nas_does_not_answer_directly() -> None:
    made, _ = make_route(answers=False)
    assert made.pick() == NAS


def test_trouble_on_the_direct_way_avoids_it_for_a_while() -> None:
    clock = FakeClock()
    made, _ = make_route(clock=clock)
    made.failed(made.pick())
    assert made.pick() == NAS
    clock.now += AVOID_SECONDS
    assert made.pick() == "http://192.168.1.20:8080"


def test_trouble_through_tailscale_does_not_block_the_direct_way() -> None:
    made, _ = make_route()
    made.failed(NAS)
    assert made.pick() == "http://192.168.1.20:8080"


@pytest.mark.parametrize("error", [
    FileNotFoundError("tailscale"), subprocess.TimeoutExpired("tailscale", 20)])
def test_missing_or_hanging_tailscale_is_no_error(monkeypatch, error) -> None:
    def broken(*_args, **_kw):
        raise error

    monkeypatch.setattr(route_module.subprocess, "run", broken)
    assert tailscale_ping("nas") == ""

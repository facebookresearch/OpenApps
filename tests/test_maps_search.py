"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

Place search on the maps page, and why it must never fail silently.

Search used to go straight from the browser to the public Nominatim geocoder.
When that request failed, or came back empty, the panel showed nothing: an
agent on a save-place task saw a dead search box, and the episode scored as an
agent failure. These tests pin the replacement -- a server-side `/maps/search`
with a bundled gazetteer, an in-process cache, bounded retries and per-run
outcome counts -- without touching the network: `requests.get` is always
mocked, and time is a fake clock.
"""

import copy
import json
import re
from pathlib import Path

import hydra
import pytest
import requests
import yaml
from starlette.testclient import TestClient

from open_apps.apps.map_app import geocoder as geo
from open_apps.apps.map_app import main as map_main
from tests.test_maps_layout import render, script

ROOT = Path(__file__).resolve().parent.parent


class FakeClock:
    """`time.monotonic` and `time.sleep` that only move when told to."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(seconds, 0.0)


class FakeResponse:
    def __init__(self, status: int = 200, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeNominatim:
    """Stands in for `requests.get`: plays back `script` one call at a time.

    Each entry is a FakeResponse, or an exception to raise. A Timeout costs
    the full timeout on the fake clock, which is what a real one costs.
    """

    def __init__(self, clock: FakeClock, *script):
        self.clock = clock
        self.script = list(script)
        self.calls: list[dict] = []
        self.started: list[float] = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        self.started.append(self.clock.now)
        assert self.script, f"unexpected request #{len(self.calls)}"
        step = self.script.pop(0)
        if isinstance(step, requests.Timeout):
            self.clock.now += timeout if isinstance(timeout, (int, float)) else max(timeout)
            raise step
        if isinstance(step, Exception):
            raise step
        return step


PARIS = {"display_name": "Paris, Texas, United States", "lat": "33.66", "lon": "-95.55"}


@pytest.fixture
def clock():
    return FakeClock()


def make_geocoder(clock: FakeClock, log=None, **kwargs) -> geo.Geocoder:
    return geo.Geocoder(clock=clock, sleep=clock.sleep, log=log or (lambda msg: None), **kwargs)


def nominatim(monkeypatch, clock, *script) -> FakeNominatim:
    fake = FakeNominatim(clock, *script)
    monkeypatch.setattr(geo.requests, "get", fake)
    return fake


# --- Gazetteer ---------------------------------------------------------------


class TestGazetteer:

    def test_hit_never_touches_the_network(self, monkeypatch, clock):
        fake = nominatim(monkeypatch, clock)
        g = make_geocoder(clock)
        g.search("Eiffel Tower")
        assert fake.calls == []
        assert g.stats()["gazetteer_hit"] == 1

    def test_hit_has_nominatims_shape(self, monkeypatch, clock):
        """The page reads `display_name`, `lat` and `lon` (as strings, the way
        Nominatim sends them), so a gazetteer hit renders and saves exactly
        like a live result."""
        nominatim(monkeypatch, clock)
        (hit,) = make_geocoder(clock).search("Statue of Liberty")
        assert hit["display_name"].startswith("Statue of Liberty,")
        assert isinstance(hit["lat"], str) and isinstance(hit["lon"], str)
        assert float(hit["lat"]) == pytest.approx(40.6892)
        assert float(hit["lon"]) == pytest.approx(-74.0445)

    @pytest.mark.parametrize("query", [
        "eiffel tower", "  The Eiffel Tower!  ", "EIFFEL TOWER, Paris", "Eiffel Tower, Paris, France",
    ])
    def test_queries_are_normalised(self, monkeypatch, clock, query):
        fake = nominatim(monkeypatch, clock)
        (hit,) = make_geocoder(clock).search(query)
        assert hit["display_name"].startswith("Eiffel Tower,")
        assert fake.calls == []

    def test_accents_fold(self):
        assert geo.normalize_query("Paris, Île-de-France") == geo.normalize_query("paris ile de france")

    @pytest.mark.parametrize("a, b", [
        ("51.5, -0.1276", "51.5, 0.1276"),
        ("-33.86, 151.21", "33.86, 151.21"),
        ("51.5", "51 5"),
    ])
    def test_coordinates_keep_sign_and_decimal_point(self, a, b):
        assert geo.normalize_query(a) != geo.normalize_query(b)

    @pytest.mark.parametrize("query, key", [
        ("51.5, -0.1276", "51.5 -0.1276"),
        ("51.5,−0.1276", "51.5 -0.1276"),
        ("Saint-Denis", "saint denis"),
        ("A-1", "a 1"),
        ("Route 66.", "route 66"),
    ])
    def test_number_punctuation(self, query, key):
        assert geo.normalize_query(query) == key

    def test_every_default_landmark_is_bundled(self):
        """The five NYC places of the default content pack, at the pack's own
        coordinates, so a search for one lands on the pin already saved."""
        pack = yaml.safe_load((ROOT / "config/apps/maps/content/default.yaml").read_text())
        g = geo.Geocoder()
        for place in pack["saved_places"]:
            hit = g.gazetteer[geo.normalize_query(place["name"])]
            assert hit["display_name"].split(",")[0] == place["name"]
            assert (float(hit["lat"]), float(hit["lon"])) == pytest.approx((place["lat"], place["lng"]))


def save_place_tasks() -> list[tuple[str, dict]]:
    """Every SavePlaceTask in every task set, composites included."""
    found = []

    def walk(node, key):
        if isinstance(node, dict):
            if str(node.get("_target_", "")).endswith(".SavePlaceTask"):
                found.append((key, node))
            for value in node.values():
                walk(value, key)
        elif isinstance(node, list):
            for value in node:
                walk(value, key)

    for path in sorted((ROOT / "config/tasks").glob("*.yaml")):
        for key, value in (yaml.safe_load(path.read_text()) or {}).items():
            walk(value, f"{path.stem}:{key}")
    return found


SAVE_TASKS = save_place_tasks()


def goal_place(goal: str) -> str:
    """What an agent would type: the place the goal names, e.g. 'Paris, France'.

    "Find the Colosseum in Rome on the map and save it to ..." names the place
    before "save it", so the find / look up phrasing is tried first.
    """
    match = re.search(r"\b(?:find|look up|search for)\s+(.+?)\s+(?:on the map|and)\b", goal, re.IGNORECASE)
    match = match or re.search(r"\b(?:save|add|bookmark|like)\s+(.+?)\s+(?:saved\s+)?(?:to|in)\b", goal, re.IGNORECASE)
    assert match, f"cannot find the place in {goal!r}"
    return match.group(1)


def test_there_are_save_place_tasks():
    assert len(SAVE_TASKS) >= 3


@pytest.mark.parametrize("key,task_cfg", SAVE_TASKS, ids=[k for k, _ in SAVE_TASKS])
def test_gazetteer_hit_scores_as_task_success(monkeypatch, clock, key, task_cfg):
    """Saving the bundled result for a task's place satisfies that task.

    The page saves a result as `name = display_name`, `coords = [lat, lon]`;
    the scorer keeps the first comma-separated part of the name and matches
    coords by ground distance (10 km, or the task's `tolerance_km` -- 0.5 km
    for the Eiffel Tower). A gazetteer that answered the query but failed the
    scorer would just move the silent failure somewhere harder to see.
    """
    fake = nominatim(monkeypatch, clock)
    g = make_geocoder(clock)
    primary = task_cfg["name"].split(",")[0]
    for query in {primary, goal_place(task_cfg["goal"])}:
        results = g.search(query)
        assert results, f"{key}: no gazetteer hit for {query!r}"
        hit = results[0]

        initial = json.loads((ROOT / "tests/states/initial_state.json").read_text())
        current = copy.deepcopy(initial)
        current["map"].append({
            "name": hit["display_name"],
            "coords": [float(hit["lat"]), float(hit["lon"])],
            "markerStyle": {"icon": "map-marker", "color": "blue"},
        })
        task = hydra.utils.instantiate(task_cfg)
        assert task.check_if_task_is_complete(initial, current), (key, query, hit)
    assert fake.calls == []


# --- Network path ------------------------------------------------------------


class TestNetwork:

    def test_success_is_returned_and_cached(self, monkeypatch, clock):
        fake = nominatim(monkeypatch, clock, FakeResponse(200, [PARIS]))
        g = make_geocoder(clock)
        assert g.search("Paris Texas") == [PARIS]
        assert g.search("  paris,  TEXAS ") == [PARIS]
        assert len(fake.calls) == 1
        stats = g.stats()
        assert (stats["network_ok"], stats["cache_hit"], stats["failed"]) == (1, 1, 0)

    def test_request_follows_the_usage_policy(self, monkeypatch, clock):
        """A descriptive User-Agent (Nominatim blocks generic ones) and a
        short, finite timeout (the agent's step waits on this)."""
        fake = nominatim(monkeypatch, clock, FakeResponse(200, [PARIS]))
        make_geocoder(clock).search("Paris Texas", accept_language="de-DE,de;q=0.9")
        call = fake.calls[0]
        assert "OpenApps" in call["headers"]["User-Agent"]
        assert "github.com/facebookresearch/OpenApps" in call["headers"]["User-Agent"]
        assert call["params"]["q"] == "Paris Texas"
        assert call["params"]["format"] == "json"
        assert call["params"]["accept-language"] == "de-DE,de;q=0.9"
        assert call["timeout"] is not None and max(call["timeout"]) <= 3

    def test_genuine_empty_result_is_cached_and_counted(self, monkeypatch, clock):
        fake = nominatim(monkeypatch, clock, FakeResponse(200, []))
        g = make_geocoder(clock)
        assert g.search("Qwxzzy") == []
        assert g.search("qwxzzy") == []
        assert len(fake.calls) == 1
        assert g.stats()["empty"] == 1 and g.stats()["cache_hit"] == 1

    def test_coordinates_with_opposite_signs_are_cached_apart(self, monkeypatch, clock):
        london = {"display_name": "London, England", "lat": "51.5", "lon": "-0.1276"}
        essex = {"display_name": "Romford, England", "lat": "51.5", "lon": "0.1276"}
        fake = nominatim(monkeypatch, clock, FakeResponse(200, [london]), FakeResponse(200, [essex]))
        g = make_geocoder(clock)
        assert g.search("51.5, -0.1276") == [london]
        assert g.search("51.5, 0.1276") == [essex]
        assert len(fake.calls) == 2

    @pytest.mark.parametrize("transient", [
        requests.Timeout("read timed out"),
        requests.ConnectionError("connection reset"),
        FakeResponse(503),
        FakeResponse(502),
        FakeResponse(429),
        FakeResponse(200, ValueError("not JSON")),
    ], ids=["timeout", "connection", "503", "502", "429", "bad-json"])
    def test_transient_failures_are_retried(self, monkeypatch, clock, transient):
        fake = nominatim(monkeypatch, clock, transient, FakeResponse(200, [PARIS]))
        g = make_geocoder(clock)
        assert g.search("Paris Texas") == [PARIS]
        assert len(fake.calls) == 2
        assert g.stats()["network_ok"] == 1 and g.stats()["retries"] == 1

    def test_client_errors_are_not_retried(self, monkeypatch, clock):
        """403 is Nominatim refusing us (policy block); asking again only
        makes it worse."""
        fake = nominatim(monkeypatch, clock, FakeResponse(403), FakeResponse(200, [PARIS]))
        g = make_geocoder(clock)
        with pytest.raises(geo.GeocoderUnavailable):
            g.search("Paris Texas")
        assert len(fake.calls) == 1

    def test_at_most_one_request_per_second(self, monkeypatch, clock):
        """Nominatim's policy is an absolute maximum of 1 request/s. Fast
        failures must not turn the retries into a burst, nor may separate
        searches."""
        fake = nominatim(
            monkeypatch, clock,
            FakeResponse(503), FakeResponse(503), FakeResponse(200, [PARIS]),
            FakeResponse(200, []),
        )
        g = make_geocoder(clock)
        g.search("Paris Texas")
        g.search("somewhere else")
        gaps = [b - a for a, b in zip(fake.started, fake.started[1:])]
        assert len(fake.started) == 4
        assert all(gap >= 1.0 - 1e-9 for gap in gaps), gaps

    def test_gives_up_with_bounded_latency(self, monkeypatch, clock, capsys):
        """Every attempt times out: the search fails in a few seconds, not
        attempts x timeout + backoff, and the failure is logged."""
        lines = []
        fake = nominatim(monkeypatch, clock, *[requests.Timeout("read timed out")] * 10)
        g = make_geocoder(clock, log=lines.append)
        start = clock.now
        with pytest.raises(geo.GeocoderUnavailable):
            g.search("Paris Texas")
        assert clock.now - start <= g.budget + 1e-9
        assert g.budget <= 8
        assert 2 <= len(fake.calls) <= g.attempts
        assert g.stats()["failed"] == 1
        assert len(lines) == 1 and "Paris Texas" in lines[0] and "Timeout" in lines[0]

    def test_failures_are_never_cached(self, monkeypatch, clock):
        fake = nominatim(
            monkeypatch, clock,
            *[requests.ConnectionError("down")] * 3, FakeResponse(200, [PARIS]),
        )
        g = make_geocoder(clock)
        with pytest.raises(geo.GeocoderUnavailable):
            g.search("Paris Texas")
        assert g.search("Paris Texas") == [PARIS]
        assert len(fake.calls) == 4

    def test_long_retry_after_gives_up_instead_of_blowing_the_budget(self, monkeypatch, clock):
        fake = nominatim(monkeypatch, clock, FakeResponse(429, headers={"Retry-After": "60"}), FakeResponse(200, [PARIS]))
        g = make_geocoder(clock)
        with pytest.raises(geo.GeocoderUnavailable):
            g.search("Paris Texas")
        assert len(fake.calls) == 1
        assert clock.now - 1000.0 < g.budget

    def test_reset_stats_keeps_the_cache(self, monkeypatch, clock):
        fake = nominatim(monkeypatch, clock, FakeResponse(200, [PARIS]))
        g = make_geocoder(clock)
        g.search("Paris Texas")
        g.reset_stats()
        assert set(g.stats().values()) == {0}
        g.search("Paris Texas")
        assert len(fake.calls) == 1 and g.stats()["cache_hit"] == 1


# --- Endpoints and page ------------------------------------------------------


@pytest.fixture
def client(monkeypatch, clock):
    """The maps app on the default pack, with a fresh geocoder on a fake clock."""
    render()
    monkeypatch.setattr(map_main, "geocoder", make_geocoder(clock))
    return TestClient(map_main.app)


class TestEndpoints:

    def test_search_answers_from_the_gazetteer(self, monkeypatch, clock, client):
        fake = nominatim(monkeypatch, clock)
        response = client.get("/maps/search", params={"q": "Times Square"})
        assert response.status_code == 200
        assert response.json()[0]["display_name"].startswith("Times Square,")
        assert fake.calls == []

    def test_empty_result_is_200_and_empty(self, monkeypatch, clock, client):
        nominatim(monkeypatch, clock, FakeResponse(200, []))
        response = client.get("/maps/search", params={"q": "Qwxzzy"})
        assert response.status_code == 200 and response.json() == []

    def test_unavailable_is_503_with_the_packs_message(self, monkeypatch, clock, client):
        nominatim(monkeypatch, clock, *[requests.ConnectionError("down")] * 5)
        response = client.get("/maps/search", params={"q": "Paris Texas"})
        assert response.status_code == 503
        assert response.json()["error"] == map_main.LABELS["search_unavailable_label"]

    def test_unavailable_message_is_translated(self, monkeypatch, clock):
        render(extra=("apps/maps/content=german",))
        monkeypatch.setattr(map_main, "geocoder", make_geocoder(clock))
        nominatim(monkeypatch, clock, *[requests.ConnectionError("down")] * 5)
        response = TestClient(map_main.app).get("/maps/search", params={"q": "Paris Texas"})
        assert response.status_code == 503
        assert response.json()["error"] != map_main.LABELS["search_unavailable_label"]

    def test_stats_endpoint_counts_outcomes(self, monkeypatch, clock, client):
        nominatim(monkeypatch, clock, FakeResponse(200, []), *[requests.ConnectionError("down")] * 5)
        client.get("/maps/search", params={"q": "Central Park"})
        client.get("/maps/search", params={"q": "Qwxzzy"})
        client.get("/maps/search", params={"q": "Paris Texas"})
        stats = client.get("/maps/geocoder_stats").json()
        assert stats["gazetteer_hit"] == 1
        assert stats["empty"] == 1
        assert stats["failed"] == 1
        assert stats["network_ok"] == 0

    def test_set_environment_resets_the_counts(self, monkeypatch, clock, client, tmp_path):
        """A reset starts a new episode; its counts must not carry the last one's."""
        nominatim(monkeypatch, clock)
        client.get("/maps/search", params={"q": "Central Park"})
        config = copy.deepcopy(map_main.app.config)
        config.maps.database_path = str(tmp_path / "maps.db")
        map_main.set_environment(config)
        assert client.get("/maps/geocoder_stats").json()["gazetteer_hit"] == 0


class TestPage:

    def test_search_goes_through_the_server(self):
        js = script(render())
        assert "nominatim.openstreetmap.org/search" not in js
        assert "/maps/search?q=" in js

    def test_both_outcomes_have_visible_messages(self):
        js = script(render())
        assert "TEXT.no_results_for_label" in js
        assert "TEXT.search_unavailable_label" in js

    def test_english_messages(self):
        assert "{query}" in map_main.LABELS["no_results_for_label"]
        assert "try again" in map_main.LABELS["search_unavailable_label"].lower()


# --- Recorded with the episode -----------------------------------------------


class TestLauncherRecordsCounts:
    """The launcher reads `/maps/geocoder_stats` after the episode and keeps it
    next to the episode's own results, so an analysis can split map failures
    the geocoder caused from the agent's."""

    @staticmethod
    def launcher(tmp_path):
        from omegaconf import OmegaConf

        from open_apps.launcher import AgentLauncher

        instance = object.__new__(AgentLauncher)
        instance.config = OmegaConf.create({"logs_dir": str(tmp_path)})
        instance.web_app_url = "http://localhost:5001"
        return instance

    def test_counts_are_written_into_the_exp_dir(self, monkeypatch, tmp_path):
        import io

        from open_apps import launcher as launcher_module

        counts = {name: 0 for name in geo.OUTCOMES} | {"failed": 2}
        seen = []

        def urlopen(url, timeout=None):
            seen.append((url, timeout))
            return io.BytesIO(json.dumps(counts).encode())

        monkeypatch.setattr(launcher_module.urllib.request, "urlopen", urlopen)
        stats = self.launcher(tmp_path)._record_geocoder_stats(tmp_path)
        assert stats == counts
        assert json.loads((tmp_path / "geocoder_stats.json").read_text()) == counts
        assert seen == [("http://localhost:5001/maps/geocoder_stats", 5)]

    def test_no_maps_app_records_nothing(self, monkeypatch, tmp_path):
        import urllib.error

        from open_apps import launcher as launcher_module

        def urlopen(url, timeout=None):
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

        monkeypatch.setattr(launcher_module.urllib.request, "urlopen", urlopen)
        assert self.launcher(tmp_path)._record_geocoder_stats(tmp_path) is None
        assert not (tmp_path / "geocoder_stats.json").exists()

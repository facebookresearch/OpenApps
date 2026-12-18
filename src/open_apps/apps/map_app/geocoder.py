"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

Place search for the maps app: a bundled gazetteer, an in-process cache, and
the public Nominatim geocoder behind bounded retries.

Search used to go from the browser straight to Nominatim. When that failed --
rate-limited, slow, down, or no egress on the node -- the panel stayed empty
and nothing recorded it, so a save-place episode lost to the service read as
an agent that could not use a search box. Now the page asks `/maps/search`,
which answers in this order:

1. the gazetteer (`gazetteer.yaml`): the places tasks and content packs
   depend on, at the coordinates the repo already scores against, so the
   queries map tasks need never reach the network;
2. the cache: earlier answers in this process, keyed by normalised query and
   language -- results and genuine empty results, never failures;
3. Nominatim, retried on transient failures within a fixed time budget.

Each search is counted by how it was answered (:meth:`Geocoder.stats`), so an
analysis can tell a search the service failed from one the agent fumbled.
"""

from __future__ import annotations

import collections
import importlib.metadata
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

import requests
import yaml

NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
GAZETTEER_PATH = Path(__file__).with_name("gazetteer.yaml")


def _user_agent() -> str:
    """Nominatim's usage policy requires a User-Agent naming the application;
    generic library agents (python-requests/x.y) get blocked."""
    try:
        version = importlib.metadata.version("open_apps")
    except importlib.metadata.PackageNotFoundError:
        version = "dev"
    return (
        f"OpenApps-maps/{version} (UI-agent research sandbox; "
        "+https://github.com/facebookresearch/OpenApps)"
    )


USER_AGENT = _user_agent()

# How a search was answered. `cache_hit` counts empty cached answers too; `empty`
# is a network answer with no results; `failed` is a search that ran out of
# attempts or time. `retries` counts extra attempts, not searches.
OUTCOMES = ("gazetteer_hit", "cache_hit", "network_ok", "empty", "failed", "retries")


class GeocoderUnavailable(Exception):
    """Nominatim could not answer within the retry budget."""


def normalize_query(query: str) -> str:
    """The cache and gazetteer key for `query`.

    Case, accents, punctuation, runs of whitespace and a leading "the" do not
    change what Nominatim returns, so "The Eiffel Tower!" and "eiffel tower"
    share one entry. Numbers keep their sign and decimal point, so
    "51.5, -0.1276" and "51.5, 0.1276" are different places, while a hyphen
    between words ("Saint-Denis", "A-1") is still punctuation.
    """
    text = unicodedata.normalize("NFKD", query.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    kept = []
    for i, c in enumerate(text):
        before = text[i - 1] if i > 0 else ""
        after = text[i + 1] if i + 1 < len(text) else ""
        if c.isalnum():
            kept.append(c)
        elif c in "-−" and after.isdigit() and not before.isalnum():
            kept.append("-")  # a minus sign, ASCII or U+2212
        elif c == "." and before.isdigit() and after.isdigit():
            kept.append(".")
        else:
            kept.append(" ")
    words = "".join(kept).split()
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def load_gazetteer(path: Path = GAZETTEER_PATH) -> dict[str, dict]:
    """Normalised query -> Nominatim-shaped result, from `gazetteer.yaml`.

    Results carry `display_name`, `lat` and `lon` as strings, the fields and
    types Nominatim sends and the page reads, so a gazetteer hit renders and
    saves exactly like a live one. Each entry answers its display name, its
    first comma-separated part and its aliases.
    """
    entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    table: dict[str, dict] = {}
    for entry in entries:
        result = {
            "display_name": entry["display_name"],
            "lat": str(entry["lat"]),
            "lon": str(entry["lon"]),
            "name": entry["display_name"].split(",", 1)[0].strip(),
        }
        keys = [entry["display_name"], result["name"], *entry.get("aliases", [])]
        for key in keys:
            table.setdefault(normalize_query(key), result)
    return table


class _RateLimiter:
    """Spaces request starts at least `min_interval` apart, across threads.

    FastAPI runs the sync search endpoint in a thread pool, so two searches can
    race; each reserves the next free slot under the lock and sleeps outside it.
    """

    def __init__(self, min_interval: float, clock: Callable[[], float], sleep: Callable[[float], None]):
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_slot = float("-inf")

    def acquire(self, latest: float) -> bool:
        """Wait for a slot; False (without waiting) if none starts by `latest`."""
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot)
            if slot > latest:
                return False
            self._next_slot = slot + self.min_interval
        if slot > now:
            self._sleep(slot - now)
        return True


class Geocoder:
    """Answers place searches; see the module docstring for the order.

    The defaults keep a failed search to about `budget` seconds, because the
    agent's step is waiting on it: up to `attempts` requests of at most
    `attempt_timeout` each, `backoff` doubling between them, never two request
    starts within `min_interval` (Nominatim's policy: at most 1 request/s), and
    no attempt started that could not finish inside the budget. The timeout is
    requests' per-socket-operation timeout, so a response that trickles in
    could overrun it; Nominatim's answers are a few KB.

    `clock`, `sleep` and `log` are injectable so tests run on a fake clock.
    """

    def __init__(
        self,
        gazetteer: dict[str, dict] | None = None,
        *,
        url: str = NOMINATIM_SEARCH_URL,
        user_agent: str = USER_AGENT,
        attempts: int = 3,
        attempt_timeout: float = 2.0,
        budget: float = 6.0,
        backoff: float = 0.5,
        min_interval: float = 1.0,
        cache_size: int = 512,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = lambda msg: print(msg, flush=True),
    ):
        self.gazetteer = load_gazetteer() if gazetteer is None else gazetteer
        self.url = url
        self.user_agent = user_agent
        self.attempts = attempts
        self.attempt_timeout = attempt_timeout
        self.budget = budget
        self.backoff = backoff
        self.cache_size = cache_size
        self._clock = clock
        self._sleep = sleep
        self._log = log
        self._limiter = _RateLimiter(min_interval, clock, sleep)
        self._cache: collections.OrderedDict[tuple[str, str], list] = collections.OrderedDict()
        self._lock = threading.Lock()
        self._counts = collections.Counter()

    # --- counts --------------------------------------------------------------

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {name: self._counts[name] for name in OUTCOMES}

    def reset_stats(self) -> None:
        """Zero the counts (a new episode); the cache is still valid and kept."""
        with self._lock:
            self._counts.clear()

    def _count(self, outcome: str) -> None:
        with self._lock:
            self._counts[outcome] += 1

    # --- search --------------------------------------------------------------

    def search(self, query: str, accept_language: str | None = None) -> list[dict]:
        """Results for `query`, possibly empty; raises GeocoderUnavailable.

        `accept_language` is forwarded so Nominatim names places in the
        browser's language, as it did when the browser asked it directly;
        it is part of the cache key for the same reason.
        """
        key = normalize_query(query)
        if not key:
            return []
        if key in self.gazetteer:
            self._count("gazetteer_hit")
            return [dict(self.gazetteer[key])]
        cache_key = (key, accept_language or "")
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.move_to_end(cache_key)
        if cached is not None:
            self._count("cache_hit")
            return [dict(r) for r in cached]

        results = self._fetch(query, accept_language)
        self._count("network_ok" if results else "empty")
        with self._lock:
            self._cache[cache_key] = results
            while len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return [dict(r) for r in results]

    def _fetch(self, query: str, accept_language: str | None) -> list[dict]:
        params = {"q": query, "format": "json"}
        if accept_language:
            params["accept-language"] = accept_language
        headers = {"User-Agent": self.user_agent}
        # Below this, an attempt cannot plausibly complete; don't start one.
        min_attempt = min(0.5, self.attempt_timeout)
        deadline = self._clock() + self.budget
        last_error = "no attempt fit in the time budget"
        retry_after = 0.0
        made = 0
        for attempt in range(self.attempts):
            if attempt:
                delay = max(self.backoff * 2 ** (attempt - 1), retry_after)
                if self._clock() + delay + min_attempt > deadline:
                    break
                self._sleep(delay)
            if not self._limiter.acquire(deadline - min_attempt):
                break
            timeout = min(self.attempt_timeout, deadline - self._clock())
            if timeout < min_attempt:
                break
            made += 1
            if attempt:
                self._count("retries")
            retry_after = 0.0
            try:
                response = requests.get(self.url, params=params, headers=headers, timeout=(timeout, timeout))
            except (requests.Timeout, requests.ConnectionError) as e:
                last_error = f"{type(e).__name__}: {e}"
                continue
            except requests.RequestException as e:
                last_error = f"{type(e).__name__}: {e}"
                break
            status = response.status_code
            if status == 429 or status >= 500:
                last_error = f"HTTP {status}"
                retry_after = _retry_after_seconds(response)
                continue
            if status != 200:
                # 4xx other than 429: the request itself is refused (403 is
                # Nominatim blocking us). Asking again cannot help.
                last_error = f"HTTP {status}"
                break
            try:
                data = response.json()
            except ValueError:
                # An HTML error page with a 200: the service is struggling.
                last_error = "response was not JSON"
                continue
            if not isinstance(data, list):
                last_error = f"unexpected response: {type(data).__name__}"
                break
            return data
        self._count("failed")
        self._log(
            f"[maps] geocoder failed for {query!r} after {made} attempt(s): {last_error}"
        )
        raise GeocoderUnavailable(last_error)


def _retry_after_seconds(response) -> float:
    """A numeric Retry-After header, else 0. A wait longer than the budget
    makes the next attempt not fit, so the search fails fast instead."""
    value = (getattr(response, "headers", None) or {}).get("Retry-After")
    try:
        return max(float(value), 0.0)
    except (TypeError, ValueError):
        return 0.0

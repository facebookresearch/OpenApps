"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The calendar's event forms, through the app's own TestClient:

* A refused Add Event submission comes back as the form, filled in with what
  was typed, under the error.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.calendar_app import main as cal


@pytest.fixture
def calendar_env(tmp_path):
    """`calendar_env(layout=, content=)` -> a TestClient on a freshly seeded
    calendar. Restores the module globals other test modules set."""
    saved = {n: getattr(cal, n) for n in ("events", "logo_title_container") if hasattr(cal, n)}
    saved_config = getattr(cal.app, "config", None)

    def _env(layout: str = "default", content: str = "default") -> TestClient:
        with initialize(version_base=None, config_path="../config/"):
            config = compose(
                config_name="config",
                overrides=[
                    f"logs_dir={tmp_path / f'{layout}-{content}'}",
                    f"apps/calendar/layout={layout}",
                    f"apps/calendar/content={content}",
                ],
            )
        Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()):
            cal.set_environment(config.apps)
        return TestClient(cal.app)

    yield _env

    for name, value in saved.items():
        setattr(cal, name, value)
    if saved_config is not None:
        cal.app.config = saved_config


def soup_of(response) -> BeautifulSoup:
    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    return soup


# ---- Add Event: a refused submission keeps what was typed ------------------


FILLED = {
    "title": "Quarterly planning",
    "date": "March 3rd",
    "description": "Bring the roadmap & budget",
    "url": "https://example.com/plan",
    "invitees": "Ana, Ben",
    "location": "Room 4",
    "recurring": "monthly",
}


class TestCreateFormErrors:

    @pytest.mark.parametrize(
        "change, message",
        [
            ({}, "Invalid date format"),
            ({"date": "2030-02-30"}, "Invalid date format"),
            ({"title": ""}, "No content provided"),
            ({"date": ""}, "No content provided"),
        ],
        ids=["words", "no-such-day", "no-title", "no-date"],
    )
    def test_the_form_comes_back_filled_in(self, calendar_env, change, message):
        client = calendar_env()
        before = client.get("/calendar_all").json()
        submitted = {**FILLED, **change}
        response = client.post("/calendar/create_event/save_text", data=submitted, follow_redirects=False)
        assert response.status_code == 422
        soup = soup_of(response)
        assert soup.select_one(".error-message").get_text(strip=True) == message
        form = soup.select_one("form[action='/calendar/create_event/save_text']")
        for name in ("title", "date", "url", "invitees", "location"):
            assert form.select_one(f"input[name={name}]").get("value", "") == submitted[name]
        assert form.select_one("textarea[name=description]").get_text() == submitted["description"]
        selected = form.select("select[name=recurring] option[selected]")
        assert [o["value"] for o in selected] == [submitted["recurring"]]
        assert client.get("/calendar_all").json() == before

    def test_the_error_is_localized(self, calendar_env):
        client = calendar_env(content="german")
        response = client.post("/calendar/create_event/save_text", data=FILLED, follow_redirects=False)
        soup = soup_of(response)
        assert soup.select_one(".error-message").get_text(strip=True).startswith("Ungültiges Datumsformat")
        assert soup.select_one("input[name=title]")["value"] == FILLED["title"]

    def test_a_fresh_form_is_empty(self, calendar_env):
        soup = soup_of(calendar_env().get("/calendar/create_event"))
        assert soup.select_one(".error-message") is None
        assert soup.select_one("input[name=title]").get("value") is None
        assert [o["value"] for o in soup.select("select[name=recurring] option[selected]")] == ["none"]

    def test_a_valid_submission_still_saves_and_redirects(self, calendar_env):
        client = calendar_env()
        response = client.post(
            "/calendar/create_event/save_text", data={**FILLED, "date": "2030-03-03"}, follow_redirects=False
        )
        assert response.status_code == 303 and response.headers["location"] == "/calendar"
        saved = next(e for e in client.get("/calendar_all").json() if e["title"] == FILLED["title"])
        assert saved["recurring"] == "monthly" and saved["location"] == "Room 4"

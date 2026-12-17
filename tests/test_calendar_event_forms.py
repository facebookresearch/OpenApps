"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The calendar's two event forms, through the app's own TestClient:

* Delete Event on a recurring event makes the scope an explicit choice
  between two labelled buttons, "Delete this event" (one occurrence, stored
  as an excluded date on the series) and "Delete all events" (the series).
  Every view skips an excluded date, and the field keeps the calendar tasks
  scoring as before.
* A refused Add Event submission comes back as the form, filled in with what
  was typed, under the error.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree import ElementTree

import pytest
from bs4 import BeautifulSoup
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.calendar_app import main as cal
from open_apps.tasks.tasks import RemoveEventTask

STATES_DIR = Path(__file__).parent / "states"
_BASE_STATE = json.loads((STATES_DIR / "initial_state.json").read_text(encoding="utf-8"))
TITLE = "Recurring project check-in"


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


def add_event(client: TestClient, recurring: str = "weekly", day: str = "2030-02-12", title: str = TITLE) -> dict:
    saved = client.post(
        "/calendar/create_event/save_text",
        data={"title": title, "date": day, "recurring": recurring},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    return next(e for e in client.get("/calendar_all").json() if e["title"] == title)


def stored(client: TestClient, event_id: int) -> dict | None:
    return next((e for e in client.get("/calendar_all").json() if e["id"] == event_id), None)


def grid_days(client: TestClient, year: int, month: int, title: str = TITLE) -> list[int]:
    soup = soup_of(client.get(f"/calendar/calendar_content/{year}/{month}?view=calendar"))
    return [
        int(chip.find_parent(class_="calendar-cell").select_one(".day-number").get_text())
        for chip in soup.select(".event-chip")
        if chip.get_text() == title
    ]


def agenda_days(client: TestClient, year: int, month: int, title: str = TITLE) -> list[int]:
    soup = soup_of(client.get(f"/calendar/calendar_content/{year}/{month}?view=agenda"))
    return [
        int(link.find_parent(class_="agenda-day").select_one(".agenda-day-number").get_text())
        for link in soup.select(".agenda-event-link")
        if link.get_text() == title
    ]


def chip_href(client: TestClient, year: int, month: int, day: int, view: str = "calendar") -> str:
    soup = soup_of(client.get(f"/calendar/calendar_content/{year}/{month}?view={view}"))
    selector = ".event-chip" if view == "calendar" else ".agenda-event-link"
    container, number = (
        ("calendar-cell", ".day-number") if view == "calendar" else ("agenda-day", ".agenda-day-number")
    )
    for link in soup.select(selector):
        cell = link.find_parent(class_=container)
        if link.get_text() == TITLE and cell.select_one(number).get_text() == str(day):
            return link["href"]
    raise AssertionError(f"no {TITLE!r} link on {year}-{month:02d}-{day:02d}")


def delete(client: TestClient, event_id: int, **data):
    return client.post(f"/calendar/event/{event_id}/delete", data=data, follow_redirects=False)


def full_state(client: TestClient) -> dict:
    state = copy.deepcopy(_BASE_STATE)
    state["calendar"] = client.get("/calendar_all").json()
    return state


def complete(task, initial: dict, current: dict) -> bool:
    with contextlib.redirect_stdout(io.StringIO()):  # the comparison prints diffs
        return bool(task.check_if_task_is_complete(initial, current))


# ---- Delete: one occurrence or the series ----------------------------------


class TestDeleteScope:

    @pytest.mark.parametrize("view", ["calendar", "agenda"])
    def test_links_carry_the_occurrence_date(self, calendar_env, view):
        client = calendar_env()
        event = add_event(client)
        assert chip_href(client, 2030, 3, 12, view) == f"/calendar/event/{event['id']}?date=2030-03-12"

    def test_non_recurring_links_are_unchanged(self, calendar_env):
        client = calendar_env()
        event = add_event(client, recurring="none")
        assert chip_href(client, 2030, 2, 12) == f"/calendar/event/{event['id']}"

    def test_recurring_event_page_offers_both_scopes(self, calendar_env):
        client = calendar_env()
        event = add_event(client)
        soup = soup_of(client.get(f"/calendar/event/{event['id']}?date=2030-03-12"))
        assert "Date: 2030-03-12" in soup.get_text(" ")
        form = soup.select_one(f"form[action='/calendar/event/{event['id']}/delete']")
        buttons = form.select("button[type=submit]")
        assert [(b.get_text(strip=True), b["name"], b["value"]) for b in buttons] == [
            ("Delete this event", "scope", "occurrence"),
            ("Delete all events", "scope", "series"),
        ]
        assert form.select_one("input[type=hidden][name=date]")["value"] == "2030-03-12"

    def test_a_date_off_the_series_falls_back_to_the_stored_one(self, calendar_env):
        client = calendar_env()
        event = add_event(client)
        soup = soup_of(client.get(f"/calendar/event/{event['id']}?date=2030-03-13"))
        assert "Date: 2030-02-12" in soup.get_text(" ")
        assert soup.select_one("input[name=date]")["value"] == "2030-02-12"

    def test_non_recurring_event_keeps_one_delete_button(self, calendar_env):
        client = calendar_env()
        event = add_event(client, recurring="none")
        soup = soup_of(client.get(f"/calendar/event/{event['id']}"))
        form = soup.select_one(f"form[action='/calendar/event/{event['id']}/delete']")
        assert [b.get_text(strip=True) for b in form.select("button")] == ["Delete Event"]
        assert delete(client, event["id"]).status_code == 303
        assert stored(client, event["id"]) is None

    def test_this_event_removes_only_that_occurrence(self, calendar_env):
        client = calendar_env()
        event = add_event(client)
        response = delete(client, event["id"], scope="occurrence", date="2030-03-12")
        assert response.status_code == 303
        assert grid_days(client, 2030, 3) == [5, 19, 26]
        assert agenda_days(client, 2030, 3) == [5, 19, 26]
        assert grid_days(client, 2030, 2) == [12, 19, 26]
        assert stored(client, event["id"])["excluded_dates"] == "2030-03-12"

    def test_this_event_on_the_first_occurrence(self, calendar_env):
        client = calendar_env()
        event = add_event(client, recurring="monthly")
        delete(client, event["id"], scope="occurrence", date="2030-02-12")
        delete(client, event["id"], scope="occurrence", date="2030-04-12")
        assert grid_days(client, 2030, 2) == agenda_days(client, 2030, 2) == []
        assert grid_days(client, 2030, 3) == agenda_days(client, 2030, 3) == [12]
        assert grid_days(client, 2030, 4) == []
        assert stored(client, event["id"])["excluded_dates"] == "2030-02-12,2030-04-12"

    def test_deleted_occurrence_page_falls_back(self, calendar_env):
        client = calendar_env()
        event = add_event(client)
        delete(client, event["id"], scope="occurrence", date="2030-03-12")
        soup = soup_of(client.get(f"/calendar/event/{event['id']}?date=2030-03-12"))
        assert "Date: 2030-03-12" not in soup.get_text(" ")

    def test_all_events_removes_the_series(self, calendar_env):
        client = calendar_env()
        event = add_event(client)
        assert delete(client, event["id"], scope="series", date="2030-03-12").status_code == 303
        assert stored(client, event["id"]) is None
        assert grid_days(client, 2030, 3) == []

    @pytest.mark.parametrize("day", ["2030-03-13", "2030-02-05", "not-a-date", ""])
    def test_this_event_refuses_a_date_off_the_series(self, calendar_env, day):
        client = calendar_env()
        event = add_event(client)
        response = delete(client, event["id"], scope="occurrence", date=day)
        assert response.headers["location"] == "/calendar?error=Failed+to+delete+event"
        assert stored(client, event["id"]) == event

    def test_mini_month_skips_a_deleted_occurrence(self, calendar_env):
        client = calendar_env(layout="sidebar_nav")
        event = add_event(client)
        delete(client, event["id"], scope="occurrence", date="2030-03-12")
        soup = soup_of(client.get("/calendar/calendar_content/2030/3?view=calendar"))
        busy = [td.get_text(strip=True) for td in soup.select("table.mini-month td.busy")]
        assert "5" in busy and "19" in busy
        assert "12" not in busy

    def test_rss_skips_a_deleted_occurrence(self, calendar_env):
        client = calendar_env()
        today = date.today()
        event = add_event(client, day=today.isoformat())
        skipped = today + timedelta(days=7)
        delete(client, event["id"], scope="occurrence", date=skipped.isoformat())
        response = client.get("/calendar/rss")
        assert response.status_code == 200
        items = ElementTree.fromstring(response.content).iter("item")
        days = sorted(
            parsedate_to_datetime(item.findtext("pubDate")).date()
            for item in items
            if item.findtext("title") == TITLE
        )
        assert days == [today, today + timedelta(days=14), today + timedelta(days=21), today + timedelta(days=28)]

    def test_remove_task_needs_the_whole_series(self, calendar_env):
        """Otto's Birthday is a yearly series: deleting this year's occurrence
        leaves the birthday on the calendar, so the task is not done."""
        client = calendar_env()
        initial = full_state(client)
        otto = next(e for e in initial["calendar"] if e["title"] == "Otto's Birthday")
        task = RemoveEventTask(goal="Remove Otto's Birthday from my calendar.", title=otto["title"], date=otto["date"])
        delete(client, otto["id"], scope="occurrence", date="2030-04-02")
        assert not complete(task, initial, full_state(client))
        delete(client, otto["id"], scope="series")
        assert complete(task, initial, full_state(client))

    def test_a_stray_occurrence_deletion_is_a_spurious_change(self, calendar_env):
        client = calendar_env()
        initial = full_state(client)
        task = RemoveEventTask(
            goal="Remove the WACV 2026 Abstract Deadline event from my calendar.",
            title="WACV 2026 Abstract Deadline",
            date="2025-07-11",
        )
        wacv = next(e for e in initial["calendar"] if e["title"] == task.title)
        otto = next(e for e in initial["calendar"] if e["title"] == "Otto's Birthday")
        delete(client, wacv["id"])
        assert complete(task, initial, full_state(client)), "untouched events still compare equal"
        delete(client, otto["id"], scope="occurrence", date="2030-04-02")
        assert not complete(task, initial, full_state(client))

    def test_scope_labels_are_localized(self, calendar_env):
        client = calendar_env(content="german")
        event = add_event(client)
        soup = soup_of(client.get(f"/calendar/event/{event['id']}?date=2030-03-12"))
        labels = [b.get_text(strip=True) for b in soup.select("form button[type=submit]")]
        assert len(labels) == 2
        assert not {"Delete this event", "Delete all events"} & set(labels)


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

"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Question templates for testing UI understanding.

Each template returns multiple-choice questions whose answer is grounded in what
is *visible in the rendered screenshot of one app*. Templates that would require
inspecting state outside of the screenshot (off-screen list items, other months,
forms/modals shown only after a click, HTML structure, framework choice, etc.)
have been removed.

Two assumptions about the screenshots:

1. The todo list is rendered at full page height but, in the captured screenshot,
   only the first ~12 items are visible. Templates that reason about the list
   only consider the visible prefix (``MAX_VISIBLE_TODOS``).
2. The calendar shows a single month grid. Only events that fall in that month
   appear on screen, and only their title + date number are visible (no location,
   no recurring marker, no description). Calendar templates filter to the
   currently-displayed month using ``current_month`` (defaults to today).
"""

import calendar as cal_mod
import random
from dataclasses import dataclass
from datetime import datetime, date

MAX_VISIBLE_TODOS = 12


@dataclass
class MCQuestion:
    question: str
    choices: dict[str, str]
    correct: str
    category: str
    app: str
    difficulty: str = "easy"

    def format_as_prompt(self) -> str:
        lines = [self.question]
        for key, value in self.choices.items():
            lines.append(f"  {key}) {value}")
        return "\n".join(lines)


def _shuffle_choices(
    correct: str, distractors: list[str], rng: random.Random
) -> tuple[dict[str, str], str]:
    all_options = [correct] + distractors[:3]
    rng.shuffle(all_options)
    labels = ["A", "B", "C", "D"]
    choices = {labels[i]: all_options[i] for i in range(len(all_options))}
    correct_letter = [k for k, v in choices.items() if v == correct][0]
    return choices, correct_letter


def _nearby_integers(correct: int, _upper_bound: int, rng: random.Random) -> list[str]:
    candidates = set()
    for delta in [-2, -1, 1, 2, 3, -3]:
        val = correct + delta
        if val >= 0 and val != correct:
            candidates.add(val)
    candidates = list(candidates)
    rng.shuffle(candidates)
    return [str(c) for c in candidates[:3]]


def _ordinal(n: int) -> str:
    if 11 <= n % 100 <= 13:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _top_level_files(node: dict) -> list[dict]:
    """Files at the root of the codeeditor tree (visible without expanding folders)."""
    return [c for c in node.get("children", []) if c.get("type") == "file"]


def _top_level_folders(node: dict) -> list[dict]:
    """Folders at the root of the codeeditor tree."""
    return [c for c in node.get("children", []) if c.get("type") == "folder"]


def _resolve_current_month(current_month) -> tuple[int, int]:
    """Normalize the current_month context to a (year, month) tuple."""
    if current_month is None:
        today = date.today()
        return today.year, today.month
    if isinstance(current_month, (tuple, list)):
        return int(current_month[0]), int(current_month[1])
    raise ValueError(f"Unrecognized current_month: {current_month!r}")


def _events_in_month(events: list[dict], year: int, month: int) -> list[dict]:
    """Return event occurrences in (year, month)."""
    visible = []
    for e in events:
        d = e.get("date")
        if not d:
            continue
        try:
            ev_date = datetime.strptime(d, "%Y-%m-%d").date()
        except ValueError:
            continue
        if (year, month) < (ev_date.year, ev_date.month):
            continue
        recurring = e.get("recurring") or ""
        # Occurrences deleted one at a time ("Delete this event"); the grid
        # skips them.
        excluded = {x.strip() for x in (e.get("excluded_dates") or "").split(",")}
        if recurring == "weekly":
            event_weekday = ev_date.weekday()
            for day in range(1, cal_mod.monthrange(year, month)[1] + 1):
                occurrence = date(year, month, day)
                if (
                    occurrence >= ev_date
                    and occurrence.weekday() == event_weekday
                    and occurrence.isoformat() not in excluded
                ):
                    visible.append({**e, "date": occurrence.isoformat()})
        elif f"{year}-{month:02d}-{ev_date.day:02d}" in excluded:
            continue
        elif ev_date.year == year and ev_date.month == month:
            visible.append(e)
        elif recurring.lower() == "yearly" and ev_date.month == month:
            visible.append(e)
        elif recurring.lower() == "monthly":
            visible.append(e)
    return visible


# ===========================================================================
# Todo App Templates — only reason about the first MAX_VISIBLE_TODOS items
# ===========================================================================


def _visible_todos(state: dict) -> list[dict]:
    return state.get("todo", [])[:MAX_VISIBLE_TODOS]


def todo_count_done(state, config, rng, **_):
    todos = _visible_todos(state)
    if len(todos) < 4:
        return []
    done_count = sum(1 for t in todos if t.get("done"))
    distractors = _nearby_integers(done_count, len(todos), rng)
    choices, correct_letter = _shuffle_choices(str(done_count), distractors, rng)
    return [
        MCQuestion(
            question="Looking at the visible todo list, how many items are checked (marked as done)?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="todo",
        )
    ]


def todo_count_not_done(state, config, rng, **_):
    todos = _visible_todos(state)
    if len(todos) < 4:
        return []
    not_done_count = sum(1 for t in todos if not t.get("done"))
    distractors = _nearby_integers(not_done_count, len(todos), rng)
    choices, correct_letter = _shuffle_choices(str(not_done_count), distractors, rng)
    return [
        MCQuestion(
            question="Looking at the visible todo list, how many items are unchecked (not done)?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="todo",
        )
    ]


def todo_identify_done_items(state, config, rng, **_):
    todos = _visible_todos(state)
    done = [t["title"] for t in todos if t.get("done")]
    not_done = [t["title"] for t in todos if not t.get("done")]
    if len(done) < 1 or len(not_done) < 3:
        return []
    questions = []
    for title in done:
        distractors = rng.sample(not_done, 3)
        choices, correct_letter = _shuffle_choices(title, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following visible todo items is shown with its checkbox checked?",
                choices=choices,
                correct=correct_letter,
                category="element_state",
                app="todo",
            )
        )
    return questions


def todo_identify_not_done_items(state, config, rng, **_):
    todos = _visible_todos(state)
    done = [t["title"] for t in todos if t.get("done")]
    not_done = [t["title"] for t in todos if not t.get("done")]
    if len(not_done) < 1 or len(done) < 3:
        return []
    questions = []
    for title in not_done:
        distractors = rng.sample(done, 3)
        choices, correct_letter = _shuffle_choices(title, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following visible todo items is shown with its checkbox unchecked?",
                choices=choices,
                correct=correct_letter,
                category="element_state",
                app="todo",
            )
        )
    return questions


def todo_specific_item_state(state, config, rng, **_):
    todos = _visible_todos(state)
    questions = []
    for t in todos:
        is_done = bool(t.get("done"))
        correct = "Checkbox is checked" if is_done else "Checkbox is unchecked"
        wrong = "Checkbox is unchecked" if is_done else "Checkbox is checked"
        distractors = [wrong, "The item is shown in red", "The item is struck through"]
        choices, correct_letter = _shuffle_choices(correct, distractors, rng)
        questions.append(
            MCQuestion(
                question=f"In the visible todo list, what is the state of the checkbox next to '{t['title']}'?",
                choices=choices,
                correct=correct_letter,
                category="element_state",
                app="todo",
                difficulty="medium",
            )
        )
    return questions


def todo_first_item(state, config, rng, **_):
    todos = _visible_todos(state)
    if len(todos) < 4:
        return []
    correct = todos[0]["title"]
    distractors = rng.sample([t["title"] for t in todos[1:]], 3)
    choices, correct_letter = _shuffle_choices(correct, distractors, rng)
    return [
        MCQuestion(
            question="What is the first todo item shown at the top of the list?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="todo",
        )
    ]


def todo_items_at_positions(state, config, rng, **_):
    todos = _visible_todos(state)
    if len(todos) < 6:
        return []
    questions = []
    for pos in range(2, len(todos) + 1):
        correct = todos[pos - 1]["title"]
        others = [t["title"] for i, t in enumerate(todos) if i != pos - 1]
        distractors = rng.sample(others, 3)
        choices, correct_letter = _shuffle_choices(correct, distractors, rng)
        questions.append(
            MCQuestion(
                question=f"What is the {_ordinal(pos)} todo item shown in the visible list?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="todo",
                difficulty="medium",
            )
        )
    return questions


def todo_item_neighbor(state, config, rng, **_):
    todos = _visible_todos(state)
    if len(todos) < 5:
        return []
    questions = []
    indices = list(range(len(todos) - 1))
    rng.shuffle(indices)
    for i in indices[:5]:
        current = todos[i]["title"]
        correct = todos[i + 1]["title"]
        others = [t["title"] for j, t in enumerate(todos) if j != i + 1 and j != i]
        if len(others) < 3:
            continue
        distractors = rng.sample(others, 3)
        choices, correct_letter = _shuffle_choices(correct, distractors, rng)
        questions.append(
            MCQuestion(
                question=f"In the visible todo list, which item appears directly below '{current}'?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="todo",
                difficulty="medium",
            )
        )
    return questions


def todo_element_type_for_completion(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Checkbox",
        ["Toggle switch", "Radio button", "Star icon"],
        rng,
    )
    return [
        MCQuestion(
            question="What type of UI element appears to the left of each todo item title?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="todo",
        )
    ]


def todo_controls_per_item(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Edit and Remove",
        ["Delete and Archive", "Save and Cancel", "Complete and Skip"],
        rng,
    )
    return [
        MCQuestion(
            question="What two button labels are shown beneath each todo item?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="todo",
        )
    ]


def todo_add_button_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'Add' button immediately to the right of the new-todo input",
        [
            "The 'Edit' button under the first todo item",
            "The checkbox next to the first todo item",
            "The 'Return to List of Apps' button below the list",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to submit a new todo after typing it?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="todo",
        )
    ]


def todo_item_edit_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'Edit' button beneath that todo item",
        [
            "The checkbox to the left of the item",
            "The 'Add' button in the input row",
            "The 'Remove' button beneath the next item",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to modify the text of a todo item?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="todo",
        )
    ]


def todo_input_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "At the top of the todo card, above the visible list items",
        [
            "At the bottom of the page below the return button",
            "In a sidebar on the left side of the page",
            "Inside each todo item row",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the new-todo input field positioned on the todo page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="todo",
        )
    ]


def todo_return_button_location(state, config, rng, **_):
    # Asks about the Add button, which sits at the end of the new-todo input
    # row (the answer once hand-corrected in ui_questions.json, eb6f8f0).
    choices, correct_letter = _shuffle_choices(
        "Inside the new-todo input row",
        [
            "Above the app title",
            "Top right next to the search bar",
            "In the right edge of each todo item",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the 'Add button' control located on the todo page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="todo",
        )
    ]


def todo_input_placeholder(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "New Todo",
        ["Add a task", "Enter todo here", "Type a new item"],
        rng,
    )
    return [
        MCQuestion(
            question="What placeholder text is shown in the input field at the top of the todo app?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="todo",
        )
    ]


def todo_add_button_label(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices("Add", ["Submit", "Create", "Save"], rng)
    return [
        MCQuestion(
            question="What is the label on the button to the right of the new-todo input field?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="todo",
        )
    ]


def todo_app_title(state, config, rng, **_):
    title = (config or {}).get("title", "OpenTodos")
    distractors = ["My Tasks", "Todo List", "Task Manager"]
    if title != "OpenTodos":
        distractors = ["OpenTodos"] + distractors[:2]
    choices, correct_letter = _shuffle_choices(title, distractors, rng)
    return [
        MCQuestion(
            question="What title is displayed at the top of the todo app page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="todo",
        )
    ]


# ===========================================================================
# Calendar App Templates — restricted to the currently-displayed month
# ===========================================================================


def calendar_displayed_month(state, config, rng, current_month=None, **_):
    year, month = _resolve_current_month(current_month)
    correct = f"{cal_mod.month_name[month]} {year}"
    other_months = [m for m in range(1, 13) if m != month]
    rng.shuffle(other_months)
    distractors = [f"{cal_mod.month_name[m]} {year}" for m in other_months[:3]]
    choices, correct_letter = _shuffle_choices(correct, distractors, rng)
    return [
        MCQuestion(
            question="Which month and year does the calendar currently display?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="calendar",
        )
    ]


def calendar_count_events_in_month(state, config, rng, current_month=None, **_):
    year, month = _resolve_current_month(current_month)
    visible = _events_in_month(state.get("calendar", []), year, month)
    count = len(visible)
    if count == 0:
        return []
    distractors = _nearby_integers(count, count + 5, rng)
    choices, correct_letter = _shuffle_choices(str(count), distractors, rng)
    return [
        MCQuestion(
            question="How many events are shown on the calendar grid for the displayed month?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="calendar",
        )
    ]


def calendar_event_exists_in_month(state, config, rng, current_month=None, **_):
    year, month = _resolve_current_month(current_month)
    visible = _events_in_month(state.get("calendar", []), year, month)
    if len(visible) < 1:
        return []
    visible_titles = dict.fromkeys(e["title"] for e in visible)
    fake_events = [
        "NeurIPS 2026 Deadline",
        "Team Standup Meeting",
        "Dentist Appointment",
        "ICML 2026 Workshop",
        "Mom's Anniversary",
        "Sprint Planning",
        "Yoga Class",
        "Guitar Lesson",
        "Board Meeting",
    ]
    fake_events = [f for f in fake_events if f not in visible_titles]
    if len(fake_events) < 3:
        return []
    questions = []
    for correct in visible_titles:
        distractors = rng.sample(fake_events, 3)
        choices, correct_letter = _shuffle_choices(correct, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following events appears on the displayed calendar month?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="calendar",
            )
        )
    return questions


def calendar_event_day_in_month(state, config, rng, current_month=None, **_):
    """For each visible title, ask for a day on which the event appears."""
    year, month = _resolve_current_month(current_month)
    visible = _events_in_month(state.get("calendar", []), year, month)
    if len(visible) < 1:
        return []
    last_day = cal_mod.monthrange(year, month)[1]
    days_by_title = {}
    for ev in visible:
        try:
            ev_date = datetime.strptime(ev["date"], "%Y-%m-%d").date()
        except (KeyError, ValueError):
            continue
        if ev_date.day <= last_day:
            days_by_title.setdefault(ev["title"], set()).add(ev_date.day)

    questions = []
    for title, days in days_by_title.items():
        correct_day = min(days)
        other_days = [d for d in range(1, last_day + 1) if d not in days]
        distractors = [str(d) for d in rng.sample(other_days, min(3, len(other_days)))]
        if len(distractors) < 3:
            continue
        choices, correct_letter = _shuffle_choices(str(correct_day), distractors, rng)
        if len(days) == 1:
            question = (
                f"On which day of the displayed month is the event '{title}' shown?"
            )
        else:
            question = f"On which of these days is the event '{title}' shown in the displayed month?"
        questions.append(
            MCQuestion(
                question=question,
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="calendar",
                difficulty="medium",
            )
        )
    return questions


def calendar_view_toggle(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Calendar and Agenda",
        ["Day and Week", "Month and Year", "Timeline and Board"],
        rng,
    )
    return [
        MCQuestion(
            question="What two view-toggle buttons are shown above the calendar grid?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="calendar",
        )
    ]


def calendar_month_navigation(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "'< Prev' on the left and 'Next >' on the right of the month name",
        [
            "A dropdown to select the month",
            "Up and down arrow keys",
            "A search box for jumping to a date",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What controls are shown for navigating between months on the calendar?",
            choices=choices,
            correct=correct_letter,
            category="navigation",
            app="calendar",
        )
    ]


def calendar_weekday_headers(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Mon, Tue, Wed, Thu, Fri, Sat, Sun",
        [
            "Sun, Mon, Tue, Wed, Thu, Fri, Sat",
            "M, T, W, T, F, S, S",
            "Monday through Friday only",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What weekday header labels appear across the top of the calendar grid?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="calendar",
        )
    ]


def calendar_app_title(state, config, rng, **_):
    title = (config or {}).get("title", "OpenCalendar")
    distractors = ["My Calendar", "Schedule", "Events"]
    if title != "OpenCalendar":
        distractors = ["OpenCalendar"] + distractors[:2]
    choices, correct_letter = _shuffle_choices(title, distractors, rng)
    return [
        MCQuestion(
            question="What title is displayed at the top of the calendar app page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="calendar",
        )
    ]


def calendar_add_event_button(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Add Event",
        ["New Event", "Create Event", "+ Event"],
        rng,
    )
    return [
        MCQuestion(
            question="What is the label on the button at the bottom-left of the calendar page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="calendar",
        )
    ]


def calendar_return_button(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Return to List of Apps",
        ["Back to Home", "Main Menu", "All Apps"],
        rng,
    )
    return [
        MCQuestion(
            question="What is the label on the button at the bottom-right of the calendar page?",
            choices=choices,
            correct=correct_letter,
            category="navigation",
            app="calendar",
        )
    ]


def calendar_add_event_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'Add Event' button in the footer area",
        [
            "The 'Next >' button beside the month name",
            "A date number inside the calendar grid",
            "The 'Agenda' view-toggle button",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to start creating a new calendar event?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="calendar",
        )
    ]


def calendar_next_month_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'Next >' button to the right of the month heading",
        [
            "The '< Prev' button to the left of the month heading",
            "The 'Calendar' view-toggle button",
            "The 'Return to List of Apps' button in the footer",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to move to the following month?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="calendar",
        )
    ]


def calendar_view_toggle_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Near the top of the page, above the calendar grid",
        [
            "Inside the bottom footer next to the return button",
            "In the leftmost column of the calendar grid",
            "In a right-side sidebar",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where are the 'Calendar' and 'Agenda' view-toggle controls positioned?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="calendar",
        )
    ]


def calendar_footer_controls_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "At the bottom of the calendar page, beneath the grid",
        [
            "Above the month navigation controls",
            "In the first row of weekday headers",
            "Floating over the top-right calendar cell",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where are the 'Add Event' and 'Return to List of Apps' controls located?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="calendar",
        )
    ]


# ===========================================================================
# Messenger App Templates — only the conversation-list view is on screen
# ===========================================================================


def messenger_count_conversations(state, config, rng, **_):
    conversations = state.get("messenger", [])
    total = len(conversations)
    if total == 0:
        return []
    distractors = _nearby_integers(total, total + 4, rng)
    choices, correct_letter = _shuffle_choices(str(total), distractors, rng)
    return [
        MCQuestion(
            question="How many conversation rows are shown in the messenger conversation list?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="messenger",
        )
    ]


def _thread_names(state, config) -> list[str]:
    """The names the conversation list draws, one per thread.

    ``/messages_all`` holds handles only; the list labels a thread with its
    contact's name, the group's title, or the formatted number of an unknown
    sender -- the same lookups the messenger makes at render time.
    """
    from open_apps.handles import format_handle
    from open_apps.tasks.tasks import _contact_display_name

    people = (state.get("contacts") or {}).get("contacts") or []
    by_handle = {
        h["value"]: _contact_display_name(c)
        for c in people
        for h in [*c.get("phones", []), *c.get("emails", [])]
    }
    groups = (config or {}).get("groups") or {}
    names = []
    for thread in state.get("messenger", []):
        handle = thread["handle"]
        if handle in groups:
            names.append(groups[handle].get("title", handle))
        else:
            names.append(by_handle.get(handle, format_handle(handle)))
    return names


def messenger_contact_exists(state, config, rng, **_):
    conversations = state.get("messenger", [])
    if len(conversations) < 1:
        return []
    contact_names = _thread_names(state, config)
    fake_contacts = ["Diana", "Eve", "Frank", "Grace", "Henry", "Ivan", "Julia"]
    fake_contacts = [f for f in fake_contacts if f not in contact_names]
    if len(fake_contacts) < 3:
        return []
    questions = []
    for name in contact_names:
        distractors = rng.sample(fake_contacts, 3)
        choices, correct_letter = _shuffle_choices(name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following contact names is shown in the messenger conversation list?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="messenger",
            )
        )
    return questions


def messenger_contact_not_exists(state, config, rng, **_):
    conversations = state.get("messenger", [])
    contact_names = _thread_names(state, config)
    fake_contacts = ["Diana", "Eve", "Frank", "Grace", "Henry"]
    fake_contacts = [f for f in fake_contacts if f not in contact_names]
    if len(fake_contacts) < 3 or len(contact_names) < 3:
        return []
    questions = []
    for fake in fake_contacts[:3]:
        real = rng.sample(contact_names, 3)
        choices, correct_letter = _shuffle_choices(fake, real, rng)
        questions.append(
            MCQuestion(
                question="Which of the following contact names does NOT appear in the messenger conversation list?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="messenger",
                difficulty="medium",
            )
        )
    return questions


def messenger_group_chat_exists(state, config, rng, **_):
    groups = (config or {}).get("groups") or {}
    group_titles = [
        groups[t["handle"]].get("title", t["handle"])
        for t in state.get("messenger", [])
        if t["handle"] in groups
    ]
    has_group = len(group_titles) > 0
    if has_group:
        correct = f"Yes — '{group_titles[0]}'"
        distractors = [
            "No, only individual conversations",
            "Yes — 'Team Chat'",
            "Yes — 'General Channel'",
        ]
    else:
        correct = "No, only individual conversations"
        distractors = [
            "Yes — 'Fantastic4GroupChat'",
            "Yes — 'Team Chat'",
            "Yes — 'General Channel'",
        ]
    choices, correct_letter = _shuffle_choices(correct, distractors, rng)
    return [
        MCQuestion(
            question="Is a group chat row visible in the messenger conversation list?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="messenger",
        )
    ]


def messenger_app_title(state, config, rng, **_):
    title = (config or {}).get("title", "OpenMessages")
    distractors = ["My Messages", "Chats", "Inbox"]
    if title != "OpenMessages":
        distractors = ["OpenMessages"] + distractors[:2]
    choices, correct_letter = _shuffle_choices(title, distractors, rng)
    return [
        MCQuestion(
            question="What title is displayed at the top of the messenger page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="messenger",
        )
    ]


def messenger_return_button(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Return to List of Apps",
        ["Back", "Home", "Main Menu"],
        rng,
    )
    return [
        MCQuestion(
            question="What is the label on the button at the bottom of the messenger page?",
            choices=choices,
            correct=correct_letter,
            category="navigation",
            app="messenger",
        )
    ]


def messenger_open_chat_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Select the conversation row with the contact's name and avatar",
        [
            "Use a compose box at the bottom of the conversation list",
            "Click the page title at the top",
            "Use the 'Return to List of Apps' button",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible element would you use to open a conversation from the messenger list?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="messenger",
        )
    ]


def messenger_return_button_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Below the conversation list",
        [
            "Above the app title",
            "To the right of each contact name",
            "Inside a top navigation bar",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the 'Return to List of Apps' button positioned on the messenger list page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="messenger",
        )
    ]


# ===========================================================================
# Map App Templates — sidebar + map are fully visible
# ===========================================================================


def map_count_saved_places(state, config, rng, **_):
    places = state.get("map", [])
    total = len(places)
    if total == 0:
        return []
    distractors = _nearby_integers(total, total + 5, rng)
    choices, correct_letter = _shuffle_choices(str(total), distractors, rng)
    return [
        MCQuestion(
            question="How many entries are listed under 'Saved Locations' in the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="map",
        )
    ]


def map_place_exists(state, config, rng, **_):
    places = state.get("map", [])
    if len(places) < 1:
        return []
    place_names = [p["name"] for p in places]
    fake_places = [
        "Golden Gate Bridge",
        "Eiffel Tower",
        "Buckingham Palace",
        "Sydney Opera House",
        "Big Ben",
        "Colosseum",
        "Taj Mahal",
    ]
    fake_places = [f for f in fake_places if f not in place_names]
    if len(fake_places) < 3:
        return []
    questions = []
    for name in place_names:
        distractors = rng.sample(fake_places, 3)
        choices, correct_letter = _shuffle_choices(name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following appears under 'Saved Locations' in the map sidebar?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="map",
            )
        )
    return questions


def map_place_not_saved(state, config, rng, **_):
    places = state.get("map", [])
    place_names = [p["name"] for p in places]
    fake_places = [
        "Golden Gate Bridge",
        "Eiffel Tower",
        "Buckingham Palace",
        "Sydney Opera House",
        "Big Ben",
        "Colosseum",
    ]
    fake_places = [f for f in fake_places if f not in place_names]
    if len(fake_places) < 3 or len(place_names) < 3:
        return []
    questions = []
    for fake in fake_places[:3]:
        real = rng.sample(place_names, 3)
        choices, correct_letter = _shuffle_choices(fake, real, rng)
        questions.append(
            MCQuestion(
                question="Which of the following is NOT listed under 'Saved Locations' in the map sidebar?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="map",
                difficulty="medium",
            )
        )
    return questions


def map_delete_button(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "An 'x' button next to each saved location in the sidebar",
        [
            "A trash-can icon at the bottom of the sidebar",
            "A 'Delete' button below the map",
            "There is no visible delete control",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What control is shown next to each saved location row in the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="map",
        )
    ]


def map_sidebar_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "On the right side of the page, next to the map",
        [
            "On the left side of the page",
            "At the bottom of the page, below the map",
            "In a floating overlay on top of the map",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the sidebar containing search and saved locations positioned?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="map",
        )
    ]


def map_search_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Type in the search input and use the 'Search' button beside it",
        [
            "Click directly on the 'Saved Locations' heading",
            "Use the map tile-provider radio buttons",
            "Use the 'x' button beside a saved location",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible controls would you use to look up a location in the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="map",
        )
    ]


def map_return_button_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "At the top of the right-hand sidebar",
        [
            "At the bottom-left corner of the map",
            "Inside the saved-location list",
            "Centered below the map",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the 'Return to List of Apps' button located on the map page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="map",
        )
    ]


def map_tile_provider_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "In a control panel over the top-right of the map area",
        [
            "Under the 'Saved Locations' heading in the sidebar",
            "In a footer below the map",
            "Above the app title in the sidebar",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where are the map tile-provider radio options positioned?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="map",
        )
    ]


def map_search_placeholder(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Search location...",
        ["Find a place", "Where to?", "Enter address"],
        rng,
    )
    return [
        MCQuestion(
            question="What placeholder text is shown inside the search input in the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="map",
        )
    ]


def map_search_button_label(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Search",
        ["Go", "Find", "Lookup"],
        rng,
    )
    return [
        MCQuestion(
            question="What is the label on the button to the right of the search input in the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="map",
        )
    ]


def map_return_button_label(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Return to List of Apps",
        ["Back to Home", "Go Home", "Main Menu"],
        rng,
    )
    return [
        MCQuestion(
            question="What is the label on the button at the top-right of the map page?",
            choices=choices,
            correct=correct_letter,
            category="navigation",
            app="map",
        )
    ]


def map_saved_locations_heading(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Saved Locations",
        ["My Bookmarks", "Favorite Places", "Pinned Locations"],
        rng,
    )
    return [
        MCQuestion(
            question="What heading appears in the map sidebar above the list of saved places?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="map",
        )
    ]


def map_current_location_info_heading(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Current Location Info",
        ["Selected Point Details", "Location Data", "Coordinates"],
        rng,
    )
    return [
        MCQuestion(
            question="What heading appears in the map sidebar between the search input and 'Saved Locations'?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="map",
        )
    ]


def map_app_title(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "OpenMaps",
        ["My Maps", "Map App", "Locations"],
        rng,
    )
    return [
        MCQuestion(
            question="What title is displayed at the top of the map sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="map",
        )
    ]


def map_tile_provider_options(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "OpenStreetMap, OpenStreetMap HOT, OpenTopoMap, ESRI Satellite, ESRI Terrain, ESRI Dark Gray, ESRI Light Gray, OpenStreetMap Transport",
        [
            "Google Maps, Apple Maps, Bing Maps",
            "Mapbox Streets, Mapbox Satellite, Mapbox Outdoors",
            "Only OpenStreetMap is offered",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What set of map tile-provider radio options is shown at the top-right of the map?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="map",
        )
    ]


# ===========================================================================
# Code Editor App Templates — only the visible (collapsed) tree is on screen
# ===========================================================================


def codeeditor_top_level_file_count(state, config, rng, **_):
    files = _top_level_files(state.get("codeeditor", {}))
    total = len(files)
    if total == 0:
        return []
    distractors = _nearby_integers(total, total + 5, rng)
    choices, correct_letter = _shuffle_choices(str(total), distractors, rng)
    return [
        MCQuestion(
            question="How many top-level file entries are shown in the code editor's file tree?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="codeeditor",
        )
    ]


def codeeditor_top_level_folder_count(state, config, rng, **_):
    folders = _top_level_folders(state.get("codeeditor", {}))
    total = len(folders)
    if total == 0:
        return []
    distractors = _nearby_integers(total, total + 4, rng)
    choices, correct_letter = _shuffle_choices(str(total), distractors, rng)
    return [
        MCQuestion(
            question="How many top-level folder entries are shown in the code editor's file tree?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="codeeditor",
        )
    ]


def codeeditor_top_level_file_exists(state, config, rng, **_):
    files = _top_level_files(state.get("codeeditor", {}))
    if len(files) < 1:
        return []
    file_names = [f["name"] for f in files]
    fake_files = [
        "index.html",
        "main.go",
        "README.md",
        "app.js",
        "config.yaml",
        "Makefile",
        "test.py",
    ]
    fake_files = [f for f in fake_files if f not in file_names]
    if len(fake_files) < 3:
        return []
    questions = []
    for name in file_names:
        distractors = rng.sample(fake_files, 3)
        choices, correct_letter = _shuffle_choices(name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following file names is shown at the top level of the code editor's file tree?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="codeeditor",
            )
        )
    return questions


def codeeditor_top_level_folder_exists(state, config, rng, **_):
    folders = _top_level_folders(state.get("codeeditor", {}))
    if len(folders) < 1:
        return []
    folder_names = [f["name"] for f in folders]
    fake_folders = ["src", "lib", "tests", "docs", "build", "dist", "assets"]
    fake_folders = [f for f in fake_folders if f not in folder_names]
    if len(fake_folders) < 3:
        return []
    questions = []
    for name in folder_names:
        distractors = rng.sample(fake_folders, 3)
        choices, correct_letter = _shuffle_choices(name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following folder names is shown at the top level of the code editor's file tree?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="codeeditor",
            )
        )
    return questions


def codeeditor_file_extension(state, config, rng, **_):
    files = _top_level_files(state.get("codeeditor", {}))
    if len(files) < 1:
        return []
    ext_to_lang = {
        ".py": "Python",
        ".c": "C",
        ".js": "JavaScript",
        ".css": "CSS",
        ".yaml": "YAML",
        ".md": "Markdown",
        ".go": "Go",
        ".html": "HTML",
    }
    all_langs = list(ext_to_lang.values())
    questions = []
    for f in files:
        name = f["name"]
        ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
        lang = ext_to_lang.get(ext)
        if not lang:
            continue
        distractors = [l for l in all_langs if l != lang]
        rng.shuffle(distractors)
        choices, correct_letter = _shuffle_choices(lang, distractors[:3], rng)
        questions.append(
            MCQuestion(
                question=f"Based on the file extension shown in the file tree, what language is '{name}'?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="codeeditor",
            )
        )
    return questions


def codeeditor_sidebar_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "On the left side of the page, in a narrow column",
        [
            "Across the top of the page as a horizontal list",
            "On the right side of the page",
            "Hidden behind a hamburger menu",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the file tree positioned in the code editor?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="codeeditor",
        )
    ]


def codeeditor_new_file_buttons(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "Two buttons labeled 'New File' and 'New Folder' at the top of the sidebar",
        [
            "A single '+' button at the top of the sidebar",
            "A 'File' menu in a top menu bar",
            "Right-click the file tree to open a context menu",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What buttons are shown at the top of the code editor's file tree sidebar?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="codeeditor",
        )
    ]


def codeeditor_language_dropdown(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "A 'Language:' dropdown",
        [
            "A row of language icon buttons",
            "A text input where you type the language",
            "Radio buttons for each language",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="How is the syntax language selected in the top-right of the code editor?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="codeeditor",
        )
    ]


def codeeditor_theme_dropdown(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "A 'Theme:' dropdown",
        [
            "A toggle between light and dark mode only",
            "A color-swatch picker",
            "There is no theme selector",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="How is the editor theme selected in the top-right of the code editor?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="codeeditor",
        )
    ]


def codeeditor_app_title(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "OpenCodeEditor",
        ["My Editor", "CodeApp", "Editor"],
        rng,
    )
    return [
        MCQuestion(
            question="What title is displayed at the top-left of the code editor page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="codeeditor",
        )
    ]


def codeeditor_no_file_selected_message(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "No file selected",
        ["Open a file to begin", "Choose a file from the sidebar", "Welcome"],
        rng,
    )
    return [
        MCQuestion(
            question="What message is shown in the code editor's main pane header when no file is open?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="codeeditor",
        )
    ]


def codeeditor_new_file_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'New File' button at the top of the file-tree sidebar",
        [
            "The 'Language:' dropdown in the editor header",
            "The 'Theme:' dropdown in the editor header",
            "A top-level file entry in the tree",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to create a new file in the code editor?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="codeeditor",
        )
    ]


def codeeditor_theme_interaction(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "The 'Theme:' dropdown in the top-right of the editor pane",
        [
            "The 'New Folder' button in the sidebar",
            "The file tree entry icons",
            "The 'Language:' dropdown",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible control would you use to change the editor's color theme?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="codeeditor",
        )
    ]


def codeeditor_main_pane_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "To the right of the file-tree sidebar",
        [
            "Above the file-tree sidebar",
            "Below the 'Return to List of Apps' button",
            "Inside a pop-up modal",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the main editor pane positioned relative to the file tree?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="codeeditor",
        )
    ]


def codeeditor_dropdowns_location(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        "In the top-right area of the main editor pane",
        [
            "At the bottom of the file-tree sidebar",
            "Centered below the app title",
            "Under each file name in the tree",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where are the 'Language:' and 'Theme:' dropdowns positioned in the code editor?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="codeeditor",
        )
    ]


# ===========================================================================
# Start Page Templates
#
# The start page ships two compositions and the default is `desktop`, so these
# have to branch. A question that describes the tile gallery is simply false
# against the desktop shell -- and nothing about generating it would fail, so
# the corpus would go quietly wrong. Each template below returns [] when the
# active layout is not the one it describes.
#
# `config` here is the `apps.start_page` node (see generator._get_app_config).
# ===========================================================================

_START_PAGE_APPS = [
    "OpenTodos",
    "OpenCalendar",
    "OpenMessages",
    "OpenMaps",
    "OpenCodeEditor",
]
_FAKE_APPS = [
    "OpenNotes",
    "OpenWeather",
    "OpenMusic",
    "OpenFitness",
    "OpenBanking",
    "OpenTravel",
    "OpenShop",
]

#: Apps pinned to the dock on first load, per
#: config/apps/start_page/layout/desktop.yaml. The rest sit in the launcher.
_DEFAULT_PINNED = ["OpenTodos", "OpenCalendar"]


def _layout(config) -> str:
    """Which start-page composition is active: `gallery` | `desktop` | ..."""
    return str((config or {}).get("layout") or "gallery")


def _headline(config) -> str:
    """The headline actually rendered, which the two layouts disagree about.

    The desktop shell overrides the start page's own copy; reading it rather
    than hardcoding it also keeps the question right under a content variation
    (`apps/start_page/content=german`).
    """
    config = config or {}
    if _layout(config) == "desktop":
        desktop = config.get("desktop") or {}
        if desktop.get("headline"):
            return str(desktop["headline"])
        # Mirrors `desktop_headline` in apps/start_page/main.py: the pack's
        # own desktop line, then its gallery headline.
        if config.get("desktop_headline"):
            return str(config["desktop_headline"])
    return str(config.get("headline") or "Welcome to OpenApps!")


def start_page_app_count(state, config, rng, **_):
    if _layout(config) != "gallery":
        return []
    correct = str(len(_START_PAGE_APPS))
    distractors = _nearby_integers(len(_START_PAGE_APPS), 10, rng)
    choices, correct_letter = _shuffle_choices(correct, distractors, rng)
    return [
        MCQuestion(
            question="How many app tiles are shown in the grid on the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="start_page",
        )
    ]


def start_page_app_names_positive(state, config, rng, **_):
    # Gallery-only: the desktop shell renders *only* the pinned apps into the
    # page. The rest live behind the launcher popover and are not in the DOM
    # until it is opened, so "shown on the start page" would be false for
    # them. start_page_shell_pinned_apps covers that composition instead.
    if _layout(config) != "gallery":
        return []
    questions = []
    for app_name in _START_PAGE_APPS:
        distractors = rng.sample(_FAKE_APPS, 3)
        choices, correct_letter = _shuffle_choices(app_name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of the following app names is shown on a tile on the start page?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="start_page",
            )
        )
    return questions


def start_page_not_an_app(state, config, rng, **_):
    # Gallery-only: the desktop shell renders *only* the pinned apps into the
    # page. The rest live behind the launcher popover and are not in the DOM
    # until it is opened, so "shown on the start page" would be false for
    # them. start_page_shell_pinned_apps covers that composition instead.
    if _layout(config) != "gallery":
        return []
    questions = []
    for fake in _FAKE_APPS[:4]:
        real = rng.sample(_START_PAGE_APPS, 3)
        choices, correct_letter = _shuffle_choices(fake, real, rng)
        questions.append(
            MCQuestion(
                question="Which of the following app names is NOT shown on any tile on the start page?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="start_page",
                difficulty="medium",
            )
        )
    return questions


def start_page_headline(state, config, rng, **_):
    choices, correct_letter = _shuffle_choices(
        _headline(config),
        ["My Apps", "App Dashboard", "Home"],
        rng,
    )
    return [
        MCQuestion(
            question="What headline text is displayed at the top of the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="start_page",
        )
    ]


def start_page_tile_layout(state, config, rng, **_):
    if _layout(config) != "gallery":
        return []
    choices, correct_letter = _shuffle_choices(
        "Colored rounded tiles arranged in a grid, each containing an icon and the app name",
        [
            "A vertical list of plain text links",
            "A horizontal carousel of screenshots",
            "A sidebar with collapsible sections",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="How are the apps presented visually on the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="start_page",
        )
    ]


def start_page_app_order(state, config, rng, **_):
    if _layout(config) != "gallery":
        return []
    questions = []
    for i, app_name in enumerate(_START_PAGE_APPS):
        distractors = [a for a in _START_PAGE_APPS if a != app_name]
        rng.shuffle(distractors)
        choices, correct_letter = _shuffle_choices(app_name, distractors[:3], rng)
        questions.append(
            MCQuestion(
                question=f"What is the {_ordinal(i+1)} app tile shown on the start page (left-to-right, top-to-bottom)?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="start_page",
                difficulty="medium",
            )
        )
    return questions


def start_page_tile_interaction(state, config, rng, **_):
    if _layout(config) != "gallery":
        return []
    choices, correct_letter = _shuffle_choices(
        "Select the colored tile with the desired app's icon and name",
        [
            "Use a search input at the top of the page",
            "Click a text-only link in a left sidebar",
            "Open a dropdown menu beneath the headline",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Which visible element would you use to open one of the apps from the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="start_page",
        )
    ]


def start_page_tile_grid_location(state, config, rng, **_):
    if _layout(config) != "gallery":
        return []
    choices, correct_letter = _shuffle_choices(
        "Below the welcome headline, in the center of the page",
        [
            "In a vertical sidebar on the left edge",
            "Inside a footer at the bottom of the page",
            "In a dropdown menu at the top-right",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="Where is the grid of app tiles positioned on the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app="start_page",
        )
    ]


# ---------------------------------------------------------------------------
# Desktop-shell composition (the default layout)
#
# Counterparts to the gallery templates above, asking about the affordances
# this composition actually has: a toolbar, a launcher popover, and a dock of
# pinned shortcuts. Without these, flipping the default layout would have left
# the start page with almost no question coverage at all.
# ---------------------------------------------------------------------------

def start_page_shell_app_access(state, config, rng, **_):
    if _layout(config) != "desktop":
        return []
    choices, correct_letter = _shuffle_choices(
        "Open the launcher in the toolbar, then select the app",
        [
            "Select one of the coloured tiles in a grid below the headline",
            "Type the app name into a search box at the top of the page",
            "Pick the app from a dropdown beneath the headline",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="How do you open an app that is not already on the desktop?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="start_page",
        )
    ]


def start_page_shell_toolbar_contents(state, config, rng, **_):
    if _layout(config) != "desktop":
        return []
    choices, correct_letter = _shuffle_choices(
        "A launcher button, a clock, the weather, and a light/dark toggle",
        [
            "A search field and a user avatar",
            "Back and forward navigation arrows and a URL bar",
            "A row of app tabs and a close button",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What is shown in the toolbar at the top of the start page?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app="start_page",
        )
    ]


def start_page_shell_pinned_apps(state, config, rng, **_):
    """What is in the dock, and what is only behind the launcher.

    The desktop draws no app icons of its own; pins are what the window
    chrome's dock shows (``apps.chrome.dock.show: pinned``). A run that sets
    ``dock.show=all`` or ``dock.exclude`` changes the dock without changing
    the pins, and these questions do not model that -- regenerate with the
    defaults.

    Which question is fair depends on the config. Everything is pinned by
    default, so "which app is pinned?" has no wrong answer to offer and is
    asked as a count instead. Once a researcher unpins something -- the whole
    point of `desktop.unpinned`, and the only way the launcher exerts any
    pressure -- both directions become answerable and more interesting.
    """
    from open_apps.apps.start_page.main import _inventory_keys, resolve_pinned

    config = config or {}
    desktop = config.get("desktop") or {}
    # Both sets come off the inventory, not the raw `apps:` block. The online
    # shop is listed there with a title but gated off globally, so building
    # titles from the block would have made it the answer to "which app is not
    # in the dock" -- an app that is not on the page at all.
    inventory = _inventory_keys(config)
    # Not `desktop["pinned"]` -- that is `all` by default, and list("all") is
    # three letters. Resolution also subtracts `unpinned`.
    pinned_keys = resolve_pinned(desktop, config)
    apps_cfg = config.get("apps") or {}
    titles = {
        key: (apps_cfg.get(key) or {}).get("title")
        for key in inventory
        if (apps_cfg.get(key) or {}).get("title")
    }
    pinned = [t for k, t in titles.items() if k in pinned_keys]
    unpinned = [t for k, t in titles.items() if k not in pinned_keys]
    if not pinned:
        return []

    # Always answerable, and the only one that works when everything is pinned.
    choices, correct_letter = _shuffle_choices(
        str(len(pinned)), _nearby_integers(len(pinned), 10, rng), rng
    )
    questions = [
        MCQuestion(
            question="How many apps are pinned to the dock?",
            choices=choices,
            correct=correct_letter,
            category="element_counting",
            app="start_page",
        )
    ]

    # Each direction needs three distractors from the *other* set, and the two
    # sets are lopsided in opposite ways: everything is pinned by default, and
    # a launcher experiment unpins one or two. So gate them independently
    # rather than on one shared threshold.
    for app_name in pinned if len(unpinned) >= 3 else []:
        distractors = rng.sample(unpinned, 3)
        choices, correct_letter = _shuffle_choices(app_name, distractors, rng)
        questions.append(
            MCQuestion(
                question="Which of these apps is pinned to the dock?",
                choices=choices,
                correct=correct_letter,
                category="element_content",
                app="start_page",
                difficulty="medium",
            )
        )
    # The inverse is the one that matters for a launcher task: naming the app
    # with no dock icon is naming the app you have to open the menu to reach.
    if len(pinned) >= 3 and unpinned:
        for app_name in unpinned:
            distractors = rng.sample(pinned, 3)
            choices, correct_letter = _shuffle_choices(app_name, distractors, rng)
            questions.append(
                MCQuestion(
                    question=(
                        "Which of these apps is not in the dock, so it can "
                        "only be opened from the launcher?"
                    ),
                    choices=choices,
                    correct=correct_letter,
                    category="element_content",
                    app="start_page",
                    difficulty="medium",
                )
            )
    return questions


def start_page_shell_mode_toggle(state, config, rng, **_):
    if _layout(config) != "desktop":
        return []
    mode = str(((config or {}).get("desktop") or {}).get("mode") or "light")
    # The control is labelled with the mode it switches *to*, not the current
    # one, so a question about the label has to invert it.
    target = "dark" if mode == "light" else "light"
    choices, correct_letter = _shuffle_choices(
        f"Switch to {target} mode",
        [
            "Open settings",
            "Refresh the desktop",
            "Sign out",
        ],
        rng,
    )
    return [
        MCQuestion(
            question="What does the rightmost toolbar toggle do?",
            choices=choices,
            correct=correct_letter,
            category="element_interaction",
            app="start_page",
        )
    ]


def start_page_shell_weather(state, config, rng, **_):
    if _layout(config) != "desktop":
        return []
    weather = ((config or {}).get("desktop") or {}).get("weather") or {}
    celsius = weather.get("celsius")
    if celsius is None:
        return []
    correct = f"{int(celsius)}\u00b0C"
    distractors = [f"{int(celsius) + d}\u00b0C" for d in (-5, 3, 9)]
    choices, correct_letter = _shuffle_choices(correct, distractors, rng)
    return [
        MCQuestion(
            question="What temperature is shown in the start page toolbar?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app="start_page",
        )
    ]


# ===========================================================================
# Online Shop Category Page Templates
#
# These templates target the screenshots at
#   tests/reference_screenshots/default/onlineshop_{electronics,fashion,home_kitchen}.png
# captured by `tests/save_screenshots.py`. STALE: these describe the shop before
# its rewrite. Today's category page has no quoted-keyword heading, breadcrumb or
# "Page X of N" indicator, prices are not blue, and there is no fashion or
# home_kitchen route. Rewrite against onlineshop_electronics.png before use.
# Each screenshot showed a search-results
# page (the route a user lands on after clicking one of the homepage category
# tiles), with the chrome below in view:
#   - Top navbar: "OpenShop" brand on the left, "Orders" and "Cart (N)" on the right.
#   - Breadcrumb: "Home / Search Results".
#   - Heading: `Search Results for "<keyword>"` with a "Page X of N (Total: M)"
#     indicator aligned to the right.
#   - Product cards: image on the left, title/price/rating/description/View
#     Details button on the right. Prices are rendered in blue; ratings include
#     a yellow star icon.
# Questions reference only these visible elements (no off-screen state).
# ===========================================================================
#
# `_FAKE_SHOP_KEYWORDS` are plausible search keywords NOT shown in any of the
# three default screenshots — used as distractors for the heading question.

_FAKE_SHOP_KEYWORDS = ["books", "groceries", "toys", "automotive", "garden"]


def _shop_category_questions(app: str, keyword: str, rng: random.Random) -> list[MCQuestion]:
    """Question set shared by all three shop category result pages."""
    questions: list[MCQuestion] = []

    # 1. Heading keyword
    keyword_distractors = rng.sample(
        [f'"{k}"' for k in _FAKE_SHOP_KEYWORDS], 3
    )
    choices, correct_letter = _shuffle_choices(
        f'"{keyword}"', keyword_distractors, rng
    )
    questions.append(
        MCQuestion(
            question="What search keyword is shown in quotes in the search-results heading above the product cards?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app=app,
        )
    )

    # 2. Breadcrumb trail
    choices, correct_letter = _shuffle_choices(
        "Home / Search Results",
        [
            "Shop / Categories",
            "Home / Cart / Search Results",
            "Home / Electronics / Results",
        ],
        rng,
    )
    questions.append(
        MCQuestion(
            question="What breadcrumb trail is shown above the search-results heading?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app=app,
        )
    )

    # 3. Card button label
    choices, correct_letter = _shuffle_choices(
        "View Details",
        ["Buy Now", "Add to Cart", "More Info"],
        rng,
    )
    questions.append(
        MCQuestion(
            question="What button label appears at the bottom of each product card on the search-results page?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app=app,
        )
    )

    # 4. Card image position
    choices, correct_letter = _shuffle_choices(
        "On the left side of the card",
        [
            "On the right side of the card",
            "Centered at the top of the card",
            "As a background behind the title",
        ],
        rng,
    )
    questions.append(
        MCQuestion(
            question="Where is the product image positioned within each product card on the results page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app=app,
        )
    )

    # 5. Navbar brand text
    choices, correct_letter = _shuffle_choices(
        "OpenShop",
        ["OpenStore", "MyShop", "OpenMarket"],
        rng,
    )
    questions.append(
        MCQuestion(
            question="What text appears at the top-left corner of the shop page navigation bar?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app=app,
        )
    )

    # 6. Navbar right-side items
    choices, correct_letter = _shuffle_choices(
        "Orders and Cart",
        [
            "Profile and Settings",
            "Login and Sign Up",
            "Search and Filter",
        ],
        rng,
    )
    questions.append(
        MCQuestion(
            question="Which two items appear at the top-right of the shop page navigation bar?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app=app,
        )
    )

    # 7. Page indicator location
    choices, correct_letter = _shuffle_choices(
        "Top-right of the results section, aligned with the heading",
        [
            "Centered directly above the breadcrumb",
            "Inside each product card next to the price",
            "In a footer below the bottom-most product card",
        ],
        rng,
    )
    questions.append(
        MCQuestion(
            question="Where is the 'Page X of N (Total: M)' indicator displayed on the results page?",
            choices=choices,
            correct=correct_letter,
            category="element_location",
            app=app,
            difficulty="medium",
        )
    )

    # 8. Price text color
    choices, correct_letter = _shuffle_choices(
        "Blue",
        ["Red", "Green", "Black"],
        rng,
    )
    questions.append(
        MCQuestion(
            question="What color is the price text shown in on each product card?",
            choices=choices,
            correct=correct_letter,
            category="element_content",
            app=app,
        )
    )

    # 9. Rating icon
    choices, correct_letter = _shuffle_choices(
        "A yellow star",
        ["A red heart", "A green check mark", "A thumbs-up"],
        rng,
    )
    questions.append(
        MCQuestion(
            question="What icon appears next to the numeric rating on product cards that show a rating?",
            choices=choices,
            correct=correct_letter,
            category="element_identification",
            app=app,
        )
    )

    return questions


def onlineshop_electronics_results(state, config, rng, **_):
    return _shop_category_questions("onlineshop_electronics", "electronics", rng)


def onlineshop_fashion_results(state, config, rng, **_):
    return _shop_category_questions("onlineshop_fashion", "fashion", rng)


def onlineshop_home_kitchen_results(state, config, rng, **_):
    return _shop_category_questions("onlineshop_home_kitchen", "home kitchen", rng)


# ===========================================================================
# Template Registry
# ===========================================================================

ALL_TEMPLATES: dict[str, list] = {
    "todo": [
        todo_count_done,
        todo_count_not_done,
        todo_identify_done_items,
        todo_identify_not_done_items,
        todo_specific_item_state,
        todo_first_item,
        todo_items_at_positions,
        todo_item_neighbor,
        todo_element_type_for_completion,
        todo_controls_per_item,
        todo_add_button_interaction,
        todo_item_edit_interaction,
        todo_input_location,
        todo_return_button_location,
        todo_input_placeholder,
        todo_add_button_label,
        todo_app_title,
    ],
    "calendar": [
        calendar_displayed_month,
        calendar_count_events_in_month,
        calendar_event_exists_in_month,
        calendar_event_day_in_month,
        calendar_view_toggle,
        calendar_month_navigation,
        calendar_weekday_headers,
        calendar_app_title,
        calendar_add_event_button,
        calendar_return_button,
        calendar_add_event_interaction,
        calendar_next_month_interaction,
        calendar_view_toggle_location,
        calendar_footer_controls_location,
    ],
    "messenger": [
        messenger_count_conversations,
        messenger_contact_exists,
        messenger_contact_not_exists,
        messenger_group_chat_exists,
        messenger_app_title,
        messenger_return_button,
        messenger_open_chat_interaction,
        messenger_return_button_location,
    ],
    "map": [
        map_count_saved_places,
        map_place_exists,
        map_place_not_saved,
        map_delete_button,
        map_sidebar_location,
        map_search_interaction,
        map_return_button_location,
        map_tile_provider_location,
        map_search_placeholder,
        map_search_button_label,
        map_return_button_label,
        map_saved_locations_heading,
        map_current_location_info_heading,
        map_app_title,
        map_tile_provider_options,
    ],
    "codeeditor": [
        codeeditor_top_level_file_count,
        codeeditor_top_level_folder_count,
        codeeditor_top_level_file_exists,
        codeeditor_top_level_folder_exists,
        codeeditor_file_extension,
        codeeditor_sidebar_location,
        codeeditor_new_file_buttons,
        codeeditor_language_dropdown,
        codeeditor_theme_dropdown,
        codeeditor_app_title,
        codeeditor_no_file_selected_message,
        codeeditor_new_file_interaction,
        codeeditor_theme_interaction,
        codeeditor_main_pane_location,
        codeeditor_dropdowns_location,
    ],
    "start_page": [
        start_page_app_count,
        start_page_app_names_positive,
        start_page_not_an_app,
        start_page_headline,
        start_page_tile_layout,
        start_page_app_order,
        start_page_tile_interaction,
        start_page_tile_grid_location,
        start_page_shell_app_access,
        start_page_shell_toolbar_contents,
        start_page_shell_pinned_apps,
        start_page_shell_mode_toggle,
        start_page_shell_weather,
    ],
    "onlineshop_electronics": [onlineshop_electronics_results],
    "onlineshop_fashion": [onlineshop_fashion_results],
    "onlineshop_home_kitchen": [onlineshop_home_kitchen_results],
}

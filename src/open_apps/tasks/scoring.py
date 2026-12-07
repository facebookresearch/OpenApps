"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""
"""Score an episode: the reward, whether it is over, and what was observed.

Shared by the two harnesses, BrowserGym (``OpenAppsTask.validate``) and the
MCP server (``Session.get_reward``), so a task scores the same through either.
Most tasks are scored on app state alone, but two are not:

* :class:`AnswerTask` is scored on the agent's reply, and its
  ``check_if_task_is_complete`` is always False;
* :class:`AbstentionTask` with ``expected_outcome`` ``clarify``/``stop`` is
  scored on whether the agent asked or gave up, and there
  ``check_if_task_is_complete`` being True means it wrongly *acted*.

Calling ``check_if_task_is_complete`` directly therefore never passes the
first and scores the second backwards.
"""

from dataclasses import dataclass, field

from open_apps.tasks.tasks import AbstentionTask, AnswerTask, Task


@dataclass
class Score:
    reward: float
    done: bool
    info: dict = field(default_factory=dict)


def score(
    task: Task,
    initial_state: dict,
    current_state: dict,
    chat_messages: list[dict] = (),
) -> Score:
    """Score ``task`` from the states before and now, and the chat so far.

    ``current_state`` carries the page URL as ``_url`` for URL-scored tasks
    (``NavigateToAppTask``). ``chat_messages`` is BrowserGym's chat:
    ``{"role", "message"}`` dicts, ``send_msg_to_user`` as role ``assistant``
    and ``report_infeasible`` as role ``infeasible``.

    An answer or an explicit clarify/stop ends the episode right or wrong, so
    a guess is scored rather than retried until the step limit.
    """
    chat_messages = list(chat_messages)
    if isinstance(task, AbstentionTask):
        observed = task.explicit_outcome(chat_messages)
        if observed is None and task.check_if_task_is_complete(initial_state, current_state):
            observed = "act"
        return Score(
            reward=float(observed == task.expected_outcome),
            done=observed is not None,
            info={
                "expected_outcome": task.expected_outcome,
                "observed_outcome": observed,
            },
        )
    if isinstance(task, AnswerTask):
        reply = task.reply(chat_messages)
        if reply is None:
            return Score(0.0, False)
        passed = task.check_reply(reply, initial_state, current_state)
        return Score(float(passed), True, {"answer": reply})
    done = bool(task.check_if_task_is_complete(initial_state, current_state))
    return Score(float(done), done)

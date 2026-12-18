"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

A one-line status on stderr while the preview works: which step it is on,
counts, a bar once the total is known, the time taken and an estimate of what
is left.

Scanning a large logs tree (over NFS, say) or rendering the PDF can take a
while. The work is a fixed amount -- the same directories are read every time
-- so once the experiment directories are found the reading has a real
total, and the bar and the estimate mean something. A background thread
redraws the line, so the spinner keeps turning through a slow ``stat`` or a
blocking Chromium call. It draws only when stderr is a terminal: pipes, log
files and tests see nothing.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
import time
from typing import Optional, TextIO

#: Braille spinner frames.
_SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_BAR = 24
_TICK = 0.1  # seconds between redraws


def _seconds(s: float) -> str:
    if s < 60:
        return f"{s:.1f}s"
    m, s = divmod(int(s), 60)
    return f"{m}m{s:02d}s" if m < 60 else f"{m // 60}h{m % 60:02d}m"


def _enabled(stream: TextIO) -> bool:
    is_tty = getattr(stream, "isatty", lambda: False)()
    return bool(is_tty) and os.environ.get("TERM") != "dumb"


class Status:
    """The status line. Use as a context manager, one :meth:`step` at a time::

        with Status() as status:
            status.step("Scanning", "log_outputs")
            ...
            status.step("Reading runs", total=len(dirs))
            for d in dirs:
                status.advance()

    ``enabled=None`` draws only on a terminal; :meth:`note` prints a line
    that stays (above the status) either way.
    """

    def __init__(self, stream: Optional[TextIO] = None, enabled: Optional[bool] = None):
        self.stream = stream if stream is not None else sys.stderr
        self.enabled = _enabled(self.stream) if enabled is None else enabled
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._label = ""
        self._detail = ""
        self._total: Optional[int] = None
        self._done = 0
        self._counts: dict[str, int] = {}
        self._started = self._step_started = time.monotonic()
        self._frame = 0

    # -- the step -------------------------------------------------------------

    def step(self, label: str, detail: str = "", total: Optional[int] = None) -> None:
        """Start a step: a spinner, or a bar when ``total`` is given."""
        with self._lock:
            self._label, self._detail, self._total = label, detail, total
            self._done, self._counts = 0, {}
            self._step_started = time.monotonic()
        self._draw()

    def advance(self, n: int = 1, **counts: int) -> None:
        """``n`` more of the step's total done; ``counts`` add to the named
        counters shown after it (``runs=1``)."""
        with self._lock:
            self._done += n
            for key, value in counts.items():
                self._counts[key] = self._counts.get(key, 0) + value

    def note(self, text: str) -> None:
        """A line that stays, printed above the status line."""
        with self._lock:
            self._clear()
            print(text, file=self.stream, flush=True)
        self._draw()

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started

    # -- drawing --------------------------------------------------------------

    def line(self) -> str:
        """The status as text (without the redraw escapes)."""
        now = time.monotonic()
        taken = now - self._step_started
        parts = [self._label + (f" {self._detail}" if self._detail else "")]
        if self._total:
            frac = min(1.0, self._done / self._total)
            fill = int(frac * _BAR)
            parts[0] = (
                f"{parts[0]} [{'█' * fill}{'░' * (_BAR - fill)}] "
                f"{self._done:,}/{self._total:,} ({frac:.0%})"
            )
        else:
            parts[0] = f"{_SPIN[self._frame % len(_SPIN)]} {parts[0]}"
        parts += [f"{v:,} {k}" for k, v in self._counts.items()]
        timing = _seconds(taken)
        if self._total and 0 < self._done < self._total and taken > 1:
            left = taken / self._done * (self._total - self._done)
            if left >= 0.5:
                timing += f", ~{_seconds(left)} left"
        parts.append(timing)
        return " · ".join(parts)

    def _clear(self) -> None:
        if self.enabled:
            self.stream.write("\r\x1b[K")

    def _draw(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            text = self.line()
            if len(text) > width:
                text = text[: max(0, width - 1)] + "…"
            self.stream.write("\r\x1b[K" + text)
            self.stream.flush()

    def _run(self) -> None:
        while not self._stop.wait(_TICK):
            self._frame += 1
            self._draw()

    # -- lifetime -------------------------------------------------------------

    def __enter__(self) -> "Status":
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        with self._lock:
            self._clear()
            if self.enabled:
                self.stream.flush()

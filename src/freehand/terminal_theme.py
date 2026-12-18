"""Terminal appearance reports share the keyboard's input stream, including while a picker is open."""
from __future__ import annotations

import re
from typing import Any, Callable

from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.keys import Keys
from prompt_toolkit.output.plain_text import PlainTextOutput

from freehand import style

_REPORT = re.compile(r"\x1b\[\?997;([0-9;]*)n|\x1b\[\?2031;([0-9;]*)\$y|"
                     r"\x1b\]11;([^\x07\x1b]*)(?:\x07|\x1b\\)")
_STARTS = ("\x1b[?997;", "\x1b[?2031;", "\x1b]11;")
_PASTE = "\x1b[200~"
_PARTIAL = re.compile(r"\x1b\[\?997;[0-9;]*|\x1b\[\?2031;[0-9;]*\$?|\x1b\]11;[^\x07\x1b]*\x1b?")


class ColorParser(Vt100Parser):
    """Keep reports out of key bindings without treating pasted escape sequences as terminal reports."""

    def __init__(self, keys: Callable[..., None], report: Callable[[re.Match[str]], None]) -> None:
        self.report = report
        super().__init__(keys)

    def reset(self, request: bool = False) -> None:
        self.pending = ""
        super().reset(request)

    def _get_match(self, prefix: str) -> Any:
        # Ghostty encodes other shortcuts as CSI u too while a draft is selected. Unknown combinations
        # must not turn into an Escape (which stops a task) followed by literal text in the draft.
        key = super()._get_match(prefix)
        if key is not None or not prefix.endswith("u"):
            return key
        match = re.fullmatch(r"\x1b\[([0-9]{1,7})(?:;([0-9]{1,3}))?u", prefix)
        if not match:
            return None
        code = int(match[1])
        mods = (int(match[2] or 1) - 1) & ~0xC0       # ignore Caps Lock and Num Lock
        if mods == 8 and code == ord("c"):
            return Keys.ControlInsert                # copy, never the interrupt key
        if mods == 4 and ord("a") <= code <= ord("z"):
            return ANSI_SEQUENCES[chr(code - 96)]
        if mods == 2 and 32 <= code <= 126:
            return Keys.Escape, chr(code)
        if mods == 1 and code == 9:
            return Keys.BackTab
        if not mods and code in (9, 13, 27, 127):
            return ANSI_SEQUENCES[chr(code)]
        return Keys.Ignore

    def feed(self, data: str) -> None:
        self.pending += data
        while self.pending:
            if self._in_bracketed_paste:
                data, self.pending = self.pending, ""
                super().feed(data)
                continue
            match = _REPORT.match(self.pending)
            if match:
                self.pending = self.pending[match.end():]
                self.report(match)
            elif self.pending.startswith(_PASTE):
                self.pending = self.pending[len(_PASTE):]
                super().feed(_PASTE)
            elif any(start.startswith(self.pending) for start in (*_STARTS, _PASTE)):
                break
            elif len(self.pending) <= 256 and _PARTIAL.fullmatch(self.pending):
                break
            else:
                end = self.pending.find("\x1b", 1)
                end = len(self.pending) if end < 0 else end
                data, self.pending = self.pending[:end], self.pending[end:]
                super().feed(data)

    def flush(self) -> None:
        # An incomplete report may span reads longer than the Escape-key timeout. A lone Esc must still work.
        partial_report = self.pending.startswith(_STARTS) or (
            len(self.pending) >= 3 and any(start.startswith(self.pending) for start in _STARTS))
        if self.pending and not partial_report:
            data, self.pending = self.pending, ""
            super().feed(data)
        super().flush()


class TerminalTheme:
    """Negotiate mode 2031; unsupported terminals still answer explicit OSC 11 refreshes if they can."""

    def __init__(self, input: Any, output: Any, changed: Callable[[str], None]) -> None:
        self.input, self.output, self.changed = input, output, changed
        self.original = None if isinstance(output, PlainTextOutput) else getattr(input, "vt100_parser", None)
        self.auto = False
        self.mode: str | None = None
        self.owns_mode = False
        if self.original is not None:
            input.vt100_parser = ColorParser(self.original.feed_key_callback, self.report)

    def write(self, text: str) -> None:
        if self.original is not None:
            self.output.write_raw(text)
            self.output.flush()

    def set_auto(self, on: bool) -> None:
        if self.auto == on:
            return
        self.auto = on
        if on:
            if self.mode is None:
                self.write("\x1b[?2031$p")
            else:
                self.subscribe()
        elif self.owns_mode:
            self.write("\x1b[?2031l")
            self.owns_mode = False

    def subscribe(self) -> None:
        if not self.auto or self.mode not in ("1", "2", "3"):
            return
        if self.mode == "2" and not self.owns_mode:
            self.write("\x1b[?2031h")
            self.owns_mode = True
        self.write("\x1b[?996n")

    def refresh(self) -> None:
        self.write("\x1b]11;?\x1b\\")

    def report(self, match: re.Match[str]) -> None:
        scheme, mode, background = match.groups()
        if mode is not None:
            if self.mode is None:                     # remember the original mode, not our own enablement
                self.mode = mode
                self.subscribe()
            return
        name = {"1": "dark", "2": "light"}.get(scheme or "")
        if background is not None:
            name = style.background_theme(background)
        if name is not None and self.auto:
            self.changed(name)

    def close(self) -> None:
        try:
            self.set_auto(False)
        finally:
            if self.original is not None:
                self.input.vt100_parser = self.original

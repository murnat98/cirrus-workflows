"""Error and warning reporting."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .nodes import Pos


class CirrusError(Exception):
    """A compile error with an optional source position and hint."""

    def __init__(self, message: str, pos: Optional[Pos] = None, hint: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.pos = pos
        self.hint = hint

    def render(self, source: str = "", filename: str = "<input>") -> str:
        return render("error", self.message, self.pos, self.hint, source, filename)


@dataclass
class Warning_:
    message: str
    pos: Optional[Pos] = None
    hint: Optional[str] = None

    def render(self, source: str = "", filename: str = "<input>") -> str:
        return render("warning", self.message, self.pos, self.hint, source, filename)


def render(level: str, message: str, pos: Optional[Pos], hint: Optional[str],
           source: str, filename: str) -> str:
    out = [f"{level}: {message}"]
    if pos is not None:
        out.append(f"  --> {filename}:{pos.line}:{pos.col}")
        lines = source.splitlines()
        if 1 <= pos.line <= len(lines):
            raw = lines[pos.line - 1]
            text = raw.expandtabs(4)
            caret_col = len(raw[: pos.col - 1].expandtabs(4))
            num = str(pos.line)
            pad = " " * len(num)
            out.append(f" {pad} |")
            out.append(f" {num} | {text}")
            out.append(f" {pad} | {' ' * caret_col}^")
    if hint:
        out.append(f"  = hint: {hint}")
    return "\n".join(out)

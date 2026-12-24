"""Tokenizer for Cirrus source code.

Token kinds: name, kw, int, float, str, tmpl, op, nl, eof.

Newlines are significant (they end statements) except inside parentheses
and brackets, where they are skipped. Inside template-string holes
(`${ ... }`) newlines are always skipped.
"""
from __future__ import annotations

import re
import textwrap
from typing import List

from .errors import CirrusError
from .nodes import Pos

KEYWORDS = {
    "if", "else", "while", "for", "in", "try", "raise", "return", "break",
    "continue", "goto", "true", "false", "null", "and", "or", "not",
}

TWO_CHAR_OPS = {"~/", "==", "!=", "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", ".."}
ONE_CHAR_OPS = set("<>=+-*/%!()[]{},:;.")

_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'", "`": "`", "$": "$"}


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind: str, value, pos: Pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def describe(self) -> str:
        if self.kind == "eof":
            return "end of file"
        if self.kind == "nl":
            return "end of line"
        if self.kind in ("op", "kw", "name"):
            return f"'{self.value}'"
        if self.kind in ("str", "tmpl"):
            return "a string"
        return f"'{self.value}'"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Token({self.kind}, {self.value!r}, {self.pos.line}:{self.pos.col})"


class Lexer:
    def __init__(self, source: str):
        self.src = source
        self.i = 0
        self.line = 1
        self.col = 1

    # -- character helpers --------------------------------------------------
    def pos(self) -> Pos:
        return Pos(self.line, self.col)

    def peekc(self, k: int = 0) -> str:
        j = self.i + k
        return self.src[j] if j < len(self.src) else ""

    def advance(self, n: int = 1) -> None:
        for _ in range(n):
            if self.i >= len(self.src):
                return
            if self.src[self.i] == "\n":
                self.line += 1
                self.col = 1
            else:
                self.col += 1
            self.i += 1

    # -- main loop ----------------------------------------------------------
    def tokenize(self) -> List[Token]:
        return self._lex(in_hole=False)

    def _lex(self, in_hole: bool) -> List[Token]:
        toks: List[Token] = []
        depth = 0   # parentheses / brackets
        braces = 0  # only tracked to find the end of a template hole

        def newline(p: Pos) -> None:
            if not in_hole and depth == 0 and toks and toks[-1].kind != "nl":
                toks.append(Token("nl", None, p))

        while True:
            c = self.peekc()
            if c == "":
                if in_hole:
                    raise CirrusError("unterminated '${' in template string", self.pos())
                break
            if c in " \t\r\f":
                self.advance()
                continue
            if c == "\n":
                p = self.pos()
                self.advance()
                newline(p)
                continue
            if c == "#" or (c == "/" and self.peekc(1) == "/"):
                while self.peekc() not in ("", "\n"):
                    self.advance()
                continue
            if c == "/" and self.peekc(1) == "*":
                start = self.pos()
                self.advance(2)
                saw_newline = False
                while not (self.peekc() == "*" and self.peekc(1) == "/"):
                    if self.peekc() == "":
                        raise CirrusError("unterminated comment", start)
                    if self.peekc() == "\n":
                        saw_newline = True
                    self.advance()
                self.advance(2)
                if saw_newline:
                    newline(start)
                continue
            if "0" <= c <= "9":
                toks.append(self._number())
                continue
            if c.isascii() and (c.isalpha() or c == "_"):
                p = self.pos()
                m = _NAME.match(self.src, self.i)
                word = m.group(0)
                self.advance(len(word))
                toks.append(Token("kw" if word in KEYWORDS else "name", word, p))
                continue
            if c in "\"'":
                toks.append(self._string())
                continue
            if c == "`":
                toks.append(self._template())
                continue
            two = self.src[self.i:self.i + 2]
            if two in TWO_CHAR_OPS:
                toks.append(Token("op", two, self.pos()))
                self.advance(2)
                continue
            if c in ONE_CHAR_OPS:
                p = self.pos()
                if c in "([":
                    depth += 1
                elif c in ")]":
                    depth = max(0, depth - 1)
                elif c == "{":
                    braces += 1
                elif c == "}":
                    if in_hole and braces == 0:
                        self.advance()
                        return toks
                    braces -= 1
                toks.append(Token("op", c, p))
                self.advance()
                continue
            raise CirrusError(f"unexpected character {c!r}", self.pos())
        toks.append(Token("eof", None, self.pos()))
        return toks

    # -- literals -----------------------------------------------------------
    def _number(self) -> Token:
        p = self.pos()
        m = _NUMBER.match(self.src, self.i)
        text = m.group(0)
        self.advance(len(text))
        nxt = self.peekc()
        if nxt.isalnum() or nxt == "_":
            raise CirrusError(f"invalid number literal '{text}{nxt}'", p)
        if "." in text or "e" in text or "E" in text:
            return Token("float", float(text), p)
        return Token("int", int(text), p)

    def _escape(self) -> str:
        # positioned at the backslash
        p = self.pos()
        self.advance()
        c = self.peekc()
        if c in _ESCAPES:
            self.advance()
            return _ESCAPES[c]
        if c == "u":
            hexdigits = self.src[self.i + 1:self.i + 5]
            if len(hexdigits) == 4 and all(h in "0123456789abcdefABCDEF" for h in hexdigits):
                self.advance(5)
                return chr(int(hexdigits, 16))
            raise CirrusError("invalid \\u escape: expected 4 hex digits", p)
        if c == "\n":  # line continuation inside a string
            self.advance()
            return ""
        raise CirrusError(f"unknown escape sequence '\\{c}'", p)

    def _string(self) -> Token:
        p = self.pos()
        q = self.peekc()
        if self.src.startswith(q * 3, self.i):
            return self._triple_string(p, q)
        self.advance()
        buf = []
        while True:
            c = self.peekc()
            if c == "":
                raise CirrusError("unterminated string", p)
            if c == q:
                self.advance()
                break
            if c == "\n":
                raise CirrusError("unterminated string (use \"\"\" for multi-line strings)", p)
            if c == "\\":
                buf.append(self._escape())
                continue
            buf.append(c)
            self.advance()
        return Token("str", "".join(buf), p)

    def _triple_string(self, p: Pos, q: str) -> Token:
        """\"\"\"...\"\"\" strings: the line holding the opening quotes and a closing line
        holding only whitespace are dropped, and common indentation is removed."""
        self.advance(3)
        start = self.i
        while not self.src.startswith(q * 3, self.i):
            if self.peekc() == "":
                raise CirrusError("unterminated string", p)
            self.advance(2 if self.peekc() == "\\" else 1)
        raw = self.src[start:self.i]
        self.advance(3)
        lines = raw.split("\n")
        if len(lines) > 1 and lines[0].strip() == "":
            lines = lines[1:]
        if len(lines) > 1 and lines[-1].strip() == "":
            lines = lines[:-1]
        raw = textwrap.dedent("\n".join(lines))
        return Token("str", self._decode(raw, p), p)

    def _decode(self, raw: str, p: Pos) -> str:
        out, i = [], 0
        while i < len(raw):
            c = raw[i]
            if c != "\\":
                out.append(c)
                i += 1
                continue
            nxt = raw[i + 1:i + 2]
            if nxt in _ESCAPES:
                out.append(_ESCAPES[nxt])
                i += 2
            elif nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", raw[i + 2:i + 6] or ""):
                out.append(chr(int(raw[i + 2:i + 6], 16)))
                i += 6
            elif nxt == "\n":
                i += 2
            else:
                raise CirrusError(f"invalid escape sequence '\\{nxt}' in string", p)
        return "".join(out)

    def _template(self) -> Token:
        p = self.pos()
        self.advance()  # opening backtick
        parts = []
        buf: List[str] = []
        while True:
            c = self.peekc()
            if c == "":
                raise CirrusError("unterminated template string", p)
            if c == "`":
                self.advance()
                break
            if c == "\\":
                buf.append(self._escape())
                continue
            if c == "$" and self.peekc(1) == "{":
                if buf:
                    parts.append("".join(buf))
                    buf = []
                hole_pos = self.pos()
                self.advance(2)
                hole = self._lex(in_hole=True)
                end = Token("eof", None, self.pos())
                if not hole:
                    raise CirrusError("empty '${}' in template string", hole_pos)
                parts.append((hole + [end], hole_pos))
                continue
            buf.append(c)
            self.advance()
        if buf:
            parts.append("".join(buf))
        return Token("tmpl", parts, p)


def tokenize(source: str) -> List[Token]:
    return Lexer(source).tokenize()

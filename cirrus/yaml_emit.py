"""A small, dependency-free YAML emitter tuned for Google Cloud Workflows.

It emits block-style YAML with 2-space indentation, matching the style of
Google's own samples. Strings are quoted whenever there is any doubt, so the
output always parses back to exactly the data that was emitted (this is
checked by the round-trip tests with PyYAML).
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, List


class Flow(list):
    """A list rendered inline (``[a, b]``) when all its items are simple."""


class Sym(str):
    """An identifier-like string (step name, variable, function name).

    Symbols are written bare when YAML allows it; ordinary string values are
    always quoted so literal text is easy to tell apart from names.
    """


_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_./-]*$")
# Words YAML 1.1 or 1.2 would read as booleans or null.
_RESERVED = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}
# Characters YAML forbids or treats as line breaks: always written as escapes.
_UNSAFE_CHARS = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\ufeff\ud800-\udfff\ufffe\uffff]")


def format_float(v: float) -> str:
    if math.isinf(v) or math.isnan(v):
        raise ValueError("infinite or NaN numbers can't be represented")
    r = repr(v)
    if "e" in r:
        mant, exp = r.split("e")
        if "." not in mant:
            mant += ".0"
        r = f"{mant}e{exp}"
    return r


def _plain_ok(s: str, flow: bool) -> bool:
    if not s or s.lower() in _RESERVED:
        return False
    if _PLAIN.fullmatch(s):
        return True
    if flow:
        return False
    # Workflows expressions are conventionally written unquoted: ${a + b}
    return (
        s.startswith("${") and s.endswith("}")
        and ": " not in s and " #" not in s and not s.endswith(":")
        and not _UNSAFE_CHARS.search(s) and "\t" not in s
    )


def _quote(s: str) -> str:
    if '"' in s and "'" not in s and not _UNSAFE_CHARS.search(s):
        return "'" + s + "'"
    # json.dumps escapes quotes, backslashes and C0 controls; escape the rest of
    # YAML's non-printable set ourselves.
    out = json.dumps(s, ensure_ascii=False)
    return _UNSAFE_CHARS.sub(lambda m: "\\u%04X" % ord(m.group()), out)


def scalar(v: Any, flow: bool = False, key: bool = False) -> str:
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return format_float(v)
    if isinstance(v, str):
        bare = isinstance(v, Sym) or key or v.startswith("${")
        return v if bare and _plain_ok(v, flow) else _quote(v)
    raise TypeError(f"cannot emit {type(v).__name__} as a YAML scalar")


def _is_scalar(v: Any) -> bool:
    return v is None or isinstance(v, (bool, int, float, str))


def _inline(v: Any):
    """Return the inline rendering of v, or None if it needs block style."""
    if _is_scalar(v):
        return scalar(v)
    if isinstance(v, dict) and not v:
        return "{}"
    if isinstance(v, list) and not v:
        return "[]"
    if isinstance(v, Flow) and all(_is_scalar(x) for x in v):
        text = "[" + ", ".join(scalar(x, flow=True) for x in v) + "]"
        if len(text) <= 80:
            return text
    return None


def _block(node: Any, indent: int) -> List[str]:
    sp = " " * indent
    lines: List[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            key = scalar(k, key=True)
            inline = _inline(v)
            if inline is not None:
                lines.append(f"{sp}{key}: {inline}")
            else:
                lines.append(f"{sp}{key}:")
                lines.extend(_block(v, indent + 2))
    elif isinstance(node, list):
        for item in node:
            inline = _inline(item)
            if inline is not None:
                lines.append(f"{sp}- {inline}")
            else:
                sub = _block(item, indent + 2)
                sub[0] = sp + "- " + sub[0][indent + 2:]
                lines.extend(sub)
    else:
        lines.append(sp + scalar(node))
    return lines


def dump(data: Any, header: str = "") -> str:
    """Serialize data (dicts, lists, scalars) to a YAML document."""
    lines: List[str] = []
    if header:
        lines.extend("# " + h if h else "#" for h in header.splitlines())
    if isinstance(data, dict) and data:
        first = True
        for k, v in data.items():
            if not first:
                lines.append("")
            first = False
            lines.extend(_block({k: v}, 0))
    else:
        inline = _inline(data)
        lines.extend([inline] if inline is not None else _block(data, 0))
    return "\n".join(lines) + "\n"

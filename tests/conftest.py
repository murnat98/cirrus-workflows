import copy
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cirrus import compile_source  # noqa: E402

TESTS = ROOT / "tests"


def norm_expr(s: str) -> str:
    """Remove whitespace outside string literals, so ${a+b} == ${a + b}."""
    out, quote, i = [], None, 0
    while i < len(s):
        c = s[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < len(s):
                out.append(s[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            out.append(c)
        elif not c.isspace():
            out.append(c)
        i += 1
    return "".join(out)


def normalize(data):
    """Plain dicts/lists with whitespace-normalized expressions."""
    if isinstance(data, dict):
        return {normalize(k): normalize(v) for k, v in data.items()}
    if isinstance(data, list):
        return [normalize(v) for v in data]
    if isinstance(data, str):
        s = str(data)
        return norm_expr(s) if s.startswith("${") else s
    return data


def compile_data(src: str) -> dict:
    """Compile, emit YAML, and parse it back: plain data exactly as Workflows would read it."""
    import yaml
    result = compile_source(src)
    data = yaml.safe_load(result.yaml())
    return data


def steps(src: str) -> list:
    return compile_data(src)["main"]["steps"]


def body(src: str) -> dict:
    """Body of the single step a program compiles to."""
    s = steps(src)
    assert len(s) == 1, s
    return next(iter(s[0].values()))


def warnings(src: str):
    return [w.message for w in compile_source(src).warnings]


def _relax(schema):
    """The official schema types some fields as plain numbers; Workflows also
    accepts expressions there (e.g. `timeout: ${t}`). Allow `${...}` strings
    wherever a number or integer is required."""
    expr = {"type": "string", "pattern": r"^\$\{.+\}$"}
    if isinstance(schema, dict):
        out = {k: _relax(v) for k, v in schema.items()}
        if out.get("type") in ("number", "integer"):
            num = {k: v for k, v in out.items() if k not in ("description",)}
            return {"anyOf": [num, expr], **({"description": out["description"]} if "description" in out else {})}
        return out
    if isinstance(schema, list):
        return [_relax(v) for v in schema]
    return schema


@pytest.fixture(scope="session")
def schema_validator():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((TESTS / "schema" / "workflows.schema.json").read_text())
    return jsonschema.Draft7Validator(_relax(copy.deepcopy(schema)))

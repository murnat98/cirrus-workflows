"""The emitter must produce YAML that parses back to exactly the input."""
import random

import pytest
import yaml

from cirrus.yaml_emit import Flow, Sym, dump, scalar

TRICKY = [
    "", " ", "yes", "No", "ON", "off", "y", "n", "true", "False", "NULL", "null", "~",
    "123", "-1", "+1", "1e3", "1.5", ".5", ".inf", "-.inf", ".nan", "0x1F", "0o17", "1_000",
    "2001-01-01", "12:30:00", "-", "- a", ":", "a:", "a: b", "a:b", "#x", "a #b", "a#b",
    "${a}", "${a: b}", "${a #b}", "${a}:", '${"x" + y}', "${'x'}", "${a\nb}", "${",
    "'", '"', "'\"", "\n", "a\nb", "tab\tx", "  lead", "trail ", "日本語", "é", "\u2028", "\u0085",
    "\x00", "\x7f", "\ufeff", "@x", "`x", "!x", "&x", "*x", "|", ">", "%x", "[a]", "{a}", "a,b",
    "?", "? x", "a b", "https://example.com/a?b=c#d", "http.get", "my_var", "_x", "a/b", "a-b",
    "\\", "C:\\path", "<<", "=", "${a}${b}",
]


def rand_str(r):
    if r.random() < 0.6:
        return r.choice(TRICKY)
    alphabet = "ab:# -'\"${}[],\n\t\\é?!&*|>%@`~."
    return "".join(r.choice(alphabet) for _ in range(r.randint(0, 8)))


def rand_scalar(r):
    k = r.random()
    if k < 0.5:
        s = rand_str(r)
        return Sym(s) if r.random() < 0.3 else s
    if k < 0.65:
        return r.randint(-10**12, 10**12)
    if k < 0.8:
        return r.choice([0.0, -1.5, 1e20, 1e-7, 3.14159, 2.0 ** 60])
    return r.choice([True, False, None])


def rand_data(r, depth=0):
    k = r.random()
    if depth > 3 or k < 0.35:
        return rand_scalar(r)
    if k < 0.6:
        n = r.randint(0, 4)
        items = [rand_data(r, depth + 1) for _ in range(n)]
        return Flow(items) if r.random() < 0.4 else items
    out = {}
    for _ in range(r.randint(0, 4)):
        key = r.randint(0, 99) if r.random() < 0.15 else rand_str(r)
        out[key] = rand_data(r, depth + 1)
    return out


@pytest.mark.parametrize("seed", range(40))
def test_random_round_trip(seed):
    r = random.Random(seed)
    for _ in range(50):
        data = {"main": {"steps": [rand_data(r)]}, rand_str(r) or "k": rand_data(r)}
        assert yaml.safe_load(dump(data)) == data


@pytest.mark.parametrize("s", TRICKY)
def test_tricky_strings(s):
    for value in (s, Sym(s)):
        assert yaml.safe_load(dump({"k": value})) == {"k": value}
        assert yaml.safe_load(dump({value: 1})) == {value: 1}
        assert yaml.safe_load(dump({"k": Flow([value, 1])})) == {"k": [value, 1]}


def test_style():
    assert scalar("${a + b}") == "${a + b}"
    assert scalar('${"a: " + b}') == "'${\"a: \" + b}'"
    assert scalar("hello") == '"hello"'
    assert scalar(Sym("http.get")) == "http.get"
    assert scalar(Sym("yes")) == '"yes"'
    assert scalar(1e20) == "1.0e+20"
    text = dump({"main": {"params": Flow([Sym("args")]), "steps": [{"s": {"assign": [{"x": 1}]}}]}})
    assert text == "main:\n  params: [args]\n  steps:\n    - s:\n        assign:\n          - x: 1\n"


def test_non_finite_floats_are_rejected():
    with pytest.raises(ValueError):
        dump({"x": float("inf")})

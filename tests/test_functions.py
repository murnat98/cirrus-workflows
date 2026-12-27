"""Functions (`fn`): copied into their callers, or called as subworkflows when they must be."""
import re

import pytest
import yaml

import wfsim
from cirrus import CirrusError, compile_source
from conftest import compile_data, steps, warnings


def err(src: str) -> str:
    with pytest.raises(CirrusError) as e:
        compile_source(src)
    return e.value.message


def as_workflows(src: str) -> str:
    return re.sub(r"(?m)^fn (\w+)\(", r"workflow \1(", src)


def responses(method, url, args, n):
    body = {"done": n % 3 == 0, "value": n, "url": url} if "json" in url else f"{method} {url} #{n}"
    return {"code": 404 if "missing" in url else 200, "body": body}


# -- what the output looks like -----------------------------------------------

def test_one_expression_function_becomes_the_expression():
    data = compile_data('''
fn full_name(u) { return u.first + " " + u.last }
fn tagged(x) { return {tag: "t", value: x} }
a = full_name(args.user)
b = len(full_name(args.user)) * 2
c = tagged(1)
''')
    assert list(data) == ["main"]
    assert data["main"]["steps"][0]["assign_4"]["assign"] == [
        {"a": '${args.user.first + " " + args.user.last}'},
        {"b": '${len(args.user.first + " " + args.user.last) * 2}'},
        {"c": {"tag": "t", "value": 1}},
    ]


def test_function_with_steps_is_copied_and_returns_into_the_target():
    s = steps('''
fn fetch(path) {
    resp = http.get("https://api" + path)
    return resp.body
}
a = fetch("/a")
b = fetch("/b")
''')
    assert s == [
        {"http_get_3": {"call": "http.get", "args": {"url": "https://api/a"}, "result": "resp"}},
        {"assign_4": {"assign": [{"a": "${resp.body}"}]}},
        {"http_get_3_2": {"call": "http.get", "args": {"url": "https://api/b"}, "result": "resp"}},
        {"assign_4_2": {"assign": [{"b": "${resp.body}"}]}},
    ]


def test_arguments_stand_in_for_parameters_or_are_evaluated_first():
    s = steps('''
fn post(name, payload, extra = 3) {
    r = http.post("https://x/" + name, body: payload, timeout: extra)
    return r.body
}
who = args.who
x = post("a", {who: who})           // stable arguments are used directly
y = post(args.name, args.payload)   // others are evaluated once, before the body
''')
    assert s[1] == {"http_post_3": {"call": "http.post", "result": "r", "args": {
        "url": "https://x/a", "body": {"who": "${who}"}, "timeout": 3}}}
    assert s[2]["assign_4"]["assign"] == [{"x": "${r.body}"}, {"name": "${args.name}"}, {"payload": "${args.payload}"}]
    assert s[3]["http_post_3_2"]["args"] == {"url": '${"https://x/" + name}', "body": "${payload}", "timeout": 3}


def test_variables_are_renamed_only_on_a_clash():
    s = steps('''
fn get(path) {
    base = "https://api"
    r = http.get(base + path)
    return r.body
}
fn both(x) {
    r = get("/a/" + x)
    return r + get("/b")
}
base = "mine"
v = both(base)
''')
    text = repr(s)
    assert "'base': 'mine'" in text and "'base_2': 'https://api'" in text   # clashes with the caller
    assert "'result': 'r_2'" in text and "'r': '${r_2.body}'" in text      # clashes with the enclosing copy
    assert "'path': '${\"/a/\" + base}'" in text


def test_labels_are_renamed_per_copy():
    s = steps('''
fn poll(url) {
    step check {
        st = http.get(url).body
        if st.done == false { goto check }
    }
    return st
}
a = poll("https://a")
b = poll("https://b")
''')
    names = [next(iter(x)) for x in s]
    assert names == ["check", "assign_7", "check_2", "assign_7_2"]
    assert "'next': 'check_2'" in repr(s[2]) and "'next': 'check'" not in repr(s[2])


def test_early_return_continues_after_the_copy():
    s = steps('''
fn f(x) {
    if x { return 1 }
    sys.log("no")
    return 2
}
a = f(args.x)
b = 3
''')
    assert s[1]["if_3"]["switch"][0]["steps"] == [{"assign_3": {"assign": [{"a": 1}], "next": "assign_8"}}]
    assert s[3] == {"assign_5": {"assign": [{"a": 2}]}}
    assert s[4] == {"assign_8": {"assign": [{"b": 3}]}}    # not merged into the copy's last step


@pytest.mark.parametrize("src, target", [
    ("fn f(x) { if x { return } sys.log(1) }\nf(args.x)", "end"),                      # last in the workflow
    ("fn f(x) { if x { return } sys.log(1) }\nfor i in [1] { f(i) }", "continue"),      # last in a for loop
    ("fn f(x) { if x { return } sys.log(1) }\nwhile true { f(1) }", "while_2"),         # last in a while loop
    ("fn f(x) { if x { return } sys.log(1) }\nif args.a { f(1) }", "noop_2"),           # last in a branch
])
def test_early_return_at_the_end_of_a_block(src, target):
    assert f"'next': '{target}'" in repr(compile_data(src))


def test_must_be_subworkflows():
    data = compile_data('''
fn fact(n) {
    if n <= 1 { return 1 }
    return n * fact(n - 1)
}
fn first(urls) {
    for u in urls {
        if http.get(u).code == 200 { return u }
    }
}
fn transient(e) { return e.code == 429 }
workflow main(args) {
    a = fact(5)
    b = first(args.urls)
    try { c = http.get(args.u) } retry(predicate: transient, max_retries: 3)
}
''')
    assert list(data) == ["main", "fact", "first", "transient"]
    assert data["main"]["steps"][0] == {"call_fact_13": {"call": "fact", "args": {"n": 5}, "result": "a"}}


def test_too_big_to_copy_everywhere_becomes_a_subworkflow():
    big = "fn big(x) {\n" + "".join(
        f'    v{i} = http.post("https://example.com/{i}", body: {{x: x, i: {i}, pad: "{"p" * 40}"}}).body\n'
        for i in range(12)) + "    return v0\n}\n"
    small = 'fn small(x) {\n    r = http.get("https://s/" + x)\n    return r.body\n}\n'
    calls = "".join(f"a{i} = big(args.k{i})\nb{i} = small(args.k{i})\n" for i in range(60))
    result = compile_source(big + small + calls)
    assert list(result.data) == ["main", "big"]
    assert len(result.yaml().encode()) < 128_000
    assert result.yaml().count("call: big") == 60 and "call: small" not in result.yaml()


def test_parallel_copies_get_their_own_variables():
    data = compile_data('''
fn get(path) {
    r = http.get("https://x" + path)
    return r.body
}
first = get("/first")
results = {}
parallel for id in args.ids {
    results[id] = get("/" + id)
}
''')
    text = repr(data)
    assert "'result': 'r'" in text and "'result': 'r_2'" in text and "'shared': ['results']" in text


def test_pure_function_evaluates_arguments_once_and_in_order():
    s = steps('''
fn twice(a) { return [a, a] }
fn pair(a, b) { return {first: a, second: b} }
ids = twice(uuid.generate())
p = pair(http.get("u1").body, http.get("u2").body)
''')
    assert s[0]["assign_4"]["assign"] == [{"_tmp1": "${uuid.generate()}"}, {"ids": ["${_tmp1}", "${_tmp1}"]}]
    assert [next(iter(x)) for x in s[1:]] == ["http_get_5", "assign_5", "http_get_5_2", "assign_5_2"]
    assert s[1]["http_get_5"]["args"] == {"url": "u1"} and s[3]["http_get_5_2"]["args"] == {"url": "u2"}


@pytest.mark.parametrize("src, msg", [
    ("fn main(args) { return 1 }", "'main' must be a workflow"),
    ("workflow main(args) { fn f(x) { return x } }", "functions must be declared at the top level"),
    ("fn f(a, b = 2) { return a + b }\nx = f(1, 2, 3)", "too many arguments for 'f'"),
    ("fn f(a) { return a }\nx = f(b: 1)", "function 'f' has no parameter 'b'"),
    ("fn f(a) { return a }\nx = f()", "missing argument for 'f': a"),
    ("fn f(a) { return a }\nworkflow f() { return 1 }\nx = 1", "declared more than once"),
    ("fn f() { break }\nx = f()", "'break' outside of a loop"),
    ("fn f() { goto top }\nstep top { x = f() }", "unknown step 'top'"),
    ("fn f(a) { return a * 2 }\nf(3)", "the result of 'f(...)' is not used"),
    ("fn g(u) { return http.get(u).body }\nx = true or g(1)", "'g(...)' runs steps"),
    ("fn fn(a) { return a }\nx = 1", "'fn' can't be used as a function name"),
])
def test_errors(src, msg):
    assert msg in err(src)


def test_warnings_inside_a_function_are_reported_once():
    w = warnings("fn f() { return typo }\nx = f()\ny = f()\nz = never")
    assert w == ["'typo' is never assigned in function 'f'", "'never' is never assigned in workflow 'main'"]


def test_fn_is_an_ordinary_name_elsewhere():
    assert steps("fn = 1\nx = fn + 1")[0]["assign_1"]["assign"] == [{"fn": 1}, {"x": "${fn + 1}"}]


# -- what the output does --------------------------------------------------------
# Each program runs twice in the simulator: with its functions copied in, and with
# every `fn` turned into a `workflow`. Results and the calls made must match.

PROGRAMS = {
    "wrappers": ('''
fn call_step(name, args) {
    base = sys.get_env("STEPS_URL")
    try {
        resp = http.post(base + "/" + name, body: args, timeout: 300)
    } retry http.default_retry
    return resp.body
}
fn clarify(prompt) { return call_step("clarify", {prompt: prompt}) }
fn plan(prompt, interests) { return call_step("plan", {prompt: prompt, interests: interests}) }
workflow main(prompt) {
    q = clarify(prompt)
    p = plan(prompt, q)
    call_step("notify", {p: p})
    return [q, p, call_step("last", {})]
}
''', [{"text": "hi"}]),

    "early_returns": ('''
fn classify(x) {
    if x == null { return "none" }
    if x > 10 {
        if x > 100 { return "huge" }
        sys.log("big")
    } else if x < 0 {
        return "negative"
    }
    n = 0
    while true {
        n += 1
        if n > x { return "counted " + string(n) }
        if n == 3 { break }
    }
    try {
        r = http.get("https://json/" + string(x))
        if r.body.done { return "done" }
    } except e {
        return "failed"
    }
    sys.log("fell through")
}
fn positive(x) {
    if x > 0 { return true }
    return false
}
workflow main(args) {
    out = []
    for x in args.xs {
        out = list.concat(out, classify(x))
        classify(x)
    }
    i = 0
    while positive(args.n - i) {
        i += 1
    }
    if args.flag {
        y = 1
    } else if positive(args.n) {
        y = classify(args.n)
    }
    out = list.concat(out, i)
    classify(args.n)
    return out
}
''', [{"xs": [None, 5, 50, 500, -3, 1, 2], "n": 2, "flag": False},
      {"xs": [12, 0], "n": 0, "flag": True}]),

    "nesting": ('''
fn get(path) {
    base = "https://api"
    r = http.get(base + path)
    return r.body
}
fn both(x) {
    r = get("/a/" + x)
    return r + " & " + get("/b")
}
fn label(x) { return "<" + x + ">" }
workflow main(args) {
    base = "mine"
    r = both(base)
    s = label(both(label(args.name)))
    return [base, r, s]
}
''', [{"name": "ada"}]),

    "parallel": ('''
fn get(path) {
    r = http.get("https://x" + path)
    return r.body
}
fn tag(v, id) {
    t = v + "#" + id
    return t
}
workflow main(args) {
    first = get("/first")
    results = {}
    total = ""
    parallel for id in args.ids {
        results[id] = tag(get("/" + id), id)
    }
    parallel {
        branch a {
            total = tag(get("/a"), first)
        }
        branch {
            n = get("/b")
            sys.log(tag(n, "b"))
        }
    }
    return [first, results, total]
}
''', [{"ids": ["x", "y", "z"]}]),

    "labels_and_args": ('''
fn poll(url, limit = 5) {
    tries = 0
    step check {
        st = http.get(url).body
        tries += 1
        if st.done == false and tries < limit {
            goto check
        }
    }
    return [tries, st.value]
}
fn pick(a, b, c = "c") {
    a = a + "!"
    return a + b + c
}
fn pair(a, b) { return {first: a, second: b} }
fn twice(a) { return [a, a] }
workflow main(args) {
    p1 = poll("https://json/1")
    p2 = poll(limit: 2, url: "https://json/2")
    k = pick(args.a, b: "B")
    pr = pair(http.get("u1").body, http.get("u2").body)
    ids = twice(uuid.generate())
    return [p1, p2, k, pr, ids]
}
''', [{"a": "A"}]),

    "errors": ('''
fn checked(url) {
    r = http.get(url)
    if r.code == 404 {
        raise {code: 404, message: "missing " + url}
    }
    return r.body
}
fn safe(url) {
    try {
        return checked(url)
    } except e {
        return "fallback: " + e.message
    }
}
workflow main(args) {
    a = safe("https://ok")
    b = safe("https://missing")
    try {
        c = checked("https://missing/2")
    } except e {
        c = e.code
    }
    return [a, b, c]
}
''', [{}]),
}


@pytest.mark.parametrize("name", PROGRAMS)
def test_copied_functions_behave_like_subworkflows(name, schema_validator):
    src, inputs = PROGRAMS[name]
    inline = compile_source(src)
    called = compile_source(as_workflows(src))
    assert list(inline.data) == ["main"], "every function here can be copied"
    for result in (inline, called):
        errors = list(schema_validator.iter_errors(yaml.safe_load(result.yaml())))
        assert not errors, errors[0].message
    assert not inline.warnings and not called.warnings
    for args in inputs:
        got = wfsim.run(inline.data, args, env_vars={"STEPS_URL": "https://steps"}, responses=responses)
        want = wfsim.run(called.data, args, env_vars={"STEPS_URL": "https://steps"}, responses=responses)
        assert got == want
        assert got[0] is not None and not (isinstance(got[0], tuple) and got[0][0] == "error"), got


def test_simulator_catches_unshared_assignment():
    data = {"main": {"steps": [
        {"a": {"assign": [{"x": 1}]}},
        {"p": {"parallel": {"branches": [{"b1": {"steps": [{"s": {"assign": [{"x": 2}]}}]}},
                                         {"b2": {"steps": [{"t": {"assign": [{"y": 2}]}}]}}]}}},
    ]}}
    with pytest.raises(AssertionError, match="isn't shared"):
        wfsim.run(data)

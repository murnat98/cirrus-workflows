"""Construct-by-construct compiler tests."""
import pytest

from cirrus import CirrusError, compile_source
from conftest import body, compile_data, steps, warnings


def err(src: str) -> CirrusError:
    with pytest.raises(CirrusError) as e:
        compile_source(src)
    return e.value


def err_text(src: str) -> str:
    e = err(src)
    return e.message + " | " + (e.hint or "")


# -- structure ----------------------------------------------------------------

def test_script_mode_becomes_main_with_args():
    data = compile_data("return args.x")
    assert data == {"main": {"params": ["args"], "steps": [{"return_1": {"return": "${args.x}"}}]}}


def test_main_without_params_and_subworkflow_defaults():
    data = compile_data('''
workflow main() { return greet("Ada") }
workflow greet(name, greeting = "Hello", n = -1, opts = {a: [1, 2]}) { return greeting + " " + name }
''')
    assert "params" not in data["main"]
    assert data["greet"]["params"] == ["name", {"greeting": "Hello"}, {"n": -1}, {"opts": {"a": [1, 2]}}]
    assert list(data) == ["main", "greet"]


def test_main_is_emitted_first():
    data = compile_data("workflow helper() { return 1 }\nworkflow main() { return helper() }")
    assert list(data) == ["main", "helper"]


@pytest.mark.parametrize("src, msg", [
    ("workflow main(a, b) { return 1 }", "at most one parameter"),
    ("workflow main(a = 1) { return 1 }", "can't have a default"),
    ("workflow helper() { return 1 }", "no main workflow"),
    ("workflow main() { return 1 }\nworkflow main() { return 2 }", "declared more than once"),
    ("x = 1\nworkflow main() { return 1 }", "also declared"),
    ("workflow main() { return 1 }\nworkflow f(a, a) { return 1 }", "declared twice"),
    ("workflow main() { return 1 }\nworkflow f(a = b) { return 1 }", "must be constants"),
    ("workflow main() { return 1 }\nworkflow parallel() { return 1 }", "can't be used as a workflow name"),
])
def test_workflow_errors(src, msg):
    assert msg in err(src).message


# -- assignment -----------------------------------------------------------------

def test_consecutive_assignments_share_a_step():
    b = body("a = 1\nb = 'two'\nc = [1, a]\nd = {k: a}")
    assert b == {"assign": [{"a": 1}, {"b": "two"}, {"c": [1, "${a}"]}, {"d": {"k": "${a}"}}]}


def test_assign_steps_split_at_50():
    s = steps("\n".join(f"v{i} = {i}" for i in range(120)))
    sizes = [len(next(iter(st.values()))["assign"]) for st in s]
    assert sizes == [50, 50, 20]


def test_compound_and_path_assignment():
    b = body('m = {}\nm.a = 1\nm["b-c"] = 2\nl = [0]\nl[0] += 5\nm.in = 3\nx = 2\nx *= 3')
    assert b["assign"] == [
        {"m": {}}, {"m.a": 1}, {'m["b-c"]': 2}, {"l": [0]}, {"l[0]": "${l[0] + 5}"},
        {'m["in"]': 3}, {"x": 2}, {"x": "${x * 3}"},
    ]


def test_literal_string_that_looks_like_an_expression_stays_literal():
    assert body('x = "${not_an_expr}"')["assign"] == [{"x": '${"${not_an_expr}"}'}]


def test_multiline_and_escaped_strings():
    b = body('x = """\nline 1\n  line 2"""\ny = "tab\\tquote\\"u\\u00e9"')
    assert b["assign"] == [{"x": "line 1\n  line 2"}, {"y": 'tab\tquote"u\u00e9'}]


def test_triple_quoted_strings_are_dedented():
    src = 'x = """\n        SELECT *\n          FROM t\\n\n        WHERE a = \'"\'\n    """\ny = """one line"""'
    assert body(src)["assign"] == [{"x": "SELECT *\n  FROM t\n\nWHERE a = \'\"\'"}, {"y": "one line"}]


def test_template_strings():
    b = body('n = 1\nx = `a ${n} b ${string(n + 1)}`\ny = `${n}`\nz = `plain`')
    assert b["assign"][1:] == [
        {"x": '${"a " + n + " b " + string(n + 1)}'},
        {"y": "${n}"},
        {"z": "plain"},
    ]


# -- expressions ----------------------------------------------------------------

@pytest.mark.parametrize("src, expected", [
    ("(a + b) * c", "(a + b) * c"),
    ("a - (b - c)", "a - (b - c)"),
    ("a - b - c", "a - b - c"),
    ("-(a + b)", "-(a + b)"),
    ("- -a", "-(-a)"),
    ("!a && b || !(c)", "not(a) and b or not(c)"),
    ("not (a and b)", "not(a and b)"),
    ("a not in b", "not(a in b)"),
    ("a ~/ 2 % 3", "a // 2 % 3"),
    ("a.b[0].c", "a.b[0].c"),
    ("(a + b).c", "(a + b).c"),
    ("x.in + x.null", 'x["in"] + x["null"]'),
    ("len([a, [1, 2.5], null, true])", "len([a, [1, 2.5], null, true])"),
    ("text.split(s, \",\")[0]", 'text.split(s, ",")[0]'),
    ("a == (b == c)", "a == (b == c)"),
    ("1e20 + 1.5", "1.0e+20 + 1.5"),
])
def test_expression_output(src, expected):
    pre = "a = 1\nb = 1\nc = 1\nx = {}\ns = ''\n"
    assert body(pre + "r = " + src)["assign"][-1] == {"r": "${" + expected + "}"}


def test_chained_comparison_is_rejected():
    assert "can't be chained" in err("x = 1 < 2 < 3").message


# -- calls --------------------------------------------------------------------

def test_positional_arguments_for_builtin_steps():
    s = steps('sys.log("hi", "WARNING")\nr = http.get("https://x", auth: {type: "OIDC"})\nsys.sleep(5)')
    assert s == [
        {"log_1": {"call": "sys.log", "args": {"data": "hi", "severity": "WARNING"}}},
        {"http_get_2": {"call": "http.get", "args": {"url": "https://x", "auth": {"type": "OIDC"}}, "result": "r"}},
        {"sleep_3": {"call": "sys.sleep", "args": {"seconds": 5}}},
    ]


def test_named_arguments_make_any_function_a_call_step():
    b = body('parts = text.split(source: "a,b", separator: ",")')
    assert b == {"call": "text.split", "args": {"source": "a,b", "separator": ","}, "result": "parts"}


def test_connector_call_and_step_name():
    s = steps('r = googleapis.pubsub.v1.projects.topics.publish(topic: "t", body: {messages: []})')
    assert list(s[0]) == ["topics_publish_1"]


def test_subworkflow_call_maps_positional_args():
    data = compile_data("workflow main() { r = f(1, c: 3) }\nworkflow f(a, b = 2, c = 0) { return a }")
    assert data["main"]["steps"] == [{"call_f_1": {"call": "f", "args": {"a": 1, "c": 3}, "result": "r"}}]


@pytest.mark.parametrize("src, msg", [
    ("workflow main() { f() }\nworkflow f(a) { return a }", "missing argument for 'f': a"),
    ("workflow main() { f(1, 2) }\nworkflow f(a) { return a }", "too many arguments"),
    ("workflow main() { f(b: 1) }\nworkflow f(a) { return a }", "has no parameter 'b'"),
    ("workflow main() { f(1, a: 2) }\nworkflow f(a) { return a }", "given more than once"),
    ("r = googleapis.x.y(1)", "needs named arguments"),
    ("len([1])", "is not used"),
    ("f(1)(2)", "only named functions can be called"),
    ("f(a: 1, 2)", "positional arguments must come before"),
])
def test_call_errors(src, msg):
    assert msg in err(src).message


def test_step_calls_inside_expressions_are_hoisted():
    s = steps('workflow main() { x = 1 + f(2).y }\nworkflow f(v) { return {y: v} }')
    assert s == [
        {"call_f_1": {"call": "f", "args": {"v": 2}, "result": "_tmp1"}},
        {"assign_1": {"assign": [{"x": "${1 + _tmp1.y}"}]}},
    ]


def test_nested_hoisting_order():
    s = steps('x = http.post("u", body: {n: len(http.get("v").body)})')
    assert s == [
        {"http_get_1": {"call": "http.get", "args": {"url": "v"}, "result": "_tmp1"}},
        {"http_post_1": {"call": "http.post", "args": {"url": "u", "body": {"n": "${len(_tmp1.body)}"}},
                         "result": "x"}},
    ]


def test_map_literal_inside_expression_is_hoisted():
    b = body("a = {}\nm = map.merge(a, {k: 1})")
    assert b["assign"] == [{"a": {}}, {"_tmp1": {"k": 1}}, {"m": "${map.merge(a, _tmp1)}"}]


def test_return_and_raise_with_calls():
    s = steps('return http.get("u").body')
    assert s[1] == {"return_1": {"return": "${_tmp1.body}"}}
    s = steps('raise {code: 1, message: "m", tags: ["a"]}')
    assert s == [{"raise_1": {"raise": {"code": 1, "message": "m", "tags": ["a"]}}}]


def test_step_call_right_of_and_is_rejected():
    e = err('ok = true\nif ok and http.get("u").code == 200 { return 1 }')
    assert "right side of 'and'/'or'" in e.message


# -- if / else ----------------------------------------------------------------

def test_if_else_chain():
    sw = steps("x = 1\nif x > 1 { y = 1 } else if x < 0 { return 2 } else { raise \"bad\" }")[1]["if_2"]
    assert sw == {"switch": [
        {"condition": "${x > 1}", "steps": [{"assign_2": {"assign": [{"y": 1}]}}]},
        {"condition": "${x < 0}", "return": 2},
        {"condition": True, "raise": "bad"},
    ]}


def test_else_if_needing_setup_is_nested():
    sw = steps('x = 1\nif x == 1 { y = 1 } else if http.get("u").code == 2 { y = 2 }')[1]["if_2"]
    assert sw["switch"][0]["condition"] == "${x == 1}"
    nested = sw["switch"][1]
    assert nested["condition"] is True
    assert list(nested["steps"][0]) == ["http_get_2"]
    assert "switch" in nested["steps"][1]["if_2_2"]


def test_condition_calls_are_hoisted_before_switch():
    s = steps('if http.get("u").code == 200 { return 1 }')
    assert list(s[0]) == ["http_get_1"] and s[1]["if_1"]["switch"][0]["condition"] == "${_tmp1.code == 200}"


def test_long_if_chains_are_split_into_nested_switches():
    src = "x = 1\nif x == 0 { return 0 }\n" + "".join(f"else if x == {i} {{ return {i} }}\n" for i in range(1, 60)) + "else { return -1 }"
    sw = steps(src)[1]
    entries = next(iter(sw.values()))["switch"]
    assert len(entries) == 50
    assert entries[-1]["condition"] is True and "steps" in entries[-1]


def test_empty_bodies_get_a_noop():
    sw = steps("x = 1\nif x { } else { x = 2 }")[1]["if_2"]
    assert sw["switch"][0]["steps"] == [{"noop_2": {"assign": [{"_noop": None}]}}]


# -- loops --------------------------------------------------------------------

def test_for_in_with_index_and_continue_break():
    b = body("for i, v in [1, 2] { if v == 1 { continue }\nif v == 2 { break } }")
    assert b["for"]["value"] == "v" and b["for"]["index"] == "i" and b["for"]["in"] == [1, 2]
    conds = [next(iter(st.values()))["switch"][0] for st in b["for"]["steps"]]
    assert conds == [{"condition": "${v == 1}", "next": "continue"}, {"condition": "${v == 2}", "next": "break"}]


def test_for_ranges():
    assert body("for i in 1..10 { sys.log(i) }")["for"]["range"] == [1, 10]
    assert body("for i in -1.5..2 { sys.log(i) }")["for"]["range"] == [-1.5, 2]
    n = "n = 3\n"
    assert steps(n + "for i in 0..n - 1 { sys.log(i) }")[1]["for_2"]["for"]["range"] == "${[0, n - 1]}"


def test_for_over_dynamic_list_uses_expression():
    assert steps("a = 1\nfor v in [a, 2] { sys.log(v) }")[1]["for_2"]["for"]["in"] == "${[a, 2]}"


def test_loop_variables_do_not_leak():
    w = warnings("for v in [1] { inner = v }\nreturn inner")
    assert any("'inner' was created inside the for loop" in m for m in w)
    assert warnings("total = 0\nfor v in [1] { total += v }\nreturn total") == []


def test_while_loop_structure():
    s = steps("i = 0\nwhile i < 3 { i += 1 }\nreturn i")
    assert s[1] == {"while_2": {"switch": [{
        "condition": "${i < 3}",
        "steps": [{"assign_2": {"assign": [{"i": "${i + 1}"}], "next": "while_2"}}],
    }]}}


def test_while_with_break_and_continue():
    s = steps("i = 0\nwhile true {\n i += 1\n if i == 2 { continue }\n if i > 5 { break }\n}")
    assert s[0] == {"assign_1": {"assign": [{"i": 0}, {"_break1": False}]}}
    loop = s[1]["while_2"]["switch"][0]
    assert loop["condition"] == "${not(_break1)}"
    cont, brk = loop["steps"][1], loop["steps"][2]
    assert cont["if_4"]["switch"][0] == {"condition": "${i == 2}", "next": "while_2"}
    assert brk["if_5"]["switch"][0]["steps"] == [{"break_5": {"assign": [{"_break1": True}], "next": "while_2"}}]
    assert loop["steps"][-1] == {"loop_2": {"next": "while_2"}}


def test_while_condition_with_call_reevaluates_each_iteration():
    s = steps('while http.get("u").body.busy { sys.sleep(1) }')
    assert s[0]["http_get_1"]["result"] == "_tmp1"
    assert s[1]["while_1"]["switch"][0]["steps"][-1]["sleep_1"]["next"] == "http_get_1"


def test_break_outside_loop_and_in_branch():
    assert "outside of a loop" in err("break").message
    e = err("x = 1\nwhile true { parallel { branch { break } branch { x = 2 } } }")
    assert "can't leave a parallel branch" in e.message
    assert "isn't supported in a parallel for" in err("parallel for v in [1] { break }").message


# -- parallel -----------------------------------------------------------------

def test_parallel_infers_shared_variables():
    s = steps('a = 0\nb = []\nparallel {\n branch one {\n  a = 1\n  local = 5\n }\n branch {\n  b = list.concat(b, 1)\n }\n}')
    par = s[1]["parallel_3"]["parallel"]
    assert par["shared"] == ["a", "b"]
    assert [next(iter(br)) for br in par["branches"]] == ["one", "branch_8"]


def test_parallel_options_and_for():
    s = steps('total = 0\nparallel(concurrency_limit: 2, exception_policy: "continueAll", shared: [extra]) for v in [1, 2] { total += v }')
    par = s[1]["parallel_for_2"]["parallel"]
    assert par["exception_policy"] == "continueAll" and par["concurrency_limit"] == 2
    assert par["shared"] == ["total", "extra"]
    assert par["for"]["value"] == "v"


@pytest.mark.parametrize("src, msg", [
    ("parallel { branch { x = 1 } }", "2 to 10 branches"),
    ("parallel(limit: 2) { branch { x = 1 } branch { x = 2 } }", "unknown parallel option"),
    ('parallel(exception_policy: "stop") for v in [1] { x = v }', "must be \"continueAll\""),
    ("parallel(5) for v in [1] { x = v }", "must be named"),
    ("step top { x = 1 }\nparallel { branch { goto top } branch { x = 2 } }", "can't jump to 'top' from inside a parallel branch"),
])
def test_parallel_errors(src, msg):
    assert msg in err(src).message


def test_branch_local_variable_warning():
    w = warnings("parallel { branch { r = 1 } branch { s = 2 } }\nreturn r")
    assert any("created inside the parallel branch" in m for m in w)


# -- try / retry / except -------------------------------------------------------

def test_try_single_call_is_inlined():
    b = body('try { r = http.get("u") } retry http.default_retry')
    assert b == {"try": {"call": "http.get", "args": {"url": "u"}, "result": "r"},
                 "retry": "${http.default_retry}"}


def test_try_with_steps_custom_retry_and_except():
    b = body('try {\n r = http.get("u")\n x = r.body\n} retry(predicate: http.default_retry_predicate, max_retries: 3) except e {\n raise e\n}')
    assert b["try"]["steps"][0]["http_get_2"]["result"] == "r"
    assert b["retry"] == {"predicate": "${http.default_retry_predicate}", "max_retries": 3}
    assert b["except"] == {"as": "e", "steps": [{"raise_5": {"raise": "${e}"}}]}


def test_except_without_variable_and_empty_body():
    b = body('try { http.get("u") } except { }')
    assert b["except"] == {"steps": [{"noop_1": {"assign": [{"_noop": None}]}}]}


@pytest.mark.parametrize("src, msg", [
    ('try { http.get("u") }', "needs a 'retry' and/or an 'except'"),
    ('try { http.get("u") } retry(max_retries: 3)', "needs a 'predicate'"),
    ('try { http.get("u") } retry(predicate: p, tries: 3)', "unknown retry option"),
    ('try { http.get("u") } retry(predicate: p, backoff: {delay: 1})', "unknown backoff option"),
])
def test_try_errors(src, msg):
    assert msg in err(src).message


# -- jumps and named steps ------------------------------------------------------

def test_goto_attaches_to_previous_step_or_stands_alone():
    s = steps("step top { x = 1 }\nx = 2\ngoto top")
    assert s[1] == {"assign_2": {"assign": [{"x": 2}], "next": "top"}}
    s = steps("step top { x = 1 }\nif x { x = 2 }\ngoto top")
    assert s[2] == {"goto_3": {"next": "top"}}


def test_bare_return_ends_execution():
    assert steps("x = 1\nreturn") == [{"assign_1": {"assign": [{"x": 1}], "next": "end"}}]
    assert body("return") == {"next": "end"}


def test_named_steps_flatten_or_group():
    s = steps("step one { x = 1 }\nstep two {\n y = 2\n sys.log(y)\n}")
    assert s[0] == {"one": {"assign": [{"x": 1}]}}
    assert list(s[1]["two"]) == ["steps"] and len(s[1]["two"]["steps"]) == 2


def test_named_steps_are_not_merged_with_neighbours():
    s = steps("a = 1\nstep two { b = 2 }\nc = 3")
    assert [next(iter(x)) for x in s] == ["assign_1", "two", "assign_3"]


@pytest.mark.parametrize("src, msg", [
    ("goto nowhere", "unknown step 'nowhere'"),
    ("step target { x = 1 }\ngoto targte", "did you mean 'target'"),
    ("step a { x = 1 }\nstep a { x = 2 }", "used more than once"),
    ("if true { step inner { x = 1 } }\ngoto inner", "nested inside another block"),
    ("step top { x = 1 }\nfor v in [1] { goto top }", "from inside a for loop"),
    ("step end { x = 1 }\ngoto end", "'end' can't be used as a step name"),
    ("while true { step break { x = 1 } }", "'break' can't be used as a step name"),
    ("parallel { branch continue { x = 1 } branch { y = 1 } }", "'continue' can't be used as a step name"),
])
def test_jump_errors(src, msg):
    assert msg in err_text(src)


def test_unreachable_code_warning():
    assert "unreachable code" in warnings("return 1\nx = 2")
    assert warnings("goto skip\nx = 2\nstep skip { return 1 }") == ["unreachable code"]


def test_undefined_variable_warning():
    w = warnings("total = 1\nreturn totl")
    assert any("'totl' is never assigned" in m for m in w)


# -- syntax -------------------------------------------------------------------

def test_comments_semicolons_and_line_continuation():
    b = body('''
// line comment
# hash comment
/* block
   comment */ x = 1; y = 2
z = x +
    y
m = {
    a: 1,   // trailing comma below
    b: 2,
}
f = len([
    1,
    2,
])
''')
    assert b["assign"] == [{"x": 1}, {"y": 2}, {"z": "${x + y}"}, {"m": {"a": 1, "b": 2}}, {"f": "${len([1, 2])}"}]


@pytest.mark.parametrize("src, msg", [
    ("x = ", "expected an expression"),
    ("x = (1", "expected ')'"),
    ("if x { y = 1", "never closed"),
    ("x + 1", "only assignments and function calls"),
    ("x = 1 y = 2", "expected end of statement"),
    ('x = "abc', "unterminated string"),
    ("x = `a ${b`", "unterminated"),
    ("x = 1abc", "invalid number"),
    ("x = @", "unexpected character"),
    ("é = 1", "unexpected character"),
    ("x = ²", "unexpected character"),
    ("else { }", "'else' without a matching 'if'"),
    ("for x of y { }", "expected 'in'"),
    ("1 = 2", "left side of an assignment"),
    ("x = {a 1}", "expected ':'"),
    ("x = {[1, 2]}", "expected ']'"),
])
def test_syntax_errors(src, msg):
    assert msg in err(src).message


def test_error_positions_and_rendering():
    src = "x = 1\nif x {\n    goto missing\n}"
    e = err(src)
    assert (e.pos.line, e.pos.col) == (3, 5)
    text = e.render(src, "f.cirrus")
    assert "f.cirrus:3:5" in text and "    ^" in text


def test_field_names_with_newlines_use_brackets():
    assert body('m = {}\nx = m["a\\n"]')["assign"][-1] == {"x": '${m["a\\n"]}'}

"""Tests for the Vim/Neovim support in editors/vim.

The keyword checks always run. The rest drives a real editor in headless
mode: `nvim` or `vim` from PATH, or the program named by $CIRRUS_TEST_VIM.
Without one they are skipped.
"""
import os
import re
import shutil
import subprocess
import sys

import pytest

from cirrus.compiler import CONTEXTUAL_KEYWORDS
from cirrus.lexer import KEYWORDS
from conftest import ROOT

PLUGIN = ROOT / "editors" / "vim"
SYNTAX = (PLUGIN / "syntax" / "cirrus.vim").read_text()
EXAMPLES = sorted((ROOT / "examples").glob("*.cirrus"))


def test_syntax_covers_every_keyword():
    keywords = set()
    for line in SYNTAX.splitlines():
        m = re.match(r"syn keyword (cirrus\w+)\s+(.*)", line)
        if m and m.group(1) != "cirrusTodo":
            keywords.update(w for w in m.group(2).split() if "=" not in w and w != "skipwhite")
    assert keywords == KEYWORDS


def test_syntax_covers_every_contextual_keyword():
    for word in CONTEXTUAL_KEYWORDS:
        assert re.search(r"syn match cirrus\w+ /.*\\<(\\%\()?[\w\\|]*\b" + word + r"\b", SYNTAX), word


# -- headless editor ------------------------------------------------------------

def _editor():
    prog = os.environ.get("CIRRUS_TEST_VIM") or shutil.which("nvim") or shutil.which("vim")
    if not prog:
        pytest.skip("neither nvim nor vim is installed")
    return prog


def run_editor(tmp_path, file, *commands):
    """Open `file` with the plugin loaded, run Ex commands from a script (Vim
    takes at most ten -c arguments), and return what they wrote with Out()."""
    prog = _editor()
    out = tmp_path / "out.txt"
    out.write_text("")
    helper = tmp_path / "helper.vim"
    helper.write_text(
        'function! Out(text) abort\n'
        '  call writefile(type(a:text) == type([]) ? a:text : [a:text], $CIRRUS_OUT, "a")\n'
        'endfunction\n'
        'function! Group(l, c) abort\n'
        '  return synIDattr(synID(a:l, a:c, 1), "name")\n'
        'endfunction\n')
    nvim = "nvim" in os.path.basename(prog)
    argv = [prog, "--headless"] if nvim else [prog, "-N", "-es"]
    argv += ["-u", "NONE", "-i", "NONE",
             "--cmd", f"set rtp^={PLUGIN}", "--cmd", "filetype plugin indent on",
             "--cmd", "syntax on", "--cmd", f"source {helper}", str(file)]
    script = tmp_path / "commands.vim"
    script.write_text("\n".join([*commands, "qa!"]) + "\n")
    argv += ["-c", f"source {script}"]
    env = dict(os.environ, HOME=str(tmp_path), CIRRUS_OUT=str(out), PYTHONPATH=str(ROOT))
    subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=60)
    return out.read_text().splitlines()


def test_filetype_and_options(tmp_path):
    f = tmp_path / "x.cirrus"
    f.write_text("x = 1\n")
    out = run_editor(tmp_path, f, r'call Out(join([&ft, b:current_syntax, &inde, &cms, &sw, &et], "|"))')
    assert out == ["cirrus|cirrus|GetCirrusIndent(v:lnum)|// %s|4|1"]


HIGHLIGHT_CASES = [
    # (line, text, expected group of the text's first character)
    ('workflow main(args) {', 'workflow', 'cirrusDefine'),
    ('workflow main(args) {', 'main', 'cirrusWorkflowName'),
    ('fn full_name(user) {', 'fn', 'cirrusDefine'),
    ('fn full_name(user) {', 'full_name', 'cirrusWorkflowName'),
    ('    fn = 1', 'fn', ''),
    ('    step = 1; retry = 3', 'step', ''),
    ('    step = 1; retry = 3', 'retry', ''),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '"a', 'cirrusString'),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '\\t', 'cirrusEscape'),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '\\q', 'cirrusEscapeError'),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '`x', 'cirrusTemplate'),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '${n', 'cirrusInterpDelim'),
    ('    s = "a\\tb\\q" + `x ${n} \\${y}`', '\\${', 'cirrusEscape'),
    ('    m = {key: 2.5e3, "k": 10, if: null}', 'key', 'cirrusKey'),
    ('    m = {key: 2.5e3, "k": 10, if: null}', '2.5e3', 'cirrusFloat'),
    ('    m = {key: 2.5e3, "k": 10, if: null}', '10', 'cirrusNumber'),
    ('    m = {key: 2.5e3, "k": 10, if: null}', 'null', 'cirrusNull'),
    ('    r = googleapis.bigquery.v2.jobs.insert(projectId: p)', 'googleapis', 'cirrusFunctionCall'),
    ('    for i in 1..n { if not ok and i in xs { break } }', 'for', 'cirrusRepeat'),
    ('    for i in 1..n { if not ok and i in xs { break } }', '..', 'cirrusOperator'),
    ('    for i in 1..n { if not ok and i in xs { break } }', 'not', 'cirrusWordOperator'),
    ('    for i in 1..n { if not ok and i in xs { break } }', 'break', 'cirrusStatement'),
    ('    parallel(concurrency_limit: 2) for v in xs { y = v }', 'parallel', 'cirrusParallel'),
    ('    parallel { branch fetch { a = 1 } branch { b = 2 } }', 'branch', 'cirrusBranchKeyword'),
    ('    parallel { branch fetch { a = 1 } branch { b = 2 } }', 'fetch', 'cirrusLabel'),
    ('    try { x = http.get(u) } retry http.default_retry', 'try', 'cirrusException'),
    ('    try { x = http.get(u) } retry http.default_retry', 'retry', 'cirrusRetry'),
    ('    try { x = http.get(u) } retry http.default_retry', 'http.default', 'cirrusBuiltinValue'),
    ('    except e {', 'except', 'cirrusExcept'),
    ('    step poll { goto poll }', 'step', 'cirrusStepKeyword'),
    ('    step poll { goto poll }', 'poll', 'cirrusLabel'),
    ('    step poll { goto poll }', 'goto', 'cirrusGoto'),
    ('    x = a ~/ 2 // note', '~/', 'cirrusOperator'),
    ('    x = a ~/ 2 // note', '// note', 'cirrusComment'),
    ('    # TODO: hash comment', 'TODO', 'cirrusTodo'),
    ('    /* block */ x = 1', '/*', 'cirrusBlockComment'),
]


def test_highlight_groups(tmp_path):
    lines = list(dict.fromkeys(line for line, _, _ in HIGHLIGHT_CASES)) + ["}"]
    f = tmp_path / "h.cirrus"
    f.write_text("\n".join(lines) + "\n")
    probes = []
    for line, text, _ in HIGHLIGHT_CASES:
        lnum = lines.index(line) + 1
        probes.append(f"call Out(Group({lnum}, {line.index(text) + 1}))")
    out = run_editor(tmp_path, f, *probes)
    got = [(text, g) for (_, text, _), g in zip(HIGHLIGHT_CASES, out)]
    assert got == [(text, group) for _, text, group in HIGHLIGHT_CASES]


def _flatten(source: str) -> str:
    """Remove indentation, except inside triple-quoted strings (it is part of the value)."""
    out, in_string = [], False
    for line in source.split("\n"):
        out.append(line if in_string else line.lstrip())
        if line.count('"""') % 2:
            in_string = not in_string
    return "\n".join(out)


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_reindenting_examples_reproduces_them(tmp_path, example):
    f = tmp_path / example.name
    f.write_text(_flatten(example.read_text()))
    run_editor(tmp_path, f, "normal! gg=G", "write")
    assert f.read_text() == example.read_text()


def test_indent_while_typing(tmp_path):
    f = tmp_path / "t.cirrus"
    f.write_text("")
    keys = r"iworkflow main(args) {\rif x {\ry = f(a,\rb)\r} else {\rt = a +\rb\rz = 1\r}\r}\<Esc>"
    run_editor(tmp_path, f, f'exe "normal! {keys}"', "write")
    assert f.read_text() == (
        "workflow main(args) {\n"
        "    if x {\n"
        "        y = f(a,\n"
        "              b)\n"
        "    } else {\n"
        "        t = a +\n"
        "            b\n"
        "        z = 1\n"
        "    }\n"
        "}\n")


@pytest.mark.parametrize("source, expected", [
    ("y = 1\nstep check { x = 1 }\ngoto chek\n", ["3:1 E unknown step 'chek'"]),
    ("y = never_set\nz = foo(1)\n", ["1:5 W 'never_set' is never assigned in workflow 'main'",
                                      "2:5 W unknown function 'foo'"]),
    ("workflow f() { }\n", ["0:0 E no main workflow found"]),
])
def test_make_fills_the_quickfix_list(tmp_path, source, expected):
    f = tmp_path / "w.cirrus"
    f.write_text(source)
    out = run_editor(tmp_path, f, f"let g:cirrus_executable = '{sys.executable} -m cirrus'", "compiler cirrus",
                     "silent make",
                     'call Out(map(getqflist(), {_, e -> printf("%d:%d %s %s", e.lnum, e.col, e.type, e.text)}))')
    assert out == expected

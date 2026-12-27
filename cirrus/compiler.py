"""Compile a Cirrus AST into Google Cloud Workflows data (dicts/lists/scalars)."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple

from .errors import CirrusError, Warning_
from .nodes import (
    Arg, Assign, Binary, Branch, Break, Call, Continue, ExprStmt, FnReturn, For, Goto, If, Index,
    ListLit, Literal, MapEntry, MapLit, Member, Name, Parallel, Pos, Program, Raise, Retry, Return,
    StepBlock, Template, Try, Unary, While, Workflow, Param,
)
from .yaml_emit import Flow, Sym, dump, format_float

# ---------------------------------------------------------------------------
# Knowledge about the Workflows runtime
# ---------------------------------------------------------------------------

# Functions that can only run as a `call` step (they block or have side effects).
BLOCKING = {
    "http.get", "http.post", "http.put", "http.patch", "http.delete", "http.request",
    "sys.log", "sys.sleep", "sys.sleep_until",
    "events.create_callback_endpoint", "events.await_callback",
}
BLOCKING_PREFIXES = ("googleapis.", "experimental.executions.")

# Parameter order used to map positional arguments of call-step functions.
POSITIONAL_PARAMS = {
    "http.get": ["url"], "http.post": ["url"], "http.put": ["url"],
    "http.patch": ["url"], "http.delete": ["url"], "http.request": ["method", "url"],
    "sys.log": ["data", "severity"],
    "sys.sleep": ["seconds"],
    "sys.sleep_until": ["time"],
    "events.create_callback_endpoint": ["http_callback_method"],
    "events.await_callback": ["callback", "timeout"],
}

MODULES = {
    "base64", "events", "hash", "http", "json", "list", "map", "math", "retry", "sys",
    "text", "time", "uuid", "experimental", "googleapis",
}
GLOBAL_FUNCTIONS = {"default", "double", "int", "keys", "len", "string", "type", "bool"}

# Names Workflows treats specially inside expressions; never emit them as `a.name`.
WF_RESERVED = {"and", "or", "not", "in", "true", "false", "null"}
CONTEXTUAL_KEYWORDS = {"workflow", "fn", "step", "parallel", "branch", "retry", "except"}
# `next:` targets with a built-in meaning; a step with one of these names couldn't be jumped to.
RESERVED_STEP_NAMES = {"end": "ends the workflow", "break": "leaves a loop", "continue": "starts a loop's next iteration"}

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

MAX_ASSIGNMENTS = 50     # per assign step
MAX_CONDITIONS = 50      # per switch step
MAX_BRANCHES = 10
MIN_BRANCHES = 2
MAX_SOURCE_BYTES = 128_000   # Workflows' limit on a definition ("128KB" in the API reference)

PREC_OR, PREC_AND, PREC_CMP, PREC_ADD, PREC_MUL, PREC_UNARY, PREC_POSTFIX, PREC_ATOM = 1, 2, 4, 5, 6, 7, 8, 9
BIN_PREC = {
    "or": PREC_OR, "and": PREC_AND,
    "==": PREC_CMP, "!=": PREC_CMP, "<": PREC_CMP, "<=": PREC_CMP, ">": PREC_CMP, ">=": PREC_CMP, "in": PREC_CMP,
    "+": PREC_ADD, "-": PREC_ADD,
    "*": PREC_MUL, "/": PREC_MUL, "%": PREC_MUL, "//": PREC_MUL,
}

TERMINATORS = (Return, Raise, Goto, Break, Continue, FnReturn)


# ---------------------------------------------------------------------------
# Compilation state
# ---------------------------------------------------------------------------

@dataclass
class Step:
    name: str
    body: dict
    kind: str                 # assign, call, jump, switch, for, parallel, try, raise, return, steps
    labeled: bool = False     # the name was chosen by the user (`step name { }`)
    pinned: bool = False      # a jump target: never merge it into the previous step

    def yaml(self) -> dict:
        return {self.name: self.body}


@dataclass
class LoopCtx:
    kind: str                         # 'for', 'while', 'parallel_for', 'branch'
    head: Optional[str] = None        # while: step to jump to for the next iteration
    switch: Optional[str] = None      # while: the switch step holding the condition
    break_var: Optional[str] = None   # while: flag set by `break`


@dataclass(frozen=True)
class Scope:
    labels: frozenset
    barrier: Optional[str]            # e.g. 'for loop': jumps can't leave this scope


@dataclass(frozen=True)
class Ctx:
    loop: Optional[LoopCtx] = None
    scopes: Tuple[Scope, ...] = ()


def callee_name(func) -> Optional[str]:
    parts = []
    while isinstance(func, Member):
        parts.append(func.name)
        func = func.obj
    if isinstance(func, Name):
        parts.append(func.id)
        return ".".join(reversed(parts))
    return None


def root_name(target) -> str:
    while isinstance(target, (Member, Index)):
        target = target.obj
    return target.id


def accessor(name: str) -> str:
    if IDENT.fullmatch(name) and name not in WF_RESERVED:
        return "." + name
    return "[" + quote(name) + "]"


def quote(s: str) -> str:
    out = (s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
           .replace("\r", "\\r").replace("\t", "\\t"))
    return '"' + out + '"'


def literal_expr(v) -> str:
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
    return quote(v)


def number_literal(e):
    """Return the numeric value of a (possibly negated) number literal, else None."""
    if isinstance(e, Literal) and isinstance(e.value, (int, float)) and not isinstance(e.value, bool):
        return e.value
    if isinstance(e, Unary) and e.op == "-":
        v = number_literal(e.operand)
        return None if v is None else -v
    return None


def is_constant(e) -> bool:
    if isinstance(e, Literal):
        return True
    if number_literal(e) is not None:
        return True
    if isinstance(e, Template):
        return all(isinstance(p, str) for p in e.parts)
    if isinstance(e, ListLit):
        return all(is_constant(i) for i in e.items)
    if isinstance(e, MapLit):
        return all(not en.computed and is_constant(en.value) for en in e.entries)
    return False


def suggest(name: str, options) -> Optional[str]:
    close = difflib.get_close_matches(name, list(options), n=1)
    return f"did you mean '{close[0]}'?" if close else None


def child_blocks(stmt) -> List[list]:
    if isinstance(stmt, If):
        blocks = [b for _, b in stmt.branches]
        if stmt.else_body is not None:
            blocks.append(stmt.else_body)
        return blocks
    if isinstance(stmt, (While, For, StepBlock)):
        return [stmt.body]
    if isinstance(stmt, Parallel):
        return [b.body for b in stmt.branches] if stmt.branches else [stmt.loop.body]
    if isinstance(stmt, Try):
        return [stmt.body] + ([stmt.except_body] if stmt.except_body is not None else [])
    return []


def walk(stmts):
    for s in stmts:
        yield s
        for block in child_blocks(s):
            yield from walk(block)


def sub_exprs(e) -> list:
    """The expressions directly inside `e`. A call's function name is not an expression."""
    if isinstance(e, Template):
        return [p for p in e.parts if not isinstance(p, str)]
    if isinstance(e, Member):
        return [e.obj]
    if isinstance(e, Index):
        return [e.obj, e.index]
    if isinstance(e, Call):
        return [a.value for a in e.args]
    if isinstance(e, Unary):
        return [e.operand]
    if isinstance(e, Binary):
        return [e.left, e.right]
    if isinstance(e, ListLit):
        return list(e.items)
    if isinstance(e, MapLit):
        return [x for en in e.entries for x in ([en.key] if en.computed else []) + [en.value]]
    return []


def walk_expr(e):
    yield e
    for c in sub_exprs(e):
        yield from walk_expr(c)


def stmt_exprs(s) -> list:
    """The expressions of one statement, not counting the statements nested in it."""
    if isinstance(s, Assign):
        return [s.target, s.value]
    if isinstance(s, ExprStmt):
        return [s.expr]
    if isinstance(s, If):
        return [c for c, _ in s.branches]
    if isinstance(s, While):
        return [s.cond]
    if isinstance(s, For):
        return [s.iterable] + ([s.range_end] if s.range_end is not None else [])
    if isinstance(s, Parallel):
        return [a.value for a in s.options] + (stmt_exprs(s.loop) if s.loop else [])
    if isinstance(s, Try) and s.retry is not None:
        return [s.retry.expr] if s.retry.expr is not None else [a.value for a in s.retry.options]
    if isinstance(s, (Raise, Return, FnReturn)) and s.value is not None:
        return [s.value]
    return []


def all_exprs(stmts):
    """Every expression node in a block, nested statements included."""
    for s in walk(stmts):
        for e in stmt_exprs(s):
            yield from walk_expr(e)


def bound_names(params, body) -> List[str]:
    """Names a workflow or function binds (parameters, assigned variables, loop and error
    variables), in order of first appearance."""
    out = {p.name: None for p in params}
    for s in walk(body):
        if isinstance(s, Assign):
            out.setdefault(root_name(s.target))
        elif isinstance(s, (For, Parallel)):
            loop = s if isinstance(s, For) else s.loop
            if loop is not None:
                out.setdefault(loop.var)
                if loop.index:
                    out.setdefault(loop.index)
        elif isinstance(s, Try) and s.except_var:
            out.setdefault(s.except_var)
    return list(out)


def all_names(wf: Workflow) -> set:
    """Every variable name a workflow or function mentions."""
    names = set(bound_names(wf.params, wf.body))
    names.update(e.id for e in all_exprs(wf.body) if isinstance(e, Name))
    return names


def always_exits(stmts: list) -> bool:
    """True if running the block always ends with `return` or `raise`."""
    if not stmts:
        return False
    s = stmts[-1]
    if isinstance(s, (Return, Raise)):
        return True
    if isinstance(s, If):
        return (s.else_body is not None and all(always_exits(b) for _, b in s.branches)
                and always_exits(s.else_body))
    if isinstance(s, StepBlock):
        return always_exits(s.body)
    if isinstance(s, Try):
        return always_exits(s.body) and (s.except_body is None or always_exits(s.except_body))
    return False


def returns_in_loop(stmts: list, inside: bool = False) -> bool:
    """True if a `return` sits inside a `for` loop or a `parallel` step."""
    for s in stmts:
        if isinstance(s, Return) and inside:
            return True
        nested = inside or isinstance(s, (For, Parallel))
        if any(returns_in_loop(b, nested) for b in child_blocks(s)):
            return True
    return False


def is_trivial(e) -> bool:
    """A constant, a variable, or fields and indexes of them: cheap and always the same value."""
    if is_constant(e) or isinstance(e, Name):
        return True
    if isinstance(e, Member):
        return is_trivial(e.obj)
    if isinstance(e, Index):
        return is_trivial(e.obj) and is_trivial(e.index)
    return False


def count_uses(e, names, guarded: bool = False, out=None) -> Dict[str, List]:
    """For each name in `names`: [number of uses in `e`, whether one is on the right of and/or]."""
    out = {} if out is None else out
    if isinstance(e, Name) and e.id in names:
        entry = out.setdefault(e.id, [0, False])
        entry[0] += 1
        entry[1] = entry[1] or guarded
        return out
    if isinstance(e, Binary):
        count_uses(e.left, names, guarded, out)
        count_uses(e.right, names, guarded or e.op in ("and", "or"), out)
        return out
    for c in sub_exprs(e):
        count_uses(c, names, guarded, out)
    return out


def string_literal(e) -> Optional[str]:
    if isinstance(e, Literal) and isinstance(e.value, str):
        return e.value
    if isinstance(e, Template) and all(isinstance(p, str) for p in e.parts):
        return "".join(e.parts)
    return None


def fold_concat(e):
    """Join string literals that end up next to each other: ("a/" + "b"), (x + "a/") + "b"."""
    if not (isinstance(e, Binary) and e.op == "+"):
        return e
    right = string_literal(e.right)
    if right is None:
        return e
    left = string_literal(e.left)
    if left is not None:
        return Literal(left + right, e.left.pos)
    inner = fold_concat(e.left)
    if isinstance(inner, Binary) and inner.op == "+":
        mid = string_literal(inner.right)
        if mid is not None:
            return Binary("+", inner.left, Literal(mid + right, inner.right.pos), e.pos)
    return e


def in_range(pos: Pos, start: Pos, end: Optional[Pos]) -> bool:
    return end is not None and (start.line, start.col) <= (pos.line, pos.col) <= (end.line, end.col)


class Ref:
    """A jump target that is known only later: the step after a copied function body."""

    def __init__(self):
        self.target = None    # a Step, a Sym or another Ref

    def resolve(self) -> Sym:
        t = self.target
        while isinstance(t, Ref):
            t = t.target
        if isinstance(t, Step):
            return Sym(t.name)
        assert t is not None, "unresolved jump target"
        return t


def resolve_refs(data):
    if isinstance(data, dict):
        for k, v in data.items():
            data[k] = v.resolve() if isinstance(v, Ref) else resolve_refs(v)
    elif isinstance(data, list):
        for i, v in enumerate(data):
            data[i] = v.resolve() if isinstance(v, Ref) else resolve_refs(v)
    return data


class Rewriter:
    """Copies a function body for one call: renames its variables and steps, puts the
    arguments in place of parameters, and turns each `return` into a `FnReturn`."""

    def __init__(self, subst: dict, rename: Dict[str, str], labels: Dict[str, str],
                 target: Optional[str] = None, ref: Optional[Ref] = None):
        self.subst, self.rename, self.labels = subst, rename, labels
        self.target, self.ref = target, ref
        self.jumps = False

    def expr(self, e):
        if e is None:
            return None
        if isinstance(e, Name):
            if e.id in self.subst:
                return self.subst[e.id]
            return Name(self.rename[e.id], e.pos) if e.id in self.rename else e
        if isinstance(e, Template):
            parts: list = []
            for p in e.parts:
                p = p if isinstance(p, str) else self.expr(p)
                text = string_literal(p) if not isinstance(p, str) else p
                if text is not None and parts and isinstance(parts[-1], str):
                    parts[-1] += text        # an argument that is a string joins the text
                else:
                    parts.append(text if text is not None else p)
            return Template(parts, e.pos)
        if isinstance(e, Member):
            return Member(self.expr(e.obj), e.name, e.pos)
        if isinstance(e, Index):
            return Index(self.expr(e.obj), self.expr(e.index), e.pos)
        if isinstance(e, Call):
            return Call(e.func, self.args(e.args), e.pos)
        if isinstance(e, Unary):
            return Unary(e.op, self.expr(e.operand), e.pos)
        if isinstance(e, Binary):
            out = Binary(e.op, self.expr(e.left), self.expr(e.right), e.pos)
            # "/" + name, with name = "x" given by the caller, becomes "/x".
            if any(isinstance(c, Name) and c.id in self.subst for c in (e.left, e.right)):
                return fold_concat(out)
            return out
        if isinstance(e, ListLit):
            return ListLit([self.expr(i) for i in e.items], e.pos)
        if isinstance(e, MapLit):
            return MapLit([MapEntry(self.expr(en.key) if en.computed else en.key, en.computed,
                                    self.expr(en.value), en.pos) for en in e.entries], e.pos)
        return e

    def args(self, args):
        return [Arg(a.name, self.expr(a.value), a.pos) for a in args]

    def var(self, name):
        return self.rename.get(name, name) if name is not None else None

    def block(self, stmts, tail: bool) -> list:
        return [self.stmt(s, tail and i == len(stmts) - 1) for i, s in enumerate(stmts)]

    def stmt(self, s, tail: bool):
        if isinstance(s, Assign):
            return Assign(self.expr(s.target), s.op, self.expr(s.value), s.pos)
        if isinstance(s, ExprStmt):
            return ExprStmt(self.expr(s.expr), s.pos)
        if isinstance(s, If):
            return If([(self.expr(c), self.block(b, tail)) for c, b in s.branches],
                      self.block(s.else_body, tail) if s.else_body is not None else None, s.pos)
        if isinstance(s, While):
            return While(self.expr(s.cond), self.block(s.body, False), s.pos)
        if isinstance(s, For):
            return For(self.var(s.var), self.var(s.index), self.expr(s.iterable), self.expr(s.range_end),
                       self.block(s.body, False), s.pos)
        if isinstance(s, Parallel):
            branches = None
            if s.branches is not None:
                branches = [Branch(self.labels.get(b.name, b.name) if b.name else None, self.block(b.body, False), b.pos)
                            for b in s.branches]
            return Parallel(self.args(s.options), branches, self.stmt(s.loop, False) if s.loop else None, s.pos)
        if isinstance(s, Try):
            retry = None
            if s.retry is not None:
                retry = Retry(self.expr(s.retry.expr), self.args(s.retry.options) if s.retry.options is not None else None,
                              s.retry.pos)
            return Try(self.block(s.body, tail), retry, self.var(s.except_var),
                       self.block(s.except_body, tail) if s.except_body is not None else None, s.pos)
        if isinstance(s, Raise):
            return Raise(self.expr(s.value), s.pos)
        if isinstance(s, Return):
            if not tail:
                self.jumps = True
            return FnReturn(self.expr(s.value), self.target, None if tail else self.ref, s.pos)
        if isinstance(s, Goto):
            return Goto(self.labels.get(s.label, s.label), s.pos)
        if isinstance(s, StepBlock):
            return StepBlock(self.labels.get(s.name, s.name), self.block(s.body, tail), s.pos)
        return s   # break, continue


# ---------------------------------------------------------------------------
# Expression compilation
# ---------------------------------------------------------------------------

class ExprCompiler:
    """Compiles expressions for one statement.

    Anything that can't live inside a Workflows expression (calls to blocking
    functions and subworkflows, map literals) is hoisted into a temporary
    variable by steps collected in ``self.prelude``; the caller places those
    steps before the statement's own step.
    """

    def __init__(self, wc: "WorkflowCompiler", ctx: Ctx, hoist: bool = True):
        self.wc = wc
        self.ctx = ctx
        self.prelude: List[Step] = []
        self.hoist = hoist

    # -- value position: produces YAML data ---------------------------------
    def value(self, e):
        e = self.expand(e)
        if isinstance(e, Literal):
            v = e.value
            if isinstance(v, str) and v.startswith("${"):
                return "${" + quote(v) + "}"   # keep it a literal string
            return v
        n = number_literal(e)
        if n is not None:
            return n
        if isinstance(e, Template) and all(isinstance(p, str) for p in e.parts):
            return self.value(Literal("".join(e.parts), e.pos))
        if isinstance(e, ListLit):
            return Flow(self.value(i) for i in e.items)
        if isinstance(e, MapLit):
            return self.map_value(e)
        if isinstance(e, Call) and self.wc.is_step_call(e):
            return "${" + self.hoist_call(e, guarded=False) + "}"
        return "${" + self.expr(e) + "}"

    def map_value(self, e: MapLit) -> dict:
        out = {}
        for entry in e.entries:
            key = "${" + self.expr(entry.key) + "}" if entry.computed else entry.key
            if key in out:
                raise CirrusError(f"duplicate map key {key!r}", entry.pos)
            out[key] = self.value(entry.value)
        return out

    def condition(self, e):
        e = self.expand(e)
        if isinstance(e, Literal) and isinstance(e.value, bool):
            return e.value
        return "${" + self.expr(e) + "}"

    # -- expression position: produces Workflows expression text -----------
    def expr(self, e) -> str:
        return self._x(e, guarded=False)[0]

    def lvalue(self, e) -> str:
        if isinstance(e, Name):
            return e.id
        if isinstance(e, Member):
            return self.lvalue(e.obj) + accessor(e.name)
        if isinstance(e, Index):
            return self.lvalue(e.obj) + "[" + self.expr(e.index) + "]"
        raise CirrusError("can't assign to this expression", e.pos)

    def _x(self, e, guarded: bool) -> Tuple[str, int]:
        if isinstance(e, Literal):
            return literal_expr(e.value), PREC_ATOM
        if isinstance(e, Template):
            return self._x(self.template_expr(e), guarded)
        if isinstance(e, Name):
            self.wc.read_var(e.id, e.pos)
            return e.id, PREC_ATOM
        if isinstance(e, Member):
            s, p = self._x(e.obj, guarded)
            if p < PREC_POSTFIX:
                s = f"({s})"
            return s + accessor(e.name), PREC_POSTFIX
        if isinstance(e, Index):
            s, p = self._x(e.obj, guarded)
            if p < PREC_POSTFIX:
                s = f"({s})"
            return f"{s}[{self._x(e.index, guarded)[0]}]", PREC_POSTFIX
        if isinstance(e, Call):
            if self.wc.pc.is_pure_call(e):
                return self._x(self.wc.substitute(e, self), guarded)
            if self.wc.is_step_call(e):
                return self.hoist_call(e, guarded), PREC_ATOM
            name = callee_name(e.func)
            if name is None:
                raise CirrusError("only named functions can be called", e.pos)
            self.wc.check_function(name, e.pos)
            args = ", ".join(self._x(a.value, guarded)[0] for a in e.args)
            return f"{name}({args})", PREC_POSTFIX
        if isinstance(e, Unary):
            s, p = self._x(e.operand, guarded)
            if e.op == "not":
                return f"not({s})", PREC_POSTFIX
            if p < PREC_UNARY or s.startswith("-"):
                s = f"({s})"
            return "-" + s, PREC_UNARY
        if isinstance(e, Binary):
            if e.op == "not in":
                s, _ = self._x(Binary("in", e.left, e.right, e.pos), guarded)
                return f"not({s})", PREC_POSTFIX
            p = BIN_PREC[e.op]
            ls, lp = self._x(e.left, guarded)
            rs, rp = self._x(e.right, guarded or e.op in ("and", "or"))
            if lp < p or (lp == p and p == PREC_CMP):
                ls = f"({ls})"
            if rp <= p:
                rs = f"({rs})"
            return f"{ls} {e.op} {rs}", p
        if isinstance(e, ListLit):
            return "[" + ", ".join(self._x(i, guarded)[0] for i in e.items) + "]", PREC_ATOM
        if isinstance(e, MapLit):
            return self.hoist_value(e), PREC_ATOM
        raise CirrusError(f"unsupported expression ({type(e).__name__})", getattr(e, "pos", None))

    def template_expr(self, t: Template):
        parts = [p for p in t.parts if not (isinstance(p, str) and p == "")]
        if not parts:
            return Literal("", t.pos)
        nodes = [Literal(p, t.pos) if isinstance(p, str) else p for p in parts]
        acc = nodes[0]
        for n in nodes[1:]:
            acc = Binary("+", acc, n, t.pos)
        return acc

    # -- hoisting -------------------------------------------------------------
    def hoist_call(self, e: Call, guarded: bool) -> str:
        name = callee_name(e.func)
        if guarded:
            how = "runs steps" if name in self.wc.pc.inline_fns else "runs as its own step"
            raise CirrusError(
                f"'{name}(...)' {how}, so it can't be on the right side of 'and'/'or'",
                e.pos, hint="call it in a separate statement first, e.g. `ok = " + (name or "f") + "(...)`")
        if not self.hoist:
            raise CirrusError(f"'{name}(...)' runs as its own step and can't be called here", e.pos,
                              hint="assign its result to a variable first")
        tmp = self.wc.new_tmp()
        self.prelude.extend(self.wc.call_steps(e, self, result=tmp))
        self.wc.define(tmp)
        return tmp

    def expand(self, e):
        """Replace a call to a one-expression function by that expression."""
        while self.wc.pc.is_pure_call(e):
            e = self.wc.substitute(e, self)
        return e

    def bind_tmp(self, e, what: str) -> Name:
        """Evaluate `e` once, into a new variable, before the statement."""
        if not self.hoist:
            raise CirrusError(f"the argument of '{what}(...)' can't be evaluated here", e.pos,
                              hint="assign it to a variable first")
        tmp = self.wc.new_tmp()
        val = self.value(e)
        self.prelude.append(Step(self.wc.new_name("assign", e.pos), {"assign": [{tmp: val}]}, "assign"))
        self.wc.define(tmp)
        return Name(tmp, e.pos)

    def hoist_value(self, e) -> str:
        if not self.hoist:
            raise CirrusError("a map literal can't be used inside an expression here", e.pos,
                              hint="assign the map to a variable first")
        tmp = self.wc.new_tmp()
        val = self.value(e)
        self.prelude.append(Step(self.wc.new_name("assign", e.pos), {"assign": [{tmp: val}]}, "assign"))
        self.wc.define(tmp)
        return tmp


# ---------------------------------------------------------------------------
# Workflow compilation
# ---------------------------------------------------------------------------

class WorkflowCompiler:
    def __init__(self, pc: "Compiler", wf: Workflow, sigs: Dict[str, Workflow]):
        self.pc = pc
        self.wf = wf
        self.sigs = sigs
        self.names: set = set()
        self.tmp_n = 0
        self.defined = {p.name for p in wf.params}
        self.lost: Dict[str, Tuple[str, Pos]] = {}
        self.warned: set = set()
        self.bound = self._collect_bound()
        self.all_labels = self._collect_labels()
        self.noun = "function" if wf.kind == "fn" else "workflow"
        self.own_range = (wf.pos, wf.end) if wf.kind == "fn" else None
        # Copied function bodies get variable names that can't clash with these.
        self.caller_names = all_names(wf)
        self.tmps: set = set()
        self.inst_stack: List[set] = []    # variables of the function copies being compiled
        self.zone = 0                      # the parallel step being compiled, 0 outside any
        self.zones = 0
        self.zone_of: Dict[str, int] = {}  # copied-function variable -> the zone it is used in
        self.shared_names: set = set()     # shared variables of the enclosing parallel steps

    # -- setup ----------------------------------------------------------------
    def _collect_bound(self) -> set:
        bound = {p.name for p in self.wf.params}
        for s in walk(self.wf.body):
            if isinstance(s, Assign):
                bound.add(root_name(s.target))
            elif isinstance(s, For):
                bound.add(s.var)
                if s.index:
                    bound.add(s.index)
            elif isinstance(s, Parallel) and s.loop:
                bound.add(s.loop.var)
                if s.loop.index:
                    bound.add(s.loop.index)
            elif isinstance(s, Try) and s.except_var:
                bound.add(s.except_var)
        return bound

    def _collect_labels(self) -> set:
        labels: Dict[str, Pos] = {}

        def add(name, pos):
            if name in RESERVED_STEP_NAMES:
                raise CirrusError(f"'{name}' can't be used as a step name", pos,
                                  hint=f"in Workflows `next: {name}` {RESERVED_STEP_NAMES[name]}; choose another name")
            if name in labels:
                raise CirrusError(f"step name '{name}' is used more than once in workflow '{self.wf.name}'",
                                  pos, hint=f"it was first used on line {labels[name].line}")
            labels[name] = pos

        for s in walk(self.wf.body):
            if isinstance(s, StepBlock):
                add(s.name, s.pos)
            elif isinstance(s, Parallel) and s.branches:
                for b in s.branches:
                    if b.name:
                        add(b.name, b.pos)
        self.names.update(labels)
        return set(labels)

    # -- helpers --------------------------------------------------------------
    def warn(self, message: str, pos: Optional[Pos] = None, hint: Optional[str] = None) -> bool:
        if pos is not None and not (self.own_range and in_range(pos, *self.own_range)):
            # A function's own problems are reported once, when the function itself is
            # checked, not again for every place it is copied to.
            if any(in_range(pos, start, end) for start, end in self.pc.fn_ranges):
                return False
        self.pc.warnings.append(Warning_(message, pos, hint))
        return True

    def new_name(self, base: str, pos: Pos) -> str:
        base = re.sub(r"[^A-Za-z0-9_]", "_", base)
        cand = f"{base}_{pos.line}"
        n = 2
        while cand in self.names:
            cand = f"{base}_{pos.line}_{n}"
            n += 1
        self.names.add(cand)
        return cand

    def new_tmp(self, prefix: str = "tmp") -> str:
        while True:
            self.tmp_n += 1
            name = f"_{prefix}{self.tmp_n}"
            if name not in self.bound and name not in self.caller_names:
                self.tmps.add(name)
                return name

    def noop(self, pos: Pos) -> Step:
        return Step(self.new_name("noop", pos), {"assign": [{"_noop": None}]}, "assign")

    def define(self, name: str) -> None:
        self.defined.add(name)
        self.lost.pop(name, None)

    def scope_exit(self, saved: set, where: str, pos: Pos) -> None:
        for name in self.defined - saved:
            if not name.startswith("_"):
                self.lost[name] = (where, pos)
        self.defined = saved

    def read_var(self, name: str, pos: Pos) -> None:
        if name in self.defined or name in self.warned:
            return
        if name in self.lost:
            where, lpos = self.lost[name]
            if self.warn(f"'{name}' was created inside the {where} on line {lpos.line} and doesn't exist after it",
                         pos, hint=f"assign '{name}' before the {where} so the value survives it"):
                self.warned.add(name)
            return
        if name in self.bound or name in MODULES or name in self.sigs or name in self.pc.fns:
            return
        if self.warn(f"'{name}' is never assigned in {self.noun} '{self.wf.name}'", pos,
                     hint=suggest(name, self.bound | self.defined)):
            self.warned.add(name)

    def check_function(self, name: str, pos: Pos) -> None:
        if "." in name:
            root = name.split(".")[0]
            if root not in MODULES and root not in self.defined and root not in self.bound:
                self.warn(f"unknown function '{name}'", pos)
            return
        if name not in GLOBAL_FUNCTIONS and name not in self.sigs and name not in self.pc.fns:
            self.warn(f"unknown function '{name}'", pos,
                      hint=suggest(name, GLOBAL_FUNCTIONS | set(self.sigs) | set(self.pc.fns))
                      or "define it with `fn " + name + "(...) { }`")

    def is_step_call(self, e) -> bool:
        if not isinstance(e, Call):
            return False
        name = callee_name(e.func)
        if name is None:
            return False
        if name in self.pc.inline_fns:
            return not self.pc.is_pure(name)
        if name in self.sigs or name in BLOCKING or name.startswith(BLOCKING_PREFIXES):
            return True
        return any(a.name is not None for a in e.args)

    def match_args(self, name: str, e: Call, decl: Optional[Workflow], defaults: bool = False) -> list:
        """[(parameter, value, position)] for a call, in the order the call gives them;
        with `defaults`, missing parameters that have a default follow."""
        pnames = [p.name for p in decl.params] if decl else POSITIONAL_PARAMS.get(name)
        out = []
        i = 0
        for a in e.args:
            if a.name is None:
                if pnames is None:
                    raise CirrusError(f"'{name}' needs named arguments", a.pos,
                                      hint=f"write {name}(argument_name: value, ...)")
                if i >= len(pnames):
                    raise CirrusError(f"too many arguments for '{name}' (it takes {len(pnames)})", a.pos)
                key = pnames[i]
                i += 1
            else:
                key = a.name
                if decl and key not in pnames:
                    noun = "function" if decl.kind == "fn" else "workflow"
                    raise CirrusError(f"{noun} '{name}' has no parameter '{key}'", a.pos,
                                      hint=suggest(key, pnames))
            if any(key == k for k, _, _ in out):
                raise CirrusError(f"argument '{key}' is given more than once", a.pos)
            out.append((key, a.value, a.pos))
        if decl:
            given = {k for k, _, _ in out}
            missing = [p.name for p in decl.params if p.default is None and p.name not in given]
            if missing:
                raise CirrusError(f"missing argument{'s' if len(missing) > 1 else ''} for '{name}': {', '.join(missing)}", e.pos)
            if defaults:
                out += [(p.name, p.default, e.pos) for p in decl.params if p.default is not None and p.name not in given]
        return out

    def call_steps(self, e: Call, ec: ExprCompiler, result: Optional[str] = None) -> List[Step]:
        """The steps of a step call: a copy of a function's body, or one `call` step."""
        fn = self.pc.inline_fns.get(callee_name(e.func))
        if fn is not None:
            return self.instantiate(fn, e, result)
        return [self.call_step(e, ec, result)]

    def call_step(self, e: Call, ec: ExprCompiler, result: Optional[str] = None) -> Step:
        name = callee_name(e.func)
        if name is None:
            raise CirrusError("only named functions can be called", e.pos)
        args = {key: ec.value(value) for key, value, _ in self.match_args(name, e, self.sigs.get(name))}
        body = {"call": Sym(name)}
        if args:
            body["args"] = args
        if result:
            body["result"] = Sym(result)
        return Step(self.new_name(self.call_base(name), e.pos), body, "call")

    def call_base(self, name: str) -> str:
        if name in self.sigs:
            return "call_" + name
        parts = name.split(".")
        if parts[0] == "googleapis":
            return "_".join(parts[-2:])
        if parts[0] in ("sys", "events") and len(parts) == 2:
            return parts[1]
        return "_".join(parts)

    # -- blocks ---------------------------------------------------------------
    # -- functions --------------------------------------------------------------
    def substitute(self, e: Call, ec: ExprCompiler):
        """The expression of a one-expression function, with the call's arguments in it."""
        fn = self.pc.inline_fns[callee_name(e.func)]
        bound = self.match_args(fn.name, e, fn, defaults=True)
        body = fn.body[0].value if fn.body[0].value is not None else Literal(None, e.pos)
        uses = count_uses(body, {p for p, _, _ in bound})
        # Arguments that run steps keep their order: all but the last are evaluated first.
        effects = [i for i, (_, v, _) in enumerate(bound) if self.pc.has_steps(v)]
        subst = {}
        for i, (p, v, _) in enumerate(bound):
            n, guarded = uses.get(p, (0, False))
            if i in effects:
                subst[p] = v if (i == effects[-1] and n == 1 and not guarded) else ec.bind_tmp(v, fn.name)
            elif n == 1 or (n > 1 and is_trivial(v)):
                subst[p] = v
            elif n > 1:
                subst[p] = ec.bind_tmp(v, fn.name)   # evaluate once, e.g. uuid.generate()
        return Rewriter(subst, {}, {}).expr(body)

    def instantiate(self, fn: Workflow, e: Call, result: Optional[str]) -> List[Step]:
        """Copy a function's body to the place it is called. `result` receives its return value."""
        self.pc.instances[fn.name] = self.pc.instances.get(fn.name, 0) + 1
        bound = self.match_args(fn.name, e, fn, defaults=True)
        locals_ = bound_names([], fn.body)
        taken = set().union(*self.inst_stack)
        mine: set = set()

        def fresh(name: str) -> str:
            cand, n = name, 1
            while (cand in self.caller_names or cand in taken or cand in mine or cand in self.tmps
                   or self.zone_of.get(cand, self.zone) != self.zone):
                n += 1
                cand = f"{name}_{n}"
            self.zone_of.setdefault(cand, self.zone)
            mine.add(cand)
            return cand

        def stable(v) -> bool:
            """Can't fail, has no effect, and keeps its value while the copy runs."""
            if is_constant(v):
                return True
            if isinstance(v, Name):
                return v.id not in self.shared_names   # another branch could change a shared one
            if isinstance(v, ListLit):
                return all(stable(i) for i in v.items)
            if isinstance(v, MapLit):
                return all(not en.computed and stable(en.value) for en in v.entries)
            return False

        uses: Dict[str, List] = {}
        for s in walk(fn.body):
            for x in stmt_exprs(s):
                count_uses(x, {p for p, _, _ in bound}, out=uses)
        subst, rename, prologue = {}, {}, []
        for p, v, pos in bound:
            # A stable argument can stand in for its parameter (a list or map only where it is
            # used once, to keep the output small). Anything else is evaluated once, before
            # the body, as a call to a workflow would.
            n = uses.get(p, [0])[0]
            if p not in locals_ and stable(v) and (n <= 1 or is_constant(v) or isinstance(v, Name)):
                subst[p] = v
            else:
                rename[p] = fresh(p)
                prologue.append(Assign(Name(rename[p], pos), "=", v, pos))
        for name in locals_:
            if name not in rename:
                rename[name] = fresh(name)
        labels = {}
        for s in walk(fn.body):
            names = [s.name] if isinstance(s, StepBlock) else [
                b.name for b in (s.branches or []) if b.name] if isinstance(s, Parallel) else []
            for name in names:
                cand, n = name, 1
                while cand in self.names:
                    n += 1
                    cand = f"{name}_{n}"
                self.names.add(cand)
                labels[name] = cand
        self.bound |= mine

        ref = Ref()
        rw = Rewriter(subst, rename, labels, result, ref)
        body = list(fn.body)
        if result is not None and not always_exits(body):
            body.append(Return(None, fn.end or e.pos))   # falling off the end returns null
        stmts = prologue + rw.block(body, tail=True)
        saved_labels = self.all_labels
        self.all_labels = set(labels.values())
        self.inst_stack.append(mine)
        try:
            steps = self.compile_block(stmts, Ctx(), keep=True)
        finally:
            self.inst_stack.pop()
            self.all_labels = saved_labels
        if rw.jumps:
            steps.append(Step("", {"ref": ref}, "landing"))
        return steps

    def c_FnReturn(self, s: FnReturn, ctx: Ctx) -> List[Step]:
        if s.target is not None:
            value = s.value if s.value is not None else Literal(None, s.pos)
            steps = self.c_Assign(Assign(Name(s.target, s.pos), "=", value, s.pos), ctx)
        elif s.value is not None and self.is_step_call(s.value):
            steps = self.c_ExprStmt(ExprStmt(s.value, s.pos), ctx)
        else:
            ec = ExprCompiler(self, ctx)
            if s.value is not None:
                ec.value(s.value)   # only its steps matter: the caller ignores the result
            steps = ec.prelude
        if s.jump is not None:
            steps.append(Step(self.new_name("return", s.pos), {"next": s.jump}, "jump"))
        return steps

    def compile(self) -> dict:
        steps = self.compile_block(self.wf.body, Ctx(), exit=Sym("end"))
        if not steps:
            steps = [Step(self.new_name("return", self.wf.pos), {"return": None}, "return")]
        out = {}
        if self.wf.params:
            if any(p.default is not None for p in self.wf.params):
                out["params"] = [Sym(p.name) if p.default is None else {p.name: self.const_value(p.default)}
                                 for p in self.wf.params]
            else:
                out["params"] = Flow(Sym(p.name) for p in self.wf.params)
        out["steps"] = [s.yaml() for s in steps]
        return resolve_refs(out)

    def const_value(self, e):
        if not is_constant(e):
            raise CirrusError("parameter defaults must be constants (numbers, strings, booleans, null, lists, maps)", e.pos)
        return ExprCompiler(self, Ctx(), hoist=False).value(e)

    def compile_block(self, stmts: list, ctx: Ctx, barrier: Optional[str] = None,
                      exit=None, keep: bool = False) -> List[Step]:
        """Compile a block. `exit` is where control goes after it (a jump target), if known;
        `keep` leaves a trailing landing marker for the enclosing block to resolve."""
        labels = frozenset(s.name for s in stmts if isinstance(s, StepBlock))
        ctx = replace(ctx, scopes=ctx.scopes + (Scope(labels, barrier),))
        out: List[Step] = []
        dead = warned = False
        for st in stmts:
            if isinstance(st, StepBlock):
                dead = False
            elif dead and not warned:
                self.warn("unreachable code", st.pos)
                warned = True
            for step in getattr(self, "c_" + type(st).__name__)(st, ctx):
                self.append(out, step)
            if isinstance(st, TERMINATORS):
                dead = True
        return out if keep else self.finish(out, exit, stmts[-1].pos if stmts else None)

    def seal(self, steps: List[Step], pos: Pos) -> List[Step]:
        out: List[Step] = []
        for st in steps:
            self.append(out, st)
        return self.finish(out, None, pos)

    def finish(self, out: List[Step], exit, pos: Optional[Pos]) -> List[Step]:
        """Resolve landing markers at the end of a block: nothing follows inside it."""
        refs = []
        while out and out[-1].kind == "landing":
            refs.append(out.pop().body["ref"])
        if refs:
            if exit is None:
                exit = self.noop(pos)
                exit.pinned = True
                out.append(exit)
            for r in refs:
                r.target = exit
        return out

    def append(self, out: List[Step], st: Step) -> None:
        if st.kind == "landing":
            out.append(st)
            return
        if out and out[-1].kind == "landing":
            # `st` is where an earlier function copy's `return`s continue.
            while out and out[-1].kind == "landing":
                ref = out.pop().body["ref"]
                if st.kind == "jump" and not st.labeled:
                    ref.target = st.body["next"]
                else:
                    ref.target = st
                    st.pinned = True
        if out and not st.pinned:
            prev = out[-1]
            # `goto` right after an assign/call becomes that step's `next`.
            if st.kind == "jump" and not st.labeled and prev.kind in ("assign", "call") and "next" not in prev.body:
                prev.body["next"] = st.body["next"]
                return
            # Consecutive assignments share one assign step.
            if (st.kind == "assign" and not st.labeled and prev.kind == "assign" and not prev.labeled
                    and "next" not in prev.body
                    and len(prev.body["assign"]) + len(st.body["assign"]) <= MAX_ASSIGNMENTS):
                prev.body["assign"].extend(st.body["assign"])
                if "next" in st.body:
                    prev.body["next"] = st.body["next"]
                return
        out.append(st)

    def steps_yaml(self, steps: List[Step], pos: Pos) -> list:
        return [s.yaml() for s in (steps or [self.noop(pos)])]

    # -- statements -----------------------------------------------------------
    def c_Assign(self, s: Assign, ctx: Ctx) -> List[Step]:
        ec = ExprCompiler(self, ctx)
        value = s.value
        if s.op != "=":
            value = Binary(s.op[0], s.target, s.value, s.pos)
        if s.op == "=" and isinstance(s.target, Name) and self.is_step_call(value):
            steps = self.call_steps(value, ec, result=s.target.id)
            self.define(s.target.id)
            return ec.prelude + steps
        path = ec.lvalue(s.target)
        val = ec.value(value)
        if isinstance(s.target, Name):
            self.define(s.target.id)
        else:
            self.read_var(root_name(s.target), s.pos)
        return ec.prelude + [Step(self.new_name("assign", s.pos), {"assign": [{path: val}]}, "assign")]

    def c_ExprStmt(self, s: ExprStmt, ctx: Ctx) -> List[Step]:
        e = s.expr
        if callee_name(e.func) is None:
            raise CirrusError("only named functions can be called", s.pos)
        if not self.is_step_call(e):
            name = callee_name(e.func) or "this function"
            raise CirrusError(f"the result of '{name}(...)' is not used", s.pos,
                              hint="assign it to a variable: `result = ...`")
        ec = ExprCompiler(self, ctx)
        steps = self.call_steps(e, ec)
        return ec.prelude + steps

    def c_Return(self, s: Return, ctx: Ctx) -> List[Step]:
        if s.value is None:
            return [Step(self.new_name("end", s.pos), {"next": Sym("end")}, "jump")]
        ec = ExprCompiler(self, ctx)
        v = ec.value(s.value)
        return ec.prelude + [Step(self.new_name("return", s.pos), {"return": v}, "return")]

    def c_Raise(self, s: Raise, ctx: Ctx) -> List[Step]:
        ec = ExprCompiler(self, ctx)
        v = ec.value(s.value)
        return ec.prelude + [Step(self.new_name("raise", s.pos), {"raise": v}, "raise")]

    def c_Goto(self, s: Goto, ctx: Ctx) -> List[Step]:
        self.resolve_label(s.label, ctx, s.pos)
        return [Step(self.new_name("goto", s.pos), {"next": Sym(s.label)}, "jump")]

    def resolve_label(self, label: str, ctx: Ctx, pos: Pos) -> None:
        for scope in reversed(ctx.scopes):
            if label in scope.labels:
                return
            if scope.barrier:
                if label in self.all_labels:
                    raise CirrusError(f"can't jump to '{label}' from inside a {scope.barrier}", pos,
                                      hint="jumps can't leave a for loop or a parallel branch; use break or continue")
                break
        if label in self.all_labels:
            raise CirrusError(f"can't jump to '{label}': it is nested inside another block", pos,
                              hint="you can jump to steps in the same block or an enclosing block")
        raise CirrusError(f"unknown step '{label}'", pos, hint=suggest(label, self.all_labels))

    def c_Break(self, s: Break, ctx: Ctx) -> List[Step]:
        loop = self._loop(ctx, "break", s.pos)
        if loop.kind == "parallel_for":
            raise CirrusError("'break' isn't supported in a parallel for loop", s.pos)
        if loop.kind == "for":
            return [Step(self.new_name("break", s.pos), {"next": Sym("break")}, "jump")]
        if loop.break_var is None:
            loop.break_var = self.new_tmp("break")
        return [Step(self.new_name("break", s.pos), {"assign": [{loop.break_var: True}]}, "assign"),
                Step(self.new_name("break", s.pos), {"next": Sym(loop.switch)}, "jump")]

    def c_Continue(self, s: Continue, ctx: Ctx) -> List[Step]:
        loop = self._loop(ctx, "continue", s.pos)
        target = loop.head if loop.kind == "while" else "continue"
        return [Step(self.new_name("continue", s.pos), {"next": Sym(target)}, "jump")]

    def _loop(self, ctx: Ctx, what: str, pos: Pos) -> LoopCtx:
        if ctx.loop is None:
            raise CirrusError(f"'{what}' outside of a loop", pos)
        if ctx.loop.kind == "branch":
            raise CirrusError(f"'{what}' can't leave a parallel branch", pos)
        return ctx.loop

    def c_StepBlock(self, s: StepBlock, ctx: Ctx) -> List[Step]:
        inner = self.compile_block(s.body, ctx)
        if len(inner) == 1 and not inner[0].labeled:
            st = inner[0]
            st.name, st.labeled, st.pinned = s.name, True, True
            return [st]
        if not inner:
            st = self.noop(s.pos)
            st.name, st.labeled, st.pinned = s.name, True, True
            return [st]
        return [Step(s.name, {"steps": [i.yaml() for i in inner]}, "steps", labeled=True, pinned=True)]

    # -- if / while ---------------------------------------------------------
    def c_If(self, s: If, ctx: Ctx) -> List[Step]:
        return self.if_chain(s.pos, s.branches, s.else_body, ctx)

    def if_chain(self, pos: Pos, branches, else_body, ctx: Ctx, first=None) -> List[Step]:
        name = self.new_name("if", pos)
        entries = []
        prelude: List[Step] = []
        for i, (cond, body) in enumerate(branches):
            if i == 0 and first is not None:
                cval, cpre = first
            else:
                ec = ExprCompiler(self, ctx)
                cval, cpre = ec.condition(cond), ec.prelude
            if i == 0:
                prelude = cpre
            elif cpre or len(entries) >= MAX_CONDITIONS - 1:
                # This condition needs setup steps (or the switch is full): it must not be
                # evaluated before the earlier conditions, so nest the rest of the chain.
                nested = self.seal(cpre + self.if_chain(cond.pos, branches[i:], else_body, ctx, first=(cval, [])),
                                   cond.pos)
                entries.append(self.make_entry(True, nested, cond.pos))
                return prelude + [self.switch_step(name, entries)]
            entries.append(self.make_entry(cval, self.compile_block(body, ctx), cond.pos))
        if else_body is not None:
            entries.append(self.make_entry(True, self.compile_block(else_body, ctx), pos))
        return prelude + [self.switch_step(name, entries)]

    @staticmethod
    def switch_step(name: str, entries: list) -> Step:
        last = entries[-1]
        # `if a { goto x } else { goto y }` -> idiomatic switch with a fallthrough `next`.
        # Only done when no condition has a steps body, so the meaning is unambiguous.
        if (len(entries) > 1 and last["condition"] is True and set(last) == {"condition", "next"}
                and all("steps" not in e for e in entries[:-1])):
            return Step(name, {"switch": entries[:-1], "next": last["next"]}, "switch")
        return Step(name, {"switch": entries}, "switch")

    def make_entry(self, cval, steps: List[Step], pos: Pos) -> dict:
        entry = {"condition": cval}
        if len(steps) == 1 and not steps[0].labeled:
            st = steps[0]
            if st.kind in ("jump", "return", "raise"):
                entry.update(st.body)
                return entry
        entry["steps"] = self.steps_yaml(steps, pos)
        return entry

    def c_While(self, s: While, ctx: Ctx) -> List[Step]:
        switch_name = self.new_name("while", s.pos)
        ec = ExprCompiler(self, ctx)
        is_true = isinstance(s.cond, Literal) and s.cond.value is True
        cond = None if is_true else ec.expr(s.cond)
        prelude = ec.prelude
        if prelude:
            prelude[0].pinned = True
        head = prelude[0].name if prelude else switch_name
        loop = LoopCtx("while", head=head, switch=switch_name)
        body = self.compile_block(s.body, replace(ctx, loop=loop), exit=Sym(head))
        if not (s.body and isinstance(s.body[-1], TERMINATORS)):
            self.append(body, Step(self.new_name("loop", s.pos), {"next": Sym(head)}, "jump"))
        parts = []
        if loop.break_var:
            parts.append(f"not({loop.break_var})")
        if cond is not None:
            parts.append(f"({cond})" if parts else cond)
        cval = "${" + " and ".join(parts) + "}" if parts else True
        out: List[Step] = []
        if loop.break_var:
            out.append(Step(self.new_name("assign", s.pos), {"assign": [{loop.break_var: False}]}, "assign"))
        out += prelude
        out.append(Step(switch_name, {"switch": [self.make_entry(cval, body, s.pos)]}, "switch", pinned=True))
        return out

    # -- for / parallel ---------------------------------------------------------
    def c_For(self, s: For, ctx: Ctx, parallel: bool = False):
        if s.index is not None and s.index == s.var:
            raise CirrusError("the index and value variables must have different names", s.pos)
        ec = ExprCompiler(self, ctx)
        spec = {"value": Sym(s.var)}
        if s.index:
            spec["index"] = Sym(s.index)
        if s.range_end is not None:
            a, b = number_literal(s.iterable), number_literal(s.range_end)
            if a is not None and b is not None:
                spec["range"] = Flow([a, b])
            else:
                spec["range"] = "${[" + ec.expr(s.iterable) + ", " + ec.expr(s.range_end) + "]}"
        elif isinstance(s.iterable, ListLit) and is_constant(s.iterable):
            spec["in"] = ec.value(s.iterable)
        else:
            spec["in"] = "${" + ec.expr(s.iterable) + "}"
        saved = set(self.defined)
        self.define(s.var)
        if s.index:
            self.define(s.index)
        loop = LoopCtx("parallel_for" if parallel else "for")
        barrier = "parallel for loop" if parallel else "for loop"
        body = self.compile_block(s.body, replace(ctx, loop=loop), barrier=barrier, exit=Sym("continue"))
        spec["steps"] = self.steps_yaml(body, s.pos)
        self.scope_exit(saved, barrier, s.pos)
        if parallel:
            return ec.prelude, spec
        return ec.prelude + [Step(self.new_name("for", s.pos), {"for": spec}, "for")]

    def c_Parallel(self, s: Parallel, ctx: Ctx) -> List[Step]:
        ec = ExprCompiler(self, ctx)
        opts = {}
        explicit_shared: List[str] = []
        for a in s.options:
            if a.name is None:
                raise CirrusError("parallel options must be named, e.g. parallel(concurrency_limit: 5)", a.pos)
            if a.name in opts or (a.name == "shared" and explicit_shared):
                raise CirrusError(f"option '{a.name}' is given more than once", a.pos)
            if a.name == "shared":
                if not (isinstance(a.value, ListLit) and all(isinstance(i, Name) for i in a.value.items)):
                    raise CirrusError("'shared' must be a list of variable names, e.g. shared: [total, results]", a.pos)
                explicit_shared = [i.id for i in a.value.items]
            elif a.name == "concurrency_limit":
                opts["concurrency_limit"] = ec.value(a.value)
            elif a.name == "exception_policy":
                if not (isinstance(a.value, Literal) and a.value.value == "continueAll"):
                    raise CirrusError("exception_policy must be \"continueAll\"", a.pos)
                opts["exception_policy"] = Sym("continueAll")
            else:
                raise CirrusError(f"unknown parallel option '{a.name}'", a.pos,
                                  hint="options are: shared, concurrency_limit, exception_policy")

        saved = set(self.defined)
        bodies = [b.body for b in s.branches] if s.branches else [s.loop.body]
        loop_vars = {s.loop.var, s.loop.index} if s.loop else set()
        shared: List[str] = []
        for st in (x for body in bodies for x in walk(body)):
            if isinstance(st, Assign):
                name = root_name(st.target)
                if name in saved and name not in loop_vars and name not in shared:
                    shared.append(name)
        for name in explicit_shared:
            if name not in saved:
                self.warn(f"shared variable '{name}' should be assigned before the parallel step", s.pos)
            if name not in shared:
                shared.append(name)

        spec = {}
        if "exception_policy" in opts:
            spec["exception_policy"] = opts["exception_policy"]
        if "concurrency_limit" in opts:
            spec["concurrency_limit"] = opts["concurrency_limit"]
        if shared:
            spec["shared"] = Flow(Sym(n) for n in shared)

        # Function copies inside get variable names of their own (see instantiate).
        saved_zone, saved_shared = self.zone, self.shared_names
        self.zones += 1
        self.zone, self.shared_names = self.zones, saved_shared | set(shared)
        try:
            return ec.prelude + self.parallel_body(s, ctx, spec, saved)
        finally:
            self.zone, self.shared_names = saved_zone, saved_shared

    def parallel_body(self, s: Parallel, ctx: Ctx, spec: dict, saved: set) -> List[Step]:
        if s.loop:
            pre, fspec = self.c_For(s.loop, ctx, parallel=True)
            spec["for"] = fspec
            return pre + [Step(self.new_name("parallel_for", s.pos), {"parallel": spec}, "parallel")]

        n = len(s.branches)
        if not MIN_BRANCHES <= n <= MAX_BRANCHES:
            raise CirrusError(f"a parallel step needs {MIN_BRANCHES} to {MAX_BRANCHES} branches (found {n})", s.pos,
                              hint="to run one block many times concurrently, use `parallel for`")
        branches = []
        for br in s.branches:
            self.defined = set(saved)
            bname = br.name or self.new_name("branch", br.pos)
            body = self.compile_block(br.body, replace(ctx, loop=LoopCtx("branch")), barrier="parallel branch")
            branches.append({bname: {"steps": self.steps_yaml(body, br.pos)}})
            self.scope_exit(set(saved), "parallel branch", br.pos)
        self.defined = saved
        spec["branches"] = branches
        return [Step(self.new_name("parallel", s.pos), {"parallel": spec}, "parallel")]

    # -- try ------------------------------------------------------------------
    def c_Try(self, s: Try, ctx: Ctx) -> List[Step]:
        name = self.new_name("try", s.pos)
        body = self.compile_block(s.body, ctx)
        spec = {}
        if len(body) == 1 and body[0].kind == "call" and not body[0].labeled and "next" not in body[0].body:
            spec["try"] = body[0].body
        else:
            spec["try"] = {"steps": self.steps_yaml(body, s.pos)}
        if s.retry is not None:
            spec["retry"] = self.retry_spec(s.retry, ctx)
        if s.except_body is not None:
            exc = {}
            if s.except_var:
                exc["as"] = Sym(s.except_var)
                self.define(s.except_var)
            exc["steps"] = self.steps_yaml(self.compile_block(s.except_body, ctx), s.pos)
            spec["except"] = exc
        return [Step(name, spec, "try")]

    def retry_spec(self, r, ctx: Ctx):
        ec = ExprCompiler(self, ctx, hoist=False)
        if r.expr is not None:
            return "${" + ec.expr(r.expr) + "}"
        spec = {}
        for a in r.options:
            if a.name is None:
                raise CirrusError("retry options must be named, e.g. retry(predicate: ..., max_retries: 5)", a.pos)
            if a.name in spec:
                raise CirrusError(f"retry option '{a.name}' is given more than once", a.pos)
            if a.name == "predicate":
                spec["predicate"] = "${" + ec.expr(a.value) + "}"
            elif a.name == "max_retries":
                spec["max_retries"] = ec.value(a.value)
            elif a.name == "backoff":
                if isinstance(a.value, MapLit):
                    for entry in a.value.entries:
                        if entry.computed or entry.key not in ("initial_delay", "max_delay", "multiplier"):
                            raise CirrusError(f"unknown backoff option {entry.key!r}", entry.pos,
                                              hint="backoff options are: initial_delay, max_delay, multiplier")
                spec["backoff"] = ec.value(a.value)
            else:
                raise CirrusError(f"unknown retry option '{a.name}'", a.pos,
                                  hint="retry options are: predicate, max_retries, backoff")
        if "predicate" not in spec:
            raise CirrusError("a custom retry policy needs a 'predicate'", r.pos,
                              hint="e.g. retry(predicate: http.default_retry_predicate, max_retries: 5)")
        return spec


# ---------------------------------------------------------------------------
# Program compilation
# ---------------------------------------------------------------------------

class Compiler:
    def __init__(self, program: Program):
        self.program = program
        self.warnings: List[Warning_] = []
        self.fns: Dict[str, Workflow] = {}          # every `fn`
        self.inline_fns: Dict[str, Workflow] = {}   # the functions copied into their callers
        self.sigs: Dict[str, Workflow] = {}         # everything emitted as a (sub)workflow
        self.fn_ranges: List[Tuple[Pos, Optional[Pos]]] = []
        self.subworkflow_reasons: Dict[str, str] = {}
        self.instances: Dict[str, int] = {}
        self._pure: Dict[str, bool] = {}

    # -- functions --------------------------------------------------------------
    def is_pure(self, name: str) -> bool:
        """A copied function whose body is `return EXPRESSION` and runs no steps."""
        if name not in self.inline_fns:
            return False
        if name not in self._pure:
            f = self.inline_fns[name]
            self._pure[name] = False
            self._pure[name] = (len(f.body) == 1 and isinstance(f.body[0], Return)
                                and (f.body[0].value is None or not self.has_steps(f.body[0].value)))
        return self._pure[name]

    def is_pure_call(self, e) -> bool:
        return isinstance(e, Call) and self.is_pure(callee_name(e.func))

    def has_steps(self, e) -> bool:
        """True if evaluating `e` runs a step (a call, or a copied function that has steps)."""
        for x in walk_expr(e):
            if not isinstance(x, Call):
                continue
            name = callee_name(x.func)
            if name is None:
                continue
            if name in self.inline_fns:
                if not self.is_pure(name):
                    return True
            elif (name in self.sigs or name in BLOCKING or name.startswith(BLOCKING_PREFIXES)
                  or any(a.name is not None for a in x.args)):
                return True
        return False

    def plan_functions(self, decls: List[Workflow]) -> Dict[str, str]:
        """The functions that must be real subworkflows, with the reason."""
        sub: Dict[str, str] = {}
        calls = {n: {callee_name(x.func) for x in all_exprs(f.body) if isinstance(x, Call)} & set(self.fns)
                 for n, f in self.fns.items()}
        for n in self.fns:
            seen, todo = set(), list(calls[n])
            while todo:
                m = todo.pop()
                if m == n:
                    sub[n] = "it calls itself"
                    break
                if m not in seen:
                    seen.add(m)
                    todo.extend(calls[m])
        for d in decls:
            local = set(bound_names(d.params, d.body))
            for x in all_exprs(d.body):
                if isinstance(x, Name) and x.id in self.fns and x.id not in local:
                    sub.setdefault(x.id, "it is used as a value")
        for n, f in self.fns.items():
            if returns_in_loop(f.body):
                sub.setdefault(n, "it returns from inside a for loop or a parallel step")
        return sub

    # -- program ---------------------------------------------------------------
    def compile(self) -> dict:
        out = self._compile()
        far = Pos(1 << 30, 0)
        self.warnings.sort(key=lambda w: (w.pos or far).line * 100000 + (w.pos or far).col)
        return out

    def _compile(self) -> dict:
        decls = list(self.program.workflows)
        if self.program.statements:
            first = self.program.statements[0]
            for w in decls:
                if w.name == "main" and w.kind == "workflow":
                    raise CirrusError("statements outside a workflow form the main workflow, "
                                      "but 'workflow main' is also declared", first.pos)
            decls.insert(0, Workflow("main", [Param("args", None, first.pos)], self.program.statements, first.pos))

        names: Dict[str, Workflow] = {}
        for w in decls:
            noun = "function" if w.kind == "fn" else "workflow"
            if w.name in names:
                raise CirrusError(f"{noun} '{w.name}' is declared more than once", w.pos,
                                  hint=f"'{w.name}' is already declared on line {names[w.name].pos.line}")
            if w.name in CONTEXTUAL_KEYWORDS or "." in w.name:
                raise CirrusError(f"'{w.name}' can't be used as a {noun} name", w.pos)
            seen = set()
            for p in w.params:
                if p.name in seen:
                    raise CirrusError(f"parameter '{p.name}' is declared twice", p.pos)
                seen.add(p.name)
            names[w.name] = w
        self.fns = {w.name: w for w in decls if w.kind == "fn"}
        if "main" in self.fns:
            raise CirrusError("'main' must be a workflow, not a function", self.fns["main"].pos,
                              hint="write `workflow main(args) { ... }`")
        if "main" not in names:
            raise CirrusError("no main workflow found",
                              hint="declare `workflow main(args) { ... }` or write statements at the top level")
        main = names["main"]
        if len(main.params) > 1:
            raise CirrusError("the main workflow takes at most one parameter (the execution argument)",
                              main.params[1].pos, hint="pass a map and read its fields: args.a, args.b")
        if main.params and main.params[0].default is not None:
            raise CirrusError("the main workflow's parameter can't have a default value", main.params[0].pos,
                              hint="use default(args, ...) or map.get(args, ...) in the body")
        self.fn_ranges = [(f.pos, f.end) for f in self.fns.values()]
        sub = self.plan_functions(decls)
        order = [main] + [w for w in decls if w is not main]

        while True:
            out = self.compile_all(order, sub)
            size = len(dump(out).encode())
            if size <= MAX_SOURCE_BYTES:
                return out
            # Too big for Workflows: call the function whose copies take the most room instead.
            weight = {n: (k - 1) * (sum(1 for _ in walk(self.fns[n].body)) + sum(1 for _ in all_exprs(self.fns[n].body)))
                      for n, k in self.instances.items() if k > 1}
            if not weight:
                self.warnings.append(Warning_(
                    f"the compiled definition is {size // 1000} KB, but Workflows accepts at most "
                    f"{MAX_SOURCE_BYTES // 1000} KB",
                    hint="move parts into workflows that you deploy separately"))
                return out
            sub[max(weight, key=weight.get)] = "copying it everywhere makes the definition too big for Workflows"

    def compile_all(self, order: List[Workflow], sub: Dict[str, str]) -> dict:
        self.warnings = []
        self.instances = {}
        self._pure = {}
        self.subworkflow_reasons = dict(sub)
        self.inline_fns = {n: f for n, f in self.fns.items() if n not in sub}
        self.sigs = {w.name: w for w in order if w.name not in self.inline_fns}
        for w in order:
            if w.name != "main" and w.name in self.sigs and len(w.params) > 10:
                noun = "function" if w.kind == "fn" else "workflow"
                self.warnings.append(Warning_(f"{noun} '{w.name}' has more than 10 parameters", w.pos))
        out = {}
        for w in order:
            # A copied function is still compiled on its own once, to report its problems.
            data = WorkflowCompiler(self, w, self.sigs).compile()
            if w.name in self.sigs:
                out[w.name] = data
        return out

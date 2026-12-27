"""A small simulator of Google Cloud Workflows, for tests.

It runs the subset of Workflows that the compiler emits, so tests can check
what compiled programs *do*, not only what they look like. Calls to `http.*`,
`sys.*` and `uuid.generate` are mocked and recorded in `Sim.log`. Parallel
steps run their branches one after another, and fail if a branch assigns a
variable of the enclosing scope that isn't listed in `shared`.
"""
from __future__ import annotations

import copy
import json
import re

# -- expressions ----------------------------------------------------------------

TOKEN = re.compile(r"""\s*(?:(?P<num>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)|(?P<str>"(?:[^"\\]|\\.)*")|"""
                   r"""(?P<name>[A-Za-z_]\w*)|(?P<op>//|==|!=|<=|>=|[-+*/%<>()\[\].,]))""")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


class WorkflowError(Exception):
    """An error raised inside the simulated workflow (catchable by `except`)."""

    def __init__(self, value):
        super().__init__(value)
        self.value = value


def tokenize(src: str) -> list:
    out, i = [], 0
    while i < len(src):
        m = TOKEN.match(src, i)
        if not m or m.end() == i:
            if src[i:].strip() == "":
                break
            raise SyntaxError(f"bad expression {src!r} at {i}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "str":
            text = re.sub(r"\\(.)", lambda e: ESCAPES[e.group(1)], text[1:-1])
        out.append((kind, text))
        i = m.end()
    out.append(("eof", ""))
    return out


class Expr:
    PREC = [("or",), ("and",), ("==", "!=", "<", "<=", ">", ">=", "in"), ("+", "-"), ("*", "/", "%", "//")]

    def __init__(self, src: str):
        self.toks = tokenize(src)
        self.k = 0
        self.tree = self.binary(0)
        if self.toks[self.k][0] != "eof":
            raise SyntaxError(f"trailing input in {src!r}")

    def peek(self):
        return self.toks[self.k]

    def take(self, text=None):
        t = self.toks[self.k]
        if text is not None and t[1] != text:
            raise SyntaxError(f"expected {text!r}, found {t[1]!r}")
        self.k += 1
        return t

    def binary(self, level):
        if level == len(self.PREC):
            return self.unary()
        left = self.binary(level + 1)
        while self.peek()[0] in ("op", "name") and self.peek()[1] in self.PREC[level]:
            op = self.take()[1]
            left = ("bin", op, left, self.binary(level + 1))
        return left

    def unary(self):
        if self.peek()[1] == "-" and self.peek()[0] == "op":
            self.take()
            return ("neg", self.unary())
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while True:
            t = self.peek()
            if t == ("op", "."):
                self.take()
                node = ("field", node, self.take()[1])
            elif t == ("op", "["):
                self.take()
                node = ("index", node, self.binary(0))
                self.take("]")
            elif t == ("op", "("):
                self.take()
                args = []
                while self.peek() != ("op", ")"):
                    args.append(self.binary(0))
                    if self.peek() == ("op", ","):
                        self.take()
                self.take(")")
                node = ("call", dotted(node), args)
            else:
                return node

    def primary(self):
        kind, text = self.take()
        if kind == "num":
            return ("lit", float(text) if any(c in text for c in ".eE") else int(text))
        if kind == "str":
            return ("lit", text)
        if kind == "name":
            return ("lit", {"true": True, "false": False, "null": None}[text]) if text in ("true", "false", "null") \
                else ("name", text)
        if text == "(":
            e = self.binary(0)
            self.take(")")
            return e
        if text == "[":
            items = []
            while self.peek() != ("op", "]"):
                items.append(self.binary(0))
                if self.peek() == ("op", ","):
                    self.take()
            self.take("]")
            return ("list", items)
        raise SyntaxError(f"unexpected {text!r}")


def dotted(node) -> str:
    if node[0] == "name":
        return node[1]
    if node[0] == "field":
        return dotted(node[1]) + "." + node[2]
    raise SyntaxError("only named functions can be called")


# -- the simulator -----------------------------------------------------------------

class Jump(Exception):
    def __init__(self, target):
        self.target = target


class Return(Exception):
    def __init__(self, value):
        self.value = value


class LoopControl(Exception):
    def __init__(self, kind):
        self.kind = kind


class Sim:
    def __init__(self, definition: dict, env_vars=None, responses=None):
        self.defs = definition
        self.env_vars = env_vars or {}
        self.responses = responses or (lambda method, url, args, n: {"code": 200, "body": {"url": url, "n": n}})
        self.log: list = []
        self.counter = 0

    # values
    def value(self, v, env):
        if isinstance(v, str) and v.startswith("${") and v.endswith("}"):
            return self.eval(Expr(v[2:-1]).tree, env)
        if isinstance(v, dict):
            return {self.value(k, env): self.value(x, env) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, env) for x in v]
        return v

    def eval(self, n, env):
        try:
            return self._eval(n, env)
        except WorkflowError:
            raise
        except (KeyError, IndexError, TypeError, ZeroDivisionError, AttributeError) as e:
            raise WorkflowError({"message": f"{type(e).__name__}: {e}"})

    def _eval(self, n, env):
        kind = n[0]
        if kind == "lit":
            return n[1]
        if kind == "name":
            if n[1] not in env:
                raise KeyError(f"variable {n[1]} is not defined")
            return env[n[1]]
        if kind == "list":
            return [self._eval(i, env) for i in n[1]]
        if kind == "field":
            obj = self._eval(n[1], env)
            return obj[n[2]]
        if kind == "index":
            return self._eval(n[1], env)[self._eval(n[2], env)]
        if kind == "neg":
            return -self._eval(n[1], env)
        if kind == "bin":
            op = n[1]
            if op == "and":
                return self._eval(n[2], env) and self._eval(n[3], env)
            if op == "or":
                return self._eval(n[2], env) or self._eval(n[3], env)
            a, b = self._eval(n[2], env), self._eval(n[3], env)
            if op == "+":
                if isinstance(a, str) != isinstance(b, str):
                    raise TypeError("+ needs two strings or two numbers")
                return a + b
            return {"-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b, "%": lambda: a % b,
                    "//": lambda: a // b, "==": lambda: a == b, "!=": lambda: a != b, "<": lambda: a < b,
                    "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b, "in": lambda: a in b}[op]()
        if kind == "call":
            return self.function(n[1], [self._eval(a, env) for a in n[2]])
        raise SyntaxError(kind)

    def function(self, name, args):
        if name == "not":
            return not args[0]
        if name == "len":
            return len(args[0])
        if name == "keys":
            return list(args[0])
        if name == "string":
            return json.dumps(args[0]) if not isinstance(args[0], str) else args[0]
        if name == "int":
            return int(args[0])
        if name == "default":
            return args[1] if args[0] is None else args[0]
        if name == "map.get":
            return args[0].get(args[1])
        if name == "list.concat":
            return args[0] + [args[1]]
        if name == "text.split":
            return args[0].split(args[1])
        if name == "sys.get_env":
            return self.env_vars.get(args[0])
        if name == "uuid.generate":
            self.counter += 1
            self.log.append(("uuid.generate",))
            return f"uuid-{self.counter}"
        if name == "json.encode_to_string":
            return json.dumps(args[0], sort_keys=True)
        raise WorkflowError({"message": f"unknown function {name}"})

    def assign(self, path: str, val, env):
        tree = Expr(path).tree
        chain = []
        while tree[0] in ("field", "index"):
            chain.append(tree[2] if tree[0] == "field" else self.eval(tree[2], env))
            tree = tree[1]
        assert tree[0] == "name", path
        if not chain:
            env[tree[1]] = val
            return
        obj = env[tree[1]]
        for key in reversed(chain[1:]):
            obj = obj[key]
        obj[chain[0]] = val

    # steps
    def run_steps(self, steps, env):
        names = [next(iter(s)) for s in steps]
        i = 0
        while i < len(steps):
            body = steps[i][names[i]]
            try:
                target = self.step(body, env)
            except Jump as j:
                if j.target not in names:
                    raise
                i = names.index(j.target)
                continue
            if target is None:
                i += 1
            elif target == "end":
                raise Return(None)
            elif target in ("break", "continue"):
                raise LoopControl(target)
            elif target in names:
                i = names.index(target)
            else:
                raise Jump(target)

    def step(self, body, env):
        if "assign" in body:
            for entry in body["assign"]:
                (k, v), = entry.items()
                self.assign(k, self.value(v, env), env)
        elif "call" in body:
            result = self.call(body["call"], self.value(body.get("args", {}), env))
            if "result" in body:
                env[body["result"]] = result
        elif "switch" in body:
            for cond in body["switch"]:
                if self.value(cond["condition"], env):
                    if "steps" in cond:
                        self.run_steps(cond["steps"], env)
                    if "return" in cond:
                        raise Return(self.value(cond["return"], env))
                    if "raise" in cond:
                        raise WorkflowError(self.value(cond["raise"], env))
                    if "next" in cond:
                        return cond["next"]
                    break
        elif "for" in body:
            self.loop(body["for"], env, None)
        elif "parallel" in body:
            self.parallel(body["parallel"], env)
        elif "try" in body:
            try:
                t = body["try"]
                self.run_steps(t["steps"], env) if "steps" in t else self.step(t, env)
            except WorkflowError as e:
                if "except" not in body:
                    raise
                if "as" in body["except"]:
                    env[body["except"]["as"]] = e.value
                self.run_steps(body["except"]["steps"], env)
        elif "steps" in body:
            self.run_steps(body["steps"], env)
        elif "return" in body:
            raise Return(self.value(body["return"], env))
        elif "raise" in body:
            raise WorkflowError(self.value(body["raise"], env))
        return body.get("next")

    def loop(self, spec, env, shared):
        if "range" in spec:
            lo, hi = self.value(spec["range"], env)
            items = list(range(lo, hi + 1))
        else:
            items = self.value(spec["in"], env)
        outer = set(env)
        for i, item in enumerate(items):
            scope = copy.deepcopy(env) if shared is not None else env
            scope[spec["value"]] = item
            if "index" in spec:
                scope[spec["index"]] = i
            try:
                self.run_steps(spec["steps"], scope)
            except LoopControl as c:
                if c.kind == "break":
                    break
            finally:
                if shared is not None:
                    self.merge(env, scope, shared)
        for name in set(env) - outer:   # variables created in the loop don't outlive it
            del env[name]

    def parallel(self, spec, env):
        shared = set(spec.get("shared", []))
        if "for" in spec:
            self.loop(spec["for"], env, shared)
            return
        for branch in spec["branches"]:
            (name, b), = branch.items()
            scope = copy.deepcopy(env)
            self.run_steps(b["steps"], scope)
            self.merge(env, scope, shared)

    @staticmethod
    def merge(env, scope, shared):
        for name in env:
            if name in shared:
                env[name] = scope[name]
            elif scope.get(name) != env[name]:
                raise AssertionError(f"a parallel branch assigned '{name}', which isn't shared")

    def call(self, name, args):
        if name in self.defs:
            return self.run(name, args)
        if name.startswith("http."):
            method = name.split(".")[1]
            self.log.append((name, args))
            n = sum(1 for entry in self.log if entry[0].startswith("http."))
            return self.responses(method, args.get("url"), args, n)
        if name.startswith("sys.") or name.startswith("events."):
            self.log.append((name, args))
            return None
        raise WorkflowError({"message": f"unknown call {name}"})

    def run(self, name="main", args=None):
        wf = self.defs[name]
        env = {}
        for p in wf.get("params", []):
            if isinstance(p, dict):
                (pname, default), = p.items()
                env[pname] = (args or {}).get(pname, default)
            elif name == "main":
                env[p] = args
            else:
                env[p] = args[p]
        try:
            self.run_steps(wf["steps"], env)
        except Return as r:
            return r.value
        return None


def run(definition: dict, args=None, **kw):
    """Run `main`; returns (result or ('error', value), log)."""
    sim = Sim(definition, **kw)
    try:
        result = sim.run("main", args)
    except WorkflowError as e:
        result = ("error", e.value)
    return result, sim.log

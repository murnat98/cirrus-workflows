"""Recursive-descent parser for Cirrus."""
from __future__ import annotations

from typing import List, Optional

from .errors import CirrusError
from .lexer import Token, tokenize
from .nodes import (
    Arg, Assign, Binary, Branch, Break, Call, Continue, ExprStmt, For, Goto, If, Index,
    ListLit, Literal, MapEntry, MapLit, Member, Name, Param, Parallel, Program, Raise,
    Retry, Return, StepBlock, Template, Try, Unary, While, Workflow,
)

ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=")
COMPARE_OPS = ("==", "!=", "<", "<=", ">", ">=")


class Parser:
    def __init__(self, tokens: List[Token]):
        self.toks = tokens
        self.k = 0

    # -- token helpers --------------------------------------------------------
    def peek(self, n: int = 0) -> Token:
        j = min(self.k + n, len(self.toks) - 1)
        return self.toks[j]

    @property
    def prev(self) -> Optional[Token]:
        return self.toks[self.k - 1] if self.k > 0 else None

    def next(self) -> Token:
        t = self.toks[self.k]
        if t.kind != "eof":
            self.k += 1
        return t

    def is_op(self, value: str, n: int = 0) -> bool:
        t = self.peek(n)
        return t.kind == "op" and t.value == value

    def is_kw(self, value: str, n: int = 0) -> bool:
        t = self.peek(n)
        return t.kind == "kw" and t.value == value

    def is_name(self, value: Optional[str] = None, n: int = 0) -> bool:
        t = self.peek(n)
        return t.kind == "name" and (value is None or t.value == value)

    def is_wordlike(self, n: int = 0) -> bool:
        return self.peek(n).kind in ("name", "kw")

    def expect_op(self, value: str, context: str = "") -> Token:
        t = self.peek()
        if t.kind == "op" and t.value == value:
            return self.next()
        where = f" {context}" if context else ""
        raise CirrusError(f"expected '{value}'{where}, found {t.describe()}", t.pos)

    def expect_name(self, what: str) -> Token:
        t = self.peek()
        if t.kind == "name":
            return self.next()
        if t.kind == "kw":
            raise CirrusError(f"'{t.value}' is a keyword and can't be used as {what}", t.pos)
        raise CirrusError(f"expected {what}, found {t.describe()}", t.pos)

    def skip_nl(self) -> None:
        while self.peek().kind == "nl":
            self.next()

    def skip_separators(self) -> None:
        while self.peek().kind == "nl" or self.is_op(";"):
            self.next()

    def end_statement(self) -> None:
        if self.prev is not None and self.prev.kind == "op" and self.prev.value == "}":
            return
        t = self.peek()
        if t.kind in ("nl", "eof") or (t.kind == "op" and t.value in (";", "}")):
            return
        raise CirrusError(f"expected end of statement (a new line or ';'), found {t.describe()}", t.pos)

    # -- program structure ------------------------------------------------------
    def parse_program(self) -> Program:
        workflows: List[Workflow] = []
        statements = []
        while True:
            self.skip_separators()
            if self.peek().kind == "eof":
                break
            if self.is_name() and self.peek().value in ("workflow", "fn") and self.is_name(n=1) and self.is_op("(", 2):
                workflows.append(self.parse_workflow())
            else:
                statements.append(self.parse_statement())
            self.end_statement()
        return Program(workflows, statements)

    def parse_workflow(self) -> Workflow:
        start = self.next()  # 'workflow' or 'fn'
        kind = start.value
        noun = "function" if kind == "fn" else "workflow"
        name = self.expect_name(f"a {noun} name")
        self.expect_op("(", f"after the {noun} name")
        params: List[Param] = []
        while not self.is_op(")"):
            p = self.expect_name("a parameter name")
            default = None
            if self.is_op("="):
                self.next()
                default = self.parse_expr()
            params.append(Param(p.value, default, p.pos))
            if self.is_op(","):
                self.next()
            elif not self.is_op(")"):
                raise CirrusError(f"expected ',' or ')' in parameter list, found {self.peek().describe()}", self.peek().pos)
        self.next()
        body = self.parse_block(f"{noun} body")
        return Workflow(name.value, params, body, start.pos, kind, self.prev.pos)

    def parse_block(self, what: str = "block") -> list:
        self.skip_nl()
        open_tok = self.peek()
        if not self.is_op("{"):
            raise CirrusError(f"expected '{{' to start the {what}, found {open_tok.describe()}", open_tok.pos)
        self.next()
        stmts = []
        while True:
            self.skip_separators()
            if self.is_op("}"):
                self.next()
                return stmts
            if self.peek().kind == "eof":
                raise CirrusError("this '{' is never closed", open_tok.pos)
            stmts.append(self.parse_statement())
            self.end_statement()

    # -- statements -----------------------------------------------------------
    def parse_statement(self):
        t = self.peek()
        if t.kind == "kw":
            if t.value == "if":
                return self.parse_if()
            if t.value == "while":
                return self.parse_while()
            if t.value == "for":
                return self.parse_for()
            if t.value == "try":
                return self.parse_try()
            if t.value == "raise":
                self.next()
                return Raise(self.parse_expr(), t.pos)
            if t.value == "return":
                self.next()
                if self.at_statement_end():
                    return Return(None, t.pos)
                return Return(self.parse_expr(), t.pos)
            if t.value == "break":
                self.next()
                return Break(t.pos)
            if t.value == "continue":
                self.next()
                return Continue(t.pos)
            if t.value == "goto":
                self.next()
                label = self.peek()
                if not self.is_wordlike():
                    raise CirrusError(f"expected a step name after 'goto', found {label.describe()}", label.pos)
                self.next()
                return Goto(label.value, t.pos)
            if t.value == "else":
                raise CirrusError("'else' without a matching 'if'", t.pos)
        if t.kind == "name":
            if t.value == "step" and self.is_wordlike(1) and self.is_op("{", 2):
                self.next()
                name = self.next()
                body = self.parse_block("step body")
                return StepBlock(name.value, body, t.pos)
            if t.value == "parallel" and (self.is_op("{", 1) or self.is_op("(", 1) or self.is_kw("for", 1)):
                return self.parse_parallel()
            if t.value == "workflow" and self.is_name(n=1) and self.is_op("(", 2):
                raise CirrusError("workflows must be declared at the top level, not inside another workflow", t.pos)
            if t.value == "fn" and self.is_name(n=1) and self.is_op("(", 2):
                raise CirrusError("functions must be declared at the top level, not inside a workflow or function", t.pos)
        return self.parse_simple_statement()

    def at_statement_end(self) -> bool:
        t = self.peek()
        return t.kind in ("nl", "eof") or (t.kind == "op" and t.value in (";", "}"))

    def parse_simple_statement(self):
        start = self.peek()
        expr = self.parse_expr()
        t = self.peek()
        if t.kind == "op" and t.value in ASSIGN_OPS:
            self.next()
            self.skip_nl()
            if not is_lvalue(expr):
                raise CirrusError("the left side of an assignment must be a variable, a field (a.b) or an index (a[i])", start.pos)
            value = self.parse_expr()
            return Assign(expr, t.value, value, start.pos)
        if isinstance(expr, Call):
            return ExprStmt(expr, start.pos)
        if t.kind == "op" and t.value == ":" and isinstance(expr, Name):
            raise CirrusError("unexpected ':' (to name a step, write `step name { ... }`)", t.pos)
        raise CirrusError("expected a statement: only assignments and function calls can stand alone", start.pos)

    def parse_if(self) -> If:
        start = self.next()
        cond = self.parse_expr()
        body = self.parse_block("'if' body")
        branches = [(cond, body)]
        else_body = None
        while True:
            save = self.k
            self.skip_nl()
            if self.is_kw("else"):
                self.next()
                if self.is_kw("if"):
                    self.next()
                    c = self.parse_expr()
                    b = self.parse_block("'else if' body")
                    branches.append((c, b))
                    continue
                else_body = self.parse_block("'else' body")
                break
            self.k = save
            break
        return If(branches, else_body, start.pos)

    def parse_while(self) -> While:
        start = self.next()
        cond = self.parse_expr()
        body = self.parse_block("'while' body")
        return While(cond, body, start.pos)

    def parse_for(self) -> For:
        start = self.next()  # 'for'
        first = self.expect_name("a loop variable")
        index = None
        var = first.value
        if self.is_op(","):
            self.next()
            second = self.expect_name("a loop variable")
            index, var = first.value, second.value
        if not self.is_kw("in"):
            raise CirrusError(f"expected 'in' in the for loop, found {self.peek().describe()}", self.peek().pos)
        self.next()
        iterable = self.parse_expr()
        range_end = None
        if self.is_op(".."):
            self.next()
            range_end = self.parse_expr()
            if index is not None:
                raise CirrusError("a range loop (a..b) has only one loop variable", first.pos)
        body = self.parse_block("'for' body")
        return For(var, index, iterable, range_end, body, start.pos)

    def parse_parallel(self) -> Parallel:
        start = self.next()  # 'parallel'
        options: List[Arg] = []
        if self.is_op("("):
            self.next()
            options = self.parse_args()
        self.skip_nl()
        if self.is_kw("for"):
            loop = self.parse_for()
            return Parallel(options, None, loop, start.pos)
        open_tok = self.expect_op("{", "after 'parallel' (or use 'parallel for ...')")
        branches: List[Branch] = []
        while True:
            self.skip_separators()
            if self.is_op("}"):
                self.next()
                break
            if self.peek().kind == "eof":
                raise CirrusError("this '{' is never closed", open_tok.pos)
            if not self.is_name("branch"):
                raise CirrusError(f"expected 'branch' inside 'parallel', found {self.peek().describe()}",
                                  self.peek().pos, hint="write: parallel { branch name { ... } branch other { ... } }")
            b = self.next()
            name = None
            if self.is_wordlike() and self.is_op("{", 1):
                name = self.next().value
            body = self.parse_block("branch body")
            branches.append(Branch(name, body, b.pos))
        return Parallel(options, branches, None, start.pos)

    def parse_try(self) -> Try:
        start = self.next()
        body = self.parse_block("'try' body")
        retry = None
        except_var = None
        except_body = None
        seen_except = False
        while True:
            save = self.k
            self.skip_nl()
            if self.is_name("retry") and (self.is_op("(", 1) or self.is_name(n=1)):
                r = self.next()
                if retry is not None:
                    raise CirrusError("duplicate 'retry' clause", r.pos)
                if self.is_op("(") and self.is_wordlike(1) and self.is_op(":", 2):
                    self.next()
                    retry = Retry(None, self.parse_args(), r.pos)
                else:
                    retry = Retry(self.parse_expr(), None, r.pos)
                continue
            if self.is_name("except") and (self.is_op("{", 1) or (self.is_name(n=1) and self.is_op("{", 2))):
                e = self.next()
                if seen_except:
                    raise CirrusError("duplicate 'except' clause", e.pos)
                seen_except = True
                if self.is_name():
                    except_var = self.next().value
                except_body = self.parse_block("'except' body")
                continue
            self.k = save
            break
        if retry is None and not seen_except:
            raise CirrusError("'try' needs a 'retry' and/or an 'except' clause", start.pos)
        return Try(body, retry, except_var, except_body, start.pos)

    # -- expressions ----------------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_kw("or") or self.is_op("||"):
            self.next()
            self.skip_nl()
            right = self.parse_and()
            left = Binary("or", left, right, left.pos)
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_kw("and") or self.is_op("&&"):
            self.next()
            self.skip_nl()
            right = self.parse_not()
            left = Binary("and", left, right, left.pos)
        return left

    def parse_not(self):
        if self.is_kw("not") or self.is_op("!"):
            t = self.next()
            return Unary("not", self.parse_not(), t.pos)
        return self.parse_compare()

    def _compare_op(self) -> Optional[str]:
        t = self.peek()
        if t.kind == "op" and t.value in COMPARE_OPS:
            return t.value
        if self.is_kw("in"):
            return "in"
        if self.is_kw("not") and self.is_kw("in", 1):
            return "not in"
        return None

    def parse_compare(self):
        left = self.parse_additive()
        op = self._compare_op()
        if op is None:
            return left
        t = self.next()
        if op == "not in":
            self.next()
        self.skip_nl()
        right = self.parse_additive()
        node = Binary(op, left, right, left.pos)
        if self._compare_op() is not None:
            raise CirrusError("comparisons can't be chained; combine them with 'and'", self.peek().pos)
        return node

    def parse_additive(self):
        left = self.parse_multiplicative()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            self.skip_nl()
            right = self.parse_multiplicative()
            left = Binary(op, left, right, left.pos)
        return left

    def parse_multiplicative(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/") or self.is_op("%") or self.is_op("~/"):
            op = self.next().value
            if op == "~/":
                op = "//"
            self.skip_nl()
            right = self.parse_unary()
            left = Binary(op, left, right, left.pos)
        return left

    def parse_unary(self):
        if self.is_op("-"):
            t = self.next()
            return Unary("-", self.parse_unary(), t.pos)
        if self.is_op("+"):
            self.next()
            return self.parse_unary()
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while True:
            if self.is_op("."):
                self.next()
                t = self.next()
                if t.kind not in ("name", "kw"):
                    raise CirrusError(f"expected a field name after '.', found {t.describe()}", t.pos)
                e = Member(e, t.value, e.pos)
            elif self.is_op("["):
                self.next()
                idx = self.parse_expr()
                self.expect_op("]", "to close the index")
                e = Index(e, idx, e.pos)
            elif self.is_op("("):
                self.next()
                args = self.parse_args()
                e = Call(e, args, e.pos)
            else:
                return e

    def parse_args(self) -> List[Arg]:
        """Parse arguments after '(' up to and including ')'."""
        args: List[Arg] = []
        seen_named = False
        while not self.is_op(")"):
            t = self.peek()
            if self.is_wordlike() and self.is_op(":", 1):
                self.next()
                self.next()
                args.append(Arg(t.value, self.parse_expr(), t.pos))
                seen_named = True
            else:
                if seen_named:
                    raise CirrusError("positional arguments must come before named arguments", t.pos)
                args.append(Arg(None, self.parse_expr(), t.pos))
            if self.is_op(","):
                self.next()
            elif not self.is_op(")"):
                raise CirrusError(f"expected ',' or ')' in argument list, found {self.peek().describe()}", self.peek().pos)
        self.next()
        return args

    def parse_primary(self):
        t = self.peek()
        if t.kind in ("int", "float", "str"):
            self.next()
            return Literal(t.value, t.pos)
        if t.kind == "tmpl":
            self.next()
            return self.parse_template(t)
        if t.kind == "kw":
            if t.value == "true":
                self.next()
                return Literal(True, t.pos)
            if t.value == "false":
                self.next()
                return Literal(False, t.pos)
            if t.value == "null":
                self.next()
                return Literal(None, t.pos)
        if t.kind == "name":
            self.next()
            return Name(t.value, t.pos)
        if t.kind == "op":
            if t.value == "(":
                self.next()
                e = self.parse_expr()
                self.expect_op(")", "to close the parenthesis")
                return e
            if t.value == "[":
                return self.parse_list()
            if t.value == "{":
                return self.parse_map()
        raise CirrusError(f"expected an expression, found {t.describe()}", t.pos)

    def parse_list(self) -> ListLit:
        start = self.next()
        items = []
        while not self.is_op("]"):
            items.append(self.parse_expr())
            if self.is_op(","):
                self.next()
            elif not self.is_op("]"):
                raise CirrusError(f"expected ',' or ']' in list, found {self.peek().describe()}", self.peek().pos)
        self.next()
        return ListLit(items, start.pos)

    def parse_map(self) -> MapLit:
        start = self.next()
        entries = []
        self.skip_nl()
        while not self.is_op("}"):
            t = self.peek()
            if t.kind in ("name", "kw", "str"):
                self.next()
                key, computed = t.value, False
            elif t.kind == "int":
                self.next()
                key, computed = t.value, False
            elif self.is_op("["):
                self.next()
                key, computed = self.parse_expr(), True
                self.expect_op("]", "to close the computed key")
            else:
                raise CirrusError(f"expected a map key (a name, a string, an integer or [expression]), found {t.describe()}", t.pos)
            self.skip_nl()
            self.expect_op(":", "after the map key")
            self.skip_nl()
            value = self.parse_expr()
            entries.append(MapEntry(key, computed, value, t.pos))
            self.skip_nl()
            if self.is_op(","):
                self.next()
                self.skip_nl()
            elif not self.is_op("}"):
                raise CirrusError(f"expected ',' or '}}' in map, found {self.peek().describe()}", self.peek().pos)
        self.next()
        return MapLit(entries, start.pos)

    def parse_template(self, t: Token) -> Template:
        parts = []
        for part in t.value:
            if isinstance(part, str):
                parts.append(part)
                continue
            toks, hole_pos = part
            sub = Parser(toks)
            expr = sub.parse_expr()
            if sub.peek().kind != "eof":
                raise CirrusError(f"unexpected {sub.peek().describe()} in template expression", sub.peek().pos)
            parts.append(expr)
        return Template(parts, t.pos)


def is_lvalue(e) -> bool:
    if isinstance(e, Name):
        return True
    if isinstance(e, (Member, Index)):
        return is_lvalue(e.obj)
    return False


def parse(source: str) -> Program:
    return Parser(tokenize(source)).parse_program()

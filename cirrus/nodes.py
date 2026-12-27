"""AST node definitions for the Cirrus language."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional, Tuple, Union


@dataclass(frozen=True)
class Pos:
    line: int
    col: int


# --------------------------------------------------------------------------
# Expressions
# --------------------------------------------------------------------------

@dataclass
class Literal:
    value: Any          # int, float, str, bool or None
    pos: Pos


@dataclass
class Template:
    parts: List[Any]    # str or expression nodes, in order
    pos: Pos


@dataclass
class Name:
    id: str
    pos: Pos


@dataclass
class Member:
    obj: Any
    name: str
    pos: Pos


@dataclass
class Index:
    obj: Any
    index: Any
    pos: Pos


@dataclass
class Arg:
    name: Optional[str]  # None for positional arguments
    value: Any
    pos: Pos


@dataclass
class Call:
    func: Any
    args: List[Arg]
    pos: Pos


@dataclass
class Unary:
    op: str             # '-' or 'not'
    operand: Any
    pos: Pos


@dataclass
class Binary:
    op: str             # Workflows operator spelling: + - * / % // == != < <= > >= in 'not in' and or
    left: Any
    right: Any
    pos: Pos


@dataclass
class ListLit:
    items: List[Any]
    pos: Pos


@dataclass
class MapEntry:
    key: Any            # str/int for static keys, expression node when computed
    computed: bool
    value: Any
    pos: Pos


@dataclass
class MapLit:
    entries: List[MapEntry]
    pos: Pos


Expr = Union[Literal, Template, Name, Member, Index, Call, Unary, Binary, ListLit, MapLit]


# --------------------------------------------------------------------------
# Statements
# --------------------------------------------------------------------------

@dataclass
class Assign:
    target: Any
    op: str             # '=', '+=', '-=', '*=', '/='
    value: Any
    pos: Pos


@dataclass
class ExprStmt:
    expr: Any
    pos: Pos


@dataclass
class If:
    branches: List[Tuple[Any, list]]   # (condition, body)
    else_body: Optional[list]
    pos: Pos


@dataclass
class While:
    cond: Any
    body: list
    pos: Pos


@dataclass
class For:
    var: str
    index: Optional[str]
    iterable: Any                   # the list expression, or the range start
    range_end: Optional[Any]        # set for `for i in a..b`
    body: list
    pos: Pos


@dataclass
class Branch:
    name: Optional[str]
    body: list
    pos: Pos


@dataclass
class Parallel:
    options: List[Arg]
    branches: Optional[List[Branch]]
    loop: Optional[For]
    pos: Pos


@dataclass
class Retry:
    expr: Optional[Any]             # `retry http.default_retry`
    options: Optional[List[Arg]]    # `retry(predicate: ..., max_retries: ...)`
    pos: Pos


@dataclass
class Try:
    body: list
    retry: Optional[Retry]
    except_var: Optional[str]
    except_body: Optional[list]
    pos: Pos


@dataclass
class Raise:
    value: Any
    pos: Pos


@dataclass
class Return:
    value: Optional[Any]
    pos: Pos


@dataclass
class Break:
    pos: Pos


@dataclass
class Continue:
    pos: Pos


@dataclass
class Goto:
    label: str
    pos: Pos


@dataclass
class StepBlock:
    name: str
    body: list
    pos: Pos


@dataclass
class Param:
    name: str
    default: Optional[Any]          # None means "no default" (a `= null` default is Literal(None))
    pos: Pos


@dataclass
class Workflow:
    name: str
    params: List[Param]
    body: list
    pos: Pos
    kind: str = "workflow"          # 'workflow', or 'fn' for a function the compiler copies into its callers
    end: Optional[Pos] = None       # the closing brace


@dataclass
class FnReturn:
    """A `return` in a function copied into its caller (made by the compiler, never parsed).

    It stores the value in `target` (None when the caller ignores the result) and,
    unless it is the last thing the function does, jumps past the copied body.
    """
    value: Optional[Any]
    target: Optional[str]
    jump: Optional[Any]             # where to continue, or None when the return is in tail position
    pos: Pos


@dataclass
class Program:
    workflows: List[Workflow]
    statements: list                # top-level statements (form an implicit `main`)

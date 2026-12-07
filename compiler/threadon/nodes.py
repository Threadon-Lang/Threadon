from __future__ import annotations

from dataclasses import dataclass

from .lexer import Token


@dataclass
class Node:
    pass
@dataclass
class Expr(Node):
    pass
@dataclass
class FunctionDef(Node):
    name: str
    params: list[tuple[str, str, Expr | None]]
    return_type: str
    body: list[list]
    pure: bool = False
    var_arg: tuple | None = None
    kw_arg: tuple | None = None
    kernel: bool = False

    def __repr__(self):
        return (
            f"FunctionDef(name={self.name}, "
            f"params={self.params}, "
            f"return_type={self.return_type}, "
            f"pure={self.pure}, "
            f"kernel={self.kernel}, "
            f"body_len={len(self.body)}), "
            f"body={self.body}"
        )
@dataclass
class ReturnStmt(Node):
    return_type: str
    value: list[Token] | None

@dataclass
class BreakStmt(Node):
    pass

@dataclass
class ContinueStmt(Node):
    pass

@dataclass
class VarDecl:
    name: str
    var_type: str
    expr: list[Expr]


@dataclass
class LiteralExpr(Expr):
    value: Token
    type: str

@dataclass
class InterpolatedStringExpr(Expr):
    kind: str
    parts: list[tuple]
    type: str = "String"

@dataclass
class VarExpr(Expr):
    name: str

@dataclass
class CallExpr(Expr):
    func_name: str
    args: list
    star_args: list | None = None
    star_kwargs: list | None = None
    kwargs: list | None = None

@dataclass
class ExprStmt(Node):
    expr: Expr

@dataclass
class BinaryExpr(Expr):
    left: Expr
    op: str
    right: Expr
@dataclass
class UnaryExpr(Expr):
    op: str
    expr: Expr
@dataclass
class IfStmt:
    condition: any
    body: list
    elif_blocks: list
    else_body: list | None
@dataclass
class WhileStmt:
    condition: any
    body: list
    step: list | None = None
@dataclass
class ThreadNode(Node):
    name: str
    condition: any
    body: list
@dataclass
class Assign:
    name: str
    expr: list[Expr]
@dataclass
class IndexAssign:
    target: Expr
    index: Expr
    value: Expr
@dataclass
class FieldAssign:
    name: str
    field: str
    expr: Expr
@dataclass
class StructDef:
    name: str
    fields: any
@dataclass
class FieldAccessExpr:
    obj: Expr
    field: str
@dataclass
class StructInitExpr:
    struct_name: str
    fields: any

@dataclass
class ClassDef(Node):
    name: str
    base: str | None
    fields: list
    methods: list
    own_fields: list

@dataclass
class MethodCallExpr(Expr):
    obj: Expr
    method: str
    args: list
    owner: str | None = None
    func_name: str | None = None
    ret_type: str | None = None
    obj_type: str | None = None
    star_args: list | None = None
    star_kwargs: list | None = None
    kwargs: list | None = None

@dataclass
class ClassInitExpr(Expr):
    class_name: str
    args: list
    init_name: str | None = None
    star_args: list | None = None
    star_kwargs: list | None = None
    kwargs: list | None = None

@dataclass
class AttrDecl(Node):
    name: str
    field: str
    var_type: str
    expr: Expr | None

@dataclass
class RefExpr(Expr):
    inner: Expr

@dataclass
class ListLiteralExpr(Expr):
    elements: list

@dataclass
class DictLiteralExpr(Expr):
    keys: list
    values: list

@dataclass
class PythonExpr(Expr):
    code: str

@dataclass
class IndexExpr(Expr):
    obj: Expr
    index: Expr

@dataclass
class SliceExpr(Expr):
    obj: Expr
    start: Expr | None
    end: Expr | None

@dataclass
class ImportStmt(Node):
    module: str
    names: list
    lazy: bool = False
    is_from: bool = True

@dataclass
class ComptimeStmt(Node):
    name: str
    var_type: str
    body: list
    return_value: Expr | None = None

class CastExpr:
    def __init__(self, target_type, expr):
        self.target_type = target_type
        self.expr = expr
import re

from .builtins import (
    ALL_INT_TYPES,
    BUILTIN_SIGS,
    FLOAT_TYPES,
    NUMERIC_TYPES,
    builtin_return_type,
    common_numeric_type,
    dict_kv_types,
    group_members,
    is_dict_type,
    is_group,
    is_list_type,
    is_simd_type,
    is_simdmatrix_type,
    is_union_type,
    is_valid_simd_type,
    is_valid_simdmatrix_type,
    simd_elem_and_size,
    simd_leaf_type,
    simd_with_leaf,
    simdmatrix_elem_width_rows,
    union_members,
    union_str,
)
from .errors import abort
from .importer import Importer, ImporterError
from .lexer import Token, TokenType, lex_lines
from .nodes import *

int_types = ALL_INT_TYPES

VALID_PRIMITIVE_TYPES = ALL_INT_TYPES + FLOAT_TYPES + ("Bool", "String", "NoneType", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString")

# Operators that a class may overload, mapped to the method implementing them.
# The syntax is Threadon's; the names follow Python's dunder convention.
DUNDER_BINARY_OPS = {
    "==": "__eq__", "!=": "__ne__", "<": "__lt__", ">": "__gt__",
    "<=": "__le__", ">=": "__ge__",
    "+": "__add__", "-": "__sub__", "*": "__mul__",
    "/": "__truediv__", "//": "__floordiv__", "%": "__mod__",
    "**": "__pow__",
}
DUNDER_UNARY_OPS = {"-": "__neg__", "not": "__bool__"}

# These overloads must return exactly the class that declares/receives them.
DUNDER_SAME_CLASS = {
    "__add__", "__sub__", "__mul__", "__truediv__", "__floordiv__",
    "__mod__", "__pow__", "__neg__", "__setitem__",
}
DUNDER_BINARY = set(DUNDER_BINARY_OPS.values())

# Signature rules used when a dunder method is declared.
DUNDER_RULES = {
    "__eq__": (2, "Bool", True),
    "__ne__": (2, "Bool", False),
    "__lt__": (2, "Bool", False),
    "__gt__": (2, "Bool", False),
    "__le__": (2, "Bool", False),
    "__ge__": (2, "Bool", False),
    "__bool__": (1, "Bool", False),
    "__add__": (2, "same", False),
    "__sub__": (2, "same", False),
    "__mul__": (2, "same", False),
    "__truediv__": (2, "same", False),
    "__floordiv__": (2, "same", False),
    "__mod__": (2, "same", False),
    "__pow__": (2, "same", False),
    "__neg__": (1, "same", False),
    "__getitem__": (2, "any", False),
    "__setitem__": (3, "same", False),
}


def strip_indent_tokens(line_tokens):
    indent = 0
    dedent = 0

    for tok in line_tokens:
        if tok.type == TokenType.INDENT:
            indent += 1
        elif tok.type == TokenType.DEDENT:
            dedent += 1

    cleaned = [
        tok for tok in line_tokens
        if tok.type not in (TokenType.INDENT, TokenType.DEDENT)
    ]

    return indent, dedent, cleaned
def print_expr(expr):
    t = type(expr).__name__

    if t == "LiteralExpr":
        return expr.value.value

    if t == "VarExpr":
        return expr.name

    if t == "CallExpr":
        args = ", ".join(print_expr(a) for a in expr.args)
        return f"{expr.func_name}({args})"
    if t == "FieldAccessExpr":
        return f"{print_expr(expr.obj)}.{expr.field}"

    if t == "MethodCallExpr":
        args = ", ".join(print_expr(a) for a in expr.args)
        return f"{print_expr(expr.obj)}.{expr.method}({args})"

    if t == "ClassInitExpr":
        args = ", ".join(print_expr(a) for a in expr.args)
        return f"{expr.class_name}({args})"

    if t == "BinaryExpr":
        left = print_expr(expr.left)
        right = print_expr(expr.right)
        return f"{left} {expr.op} {right}"

    if t == "UnaryExpr":
        return f"{expr.op}{print_expr(expr.expr)}"

    if t == "RefExpr":
        return f"{print_expr(expr.inner)}^"

    if t == "ListLiteralExpr":
        return "[" + ", ".join(print_expr(e) for e in expr.elements) + "]"

    if t == "IndexExpr":
        return f"{print_expr(expr.obj)}[{print_expr(expr.index)}]"

    if t == "SliceExpr":
        start = print_expr(expr.start) if expr.start is not None else ""
        end = print_expr(expr.end) if expr.end is not None else ""
        return f"{print_expr(expr.obj)}[{start}:{end}]"

    return "<unknown expr>"
def print_ast(ast, indent=0):
    pad = "    " * indent

    for node in ast:
        t = type(node).__name__

        if t == "FunctionDef":
            print(f"{pad}Function {node.name}(")
            for pname, ptype, pdefault in node.params:
                default_str = f" = {print_expr(pdefault)}" if pdefault is not None else ""
                print(f"{pad}    param {pname}: {ptype}{default_str}")
            print(f"{pad}) -> {node.return_type}")
            print(f"{pad}{{")
            print_ast(node.body, indent + 1)
            print(f"{pad}}}")
            continue

        if t == "VarDecl":
            if node.expr is None:
                print(f"{pad}VarDecl {node.name}: {node.var_type}")
            else:
                print(f"{pad}VarDecl {node.name}: {node.var_type} = {print_expr(node.expr)}")
            continue

        if t == "Assign":
            print(f"{pad}Assign {node.name} = {print_expr(node.expr)}")
            continue

        if t == "IndexAssign":
            print(
                f"{pad}IndexAssign {print_expr(node.target)}"
                f"[{print_expr(node.index)}] = {print_expr(node.value)}"
            )
            continue

        if t == "FieldAssign":
            print(f"{pad}FieldAssign {node.name}.{node.field} = {print_expr(node.expr)}")
            continue

        if t == "ReturnStmt":
            if node.value is None:
                print(f"{pad}return")
            else:
                print(f"{pad}return {print_expr(node.value)}")
            continue

        if t == "IfStmt":
            print(f"{pad}If {print_expr(node.condition)}:")
            print(f"{pad}{{")
            print_ast(node.body, indent + 1)
            print(f"{pad}}}")

            for cond, body in node.elif_blocks:
                print(f"{pad}Elif {print_expr(cond)}:")
                print(f"{pad}{{")
                print_ast(body, indent + 1)
                print(f"{pad}}}")

            if node.else_body is not None:
                print(f"{pad}Else:")
                print(f"{pad}{{")
                print_ast(node.else_body, indent + 1)
                print(f"{pad}}}")

            continue

        if t == "WhileStmt":
            print(f"{pad}While {print_expr(node.condition)}:")
            print(f"{pad}{{")
            print_ast(node.body, indent + 1)
            print(f"{pad}}}")
            continue

        if t == "StructDef":
            print(f"{pad}Struct {node.name}")
            print(f"{pad}{{")
            print_ast(node.fields, indent + 1)
            print(f"{pad}}}")
            continue

        if t == "ClassDef":
            base_str = f"({node.base})" if node.base else ""
            print(f"{pad}Class {node.name}{base_str}")
            print(f"{pad}{{")
            print_ast(node.own_fields, indent + 1)
            print_ast(node.methods, indent + 1)
            print(f"{pad}}}")
            continue

        print(f"{pad}<Unknown node {t}>")


class Parser:
    def __init__(self, importer=None, module_name=""):
        self.importer = importer or Importer()
        self.module_name = module_name

        self.line_number = 1
        self.current_line_number = 0
        self.current_indent = 0
        self.current_indent_col = 0
        self.ast = []
        self.indent_stack = [0]
        self.struct_defs = {}
        self.func_sigs = {}
        self.func_var_sigs = {}
        self.aliases = {}
        self.qfunc = {}
        self.qstruct = {}
        self.qclass = {}
        self.class_defs = {}
        self.class_ast = {}
        self.class_method_map = {}
        self.func_import_aliases = {}
        self.struct_import_aliases = {}
        self.class_import_aliases = {}
        self.auto_func_aliases = set()
        self.auto_struct_aliases = set()
        self.auto_class_aliases = set()
        self.module_aliases = {}
        self.comptime_values = {}
        self.lazy_imports = {}
        self.current_class = None
        self._infer_return = False
        self._inferred_ret = None
        self._pending_inferred = {}
        self._in_init = False
        self._in_struct = False
        self._in_class = False
        self._in_function = False
        self._in_comptime = False
        self._in_kerneldef = False
        self.return_type = None
        self.current_function = None

        self.scopes = []
        self.var_declared_stack = []
        self.modified_stack = []
        self.push_scope()
        self._for_seq = 0
        self._loop_depth = 0
    def give_error(self, msg, line_num=None, col=None):
        if line_num is None:
            line_num = getattr(self, '_error_line', None) or self.current_line_number or self.line_number

        source_line = None
        if line_num is not None and 0 <= line_num - 1 < len(self.original_lines):
            source_line = self.original_lines[line_num - 1]

        abort(
            msg,
            line=line_num,
            col=col,
            source_line=source_line,
        )

    def apply_indent(self, indent, dedent, col=None):
        if col is None:
            col = self.current_indent_col

        for _ in range(min(dedent, len(self.indent_stack) - 1)):
            self.indent_stack.pop()

        for _ in range(indent):
            self.indent_stack.append(col)

        if col != self.indent_stack[-1]:
            self.give_error("Inconsistent indentation column")

        self.current_indent = len(self.indent_stack) - 1

    def peek_line(self):
        if self.line_number > len(self.lexed_lines):
            return None
        return strip_indent_tokens(self.lexed_lines[self.line_number - 1])

    def peek_raw(self):
        if self.line_number > len(self.lexed_lines):
            return None
        return self.lexed_lines[self.line_number - 1]

    def line_col(self, raw):
        for tok in raw:
            if tok.type in (TokenType.INDENT, TokenType.DEDENT) and tok.value != None:
                    return tok.value
        return self.current_indent_col

    def read_line(self):
        raw = self.peek_raw()
        if raw is None:
            return None
        indent, dedent, cleaned = strip_indent_tokens(raw)
        col = self.line_col(raw)
        self.current_indent_col = col
        # Use actual physical line number (handles bracket-continued multi-line statements)
        phys = None
        if hasattr(self, 'lexed_line_phys') and 0 <= self.line_number - 1 < len(self.lexed_line_phys):
            phys = self.lexed_line_phys[self.line_number - 1]
        if cleaned:
            self.current_line_number = cleaned[0].line
        elif phys is not None:
            self.current_line_number = phys
        else:
            self.current_line_number = self.line_number
        self._error_line = None
        self.apply_indent(indent, dedent, col)
        self.current_line = cleaned
        self.line_number += 1
        return cleaned

    def next_nonempty_level(self):
        i = self.line_number
        while i <= len(self.lexed_lines):
            raw = self.lexed_lines[i - 1]
            if raw:
                indent, dedent, _ = strip_indent_tokens(raw)
                return self.line_level(indent, dedent)
            i += 1
        return None

    def line_level(self, indent, dedent):
        return self.current_indent + indent - dedent

    def line_is_within_body(self, indent, dedent, parent_indent):
        return self.line_level(indent, dedent) > parent_indent

    def parse_block(self, parent_indent):
        block = []
        self.push_scope()

        while True:
            peeked = self.peek_line()
            if peeked is None:
                break

            indent, dedent, cleaned = peeked

            if not cleaned:
                self.read_line()
                continue

            if not self.line_is_within_body(indent, dedent, parent_indent):
                break

            self.read_line()
            node = self.parse_line()
            if node is not None:
                if isinstance(node, list):
                    block.extend(node)
                else:
                    block.append(node)

        return block

    def pop_scope_merge(self):
        branch = self.scopes.pop()
        declared = self.var_declared_stack.pop()
        modified = self.modified_stack.pop()
        if self.scopes:
            self.scopes[-1].update(branch)
            self.var_declared_stack[-1].update(declared)
            self.modified_stack[-1].update(modified)

    def push_scope(self):
        self.scopes.append({})
        self.var_declared_stack.append({})
        self.modified_stack.append(set())

    def pop_scope(self):
        self.scopes.pop()
        self.var_declared_stack.pop()
        self.modified_stack.pop()

    def declare_var(self, name, type_):
        if name in self.scopes[-1]:
            self.give_error(f"Variable '{name}' already declared in this scope")
        self.scopes[-1][name] = type_
        self.var_declared_stack[-1][name] = type_

    def _narrow_var(self, name, expr_type, declared=None):
        if declared is None:
            declared = self.var_declared_stack[-1].get(name, expr_type)
        if (
            is_union_type(declared)
            and not is_union_type(expr_type)
            and expr_type in union_members(declared)
        ):
            self.scopes[-1][name] = expr_type
        else:
            self.scopes[-1][name] = declared

    def lookup_var(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        self.give_error(f"Unknown variable '{name}'")

    def _find_var(self, name):
        """Return a variable's type from any enclosing scope, or None."""
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def _snapshot_import_aliases(self):
        return (
            dict(self.func_import_aliases),
            dict(self.struct_import_aliases),
            dict(self.class_import_aliases),
            dict(self.module_aliases),
            dict(self.lazy_imports),
            set(self.auto_func_aliases),
            set(self.auto_struct_aliases),
            set(self.auto_class_aliases),
        )

    def _restore_import_aliases(self, snapshot, protected=()):
        (
            func_aliases,
            struct_aliases,
            class_aliases,
            module_aliases,
            lazy_imports,
            auto_func,
            auto_struct,
            auto_class,
        ) = snapshot
        protected = set(protected)

        def merge(current, saved):
            result = dict(saved)
            for name in protected:
                result.pop(name, None)
                if name in current:
                    result[name] = current[name]
            return result

        self.func_import_aliases = merge(self.func_import_aliases, func_aliases)
        self.struct_import_aliases = merge(self.struct_import_aliases, struct_aliases)
        self.class_import_aliases = merge(self.class_import_aliases, class_aliases)
        self.module_aliases = merge(self.module_aliases, module_aliases)
        self.lazy_imports = merge(self.lazy_imports, lazy_imports)
        self.auto_func_aliases = auto_func - protected
        self.auto_struct_aliases = auto_struct - protected
        self.auto_class_aliases = auto_class - protected

    def _lookup_declared(self, name):
        for stack in reversed(self.var_declared_stack):
            if name in stack:
                return stack[name]
        return None

    def parse_line(self):
        if not self.current_line:
            return None
        # Default error line to the statement's first token physical line
        self._error_line = self.current_line[0].line

        first = self.current_line[0].type

        if first in (
            TokenType.IMPORT,
            TokenType.FROM,
            TokenType.LAZYIMPORT,
            TokenType.LAZYFROM,
        ):
            return self.parse_import()

        if first in (TokenType.DEF, TokenType.PUREDEF, TokenType.KERNELDEF):
            if self._in_function:
                self.give_error("Nested function definitions are not allowed")
            if first == TokenType.KERNELDEF and self.current_class is not None:
                self.give_error("kerneldef is only allowed at module level")
            return self.parse_function()

        if first == TokenType.RETURN:
            return self.parse_return()
        if first == TokenType.BREAK:
            return self.parse_break()
        if first == TokenType.CONTINUE:
            return self.parse_continue()
        if first == TokenType.IDENT and len(self.current_line) > 1 and self.current_line[1].type == TokenType.COLON:
            return self.parse_variable_decl()
        if first == TokenType.IF:
            return self.parse_if()
        if first == TokenType.WHILE:
            return self.parse_while()
        if first == TokenType.FOR:
            return self.parse_for()
        if first == TokenType.THREAD:
            return self.parse_thread()
        if first == TokenType.COMPTIME:
            return self.parse_comptime()
        if first == TokenType.PYTHON:
            if len(self.current_line) > 1 and self.current_line[1].type in (TokenType.LBRACE, TokenType.STRING):
                return self.parse_python_expr()
            # Allow `python` to be used as a normal identifier/module name.
            tok = self.current_line[0]
            self.current_line[0] = Token(TokenType.IDENT, tok.value or "python", tok.line, tok.col)
            first = TokenType.IDENT
        if first == TokenType.STRUCT:
            return self.parse_struct()
        if first == TokenType.CLASS:
            return self.parse_class()

        if first == TokenType.ELSE:
            return self.parse_else_error()

        if first == TokenType.ELIF:
            return self.parse_elif_error()
        if first == TokenType.IDENT and len(self.current_line) > 1 and self.current_line[1].type in (
                TokenType.PLUS_ASSIGN,
                TokenType.MINUS_ASSIGN,
                TokenType.MUL_ASSIGN,
                TokenType.DIV_ASSIGN,
                TokenType.MOD_ASSIGN,
                TokenType.FLOORDIV_ASSIGN):
                return self.parse_augmented_assign()

        if (
            first == TokenType.IDENT
            and self.current_line[0].value == "self"
            and len(self.current_line) > 3
            and self.current_line[1].type == TokenType.DOT
            and self.current_line[2].type == TokenType.IDENT
            and self.current_line[3].type == TokenType.COLON
        ):
            return self.parse_self_field_decl()

        if (
            first == TokenType.IDENT
            and len(self.current_line) > 4
            and self.current_line[1].type == TokenType.DOT
            and self.current_line[2].type == TokenType.IDENT
            and self.current_line[3].type == TokenType.ASSIGN
        ):
            return self.parse_field_assign()

        if (
            first == TokenType.IDENT
            and len(self.current_line) > 1
            and self.current_line[1].type == TokenType.ASSIGN
        ):
            return self.parse_assign()

        if first == TokenType.IDENT and self._is_method_call_stmt():
            expr = self.parse_expr(self.current_line)
            self.detect_expr_type(expr)
            return ExprStmt(expr)

        if first == TokenType.IDENT and len(self.current_line) > 2 and self.current_line[1].type == TokenType.LBRACKET:
            return self.parse_index_assign()

        if (
            first == TokenType.IDENT
            and len(self.current_line) > 4
            and self.current_line[1].type == TokenType.DOT
            and self.current_line[2].type == TokenType.IDENT
            and self.current_line[3].type == TokenType.LBRACKET
        ):
            return self.parse_field_index_assign()

        if first == TokenType.IDENT and len(self.current_line) > 1:
            second = self.current_line[1].type
            is_call = second == TokenType.LPAREN
            is_qualified_call = (
                second == TokenType.DOT
                and len(self.current_line) > 3
                and self.current_line[2].type == TokenType.IDENT
                and self.current_line[3].type == TokenType.LPAREN
            )
            if is_call or is_qualified_call:
                expr = self.parse_expr(self.current_line)
                self.detect_expr_type(expr)
                return ExprStmt(expr)

        if first == TokenType.IDENT:
            depth = 0
            assign_idx = None
            for k in range(1, len(self.current_line)):
                tok = self.current_line[k]
                if tok.type in (TokenType.LBRACKET, TokenType.LPAREN):
                    depth += 1
                elif tok.type in (TokenType.RBRACKET, TokenType.RPAREN):
                    depth -= 1
                elif tok.type == TokenType.ASSIGN and depth == 0:
                    assign_idx = k
                    break
            if assign_idx is not None:
                return self.parse_index_assign()

        self.give_error("What for random things where you doing there")

    def qualify(self, name):
        return f"{self.module_name}.{name}" if self.module_name else name

    def _load_module(self, module_path):
        try:
            return self.importer.load(module_path)
        except ImporterError as e:
            self.give_error(str(e))

    def _copy_class_recursive(self, qmember, mod):
        if qmember in self.class_defs:
            return
        self.class_defs[qmember] = mod.class_defs[qmember]
        self.class_ast[qmember] = mod.class_ast[qmember]
        self.class_method_map[qmember] = mod.class_method_map[qmember]
        for method_name, func_name in mod.class_method_map[qmember].items():
            self.func_sigs[func_name] = mod.func_sigs[func_name]
            self.func_var_sigs[func_name] = mod.func_var_sigs.get(func_name, (None, None))
        base = mod.class_ast[qmember].base
        if base is not None:
            self._copy_class_recursive(base, mod)

    def bind_import(self, mod, module_path, name, bound):
        qmember = f"{module_path}.{name}" if module_path else name

        if name in mod.func_exports:
            self.func_import_aliases[bound] = qmember
            self.auto_func_aliases.discard(bound)
            self.func_sigs[qmember] = mod.func_sigs[qmember]
            self.func_var_sigs[qmember] = mod.func_var_sigs.get(qmember, (None, None))
        elif name in mod.struct_exports:
            self.struct_import_aliases[bound] = qmember
            self.auto_struct_aliases.discard(bound)
            self.struct_defs[qmember] = mod.struct_defs[qmember]
        elif name in mod.class_exports:
            self.class_import_aliases[bound] = qmember
            self.auto_class_aliases.discard(bound)
            self._copy_class_recursive(qmember, mod)
        elif name in mod.var_exports:
            self.give_error(
                f"Cannot import variable '{name}' from module '{module_path}'"
                f" (only functions and structs can be imported)"
            )
        else:
            self.give_error(f"Module '{module_path}' has no member '{name}'")

    def handle_import_module(self, module_path, bound, lazy):
        self.module_aliases[bound] = module_path
        # Also register the top-level module name for convenience
        # so both `import python as py` and `python.set_venv()` work
        top_level = module_path.split('.')[0]
        if top_level not in self.module_aliases:
            self.module_aliases[top_level] = module_path
        if not lazy:
            self._load_module(module_path)

    def handle_from_import(self, module_path, names, lazy):
        if lazy:
            for name, alias in names:
                bound = alias or name
                self.lazy_imports[bound] = (module_path, name)
            return

        mod = self._load_module(module_path)
        for name, alias in names:
            bound = alias or name
            self.bind_import(mod, module_path, name, bound)

    def _split_call_args(self, ts, start):
        """Split a call's tokens into positional, *args, **kwargs and keyword parts."""
        positional = []
        star_args = []
        star_kwargs = []
        kwargs = []
        segments = []

        depth = 0
        current = []
        j = start
        while j < len(ts):
            tok = ts[j]
            if tok.type in (TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE):
                depth += 1
                current.append(tok)
            elif tok.type == TokenType.RPAREN:
                if depth == 0:
                    break
                depth -= 1
                current.append(tok)
            elif tok.type in (TokenType.RBRACKET, TokenType.RBRACE):
                depth -= 1
                current.append(tok)
            elif tok.type == TokenType.COMMA and depth == 0:
                if current:
                    segments.append(current)
                current = []
            else:
                current.append(tok)
            j += 1
        if current:
            segments.append(current)

        for segment in segments:
            if len(segment) >= 2 and segment[0].type == TokenType.POWER:
                star_kwargs.append(self.parse_expr(segment[1:]))
            elif len(segment) >= 2 and segment[0].type == TokenType.MUL:
                star_args.append(self.parse_expr(segment[1:]))
            elif (
                len(segment) >= 3
                and segment[0].type == TokenType.IDENT
                and segment[1].type == TokenType.ASSIGN
            ):
                kwargs.append((segment[0].value, self.parse_expr(segment[2:])))
            else:
                positional.append(self.parse_expr(segment))

        return positional, star_args, star_kwargs, kwargs

    def parse_import(self):
        tokens = self.current_line
        first = tokens[0].type
        lazy = first in (TokenType.LAZYIMPORT, TokenType.LAZYFROM)
        is_from = first in (TokenType.FROM, TokenType.LAZYFROM)

        if len(tokens) < 2:
            self.give_error("Invalid import statement")

        def _ident_like(tok):
            return tok.type in (TokenType.IDENT, TokenType.PYTHON)

        i = 1
        parts = []
        if not _ident_like(tokens[i]):
            self.give_error("Expected module name in import")
        parts.append(tokens[i].value)
        i += 1

        while i < len(tokens) and tokens[i].type == TokenType.DOT:
            i += 1
            if i >= len(tokens) or not _ident_like(tokens[i]):
                self.give_error("Expected module name after '.'")
            parts.append(tokens[i].value)
            i += 1

        module_path = ".".join(parts)

        if is_from:
            if i >= len(tokens) or tokens[i].type != TokenType.IMPORT:
                self.give_error("Expected 'import' after module name")

            i += 1
            names = []
            while i < len(tokens):
                if tokens[i].type == TokenType.MUL:
                    self.give_error("Wildcard imports (*) are not allowed")
                if tokens[i].type != TokenType.IDENT:
                    self.give_error("Expected name to import")
                name = tokens[i].value
                i += 1

                alias = None
                if i < len(tokens) and tokens[i].type == TokenType.AS:
                    i += 1
                    if i >= len(tokens) or tokens[i].type != TokenType.IDENT:
                        self.give_error("Expected alias name after 'as'")
                    alias = tokens[i].value
                    i += 1

                names.append((name, alias))

                if i < len(tokens):
                    if tokens[i].type != TokenType.COMMA:
                        self.give_error("Unexpected token in import statement")
                    i += 1
                    if i >= len(tokens):
                        self.give_error("Trailing comma in import is not allowed")

            if not names:
                self.give_error("Expected at least one name to import")

            self.handle_from_import(module_path, names, lazy)
            return ImportStmt(module_path, names, lazy, True)

        bound = parts[0]
        if i < len(tokens):
            if tokens[i].type != TokenType.AS:
                self.give_error("Unexpected token after module name")
            i += 1
            if i >= len(tokens) or tokens[i].type != TokenType.IDENT:
                self.give_error("Expected alias name after 'as'")
            bound = tokens[i].value
            i += 1

        if i < len(tokens):
            self.give_error("Unexpected token at end of import statement")

        self.handle_import_module(module_path, bound, lazy)
        return ImportStmt(module_path, [(None, bound)], lazy, False)

    def resolve_func_name(self, name):
        if name in self.qfunc:
            return self.qfunc[name]
        if name in self.func_import_aliases and name not in self.auto_func_aliases:
            return self.func_import_aliases[name]
        if name in self.lazy_imports:
            module_path, member = self.lazy_imports[name]
            mod = self._load_module(module_path)
            qmember = f"{module_path}.{member}" if module_path else member

            if member in mod.func_exports:
                self.func_import_aliases[name] = qmember
                self.auto_func_aliases.discard(name)
                self.func_sigs[qmember] = mod.func_sigs[qmember]
                self.func_var_sigs[qmember] = mod.func_var_sigs.get(qmember, (None, None))
                del self.lazy_imports[name]
                return qmember
            if member in mod.struct_exports:
                self.give_error(f"'{name}' is a type, not a function")
            self.give_error(f"Module '{module_path}' has no member '{member}'")
        if name in self.func_import_aliases:
            return self.func_import_aliases[name]
        return name

    def resolve_type(self, name, strict=True):
        if name in self.qclass:
            return self.qclass[name]
        if name in self.class_import_aliases and name not in self.auto_class_aliases:
            return self.class_import_aliases[name]
        if name in self.qstruct:
            return self.qstruct[name]
        if name in self.struct_import_aliases and name not in self.auto_struct_aliases:
            return self.struct_import_aliases[name]
        if name in self.lazy_imports:
            module_path, member = self.lazy_imports[name]
            mod = self._load_module(module_path)
            qmember = f"{module_path}.{member}" if module_path else member

            if member in mod.struct_exports:
                self.struct_import_aliases[name] = qmember
                self.auto_struct_aliases.discard(name)
                self.struct_defs[qmember] = mod.struct_defs[qmember]
                del self.lazy_imports[name]
                return qmember
            if member in mod.class_exports:
                self.class_import_aliases[name] = qmember
                self.auto_class_aliases.discard(name)
                self._copy_class_recursive(qmember, mod)
                del self.lazy_imports[name]
                return qmember
            if member in mod.func_exports:
                if strict:
                    self.give_error(f"'{name}' is a function, not a type")
                return name
            self.give_error(f"Module '{module_path}' has no member '{member}'")

        if name in self.class_import_aliases:
            return self.class_import_aliases[name]
        if name in self.struct_import_aliases:
            return self.struct_import_aliases[name]
        if "." in name:
            # If the qualified name is already a known struct/class, return it directly
            if name in self.struct_defs or name in self.class_defs:
                return name
            segments = name.split(".")
            if segments[0] in self.module_aliases:
                qname, kind = self.resolve_qualified(segments)
                if kind in ("struct", "class"):
                    return qname
                if strict:
                    self.give_error(f"'{name}' is a function, not a type")
                return name
        return name

    def parse_type_token(self, tok, ctx):
        if tok is None:
            self.give_error(f"Expected a type in {ctx}")
        if tok.type == TokenType.TYPE:
            return tok.value
        if tok.type == TokenType.IDENT:
            resolved = self.resolve_type(tok.value)
            if resolved in self.struct_defs or resolved in self.class_defs:
                return resolved
            self.give_error(f"Unknown type '{tok.value}' in {ctx}")
        self.give_error(f"Expected a type in {ctx}")

    def _parse_type_atom(self, tokens, ctx, start=0):
        """Parse a single (non-union) type starting at ``tokens[start]``.

        Returns ``(type_str, next_index)``. Supports primitives, dotted
        struct names, ``List[T]`` and ``Dict[K,V]``.
        """
        if start >= len(tokens):
            self.give_error(f"Expected a type in {ctx}")

        tok = tokens[start]

        if tok.type == TokenType.IDENT and tok.value == "List":
            if start + 1 >= len(tokens) or tokens[start + 1].type != TokenType.LBRACKET:
                self.give_error("Expected '[' after 'List' in type")

            depth = 0
            end = None
            for k in range(start + 1, len(tokens)):
                if tokens[k].type == TokenType.LBRACKET:
                    depth += 1
                elif tokens[k].type == TokenType.RBRACKET:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '[' in type")

            elem_type, _ = self.parse_type_from_tokens(
                tokens[start + 2:end], ctx, 0, allow_union=True
            )
            if elem_type is not None and is_group(elem_type):
                self.give_error(
                    f"List element type cannot be a type group in {ctx}"
                )
            return f"List[{elem_type}]", end + 1

        simd_open = None
        simd_close = None
        if tok.type == TokenType.IDENT and tok.value in ("SIMD", "simd"):
            if start + 1 >= len(tokens):
                self.give_error("Expected '[' after 'SIMD' in type")
            if tokens[start + 1].type == TokenType.LBRACKET:
                simd_open, simd_close = TokenType.LBRACKET, TokenType.RBRACKET
            elif tok.value == "simd" and tokens[start + 1].type == TokenType.LT:
                # Legacy ``simd<T, N>`` spelling is accepted as an alias.
                simd_open, simd_close = TokenType.LT, TokenType.GT
            else:
                self.give_error("Expected '[' after 'SIMD' in type")

            depth = 0
            end = None
            for k in range(start + 1, len(tokens)):
                if tokens[k].type == simd_open:
                    depth += 1
                elif tokens[k].type == simd_close:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '[' in SIMD type")

            inner_tokens = tokens[start + 2:end]
            comma_idx = None
            depth = 0
            for ci, ct in enumerate(inner_tokens):
                if ct.type in (TokenType.LBRACKET, TokenType.LT):
                    depth += 1
                elif ct.type in (TokenType.RBRACKET, TokenType.GT):
                    depth -= 1
                elif ct.type == TokenType.COMMA and depth == 0:
                    comma_idx = ci
                    break
            if comma_idx is None:
                self.give_error("SIMD type requires two parameters: SIMD[Type, Length]")

            elem_type, _ = self.parse_type_from_tokens(
                inner_tokens[:comma_idx], ctx, 0, allow_union=True
            )
            size_tokens = inner_tokens[comma_idx + 1:]
            if len(size_tokens) != 1 or size_tokens[0].type != TokenType.NUMBER:
                self.give_error("SIMD length must be a positive integer literal")
            try:
                size = int(size_tokens[0].value)
            except (TypeError, ValueError):
                self.give_error("SIMD length must be a positive integer literal")
            if size <= 0:
                self.give_error("SIMD length must be positive")

            allowed = (
                elem_type in ALL_INT_TYPES
                or elem_type in FLOAT_TYPES
                or is_simd_type(elem_type)
                or elem_type == "Bool"
            )
            if not allowed:
                self.give_error(
                    f"SIMD element type must be SIMD, an integer, a float, or Bool, "
                    f"got '{elem_type}'"
                )
            return f"SIMD[{elem_type},{size}]", end + 1

        simdmatrix_open = None
        simdmatrix_close = None
        if tok.type == TokenType.IDENT and tok.value == "SIMDMatrix":
            if start + 1 >= len(tokens):
                self.give_error("Expected '[' after 'SIMDMatrix' in type")
            if tokens[start + 1].type == TokenType.LBRACKET:
                simdmatrix_open, simdmatrix_close = TokenType.LBRACKET, TokenType.RBRACKET
            else:
                self.give_error("Expected '[' after 'SIMDMatrix' in type")

            depth = 0
            end = None
            for k in range(start + 1, len(tokens)):
                if tokens[k].type == simdmatrix_open:
                    depth += 1
                elif tokens[k].type == simdmatrix_close:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '[' in SIMDMatrix type")

            inner_tokens = tokens[start + 2:end]
            # SIMDMatrix has 3 parameters: element type, vector width, row count
            comma_indices = []
            depth = 0
            for ci, ct in enumerate(inner_tokens):
                if ct.type in (TokenType.LBRACKET, TokenType.LT):
                    depth += 1
                elif ct.type in (TokenType.RBRACKET, TokenType.GT):
                    depth -= 1
                elif ct.type == TokenType.COMMA and depth == 0:
                    comma_indices.append(ci)
            if len(comma_indices) != 2:
                self.give_error("SIMDMatrix type requires three parameters: SIMDMatrix[ElementType, VectorWidth, RowCount]")

            elem_type, _ = self.parse_type_from_tokens(
                inner_tokens[:comma_indices[0]], ctx, 0, allow_union=True
            )
            width_tokens = inner_tokens[comma_indices[0] + 1:comma_indices[1]]
            if len(width_tokens) != 1 or width_tokens[0].type != TokenType.NUMBER:
                self.give_error("SIMDMatrix vector width must be a positive integer literal")
            try:
                vector_width = int(width_tokens[0].value)
            except (TypeError, ValueError):
                self.give_error("SIMDMatrix vector width must be a positive integer literal")
            if vector_width <= 0:
                self.give_error("SIMDMatrix vector width must be positive")

            row_tokens = inner_tokens[comma_indices[1] + 1:]
            if len(row_tokens) != 1 or row_tokens[0].type != TokenType.NUMBER:
                self.give_error("SIMDMatrix row count must be a positive integer literal")
            try:
                row_count = int(row_tokens[0].value)
            except (TypeError, ValueError):
                self.give_error("SIMDMatrix row count must be a positive integer literal")
            if row_count <= 0:
                self.give_error("SIMDMatrix row count must be positive")

            # Validate element type
            allowed = (
                elem_type in ALL_INT_TYPES
                or elem_type in FLOAT_TYPES
                or elem_type == "Bool"
            )
            if not allowed:
                self.give_error(
                    f"SIMDMatrix element type must be an integer, float, or Bool, "
                    f"got '{elem_type}'"
                )
            # Validate vector width is power of 2 and reasonable
            if vector_width & (vector_width - 1) != 0:
                self.give_error("SIMDMatrix vector width must be a power of 2")
            if vector_width > 64:
                self.give_error("SIMDMatrix vector width cannot exceed 64")

            return f"SIMDMatrix[{elem_type},{vector_width},{row_count}]", end + 1

        if tok.type == TokenType.IDENT and tok.value == "Dict":
            if start + 1 >= len(tokens) or tokens[start + 1].type != TokenType.LBRACKET:
                self.give_error("Expected '[' after 'Dict' in type")

            depth = 0
            end = None
            for k in range(start + 1, len(tokens)):
                if tokens[k].type == TokenType.LBRACKET:
                    depth += 1
                elif tokens[k].type == TokenType.RBRACKET:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '[' in type")

            inner_tokens = tokens[start + 2:end]
            comma_idx = None
            depth = 0
            for ci, ct in enumerate(inner_tokens):
                if ct.type == TokenType.LBRACKET:
                    depth += 1
                elif ct.type == TokenType.RBRACKET:
                    depth -= 1
                elif ct.type == TokenType.COMMA and depth == 0:
                    comma_idx = ci
                    break
            if comma_idx is None:
                self.give_error("Dict type requires two type parameters: Dict[K, V]")

            key_type, _ = self.parse_type_from_tokens(
                inner_tokens[:comma_idx], ctx, 0, allow_union=True
            )
            val_type, _ = self.parse_type_from_tokens(
                inner_tokens[comma_idx + 1:], ctx, 0, allow_union=True
            )
            if is_group(key_type):
                self.give_error(
                    f"Dict key type cannot be a type group in {ctx}"
                )
            if is_group(val_type):
                self.give_error(
                    f"Dict value type cannot be a type group in {ctx}"
                )
            return f"Dict[{key_type},{val_type}]", end + 1

        if tok.type == TokenType.TYPE:
            return tok.value, start + 1

        if tok.type == TokenType.IDENT:
            parts = [tok.value]
            i = start + 1
            while (
                i + 1 < len(tokens)
                and tokens[i].type == TokenType.DOT
                and tokens[i + 1].type == TokenType.IDENT
            ):
                parts.append(tokens[i + 1].value)
                i += 2
            resolved = self.resolve_type(".".join(parts))
            if resolved in self.struct_defs or resolved in self.class_defs:
                return resolved, i
            self.give_error(f"Unknown type '{'.'.join(parts)}' in {ctx}")

        self.give_error(f"Expected a type in {ctx}")

    def _normalize_union(self, members, ctx):
        if not members:
            self.give_error(f"Expected a type in {ctx}")
        seen = set()
        result = []
        for m in members:
            if m in seen:
                continue
            if not self._is_valid_type(m):
                self.give_error(f"Unknown type '{m}' in {ctx}")
            seen.add(m)
            result.append(m)
        result.sort()
        return result

    def parse_type_from_tokens(self, tokens, ctx, start=0, allow_union=True):
        """Parse a type starting at ``tokens[start]``.

        Returns ``(type_str, next_index)``. Supports primitives, dotted
        struct names, ``List[T]`` and type groups/unions like ``Int | Float``.
        """
        if start >= len(tokens):
            self.give_error(f"Expected a type in {ctx}")

        members = []

        while True:
            atom, next_idx = self._parse_type_atom(tokens, ctx, start)

            if is_group(atom):
                members.extend(group_members(atom))
            elif is_union_type(atom):
                members.extend(union_members(atom))
            else:
                members.append(atom)

            if (
                next_idx < len(tokens)
                and tokens[next_idx].type == TokenType.PIPE
            ):
                if not allow_union:
                    self.give_error("Union types are not allowed here")
                start = next_idx + 1
                if start >= len(tokens):
                    self.give_error(f"Expected a type after '|' in {ctx}")
                continue

            break

        members = self._normalize_union(members, ctx)

        if len(members) == 1:
            return members[0], next_idx

        return union_str(members), next_idx

    def import_member(self, module_path, member):
        mod = self._load_module(module_path)
        qmember = f"{module_path}.{member}" if module_path else member

        if member in mod.func_exports:
            self.func_sigs[qmember] = mod.func_sigs[qmember]
            self.func_var_sigs[qmember] = mod.func_var_sigs.get(qmember, (None, None))
            return qmember, "func"
        if member in mod.struct_exports:
            self.struct_defs[qmember] = mod.struct_defs[qmember]
            return qmember, "struct"
        if member in mod.class_exports:
            self._copy_class_recursive(qmember, mod)
            return qmember, "class"
        if member in mod.var_exports:
            self.give_error(
                f"Module '{module_path}' has no function or type '{member}'"
            )
        self.give_error(f"Module '{module_path}' has no member '{member}'")

    def resolve_qualified(self, parts):
        bound = parts[0]
        if bound not in self.module_aliases:
            self.give_error(f"Module '{bound}' is not imported")

        base = self.module_aliases[bound]
        base_segments = base.split(".")
        member = parts[-1]

        full_segments = base_segments[:]
        if parts[0] == base_segments[0]:
            # In an unaliased import the leading segments repeat the base
            # path (``import std.math`` then ``std.math.f()``).  An alias
            # replaces that prefix, so its following segments are real
            # submodule names and must be kept (``import lib as l`` then
            # ``l.lib.f()`` addresses ``lib.lib.f``).
            for segment in parts[1:-1]:
                if full_segments and full_segments[-1] == segment:
                    continue
                full_segments.append(segment)
        else:
            full_segments.extend(parts[1:-1])

        usage_path = ".".join(full_segments)
        return self.import_member(usage_path, member)

    def parse(self, code: str):
        self.original_lines = code.splitlines()
        try:
            lexed = lex_lines(code)
        except SyntaxError as e:
            line_num = None
            col = None
            m = re.match(r"^(.*) at line (\d+), col (\d+)$", str(e))
            if m:
                line_num = int(m.group(2))
                col = int(m.group(3))
                self.give_error(f"Lexical error: {m.group(1)}", line_num=line_num, col=col)
        # Support new (tokens, physical_line) format and old format
        if lexed and isinstance(lexed[0], tuple):
            self.lexed_lines = [t for t, _ in lexed]
            self.lexed_line_phys = [ln for _, ln in lexed]
        else:
            self.lexed_lines = lexed
            self.lexed_line_phys = list(range(1, len(lexed) + 1))

        if not self.module_name:
            self._auto_import_stdlib()

        while self.line_number <= len(self.lexed_lines):
            self.read_line()
            node = self.parse_line()
            if node is not None:
                if isinstance(node, list):
                    self.ast.extend(node)
                else:
                    self.ast.append(node)

        return self.ast

    def _auto_import_stdlib(self):

        if not self.importer or self.importer.find_source("std") is None:
            return
        mod = self._load_module("std")
        for name in sorted(mod.func_exports):
            qname = f"std.{name}"
            self.func_import_aliases[name] = qname
            self.auto_func_aliases.add(name)
            self.func_sigs[qname] = mod.func_sigs[qname]
            self.func_var_sigs[qname] = mod.func_var_sigs.get(qname, (None, None))
        for name in sorted(mod.struct_exports):
            qname = f"std.{name}"
            self.struct_import_aliases[name] = qname
            self.auto_struct_aliases.add(name)
            self.struct_defs[qname] = mod.struct_defs[qname]
        for name in sorted(mod.class_exports):
            qname = f"std.{name}"
            self.class_import_aliases[name] = qname
            self.auto_class_aliases.add(name)
            self._copy_class_recursive(qname, mod)
    def parse_struct(self):
        if self.return_type is not None:
            self.give_error("Struct must be declared at the top level")

        tokens = self.current_line

        if len(tokens) < 2:
            self.give_error("Struct must have a name")

        name = tokens[1].value
        qname = self.qualify(name)
        self.qstruct[name] = qname
        parent_indent = self.current_indent

        self._in_struct = True
        fields = []
        self.push_scope()

        while True:
            peeked = self.peek_line()
            if peeked is None:
                break

            indent, dedent, cleaned = peeked

            if not cleaned:
                level = self.next_nonempty_level()
                if level is not None and level > parent_indent:
                    self.give_error("Struct body may only contain variable declarations", self.line_number)
                self.read_line()
                continue

            if not self.line_is_within_body(indent, dedent, parent_indent):
                break

            self.read_line()

            if cleaned[0].type == TokenType.IDENT and len(cleaned) > 1 and cleaned[1].type == TokenType.COLON:
                fields.append(self.parse_variable_decl(allow_union=False))
            else:
                self.give_error("Struct body may only contain variable declarations")

        self._in_struct = False
        self.pop_scope()
        self.struct_defs[qname] = fields

        return StructDef(qname, fields)

    def parse_class(self):
        if self.return_type is not None:
            self.give_error("Class must be declared at the top level")

        tokens = self.current_line

        if len(tokens) < 2:
            self.give_error("Class must have a name")

        name = tokens[1].value
        qname = self.qualify(name)
        self.qclass[name] = qname

        base = None
        i = 2
        if i < len(tokens) and tokens[i].type == TokenType.LPAREN:
            if (
                i + 2 >= len(tokens)
                or tokens[i + 1].type != TokenType.IDENT
                or tokens[i + 2].type != TokenType.RPAREN
            ):
                self.give_error("Expected a single base class name in parentheses")
            base_q = self.resolve_type(tokens[i + 1].value)
            if base_q not in self.class_defs:
                self.give_error(f"Unknown base class '{tokens[i + 1].value}'")
            base = base_q
            i += 3

        if i < len(tokens) and tokens[i].type == TokenType.COLON:
            i += 1
        if i < len(tokens):
            self.give_error("Unexpected token in class declaration")

        parent_indent = self.current_indent

        own_fields = self._scan_class_fields(qname, base, parent_indent)

        inherited = []
        if base is not None:
            inherited = self._fields_of(base)

        for inherited_field in inherited:
            if inherited_field.name in own_fields:
                self.give_error(
                    f"Class '{name}' redefines inherited field '{inherited_field.name}'"
                )

        flattened = inherited + list(own_fields.values())
        self.class_defs[qname] = flattened
        self.class_ast[qname] = ClassDef(
            qname, base, flattened, [], list(own_fields.values())
        )

        methods = []
        self.push_scope()
        self.current_class = qname

        while True:
            peeked = self.peek_line()
            if peeked is None:
                break

            indent, dedent, cleaned = peeked

            if not cleaned:
                level = self.next_nonempty_level()
                if level is not None and level <= parent_indent:
                    break
                self.read_line()
                continue

            if not self.line_is_within_body(indent, dedent, parent_indent):
                break

            self.read_line()

            if cleaned[0].type in (TokenType.DEF, TokenType.PUREDEF):
                methods.append(self.parse_method())
            elif (
                len(cleaned) >= 2
                and cleaned[0].type == TokenType.IDENT
                and cleaned[1].type == TokenType.COLON
            ) or (
                len(cleaned) >= 4
                and cleaned[0].value == "self"
                and cleaned[1].type == TokenType.DOT
                and cleaned[2].type == TokenType.IDENT
                and cleaned[3].type == TokenType.COLON
            ):
                continue
            else:
                self.parse_line()

        self.pop_scope()
        self.current_class = None

        node = ClassDef(qname, base, flattened, methods, list(own_fields.values()))
        self.class_ast[qname] = node

        return node

    def _scan_class_fields(self, qname, base, parent_indent):
        own_fields = {}
        i = self.line_number
        level = parent_indent
        while i <= len(self.lexed_lines):
            raw = self.lexed_lines[i - 1]
            if not raw:
                i += 1
                continue
            indent, dedent, cleaned = strip_indent_tokens(raw)
            level += indent - dedent
            if not cleaned:
                i += 1
                continue
            if level <= parent_indent:
                break
            if (
                len(cleaned) >= 4
                and cleaned[0].type == TokenType.IDENT
                and cleaned[0].value == "self"
                and cleaned[1].type == TokenType.DOT
                and cleaned[2].type == TokenType.IDENT
                and cleaned[3].type == TokenType.COLON
            ):
                fname = cleaned[2].value
                ftype, _ = self.parse_type_from_tokens(
                    cleaned, "class field declaration", 4, allow_union=False
                )
                if (
                    fname in own_fields
                    and own_fields[fname].var_type != ftype
                ):
                    self.give_error(
                        f"Field '{fname}' declared with conflicting types "
                        f"in class '{qname}'"
                    )
                own_fields[fname] = VarDecl(fname, ftype, None)
            elif (
                level == parent_indent + 1
                and cleaned[0].type == TokenType.IDENT
                and len(cleaned) > 1
                and cleaned[1].type == TokenType.COLON
            ):
                fname = cleaned[0].value
                ftype, next_idx = self.parse_type_from_tokens(
                    cleaned, "class field declaration", 2, allow_union=False
                )
                if (
                    next_idx < len(cleaned)
                    and cleaned[next_idx].type == TokenType.ASSIGN
                ):
                    self.give_error(
                        f"Class field '{fname}' cannot have an initializer "
                        f"at class body level"
                    )
                if fname in own_fields:
                    self.give_error(f"Duplicate field '{fname}' in class '{qname}'")
                own_fields[fname] = VarDecl(fname, ftype, None)
            i += 1
        return own_fields

    def parse_method(self):
        tokens = self.current_line
        is_pure = tokens[0].type == TokenType.PUREDEF

        if len(tokens) < 4:
            self.give_error("Invalid method definition")

        parent_indent = self.current_indent
        method_name = tokens[1].value
        func_name = f"{self.current_class}.{method_name}"
        is_init = method_name == "__init__"

        params = []
        var_arg = None
        kw_arg = None
        seen_variadic = False
        seen_kw = False
        i = 3
        seen_self = False

        while i < len(tokens) and tokens[i].type != TokenType.RPAREN:
            kind = "fixed"
            if tokens[i].type == TokenType.MUL:
                kind = "var"
                i += 1
            elif tokens[i].type == TokenType.POWER:
                kind = "kw"
                i += 1

            if kind == "fixed" and seen_variadic:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind == "var" and seen_variadic:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind == "kw" and seen_kw:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind != "fixed":
                seen_variadic = True
            if kind == "kw":
                seen_kw = True

            if i >= len(tokens) or tokens[i].type != TokenType.IDENT:
                if params or seen_self or var_arg is not None or kw_arg is not None:
                    self.give_error("Expected ')' after parameters")
                self.give_error("Expected parameter name")
            param_name = tokens[i].value
            i += 1

            if not seen_self and kind == "fixed" and param_name == "self":
                seen_self = True
                if i < len(tokens) and tokens[i].type == TokenType.COLON:
                    i += 1
                    param_type, i = self.parse_type_from_tokens(
                        tokens, "method signature", i
                    )
                elif i < len(tokens) and tokens[i].type == TokenType.IDENT:
                    param_type, i = self.parse_type_from_tokens(
                        tokens, "method signature", i
                    )
                else:
                    self.give_error("Expected ':' after 'self'")
            else:
                if i >= len(tokens) or tokens[i].type != TokenType.COLON:
                    self.give_error("Expected ':' after parameter name")
                i += 1
                param_type, i = self.parse_type_from_tokens(
                    tokens, "method signature", i
                )

            default = None
            if i < len(tokens) and tokens[i].type == TokenType.ASSIGN:
                if kind != "fixed":
                    self.give_error(f"Variadic parameter '{param_name}' cannot have a default value")
                i += 1
                default_tokens = []
                depth = 0
                while i < len(tokens):
                    tok = tokens[i]
                    if depth == 0 and tok.type in (
                        TokenType.COMMA,
                        TokenType.RPAREN,
                    ):
                        break
                    if tok.type in (TokenType.LBRACKET, TokenType.LPAREN):
                        depth += 1
                    elif tok.type in (TokenType.RBRACKET, TokenType.RPAREN):
                        depth -= 1
                    default_tokens.append(tok)
                    i += 1
                if not default_tokens:
                    self.give_error("Expected default value after '='")
                default = self.parse_expr(default_tokens)

            if kind == "fixed":
                params.append((param_name, param_type, default))
            else:
                spec = self._make_variadic_spec(kind, param_name, param_type)
                if kind == "var":
                    var_arg = spec
                else:
                    kw_arg = spec

            if i < len(tokens) and tokens[i].type == TokenType.COMMA:
                i += 1
                if i < len(tokens) and tokens[i].type == TokenType.RPAREN:
                    self.give_error("Trailing comma in parameter list is not allowed")

        if i >= len(tokens) or tokens[i].type != TokenType.RPAREN:
            self.give_error("Expected ')' after parameters")
        i += 1

        if is_init and i < len(tokens) and tokens[i].type == TokenType.ARROW:
            self.give_error("'__init__' cannot have a return type")

        return_type = None
        if i < len(tokens):
            if tokens[i].type == TokenType.ARROW:
                i += 1
                return_type, _ = self.parse_type_from_tokens(
                    tokens, "return type", i
                )
            elif tokens[i].type != TokenType.COLON:
                self.give_error("Expected '->' after ')'")

        params = [
            (pname, self.resolve_type(ptype), pdefault)
            for pname, ptype, pdefault in params
        ]
        if var_arg is not None:
            var_arg = (var_arg[0], self.resolve_type(var_arg[1]), var_arg[2])
        if kw_arg is not None:
            kw_arg = (kw_arg[0], self.resolve_type(kw_arg[1]), kw_arg[2])
        if return_type is not None:
            return_type = self.resolve_type(return_type)

        if not seen_self:
            self.give_error("Method must have a 'self' parameter")

        self_type = params[0][1]
        if self_type != self.current_class:
            self.give_error(
                f"'self' parameter of method '{method_name}' must be of type "
                f"'{self.current_class}'"
            )

        self._validate_params_defaults(params, func_name)
        self._append_variadic_params(params, var_arg, kw_arg)

        if is_init:
            return_type = self.current_class
        elif return_type is None:
            self._pending_inferred[func_name] = params

        if return_type is not None:
            self.func_sigs[func_name] = (params, return_type)
        self.func_var_sigs[func_name] = (var_arg, kw_arg)

        self.class_method_map.setdefault(self.current_class, {})[method_name] = func_name

        _prev_in_function = self._in_function
        self._in_function = True
        saved_aliases = self._snapshot_import_aliases()
        self.push_scope()
        for pname, ptype, _ in params:
            self.declare_var(pname, ptype)

        self._in_init = is_init
        if is_init:
            self.return_type = self.current_class
            self._infer_return = False
            self._inferred_ret = None
        else:
            self.return_type = return_type
            self._infer_return = return_type is None
            self._inferred_ret = None

        func_body = self.parse_block(parent_indent)

        self.pop_scope()  # body scope opened by parse_block
        self.pop_scope()  # parameter scope
        self._restore_import_aliases(saved_aliases, protected=set(saved_aliases[4]))
        self._in_function = _prev_in_function
        self.return_type = None
        self._in_init = False

        if is_init:
            func_body.append(ReturnStmt(self.current_class, VarExpr("self")))
            return_type = self.current_class
        elif self._infer_return:
            if self._inferred_ret is None:
                ret = "NoneType"
            else:
                ret = self._inferred_ret
            self._infer_return = False
            self._inferred_ret = None
            del self._pending_inferred[func_name]
            self.func_sigs[func_name] = (params, ret)
            return_type = ret
        else:
            if return_type != "NoneType" and not self.all_paths_return(func_body):
                self.give_error("Function must return a value on all code paths")

        if method_name == "__str__":
            if len(params) != 1:
                self.give_error("Method '__str__' must take only the 'self' parameter")
            if return_type not in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                self.give_error(
                    f"Method '__str__' must return a String, got {return_type}"
                )

        rule = DUNDER_RULES.get(method_name)
        if rule is not None:
            arity, expected_return, must_be_pure = rule
            if len(params) != arity:
                self.give_error(
                    f"Method '{method_name}' must take {arity - 1} parameter(s) "
                    f"besides 'self', got {len(params) - 1}"
                )
            if must_be_pure and not is_pure:
                self.give_error(
                    f"Method '{method_name}' must be declared with puredef "
                    f"so it cannot have side effects"
                )
            if expected_return == "same":
                expected_return = self.current_class
            if expected_return != "any" and return_type != expected_return:
                self.give_error(
                    f"Method '{method_name}' must return {expected_return}, "
                    f"got {return_type}"
                )
            if method_name in DUNDER_BINARY:
                operand_type = params[1][1]
                if operand_type != self.current_class:
                    self.give_error(
                        f"Method '{method_name}' operand must be "
                        f"{self.current_class}, got {operand_type}"
                    )

        return FunctionDef(func_name, params, return_type, func_body, is_pure,
                           var_arg, kw_arg)

    def _validate_params_defaults(self, params, func_name):
        seen_default = False
        for pname, _, pdefault in params:
            if pdefault is not None:
                seen_default = True
            elif seen_default:
                self.give_error(
                    f"Parameter '{pname}' without a default value cannot "
                    f"follow a parameter with a default value"
                )

        for pname, ptype, pdefault in params:
            if pdefault is None:
                continue
            if not self._is_const_expr(pdefault):
                self.give_error(
                    f"Default value for parameter '{pname}' must be a "
                    f"constant expression"
                )
            default_type = self.detect_expr_type(pdefault)
            if default_type != ptype:
                if (
                    self._is_const_int_expr(pdefault) and ptype in self._INT_TYPES
                ) or (
                    self._is_const_float_expr(pdefault) and ptype in self._FLOAT_TYPES
                ):
                    self._set_expr_type(pdefault, ptype)
                    self._check_literal_range(pdefault, ptype)
                else:
                    self.give_error(
                        f"Default value for parameter '{pname}' must have "
                        f"type {ptype}, got {default_type}"
                    )

    def parse_self_field_decl(self):
        tokens = self.current_line

        field = tokens[2].value
        i = 4
        ftype, i = self.parse_type_from_tokens(
            tokens, "self field declaration", i, allow_union=False
        )

        expr = None
        if i < len(tokens):
            if tokens[i].type != TokenType.ASSIGN:
                self.give_error("Expected '=' in self field declaration")
            expr = self.parse_expr(tokens[i + 1:])

        if self.current_class is None:
            self.give_error("'self' can only be used inside a class method")

        declared = None
        for decl in self.class_defs[self.current_class]:
            if decl.name == field:
                declared = decl
                break
        if declared is None:
            self.give_error(f"Class '{self.current_class}' has no field '{field}'")

        if expr is not None:
            detected = self.detect_expr_type(expr)
            if detected != ftype:
                if not self._try_adapt_literal(expr, detected, ftype):
                    self.give_error(
                        f"Field '{field}' expects type {ftype}, got {detected}"
                    )

        return AttrDecl("self", field, ftype, expr)

    def _fields_of(self, type_name):
        if type_name in self.class_defs:
            return self.class_defs[type_name]
        if type_name in self.struct_defs:
            return self.struct_defs[type_name]
        return []

    def _aggregate_types(self):
        return set(self.struct_defs) | set(self.class_defs)

    def _base_of(self, cls):
        node = self.class_ast.get(cls)
        if node is None:
            return None
        return node.base

    def _resolve_method_owner(self, obj_type, method_name):
        cls = obj_type
        seen = set()
        while cls is not None and cls not in seen:
            seen.add(cls)
            if method_name in self.class_method_map.get(cls, {}):
                return cls
            cls = self._base_of(cls)
        return None

    def _resolve_init(self, obj_type):
        cls = obj_type
        seen = set()
        while cls is not None and cls not in seen:
            seen.add(cls)
            if "__init__" in self.class_method_map.get(cls, {}):
                return cls
            cls = self._base_of(cls)
        return None

    def _overload_call(self, obj, method, args):
        """Create a method call for an operator and annotate it for later passes."""
        call = MethodCallExpr(obj, method, args)
        self.detect_expr_type(call)
        return call

    def _desugar_operator(self, expr):
        """Rewrite an operator on a class value into a dunder method call.

        Parsing keeps the ordinary operator node until the receiver's static
        type is known. If that class implements the matching method, the node
        becomes a MethodCallExpr, so typing, purity checking and IR lowering
        all reuse the existing method-call path.
        """
        name = type(expr).__name__
        if name == "BinaryExpr":
            method = DUNDER_BINARY_OPS.get(expr.op)
            if method is None:
                return expr
            obj, args = expr.left, [expr.right]
        elif name == "UnaryExpr":
            method = DUNDER_UNARY_OPS.get(expr.op)
            if method is None:
                return expr
            obj, args = expr.expr, []
        elif name == "IndexExpr":
            method = "__getitem__"
            obj, args = expr.obj, [expr.index]
        else:
            return expr

        obj_type = self.detect_expr_type(obj)
        if not isinstance(obj_type, str) or obj_type not in self.class_defs:
            return expr
        owner = self._resolve_method_owner(obj_type, method)
        if owner is None:
            return expr
        if method in DUNDER_BINARY and owner != obj_type:
            self.give_error(
                f"Class '{obj_type}' inherits '{method}' from '{owner}', but "
                f"binary overloads must be declared on the receiver's class"
            )

        call = self._overload_call(obj, method, args)
        if method in DUNDER_SAME_CLASS and call.ret_type != obj_type:
            self.give_error(
                f"Overloaded '{method}' on class '{obj_type}' must return "
                f"'{obj_type}', got '{call.ret_type}'"
            )
        return call

    def _desugar_index_assign(self, target, value):
        """Rewrite ``target[index] = value`` into ``__setitem__`` when needed."""
        if type(target).__name__ == "MethodCallExpr" and target.method == "__getitem__":
            obj, index = target.obj, target.args[0]
            base_type = target.obj_type
        elif type(target).__name__ == "IndexExpr":
            obj, index = target.obj, target.index
            base_type = self.detect_expr_type(obj)
        elif type(target).__name__ == "FieldAccessExpr":
            base_type = self.detect_expr_type(target.obj)
            if not isinstance(base_type, str) or base_type not in self.class_defs and base_type not in self.struct_defs:
                self.give_error(f"Cannot assign to field on type '{base_type}'")
            fields = self._fields_of(base_type)
            ftype = None
            for decl in fields:
                if decl.name == target.field:
                    ftype = decl.var_type
                    break
            if ftype is None:
                self.give_error(f"'{base_type}' has no field '{target.field}'")
            value_type = self.detect_expr_type(value)
            if not self._is_valid_type(value_type):
                self.give_error(f"Unknown type '{value_type}'")
            if ftype != value_type:
                if not self._try_adapt_literal(value, value_type, ftype):
                    self.give_error(
                        f"Field '{target.field}' expects type {ftype}, got {value_type}"
                    )
            return IndexAssign(target, None, value)
        else:
            self.give_error("Invalid index assignment target")

        if not isinstance(base_type, str) or base_type not in self.class_defs:
            target_type = self.detect_expr_type(target)
            value_type = self.detect_expr_type(value)
            if base_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                self.give_error("Cannot assign to a character of a String")
            if not self._is_valid_type(target_type):
                self.give_error(f"Unknown type '{target_type}'")
            if value_type != target_type:
                if self._check_assign(
                    value, value_type, target_type, "List element"
                ):
                    pass
                elif not self._try_adapt_literal(value, value_type, target_type):
                    self.give_error(
                        f"List element expects type {target_type}, got {value_type}"
                    )
            return IndexAssign(target, index, value)

        owner = self._resolve_method_owner(base_type, "__setitem__")
        if owner is None:
            self.give_error(f"Class '{base_type}' has no method '__setitem__'")
        if owner != base_type:
            self.give_error(
                f"Class '{base_type}' inherits '__setitem__' from '{owner}', but "
                f"index assignment must be declared on the receiver's class"
            )
        call = self._overload_call(obj, "__setitem__", [index, value])
        return ExprStmt(call)

    def parse_class_init(self, class_name, tokens):
        args, star_args, star_kwargs, kwargs = self._split_call_args(tokens, 0)
        return ClassInitExpr(class_name, args, star_args=star_args,
                             star_kwargs=star_kwargs, kwargs=kwargs)

    def parse_if(self):
        tokens = self.current_line

        if len(tokens) < 2:
            self.give_error("Invalid 'if' statement")

        parent_indent = self.current_indent
        if_col = self.current_indent_col
        cond_tokens = tokens[1:]

        if cond_tokens[-1].type != TokenType.COLON:
            self.give_error("Expected ':' after 'if' condition")

        cond_tokens = cond_tokens[:-1]

        condition = self.parse_expr(cond_tokens)

        cond_type = self.detect_expr_type(condition)
        if cond_type != "Bool":
            self.give_error(f"If condition must be Bool, got {cond_type}")

        body = self.parse_block(parent_indent)
        branch_scopes = [self.scopes.pop()]
        branch_modified = [self.modified_stack.pop()]

        elif_blocks = []

        while True:
            peeked = self.peek_line()
            if peeked is None:
                break

            indent, dedent, cleaned = peeked

            if cleaned[0].type != TokenType.ELIF:
                break

            if self.line_col(self.peek_raw()) != if_col:
                self.give_error("'elif' must be indented at the same column as its 'if'", self.line_number)

            if self.line_level(indent, dedent) != parent_indent:
                self.give_error("'elif' must be indented at the same level as its 'if'", self.line_number)

            self.read_line()

            cond_tokens = cleaned[1:]

            if cond_tokens[-1].type != TokenType.COLON:
                self.give_error("Expected ':' after 'elif' condition")

            cond_tokens = cond_tokens[:-1]

            cond = self.parse_expr(cond_tokens)
            cond_type = self.detect_expr_type(cond)
            if cond_type != "Bool":
                self.give_error("Elif condition must be Bool")

            elif_body = self.parse_block(parent_indent)
            branch_scopes.append(self.scopes.pop())
            branch_modified.append(self.modified_stack.pop())
            elif_blocks.append((cond, elif_body))

        else_body = None
        has_else = False
        peeked = self.peek_line()

        if peeked is not None:
            indent, dedent, cleaned = peeked

            if cleaned and cleaned[0].type == TokenType.ELSE:
                if self.line_col(self.peek_raw()) != if_col:
                    self.give_error("'else' must be indented at the same column as its 'if'", self.line_number)

                if self.line_level(indent, dedent) != parent_indent:
                    self.give_error("'else' must be indented at the same level as its 'if'", self.line_number)

                if len(cleaned) != 2 or cleaned[1].type != TokenType.COLON:
                    self.give_error("Expected ':' after 'else'")

                self.read_line()

                else_body = self.parse_block(parent_indent)
                branch_scopes.append(self.scopes.pop())
                branch_modified.append(self.modified_stack.pop())
                has_else = True

        if has_else:
            common = set(branch_scopes[0])
            for s in branch_scopes[1:]:
                common &= set(s)
            # ``scopes`` holds the narrowed type after each branch, while
            # ``var_declared_stack`` holds the declared type. Union-narrowed
            # branches may differ in the former but must agree in the latter.
            declared = self.var_declared_stack[-len(branch_scopes):]
            for name in sorted(common):
                types = sorted({str(s.get(name)) for s in declared})
                if len(types) > 1:
                    self.give_error(
                        f"Variable '{name}' has conflicting types in "
                        f"if/elif/else branches: {', '.join(types)}"
                    )
                self.scopes[-1][name] = branch_scopes[0][name]

        for bm in branch_modified:
            for name in bm:
                if name in self.scopes[-1]:
                    self.scopes[-1][name] = self.var_declared_stack[-1].get(
                        name, self.scopes[-1][name]
                    )

        return IfStmt(condition, body, elif_blocks, else_body)

    def parse_else_error(self):
        self.give_error("'else' without matching 'if'")
    def parse_elif_error(self):
        self.give_error("'elif' without matching 'if'")

    def parse_while(self):
        tokens = self.current_line

        if len(tokens) < 2:
            self.give_error("Invalid 'while' statement")

        parent_indent = self.current_indent
        cond_tokens = tokens[1:]

        if cond_tokens[-1].type != TokenType.COLON:
            self.give_error("Expected ':' after 'while' condition")

        cond_tokens = cond_tokens[:-1]

        condition = self.parse_expr(cond_tokens)

        cond_type = self.detect_expr_type(condition)
        if cond_type != "Bool":
            self.give_error(f"While condition must be Bool, got {cond_type}")

        self._loop_depth += 1
        body = self.parse_block(parent_indent)
        self._loop_depth -= 1

        body_modified = self.modified_stack[-1]
        self.pop_scope()

        for name in body_modified:
            if name in self.scopes[-1]:
                self.scopes[-1][name] = self.var_declared_stack[-1].get(
                    name, self.scopes[-1][name]
                )

        return WhileStmt(condition, body)

    def parse_thread(self):
        """Parse ``thread <name>() on <condition>:`` followed by a block of
        statements that run on a new OS thread if the condition is true."""
        if self.current_function is not None:
            self.give_error("thread statements are only allowed at module level, not inside functions")

        tokens = self.current_line

        if (
            len(tokens) < 6
            or tokens[1].type != TokenType.IDENT
            or tokens[2].type != TokenType.LPAREN
            or tokens[3].type != TokenType.RPAREN
            or tokens[4].type != TokenType.ON
        ):
            self.give_error(
                "Expected 'thread <name>() on <condition>:'"
            )

        name = tokens[1].value

        cond_tokens = tokens[5:]

        if cond_tokens[-1].type != TokenType.COLON:
            self.give_error(
                "Expected ':' after 'thread' condition"
            )

        cond_tokens = cond_tokens[:-1]

        condition = self.parse_expr(cond_tokens)

        cond_type = self.detect_expr_type(condition)
        if cond_type != "Bool":
            self.give_error(
                f"Thread condition must be Bool, got {cond_type}"
            )

        parent_indent = self.current_indent

        saved_loop_depth = self._loop_depth
        self._loop_depth = 0
        saved_aliases = self._snapshot_import_aliases()
        body = self.parse_block(parent_indent)
        self.pop_scope()  # body scope opened by parse_block
        self._restore_import_aliases(saved_aliases, protected=set(saved_aliases[4]))
        self._loop_depth = saved_loop_depth

        return ThreadNode(
            name=name,
            condition=condition,
            body=body,
        )

    def parse_comptime(self):
        """Parse comptime statement:
        - comptime NAME: TYPE = EXPR
        - comptime NAME: TYPE:
            body...
            return EXPR
        """
        if self.current_function is not None:
            self.give_error("comptime statements are only allowed at module level, not inside functions")

        tokens = self.current_line

        if len(tokens) < 4:
            self.give_error("Invalid comptime statement")

        if tokens[1].type != TokenType.IDENT:
            self.give_error("Expected variable name after 'comptime'")

        name = tokens[1].value

        if len(tokens) < 3 or tokens[2].type != TokenType.COLON:
            self.give_error("Expected ':' after variable name in comptime")

        var_type = None
        i = 3
        if i < len(tokens) and (tokens[i].type == TokenType.TYPE or (tokens[i].type == TokenType.IDENT and tokens[i].value in self.struct_defs or tokens[i].value in self.class_defs)):
            var_type = self.resolve_type(tokens[i].value) if tokens[i].type == TokenType.IDENT else tokens[i].value
            i += 1

        if i < len(tokens) and tokens[i].type == TokenType.ASSIGN:
            expr = self.parse_expr(tokens[i+1:])
            # Evaluate comptime at parse time and register variable for type checking
            from .comptime_eval import eval_comptime
            try:
                value = eval_comptime(
                    ComptimeStmt(name, var_type or "Int32", [], expr),
                    self.struct_defs,
                    self.func_sigs,
                    self.class_defs,
                    self.comptime_values,
                )
            except Exception as e:
                self.give_error(f"Error evaluating comptime '{name}': {e}")

            self.comptime_values[name] = (var_type or "Int32", value)
            # Register in module-level scope for type checking
            self.declare_var(name, var_type or "Int32")

            return ComptimeStmt(name, var_type or "Int32", [], expr)

        if i < len(tokens) and tokens[i].type != TokenType.COLON:
            self.give_error("Expected ':' or '=' in comptime statement")

        if var_type is None:
            self.give_error("comptime block requires explicit type annotation")

        parent_indent = self.current_indent
        self.push_scope()
        prev_in_comptime = self._in_comptime
        self._in_comptime = True
        body = self.parse_block(parent_indent)
        self._in_comptime = prev_in_comptime
        self.pop_scope()

        return_value = None
        if body:
            last_stmt = body[-1]
            if type(last_stmt).__name__ == "ReturnStmt" and last_stmt.value is not None:
                return_value = last_stmt.value
                body = body[:-1]

        # Evaluate comptime at parse time and register variable for type checking
        from .comptime_eval import eval_comptime
        try:
            value = eval_comptime(
                ComptimeStmt(name, var_type, body, return_value),
                self.struct_defs,
                self.func_sigs,
                self.class_defs,
                self.comptime_values,
            )
        except Exception as e:
            self.give_error(f"Error evaluating comptime '{name}': {e}")

        self.comptime_values[name] = (var_type, value)
        # Register in module-level scope for type checking
        self.declare_var(name, var_type)

        return ComptimeStmt(name, var_type, body, return_value)

    def parse_python_expr(self):
        """Parse python expression: python { ... } or python "..." """
        tokens = self.current_line

        # Check for python { ... } or python "string"
        if len(tokens) < 2:
            self.give_error("Invalid python expression: expected { ... } or \"...\"")

        if tokens[1].type == TokenType.LBRACE:
            # python { ... } - skip the first { (Threadon delimiter) and find its matching }
            brace_count = 1  # Start at 1 for the opening delimiter {
            code_tokens = []
            for tok in tokens[2:]:  # Skip PYTHON and first {
                if tok.type == TokenType.LBRACE:
                    brace_count += 1
                elif tok.type == TokenType.RBRACE:
                    brace_count -= 1
                    if brace_count == 0:
                        break
                code_tokens.append(tok)
            if brace_count != 0:
                self.give_error("Unmatched '{' in python expression")
            # Reconstruct code preserving string quotes
            code_parts = []
            for tok in code_tokens:
                if tok.type == TokenType.STRING:
                    # Escape any quotes in the string value
                    escaped = tok.value.replace('"', '\\"')
                    code_parts.append(f'"{escaped}"')
                else:
                    code_parts.append(tok.value)
            code_text = " ".join(code_parts)
        elif tokens[1].type == TokenType.STRING:
            # python "string" - single string literal
            code_text = tokens[1].value
        else:
            self.give_error("Invalid python expression: expected { ... } or \"...\"")

        # Create a PythonExpr node - the python code will be evaluated at runtime
        expr = PythonExpr(code_text)
        return expr

    def parse_for(self):
        tokens = self.current_line
        parent_indent = self.current_indent

        if len(tokens) < 4:
            self.give_error("Invalid 'for' statement")

        if tokens[0].type != TokenType.FOR:
            self.give_error("Invalid 'for' statement")

        if tokens[1].type != TokenType.IDENT:
            self.give_error("Expected a loop variable after 'for'")

        if tokens[2].type != TokenType.IN:
            self.give_error("Expected 'in' after the loop variable")

        if len(tokens) < 5:
            self.give_error("Expected an iterable in 'for' statement")

        if tokens[-1].type != TokenType.COLON:
            self.give_error("Expected ':' after the iterable")

        var_name = tokens[1].value
        iter_tokens = tokens[3:-1]

        iterable = self.parse_expr(iter_tokens)
        if (
            type(iterable).__name__ == "ListLiteralExpr"
            and getattr(iterable, "type", None) is None
        ):
            self.give_error(
                "List literal in 'for' needs an explicit type annotation; "
                "declare the list first, e.g. 'xs: List[Int32] = [1, 2, 3]'"
            )
        iter_type = self.detect_expr_type(iterable)

        if is_list_type(iter_type):
            return self._parse_for_sequence(
                var_name, iterable, iter_type, iter_type[5:-1], parent_indent
            )

        if is_dict_type(iter_type):
            key_type, _ = dict_kv_types(iter_type)
            return self._parse_for_sequence(
                var_name, iterable, iter_type, key_type, parent_indent
            )

        if iter_type not in self.class_defs:
            self.give_error(
                f"'{iter_type}' is not iterable: expected a class that provides "
                f"done(), value() and advance()"
            )

        methods = self.class_method_map[iter_type]
        for mname in ("done", "value", "advance"):
            if mname not in methods:
                self.give_error(
                    f"'{iter_type}' is not iterable: missing method '{mname}()'"
                )

        elt_type = self.func_sigs[methods["value"]][1]
        adv_ret = self.func_sigs[methods["advance"]][1]
        if adv_ret != iter_type:
            self.give_error(
                f"'{iter_type}.advance()' must return '{iter_type}', got '{adv_ret}'"
            )

        seq = self._for_seq
        while True:
            self._for_seq += 1
            it_name = f"_it{seq}"
            if it_name not in self.scopes[-1]:
                break
            seq += 1

        existing = self._find_var(var_name)
        reuse_var = existing is not None
        if reuse_var:
            if existing != elt_type:
                self.give_error(
                    f"Loop variable '{var_name}' already exists with type "
                    f"'{existing}', cannot reuse it as '{elt_type}'"
                )
        else:
            self.declare_var(var_name, elt_type)

        self.declare_var(it_name, iter_type)
        self.modified_stack[-1].add(it_name)

        done_call = MethodCallExpr(VarExpr(it_name), "done", [])
        self.detect_expr_type(done_call)

        self._loop_depth += 1
        body_nodes = self.parse_block(parent_indent)
        self._loop_depth -= 1

        value_call = MethodCallExpr(VarExpr(it_name), "value", [])
        self.detect_expr_type(value_call)

        adv_call = MethodCallExpr(VarExpr(it_name), "advance", [])
        self.detect_expr_type(adv_call)

        body = [
            Assign(var_name, value_call),
        ]
        body.extend(body_nodes)
        step = [Assign(it_name, adv_call)]

        body_modified = self.modified_stack[-1]
        self.pop_scope()

        for name in body_modified:
            if name in self.scopes[-1]:
                self.scopes[-1][name] = self.var_declared_stack[-1].get(
                    name, self.scopes[-1][name]
                )

        condition = UnaryExpr("not", done_call)
        self.detect_expr_type(condition)

        stmts = [VarDecl(it_name, iter_type, iterable)]
        if not reuse_var:
            stmts.append(VarDecl(var_name, elt_type, None))
        stmts.append(WhileStmt(condition, body, step))
        return stmts

    def _parse_for_sequence(self, var_name, iterable, iter_type, elt_type, parent_indent):
        seq = self._for_seq
        while True:
            it_name = f"_it{seq}"
            ix_name = f"_ix{seq}"
            self._for_seq += 1
            if it_name not in self.scopes[-1] and ix_name not in self.scopes[-1]:
                break
            seq += 1

        existing = self._find_var(var_name)
        reuse_var = existing is not None
        if reuse_var:
            if existing != elt_type:
                self.give_error(
                    f"Loop variable '{var_name}' already exists with type "
                    f"'{existing}', cannot reuse it as '{elt_type}'"
                )
        else:
            self.declare_var(var_name, elt_type)

        self.declare_var(it_name, iter_type)
        self.declare_var(ix_name, "Int64")
        self.modified_stack[-1].add(ix_name)

        len_call = CallExpr("len", [VarExpr(it_name)])
        self.detect_expr_type(len_call)

        condition = BinaryExpr(
            VarExpr(ix_name), "<", len_call
        )
        self.detect_expr_type(condition)

        self._loop_depth += 1
        body_nodes = self.parse_block(parent_indent)
        self._loop_depth -= 1

        if is_dict_type(iter_type):
            value_expr = CallExpr(
                "dict_key", [VarExpr(it_name), VarExpr(ix_name)]
            )
        else:
            value_expr = IndexExpr(VarExpr(it_name), VarExpr(ix_name))
        self.detect_expr_type(value_expr)

        one = LiteralExpr(Token(TokenType.NUMBER, "1"), "Int64")
        advance = BinaryExpr(VarExpr(ix_name), "+", one)
        self.detect_expr_type(advance)

        body = [Assign(var_name, value_expr)]
        body.extend(body_nodes)
        step = [Assign(ix_name, advance)]

        body_modified = self.modified_stack[-1]
        self.pop_scope()

        for name in body_modified:
            if name in self.scopes[-1]:
                self.scopes[-1][name] = self.var_declared_stack[-1].get(
                    name, self.scopes[-1][name]
                )

        zero = LiteralExpr(Token(TokenType.NUMBER, "0"), "Int64")
        stmts = [
            VarDecl(it_name, iter_type, iterable),
            VarDecl(ix_name, "Int64", zero),
        ]
        if not reuse_var:
            stmts.append(VarDecl(var_name, elt_type, None))
        stmts.append(WhileStmt(condition, body, step))
        return stmts

    def _parse_range_call(self, ts):
        if len(ts) < 3 or ts[-1].type != TokenType.RPAREN:
            self.give_error("Unmatched '(' in range() call")

        args, star_args, star_kwargs, kwargs = self._split_call_args(ts, 2)
        if star_args or star_kwargs or kwargs:
            self.give_error("range() does not accept keyword or spread arguments")

        if len(args) < 1:
            self.give_error("range() expects 1 to 3 arguments")

        if len(args) > 3:
            self.give_error(
                f"range() expects 1 to 3 arguments, got {len(args)}"
            )

        one = LiteralExpr(Token(TokenType.NUMBER, "1"), "Int32")
        zero = LiteralExpr(Token(TokenType.NUMBER, "0"), "Int32")

        if len(args) == 1:
            start, stop, step = zero, args[0], one
        elif len(args) == 2:
            start, stop, step = args[0], args[1], one
        else:
            start, stop, step = args

        return CallExpr("std.range", [start, stop, step])

    def _make_variadic_spec(self, kind, name, ptype):
        if kind == "var":
            if not is_list_type(ptype):
                self.give_error("*args parameter must have type List[T]")
            return (name, ptype, ptype[5:-1])
        if not is_dict_type(ptype):
            self.give_error("**kwargs parameter must have type Dict[String, T]")
        key_type, val_type = dict_kv_types(ptype)
        if key_type not in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
            self.give_error("**kwargs parameter must have type Dict[String, T]")
        return (name, ptype, val_type)

    def _append_variadic_params(self, params, var_arg, kw_arg):
        if var_arg is not None:
            params.append((var_arg[0], var_arg[1], None))
        if kw_arg is not None:
            params.append((kw_arg[0], kw_arg[1], None))

    def parse_function(self):
        tokens = self.current_line
        is_pure = tokens[0].type == TokenType.PUREDEF
        is_kernel = tokens[0].type == TokenType.KERNELDEF

        if len(tokens) < 4:
            self.give_error("Invalid function definition")

        parent_indent = self.current_indent
        func_name = tokens[1].value

        params = []
        var_arg = None
        kw_arg = None
        seen_variadic = False
        seen_kw = False
        i = 3

        while i < len(tokens) and tokens[i].type != TokenType.RPAREN:
            kind = "fixed"
            if tokens[i].type == TokenType.MUL:
                kind = "var"
                i += 1
            elif tokens[i].type == TokenType.POWER:
                kind = "kw"
                i += 1

            if kind == "fixed" and seen_variadic:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind == "var" and seen_variadic:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind == "kw" and seen_kw:
                self.give_error("Variadic parameters must come last, *args before **kwargs")
            if kind != "fixed":
                seen_variadic = True
            if kind == "kw":
                seen_kw = True

            if i >= len(tokens) or tokens[i].type != TokenType.IDENT:
                if params or var_arg is not None or kw_arg is not None:
                    self.give_error("Expected ')' after parameters")
                self.give_error("Expected parameter name")
            param_name = tokens[i].value
            i += 1

            if i >= len(tokens) or tokens[i].type != TokenType.COLON:
                self.give_error("Expected ':' after parameter name")
            i += 1

            param_type, consumed = self.parse_type_from_tokens(
                tokens, "function signature", i
            )
            i = consumed

            default = None
            if i < len(tokens) and tokens[i].type == TokenType.ASSIGN:
                if kind != "fixed":
                    self.give_error(f"Variadic parameter '{param_name}' cannot have a default value")
                i += 1
                default_tokens = []
                depth = 0
                while i < len(tokens):
                    tok = tokens[i]
                    if depth == 0 and tok.type in (
                        TokenType.COMMA,
                        TokenType.RPAREN,
                    ):
                        break
                    if tok.type in (TokenType.LBRACKET, TokenType.LPAREN):
                        depth += 1
                    elif tok.type in (TokenType.RBRACKET, TokenType.RPAREN):
                        depth -= 1
                    default_tokens.append(tok)
                    i += 1
                if not default_tokens:
                    self.give_error("Expected default value after '='")
                default = self.parse_expr(default_tokens)

            if kind == "fixed":
                params.append((param_name, param_type, default))
            else:
                spec = self._make_variadic_spec(kind, param_name, param_type)
                if kind == "var":
                    var_arg = spec
                else:
                    kw_arg = spec

            if i < len(tokens) and tokens[i].type == TokenType.COMMA:
                i += 1
                if i < len(tokens) and tokens[i].type == TokenType.RPAREN:
                    self.give_error("Trailing comma in parameter list is not allowed")

        if i >= len(tokens) or tokens[i].type != TokenType.RPAREN:
            self.give_error("Expected ')' after parameters")
        i += 1

        if i >= len(tokens) or tokens[i].type != TokenType.ARROW:
            self.give_error("Expected '->' after ')'")
        i += 1

        return_type, _ = self.parse_type_from_tokens(
            tokens, "return type", i
        )

        func_name_q = self.qualify(func_name)
        params = [
            (pname, self.resolve_type(ptype), pdefault)
            for pname, ptype, pdefault in params
        ]
        if var_arg is not None:
            var_arg = (var_arg[0], self.resolve_type(var_arg[1]), var_arg[2])
        if kw_arg is not None:
            kw_arg = (kw_arg[0], self.resolve_type(kw_arg[1]), kw_arg[2])
        return_type = self.resolve_type(return_type)

        if is_kernel:
            if var_arg is not None or kw_arg is not None:
                self.give_error("kerneldef does not support variadic parameters")
            for pname, ptype, _ in params:
                self._validate_kernel_type(ptype, f"parameter '{pname}'")
            self._validate_kernel_type(return_type, "return type")

        seen_default = False
        for pname, _, pdefault in params:
            if pdefault is not None:
                seen_default = True
            elif seen_default:
                self.give_error(
                    f"Parameter '{pname}' without a default value cannot "
                    f"follow a parameter with a default value"
                )

        for pname, ptype, pdefault in params:
            if pdefault is None:
                continue
            if not self._is_const_expr(pdefault):
                self.give_error(
                    f"Default value for parameter '{pname}' must be a "
                    f"constant expression"
                )
            default_type = self.detect_expr_type(pdefault)
            if default_type != ptype:
                if self._check_assign(
                    pdefault, default_type, ptype,
                    f"Default value for parameter '{pname}'",
                ):
                    pass
                elif (
                    self._is_const_int_expr(pdefault) and ptype in self._INT_TYPES
                ) or (
                    self._is_const_float_expr(pdefault) and ptype in self._FLOAT_TYPES
                ):
                    self._set_expr_type(pdefault, ptype)
                    self._check_literal_range(pdefault, ptype)
                elif self._try_adapt_literal(pdefault, default_type, ptype):
                    pass
                else:
                    self.give_error(
                        f"Default value for parameter '{pname}' must have "
                        f"type {ptype}, got {default_type}"
                    )

        self._append_variadic_params(params, var_arg, kw_arg)

        self.qfunc[func_name] = func_name_q
        self.func_sigs[func_name_q] = (params, return_type)
        self.func_var_sigs[func_name_q] = (var_arg, kw_arg)

        self.current_function = func_name_q
        self._in_function = True
        self._in_kerneldef = is_kernel
        saved_aliases = self._snapshot_import_aliases()
        self.push_scope()
        for pname, ptype, _ in params:
            self.declare_var(pname, ptype)

        self.return_type = return_type
        func_body = self.parse_block(parent_indent)
        self.pop_scope()  # body scope opened by parse_block
        self.pop_scope()  # parameter scope
        self._restore_import_aliases(saved_aliases, protected=set(saved_aliases[4]))
        self._in_function = False
        self._in_kerneldef = False
        self.current_function = None
        self.return_type = None

        if return_type != "NoneType" and not self.all_paths_return(func_body):
            self.give_error("Function must return a value on all code paths")

        return FunctionDef(func_name_q, params, return_type, func_body, is_pure,
                           var_arg, kw_arg, kernel=is_kernel)

    def all_paths_return(self, stmts):
        if not stmts:
            return False
        last = stmts[-1]
        t = type(last).__name__
        if t == "ReturnStmt":
            return True
        if t == "IfStmt":
            if last.else_body is None:
                return False
            for cond, body in last.elif_blocks:
                if not self.all_paths_return(body):
                    return False
            return self.all_paths_return(last.body) and self.all_paths_return(last.else_body)
        if t == "WhileStmt":
            condition = last.condition
            is_true = (
                type(condition).__name__ == "LiteralExpr"
                and str(getattr(condition.value, "value", condition.value)).lower()
                == "true"
            )
            return is_true and self.all_paths_return(last.body)
        return False


    def parse_interpolated_string(self, tok):
        kind = "f" if tok.type == TokenType.FSTRING else "t"
        raw = tok.value
        parts = []
        lit = []
        escapes = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "{": "{", "}": "}"}
        i = 0
        n = len(raw)

        while i < n:
            c = raw[i]

            if c == "\\":
                if i + 1 < n:
                    lit.append(escapes.get(raw[i + 1], raw[i + 1]))
                    i += 2
                else:
                    lit.append(c)
                    i += 1
                continue

            if c == "{":
                depth = 1
                j = i + 1
                expr_chars = []

                while j < n and depth > 0:
                    cc = raw[j]

                    if cc == "\\":
                        expr_chars.append(cc)
                        if j + 1 < n:
                            expr_chars.append(raw[j + 1])
                            j += 2
                        else:
                            j += 1
                        continue

                    if cc == "{":
                        depth += 1
                    elif cc == "}":
                        depth -= 1

                        if depth == 0:
                            break

                    expr_chars.append(cc)
                    j += 1

                if depth != 0:
                    self.give_error("Unterminated '{' in interpolated string")

                if lit:
                    parts.append(("lit", "".join(lit)))
                    lit = []

                expr_text = "".join(expr_chars).strip()

                if not expr_text:
                    self.give_error("Empty interpolation in interpolated string")

                lexed = [ln for ln in lex_lines(expr_text) if ln]
                if not lexed:
                    self.give_error("Invalid interpolation in interpolated string")
                if isinstance(lexed[0], tuple):
                    expr_tokens = lexed[0][0]
                else:
                    expr_tokens = lexed[0]
                parts.append(("expr", self.parse_expr(expr_tokens)))
                i = j + 1
                continue

            lit.append(c)
            i += 1

        if lit:
            parts.append(("lit", "".join(lit)))

        return InterpolatedStringExpr(kind, parts)


    def parse_expr(self, tokens):
        # Handle python { ... } or python "..." expressions at top level
        if len(tokens) >= 2 and tokens[0].type == TokenType.PYTHON:
            if tokens[1].type == TokenType.LBRACE:
                # python { ... } - skip the first { (Threadon delimiter) and find its matching }
                brace_count = 1  # Start at 1 for the opening delimiter {
                code_tokens = []
                for tok in tokens[2:]:  # Skip PYTHON and first {
                    if tok.type == TokenType.LBRACE:
                        brace_count += 1
                    elif tok.type == TokenType.RBRACE:
                        brace_count -= 1
                        if brace_count == 0:
                            break
                    code_tokens.append(tok)
                # Reconstruct code preserving string quotes
                code_parts = []
                for tok in code_tokens:
                    if tok.type == TokenType.STRING:
                        escaped = tok.value.replace('"', '\\"')
                        code_parts.append(f'"{escaped}"')
                    else:
                        code_parts.append(tok.value)
                return PythonExpr(" ".join(code_parts))
            elif tokens[1].type == TokenType.STRING:
                # python "string"
                return PythonExpr(tokens[1].value)
            else:
                # Allow `python` to be used as a normal identifier/module name.
                tok = tokens[0]
                tokens = [Token(TokenType.IDENT, tok.value or "python", tok.line, tok.col)] + list(tokens[1:])
        if len(tokens) == 1 and tokens[0].type == TokenType.PYTHON:
            tok = tokens[0]
            tokens = [Token(TokenType.IDENT, tok.value or "python", tok.line, tok.col)]

        def find_op(ts, op_types, last=True, skip_prefix_unary=False):
            idx = None
            depth = 0
            start = 0
            if skip_prefix_unary and ts and ts[0].type in (TokenType.MINUS, TokenType.PLUS):
                start = 1
            for k, tok in enumerate(ts):
                if k < start:
                    continue
                if tok.type in (
                    TokenType.LPAREN,
                    TokenType.LBRACKET,
                    TokenType.LBRACE,
                ):
                    depth += 1
                elif tok.type in (
                    TokenType.RPAREN,
                    TokenType.RBRACKET,
                    TokenType.RBRACE,
                ):
                    depth -= 1
                elif depth == 0 and tok.type in op_types:
                    if last or idx is None:
                        idx = k
            return idx

        def parse_qualified_call(ts):
            if len(ts) < 3:
                return None
            if ts[0].type != TokenType.IDENT or ts[1].type != TokenType.DOT:
                return None

            parts = [ts[0].value]
            i = 1
            while i + 1 < len(ts) and ts[i].type == TokenType.DOT and ts[i + 1].type == TokenType.IDENT:
                parts.append(ts[i + 1].value)
                i += 2

            # If followed by '(', it's a call
            if i < len(ts) and ts[i].type == TokenType.LPAREN:
                qname, kind = self.resolve_qualified(parts)

                if kind == "struct":
                    return self.parse_struct_init(qname, ts[i + 1:-1])

                if kind == "class":
                    if ts[-1].type != TokenType.RPAREN:
                        self.give_error("Unmatched '(' in call")
                    return self.parse_class_init(qname, ts[i + 1:-1])

                if ts[-1].type != TokenType.RPAREN:
                    self.give_error("Unmatched '(' in call")

                args, star_args, star_kwargs, kwargs = self._split_call_args(ts, i + 1)
                return CallExpr(qname, args, star_args=star_args,
                                star_kwargs=star_kwargs, kwargs=kwargs)

            # Otherwise, it's a qualified name reference (e.g., req.get)
            # Resolve to fully qualified name and return as VarExpr
            # If the module doesn't exist, return None to fall back to old behavior
            try:
                qname, kind = self.resolve_qualified(parts)
                return VarExpr(qname)
            except SystemExit:
                # Module not found or other error - fall back to old behavior
                return None

        def factor(ts):

            if ts[-1].type != TokenType.RPAREN:
                self.give_error("Unmatched '(' in call")

            args, star_args, star_kwargs, kwargs = self._split_call_args(ts, i + 1)
            return CallExpr(qname, args, star_args=star_args,
                            star_kwargs=star_kwargs, kwargs=kwargs)

        def factor(ts):
            qualified = parse_qualified_call(ts)
            if qualified is not None:
                return qualified

            # Combine adjacent string literals (implicit concatenation)
            # e.g. "a" "b" "c" -> "abc"
            if len(ts) >= 2:
                combined = []
                i = 0
                while i < len(ts):
                    if (ts[i].type == TokenType.STRING and 
                        i + 1 < len(ts) and 
                        ts[i + 1].type == TokenType.STRING):
                        # Start combining adjacent strings
                        combined_value = ts[i].value
                        j = i + 1
                        while j < len(ts) and ts[j].type == TokenType.STRING:
                            combined_value += ts[j].value
                            j += 1
                        # Create a new combined STRING token
                        from threadon.lexer import Token
                        combined_tok = Token(TokenType.STRING, combined_value, ts[i].line, ts[i].col)
                        combined.append(combined_tok)
                        i = j
                    else:
                        combined.append(ts[i])
                        i += 1
                if len(combined) != len(ts):
                    ts = combined

            # Combine adjacent string literals (implicit concatenation)
            # e.g. "a" "b" "c" -> "abc"
            if len(ts) >= 2:
                combined = []
                i = 0
                while i < len(ts):
                    if (ts[i].type == TokenType.STRING and 
                        i + 1 < len(ts) and 
                        ts[i + 1].type == TokenType.STRING):
                        # Start combining adjacent strings
                        combined_value = ts[i].value
                        j = i + 1
                        while j < len(ts) and ts[j].type == TokenType.STRING:
                            combined_value += ts[j].value
                            j += 1
                        # Create a new combined STRING token
                        from threadon.lexer import Token
                        combined_tok = Token(TokenType.STRING, combined_value, ts[i].line, ts[i].col)
                        combined.append(combined_tok)
                        i = j
                    else:
                        combined.append(ts[i])
                        i += 1
                if len(combined) != len(ts):
                    ts = combined

            if not ts:
                self.give_error("Empty expression")
            if len(ts) >= 3 and ts[0].type == TokenType.IDENT and ts[1].type == TokenType.LPAREN:
                type_name = self.resolve_type(ts[0].value, strict=False)

                if type_name in self.struct_defs:
                    return self.parse_struct_init(type_name, ts[2:-1])

                if type_name in self.class_defs:
                    return self.parse_class_init(type_name, ts[2:-1])
            if len(ts) >= 3 and ts[0].type == TokenType.TYPE and ts[1].type == TokenType.LPAREN:
                target_type = ts[0].value
                if ts[-1].type != TokenType.RPAREN:
                    self.give_error("Unmatched '(' in cast")
                inner_tokens = ts[2:-1]
                inner_expr = self.parse_expr(inner_tokens)
                node = CastExpr(target_type, inner_expr)
                if tokens:
                    node.line = tokens[0].line
                return node
            if ts[0].type == TokenType.LPAREN:
                depth = 0
                inner = []
                for tok in ts:
                    if tok.type == TokenType.LPAREN:
                        depth += 1
                        if depth > 1:
                            inner.append(tok)
                    elif tok.type == TokenType.RPAREN:
                        depth -= 1
                        if depth == 0:
                            return self.parse_expr(inner)
                        else:
                            inner.append(tok)
                    else:
                        if depth >= 1:
                            inner.append(tok)
                self.give_error("Unmatched '('")

            if len(ts) >= 3 and ts[0].type == TokenType.IDENT and ts[1].type == TokenType.LPAREN:
                func_name = self.resolve_func_name(ts[0].value)
                if func_name == "std.range":
                    return self._parse_range_call(ts)
                args, star_args, star_kwargs, kwargs = self._split_call_args(ts, 2)
                return CallExpr(func_name, args, star_args=star_args,
                                star_kwargs=star_kwargs, kwargs=kwargs)

            if len(ts) == 1:
                tok = ts[0]
                if tok.type == TokenType.STRING:
                    return LiteralExpr(tok, "String")
                if tok.type in (TokenType.FSTRING, TokenType.TSTRING):
                    return self.parse_interpolated_string(tok)
                if tok.type == TokenType.NUMBER:
                    lit_type = "Float32" if ("." in tok.value or "e" in tok.value or "E" in tok.value) else "Int32"
                    return LiteralExpr(tok, lit_type)
                if tok.type in (TokenType.TRUE, TokenType.FALSE):
                    return LiteralExpr(tok, "Bool")
                if tok.type == TokenType.NONE:
                    return LiteralExpr(tok, "NoneType")
                if tok.type == TokenType.PYTHON:
                    # Single PYTHON token is invalid (need { ... } or string)
                    self.give_error("Invalid python expression: expected { ... } or \"...\"")
                if tok.type == TokenType.IDENT:
                    return VarExpr(tok.value)

            self.give_error("Invalid expression")

        def parse_list_literal(ts):
            if not ts or ts[0].type != TokenType.LBRACKET:
                return None, ts

            depth = 0
            end = None
            for k, tok in enumerate(ts):
                if tok.type == TokenType.LBRACKET:
                    depth += 1
                elif tok.type == TokenType.RBRACKET:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '[' in list literal")

            inner = ts[1:end]
            if not inner:
                return ListLiteralExpr([]), ts[end + 1:]

            elements = []
            current = []
            depth = 0
            for tok in inner:
                if tok.type in (
                    TokenType.LBRACKET,
                    TokenType.LPAREN,
                    TokenType.LBRACE,
                ):
                    depth += 1
                elif tok.type in (
                    TokenType.RBRACKET,
                    TokenType.RPAREN,
                    TokenType.RBRACE,
                ):
                    depth -= 1
                if tok.type == TokenType.COMMA and depth == 0:
                    if not current:
                        self.give_error("Empty element in list literal")
                    elements.append(self.parse_expr(current))
                    current = []
                else:
                    current.append(tok)

            if current:
                elements.append(self.parse_expr(current))
            return ListLiteralExpr(elements), ts[end + 1:]

        def parse_dict_literal(ts):
            if not ts or ts[0].type != TokenType.LBRACE:
                return None, ts

            depth = 0
            end = None
            for k, tok in enumerate(ts):
                if tok.type == TokenType.LBRACE:
                    depth += 1
                elif tok.type == TokenType.RBRACE:
                    depth -= 1
                    if depth == 0:
                        end = k
                        break
            if end is None:
                self.give_error("Unmatched '{' in dict literal")

            inner = ts[1:end]
            if not inner:
                return DictLiteralExpr([], []), ts[end + 1:]

            pair_tokens_list = []
            current_pair = []
            depth = 0
            for tok in inner:
                if tok.type in (TokenType.LBRACE, TokenType.LPAREN, TokenType.LBRACKET):
                    depth += 1
                elif tok.type in (TokenType.RBRACE, TokenType.RPAREN, TokenType.RBRACKET):
                    depth -= 1
                if tok.type == TokenType.COMMA and depth == 0:
                    pair_tokens_list.append(current_pair)
                    current_pair = []
                else:
                    current_pair.append(tok)
            if current_pair:
                pair_tokens_list.append(current_pair)

            keys = []
            values = []
            for pair in pair_tokens_list:
                colon_idx = None
                depth = 0
                for ci, ct in enumerate(pair):
                    if ct.type in (TokenType.LBRACE, TokenType.LPAREN, TokenType.LBRACKET):
                        depth += 1
                    elif ct.type in (TokenType.RBRACE, TokenType.RPAREN, TokenType.RBRACKET):
                        depth -= 1
                    elif ct.type == TokenType.COLON and depth == 0:
                        colon_idx = ci
                        break
                if colon_idx is None:
                    self.give_error("Dict literal entries must be 'key: value' pairs")
                key_tokens = pair[:colon_idx]
                val_tokens = pair[colon_idx + 1:]
                if not key_tokens or not val_tokens:
                    self.give_error("Dict literal entry cannot have empty key or value")
                keys.append(self.parse_expr(key_tokens))
                values.append(self.parse_expr(val_tokens))

            keys, values = self._dedupe_dict_literal(keys, values)
            return DictLiteralExpr(keys, values), ts[end + 1:]

        def index_postfix(ts):
            lit = parse_list_literal(ts)
            if lit[0] is not None:
                base, rest = lit
                return apply_postfix(base, rest)

            lit = parse_dict_literal(ts)
            if lit[0] is not None:
                base, rest = lit
                return apply_postfix(base, rest)

            if ts and ts[0].type == TokenType.IDENT and ts[0].value in self.module_aliases:
                return factor(ts)

            split = None
            split_is_index = False
            depth = 0
            for k, tok in enumerate(ts):
                if tok.type == TokenType.LPAREN:
                    depth += 1
                elif tok.type == TokenType.RPAREN:
                    depth -= 1
                elif tok.type == TokenType.LBRACKET and depth == 0:
                    split = k
                    split_is_index = True
                    break
                elif tok.type == TokenType.DOT and depth == 0:
                    if k > 0 and k + 1 < len(ts) and ts[k + 1].type == TokenType.IDENT:
                        split = k
                        split_is_index = False
                        break

            if split is None:
                return factor(ts)

            base = factor(ts[:split])
            rest = ts[split:]
            return apply_postfix(base, rest)

        def apply_postfix(base, rest):
            while True:
                if not rest:
                    break
                if (
                    rest[0].type == TokenType.DOT
                    and len(rest) >= 3
                    and rest[1].type == TokenType.IDENT
                    and rest[2].type == TokenType.LPAREN
                ):
                    depth = 0
                    end = None
                    for k in range(2, len(rest)):
                        tok = rest[k]
                        if tok.type == TokenType.LPAREN:
                            depth += 1
                        elif tok.type == TokenType.RPAREN:
                            depth -= 1
                            if depth == 0:
                                end = k
                                break
                    if end is None:
                        self.give_error("Unmatched '(' in method call")
                    args, star_args, star_kwargs, kwargs = self._split_call_args(rest[3:end], 0)
                    base = MethodCallExpr(base, rest[1].value, args,
                                          star_args=star_args,
                                          star_kwargs=star_kwargs,
                                          kwargs=kwargs)
                    rest = rest[end + 1:]
                    continue

                if (
                    rest[0].type == TokenType.DOT
                    and len(rest) >= 2
                    and rest[1].type == TokenType.IDENT
                ):
                    base = FieldAccessExpr(base, rest[1].value)
                    rest = rest[2:]
                    continue

                if rest[0].type == TokenType.LBRACKET:
                    depth = 1
                    end = None
                    for k in range(1, len(rest)):
                        tok = rest[k]
                        if tok.type == TokenType.LBRACKET:
                            depth += 1
                        elif tok.type == TokenType.RBRACKET:
                            depth -= 1
                            if depth == 0:
                                end = k
                                break
                    if end is None:
                        self.give_error("Unmatched '[' in index expression")
                    index_tokens = rest[1:end]
                    if not index_tokens:
                        self.give_error("Empty index expression")
                    colon_idx = None
                    depth = 0
                    for ci, tok in enumerate(index_tokens):
                        if tok.type in (TokenType.LPAREN, TokenType.LBRACKET, TokenType.LBRACE):
                            depth += 1
                        elif tok.type in (TokenType.RPAREN, TokenType.RBRACKET, TokenType.RBRACE):
                            depth -= 1
                        elif tok.type == TokenType.COLON and depth == 0:
                            if colon_idx is not None:
                                self.give_error("Slice step is not supported")
                            colon_idx = ci
                    if colon_idx is not None:
                        start_tokens = index_tokens[:colon_idx]
                        end_tokens = index_tokens[colon_idx + 1:]
                        start = self.parse_expr(start_tokens) if start_tokens else None
                        end_expr = self.parse_expr(end_tokens) if end_tokens else None
                        base = SliceExpr(base, start, end_expr)
                        rest = rest[end + 1:]
                        continue
                    index = self.parse_expr(index_tokens)
                    new_base = IndexExpr(base, index)
                    rest = rest[end + 1:]
                    if rest and rest[0].type not in (TokenType.DOT, TokenType.LBRACKET):
                        self.give_error("Unexpected tokens after index expression")
                    base = self._desugar_operator(new_base)
                    continue

                self.give_error("Unexpected tokens after index expression")
            return base

        def unary(ts):
            if ts and ts[0].type == TokenType.MINUS:
                return self._desugar_operator(UnaryExpr("-", unary(ts[1:])))
            if ts and ts[0].type == TokenType.PLUS:
                self.give_error("Unary plus does not exist. What did you expect. Reconsider your life choices.")
            return power(ts)

        def comparison(ts):
            ops = {
                TokenType.LT: "<",
                TokenType.GT: ">",
                TokenType.LE: "<=",
                TokenType.GE: ">=",
                TokenType.EQ: "==",
                TokenType.NEQ: "!=",
            }
            i = find_op(ts, tuple(ops))
            if i is not None:
                left = add_sub(ts[:i])
                right = add_sub(ts[i+1:])
                return self._desugar_operator(BinaryExpr(left, ops[ts[i].type], right))
            return add_sub(ts)

        def not_expr(ts):
            if ts and ts[0].type == TokenType.NOT:
                return self._desugar_operator(UnaryExpr("not", not_expr(ts[1:])))
            return comparison(ts)

        def add_sub(ts):
            i = find_op(ts, (TokenType.PLUS, TokenType.MINUS), skip_prefix_unary=True)
            if i is not None:
                left = add_sub(ts[:i])
                right = mul_div(ts[i+1:])
                return self._desugar_operator(BinaryExpr(left, ts[i].value, right))
            return mul_div(ts)

        def power(ts):
            i = find_op(ts, (TokenType.POWER,), last=False)
            if i is not None:
                left = unary(ts[:i])
                right = power(ts[i+1:])
                if type(right).__name__ == "BinaryExpr" and right.op == "**":
                    self.give_error("Chained '**' is not allowed")
                return self._desugar_operator(BinaryExpr(left, "**", right))
            return index_postfix(ts)

        def mul_div(ts):
            i = find_op(ts, (TokenType.MUL, TokenType.DIV, TokenType.MOD, TokenType.FLOORDIV))
            if i is not None:
                left = mul_div(ts[:i])
                right = unary(ts[i+1:])
                return self._desugar_operator(BinaryExpr(left, ts[i].value, right))
            return unary(ts)

        def bool_ops(ts):
            i = find_op(ts, (TokenType.OR,))
            if i is not None:
                left = bool_ops(ts[:i])
                right = bool_ops(ts[i+1:])
                return BinaryExpr(left, "or", right)
            i = find_op(ts, (TokenType.AND,))
            if i is not None:
                left = bool_ops(ts[:i])
                right = bool_ops(ts[i+1:])
                return BinaryExpr(left, "and", right)
            return not_expr(ts)

        return bool_ops(tokens)

    def _coerce_union_container_literal(self, expr, container_type):
        """Annotate a container literal whose declared element type is a union.

        The individual elements keep their concrete types (the SSA builder
        boxes them); only the container itself gets the declared union type.
        """
        if not isinstance(container_type, str):
            return
        if (
            type(expr).__name__ == "ListLiteralExpr"
            and container_type.startswith("List[")
        ):
            elem_type = container_type[5:-1]
            if not is_union_type(elem_type):
                return
            for elem in expr.elements:
                et = self.detect_expr_type(elem)
                if et != elem_type and not self._try_adapt_literal_inner(
                    elem, et, elem_type, promote_num=True
                ):
                    self.give_error(
                        f"List element expects type {elem_type}, got {et}"
                    )
            expr.type = container_type
        elif (
            type(expr).__name__ == "DictLiteralExpr"
            and container_type.startswith("Dict[")
        ):
            kv = self._dict_parse_inner(container_type)
            if kv is None:
                return
            key_type, val_type = kv
            if not is_union_type(key_type) and not is_union_type(val_type):
                return
            for key, value in zip(expr.keys, expr.values):
                kt = self.detect_expr_type(key)
                if not self._adapt_container_part(key, kt, key_type, "Dict key"):
                    self.give_error(
                        f"Dict key expects type {key_type}, got {kt}"
                    )
                vt = self.detect_expr_type(value)
                if not self._adapt_container_part(value, vt, val_type, "Dict value"):
                    self.give_error(
                        f"Dict value expects type {val_type}, got {vt}"
                    )
            expr.type = container_type

    def _dedupe_dict_literal(self, keys, values):
        """Keep only the last value for each compile-time constant key."""
        seen = {}
        out_keys = []
        out_values = []
        for key, value in zip(keys, values):
            marker = None
            if type(key).__name__ == "LiteralExpr":
                token = key.value
                marker = (
                    getattr(token, "type", None),
                    str(getattr(token, "value", None)),
                )
            if marker is not None and marker in seen:
                out_values[seen[marker]] = value
                continue
            if marker is not None:
                seen[marker] = len(out_keys)
            out_keys.append(key)
            out_values.append(value)
        return out_keys, out_values

    def _coerce_empty_container(self, expr, container_type):
        name = type(expr).__name__
        if name == "ListLiteralExpr" and not expr.elements:
            if getattr(expr, "type", None) in (None, "List[Unknown]"):
                expr.type = container_type
        elif name == "DictLiteralExpr" and not expr.keys:
            if getattr(expr, "type", None) in (None, "Dict[Unknown,Unknown]"):
                expr.type = container_type
        elif name == "ListLiteralExpr" and not expr.elements:
            # Check if target is SIMDMatrix
            if container_type.startswith("SIMDMatrix["):
                expr.type = container_type
        return expr

    def _bind_call_arguments(self, qname, label, params, expr):
        """Normalize a call's args into the fixed positional slots plus containers."""
        if getattr(expr, "_args_bound", False):
            return expr.args

        var_spec, kw_spec = self.func_var_sigs.get(qname, (None, None))
        fixed_count = len(params) - (1 if var_spec else 0) - (1 if kw_spec else 0)
        fixed = params[:fixed_count]

        positional = list(expr.args or [])
        star_args = list(expr.star_args or [])
        star_kwargs = list(expr.star_kwargs or [])
        kwargs = list(expr.kwargs or [])

        # Plain positional calls keep their defaults in the shared IR lowering
        # path.  Only variadic calls need parser-side slot normalization.
        if (var_spec is None and kw_spec is None and not star_args
                and not star_kwargs and not kwargs):
            return expr.args

        list_expr = None
        if len(positional) > fixed_count:
            if var_spec is None:
                # Let the existing arity check report its established message.
                return expr.args
            extra = positional[fixed_count:]
            if star_args:
                self.give_error(
                    f"{label} cannot mix extra positional arguments with *arguments"
                )
            list_expr = ListLiteralExpr(extra)
            list_expr.type = var_spec[1]
            if not self._try_adapt_literal(
                list_expr, "List[Unknown]", var_spec[1]
            ):
                self.give_error(
                    f"{label} variadic argument expects type {var_spec[1][5:-1]}"
                )
            positional = positional[:fixed_count]

        slots = [None] * fixed_count
        for i, arg in enumerate(positional):
            slots[i] = arg

        if star_args:
            if var_spec is None:
                self.give_error(f"{label} does not accept *arguments")
            if len(star_args) > 1:
                self.give_error(f"{label} accepts at most one *arguments value")
            list_expr = self._coerce_empty_container(star_args[0], var_spec[1])

        dict_keys = []
        dict_values = []
        seen_kw = set()
        for key, value in kwargs:
            if key in [p[0] for p in fixed]:
                idx = [p[0] for p in fixed].index(key)
                if slots[idx] is not None:
                    self.give_error(f"{label} got multiple values for argument '{key}'")
                slots[idx] = value
            elif kw_spec is not None:
                if key in seen_kw:
                    self.give_error(f"{label} got multiple values for keyword '{key}'")
                seen_kw.add(key)
                dict_keys.append(LiteralExpr(Token(TokenType.STRING, key), "String"))
                dict_values.append(value)
            else:
                self.give_error(f"{label} got an unexpected keyword argument '{key}'")

        if star_kwargs:
            if kw_spec is None:
                self.give_error(f"{label} does not accept **keyword arguments")
            if len(star_kwargs) > 1:
                self.give_error(f"{label} accepts at most one **keyword arguments value")
            if dict_keys:
                self.give_error(
                    f"{label} cannot mix keyword arguments with **keyword arguments"
                )
            dict_expr = self._coerce_empty_container(star_kwargs[0], kw_spec[1])
        elif kw_spec is not None:
            dict_keys, dict_values = self._dedupe_dict_literal(
                dict_keys, dict_values
            )
            dict_expr = DictLiteralExpr(dict_keys, dict_values)
            if not self._try_adapt_literal(
                dict_expr, "Dict[Unknown,Unknown]", kw_spec[1]
            ):
                kv = self._dict_parse_inner(kw_spec[1])
                want = kv[1] if kv else kw_spec[1]
                self.give_error(
                    f"{label} keyword argument value expects type "
                    f"{want}, got incompatible type"
                )
        else:
            dict_expr = None

        for i, slot in enumerate(slots):
            if slot is not None:
                continue
            _, _, default = fixed[i]
            if default is None:
                # Let the existing arity check report its established message.
                return expr.args
            slots[i] = default

        normalized = list(slots)
        if var_spec is not None:
            if list_expr is None:
                list_expr = ListLiteralExpr([])
                list_expr.type = var_spec[1]
            normalized.append(list_expr)
        if dict_expr is not None:
            normalized.append(dict_expr)

        expr.args = normalized
        expr.star_args = []
        expr.star_kwargs = []
        expr.kwargs = []
        expr._args_bound = True
        return expr.args

    def detect_expr_type(self, expr):
        t = type(expr).__name__

        if t == "LiteralExpr":
            return expr.type
        if t == "InterpolatedStringExpr":
            return "String"
        if t == "RefExpr":
            inner_type = self.detect_expr_type(expr.inner)
            return inner_type
        if t == "ListLiteralExpr":
            if getattr(expr, "type", None) is not None:
                return expr.type
            if not expr.elements:
                return "List[Unknown]"
            first = self.detect_expr_type(expr.elements[0])
            for i in range(1, len(expr.elements)):
                elem_type = self.detect_expr_type(expr.elements[i])
                if elem_type != first:
                    if not self._try_adapt_literal(
                        expr.elements[i], elem_type, first
                    ):
                        self.give_error(
                            "All elements of a list must have the same type"
                        )
            expr.type = f"List[{first}]"
            return expr.type
        if t == "PythonExpr":
            # Python expressions return PyClass by default (opaque handle)
            return "PyClass"
        if t == "DictLiteralExpr":
            if getattr(expr, "type", None) is not None:
                return expr.type
            if not expr.keys:
                return "Dict[Unknown,Unknown]"
            key_type = self.detect_expr_type(expr.keys[0])
            val_type = self.detect_expr_type(expr.values[0])
            val_types = [val_type]
            for i in range(1, len(expr.keys)):
                kt = self.detect_expr_type(expr.keys[i])
                if kt != key_type:
                    if not self._try_adapt_literal(
                        expr.keys[i], kt, key_type
                    ):
                        self.give_error(
                            "All keys of a dict must have the same type"
                        )
                vt = self.detect_expr_type(expr.values[i])
                if vt != val_type:
                    if not self._try_adapt_literal(expr.values[i], vt, val_type):
                        self.give_error(
                            "All values of a dict must have the same type"
                        )
            expr.type = f"Dict[{key_type},{val_type}]"
            return expr.type
        if t == "IndexExpr":
            obj_type = self.detect_expr_type(expr.obj)
            index_type = self.detect_expr_type(expr.index)
            if isinstance(obj_type, str) and obj_type.startswith("List["):
                if not self._is_integer_type(index_type):
                    self.give_error(f"List index must be an integer, got {index_type}")
                return obj_type[5:-1]
            if isinstance(obj_type, str) and obj_type.startswith("Dict["):
                bracket_content = obj_type[5:-1]
                comma_idx = None
                depth = 0
                for ci, ch in enumerate(bracket_content):
                    if ch == '[':
                        depth += 1
                    elif ch == ']':
                        depth -= 1
                    elif ch == ',' and depth == 0:
                        comma_idx = ci
                        break
                if comma_idx is not None:
                    key_expected = bracket_content[:comma_idx].strip()
                    val_type = bracket_content[comma_idx + 1:].strip()
                else:
                    key_expected = None
                    val_type = bracket_content.strip()
                if index_type != key_expected:
                    if not self._check_assign(
                        expr.index, index_type, key_expected, "Dict index"
                    ) and not self._try_adapt_literal(
                        expr.index, index_type, key_expected
                    ):
                        self.give_error(
                            f"Dict index must be {key_expected}, got {index_type}"
                        )
                return val_type
            if isinstance(obj_type, str) and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                if not self._is_integer_type(index_type):
                    self.give_error(f"String index must be an integer, got {index_type}")
                return "String"
            if is_simd_type(obj_type):
                if not self._is_integer_type(index_type):
                    self.give_error(f"SIMD index must be an integer, got {index_type}")
                elem_type, _ = simd_elem_and_size(obj_type)
                return elem_type
            if is_simdmatrix_type(obj_type):
                if not self._is_integer_type(index_type):
                    self.give_error(f"SIMDMatrix index must be an integer, got {index_type}")
                elem_type, vector_width, _ = simdmatrix_elem_width_rows(obj_type)
                return f"SIMD[{elem_type},{vector_width}]"
            self.give_error(f"'{obj_type}' is not indexable")
        if t == "SliceExpr":
            obj_type = self.detect_expr_type(expr.obj)
            if expr.start is not None:
                start_type = self.detect_expr_type(expr.start)
                if not self._is_integer_type(start_type):
                    self.give_error(f"Slice start must be an integer, got {start_type}")
            if expr.end is not None:
                end_type = self.detect_expr_type(expr.end)
                if not self._is_integer_type(end_type):
                    self.give_error(f"Slice end must be an integer, got {end_type}")
            if is_simd_type(obj_type):
                self.give_error("SIMD values have a fixed length and cannot be sliced")
            if isinstance(obj_type, str) and obj_type.startswith("List["):
                return obj_type
            if isinstance(obj_type, str) and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                return "String"
            self.give_error(f"'{obj_type}' is not sliceable")
        if t == "FieldAccessExpr":
            obj_type = self.detect_expr_type(expr.obj)

            fields = self._fields_of(obj_type)

            if not fields and obj_type not in self.struct_defs and obj_type not in self.class_defs:
                self.give_error(
                    f"'{obj_type}' is not a struct or class, "
                    f"cannot access field '{expr.field}'"
                )

            for field_decl in fields:
                if field_decl.name == expr.field:
                    return field_decl.var_type

            self.give_error(f"'{obj_type}' has no field '{expr.field}'")
        if t == "StructInitExpr":
            struct_name = expr.struct_name

            if struct_name not in self.struct_defs:
                self.give_error(f"Unknown struct '{struct_name}'")

            struct_fields = self.struct_defs[struct_name]

            for fname, fexpr in expr.fields.items():
                found = False
                for decl in struct_fields:
                    if decl.name == fname:
                        found = True
                        expected = decl.var_type
                        actual = self.detect_expr_type(fexpr)
                        if expected != actual:
                            if not self._try_adapt_literal(fexpr, actual, expected):
                                self.give_error(
                                    f"Struct '{struct_name}' field '{fname}' expects {expected}, got {actual}"
                                )
                        break

                if not found:
                    self.give_error(f"Struct '{struct_name}' has no field '{fname}'")

            return struct_name

        if t == "VarExpr":
            name = expr.name

            if name in self.module_aliases:
                self.give_error(f"Module '{name}' cannot be used as a value")

            for scope in reversed(self.scopes):
                if name in scope:
                    return scope[name]

            if name in self.struct_defs:
                return name

            if name in self.class_defs:
                return name

            if name in self.func_sigs:
                # Allow qualified names (module.function) to be used as values
                # for native functions like req.get
                if '.' in name:
                    params, ret_type = self.func_sigs[name]
                    return ret_type
                self.give_error(f"Function '{name}' cannot be used as a value")

            self.give_error(f"Unknown variable or type '{name}'")

        if t == "UnaryExpr":
            if expr.op == "not":
                inner = self.detect_expr_type(expr.expr)
                if inner != "Bool":
                    self.give_error("Operator 'not' requires Bool")
                return "Bool"

            if expr.op in ("-", "+"):
                inner = self.detect_expr_type(expr.expr)
                if is_union_type(inner):
                    for m in union_members(inner):
                        if m not in NUMERIC_TYPES:
                            self.give_error(
                                f"Unary '{expr.op}' requires numeric type, "
                                f"got {inner}"
                            )
                    return inner
                if inner not in NUMERIC_TYPES:
                    self.give_error("Unary '-' requires numeric type")
                return inner

        if t == "CallExpr":
            func_name = expr.func_name

            if func_name in BUILTIN_SIGS:
                if expr.star_args or expr.star_kwargs or expr.kwargs:
                    self.give_error(
                        f"Builtin '{func_name}' does not accept keyword or spread arguments"
                    )
                params = BUILTIN_SIGS[func_name][0]
                for arg, (_, param_type) in zip(expr.args, params):
                    if param_type in ("poly", "poly*"):
                        continue
                    arg_type = self.detect_expr_type(arg)
                    if arg_type != param_type and not self._check_assign(
                        arg, arg_type, param_type, f"Builtin '{func_name}' argument"
                    ):
                        self._try_adapt_literal(arg, arg_type, param_type)
                arg_types = [self.detect_expr_type(a) for a in expr.args]
                try:
                    return builtin_return_type(
                        func_name,
                        arg_types,
                        aggregate_types=self._aggregate_types(),
                    )
                except ValueError as e:
                    self.give_error(str(e))

            if func_name not in self.func_sigs:
                self.give_error(f"Unknown function '{func_name}'")

            params, return_type = self.func_sigs[func_name]
            self._bind_call_arguments(
                func_name, f"Function '{func_name}'", params, expr
            )

            required = sum(1 for p in params if p[2] is None)
            if len(expr.args) < required or len(expr.args) > len(params):
                if required == len(params):
                    self.give_error(
                        f"Function '{func_name}' expects {len(params)} arguments, "
                        f"got {len(expr.args)}"
                    )
                else:
                    self.give_error(
                        f"Function '{func_name}' expects between {required} and "
                        f"{len(params)} arguments, got {len(expr.args)}"
                    )

            for (arg_expr, (param_name, param_type, _)) in zip(expr.args, params):
                # Special handling for PyClass parameters with dict literals:
                # Allow mixed-type dict literals to be passed to Python functions
                if param_type == "PyClass" and type(arg_expr).__name__ == "DictLiteralExpr":
                    # Still run type detection to set types on nested expressions,
                    # but don't enforce uniform value types
                    self._detect_dict_literal_type_for_pyclass(arg_expr)
                    arg_type = "PyClass"
                else:
                    arg_type = self.detect_expr_type(arg_expr)
                if not self._is_valid_type(param_type):
                    self.give_error(f"Unknown type '{param_type}'")
                if arg_type != param_type:
                    if not self._check_assign(arg_expr, arg_type, param_type,
                                              f"Argument '{param_name}'"):
                        if not self._try_adapt_literal(arg_expr, arg_type, param_type):
                            self.give_error(
                                f"Function '{func_name}' argument '{param_name}' "
                                f"expects type {param_type}, got {arg_type}"
                            )

            return return_type

        if t == "BinaryExpr":
            left = self.detect_expr_type(expr.left)
            right = self.detect_expr_type(expr.right)

            if is_simd_type(left) or is_simd_type(right):
                if left != right:
                    self.give_error(
                        f"SIMD operator '{expr.op}' requires matching types, "
                        f"got '{left}' and '{right}'"
                    )
                if expr.op in ("+", "-", "*", "/", "//", "%"):
                    return left
                if expr.op in ("<", ">", "<=", ">=", "==", "!="):
                    return simd_with_leaf(left, "Bool")
                self.give_error(f"SIMD does not support operator '{expr.op}'")

            if is_union_type(left) or is_union_type(right):
                lms = union_members(left) if is_union_type(left) else [left]
                rms = union_members(right) if is_union_type(right) else [right]

                if expr.op in ("and", "or"):
                    self.give_error(
                        "Boolean operators require Bool operands, "
                        f"not {left} vs {right}"
                    )

                if expr.op in ("<", ">", "<=", ">=", "==", "!="):
                    for lm in lms:
                        for rm in rms:
                            if common_numeric_type(lm, rm) is None:
                                self.give_error(
                                    f"Type mismatch in comparison: "
                                    f"{left} vs {right}"
                                )
                    return "Bool"

                if expr.op == "+" and "String" in lms and "String" in rms:
                    other = (set(lms) | set(rms)) - {"String"}
                    if not other:
                        return "String"

                if expr.op in ("+", "-", "*", "/", "**", "%", "//"):
                    result_members = set()
                    for lm in lms:
                        for rm in rms:
                            common = common_numeric_type(lm, rm)
                            if common is None:
                                self.give_error(
                                    f"Type mismatch in arithmetic: "
                                    f"{left} vs {right}"
                                )
                            result_members.add(common)
                    if len(result_members) == 1:
                        return result_members.pop()
                    return union_str(result_members)

                self.give_error(f"Unknown operator '{expr.op}'")

            if left != right:
                if self._try_adapt_literal(expr.left, left, right):
                    left = right
                elif self._try_adapt_literal(expr.right, right, left):
                    right = left

            if expr.op in ("<", ">", "<=", ">=", "==", "!="):
                if left != right:
                    self.give_error(f"Type mismatch in comparison: {left} vs {right}")
                if expr.op in ("==", "!="):
                    if left not in NUMERIC_TYPES and left not in ("Bool", "String", "NoneType", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                        self.give_error(
                            f"Equality comparison is not supported for type '{left}'"
                        )
                else:
                    if left not in NUMERIC_TYPES and left not in ("String", "Bool", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                        self.give_error(
                            f"Ordering comparison is not supported for type '{left}'"
                        )
                return "Bool"

            if expr.op in ("and", "or"):
                if left != "Bool" or right != "Bool":
                    self.give_error("Boolean operators require Bool operands")
                return "Bool"

            if expr.op == "+" and left in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString") and right in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                return "String"

            if expr.op in ("+", "-", "*", "/", "**", "%", "//"):
                if left != right:
                    self.give_error(f"Type mismatch in arithmetic: {left} vs {right}")
                if expr.op in ("/", "//", "%"):
                    const_val = self._const_eval(expr.right)
                    is_zero = False
                    if const_val is not None:
                        val, _ = const_val
                        is_zero = (val == 0)
                    elif type(expr.right).__name__ == "LiteralExpr" and expr.right.value.value == "0":
                        is_zero = True

                    if is_zero:
                        self.give_error("Division by zero is not allowed")
                return left

            self.give_error(f"Unknown operator '{expr.op}'")
        if t == "CastExpr":
            if hasattr(expr, 'line'):
                self._error_line = expr.line
            inner_type = self.detect_expr_type(expr.expr)
            numeric_or_str = NUMERIC_TYPES + ("String", "Bool", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString")
            if is_union_type(inner_type):
                if not all(m in numeric_or_str for m in union_members(inner_type)):
                    self.give_error(
                        f"Cannot cast type '{inner_type}' to '{expr.target_type}'"
                    )
            elif inner_type not in numeric_or_str:
                self.give_error(f"Cannot cast type '{inner_type}' to '{expr.target_type}'")
            if expr.target_type not in NUMERIC_TYPES + ("Bool", "String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                self.give_error(f"Unknown cast target type '{expr.target_type}'")
            if not is_union_type(inner_type):
                self._try_adapt_literal(expr.expr, inner_type, expr.target_type)
            self._error_line = None
            return expr.target_type
        if t == "MethodCallExpr":
            obj_type = self.detect_expr_type(expr.obj)
            expr.obj_type = obj_type

            if (
                isinstance(obj_type, str)
                and obj_type.startswith("List[")
                and expr.method in ("append", "pop", "insert", "remove", "reserve", "with_capacity")
            ):
                if expr.star_args or expr.star_kwargs or expr.kwargs:
                    self.give_error(
                        f"List method '{expr.method}' does not accept keyword or spread arguments"
                    )
                self._check_list_mutator(
                    expr,
                    obj_type,
                    obj_type[5:-1],
                )
                return obj_type

            if is_simd_type(obj_type):
                if expr.method in ("append", "pop", "insert", "remove", "clear", "extend"):
                    self.give_error(
                        f"SIMD has a fixed length and cannot be resized "
                        f"with '{expr.method}'"
                    )
                if expr.method == "sum":
                    # SIMD.sum() returns the horizontal sum of all lanes
                    expr.ret_type = simd_leaf_type(obj_type)
                    return expr.ret_type
                self.give_error(
                    f"SIMD has no method '{expr.method}'. Use v[i] to access lanes"
                )

            if obj_type in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                # Dynamic Python handle: allow any method call.
                # Arguments are type-checked normally; no static method signature required.
                for arg_expr in expr.args:
                    self.detect_expr_type(arg_expr)
                for _, kw_expr in expr.kwargs:
                    self.detect_expr_type(kw_expr)
                for s in (expr.star_args or []):
                    if isinstance(s, list):
                        continue
                    self.detect_expr_type(s)
                if expr.star_kwargs is not None and not isinstance(expr.star_kwargs, list):
                    self.detect_expr_type(expr.star_kwargs)
                
                # Infer return type based on method name
                if expr.method == "to_string":
                    expr.ret_type = "PyString"
                    return "PyString"
                elif expr.method in ("upper", "lower", "strip", "lstrip", "rstrip", "split", "replace", "join", "format"):
                    expr.ret_type = "PyString"
                    return "PyString"
                elif expr.method in ("len", "length", "size", "count"):
                    expr.ret_type = "PyInt"
                    return "PyInt"
                elif expr.method in ("keys", "values", "items"):
                    expr.ret_type = "PyList"
                    return "PyList"
                elif expr.method in ("get", "pop"):
                    expr.ret_type = "PyClass"
                    return "PyClass"
                else:
                    expr.ret_type = "PyClass"
                    return "PyClass"

            # Safety net: if we reach here, obj_type wasn't recognized but we should still return something
            # This handles edge cases where obj_type is a Py* type but not in the expected tuple
            if isinstance(obj_type, str) and obj_type.startswith("Py"):
                expr.ret_type = "PyClass"
                return "PyClass"

            if obj_type not in self.class_defs:
                self.give_error(
                    f"'{obj_type}' is not a class, "
                    f"cannot call method '{expr.method}'"
                )

            owner = self._resolve_method_owner(obj_type, expr.method)
            if owner is None:
                self.give_error(f"Class '{obj_type}' has no method '{expr.method}'")
            expr.owner = owner

            func_name = self.class_method_map[owner][expr.method]
            expr.func_name = func_name

            if func_name not in self.func_sigs:
                if func_name in self._pending_inferred:
                    self.give_error(
                        f"Method '{expr.method}' must declare a return type "
                        f"before it is called"
                    )
                self.give_error(f"Unknown method '{expr.method}'")

            params, ret_type = self.func_sigs[func_name]
            self._bind_call_arguments(
                func_name, f"Method '{expr.method}'", params[1:], expr
            )

            required = sum(1 for p in params[1:] if p[2] is None)
            if len(expr.args) < required or len(expr.args) > len(params) - 1:
                if required == len(params) - 1:
                    self.give_error(
                        f"Method '{expr.method}' expects {required} arguments, "
                        f"got {len(expr.args)}"
                    )
                else:
                    self.give_error(
                        f"Method '{expr.method}' expects between {required} and "
                        f"{len(params) - 1} arguments, got {len(expr.args)}"
                    )

            for (arg_expr, (param_name, param_type, _)) in zip(expr.args, params[1:]):
                arg_type = self.detect_expr_type(arg_expr)
                if not self._is_valid_type(param_type):
                    self.give_error(f"Unknown type '{param_type}'")
                if arg_type != param_type:
                    if not self._check_assign(arg_expr, arg_type, param_type,
                                              f"Argument '{param_name}'"):
                        if not self._try_adapt_literal(arg_expr, arg_type, param_type):
                            self.give_error(
                                f"Method '{expr.method}' argument '{param_name}' "
                                f"expects type {param_type}, got {arg_type}"
                            )

            expr.ret_type = ret_type
            return ret_type
        if t == "ClassInitExpr":
            class_name = expr.class_name

            if class_name not in self.class_defs:
                self.give_error(f"Unknown class '{class_name}'")

            owner = self._resolve_init(class_name)
            if owner is not None:
                func_name = self.class_method_map[owner]["__init__"]
                expr.init_name = func_name
                params, _ = self.func_sigs[func_name]
                self._bind_call_arguments(
                    func_name, f"Class '{class_name}' '__init__'", params[1:], expr
                )
                required = sum(1 for p in params[1:] if p[2] is None)
                if len(expr.args) < required or len(expr.args) > len(params) - 1:
                    if required == len(params) - 1:
                        self.give_error(
                            f"Class '{class_name}' '__init__' expects "
                            f"{required} arguments, got {len(expr.args)}"
                        )
                    else:
                        self.give_error(
                            f"Class '{class_name}' '__init__' expects between "
                            f"{required} and {len(params) - 1} arguments, "
                            f"got {len(expr.args)}"
                        )
                for (arg_expr, (param_name, param_type, _)) in zip(expr.args, params[1:]):
                    arg_type = self.detect_expr_type(arg_expr)
                    if not self._is_valid_type(param_type):
                        self.give_error(f"Unknown type '{param_type}'")
                    if arg_type != param_type:
                        if not self._check_assign(arg_expr, arg_type, param_type,
                                                  f"Argument '{param_name}'"):
                            if not self._try_adapt_literal(arg_expr, arg_type, param_type):
                                self.give_error(
                                    f"Class '{class_name}' '__init__' argument "
                                    f"'{param_name}' expects type {param_type}, "
                                    f"got {arg_type}"
                                )
            elif expr.args or expr.star_args or expr.star_kwargs or expr.kwargs:
                self.give_error(
                    f"Class '{class_name}' has no '__init__' taking arguments"
                )

            return class_name
        self.give_error("Unknown expression type")
    def _const_eval(self, expr):

        t = type(expr).__name__
        
        if t == "LiteralExpr":
            val = expr.value.value
            if expr.type in ALL_INT_TYPES:
                return (int(val), expr.type)
            if expr.type in FLOAT_TYPES:
                return (float(val), expr.type)
            return None
        
        if t == "UnaryExpr":
            inner = self._const_eval(expr.expr)
            if inner is None:
                return None
            val, typ = inner
            if expr.op == "-":
                return (-val, typ)
            if expr.op == "+":
                return (val, typ)
            return None
        
        if t == "BinaryExpr":
            left = self._const_eval(expr.left)
            right = self._const_eval(expr.right)
            if left is None or right is None:
                return None
            lval, ltyp = left
            rval, rtyp = right
            
            if ltyp != rtyp:
                return None
                
            op = expr.op
            try:
                if op == "+":
                    return (lval + rval, ltyp)
                elif op == "-":
                    return (lval - rval, ltyp)
                elif op == "*":
                    return (lval * rval, ltyp)
                elif op == "/":
                    if rval == 0:
                        self.give_error("Division by zero in constant expression")
                    return (lval / rval, ltyp)
                elif op == "//":
                    if rval == 0:
                        self.give_error("Division by zero in constant expression")
                    return (lval // rval, ltyp)
                elif op == "%":
                    if rval == 0:
                        self.give_error("Division by zero in constant expression")
                    return (lval % rval, ltyp)
                elif op == "**":
                    return (lval ** rval, ltyp)
            except ZeroDivisionError:
                self.give_error("Division by zero in constant expression")
        
        return None
    def parse_return(self):
        if self._in_init:
            self.give_error("'__init__' cannot have explicit return statements")

        if self.return_type is None:
            if self._infer_return:
                tokens = self.current_line

                if len(tokens) == 1:
                    value = LiteralExpr(Token(TokenType.NONE, "None"), "NoneType")
                    if (
                        self._inferred_ret is not None
                        and self._inferred_ret != "NoneType"
                    ):
                        self.give_error(
                            f"Inconsistent return types in method: "
                            f"expected {self._inferred_ret}, got NoneType"
                        )
                    self._inferred_ret = "NoneType"
                    return ReturnStmt("NoneType", value)

                expr = self.parse_expr(tokens[1:])
                detected = self.detect_expr_type(expr)
                if self._inferred_ret is None:
                    self._inferred_ret = detected
                elif self._inferred_ret != detected:
                    self.give_error(
                        f"Inconsistent return types in method: "
                        f"expected {self._inferred_ret}, got {detected}"
                    )
                return ReturnStmt(detected, expr)
            if self._in_comptime:
                tokens = self.current_line
                expr = self.parse_expr(tokens[1:])
                detected = self.detect_expr_type(expr)
                return ReturnStmt(detected, expr)
            self.give_error("Return outside function")

        tokens = self.current_line

        if len(tokens) == 1:
            value = LiteralExpr(Token(TokenType.NONE, "None"), "NoneType")
            if self.return_type != "NoneType":
                self.give_error(f"Expected {self.return_type}, got NoneType")
            return ReturnStmt(self.return_type, value)

        expr = self.parse_expr(tokens[1:])

        detected = self.detect_expr_type(expr)

        if detected != self.return_type:
            if not self._check_assign(expr, detected, self.return_type,
                                      "Return statement"):
                if not self._try_adapt_literal(expr, detected, self.return_type):
                    self.give_error(f"Expected {self.return_type}, got {detected}")
            else:
                # In kerneldef, implicit narrowing (e.g., Int64 -> Int32) is allowed
                # but requires an explicit cast in the IR. Insert a cast expression.
                if self._in_kerneldef and detected in ALL_INT_TYPES and self.return_type in ALL_INT_TYPES:
                    detected_width = int(detected[3:]) if detected.startswith("Int") else int(detected[4:])
                    return_width = int(self.return_type[3:]) if self.return_type.startswith("Int") else int(self.return_type[4:])
                    if detected_width > return_width:
                        expr = CastExpr(self.return_type, expr)
                        expr.line = getattr(self, 'current_line_number', None)

        return ReturnStmt(self.return_type, expr)
    def parse_break(self):
        tokens = self.current_line

        if len(tokens) > 1:
            self.give_error("'break' does not take arguments")

        if self._loop_depth == 0:
            self.give_error("'break' outside of a loop")

        return BreakStmt()
    def parse_continue(self):
        tokens = self.current_line

        if len(tokens) > 1:
            self.give_error("'continue' does not take arguments")

        if self._loop_depth == 0:
            self.give_error("'continue' outside of a loop")

        return ContinueStmt()
    def parse_variable_decl(self, allow_union=True):
        # Allow at module level (outside functions/structs/classes)
        if self._in_function or self._in_struct or self._in_class:
            # inside function/struct/class: normal local variable
            pass
        # else module-level variable, allowed
        
        tokens = self.current_line

        name = tokens[0].value

        i = 2
        var_type, i = self.parse_type_from_tokens(
            tokens, "variable declaration", i, allow_union=allow_union
        )

        if i >= len(tokens):
            self.declare_var(name, var_type)
            return VarDecl(name, var_type, None)
        expr_tokens = tokens[i + 1:]

        if (
            len(expr_tokens) == 2
            and expr_tokens[0].type == TokenType.IDENT
            and expr_tokens[1].type == TokenType.CARET
        ):
            expr = RefExpr(VarExpr(expr_tokens[0].value))
        elif tokens[i].type in (
            TokenType.PLUS_ASSIGN,
            TokenType.MINUS_ASSIGN,
            TokenType.MUL_ASSIGN,
            TokenType.DIV_ASSIGN,
            TokenType.MOD_ASSIGN,
            TokenType.FLOORDIV_ASSIGN,
        ):
            op = tokens[i].value[:-1]
            expr = self._desugar_operator(
                BinaryExpr(VarExpr(name), op, self.parse_expr(expr_tokens))
            )
        else:
            expr = self.parse_expr(expr_tokens)

        self._coerce_union_container_literal(expr, var_type)

        detected = self.detect_expr_type(expr)

        # Special handling: PythonExpr can adapt to Py* target types
        if var_type in ("PyString", "PyClass", "PyDict", "PyList", "PyInt", "PyFloat", "PyBool"):
            if detected == "PyClass" and type(expr).__name__ == "PythonExpr":
                # Python expression can adapt to the target Py* type
                self._set_expr_type(expr, var_type)
                detected = var_type

        is_literal = (
            self._is_const_int_expr(expr) and var_type in self._INT_TYPES
        ) or (
            self._is_const_float_expr(expr) and var_type in self._FLOAT_TYPES
        )

        assign_ok = False
        if detected != var_type:
            assign_ok = self._check_assign(expr, detected, var_type,
                                  f"Variable '{name}'")

        if detected != var_type and (var_type.startswith(("List[", "Dict[")) or var_type.startswith("SIMDMatrix[")):
            self._coerce_empty_container(expr, var_type)
            # Re-detect type after coercion
            detected = self.detect_expr_type(expr)
        
        if detected != var_type and not assign_ok:
            if is_literal:
                self._set_expr_type(expr, var_type)
                self._check_literal_range(expr,var_type)
            elif self._try_adapt_literal(expr, detected, var_type):
                pass
            else:
                self.give_error(f"Variable '{name}' expects type {var_type}, got {detected}")
        if isinstance(expr, RefExpr) and isinstance(expr.inner, VarExpr):
            self.aliases[name] = expr.inner.name

        self.declare_var(name, var_type)
        self._narrow_var(name, detected, var_type)
        self.modified_stack[-1].add(name)

        return VarDecl(name, var_type, expr)

    _INT_TYPES = ALL_INT_TYPES
    _FLOAT_TYPES = FLOAT_TYPES

    def _check_list_mutator(self, expr, list_type, elem_type):
        """Validate and annotate a call to a ``List`` mutator method
        ``append``/``pop``/``insert``/``remove`` (``xs.append(...)``)."""
        method = expr.method

        if method == "pop":
            if len(expr.args) != 0:
                self.give_error(
                    f"Method 'pop' expects 0 arguments, got {len(expr.args)}"
                )
        elif method in ("append", "remove"):
            if len(expr.args) != 1:
                self.give_error(
                    f"Method '{method}' expects 1 argument, got {len(expr.args)}"
                )
            arg_type = self.detect_expr_type(expr.args[0])
            if arg_type != elem_type:
                if not self._check_assign(
                    expr.args[0], arg_type, elem_type, "Argument"
                ):
                    if not self._try_adapt_literal(
                        expr.args[0], arg_type, elem_type
                    ):
                        self.give_error(
                            f"Method '{method}' expects type {elem_type}, got {arg_type}"
                        )
        elif method == "reserve":
            if len(expr.args) != 1:
                self.give_error(
                    f"Method 'reserve' expects 1 argument, got {len(expr.args)}"
                )
            index_type = self.detect_expr_type(expr.args[0])
            if not self._is_integer_type(index_type):
                self.give_error(
                    f"Method 'reserve' expects an integer, got {index_type}"
                )
            expr.func_name = "list.reserve"
            expr.ret_type = list_type
        elif method == "with_capacity":
            if len(expr.args) != 1:
                self.give_error(
                    f"Method 'with_capacity' expects 1 argument, got {len(expr.args)}"
                )
            index_type = self.detect_expr_type(expr.args[0])
            if not self._is_integer_type(index_type):
                self.give_error(
                    f"Method 'with_capacity' expects an integer, got {index_type}"
                )
            expr.func_name = "list.with_capacity"
            expr.ret_type = list_type
        elif method == "reserve" and obj_type.startswith("List[") and len(expr.args) == 1:
            # Handle List[T].reserve(n) as instance method
            pass  # Already handled below
        else:
            if len(expr.args) != 2:
                self.give_error(
                    f"Method 'insert' expects 2 arguments, got {len(expr.args)}"
                )
            index_type = self.detect_expr_type(expr.args[0])
            if not self._is_integer_type(index_type):
                self.give_error(
                    f"Method 'insert' index must be an integer, got {index_type}"
                )
            arg_type = self.detect_expr_type(expr.args[1])
            if arg_type != elem_type:
                if not self._check_assign(
                    expr.args[1], arg_type, elem_type, "Argument"
                ):
                    if not self._try_adapt_literal(
                        expr.args[1], arg_type, elem_type
                    ):
                        self.give_error(
                            f"Method 'insert' expects type {elem_type}, got {arg_type}"
                        )
        expr.func_name = method
        expr.ret_type = list_type

    def _is_integer_type(self, value_type):
        """True for a concrete integer or a union made only of integers."""
        if value_type in ALL_INT_TYPES:
            return True
        return is_union_type(value_type) and all(
            member in ALL_INT_TYPES for member in union_members(value_type)
        )

    def _mark_nested_lists_for_boxing(self, expr):
        """Recursively mark nested list literals for boxing when a dict is boxed."""
        # Check if this is a list literal
        if type(expr).__name__ == "ListLiteralExpr":
            expr._box_to_py = "list"
            return
        # Recurse into dict values
        if type(expr).__name__ == "DictLiteralExpr":
            for v in expr.values:
                self._mark_nested_lists_for_boxing(v)
            return
        # Recurse into other composite expressions
        if hasattr(expr, 'args'):
            for arg in expr.args:
                self._mark_nested_lists_for_boxing(arg)
        elif hasattr(expr, 'elements'):
            for elem in expr.elements:
                self._mark_nested_lists_for_boxing(elem)
        elif hasattr(expr, 'values'):
            for val in expr.values:
                self._mark_nested_lists_for_boxing(val)

    def _check_assign(self, expr, value_type, target_type, what):
        """Strict compile-time check when assigning ``value_type`` to a
        ``target_type``. Returns True when the value is accepted; raises a
        compile error otherwise. Only union-typed targets are handled here;
        concrete targets fall through to the literal-adaptation logic."""
        # Python interop handles are opaque types.
        # Python handle types are interchangeable (opaque Python object handles),
        # but they are NOT implicitly assignable from/to plain String.
        py_handles = {"PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"}
        if target_type in py_handles and value_type in py_handles:
            return True
        
        # Allow Threadon Dict/List literals to be assigned to PyDict/PyList/PyClass
        # These will be boxed to Python objects at runtime
        if target_type in ("PyDict", "PyClass") and isinstance(value_type, str) and value_type.startswith("Dict["):
            # Mark expr for boxing
            expr._box_to_py = "dict"
            # Also mark any nested list literals for boxing
            self._mark_nested_lists_for_boxing(expr)
            return True
        if target_type in ("PyList", "PyClass") and isinstance(value_type, str) and value_type.startswith("List["):
            expr._box_to_py = "list"
            return True
        
        # Allow native numeric/bool types to be assigned to PyFloat/PyInt/PyBool
        # These will be boxed to Python objects at runtime
        if target_type == "PyFloat" and value_type in FLOAT_TYPES:
            expr._box_to_py = "float"
            return True
        if target_type == "PyInt" and value_type in ALL_INT_TYPES:
            expr._box_to_py = "int"
            return True
        if target_type == "PyBool" and value_type == "Bool":
            expr._box_to_py = "bool"
            return True
        
        if (target_type in py_handles) != (value_type in py_handles):
            # One is a python handle and the other is not.
            # Allow explicit-looking boundary? No: keep strict to avoid silent misuse.
            # (String literals should not become Python handle types implicitly.)
            if target_type in py_handles and value_type in ("String",):
                self.give_error(f"{what} expects type {target_type}, got {value_type}")
            if value_type in py_handles and target_type in ("String",):
                self.give_error(f"{what} expects type {target_type}, got {value_type}")

        if is_union_type(target_type):
            members = union_members(target_type)
            if is_union_type(value_type):
                if value_type == target_type:
                    return True
                if set(union_members(value_type)).issubset(members):
                    return True
                self.give_error(
                    f"{what} expects type {target_type}, got {value_type}"
                )
            if value_type in members:
                return True
            # An integer literal may fit a narrower union member (or promote
            # to a float member when the caller allowed numeric promotion).
            if self._try_adapt_literal(expr, value_type, target_type):
                return True
            self.give_error(
                f"{what} expects type {target_type}, got {value_type}"
            )
        if is_union_type(value_type):
            self.give_error(
                f"{what} expects type {target_type}, got {value_type}"
            )
        # Allow scalar broadcast to SIMD type: Float32 -> SIMD[Float16,3], Int32 -> SIMD[Int8,4], etc.
        if is_simd_type(target_type) and not is_simd_type(value_type):
            elem_type, _ = simd_elem_and_size(target_type)
            # Allow numeric types to broadcast to SIMD (with implicit cast to element type)
            if elem_type in NUMERIC_TYPES and value_type in NUMERIC_TYPES:
                return True
        # In kerneldef functions, allow implicit narrowing from larger
        # integer types to smaller ones (e.g., Int64 -> Int32) when
        # the value is not a literal that should be widened.
        if self._in_kerneldef and value_type in ALL_INT_TYPES and target_type in ALL_INT_TYPES:
            # Allow narrowing (larger -> smaller) but not widening (smaller -> larger)
            # for non-literals. Literals are handled by the is_literal check below.
            value_width = int(value_type[3:]) if value_type.startswith("Int") else int(value_type[4:])
            target_width = int(target_type[3:]) if target_type.startswith("Int") else int(target_type[4:])
            if value_width >= target_width:
                return True
        return False

    def _adapt_container_part(self, expr, value_type, target_type, what):
        """Check or adapt one dict key/value, including non-union siblings."""
        if value_type == target_type:
            return True
        if self._check_assign(expr, value_type, target_type, what):
            return True
        return self._try_adapt_literal(expr, value_type, target_type)

    def _is_const_expr(self, e):
        t = type(e).__name__
        if t == "LiteralExpr":
            return True
        if t == "BinaryExpr" and e.op in ("+", "-", "*", "/", "//", "%", "**"):
            return self._is_const_expr(e.left) and self._is_const_expr(e.right)
        if t == "UnaryExpr" and e.op in ("+", "-"):
            return self._is_const_expr(e.expr)
        return False
    def _is_kernel_type(self, t):
        """Whether a type is allowed in a kerneldef signature."""
        if t in ALL_INT_TYPES or t in FLOAT_TYPES or t == "Bool" or t == "NoneType":
            return True
        if is_list_type(t):
            return self._is_kernel_type(t[5:-1])
        if is_simd_type(t):
            elem, _ = simd_elem_and_size(t)
            return self._is_kernel_type(elem)
        if is_simdmatrix_type(t):
            elem, _, _ = simdmatrix_elem_width_rows(t)
            return self._is_kernel_type(elem)
        if is_union_type(t):
            return all(
                member in ALL_INT_TYPES or member in FLOAT_TYPES or member == "Bool"
                for member in union_members(t)
            )
        return False

    def _validate_kernel_type(self, t, what):
        if not self._is_kernel_type(t):
            self.give_error(
                f"kerneldef {what} must be an integer, float, Bool, List or SIMD type, got '{t}'"
            )

    def _detect_dict_literal_type_for_pyclass(self, expr):
        """Type-check a dict literal for PyClass context.
        Runs type detection on nested expressions but doesn't enforce uniform value types."""
        if getattr(expr, "type", None) is not None:
            return
        if not expr.keys:
            expr.type = "Dict[Unknown,Unknown]"
            return
        # Type-check keys
        key_type = self.detect_expr_type(expr.keys[0])
        for i in range(1, len(expr.keys)):
            kt = self.detect_expr_type(expr.keys[i])
            if kt != key_type:
                self._try_adapt_literal(expr.keys[i], kt, key_type)
        # Type-check values but don't enforce uniform type
        for i in range(len(expr.values)):
            self.detect_expr_type(expr.values[i])
        expr.type = "PyClass"

    def _is_valid_type(self, t):
        if is_group(t):
            return True
        if is_union_type(t):
            return all(self._is_valid_type(m) for m in union_members(t))
        if t in VALID_PRIMITIVE_TYPES:
            return True
        if t in self.struct_defs:
            return True
        if t in self.struct_import_aliases.values():
            return True
        if t in self.class_defs:
            return True
        if t in self.class_import_aliases.values():
            return True
        if is_simd_type(t):
            return is_valid_simd_type(t, allow_bool=True)
        if is_simdmatrix_type(t):
            return is_valid_simdmatrix_type(t)
        if isinstance(t, str) and t.startswith("List[") and t.endswith("]"):
            return self._is_valid_type(t[5:-1])
        if isinstance(t, str) and t.startswith("Dict[") and t.endswith("]"):
            inner = t[5:-1]
            comma_idx = None
            depth = 0
            for ci, ch in enumerate(inner):
                if ch == '[':
                    depth += 1
                elif ch == ']':
                    depth -= 1
                elif ch == ',' and depth == 0:
                    comma_idx = ci
                    break
            if comma_idx is not None:
                k = inner[:comma_idx].strip()
                v = inner[comma_idx + 1:].strip()
            else:
                k = inner.strip()
                v = "Unknown"
            return self._is_valid_type(k) and self._is_valid_type(v)
        if isinstance(t, str) and t.endswith("*") and self._is_valid_type(t[:-1]):
            return True
        return False
    def _is_const_int_expr(self, e):
        t = type(e).__name__
        if t == "LiteralExpr" and e.type in self._INT_TYPES:
            return True
        if t == "BinaryExpr" and e.op in ("+", "-", "*", "/", "//", "%", "**"):
            return self._is_const_int_expr(e.left) and self._is_const_int_expr(e.right)
        if t == "UnaryExpr" and e.op in ("+", "-"):
            return self._is_const_int_expr(e.expr)
        return False

    def _is_const_float_expr(self, e):
        t = type(e).__name__
        if t == "LiteralExpr" and e.type in self._FLOAT_TYPES:
            return True
        if t == "BinaryExpr" and e.op in ("+", "-", "*", "/", "//", "%", "**"):
            return self._is_const_float_expr(e.left) and self._is_const_float_expr(e.right)
        if t == "UnaryExpr" and e.op in ("+", "-"):
            return self._is_const_float_expr(e.expr)
        return False
    def _int_fits(self, val, type_name):
        if type_name.startswith("UInt"):
            width = int(type_name[4:])
            return 0 <= val < (1 << width)
        else:
            width = int(type_name[3:])
            return -(1 << (width - 1)) <= val < (1 << (width - 1))

    def _check_literal_range(self, expr, target_type):
        if target_type not in self._INT_TYPES:
            return
        if not self._is_const_int_expr(expr):
            return
        const_val = self._const_eval(expr)
        if const_val is None:
            return
        val, _ = const_val
        if not self._int_fits(val, target_type):
            self.give_error(f"Integer literal {val} out of range for type '{target_type}'")
    def _set_expr_type(self, e, new_type):
        t = type(e).__name__
        if t == "LiteralExpr":
            if e.type in self._INT_TYPES and new_type in self._INT_TYPES:
                val = int(e.value.value)
                if not self._int_fits(val, new_type):
                    self.give_error(f"Integer literal {val} out of range for type '{new_type}'")
                e.type = new_type
            elif e.type in self._INT_TYPES and new_type in self._FLOAT_TYPES:
                e.value.value = repr(float(int(e.value.value)))
                e.type = new_type
            elif e.type in self._FLOAT_TYPES and new_type in self._FLOAT_TYPES:
                e.type = new_type
        elif t == "BinaryExpr":
            self._set_expr_type(e.left, new_type)
            self._set_expr_type(e.right, new_type)
        elif t == "UnaryExpr":
            # A signed minimum (for example ``-128`` for Int8) is parsed as
            # ``-(128)``.  Checking the positive magnitude against the target
            # rejects a perfectly valid value, and emitting a runtime negate
            # of the wrapped minimum can trigger a debug overflow check.  For
            # constant unary +/-, fold the value into the literal itself and
            # keep the unary node as a neutral ``+`` operation.
            if (
                e.op in ("+", "-")
                and new_type in self._INT_TYPES
                and self._is_const_int_expr(e)
            ):
                folded = self._const_eval(e)
                if folded is not None:
                    val, _ = folded
                    if self._int_fits(val, new_type):
                        inner = e.expr
                        if (
                            type(inner).__name__ == "LiteralExpr"
                            and inner.type in self._INT_TYPES
                        ):
                            inner.value.value = str(val)
                            inner.type = new_type
                            e.op = "+"
                            return
            self._set_expr_type(e.expr, new_type)
    def _dict_parse_inner(self, dict_type):
        """Parse 'Dict[K,V]' into (K, V) or return None."""
        if not dict_type.startswith("Dict[") or not dict_type.endswith("]"):
            return None
        inner = dict_type[5:-1]
        comma_idx = None
        depth = 0
        for ci, ch in enumerate(inner):
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
            elif ch == ',' and depth == 0:
                comma_idx = ci
                break
        if comma_idx is None:
            return None
        return inner[:comma_idx].strip(), inner[comma_idx + 1:].strip()

    def _try_adapt_literal(self, node, node_type, want_type):
        return self._try_adapt_literal_inner(node, node_type, want_type, promote_num=False)

    def _try_adapt_literal_inner(self, node, node_type, want_type, promote_num=False):
        if node_type == want_type:
            return True
        if is_union_type(want_type):
            members = union_members(want_type)
            if node_type in members:
                return True
            candidate = None
            if node_type in self._INT_TYPES:
                candidates = [
                    m for m in members
                    if m in self._INT_TYPES
                    and self._is_const_int_expr(node)
                    and self._int_fits(self._const_eval(node)[0], m)
                ]
                if promote_num and not candidates:
                    candidates = [
                        m for m in members
                        if m in self._FLOAT_TYPES
                        and self._is_const_int_expr(node)
                    ]
                if candidates:
                    candidate = candidates[0]
            elif node_type in self._FLOAT_TYPES:
                candidates = [m for m in members if m in self._FLOAT_TYPES]
                if candidates:
                    candidate = candidates[0]
            elif node_type in ("Bool", "String", "NoneType", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                if node_type in members:
                    candidate = node_type
            if candidate is not None:
                return self._try_adapt_literal_inner(
                    node, node_type, candidate, promote_num=promote_num
                )
            return False
        if is_simd_type(want_type) and type(node).__name__ == "ListLiteralExpr":
            simd_elem, simd_size = simd_elem_and_size(want_type)
            if simd_elem is None or len(node.elements) != simd_size:
                return False
            for elem in node.elements:
                et = self.detect_expr_type(elem)
                if et != simd_elem and not self._try_adapt_literal_inner(
                    elem, et, simd_elem, promote_num=True
                ):
                    return False
            node.type = want_type
            return True
        if (
            isinstance(node_type, str)
            and node_type.startswith("List[")
            and isinstance(want_type, str)
            and want_type.startswith("List[")
        ):
            if type(node).__name__ != "ListLiteralExpr":
                return False
            dst_elem = want_type[5:-1]
            if is_union_type(dst_elem):
                for elem in node.elements:
                    et = self.detect_expr_type(elem)
                    if et != dst_elem and not self._try_adapt_literal_inner(
                        elem, et, dst_elem, promote_num=True
                    ):
                        return False
                node.type = want_type
                return True
            for elem in node.elements:
                elem_type = self.detect_expr_type(elem)
                if elem_type == dst_elem:
                    continue
                if not self._try_adapt_literal_inner(elem, elem_type, dst_elem, promote_num=True):
                    return False
            node.type = want_type
            return True
        if (
            isinstance(node_type, str)
            and node_type.startswith("Dict[")
            and isinstance(want_type, str)
            and want_type.startswith("Dict[")
        ):
            if type(node).__name__ != "DictLiteralExpr":
                return False
            wk = self._dict_parse_inner(want_type)
            dk = self._dict_parse_inner(node_type)
            if wk is None or dk is None:
                return False
            wk_key, wk_val = wk
            dk_key, dk_val = dk
            if is_union_type(wk_key) or is_union_type(wk_val):
                for i in range(len(node.keys)):
                    kt = self.detect_expr_type(node.keys[i])
                    if not self._adapt_container_part(
                        node.keys[i], kt, wk_key, "Dict key"
                    ):
                        return False
                    vt = self.detect_expr_type(node.values[i])
                    if not self._adapt_container_part(
                        node.values[i], vt, wk_val, "Dict value"
                    ):
                        return False
                node.type = want_type
                return True
            for i in range(len(node.keys)):
                kt = self.detect_expr_type(node.keys[i])
                if kt != wk_key:
                    if not self._try_adapt_literal_inner(node.keys[i], kt, wk_key, promote_num=True):
                        return False
                vt = self.detect_expr_type(node.values[i])
                if vt != wk_val:
                    if not self._try_adapt_literal_inner(node.values[i], vt, wk_val, promote_num=True):
                        return False
            node.type = want_type
            return True
        if node_type in self._INT_TYPES and want_type in self._INT_TYPES:
            if self._is_const_int_expr(node):
                self._check_literal_range(node, want_type)
                self._set_expr_type(node, want_type)
                return True
        elif promote_num and node_type in self._INT_TYPES and want_type in self._FLOAT_TYPES:
            if self._is_const_int_expr(node):
                self._set_expr_type(node, want_type)
                return True
        elif node_type in self._FLOAT_TYPES and want_type in self._FLOAT_TYPES:
            if self._is_const_float_expr(node):
                self._set_expr_type(node, want_type)
                return True
        return False
    def parse_struct_init(self, struct_name, tokens):
        fields = {}

        i = 0
        while i < len(tokens):
            if tokens[i].type != TokenType.IDENT:
                self.give_error(f"Expected field name in struct '{struct_name}' initializer")
            fname = tokens[i].value
            if fname in fields:
                self.give_error(f"Duplicate field '{fname}' in struct '{struct_name}' initializer")
            i += 1

            if i >= len(tokens) or tokens[i].type != TokenType.ASSIGN:
                self.give_error(f"Expected '=' after field '{fname}'")
            i += 1

            expr_tokens = []
            depth = 0
            while i < len(tokens):
                tok = tokens[i]
                if tok.type in (
                    TokenType.LBRACKET,
                    TokenType.LPAREN,
                    TokenType.LBRACE,
                ):
                    depth += 1
                elif tok.type in (
                    TokenType.RBRACKET,
                    TokenType.RPAREN,
                    TokenType.RBRACE,
                ):
                    depth -= 1
                if tok.type == TokenType.COMMA and depth == 0:
                    break
                expr_tokens.append(tok)
                i += 1

            expr = self.parse_expr(expr_tokens)

            fields[fname] = expr

            if i < len(tokens) and tokens[i].type == TokenType.COMMA:
                i += 1

        return StructInitExpr(struct_name, fields)

    def parse_augmented_assign(self):
        tokens = self.current_line

        name = tokens[0].value
        op = tokens[1].value[:-1]

        expr_tokens = tokens[2:]
        rhs = self.parse_expr(expr_tokens)

        current_type = self.lookup_var(name)
        var_type = self._lookup_declared(name) or current_type
        rhs_type = self.detect_expr_type(rhs)

        # Special handling: PythonExpr can adapt to Py* target types
        if var_type in ("PyString", "PyClass", "PyDict", "PyList", "PyInt", "PyFloat", "PyBool"):
            if rhs_type == "PyClass" and type(rhs).__name__ == "PythonExpr":
                # Python expression can adapt to the target Py* type
                self._set_expr_type(rhs, var_type)
                rhs_type = var_type

        if not self._is_valid_type(var_type):
            self.give_error(f"Unknown type '{var_type}'")
        if var_type != rhs_type:
            if not self._check_assign(rhs, rhs_type, var_type,
                                      f"Variable '{name}'"):
                # try to adapt literal constants (e.g. 1 -> Int32)
                if (
                    self._is_const_int_expr(rhs) and var_type in self._INT_TYPES
                ) or (
                    self._is_const_float_expr(rhs) and var_type in self._FLOAT_TYPES
                ):
                    self._set_expr_type(rhs, var_type)
                    self._check_literal_range(rhs, var_type)
                elif self._try_adapt_literal(rhs, rhs_type, var_type):
                    pass
                else:
                    self.give_error(
                        f"Variable '{name}' expects type {var_type}, got {rhs_type}"
                    )

        full_expr = self._desugar_operator(BinaryExpr(VarExpr(name), op, rhs))

        result_type = self.detect_expr_type(full_expr)

        self._narrow_var(name, result_type, var_type)
        self.modified_stack[-1].add(name)

        return Assign(name, full_expr)

    def parse_field_assign(self):
        tokens = self.current_line

        name = tokens[0].value
        field = tokens[2].value

        base_type = self.lookup_var(name)

        if base_type not in self.struct_defs and base_type not in self.class_defs:
            self.give_error(
                f"'{name}' is not a struct or class, "
                f"cannot assign to field '{field}'"
            )

        fields = self._fields_of(base_type)

        ftype = None
        for decl in fields:
            if decl.name == field:
                ftype = decl.var_type
                break
        if ftype is None:
            self.give_error(f"'{base_type}' has no field '{field}'")

        rhs = self.parse_expr(tokens[4:])
        rhs_type = self.detect_expr_type(rhs)
        if not self._is_valid_type(rhs_type):
            self.give_error(f"Unknown type '{rhs_type}'")
        if ftype != rhs_type:
            if not self._check_assign(
                rhs, rhs_type, ftype, f"Field '{name}.{field}'"
            ) and not self._try_adapt_literal(rhs, rhs_type, ftype):
                self.give_error(
                    f"Field '{name}.{field}' expects type {ftype}, got {rhs_type}"
                )

        return FieldAssign(name, field, rhs)

    def parse_assign(self):
        tokens = self.current_line

        name = tokens[0].value
        current_type = self.lookup_var(name)
        var_type = self._lookup_declared(name) or current_type

        rhs = self.parse_expr(tokens[2:])
        rhs_type = self.detect_expr_type(rhs)
        if not self._is_valid_type(var_type):
            self.give_error(f"Unknown type '{var_type}'")
        if var_type != rhs_type:
            if not self._check_assign(rhs, rhs_type, var_type,
                                      f"Variable '{name}'"):
                if (
                    self._is_const_int_expr(rhs) and var_type in self._INT_TYPES
                ) or (
                    self._is_const_float_expr(rhs) and var_type in self._FLOAT_TYPES
                ):
                    self._set_expr_type(rhs, var_type)
                    self._check_literal_range(rhs,var_type)
                elif self._try_adapt_literal(rhs, rhs_type, var_type):
                    pass
                else:
                    self.give_error(
                        f"Variable '{name}' expects type {var_type}, got {rhs_type}"
                    )

        self._narrow_var(name, rhs_type, var_type)
        self.modified_stack[-1].add(name)

        return Assign(name, rhs)

    def _is_method_call_stmt(self):
        tokens = self.current_line
        depth = 0
        for k in range(1, len(tokens)):
            tok = tokens[k]
            if tok.type in (TokenType.LPAREN, TokenType.LBRACKET):
                depth += 1
            elif tok.type in (TokenType.RPAREN, TokenType.RBRACKET):
                depth -= 1
            elif (
                depth == 0
                and tok.type == TokenType.DOT
                and k + 2 < len(tokens)
                and tokens[k + 1].type == TokenType.IDENT
                and tokens[k + 2].type == TokenType.LPAREN
            ):
                return True
        return False

    def parse_index_assign(self):
        tokens = self.current_line

        depth = 0
        assign_idx = None
        last_rb = None
        for k in range(1, len(tokens)):
            tok = tokens[k]
            if tok.type in (TokenType.LBRACKET, TokenType.LPAREN):
                depth += 1
            elif tok.type in (TokenType.RBRACKET, TokenType.RPAREN):
                depth -= 1
                if depth == 0 and tok.type == TokenType.RBRACKET:
                    last_rb = k
            elif tok.type == TokenType.ASSIGN and depth == 0:
                assign_idx = k
                break
        if assign_idx is None:
            self.give_error("Expected '=' after index expression")

        target = self.parse_expr(tokens[:assign_idx])
        value = self.parse_expr(tokens[assign_idx + 1:])
        return self._desugar_index_assign(target, value)

    def parse_field_index_assign(self):
        tokens = self.current_line

        depth = 0
        assign_idx = None
        last_rb = None
        for k in range(1, len(tokens)):
            tok = tokens[k]
            if tok.type in (TokenType.LBRACKET, TokenType.LPAREN):
                depth += 1
            elif tok.type in (TokenType.RBRACKET, TokenType.RPAREN):
                depth -= 1
                if depth == 0 and tok.type == TokenType.RBRACKET:
                    last_rb = k
            elif tok.type == TokenType.ASSIGN and depth == 0:
                assign_idx = k
                break
        if assign_idx is None:
            self.give_error("Expected '=' after index expression")

        target = self.parse_expr(tokens[:assign_idx])
        value = self.parse_expr(tokens[assign_idx + 1:])
        return self._desugar_index_assign(target, value)

if __name__ == "__main__":
    code = """
struct Z:
    z: Int32
struct Point:
    x: Int32 = 0
    y: Int32 = 0
    z: Z = Z(z=0)
def add(x: Int32, y: Int32) -> Int32
    if x < 2:
        result: Int32 = x + y * 2
    elif x == 2:
        result: Int32 = x * y
    else: 
        result: Int32 = x + y ** 2
    MyPoint: Point = Point(x=0,y=0)
    result += 2 ** 3 - MyPoint.z.z
    return result
value: Int32 = add(10,87)
is_true: Bool = value > 90
"""
    parser = Parser()
    result = parser.parse(code)

    print_ast(result)
    
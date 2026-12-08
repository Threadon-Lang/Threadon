from dataclasses import fields, is_dataclass

from .builtins import (
    ALL_INT_TYPES,
    BUILTIN_SIGS,
    FLOAT_TYPES,
    is_list_type,
    is_simd_type,
    is_simdmatrix_type,
    is_union_type,
    simd_elem_and_size,
    simdmatrix_elem_width_rows,
    union_members,
)
from .errors import abort, report_warning
from .lexer import Token
from .nodes import LiteralExpr, RefExpr


def iter_functions(ast):
    for node in ast:
        t = type(node).__name__
        if t == "FunctionDef":
            yield node
        elif t == "ClassDef":
            for method in node.methods:
                yield method


class UnreachableChecker:


    def __init__(self):
        self.errors = []

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        for func in iter_functions(ast):
            self.check_function(func)

    def check_function(self, func):
        blocks = self.build_cfg(func)

        reachable = self.compute_reachable(blocks)

        for b in blocks:
            if b["name"] not in reachable:
                self.error(f"Unreachable block '{b['name']}' in function '{func.name}'")

        for b in blocks:
            if b["name"] not in reachable:
                continue
            for stmt, reachable_flag in b["stmts"]:
                if not reachable_flag:
                    self.error(f"Unreachable statement in function '{func.name}'")

    def build_cfg(self, func):
        blocks = []
        entry = self.new_block("entry")
        blocks.append(entry)

        current = entry

        for idx, stmt in enumerate(func.body):
            current = self.process_stmt(stmt, current, blocks)

            if current is None:
                for s in func.body[idx+1:]:
                    self.error(f"Unreachable statement in function '{func.name}'")
                break

        return blocks

    def new_block(self, name):
        return {"name": name, "stmts": [], "succ": []}
    def process_stmt(self, stmt, current_block, blocks):
        t = type(stmt).__name__

        if t == "ReturnStmt":
            current_block["stmts"].append((stmt, True))
            return None

        if t in ("BreakStmt", "ContinueStmt"):
            current_block["stmts"].append((stmt, True))
            return None

        if t == "IfStmt":
            current_block["stmts"].append((stmt, True))

            then_block = self.new_block(f"then_{len(blocks)}")
            blocks.append(then_block)
            current_block["succ"].append(then_block["name"])

            for s in stmt.body:
                tb = self.process_stmt(s, then_block, blocks)
                if tb is None:
                    then_block = None
                    break
                else:
                    then_block = tb

            prev_blocks = []
            if then_block is not None:
                prev_blocks.append(then_block)

            for cond, body in stmt.elif_blocks:
                elif_block = self.new_block(f"elif_{len(blocks)}")
                blocks.append(elif_block)
                current_block["succ"].append(elif_block["name"])

                cb = elif_block
                for s in body:
                    nb = self.process_stmt(s, cb, blocks)
                    if nb is None:
                        cb = None
                        break
                    else:
                        cb = nb

                if cb is not None:
                    prev_blocks.append(cb)

            has_else = bool(stmt.else_body)

            if has_else:
                else_block = self.new_block(f"else_{len(blocks)}")
                blocks.append(else_block)
                current_block["succ"].append(else_block["name"])

                cb = else_block
                for s in stmt.else_body:
                    nb = self.process_stmt(s, cb, blocks)
                    if nb is None:
                        cb = None
                        break
                    else:
                        cb = nb

                if cb is not None:
                    prev_blocks.append(cb)

            # If there's no else, falling through the if is always a live path,
            # even when the taken branches all return.
            if not has_else:
                prev_blocks.append(current_block)

            # Nothing reaches "after the if" -> every path terminated (returned).
            # Don't fabricate a merge block that would be unreachable.
            if not prev_blocks:
                return None

            merge_block = self.new_block(f"merge_{len(blocks)}")
            blocks.append(merge_block)

            for b in prev_blocks:
                if b is current_block:
                    current_block["succ"].append(merge_block["name"])
                else:
                    b["succ"].append(merge_block["name"])

            return merge_block

        if t == "WhileStmt":
            current_block["stmts"].append((stmt, True))

            cond_block = self.new_block(f"whilecond_{len(blocks)}")
            blocks.append(cond_block)
            current_block["succ"].append(cond_block["name"])

            cb = cond_block
            for s in stmt.body:
                nb = self.process_stmt(s, cb, blocks)
                if nb is None:
                    cb = None
                    break
                else:
                    cb = nb

            if cb is not None:
                cb["succ"].append(cond_block["name"])

            merge_block = self.new_block(f"whilemerge_{len(blocks)}")
            blocks.append(merge_block)
            cond_block["succ"].append(merge_block["name"])

            return merge_block

        if t == "ThreadNode":
            current_block["stmts"].append((stmt, True))
            for s in stmt.body:
                self.process_stmt(s, current_block, blocks)
            return current_block

        current_block["stmts"].append((stmt, True))
        return current_block
    def compute_reachable(self, blocks):
        block_map = {b["name"]: b for b in blocks}
        reachable = set()
        work = ["entry"]

        while work:
            bname = work.pop()
            if bname in reachable:
                continue
            reachable.add(bname)
            for succ in block_map[bname]["succ"]:
                work.append(succ)

        return reachable

class ShadowChecker:
    def __init__(self):
        self.errors = []

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        self.visit_block(ast, scope={})

    def visit_block(self, stmts, scope):
        local = scope.copy()

        for stmt in stmts:
            t = type(stmt).__name__

            if t == "VarDecl":
                if stmt.name in local:
                    self.error(f"Variable shadowing detected: '{stmt.name}' redeclared")
                local[stmt.name] = True

            elif t == "IfStmt":
                self.visit_block(stmt.body, local.copy())
                for _, body in stmt.elif_blocks:
                    self.visit_block(body, local.copy())
                if stmt.else_body:
                    self.visit_block(stmt.else_body, local.copy())

            elif t == "WhileStmt":
                self.visit_block(stmt.body, local.copy())

            elif t == "ThreadNode":
                self.visit_block(stmt.body, local.copy())

            elif t == "ComptimeStmt":
                self.visit_block(stmt.body, local.copy())

            elif t == "FunctionDef":
                func_scope = {pname: True for pname, _, _ in stmt.params}
                self.visit_block(stmt.body, func_scope)

            elif t == "ClassDef":
                for method in stmt.methods:
                    method_scope = {pname: True for pname, _, _ in method.params}
                    self.visit_block(method.body, method_scope)

class DuplicateChecker:
    def __init__(self):
        self.global_functions = {}
        self.global_vars = {}

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        for node in ast:
            self.visit(node, scope=self.global_vars)

    def visit(self, node, scope):
        t = type(node).__name__

        if t == "FunctionDef":
            return self.visit_function(node)

        if t == "ClassDef":
            for method in node.methods:
                self.visit_function(method)
            return None

        if t == "VarDecl":
            return self.visit_vardecl(node, scope)

        if t == "Assign":
            return self.visit_assign(node, scope)

        if t == "IfStmt":
            return self.visit_if(node, scope)

        if t == "WhileStmt":
            return self.visit_while(node, scope)

        if t == "ThreadNode":
            thread_scope = scope.copy()
            for stmt in node.body:
                self.visit(stmt, thread_scope)
            return None

        if t == "ComptimeStmt":
            ct_scope = scope.copy()
            for stmt in node.body:
                self.visit(stmt, ct_scope)
            return None

        if t == "ReturnStmt":
            return None

        return None

    def visit_function(self, func):
        if func.name in BUILTIN_SIGS:
            self.error(
                f"Cannot redefine builtin/standard library function '{func.name}'"
            )
        if func.name in self.global_functions:
            self.error(f"Duplicate function '{func.name}'")

        self.global_functions[func.name] = func

        func_scope = {}

        for pname, ptype, _ in func.params:
            func_scope[pname] = True

        for stmt in func.body:
            self.visit(stmt, func_scope)

    def visit_vardecl(self, var, scope):
        if var.name in scope:
            self.error(f"Duplicate variable '{var.name}' in same scope")
        scope[var.name] = True

    def visit_assign(self, node, scope):
        if node.name not in scope and node.name not in getattr(self, 'global_vars', {}):
            self.error(f"Variable '{node.name}' assigned before declaration")

    def visit_if(self, node, parent_scope):
        if_scope = parent_scope.copy()
        elif_scopes = []
        else_scope = parent_scope.copy() if node.else_body else None

        for stmt in node.body:
            self.visit(stmt, if_scope)

        for cond, body in node.elif_blocks:
            s = parent_scope.copy()
            for stmt in body:
                self.visit(stmt, s)
            elif_scopes.append(s)

        if node.else_body:
            for stmt in node.else_body:
                self.visit(stmt, else_scope)
        else:
            # Without an else branch the parser keeps declarations local to
            # each branch, so they must not be promoted to the parent scope.
            return None

        all_scopes = [if_scope] + elif_scopes + [else_scope]

        merged_vars = set().union(*all_scopes)

        common_vars = set.intersection(*map(set, all_scopes))

        partial_vars = merged_vars - common_vars

        for v in partial_vars:
            self.error(
                f"Variable '{v}' declared only in some branches of if/elif/else"
            )

        for v in common_vars:
            parent_scope[v] = True

    def visit_while(self, node, parent_scope):
        while_scope = parent_scope.copy()
        for stmt in node.body:
            self.visit(stmt, while_scope)

class UnusedVariableChecker:
    def __init__(self):
        self.warnings = []

    def warn(self, msg):
        report_warning(msg)

    def check(self, ast):
        global_decl = set()
        global_used = set()

        for node in ast:
            t = type(node).__name__

            if t == "FunctionDef":
                # will be processed later
                pass
            elif t == "ClassDef":
                for method in node.methods:
                    self.check_function(method)
            elif t == "VarDecl":
                global_decl.add(node.name)
                if node.expr:
                    self.visit_expr(node.expr, global_used)
            elif t == "Assign":
                self.visit_expr(node.expr, global_used)
                global_decl.add(node.name)
                global_used.add(node.name)
            elif t == "ThreadNode":
                # module-level thread body may use globals
                for stmt in node.body:
                    self.visit_stmt(stmt, global_decl, global_used)
            elif t == "ComptimeStmt":
                # comptime variables are compile-time constants
                global_decl.add(node.name)
                for stmt in node.body:
                    self.visit_stmt(stmt, global_decl, global_used)
                if node.return_value:
                    self.visit_expr(node.return_value, global_used)

        self._global_decl = global_decl
        self._global_used = global_used

        for node in ast:
            if type(node).__name__ == "FunctionDef":
                self.check_function(node)

        for var in global_decl:
            if var not in global_used:
                self.warn(f"Variable '{var}' declared but never used")

    def check_function(self, func):
        declared = {pname for pname, _, _ in func.params}
        used = set()

        for stmt in func.body:
            self.visit_stmt(stmt, declared, used)

        for p in func.params:
            pname = p[0]
            if pname not in used:
                self.warn(f"Parameter '{pname}' in function '{func.name}' is never used")

        local_decl = declared - {pname for pname, _, _ in func.params}
        for var in local_decl:
            if var not in used:
                self.warn(f"Variable '{var}' in function '{func.name}' declared but never used")

    def visit_stmt(self, stmt, declared, used):
        t = type(stmt).__name__

        if t == "VarDecl":
            declared.add(stmt.name)
            if stmt.expr:
                self.visit_expr(stmt.expr, used)

        elif t == "Assign":
            self.visit_expr(stmt.expr, used)
            declared.add(stmt.name)
            used.add(stmt.name)

        elif t == "FieldAssign":
            used.add(stmt.name)
            self.visit_expr(stmt.expr, used)

        elif t == "AttrDecl":
            if stmt.expr:
                self.visit_expr(stmt.expr, used)

        elif t == "IndexAssign":
            self.visit_expr(stmt.target, used)
            self.visit_expr(stmt.value, used)

        elif t == "ExprStmt":
            self.visit_expr(stmt.expr, used)

        elif t == "ReturnStmt":
            if stmt.value:
                self.visit_expr(stmt.value, used)

        elif t == "IfStmt":
            self.visit_expr(stmt.condition, used)
            for s in stmt.body:
                self.visit_stmt(s, declared, used)
            for cond, body in stmt.elif_blocks:
                self.visit_expr(cond, used)
                for s in body:
                    self.visit_stmt(s, declared, used)
            if stmt.else_body:
                for s in stmt.else_body:
                    self.visit_stmt(s, declared, used)

        elif t == "WhileStmt":
            self.visit_expr(stmt.condition, used)
            for s in stmt.body:
                self.visit_stmt(s, declared, used)

        elif t == "ThreadNode":
            self.visit_expr(stmt.condition, used)
            for s in stmt.body:
                self.visit_stmt(s, declared, used)

    def visit_expr(self, expr, used):
        t = type(expr).__name__

        if t == "VarExpr":
            used.add(expr.name)
            if hasattr(self, '_global_decl') and expr.name in self._global_decl:
                self._global_used.add(expr.name)
        elif t == "CastExpr":
            self.visit_expr(expr.expr, used)
        elif t == "BinaryExpr":
            self.visit_expr(expr.left, used)
            self.visit_expr(expr.right, used)
        elif t == "UnaryExpr":
            self.visit_expr(expr.expr, used)
        elif t == "CallExpr":
            for a in expr.args:
                self.visit_expr(a, used)
        elif t == "StructInitExpr":
            for e in expr.fields.values():
                self.visit_expr(e, used)
        elif t == "FieldAccessExpr":
            self.visit_expr(expr.obj, used)
        elif t == "MethodCallExpr":
            self.visit_expr(expr.obj, used)
            for a in expr.args:
                self.visit_expr(a, used)
        elif t == "ClassInitExpr":
            for a in expr.args:
                self.visit_expr(a, used)
        elif t == "IndexExpr":
            self.visit_expr(expr.obj, used)
            self.visit_expr(expr.index, used)
        elif t == "SliceExpr":
            self.visit_expr(expr.obj, used)
            if expr.start is not None:
                self.visit_expr(expr.start, used)
            if expr.end is not None:
                self.visit_expr(expr.end, used)
        elif t == "ListLiteralExpr":
            for e in expr.elements:
                self.visit_expr(e, used)
        elif t == "DictLiteralExpr":
            for k in expr.keys:
                self.visit_expr(k, used)
            for v in expr.values:
                self.visit_expr(v, used)
        elif t == "RefExpr":
            self.visit_expr(expr.inner, used)
        elif t == "InterpolatedStringExpr":
            for kind, part in expr.parts:
                if kind == "expr":
                    self.visit_expr(part, used)

class DeadStoreChecker:
    def __init__(self):
        self.warnings = []

    def warn(self, msg):
        report_warning(msg)

    def check(self, ast):
        for func in iter_functions(ast):
            self.check_function(func)

    def check_function(self, func):
        self.reads = set()
        self.track = {}
        self._pre_scan(func.body)
        self._block(func.body)

    def _store(self, name):
        if name in self.track and name in self.reads:
            self.warn(
                f"Dead store: '{name}' assigned but overwritten before it is read"
            )
        self.track[name] = True

    def _branch(self, stmts):
        self.track = {}
        self._block(stmts)
        self.track = {}

    def _pre_scan(self, stmts):
        for stmt in stmts:
            t = type(stmt).__name__

            if t == "VarDecl":
                if stmt.expr:
                    self._walk_reads(stmt.expr)
            elif t == "Assign":
                self._walk_reads(stmt.expr)
            elif t == "FieldAssign":
                self._walk_reads(stmt.expr)
                self.reads.add(stmt.name)
            elif t == "AttrDecl":
                if stmt.expr:
                    self._walk_reads(stmt.expr)
            elif t == "IndexAssign":
                self._walk_reads(stmt.target)
                self._walk_reads(stmt.value)
            elif t == "ExprStmt":
                self._walk_reads(stmt.expr)
            elif t == "ReturnStmt":
                if stmt.value:
                    self._walk_reads(stmt.value)
            elif t == "IfStmt":
                self._walk_reads(stmt.condition)
                self._pre_scan(stmt.body)
                for cond, body in stmt.elif_blocks:
                    self._walk_reads(cond)
                    self._pre_scan(body)
                if stmt.else_body:
                    self._pre_scan(stmt.else_body)
            elif t == "WhileStmt":
                self._walk_reads(stmt.condition)
                self._pre_scan(stmt.body)
                if stmt.step:
                    self._pre_scan(stmt.step)
            elif t == "ThreadNode":
                self._walk_reads(stmt.condition)
                self._pre_scan(stmt.body)
            elif t == "ComptimeStmt":
                self._pre_scan(stmt.body)

    def _block(self, stmts):
        for stmt in stmts:
            t = type(stmt).__name__

            if t == "VarDecl":
                if stmt.expr:
                    self._walk_reads(stmt.expr)
                self._store(stmt.name)
            elif t == "Assign":
                self._walk_reads(stmt.expr)
                self._store(stmt.name)
            elif t == "FieldAssign":
                self._walk_reads(stmt.expr)
                self._walk_reads(stmt.name)
            elif t == "AttrDecl":
                if stmt.expr:
                    self._walk_reads(stmt.expr)
            elif t == "IndexAssign":
                self._walk_reads(stmt.target)
                self._walk_reads(stmt.value)
            elif t == "ExprStmt":
                self._walk_reads(stmt.expr)
            elif t == "ReturnStmt":
                if stmt.value:
                    self._walk_reads(stmt.value)
            elif t == "IfStmt":
                self._walk_reads(stmt.condition)
                self._branch(stmt.body)
                for cond, body in stmt.elif_blocks:
                    self._walk_reads(cond)
                    self._branch(body)
                if stmt.else_body:
                    self._branch(stmt.else_body)
                self.track = {}
            elif t == "WhileStmt":
                self._walk_reads(stmt.condition)
                self._branch(stmt.body)
                if stmt.step:
                    self._branch(stmt.step)
                self.track = {}
            elif t == "ThreadNode":
                self._walk_reads(stmt.condition)
                self._branch(stmt.body)
                self.track = {}
            elif t == "ComptimeStmt":
                self._branch(stmt.body)
                self.track = {}

    def _walk_reads(self, expr):
        t = type(expr).__name__

        if t == "VarExpr":
            self.reads.add(expr.name)
            self.track.pop(expr.name, None)
        elif t == "CastExpr":
            self._walk_reads(expr.expr)
        elif t == "BinaryExpr":
            self._walk_reads(expr.left)
            self._walk_reads(expr.right)
        elif t == "UnaryExpr":
            self._walk_reads(expr.expr)
        elif t == "CallExpr":
            for a in expr.args:
                self._walk_reads(a)
        elif t == "StructInitExpr":
            for e in expr.fields.values():
                self._walk_reads(e)
        elif t == "FieldAccessExpr":
            self._walk_reads(expr.obj)
        elif t == "MethodCallExpr":
            self._walk_reads(expr.obj)
            for a in expr.args:
                self._walk_reads(a)
        elif t == "ClassInitExpr":
            for a in expr.args:
                self._walk_reads(a)
        elif t == "IndexExpr":
            self._walk_reads(expr.obj)
            self._walk_reads(expr.index)
        elif t == "SliceExpr":
            self._walk_reads(expr.obj)
            if expr.start is not None:
                self._walk_reads(expr.start)
            if expr.end is not None:
                self._walk_reads(expr.end)
        elif t == "ListLiteralExpr":
            for e in expr.elements:
                self._walk_reads(e)
        elif t == "DictLiteralExpr":
            for k in expr.keys:
                self._walk_reads(k)
            for v in expr.values:
                self._walk_reads(v)
        elif t == "RefExpr":
            self._walk_reads(expr.inner)
        elif t == "InterpolatedStringExpr":
            for kind, part in expr.parts:
                if kind == "expr":
                    self._walk_reads(part)

class MissingReturnChecker:
    def __init__(self):
        pass

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        for func in iter_functions(ast):
            self.check_function(func)

    def check_function(self, func):
        if func.return_type == "NoneType":
            return
        if not self.block_returns(func.body):
            self.error(f"Function '{func.name}' does not return on all paths")

    def _has_break(self, stmts):
        """Whether ``break`` can leave the loop owning this statement list."""
        for stmt in stmts:
            t = type(stmt).__name__
            if t == "BreakStmt":
                return True
            if t == "IfStmt":
                if self._has_break(stmt.body):
                    return True
                for _, body in stmt.elif_blocks:
                    if self._has_break(body):
                        return True
                if stmt.else_body and self._has_break(stmt.else_body):
                    return True
            # A break inside a nested loop belongs to that loop, not this one.
        return False

    def block_returns(self, stmts):


        for stmt in stmts:
            t = type(stmt).__name__

            if t == "ReturnStmt":
                return True

            if t == "IfStmt":
                then_ret = self.block_returns(stmt.body)

                elif_rets = []
                for cond, body in stmt.elif_blocks:
                    elif_rets.append(self.block_returns(body))

                if stmt.else_body:
                    else_ret = self.block_returns(stmt.else_body)
                else:
                    else_ret = False

                if then_ret and all(elif_rets) and else_ret:
                    return True

            if t == "WhileStmt":
                condition = stmt.condition
                is_true = (
                    type(condition).__name__ == "LiteralExpr"
                    and str(getattr(condition.value, "value", condition.value)).lower()
                    == "true"
                )
                if (
                    is_true
                    and not self._has_break(stmt.body)
                    and self.block_returns(stmt.body)
                ):
                    return True

            if t == "ThreadNode":
                continue

        return False
class AliasChecker:
    def __init__(self):
        self.aliases = {}

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        for func in iter_functions(ast):
            self.check_function(func)

    def check_function(self, func):
        self.aliases = {}
        declared = {pname for pname, _, _ in func.params}

        for stmt in func.body:
            self.visit_stmt(stmt, declared)

        self.check_cycles()

    def visit_stmt(self, stmt, declared):
        t = type(stmt).__name__

        if t == "VarDecl":
            declared.add(stmt.name)
            if isinstance(stmt.expr, RefExpr):
                self.check_ref_decl(stmt, declared)

        elif t == "ExprStmt":
            pass

        elif t == "IfStmt":
            for s in stmt.body:
                self.visit_stmt(s, declared)
            for cond, body in stmt.elif_blocks:
                for s in body:
                    self.visit_stmt(s, declared)
            if stmt.else_body:
                for s in stmt.else_body:
                    self.visit_stmt(s, declared)

        elif t == "WhileStmt":
            for s in stmt.body:
                self.visit_stmt(s, declared)

        elif t == "ThreadNode":
            for s in stmt.body:
                self.visit_stmt(s, declared)

    def check_ref_decl(self, var_decl, declared):
        name = var_decl.name
        inner = var_decl.expr.inner

        if type(inner).__name__ != "VarExpr":
            self.error(f"Reference declaration '{name}' must refer to a variable")

        target = inner.name

        if target not in declared:
            self.error(f"Reference declaration '{name}' refers to unknown variable '{target}'")

        if name in self.aliases:
            self.error(f"Variable '{name}' already has an alias")

        if name == target:
            self.error(f"Variable '{name}' cannot be a reference to itself")

        self.aliases[name] = target

    def check_cycles(self):
        visited = set()
        stack = set()

        def dfs(v):
            if v in stack:
                self.error(f"Alias cycle detected involving '{v}'")
            if v in visited:
                return
            visited.add(v)
            stack.add(v)
            if v in self.aliases:
                dfs(self.aliases[v])
            stack.remove(v)

        for v in list(self.aliases.keys()):
            dfs(v)


class PurityChecker:
    """Enforce ``puredef`` rules on functions declared pure.

    A pure function may only call other pure functions, must not write global
    variables, and must not call functions implemented in native modules.
    Local variables (including local containers and ``self``) may be changed;
    with Threadon's value semantics those changes are not visible to the
    caller.
    """

    PURE_BUILTINS = {"len", "chr", "dict_key"}
    LIST_MUTATORS = {"append", "pop", "insert", "remove"}

    def __init__(self, native_functions=None, global_vars=None, pure_functions=None):
        self.native_functions = set(native_functions or ())
        self.global_vars = set(global_vars or ())
        self.pure_functions = set(pure_functions or ())
        self.func_name = None
        self.locals = set()

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        self.global_vars |= {
            node.name for node in ast if type(node).__name__ == "VarDecl"
        }
        self.pure_functions |= {
            func.name for func in iter_functions(ast) if getattr(func, "pure", False)
        }
        for func in iter_functions(ast):
            if func.name in self.pure_functions:
                self.check_function(func)

    @staticmethod
    def _is_compiler_generated(name):
        """Whether a variable name is compiler-generated (for-loop iterators)."""
        return name.startswith("_it") and name[3:].isdigit() or \
               name.startswith("_ix") and name[3:].isdigit()

    def check_function(self, func):
        self.func_name = func.name
        self.locals = {pname for pname, _, _ in func.params}
        for stmt in func.body:
            self._collect_locals(stmt)
        self._check_block(func.body)

    def _collect_locals(self, stmt):
        t = type(stmt).__name__
        if t == "VarDecl":
            if not self._is_compiler_generated(stmt.name):
                self.locals.add(stmt.name)
        elif t == "IfStmt":
            for inner in stmt.body:
                self._collect_locals(inner)
            for _, body in stmt.elif_blocks:
                for inner in body:
                    self._collect_locals(inner)
            for inner in stmt.else_body or []:
                self._collect_locals(inner)
        elif t == "WhileStmt":
            for inner in stmt.body:
                self._collect_locals(inner)
            for inner in stmt.step or []:
                self._collect_locals(inner)
        elif t in ("ThreadNode", "ComptimeStmt"):
            for inner in stmt.body:
                self._collect_locals(inner)

    def _check_block(self, stmts):
        for stmt in stmts:
            t = type(stmt).__name__

            if t == "VarDecl":
                self._check_expr(stmt.expr)

            elif t == "ReturnStmt":
                self._check_expr(stmt.value)

            elif t == "Assign":
                self._check_global_name(stmt.name)
                self._check_expr(stmt.expr)

            elif t == "FieldAssign":
                self._check_global_name(stmt.name)
                self._check_expr(stmt.expr)

            elif t == "IndexAssign":
                self._check_global_expr(stmt.target)
                self._check_expr(stmt.target)
                self._check_expr(stmt.index)
                self._check_expr(stmt.value)

            elif t == "ExprStmt":
                self._check_expr(stmt.expr)

            elif t == "IfStmt":
                self._check_expr(stmt.condition)
                self._check_block(stmt.body)
                for condition, body in stmt.elif_blocks:
                    self._check_expr(condition)
                    self._check_block(body)
                self._check_block(stmt.else_body or [])

            elif t == "WhileStmt":
                self._check_expr(stmt.condition)
                self._check_block(stmt.body)
                self._check_block(stmt.step or [])

            elif t == "ThreadNode":
                self.error(
                    f"Pure function '{self.func_name}' may not start threads"
                )

            elif t == "ComptimeStmt":
                self.error(
                    f"Pure function '{self.func_name}' may not run compile-time "
                    "statements with side effects"
                )

    def _check_global_name(self, name):
        if self._is_compiler_generated(name):
            return
        if name in self.global_vars and name not in self.locals:
            self.error(
                f"Pure function '{self.func_name}' may not write global variable "
                f"'{name}'"
            )

    def _check_global_expr(self, expr):
        t = type(expr).__name__
        if t == "VarExpr":
            self._check_global_name(expr.name)
        elif t == "FieldAccessExpr":
            self._check_global_expr(expr.obj)
        elif t == "IndexExpr":
            self._check_global_expr(expr.obj)

    def _check_call_name(self, name):
        if name in self.native_functions:
            self.error(
                f"Pure function '{self.func_name}' may not call native function "
                f"'{name}': native modules (Python/C/C++/Rust) may have side effects"
            )
        if name in self.pure_functions or name in self.PURE_BUILTINS:
            return
        self.error(
            f"Pure function '{self.func_name}' may not call non-pure function "
            f"'{name}': declare it with puredef if it has no side effects"
        )

    def _check_expr(self, expr):
        if expr is None:
            return
        t = type(expr).__name__

        if t in ("LiteralExpr", "VarExpr"):
            return

        if t == "CallExpr":
            self._check_call_name(expr.func_name)
            for arg in expr.args:
                self._check_expr(arg)

        elif t == "MethodCallExpr":
            obj_type = getattr(expr, "obj_type", None)
            is_list_mutator = (
                isinstance(obj_type, str)
                and obj_type.startswith("List[")
                and expr.method in self.LIST_MUTATORS
            )
            if is_list_mutator:
                self._check_global_expr(expr.obj)
            else:
                name = getattr(expr, "func_name", None)
                if name is not None:
                    self._check_call_name(name)
            self._check_expr(expr.obj)
            for arg in expr.args:
                self._check_expr(arg)

        elif t == "ClassInitExpr":
            init_name = getattr(expr, "init_name", None)
            if init_name is not None:
                self._check_call_name(init_name)
            for arg in expr.args:
                self._check_expr(arg)

        elif t == "StructInitExpr":
            for value in expr.fields.values():
                self._check_expr(value)

        elif t == "BinaryExpr":
            self._check_expr(expr.left)
            self._check_expr(expr.right)

        elif t == "UnaryExpr":
            self._check_expr(expr.expr)

        elif t == "CastExpr":
            self._check_expr(expr.expr)

        elif t == "FieldAccessExpr":
            self._check_expr(expr.obj)

        elif t == "IndexExpr":
            self._check_expr(expr.obj)
            self._check_expr(expr.index)

        elif t == "SliceExpr":
            self._check_expr(expr.obj)
            self._check_expr(expr.start)
            self._check_expr(expr.end)

        elif t == "ListLiteralExpr":
            for element in expr.elements:
                self._check_expr(element)

        elif t == "DictLiteralExpr":
            for key in expr.keys:
                self._check_expr(key)
            for value in expr.values:
                self._check_expr(value)

        elif t == "InterpolatedStringExpr":
            for kind, part in expr.parts:
                if kind == "expr":
                    self._check_expr(part)

        elif t == "RefExpr":
            self._check_expr(expr.inner)

        elif isinstance(expr, (list, tuple)):
            for item in expr:
                self._check_expr(item)


class EntryPointChecker:
    """Validate ``main`` before lowering rewrites its signature."""

    def check(self, ast):
        for node in ast:
            if type(node).__name__ != "FunctionDef" or node.name != "main":
                continue
            if node.params or node.var_arg or node.kw_arg:
                abort(
                    "function 'main' cannot take parameters: the program entry "
                    "point is always called without arguments"
                )


class LiteralRangeChecker:
    """Reject untyped integer literals that do not fit their default Int32 type.

    Typed literals are adapted by the parser before checking.  A literal used
    without a target type stays an ``Int32`` and must be rejected rather than
    silently wrapping in codegen.
    """

    def check(self, ast):
        self._seen = set()
        for node in ast:
            self._visit(node)

    def _visit(self, node):
        if node is None or isinstance(node, (str, int, float, bool, Token)):
            return
        if isinstance(node, (list, tuple)):
            for item in node:
                self._visit(item)
            return
        if type(node).__name__ == "UnaryExpr" and node.op in ("+", "-"):
            inner = node.expr
            if (
                isinstance(inner, LiteralExpr)
                and inner.type == "Int32"
                and isinstance(inner.value.value, str)
            ):
                value = int(inner.value.value)
                if node.op == "-":
                    value = -value
                if not -(1 << 31) <= value < (1 << 31):
                    token = inner.value
                    abort(
                        f"Integer literal {value} out of range for type 'Int32'",
                        line=token.line,
                        col=token.col,
                    )
                return
        if isinstance(node, LiteralExpr):
            if node.type == "Int32" and isinstance(node.value.value, str):
                value = int(node.value.value)
                if not -(1 << 31) <= value < (1 << 31):
                    token = node.value
                    abort(
                        f"Integer literal {value} out of range for type 'Int32'",
                        line=token.line,
                        col=token.col,
                    )
            return
        if is_dataclass(node):
            if id(node) in self._seen:
                return
            self._seen.add(id(node))
            for f in fields(node):
                self._visit(getattr(node, f.name, None))


class KernelChecker:
    """Enforce the restrictions on functions declared with ``kerneldef``.

    Kernel functions form a separate compilation unit: they cannot touch
    module state, they can only call other kernel functions, and their values
    are limited to integer, float and list types.  The CPU backend consumes the
    same lowered IR; a future GPU backend can consume the separate kernel IR
    without having to undo global access or arbitrary calls.
    """

    KERNEL_BUILTINS = {"len", "std.range"}
    LIST_METHODS = {"append", "pop", "insert", "remove"}
    SIMD_METHODS = {"sum", "sum_int"}
    ITERATOR_METHODS = {"done", "value", "advance"}

    def __init__(self, native_functions=None, global_vars=None):
        self.native_functions = set(native_functions or ())
        self.global_vars = set(global_vars or ())
        self.kernel_functions = set()
        self.func_name = None
        self.locals = set()

    def error(self, msg):
        abort(msg)

    def check(self, ast):
        self.global_vars |= {
            node.name
            for node in ast
            if type(node).__name__ == "VarDecl"
        }
        self.kernel_functions = {
            func.name
            for func in iter_functions(ast)
            if getattr(func, "kernel", False)
        }
        for func in iter_functions(ast):
            if getattr(func, "kernel", False):
                self.check_function(func)

    @staticmethod
    def _is_compiler_generated(name):
        """Whether a variable name is compiler-generated (for-loop iterators)."""
        return name.startswith("_it") and name[3:].isdigit() or \
               name.startswith("_ix") and name[3:].isdigit()

    def _check_type(self, t, what):
        if t in ALL_INT_TYPES or t in FLOAT_TYPES or t == "Bool" or t == "NoneType":
            return
        if is_list_type(t):
            self._check_type(t[5:-1], f"{what} element")
            return
        if is_simd_type(t):
            elem, size = simd_elem_and_size(t)
            self._check_type(elem, f"{what} element")
            if size is None or size <= 0:
                self.error(f"SIMD length must be positive in {what}")
            return
        if is_simdmatrix_type(t):
            elem, width, rows = simdmatrix_elem_width_rows(t)
            self._check_type(elem, f"{what} element")
            if width is None or width <= 0 or rows is None or rows <= 0:
                self.error(f"SIMDMatrix dimensions must be positive in {what}")
            return
        if is_union_type(t) and all(
            member in ALL_INT_TYPES or member in FLOAT_TYPES or member == "Bool"
            for member in union_members(t)
        ):
            return
        self.error(
            f"Kernel function '{self.func_name}' {what} must be an integer, "
            f"float, Bool, List, SIMD or SIMDMatrix type, got '{t}'"
        )

    def check_function(self, func):
        self.func_name = func.name
        if getattr(func, "var_arg", None) or getattr(func, "kw_arg", None):
            self.error(
                f"Kernel function '{self.func_name}' cannot have variadic parameters"
            )
        for pname, ptype, default in func.params:
            self._check_type(ptype, f"parameter '{pname}'")
            if default is not None:
                self._check_expr(default)
        self._check_type(func.return_type, "return type")

        self.locals = {pname for pname, _, _ in func.params}
        for stmt in func.body:
            self._collect_locals(stmt)
        self._check_block(func.body)

    def _collect_locals(self, stmt):
        t = type(stmt).__name__
        if t == "VarDecl":
            if not self._is_compiler_generated(stmt.name):
                self.locals.add(stmt.name)
        elif t == "IfStmt":
            for inner in stmt.body:
                self._collect_locals(inner)
            for _, body in stmt.elif_blocks:
                for inner in body:
                    self._collect_locals(inner)
            for inner in stmt.else_body or []:
                self._collect_locals(inner)
        elif t == "WhileStmt":
            for inner in stmt.body:
                self._collect_locals(inner)
            for inner in stmt.step or []:
                self._collect_locals(inner)
        elif t in ("ThreadNode", "ComptimeStmt"):
            for inner in stmt.body:
                self._collect_locals(inner)

    def _check_block(self, stmts):
        for stmt in stmts:
            t = type(stmt).__name__

            if t == "VarDecl":
                if not self._is_compiler_generated(stmt.name):
                    self._check_type(stmt.var_type, f"variable '{stmt.name}'")
                self._check_expr(stmt.expr)

            elif t == "ReturnStmt":
                self._check_expr(stmt.value)

            elif t == "Assign":
                if not self._is_compiler_generated(stmt.name):
                    self._check_global_name(stmt.name)
                self._check_expr(stmt.expr)

            elif t == "FieldAssign":
                if not self._is_compiler_generated(stmt.name):
                    self._check_global_name(stmt.name)
                self._check_expr(stmt.expr)

            elif t == "IndexAssign":
                self._check_global_expr(stmt.target)
                self._check_expr(stmt.target)
                self._check_expr(stmt.index)
                self._check_expr(stmt.value)

            elif t == "ExprStmt":
                self._check_expr(stmt.expr)

            elif t == "IfStmt":
                self._check_expr(stmt.condition)
                self._check_block(stmt.body)
                for condition, body in stmt.elif_blocks:
                    self._check_expr(condition)
                    self._check_block(body)
                self._check_block(stmt.else_body or [])

            elif t == "WhileStmt":
                self._check_expr(stmt.condition)
                self._check_block(stmt.body)
                self._check_block(stmt.step or [])

            elif t == "ThreadNode":
                self.error(
                    f"Kernel function '{self.func_name}' may not start threads"
                )

            elif t == "ComptimeStmt":
                self.error(
                    f"Kernel function '{self.func_name}' may not run compile-time "
                    "statements"
                )

    def _check_global_name(self, name):
        if name in self.global_vars and name not in self.locals:
            self.error(
                f"Kernel function '{self.func_name}' may not access global "
                f"variable '{name}'"
            )

    def _check_global_expr(self, expr):
        t = type(expr).__name__
        if t == "VarExpr":
            self._check_global_name(expr.name)
        elif t in ("FieldAccessExpr", "IndexExpr", "SliceExpr"):
            self._check_global_expr(expr.obj)
        elif t == "RefExpr":
            self._check_global_expr(expr.inner)
        elif t == "MethodCallExpr":
            self._check_global_expr(expr.obj)

    def _check_call_name(self, name):
        if name in self.kernel_functions or name in self.KERNEL_BUILTINS:
            return
        if name in self.native_functions:
            self.error(
                f"Kernel function '{self.func_name}' may not call native "
                f"function '{name}'"
            )
        self.error(
            f"Kernel function '{self.func_name}' may only call other kerneldef "
            f"functions, got '{name}'"
        )

    def _check_expr(self, expr):
        if expr is None:
            return
        t = type(expr).__name__

        if t == "LiteralExpr":
            if expr.type not in ALL_INT_TYPES and expr.type not in FLOAT_TYPES:
                self.error(
                    f"Kernel function '{self.func_name}' may not use "
                    f"'{expr.type}' values"
                )
            return

        if t == "VarExpr":
            self._check_global_name(expr.name)
            return

        if t == "CallExpr":
            self._check_call_name(expr.func_name)
            for arg in expr.args:
                self._check_expr(arg)
            for arg in expr.star_args or []:
                self._check_expr(arg)
            for _, value in expr.kwargs or []:
                self._check_expr(value)
            for arg in expr.star_kwargs or []:
                self._check_expr(arg)
            return

        if t == "MethodCallExpr":
            obj_type = getattr(expr, "obj_type", None)
            func_name = getattr(expr, "func_name", None)
            method = getattr(expr, "method", None)
            if isinstance(obj_type, str) and is_list_type(obj_type):
                if method not in self.LIST_METHODS:
                    self.error(
                        f"Kernel function '{self.func_name}' may not call list "
                        f"method '{method}'"
                    )
            elif isinstance(obj_type, str) and is_simd_type(obj_type):
                if method not in self.SIMD_METHODS:
                    self.error(
                        f"Kernel function '{self.func_name}' may not call SIMD "
                        f"method '{method}'"
                    )
            elif isinstance(obj_type, str) and obj_type == "std.Iterable":
                if method not in self.ITERATOR_METHODS:
                    self.error(
                        f"Kernel function '{self.func_name}' may not call "
                        f"iterator method '{method}'"
                    )
            else:
                self._check_call_name(func_name)
            self._check_global_expr(expr.obj)
            self._check_expr(expr.obj)
            for arg in expr.args:
                self._check_expr(arg)
            return

        if t == "BinaryExpr":
            self._check_expr(expr.left)
            self._check_expr(expr.right)
            return

        if t == "UnaryExpr":
            self._check_expr(expr.expr)
            return

        if t == "CastExpr":
            self._check_type(expr.target_type, "cast target")
            self._check_expr(expr.expr)
            return

        if t == "IndexExpr":
            self._check_global_expr(expr.obj)
            self._check_expr(expr.obj)
            self._check_expr(expr.index)
            return

        if t == "SliceExpr":
            self._check_global_expr(expr.obj)
            self._check_expr(expr.obj)
            self._check_expr(expr.start)
            self._check_expr(expr.end)
            return

        if t == "ListLiteralExpr":
            if getattr(expr, "type", None) is not None:
                self._check_type(expr.type, "list literal")
            for value in expr.elements:
                self._check_expr(value)
            return

        if t in ("DictLiteralExpr", "InterpolatedStringExpr", "RefExpr",
                 "FieldAccessExpr", "StructInitExpr", "ClassInitExpr"):
            self.error(
                f"Kernel function '{self.func_name}' may not use "
                f"'{t}' values"
            )

        if isinstance(expr, (list, tuple)):
            for item in expr:
                self._check_expr(item)


class CombinedChecker:
    def __init__(self):
        self.unreachable_checker = UnreachableChecker()
        self.shadow_checker = ShadowChecker()
        self.duplicate_checker = DuplicateChecker()
        self.unused_checker = UnusedVariableChecker()
        self.dead_store_checker = DeadStoreChecker()
        self.missing_return_checker = MissingReturnChecker()
        self.alias_checker = AliasChecker()
        self.purity_checker = PurityChecker()
        self.kernel_checker = KernelChecker()

    def run_all(self, ast, native_functions=None, global_vars=None):
        LiteralRangeChecker().check(ast)
        EntryPointChecker().check(ast)
        self.duplicate_checker.check(ast)
        self.shadow_checker.check(ast)
        self.unreachable_checker.check(ast)
        self.missing_return_checker.check(ast)
        self.alias_checker.check(ast)
        self.purity_checker = PurityChecker(
            native_functions=native_functions,
            global_vars=global_vars,
        )
        self.purity_checker.check(ast)
        self.kernel_checker = KernelChecker(
            native_functions=native_functions,
            global_vars=global_vars,
        )
        self.kernel_checker.check(ast)
        self.unused_checker.check(ast)
        self.dead_store_checker.check(ast)

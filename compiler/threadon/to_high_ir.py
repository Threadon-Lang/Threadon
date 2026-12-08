from collections import defaultdict

from .builtins import (
    ALL_INT_TYPES,
    BUILTIN_SIGS,
    FLOAT_TYPES,
    common_numeric_type,
    is_simd_type,
    is_simdmatrix_type,
    is_union_type,
    simd_elem_and_size,
    simd_flat_lanes,
    simd_with_leaf,
    simdmatrix_elem_width_rows,
    simdmatrix_flat_lanes,
    union_members,
    union_str,
)
from .comptime_eval import eval_comptime
from .errors import abort, compile_error
from .nodes import (
    Assign,
    AttrDecl,
    BinaryExpr,
    BreakStmt,
    CallExpr,
    CastExpr,
    ClassInitExpr,
    ComptimeStmt,
    ContinueStmt,
    DictLiteralExpr,
    Expr,
    ExprStmt,
    FieldAccessExpr,
    FieldAssign,
    FunctionDef,
    IfStmt,
    IndexAssign,
    IndexExpr,
    InterpolatedStringExpr,
    ListLiteralExpr,
    LiteralExpr,
    MethodCallExpr,
    PythonExpr,
    RefExpr,
    ReturnStmt,
    SliceExpr,
    StructInitExpr,
    ThreadNode,
    UnaryExpr,
    VarDecl,
    VarExpr,
    WhileStmt,
)


class SSAValue:
    def __init__(self, name, type_):
        self.name = name
        self.type = type_
        self.users = []
        self.def_instr = None

    def __str__(self):
        return f"{self.name}: {self.type}"


class IRInstr:
    def __init__(self, op, args, result=None):
        self.op = op
        self.args = args
        self.result = result

        if isinstance(self.result, SSAValue):
            self.result.def_instr = self

        for a in self.args:
            if isinstance(a, SSAValue):
                a.users.append(self)

    def __str__(self):
        if self.op == "struct_init":
            tname = self.args[0]
            parts = []

            for k in range(1, len(self.args), 2):
                parts.append(
                    f"{self.args[k]}={self.args[k + 1].name}"
                )

            inner = (
                f"struct_init %{tname}"
                f"({', '.join(parts)})"
            )

            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )

            return inner

        if self.op == "list_init":
            inner = f"list_init {self.args[0]} ["
            inner += ", ".join(
                a.name for a in self.args[1:]
            )
            inner += "]"

            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )

            return inner

        if self.op == "list_get":
            inner = (
                f"list_get "
                f"{self.args[0].name}"
                f"[{self.args[1].name}]"
            )

            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )

            return inner

        if self.op == "list_set":
            inner = (
                f"list_set "
                f"{self.args[0].name}"
                f"[{self.args[1].name}]"
                f" = {self.args[2].name}"
            )

            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )

            return inner

        if self.op == "simd_init":
            inner = f"simd_init {self.args[0]},{self.args[1]} ["
            inner += ", ".join(a.name for a in self.args[2:])
            inner += "]"
            if isinstance(self.result, SSAValue):
                return f"{self.result.name}: {self.result.type} = {inner}"
            return inner

        if self.op in ("simd_get", "simd_set"):
            inner = f"{self.op} {self.args[0].name}[{self.args[1].name}]"
            if self.op == "simd_set":
                inner += f" = {self.args[2].name}"
            if isinstance(self.result, SSAValue):
                return f"{self.result.name}: {self.result.type} = {inner}"
            return inner

        if self.op == "dict_init":
            inner = f"dict_init {self.args[0]},{self.args[1]} {{"
            pairs = []
            keys_args = self.args[2::2]
            vals_args = self.args[3::2]
            for k, v in zip(keys_args, vals_args):
                pairs.append(f"{k.name}: {v.name}")
            inner += ", ".join(pairs)
            inner += "}"
            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )
            return inner

        if self.op == "dict_get":
            inner = (
                f"dict_get "
                f"{self.args[0].name}"
                f"[{self.args[1].name}]"
            )
            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )
            return inner

        if self.op == "dict_set":
            inner = (
                f"dict_set "
                f"{self.args[0].name}"
                f"[{self.args[1].name}]"
                f" = {self.args[2].name}"
            )
            if isinstance(self.result, SSAValue):
                return (
                    f"{self.result.name}: "
                    f"{self.result.type} = {inner}"
                )
            return inner

        args = ", ".join(str(a) for a in self.args)

        if isinstance(self.result, SSAValue):
            return (
                f"{self.result.name}: "
                f"{self.result.type} = "
                f"{self.op} {args}"
            )

        return f"{self.op} {args}"


class IRPhi(IRInstr):
    def __init__(self, result, incoming):
        self.incoming = incoming

        super().__init__(
            "phi",
            [v for _, v in incoming],
            result=result,
        )

    def __str__(self):
        parts = ", ".join(
            f"{blk}: {val.name}"
            for blk, val in self.incoming
        )

        return (
            f"{self.result.name}: "
            f"{self.result.type} = phi {parts}"
        )


class IRBlock:
    def __init__(self, label):
        self.label = label
        self.instructions = []
        self.terminator = None
        self.predecessors = []
        self.successors = []

    def add_instr(self, instr):
        self.instructions.append(instr)

    def set_terminator(self, instr):
        if self.terminator is not None:
            raise compile_error(
                f"Block '{self.label}' already has "
                f"a terminator: {self.terminator}"
            )

        self.terminator = instr

    def __str__(self):
        out = [f"{self.label}:"]

        for instr in self.instructions:
            out.append(f"  {instr}")

        if self.terminator:
            out.append(f"  {self.terminator}")

        return "\n".join(out)


class IRFunction:
    def __init__(self, name, params, return_type):
        self.name = name
        self.params = params
        self.return_type = return_type
        self.blocks = []
        self.block_map = {}

    def add_block(self, block):
        if block.label in self.block_map:
            raise compile_error(
                f"Duplicate block label: {block.label}"
            )

        self.blocks.append(block)
        self.block_map[block.label] = block

    def build_cfg(self):
        for block in self.blocks:
            block.predecessors = []
            block.successors = []

        for block in self.blocks:
            if block.terminator is None:
                continue

            op = block.terminator.op
            args = block.terminator.args

            if op == "br":
                target = args[0]

                if target not in self.block_map:
                    raise compile_error(
                        f"Unknown branch target "
                        f"'{target}' from '{block.label}'"
                    )

                block.successors.append(target)
                self.block_map[target].predecessors.append(
                    block.label
                )

            elif op == "cond_br":
                _, t1, t2 = args

                if t1 not in self.block_map:
                    raise compile_error(
                        f"Unknown branch target "
                        f"'{t1}' from '{block.label}'"
                    )

                if t2 not in self.block_map:
                    raise compile_error(
                        f"Unknown branch target "
                        f"'{t2}' from '{block.label}'"
                    )

                block.successors.extend([t1, t2])

                self.block_map[t1].predecessors.append(
                    block.label
                )
                self.block_map[t2].predecessors.append(
                    block.label
                )

    def compute_dominators(self):
        dom = {
            b.label: set(self.block_map.keys())
            for b in self.blocks
        }

        entry = self.blocks[0].label
        dom[entry] = {entry}

        changed = True

        while changed:
            changed = False

            for block in self.blocks:
                if block.label == entry:
                    continue

                preds = block.predecessors

                if not preds:
                    continue

                new_dom = set(self.block_map.keys())

                for p in preds:
                    new_dom &= dom[p]

                new_dom.add(block.label)

                if new_dom != dom[block.label]:
                    dom[block.label] = new_dom
                    changed = True

        return dom

    def compute_liveness(self):
        live_in = defaultdict(set)
        live_out = defaultdict(set)

        changed = True

        while changed:
            changed = False

            for block in reversed(self.blocks):
                old_in = live_in[block.label].copy()
                old_out = live_out[block.label].copy()

                out = set()

                for succ in block.successors:
                    out |= live_in[succ]

                live_out[block.label] = out

                uses = set()
                defs = set()

                for instr in block.instructions:
                    if isinstance(instr.result, SSAValue):
                        defs.add(instr.result.name)

                    if isinstance(instr, IRPhi):
                        for _, val in instr.incoming:
                            uses.add(val.name)
                    else:
                        for a in instr.args:
                            if isinstance(a, SSAValue):
                                uses.add(a.name)

                if block.terminator:
                    for a in block.terminator.args:
                        if isinstance(a, SSAValue):
                            uses.add(a.name)

                live_in[block.label] = (
                    uses | (out - defs)
                )

                if (
                    old_in != live_in[block.label]
                    or old_out != live_out[block.label]
                ):
                    changed = True

        return live_in, live_out

    def __str__(self):
        out = []

        out.append(
            f"func {self.name}("
            + ", ".join(
                f"{n}: {t}"
                for n, t, _ in self.params
            )
            + f") -> {self.return_type}"
        )

        self.build_cfg()

        dom = self.compute_dominators()
        live_in, live_out = self.compute_liveness()

        for block in self.blocks:
            out.append("")
            out.append(str(block))
            out.append(
                f"    preds: {block.predecessors}"
            )
            out.append(
                f"    succs: {block.successors}"
            )
            out.append(
                f"    dominators: "
                f"{sorted(dom[block.label])}"
            )
            out.append(
                f"    live_in: "
                f"{sorted(live_in[block.label])}"
            )
            out.append(
                f"    live_out: "
                f"{sorted(live_out[block.label])}"
            )

        return "\n".join(out)


class IRModule:
    def __init__(self):
        self.types = {}
        self.funcs = []
        self.class_bases = {}
        self.module_vars = []  # (name, var_type, init_value_or_None)

    def add_type(self, name, fields):
        self.types[name] = {
            fname: ftype
            for fname, ftype in fields
        }

    def add_func(self, func):
        self.funcs.append(func)

    def __str__(self):
        out = ["module:"]

        for name, fields in self.types.items():
            fs = ", ".join(
                f"{n}: {t}"
                for n, t in fields.items()
            )

            out.append(
                f"  type %{name} = {{ {fs} }}"
            )

        out.append("")

        for f in self.funcs:
            out.append(str(f))
            out.append("")

        return "\n".join(out).rstrip()


class SSABuilder:
    def __init__(self):
        self.module = IRModule()
        self.current_func = None
        self.current_block = None

        self.env_stack = []

        self.loop_stack = []

        self.temp_counter = 0

        self.func_returns = {}
        self.func_params = {}
        self.func_sigs = {}

        self.comptime_values = {}
        self.aliases = {}

        self.ptr_vars = {}
        self.ref_vars = set()

        self.var_types = {}
        self.struct_defs = {}
        self.class_defs = {}

        self._if_seq = 0

        self._thr_seq = 0

        self._render_funcs = {}
        self._render_seq = 0

        self.module_var_init_nodes = []


    def _type_has_managed(self, t, seen=None):
        """Whether lowering ``t`` produces GC-backed payloads that need COW."""
        if not isinstance(t, str):
            return False
        if t.startswith("List[") or t.startswith("Dict["):
            return True
        if is_union_type(t):
            return any(
                self._type_has_managed(m, seen) for m in union_members(t)
            )
        if t in self.module.types:
            if seen is None:
                seen = set()
            if t in seen:
                return False
            seen.add(t)
            return any(
                self._type_has_managed(ft, seen)
                for ft in self.module.types[t].values()
            )
        return False

    def _is_shared_managed(self, value):
        return (
            isinstance(value, SSAValue)
            and self._type_has_managed(value.type)
            and any(
                value is existing
                for env in self.env_stack
                for existing in env.values()
            )
        )

    def _copy_shared(self, value):
        """Return a separately retained copy when ``value`` has other owners."""
        if not self._is_shared_managed(value):
            return value
        copied = self.new_temp(value.type)
        self.current_block.add_instr(
            IRInstr("ref_copy", [value], result=copied)
        )
        return copied

    def new_temp(self, type_):
        name = f"%t{self.temp_counter}"
        self.temp_counter += 1
        return SSAValue(name, type_)

    def push_env(self):
        self.env_stack.append({})

    def pop_env(self):
        if not self.env_stack:
            raise compile_error("Environment stack underflow")

        self.env_stack.pop()

    def _resolve_alias(self, name):
        seen = set()

        while (
            name in self.aliases
            and name not in seen
        ):
            seen.add(name)
            name = self.aliases[name]

        return name

    def get_var(self, name):
        name = self._resolve_alias(name)

        if name in self.ptr_vars:
            ptr = self.ptr_vars[name]

            elem_type = ptr.type[:-1]

            loaded = self.new_temp(elem_type)

            self.current_block.add_instr(
                IRInstr(
                    "load",
                    [ptr],
                    result=loaded,
                )
            )

            return loaded

        for env in reversed(self.env_stack):
            if name in env:
                return env[name]

        # Handle qualified native function names used as values (e.g., req.get)
        # Return a string constant representing the function
        if name in self.func_params:
            # This is a native function - return a string representation
            v = self.new_temp("String")
            self.current_block.add_instr(
                IRInstr(
                    "const",
                    [f'"<PyFunction: {name}>"'],
                    result=v,
                )
            )
            return v

        raise compile_error(
            f"Unknown variable {name}"
        )

    def _is_local_var(self, name):
        name = self._resolve_alias(name)
        if name in self.ptr_vars:
            return True
        for env in reversed(self.env_stack):
            if name in env:
                return True
        return False

    def _get_expr_type(self, expr):
        """Get the type of an expression at compile time."""
        t = type(expr).__name__
        
        if t == "VarExpr":
            # Look up variable in env_stack (stores SSAValue)
            name = expr.name
            for scope in reversed(self.env_stack):
                if name in scope:
                    val = scope[name]
                    # SSAValue has a .type attribute
                    return getattr(val, 'type', str(val))
            # Check global var_types
            if name in self.var_types:
                val = self.var_types[name]
                return getattr(val, 'type', str(val))
            # Check struct/class defs
            if name in self.struct_defs:
                return name
            if name in self.class_defs:
                return name
            return "Unknown"
        
        if t == "LiteralExpr":
            return expr.type
        
        if t == "InterpolatedStringExpr":
            return "String"
        
        if t == "RefExpr":
            return self._get_expr_type(expr.inner)
        
        if t == "ListLiteralExpr":
            if getattr(expr, "type", None) is not None:
                return expr.type
            if not expr.elements:
                return "List[Unknown]"
            first = self._get_expr_type(expr.elements[0])
            return f"List[{first}]"
        
        if t == "DictLiteralExpr":
            if getattr(expr, "type", None) is not None:
                return expr.type
            if not expr.keys:
                return "Dict[Unknown,Unknown]"
            key_type = self._get_expr_type(expr.keys[0])
            val_type = self._get_expr_type(expr.values[0])
            return f"Dict[{key_type},{val_type}]"
        
        if t == "PythonExpr":
            return "PyClass"
        
        if t == "IndexExpr":
            obj_type = self._get_expr_type(expr.obj)
            if isinstance(obj_type, str) and obj_type.startswith("List["):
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
                    val_type = bracket_content[comma_idx + 1:].strip()
                    return val_type
                return bracket_content.strip()
            if isinstance(obj_type, str) and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                return "String"
            return "Unknown"
        
        if t == "SliceExpr":
            obj_type = self._get_expr_type(expr.obj)
            if isinstance(obj_type, str) and obj_type.startswith("List["):
                return obj_type
            if isinstance(obj_type, str) and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                return "String"
            return "Unknown"
        
        if t == "FieldAccessExpr":
            obj_type = self._get_expr_type(expr.obj)
            # Try to get field type from struct/class defs
            if obj_type in self.struct_defs:
                for field in self.struct_defs[obj_type]:
                    if field.name == expr.field:
                        return field.var_type
            if obj_type in self.class_defs:
                for field in self.class_defs[obj_type]:
                    if field.name == expr.field:
                        return field.var_type
            return "Unknown"
        
        if t == "StructInitExpr":
            return expr.struct_name
        
        if t == "UnaryExpr":
            if expr.op == "not":
                return "Bool"
            if expr.op in ("-", "+"):
                return self._get_expr_type(expr.expr)
            return "Unknown"
        
        if t == "BinaryExpr":
            left = self._get_expr_type(expr.left)
            right = self._get_expr_type(expr.right)
            if expr.op in ("+", "-", "*", "/", "%", "//", "**"):
                return left  # numeric ops preserve left type
            if expr.op in ("==", "!=", "<", ">", "<=", ">="):
                return "Bool"
            if expr.op in ("and", "or"):
                return left
            return "Unknown"
        
        if t == "CallExpr":
            # For builtins, get from BUILTIN_SIGS
            if expr.func_name in BUILTIN_SIGS:
                return BUILTIN_SIGS[expr.func_name][1]
            # For user functions, check func_returns
            if expr.func_name in self.func_returns:
                return self.func_returns[expr.func_name]
            return "Unknown"
        
        if t == "MethodCallExpr":
            # Infer return type based on object type and method name
            obj_type = self._get_expr_type(expr.obj)
            
            # Handle Py* types
            if isinstance(obj_type, str) and obj_type in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                if expr.method == "to_string":
                    return "PyString"
                elif expr.method in ("upper", "lower", "strip", "lstrip", "rstrip", "split", "replace", "join", "format"):
                    return "PyString"
                elif expr.method in ("len", "length", "size", "count"):
                    return "PyInt"
                elif expr.method in ("keys", "values", "items"):
                    return "PyList"
                elif expr.method in ("get", "pop"):
                    return "PyClass"
                else:
                    return "PyClass"
            
            # For user-defined classes, would need to look up method return type
            # For now, return Unknown
            return "Unknown"
        
        if t == "ClassInitExpr":
            return expr.class_name
        
        if t == "CastExpr":
            return expr.target_type
        
        return "Unknown"

    def _effective_env(self):
        """Return the variable mapping for the current block, merging all
        inherited scopes (the innermost frame wins)."""
        merged = {}
        for env in self.env_stack:
            merged.update(env)
        return merged

    def set_var(self, name, value):
        name = self._resolve_alias(name)

        if name in self.ptr_vars:
            ptr = self.ptr_vars[name]

            if (
                is_union_type(ptr.type.rstrip("*"))
                and not is_union_type(value.type)
            ):
                value = self._wrap_union(value, ptr.type.rstrip("*"))

            self.current_block.add_instr(
                IRInstr(
                    "store",
                    [value, ptr],
                    result=None,
                )
            )

            return

        if not self.env_stack:
            raise compile_error(
                "No environment available"
            )

        self.env_stack[-1][name] = value

    def _wrap_union(self, value, target_type):
        """Wrap a concrete value into a union-typed target when needed."""
        if is_union_type(target_type):
            if (
                is_union_type(value.type)
                and value.type != target_type
                and set(union_members(value.type)).issubset(
                    union_members(target_type)
                )
            ):
                v = self.new_temp(target_type)

                self.current_block.add_instr(
                    IRInstr(
                        "union_retag",
                        [target_type, value],
                        result=v,
                    )
                )

                return v

            members = union_members(target_type)
            if value.type in members and value.type != target_type:
                v = self.new_temp(target_type)

                self.current_block.add_instr(
                    IRInstr(
                        "union_init",
                        [target_type, value.type, value],
                        result=v,
                    )
                )

                return v
        return value

    def _wrap_union_in_block(self, block, value, target_type):
        """Wrap ``value`` into ``target_type`` inside ``block`` (before its
        terminator). Used at phi-merge points where a variable must regain its
        declared union type."""
        if not is_union_type(target_type):
            return value
        if value.type == target_type:
            return value
        if (
            is_union_type(value.type)
            and set(union_members(value.type)).issubset(
                union_members(target_type)
            )
        ):
            v = self.new_temp(target_type)
            block.add_instr(
                IRInstr(
                    "union_retag",
                    [target_type, value],
                    result=v,
                )
            )
            return v
        members = union_members(target_type)
        if value.type in members:
            v = self.new_temp(target_type)
            block.add_instr(
                IRInstr(
                    "union_init",
                    [target_type, value.type, value],
                    result=v,
                )
            )
            return v
        return value

    def _emit_simd_broadcast(self, simd_type, scalar_value):
        """Broadcast a scalar value to all lanes of a SIMD type."""
        simd_elem, simd_size = simd_elem_and_size(simd_type)
        if simd_elem is None or simd_size is None:
            return scalar_value  # Fallback, should not happen for valid SIMD types

        # Cast scalar to the SIMD element type if needed
        if scalar_value.type != simd_elem:
            cast_val = self.new_temp(simd_elem)
            self.current_block.add_instr(
                IRInstr(
                    "cast",
                    [scalar_value, simd_elem],
                    result=cast_val,
                )
            )
            scalar_value = cast_val

        # Create a SIMD vector with all lanes set to the scalar value
        v = self.new_temp(simd_type)
        self.current_block.add_instr(
            IRInstr(
                "simd_broadcast",
                [simd_elem, str(simd_size), scalar_value],
                result=v,
            )
        )
        return v

    def _emit_simd_sum(self, simd_val, simd_type):
        """Emit horizontal sum reduction for SIMD vector."""
        simd_elem, simd_size = simd_elem_and_size(simd_type)
        if simd_elem is None or simd_size is None:
            # Fallback to scalar extracts
            result = self.new_temp(simd_elem)
            self.current_block.add_instr(
                IRInstr("undef", [], result=result)
            )
            return result

        v = self.new_temp(simd_elem)
        self.current_block.add_instr(
            IRInstr(
                "simd_sum",
                [simd_elem, str(simd_size), simd_val],
                result=v,
            )
        )
        return v


    @staticmethod
    def _prepare_union_stores(block, val, target_type, source_type):
        """Box ``val`` into ``target_type`` before storing it in a container.

        The union instruction is inserted after any instructions already in
        ``block`` but before its terminator, and the returned SSA value has
        ``target_type``.
        """
        if source_type == target_type:
            return val
        if (
            is_union_type(target_type)
            and is_union_type(source_type)
            and set(union_members(source_type)).issubset(
                union_members(target_type)
            )
        ):
            converted = self.new_temp(target_type)
            block.add_instr(
                IRInstr(
                    "union_retag",
                    [target_type, val],
                    result=converted,
                )
            )
            return converted
        if is_union_type(source_type) and is_union_type(target_type):
            if set(union_members(source_type)).issubset(
                union_members(target_type)
            ):
                return val
        if not is_union_type(target_type) or source_type not in union_members(target_type):
            return val
        converted = self.new_temp(target_type)
        block.add_instr(
            IRInstr(
                "union_init",
                [target_type, source_type, val],
                result=converted,
            )
        )
        return converted

    @staticmethod
    def _dict_types(dict_type):
        """Return ``(key_type, value_type)`` for a ``Dict[...]`` type string."""
        inner = dict_type[5:-1]
        depth = 0
        for i, ch in enumerate(inner):
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
            elif ch == ',' and depth == 0:
                return inner[:i].strip(), inner[i + 1:].strip()
        return inner.strip(), "Unknown"

    def _emit_stmt_list(self, stmts):

        for stmt in stmts:
            if self.current_block.terminator is not None:
                break

            self.emit_stmt(stmt)


    def build_from_ast(self, ast, native_sigs=None, native_types=None, comptime_values=None):
        self.comptime_values = comptime_values or {}
        for type_name, fields in (native_types or []):
            self.module.add_type(type_name, fields)

        # First pass: register module-level variable declarations
        allowed_top = {
            "VarDecl",
            "FunctionDef",
            "ClassDef",
            "StructDef",
            "ThreadNode",
            "ImportStmt",
            "ComptimeStmt",
        }
        for node in ast:
            tn = type(node).__name__
            if tn == "VarDecl":
                self._register_module_var(node)
                if (
                    node.expr is not None
                    and not isinstance(node.expr, LiteralExpr)
                ):
                    self.module_var_init_nodes.append(node)
            elif tn == "ComptimeStmt":
                self._eval_comptime(node)
            elif tn not in allowed_top:
                abort(
                    "Statements are not allowed at module level"
                    " (only variable declarations, functions, structs, classes, and threads)"
                )

        self.module_var_names = {name for name, _, _ in self.module.module_vars}
        self.module.module_var_inits = [
            (node.name, node.var_type)
            for node in self.module_var_init_nodes
        ]

        for node in ast:
            if type(node).__name__ == "StructDef":
                fields = [
                    (f.name, f.var_type)
                    for f in node.fields
                ]

                self.module.add_type(
                    node.name,
                    fields,
                )
                # Store struct definition for type lookup
                self.struct_defs[node.name] = node.fields

            elif type(node).__name__ == "ClassDef":
                fields = [
                    (f.name, f.var_type)
                    for f in node.fields
                ]

                self.module.add_type(
                    node.name,
                    fields,
                )
                self.module.class_bases[node.name] = node.base
                # Store class definition for type lookup
                self.class_defs[node.name] = node.fields

        for node in ast:
            if isinstance(node, FunctionDef):
                self._register_func(node)

            elif type(node).__name__ == "ClassDef":
                for method in node.methods:
                    self._register_func(method)

        self.module_threads = [
            node for node in ast if type(node).__name__ == "ThreadNode"
        ]

        for qname, (params, return_type) in (native_sigs or {}).items():
            self.func_returns[qname] = return_type
            self.func_params[qname] = params

        for node in ast:
            if isinstance(node, FunctionDef):
                self.emit_function(node)

            elif type(node).__name__ == "ClassDef":
                for method in node.methods:
                    self.emit_function(method)

        if self.module_var_init_nodes:
            self.emit_module_var_inits()

        if self.module_threads:
            self.emit_module_threads()

        return self.module

    def emit_module_var_inits(self):
        """Emit runtime stores for module variables with non-literal initializers."""
        f = IRFunction("__threadon_module_vars_init", [], "NoneType")
        self.module.add_func(f)

        self.current_func = f
        self.temp_counter = 0
        self._if_seq = 0
        self.aliases = {}
        self.ptr_vars = {}
        self.ref_vars = set()
        self.var_types = {}
        self.loop_stack = []

        entry = IRBlock("entry")
        f.add_block(entry)
        self.current_block = entry
        self.push_env()

        for node in self.module_var_init_nodes:
            value = self.emit_expr(node.expr)

            # Handle boxing to Py* handle types for module variables
            target_type = node.var_type
            if target_type in ("PyDict", "PyList", "PyFloat", "PyInt", "PyBool", "PyString"):
                box_kind = getattr(node.expr, "_box_to_py", None)
                expected_kind = {"PyDict": "dict", "PyList": "list", "PyFloat": "float", "PyInt": "int", "PyBool": "bool", "PyString": "string"}.get(target_type)
                if box_kind == expected_kind:
                    if target_type == "PyDict" and value.type.startswith("Dict["):
                        value = self._emit_box_dict_to_pydict(node.expr)
                    elif target_type == "PyList" and value.type.startswith("List["):
                        value = self._emit_box_list_to_pylist(node.expr)
                    elif target_type == "PyString" and value.type == "String":
                        value = self._box_to_pyhandle(value, value.type, target_type)
                    else:
                        value = self._box_to_pyhandle(value, value.type, target_type)

            self.current_block.add_instr(
                IRInstr(
                    "global_store",
                    [node.name, value],
                    result=None,
                )
            )

        self.pop_env()

        if self.current_block.terminator is None:
            self.current_block.set_terminator(IRInstr("ret_void", []))

        self.current_func = None
        self.current_block = None

    def _register_module_var(self, node):
        # node is VarDecl at module level
        name = node.name
        var_type = node.var_type
        init_val = None
        if node.expr is not None:
            from .nodes import LiteralExpr
            from .lexer import TokenType
            if isinstance(node.expr, LiteralExpr):
                token = node.expr.value
                if token.type == TokenType.NUMBER:
                    if var_type in FLOAT_TYPES or "e" in token.value or "." in token.value:
                        init_val = float(token.value)
                    else:
                        init_val = int(token.value)
                elif token.type == TokenType.TRUE:
                    init_val = True
                elif token.type == TokenType.FALSE:
                    init_val = False
                elif token.type == TokenType.STRING:
                    init_val = token.value
                else:
                    init_val = token.value
            else:
                pass
        self.module.module_vars.append((name, var_type, init_val))

    def _eval_comptime(self, node: ComptimeStmt):
        """Evaluate comptime statement at compile time and register as module variable."""
        try:
            value = eval_comptime(
                node,
                self.module.types,
                self.func_returns,
                self.module.class_bases,
                self.comptime_values,
            )
        except Exception as e:
            abort(f"Error evaluating comptime '{node.name}': {e}")

        self.comptime_values[node.name] = (node.var_type, value)
        # Register as module variable with the computed value
        self.module.module_vars.append((node.name, node.var_type, value))

    def _type_of_module_var(self, name):
        for n, t, _ in self.module.module_vars:
            if n == name:
                return t
        return "Int32"

    def _register_func(self, func_ast):
        self.func_returns[func_ast.name] = func_ast.return_type
        self.func_params[func_ast.name] = func_ast.params


    def collect_ref_vars(self, func_ast: FunctionDef):
        ref_vars = set()

        def walk_expr(expr):
            if expr is None:
                return

            t = type(expr).__name__

            if t == "RefExpr":
                inner = expr.inner

                if type(inner).__name__ == "VarExpr":
                    ref_vars.add(inner.name)

                walk_expr(inner)

            elif t == "BinaryExpr":
                walk_expr(expr.left)
                walk_expr(expr.right)

            elif t == "UnaryExpr":
                walk_expr(expr.expr)

            elif t == "CallExpr":
                for a in expr.args:
                    walk_expr(a)

            elif t == "FieldAccessExpr":
                walk_expr(expr.obj)

            elif t == "MethodCallExpr":
                walk_expr(expr.obj)
                for a in expr.args:
                    walk_expr(a)

            elif t == "ClassInitExpr":
                for a in expr.args:
                    walk_expr(a)

            elif t == "StructInitExpr":
                for v in expr.fields.values():
                    walk_expr(v)

            elif t == "ListLiteralExpr":
                for e in expr.elements:
                    walk_expr(e)

            elif t == "IndexExpr":
                walk_expr(expr.obj)
                walk_expr(expr.index)

            elif t == "SliceExpr":
                walk_expr(expr.obj)
                if expr.start is not None:
                    walk_expr(expr.start)
                if expr.end is not None:
                    walk_expr(expr.end)

        def walk_stmt(stmt):
            t = type(stmt).__name__

            if (
                t == "VarDecl"
                or t == "Assign"
                or t == "FieldAssign"
                or t == "AttrDecl"
            ):
                walk_expr(stmt.expr)

            elif t == "IndexAssign":
                walk_expr(stmt.target)
                if stmt.index is not None:
                    walk_expr(stmt.index)
                walk_expr(stmt.value)

            elif t == "ReturnStmt":
                walk_expr(stmt.value)

            elif t == "ExprStmt":
                walk_expr(stmt.expr)

            elif t == "IfStmt":
                walk_expr(stmt.condition)

                for s in stmt.body:
                    walk_stmt(s)

                for cond, body in stmt.elif_blocks:
                    walk_expr(cond)

                    for s in body:
                        walk_stmt(s)

                if stmt.else_body is not None:
                    for s in stmt.else_body:
                        walk_stmt(s)

            elif t == "WhileStmt":
                walk_expr(stmt.condition)

                for s in stmt.body:
                    walk_stmt(s)

                if stmt.step:
                    for s in stmt.step:
                        walk_stmt(s)

        for stmt in func_ast.body:
            walk_stmt(stmt)

        return ref_vars

    def _promote_to_alloca(
        self,
        name,
        var_type,
        init_val,
    ):
        name = self._resolve_alias(name)

        if name in self.ptr_vars:
            return self.ptr_vars[name]

        ptr = self.new_temp(
            f"{var_type}*"
        )

        # A ref may be used after an if/else merge even when the variable was
        # declared inside a branch.  Keep the allocation in the entry block so
        # the pointer dominates every later load and store.
        self.current_func.blocks[0].add_instr(
            IRInstr(
                "alloca",
                [var_type],
                result=ptr,
            )
        )

        init_val = self._wrap_union(init_val, var_type)

        self.current_block.add_instr(
            IRInstr(
                "store",
                [init_val, ptr],
                result=None,
            )
        )

        self.ptr_vars[name] = ptr

        return ptr

    def _declare_ref(self, name, var_type, value):
        """Initialise a ref-backed local, including branch re-declarations."""
        if name in self.ptr_vars:
            self.set_var(name, value)
        else:
            self._promote_to_alloca(name, var_type, value)


    def emit_function(self, func_ast: FunctionDef):
        f = IRFunction(
            func_ast.name,
            func_ast.params,
            func_ast.return_type,
        )

        self.module.add_func(f)

        self.current_func = f
        self.temp_counter = 0
        self._if_seq = 0

        self.aliases = {}

        self.ref_vars = self.collect_ref_vars(
            func_ast
        )

        self.ptr_vars = {}

        entry = IRBlock("entry")
        f.add_block(entry)

        self.current_block = entry

        self.push_env()

        for pname, ptype, _ in func_ast.params:
            val = self.new_temp(ptype)

            self.var_types[pname] = ptype

            self.set_var(
                pname,
                val,
            )

            entry.add_instr(
                IRInstr(
                    "param",
                    [pname],
                    result=val,
                )
            )

            if pname in self.ref_vars:
                self._promote_to_alloca(
                    pname,
                    ptype,
                    val,
                )

        self._emit_stmt_list(
            func_ast.body
        )

        if (
            func_ast.return_type == "NoneType"
            and self.current_block.terminator is None
        ):
            self.current_block.set_terminator(IRInstr("ret_void", []))

        self.pop_env()

        self.current_func = None
        self.current_block = None

    def emit_module_threads(self):
        """Emit a function that runs all module-level thread spawns."""
        f = IRFunction("__threadon_module_threads", [], "NoneType")
        self.module.add_func(f)

        self.current_func = f
        self.temp_counter = 0
        self._if_seq = 0
        self.aliases = {}
        self.ptr_vars = {}
        self.ref_vars = set()
        self.var_types = {}
        self.loop_stack = []

        entry = IRBlock("entry")
        f.add_block(entry)
        self.current_block = entry
        self.push_env()

        for node in self.module_threads:
            self.emit_thread(node)

        self.pop_env()

        if self.current_block.terminator is None:
            self.current_block.set_terminator(IRInstr("ret_void", []))

        self.current_func = None
        self.current_block = None

    def emit_stmt(self, node):
        if self.current_block.terminator is not None:
            return

        if isinstance(node, VarDecl):
            self.emit_var_decl(node)

        elif isinstance(node, Assign):
            self.emit_assign(node)

        elif isinstance(node, IndexAssign):
            self.emit_index_assign(node)

        elif isinstance(node, FieldAssign):
            self.emit_field_assign(node)

        elif isinstance(node, AttrDecl):
            self.emit_attr_decl(node)

        elif isinstance(node, ReturnStmt):
            self.emit_return(node)

        elif isinstance(node, BreakStmt):
            self.emit_break()

        elif isinstance(node, ContinueStmt):
            self.emit_continue()

        elif isinstance(node, IfStmt):
            self.emit_if(node)

        elif isinstance(node, WhileStmt):
            self.emit_while(node)

        elif isinstance(node, ThreadNode):
            self.emit_thread(node)

        elif isinstance(node, ComptimeStmt):
            # Comptime statements are already evaluated at compile time
            pass

        elif isinstance(node, ExprStmt):
            self.emit_expr_stmt(node.expr)

    def _is_list_mutator(self, expr):
        if not isinstance(expr, MethodCallExpr):
            return False
        obj_type = getattr(expr, "obj_type", None)
        return (
            isinstance(obj_type, str)
            and obj_type.startswith("List[")
            and expr.method in ("append", "pop", "insert", "remove", "reserve", "with_capacity")
        )

    def _mutator_root(self, expr):
        """Return the assignable receiver at the start of a mutator chain."""
        while self._is_list_mutator(expr):
            expr = expr.obj
        return expr

    def emit_expr_stmt(self, expr):
        if (
            isinstance(expr, CallExpr)
            and expr.func_name == "thread_exit"
        ):
            self.current_block.set_terminator(
                IRInstr("ret_void", [])
            )
            return
        if self._is_list_mutator(expr):
            new_val = self.emit_expr(expr)
            return self.assign_into(self._mutator_root(expr), new_val)
        if isinstance(expr, MethodCallExpr) and expr.method == "__setitem__":
            # Classes have value semantics: the method returns the modified
            # object, which must be written back into the indexed receiver.
            new_val = self.emit_expr(expr)
            return self.assign_into(expr.obj, new_val)
        return self.emit_expr(expr)

    def _walk_stmt_reads(self, stmt, reads, defs):
        t = type(stmt).__name__

        if t == "VarDecl":
            if stmt.name not in defs:
                defs.add(stmt.name)
            if stmt.expr is not None:
                self._walk_expr_reads(stmt.expr, reads, defs)

        elif t == "Assign":
            reads.add(stmt.name)
            self._walk_expr_reads(stmt.expr, reads, defs)

        elif t == "FieldAssign":
            reads.add(stmt.name)
            self._walk_expr_reads(stmt.expr, reads, defs)

        elif t == "AttrDecl":
            if stmt.expr is not None:
                self._walk_expr_reads(stmt.expr, reads, defs)

        elif t == "IndexAssign":
            self._walk_expr_reads(stmt.target, reads, defs)
            if stmt.index is not None:
                self._walk_expr_reads(stmt.index, reads, defs)
            self._walk_expr_reads(stmt.value, reads, defs)

        elif t == "ExprStmt":
            self._walk_expr_reads(stmt.expr, reads, defs)

        elif t == "ReturnStmt":
            if stmt.value is not None:
                self._walk_expr_reads(stmt.value, reads, defs)

        elif t == "IfStmt":
            self._walk_expr_reads(stmt.condition, reads, defs)
            for s in stmt.body:
                self._walk_stmt_reads(s, reads, defs)
            for cond, body in stmt.elif_blocks:
                self._walk_expr_reads(cond, reads, defs)
                for s in body:
                    self._walk_stmt_reads(s, reads, defs)
            if stmt.else_body is not None:
                for s in stmt.else_body:
                    self._walk_stmt_reads(s, reads, defs)

        elif t == "WhileStmt":
            self._walk_expr_reads(stmt.condition, reads, defs)
            for s in stmt.body:
                self._walk_stmt_reads(s, reads, defs)

        elif t == "ThreadNode":
            self._walk_expr_reads(stmt.condition, reads, defs)
            for s in stmt.body:
                self._walk_stmt_reads(s, reads, defs)

    def _walk_expr_reads(self, expr, reads, defs):
        if expr is None:
            return
        t = type(expr).__name__

        if t == "VarExpr":
            reads.add(expr.name)

        elif t in ("BinaryExpr", "CastExpr"):
            if hasattr(expr, "left"):
                self._walk_expr_reads(expr.left, reads, defs)
            if hasattr(expr, "right"):
                self._walk_expr_reads(expr.right, reads, defs)
            inner = getattr(expr, "expr", None)
            if inner is not None:
                self._walk_expr_reads(inner, reads, defs)

        elif t == "UnaryExpr":
            self._walk_expr_reads(expr.expr, reads, defs)

        elif t == "RefExpr":
            self._walk_expr_reads(expr.inner, reads, defs)

        elif t == "CallExpr":
            for a in expr.args:
                self._walk_expr_reads(a, reads, defs)

        elif t == "InterpolatedStringExpr":
            for kind, part in expr.parts:
                if kind == "expr":
                    self._walk_expr_reads(part, reads, defs)

        elif t == "FieldAccessExpr":
            self._walk_expr_reads(expr.obj, reads, defs)

        elif t == "IndexExpr":
            self._walk_expr_reads(expr.obj, reads, defs)
            self._walk_expr_reads(expr.index, reads, defs)

        elif t == "SliceExpr":
            self._walk_expr_reads(expr.obj, reads, defs)
            if expr.start is not None:
                self._walk_expr_reads(expr.start, reads, defs)
            if expr.end is not None:
                self._walk_expr_reads(expr.end, reads, defs)

        elif t == "ListLiteralExpr":
            for e in expr.elements:
                self._walk_expr_reads(e, reads, defs)

        elif t == "DictLiteralExpr":
            for k in expr.keys:
                self._walk_expr_reads(k, reads, defs)
            for v in expr.values:
                self._walk_expr_reads(v, reads, defs)

        elif t == "StructInitExpr":
            for e in expr.fields.values():
                self._walk_expr_reads(e, reads, defs)

        elif t == "MethodCallExpr":
            self._walk_expr_reads(expr.obj, reads, defs)
            for a in expr.args:
                self._walk_expr_reads(a, reads, defs)

        elif t == "ClassInitExpr":
            for a in expr.args:
                self._walk_expr_reads(a, reads, defs)

    def emit_thread(self, node):
        seq = self._thr_seq
        self._thr_seq += 1

        parent_func = self.current_func
        parent_block = self.current_block
        parent_env = self._effective_env()

        if parent_block.terminator is not None:
            self.current_block = parent_block
            return

        reads = set()
        defs = set()
        for stmt in node.body:
            self._walk_stmt_reads(stmt, reads, defs)

        captured = {
            name: parent_env[name]
            for name in sorted(
                reads - defs
            )
            if name in parent_env
        }

        thread_name = node.name
        body_name = f"__thread_{seq}_{thread_name}"

        saved_temp = self.temp_counter
        saved_if_seq = self._if_seq
        saved_aliases = self.aliases
        saved_ptr_vars = self.ptr_vars
        saved_ref_vars = self.ref_vars
        saved_var_types = self.var_types
        saved_loop_stack = self.loop_stack

        params = [
            (name, parent_env[name].type, None)
            for name in sorted(captured)
        ]

        f = IRFunction(
            body_name,
            params,
            "NoneType",
        )

        self.module.add_func(f)

        self.current_func = f
        self.temp_counter = 0
        self._if_seq = 0

        self.aliases = {}
        self.ptr_vars = {}
        self.ref_vars = set()
        self.var_types = {}
        self.loop_stack = []

        entry = IRBlock("entry")
        f.add_block(entry)
        self.current_block = entry

        self.push_env()

        for pname, ptype, _ in params:
            val = self.new_temp(ptype)

            self.var_types[pname] = ptype

            self.set_var(pname, val)

            entry.add_instr(
                IRInstr(
                    "param",
                    [pname],
                    result=val,
                )
            )

        self._emit_stmt_list(node.body)

        if self.current_block.terminator is None:
            self.current_block.set_terminator(
                IRInstr("ret_void", [])
            )

        self.pop_env()

        self.temp_counter = saved_temp
        self._if_seq = saved_if_seq
        self.aliases = saved_aliases
        self.ptr_vars = saved_ptr_vars
        self.ref_vars = saved_ref_vars
        self.var_types = saved_var_types
        self.loop_stack = saved_loop_stack

        self.current_func = parent_func
        self.current_block = parent_block

        spawn_block = IRBlock(
            f"thread{seq}_spawn"
        )
        after_block = IRBlock(
            f"thread{seq}_after"
        )

        parent_func.add_block(spawn_block)
        parent_func.add_block(after_block)

        cond_val = self.emit_expr(node.condition)
        cond_end = self.current_block

        if cond_end.terminator is None:
            cond_end.set_terminator(
                IRInstr(
                    "cond_br",
                    [
                        cond_val,
                        spawn_block.label,
                        after_block.label,
                    ],
                )
            )

        arg_vals = [
            self.get_var(name)
            for name in sorted(captured)
        ]

        self.current_block = spawn_block

        spawn_block.add_instr(
            IRInstr(
                "thread_spawn",
                [str(seq), thread_name, body_name]
                + arg_vals,
                result=None,
            )
        )

        spawn_block.set_terminator(
            IRInstr("br", [after_block.label])
        )

        self.current_block = after_block

    def emit_var_decl(self, node):
        self.var_types[node.name] = node.var_type

        if node.expr is None:
            val = self.new_temp(
                node.var_type
            )

            self.current_block.add_instr(
                IRInstr(
                    "undef",
                    [],
                    result=val,
                )
            )

            if node.name in self.ref_vars:
                self._declare_ref(node.name, node.var_type, val)
            else:
                self.set_var(
                    node.name,
                    val,
                )

            return

        if isinstance(node.expr, RefExpr):
            inner = node.expr.inner

            if type(inner).__name__ == "VarExpr":
                src_name = self._resolve_alias(
                    inner.name
                )

                if src_name not in self.ptr_vars:
                    cur_val = self.get_var(
                        src_name
                    )

                    self._promote_to_alloca(
                        src_name,
                        cur_val.type,
                        cur_val,
                    )

                self.ptr_vars[node.name] = (
                    self.ptr_vars[src_name]
                )

            else:
                src = self.emit_expr(
                    node.expr.inner
                )

                dest = self.new_temp(
                    src.type
                )

                self.current_block.add_instr(
                    IRInstr(
                        "ref_copy",
                        [src],
                        result=dest,
                    )
                )

                self.set_var(
                    node.name,
                    dest,
                )

            return

        # Special handling for PythonExpr with Py* target types
        if isinstance(node.expr, PythonExpr) and node.var_type in ("PyString", "PyClass", "PyDict", "PyList", "PyInt", "PyFloat", "PyBool"):
            # Use appropriate eval function based on target type
            code_str = self._emit_const_string(node.expr.code)
            
            # Collect Py* variables in scope
            py_vars = []
            for var_name, var_type in self.var_types.items():
                if var_type in ("PyDict", "PyList", "PyClass", "PyInt", "PyFloat", "PyBool", "PyString"):
                    if self._is_local_var(var_name):
                        py_vars.append(var_name)
            
            # Create count constant
            count_val = self.new_temp("Int64")
            self.current_block.add_instr(
                IRInstr("const", [str(len(py_vars))], result=count_val)
            )
            
            # Build call arguments: code_str, count, then pairs of (var_name, handle)
            if node.var_type == "PyString":
                call_args = ["python_eval_python_string_with_handles", code_str, count_val]
            else:
                call_args = ["python_eval_python_with_handles", code_str, count_val]
            
            for var_name in py_vars:
                name_str = self._emit_const_string(var_name)
                call_args.append(name_str)
                var_handle = self.get_var(var_name)
                call_args.append(var_handle)
            
            # Call appropriate function
            if node.var_type == "PyString":
                rhs = self.new_temp("PyString")
            else:
                rhs = self.new_temp("PyClass")
            self.current_block.add_instr(
                IRInstr(
                    "call",
                    call_args,
                    result=rhs,
                )
            )
            
            # Box to the target type if needed (for non-PyString targets)
            if node.var_type != "PyString" and node.var_type != "PyClass":
                rhs = self._box_to_pyhandle(rhs, "PyClass", node.var_type)
        else:
            rhs = self.emit_expr(node.expr)

        # Handle boxing to Py* handle types (PyDict, PyList, PyFloat, PyInt, PyBool, PyString)
        target_type = node.var_type
        if target_type in ("PyDict", "PyList", "PyFloat", "PyInt", "PyBool", "PyString"):
            # Check if the expression was marked for boxing to this type
            box_kind = getattr(node.expr, "_box_to_py", None)
            expected_kind = {"PyDict": "dict", "PyList": "list", "PyFloat": "float", "PyInt": "int", "PyBool": "bool", "PyString": "string"}.get(target_type)
            if box_kind == expected_kind:
                # Box the value to the appropriate Py* handle
                if target_type == "PyDict" and rhs.type.startswith("Dict["):
                    rhs = self._emit_box_dict_to_pydict(node.expr)
                elif target_type == "PyList" and rhs.type.startswith("List["):
                    rhs = self._emit_box_list_to_pylist(node.expr)
                elif target_type == "PyString" and rhs.type == "String":
                    rhs = self._box_to_pyhandle(rhs, rhs.type, target_type)
                else:
                    # For native types (float, int, bool) -> PyFloat/PyInt/PyBool
                    rhs = self._box_to_pyhandle(rhs, rhs.type, target_type)

        # Handle scalar broadcast to SIMD type
        if is_simd_type(node.var_type) and not is_simd_type(rhs.type):
            rhs = self._emit_simd_broadcast(node.var_type, rhs)

        if (
            is_union_type(rhs.type)
            and is_union_type(node.var_type)
            and rhs.type != node.var_type
        ):
            rhs = self._wrap_union(rhs, node.var_type)

        rhs = self._copy_shared(rhs)

        # Trust explicit type annotations: use declared type for type inference
        # This ensures variables with explicit type annotations (like PyClass) 
        # have the correct type for type inference, even if initializer type is Unknown
        if node.var_type and rhs.type != node.var_type:
            # Trust explicit type annotations for type inference
            rhs.type = node.var_type

        if node.name in self.ref_vars:
            self._declare_ref(node.name, node.var_type, rhs)
        else:
            self.set_var(
                node.name,
                rhs,
            )

    # Operations that LLVM's ``atomicrmw`` supports on integer globals.
    _ATOMIC_RMW_OPS = {
        "+": "add",
        "-": "sub",
        "&": "and",
        "|": "or",
        "^": "xor",
    }

    def _emit_global_rmw(self, node):
        """Emit a compound assignment to a module global as one atomic update.

        ``counter += 1`` is parsed as
        ``Assign(counter, BinaryExpr(VarExpr(counter), '+', 1))``.  Lowering it
        to an atomic *load*, an ``add`` and an atomic *store* lets two threads
        read the same old value and lose one of the increments.  ``atomicrmw``
        performs the whole read-modify-write indivisibly instead.

        Returns True if an atomic RMW was emitted.
        """
        if self._is_local_var(node.name):
            return False
        if (
            not hasattr(self, 'module_var_names')
            or node.name not in self.module_var_names
        ):
            return False

        expr = node.expr
        if not isinstance(expr, BinaryExpr):
            return False
        rmw_op = self._ATOMIC_RMW_OPS.get(expr.op)
        if rmw_op is None:
            return False
        if not isinstance(expr.left, VarExpr) or expr.left.name != node.name:
            return False

        var_type = self._type_of_module_var(node.name)
        # atomicrmw is only available for integer types up to 64 bits.
        if var_type not in ALL_INT_TYPES or var_type in ("Int256", "UInt256"):
            return False

        rhs = self.emit_expr(expr.right)
        if rhs.type != var_type:
            # Keep LLVM's atomic operands the same width as the global.
            cast = self.new_temp(var_type)
            self.current_block.add_instr(
                IRInstr("cast", [rhs, var_type], result=cast)
            )
            rhs = cast

        self.current_block.add_instr(
            IRInstr(
                "global_rmw",
                [node.name, rmw_op, rhs],
                result=None,
            )
        )
        return True

    def emit_assign(self, node):
        if self._emit_global_rmw(node):
            return

        rhs = self.emit_expr(node.expr)

        # Handle scalar broadcast to SIMD type
        var_type = self.var_types.get(node.name)
        if var_type and is_simd_type(var_type) and not is_simd_type(rhs.type):
            rhs = self._emit_simd_broadcast(var_type, rhs)

        if not self._is_local_var(node.name) and hasattr(self, 'module_var_names') and node.name in self.module_var_names:
            # module-level variable: atomic store
            self.current_block.add_instr(
                IRInstr(
                    "global_store",
                    [node.name, rhs],
                    result=None,
                )
            )
            return

        var_type = self.var_types.get(node.name)
        if (
            is_union_type(rhs.type)
            and is_union_type(var_type)
            and rhs.type != var_type
        ):
            rhs = self._wrap_union(rhs, var_type)

        rhs = self._copy_shared(rhs)

        self.set_var(
            node.name,
            rhs,
        )

    def emit_index_assign(self, node):
        value = self.emit_expr(
            node.value
        )

        return self.assign_into(
            node.target,
            value,
        )

    def assign_into(self, target, value):
        if isinstance(target, IndexExpr):
            base = self.emit_expr(
                target.obj
            )

            idx = self.emit_expr(
                target.index
            )

            if isinstance(base.type, str) and base.type.startswith("Dict["):
                key_type, value_type = self._dict_types(base.type)
                idx = self._wrap_union(idx, key_type)
                value = self._wrap_union(value, value_type)
            elif is_simd_type(base.type):
                pass
            elif is_simdmatrix_type(base.type):
                # SIMDMatrix[row] = value - a scalar broadcasts across the whole row.
                elem_type, vector_width, _ = simdmatrix_elem_width_rows(base.type)
                if not is_simd_type(value.type):
                    value = self._emit_simd_broadcast(
                        f"SIMD[{elem_type},{vector_width}]", value
                    )
            elif isinstance(base.type, str) and base.type.startswith("List["):
                value_type = base.type[5:-1]
                value = self._wrap_union(value, value_type)

            new = self.new_temp(
                base.type
            )

            if (
                isinstance(base.type, str)
                and base.type.startswith("Dict[")
            ):
                self.current_block.add_instr(
                    IRInstr(
                        "dict_set",
                        [base, idx, value],
                        result=new,
                    )
                )
            elif is_simd_type(base.type):
                self.current_block.add_instr(
                    IRInstr(
                        "simd_set",
                        [base, idx, value],
                        result=new,
                    )
                )
            elif is_simdmatrix_type(base.type):
                self.current_block.add_instr(
                    IRInstr(
                        "simdmatrix_set",
                        [base, idx, value],
                        result=new,
                    )
                )
            else:
                self.current_block.add_instr(
                    IRInstr(
                        "list_set",
                        [base, idx, value],
                        result=new,
                    )
                )

            return self.assign_into(
                target.obj,
                new,
            )

        if isinstance(target, FieldAccessExpr):
            base = self.emit_expr(
                target.obj
            )

            fres = self.new_temp(
                base.type
            )

            self.current_block.add_instr(
                IRInstr(
                    "store_field",
                    [
                        base,
                        target.field,
                        value,
                    ],
                    result=fres,
                )
            )

            return self.assign_into(
                target.obj,
                fres,
            )

        if isinstance(target, VarExpr):
            self.set_var(
                target.name,
                value,
            )

            return value

        return value

    def emit_field_assign(self, node):
        rhs = self._copy_shared(
            self.emit_expr(node.expr)
        )

        base = self.get_var(
            node.name
        )

        res = self.new_temp(
            base.type
        )

        self.current_block.add_instr(
            IRInstr(
                "store_field",
                [
                    base,
                    node.field,
                    rhs,
                ],
                result=res,
            )
        )

        self.set_var(
            node.name,
            res,
        )

    def emit_attr_decl(self, node):
        if node.expr is None:
            return

        rhs = self.emit_expr(
            node.expr
        )

        base = self.get_var(
            node.name
        )

        res = self.new_temp(
            base.type
        )

        self.current_block.add_instr(
            IRInstr(
                "store_field",
                [
                    base,
                    node.field,
                    rhs,
                ],
                result=res,
            )
        )

        self.set_var(
            node.name,
            res,
        )

    def emit_return(self, node):
        if node.value is None:
            self.current_block.set_terminator(
                IRInstr(
                    "ret_void",
                    [],
                )
            )

            return

        val = self.emit_expr(
            node.value
        )

        ret_type = getattr(
            self.current_func,
            "return_type",
            None,
        )
        if ret_type is not None:
            val = self._wrap_union(val, ret_type)

        if val.type == "NoneType":
            self.current_block.set_terminator(
                IRInstr(
                    "ret_void",
                    [],
                )
            )
        else:
            self.current_block.set_terminator(
                IRInstr(
                    "ret",
                    [val],
                )
            )


    def emit_if(self, node):
        parent_env = self._effective_env()

        seq = self._if_seq
        self._if_seq += 1

        suffix = f"{seq}_" if seq else ""

        merge = IRBlock(
            f"merge{suffix}"
        )

        self.current_func.add_block(
            merge
        )

        branches = (
            [(node.condition, node.body)]
            + list(node.elif_blocks)
        )

        n = len(branches)
        has_else = (
            node.else_body is not None
        )

        cond_blocks = []
        body_blocks = []

        for i in range(n):
            cb = IRBlock(
                f"ifcond{suffix}{i}"
            )

            bb = IRBlock(
                f"ifbody{suffix}{i}"
            )

            cond_blocks.append(cb)
            body_blocks.append(bb)

            self.current_func.add_block(cb)
            self.current_func.add_block(bb)

        if has_else:
            else_block = IRBlock(
                f"elsebody{suffix}"
            )

            self.current_func.add_block(
                else_block
            )
        else:
            fallthrough = IRBlock(
                f"fallthrough{suffix}"
            )

            self.current_func.add_block(
                fallthrough
            )

        if self.current_block.terminator is None:
            self.current_block.set_terminator(
                IRInstr(
                    "br",
                    [cond_blocks[0].label],
                )
            )

        merge_preds = []

        for i in range(n):
            cond, body = branches[i]

            cb = cond_blocks[i]
            bb = body_blocks[i]

            if i + 1 < n:
                false_tgt = (
                    cond_blocks[i + 1].label
                )
            elif has_else:
                false_tgt = else_block.label
            else:
                false_tgt = fallthrough.label

            self.current_block = cb

            cond_val = self.emit_expr(
                cond
            )
            cond_end = self.current_block

            if cond_end.terminator is None:
                cond_end.set_terminator(
                    IRInstr(
                        "cond_br",
                        [
                            cond_val,
                            bb.label,
                            false_tgt,
                        ],
                    )
                )

            self.current_block = bb

            self.push_env()

            self._emit_stmt_list(body)

            env = self.env_stack[-1].copy()

            self.pop_env()

            body_end = self.current_block
            if body_end.terminator is None:
                body_end.set_terminator(
                    IRInstr(
                        "br",
                        [merge.label],
                    )
                )

                merge_preds.append(
                    (body_end, env)
                )

        if has_else:
            self.current_block = else_block

            self.push_env()

            self._emit_stmt_list(
                node.else_body
            )

            env = self.env_stack[-1].copy()

            self.pop_env()

            else_end = self.current_block
            if else_end.terminator is None:
                else_end.set_terminator(
                    IRInstr(
                        "br",
                        [merge.label],
                    )
                )

                merge_preds.append(
                    (else_end, env)
                )

        else:
            fallthrough.set_terminator(
                IRInstr(
                    "br",
                    [merge.label],
                )
            )

            merge_preds.append(
                (
                    fallthrough,
                    parent_env,
                )
            )


        self.current_block = merge

        merge_env = {}

        all_vars = set(parent_env)

        for _, env in merge_preds:
            all_vars |= set(env)

        for var in all_vars:
            vals = []

            for _, env in merge_preds:
                if var in env:
                    vals.append(
                        env[var]
                    )

                elif var in parent_env:
                    vals.append(
                        parent_env[var]
                    )

                else:
                    undef = self.new_temp(
                        "Unknown"
                    )

                    merge.add_instr(
                        IRInstr(
                            "undef",
                            [],
                            result=undef,
                        )
                    )

                    vals.append(undef)

            if not vals:
                continue

            if all(
                v.name == vals[0].name
                for v in vals
            ):
                merge_env[var] = vals[0]

            else:
                declared = self.var_types.get(var)

                if (
                    is_union_type(declared)
                    and all(
                        v.type == declared
                        or (
                            is_union_type(v.type)
                            and set(union_members(v.type)).issubset(
                                union_members(declared)
                            )
                        )
                        or (
                            not is_union_type(v.type)
                            and v.type in union_members(declared)
                        )
                        for v in vals
                    )
                ):
                    wrap_vals = []
                    for k, v in enumerate(vals):
                        wrap_vals.append(
                            self._wrap_union_in_block(
                                merge_preds[k][0], v, declared
                            )
                        )

                    res = self.new_temp(declared)

                    incoming = [
                        (
                            merge_preds[k][0].label,
                            wrap_vals[k],
                        )
                        for k in range(len(wrap_vals))
                    ]

                    phi = IRPhi(
                        res,
                        incoming,
                    )

                    merge.add_instr(phi)

                    merge_env[var] = res

                    continue

                res = self.new_temp(
                    vals[0].type
                )

                incoming = [
                    (
                        merge_preds[k][0].label,
                        vals[k],
                    )
                    for k in range(len(vals))
                ]

                phi = IRPhi(
                    res,
                    incoming,
                )

                merge.add_instr(phi)

                merge_env[var] = res

        self.env_stack[-1] = merge_env


    def emit_while(self, node):
        parent_env = self._effective_env()

        seq = self._if_seq
        self._if_seq += 1

        suffix = f"{seq}_" if seq else ""

        entry_block = self.current_block

        cond_block = IRBlock(
            f"whilecond{suffix}"
        )

        body_block = IRBlock(
            f"whilebody{suffix}"
        )

        latch_block = IRBlock(
            f"whilelatch{suffix}"
        )

        merge_block = IRBlock(
            f"whilemerge{suffix}"
        )

        for block in (
            cond_block,
            body_block,
            latch_block,
            merge_block,
        ):
            self.current_func.add_block(
                block
            )


        if entry_block.terminator is None:
            entry_block.set_terminator(
                IRInstr(
                    "br",
                    [cond_block.label],
                )
            )


        assigned = set()

        for stmt in node.body:
            self._collect_assigned(
                stmt,
                assigned,
            )

        if node.step:
            for stmt in node.step:
                self._collect_assigned(
                    stmt,
                    assigned,
                )

        loop_vars = {
            var
            for var in assigned
            if var in parent_env
            and var not in self.ptr_vars
        }


        phis = {}

        for var in sorted(loop_vars):
            initial = parent_env[var]

            declared = self.var_types.get(var)

            if (
                is_union_type(declared)
                and initial.type in union_members(declared)
            ):
                phi_type = declared
                entry_val = self._wrap_union_in_block(
                    entry_block, initial, declared
                )
            else:
                phi_type = initial.type
                entry_val = initial

            result = self.new_temp(
                phi_type
            )

            phi = IRPhi(
                result,
                [
                    (
                        entry_block.label,
                        entry_val,
                    )
                ],
            )

            phis[var] = phi

            cond_block.add_instr(phi)


        cond_env = dict(parent_env)

        for var, phi in phis.items():
            cond_env[var] = phi.result

        self.env_stack[-1] = cond_env

        self.current_block = cond_block

        cond_val = self.emit_expr(
            node.condition
        )
        cond_end = self.current_block

        if cond_end.terminator is None:
            cond_end.set_terminator(
                IRInstr(
                    "cond_br",
                    [
                        cond_val,
                        body_block.label,
                        merge_block.label,
                    ],
                )
            )


        self.current_block = body_block

        self.push_env()

        for var, phi in phis.items():
            self.env_stack[-1][var] = (
                phi.result
            )

        loop_ctx = {
            "cond_block": cond_block,
            "latch_block": latch_block,
            "merge_block": merge_block,
            "phis": phis,
            "continue_edges": [],
            "merge_phis": {},
        }

        self.loop_stack.append(loop_ctx)

        self._emit_stmt_list(
            node.body
        )

        body_env = self.env_stack[-1].copy()
        body_end = self.current_block

        self.pop_env()

        continue_edges = loop_ctx["continue_edges"]
        merge_phis = loop_ctx["merge_phis"]

        self.loop_stack.pop()

        if body_end.terminator is None:
            body_end.set_terminator(
                IRInstr(
                    "br",
                    [latch_block.label],
                )
            )

            fallthrough_edge = (body_end, body_env)

        else:
            fallthrough_edge = None

        if node.step or continue_edges:
            self._emit_loop_latch(
                node,
                phis,
                cond_block,
                latch_block,
                fallthrough_edge,
                continue_edges,
            )

        elif fallthrough_edge is not None:
            self.current_block = latch_block

            latch_block.set_terminator(
                IRInstr(
                    "br",
                    [cond_block.label],
                )
            )

            back_label = latch_block.label

            for var, phi in phis.items():
                back_val = self._safe_env_lookup(
                    body_env,
                    var,
                    body_end,
                )

                declared = self.var_types.get(var)

                if (
                    is_union_type(declared)
                    and is_union_type(phi.result.type)
                ):
                    latch_val = self._wrap_union_in_block(
                        latch_block, back_val, declared
                    )

                    phi.incoming.append(
                        (
                            back_label,
                            latch_val,
                        )
                    )

                    phi.args = [
                        value
                        for _, value in phi.incoming
                    ]

                    if isinstance(
                        latch_val,
                        SSAValue,
                    ):
                        if phi not in latch_val.users:
                            latch_val.users.append(
                                phi
                            )

                    if isinstance(
                        back_val,
                        SSAValue,
                    ):
                        if phi not in back_val.users:
                            back_val.users.append(
                                phi
                            )

                    continue

                phi.incoming.append(
                    (
                        back_label,
                        back_val,
                    )
                )

                phi.args = [
                    value
                    for _, value in phi.incoming
                ]

                if isinstance(
                    back_val,
                    SSAValue,
                ):
                    if phi not in back_val.users:
                        back_val.users.append(
                            phi
                        )

        if merge_phis:
            for var, phi in merge_phis.items():
                cond_phi = phis[var]

                phi.incoming.append(
                    (
                        cond_block.label,
                        cond_phi.result,
                    )
                )

                phi.args = [
                    value
                    for _, value in phi.incoming
                ]

                if isinstance(
                    cond_phi.result,
                    SSAValue,
                ):
                    if phi not in cond_phi.result.users:
                        cond_phi.result.users.append(
                            phi
                        )

        self.current_block = merge_block

        merge_env = dict(parent_env)

        for var, phi in phis.items():
            if var in merge_phis:
                merge_env[var] = merge_phis[var].result
            else:
                merge_env[var] = phi.result

        self.env_stack[-1] = merge_env


    def emit_break(self):
        if not self.loop_stack:
            raise compile_error(
                "SSA error: 'break' outside of a loop"
            )

        ctx = self.loop_stack[-1]

        merge = ctx["merge_block"]

        env = dict(self._effective_env())

        self.current_block.set_terminator(
            IRInstr(
                "br",
                [merge.label],
            )
        )

        merge_phis = ctx["merge_phis"]

        for var, cond_phi in ctx["phis"].items():
            val = self._safe_env_lookup(
                env,
                var,
                self.current_block,
            )

            if (
                is_union_type(cond_phi.result.type)
                and val.type != cond_phi.result.type
            ):
                val = self._wrap_union_in_block(
                    self.current_block,
                    val,
                    cond_phi.result.type,
                )

            phi = merge_phis.get(var)

            if phi is None:
                res = self.new_temp(
                    cond_phi.result.type
                )

                phi = IRPhi(
                    res,
                    [],
                )

                merge.add_instr(phi)

                merge_phis[var] = phi

            phi.incoming.append(
                (
                    self.current_block.label,
                    val,
                )
            )

            phi.args = [
                value
                for _, value in phi.incoming
            ]

            if isinstance(
                val,
                SSAValue,
            ):
                if phi not in val.users:
                    val.users.append(
                        phi
                    )


    def emit_continue(self):
        if not self.loop_stack:
            raise compile_error(
                "SSA error: 'continue' outside of a loop"
            )

        ctx = self.loop_stack[-1]

        env = dict(self._effective_env())

        self.current_block.set_terminator(
            IRInstr(
                "br",
                [ctx["latch_block"].label],
            )
        )

        ctx["continue_edges"].append(
            (self.current_block, env)
        )


    def _emit_loop_latch(
        self,
        node,
        phis,
        cond_block,
        latch_block,
        fallthrough_edge,
        continue_edges,
    ):
        back_edges = []

        if fallthrough_edge is not None:
            back_edges.append(fallthrough_edge)

        back_edges.extend(continue_edges)

        if not back_edges:
            return

        self.current_block = latch_block

        latch_env = {}

        for var, cond_phi in phis.items():
            edges = []

            for blk, env in back_edges:
                val = self._safe_env_lookup(
                    env,
                    var,
                    blk,
                )

                if (
                    is_union_type(cond_phi.result.type)
                    and val.type != cond_phi.result.type
                ):
                    val = self._wrap_union_in_block(
                        blk,
                        val,
                        cond_phi.result.type,
                    )

                edges.append((blk, val))

            if len(edges) == 1:
                latch_env[var] = edges[0][1]
                continue

            res = self.new_temp(
                cond_phi.result.type
            )

            incoming = [
                (blk.label, val)
                for blk, val in edges
            ]

            phi = IRPhi(
                res,
                [],
            )

            phi.incoming = incoming
            phi.args = [
                value
                for _, value in incoming
            ]

            latch_block.add_instr(phi)

            for _, val in edges:
                if isinstance(
                    val,
                    SSAValue,
                ):
                    if phi not in val.users:
                        val.users.append(
                            phi
                        )

            latch_env[var] = res

        if node.step:
            saved_env = self.env_stack[-1]

            self.env_stack[-1] = latch_env

            self._emit_stmt_list(
                node.step
            )

            latch_env = dict(self._effective_env())

            self.env_stack[-1] = saved_env

        for var, cond_phi in phis.items():
            val = latch_env[var]

            cond_phi.incoming.append(
                (
                    latch_block.label,
                    val,
                )
            )

            cond_phi.args = [
                value
                for _, value in cond_phi.incoming
            ]

            if isinstance(
                val,
                SSAValue,
            ):
                if cond_phi not in val.users:
                    val.users.append(
                        cond_phi
                    )

        latch_block.set_terminator(
            IRInstr(
                "br",
                [cond_block.label],
            )
        )


    def _collect_assigned(self, stmt, out):


        if isinstance(stmt, (list, tuple)):
            for s in stmt:
                self._collect_assigned(
                    s,
                    out,
                )
            return

        t = type(stmt).__name__

        if t == "Assign":
            out.add(stmt.name)

        elif t == "FieldAssign":
            out.add(stmt.name)

        elif t == "AttrDecl":
            out.add(stmt.name)

        elif t == "IndexAssign":
            self._collect_target_names(
                stmt.target,
                out,
            )

        elif t == "ExprStmt":
            if self._is_list_mutator(stmt.expr):
                self._collect_target_names(
                    self._mutator_root(stmt.expr),
                    out,
                )

        elif t == "VarDecl":
            out.add(stmt.name)

        elif t == "IfStmt":
            self._collect_assigned(
                stmt.body,
                out,
            )

            for _, body in stmt.elif_blocks:
                self._collect_assigned(
                    body,
                    out,
                )

            if stmt.else_body is not None:
                self._collect_assigned(
                    stmt.else_body,
                    out,
                )

        elif t == "WhileStmt":
            for s in stmt.body:
                self._collect_assigned(
                    s,
                    out,
                )

            if stmt.step:
                for s in stmt.step:
                    self._collect_assigned(
                        s,
                        out,
                    )

    def _collect_target_names(self, target, out):
        if isinstance(target, VarExpr):
            out.add(target.name)

        elif isinstance(target, IndexExpr):
            self._collect_target_names(
                target.obj,
                out,
            )

        elif isinstance(target, FieldAccessExpr):
            self._collect_target_names(
                target.obj,
                out,
            )


    def _safe_env_lookup(
        self,
        env,
        var,
        block,
    ):
        if var in env:
            return env[var]

        raise compile_error(
            f"SSA error: loop variable '{var}' "
            f"has no value on back-edge from "
            f"block '{block.label}'"
        )


    def _is_expr_node(self, x):
        return x is not None and (
            isinstance(x, Expr)
            or type(x).__name__ == "CastExpr"
        )

    def _var_names(self, expr):
        names = []

        if isinstance(expr, VarExpr):
            return [expr.name]

        if isinstance(expr, LiteralExpr):
            return []

        for attr in ("left", "right", "expr", "inner", "obj", "index"):
            sub = getattr(expr, attr, None)

            if self._is_expr_node(sub):
                names += self._var_names(sub)

        for attr in ("args", "elements"):
            items = getattr(expr, attr, None)

            if isinstance(items, list):
                for item in items:
                    if self._is_expr_node(item):
                        names += self._var_names(item)

        fields = getattr(expr, "fields", None)

        if isinstance(fields, dict):
            for fval in fields.values():
                if self._is_expr_node(fval):
                    names += self._var_names(fval)
        elif isinstance(fields, list):
            for item in fields:
                if isinstance(item, tuple) and len(item) == 2:
                    if self._is_expr_node(item[1]):
                        names += self._var_names(item[1])
                elif self._is_expr_node(item):
                    names += self._var_names(item)

        parts = getattr(expr, "parts", None)

        if isinstance(parts, list):
            for kind, val in parts:
                if kind == "expr" and self._is_expr_node(val):
                    names += self._var_names(val)

        return names

    def _emit_const_string(self, text):
        v = self.new_temp("String")

        self.current_block.add_instr(
            IRInstr(
                "const",
                [text],
                result=v,
            )
        )

        return v

    def _emit_const_int(self, value):
        v = self.new_temp("Int64")

        self.current_block.add_instr(
            IRInstr(
                "const",
                [str(value)],
                result=v,
            )
        )

        return v

    def _interp_part_to_string(self, part):
        kind, val = part

        if kind == "lit":
            return self._emit_const_string(val)

        v = self.emit_expr(val)

        if v.type not in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
            cast = self.new_temp("String")

            self.current_block.add_instr(
                IRInstr(
                    "cast",
                    [v, "String"],
                    result=cast,
                )
            )

            return cast

        return v

    def emit_interpolated_string(self, node):
        if node.kind == "f":
            parts = [
                self._interp_part_to_string(p)
                for p in node.parts
            ]

            res = self.new_temp("String")

            self.current_block.add_instr(
                IRInstr(
                    "tmpl_concat",
                    parts,
                    result=res,
                )
            )

            return res

        return self._emit_t_string(node)

    def _expr_struct_key(self, expr):
        """Stable, structure-sensitive key for an interpolation expression."""
        if expr is None or isinstance(expr, (str, int, float, bool)):
            return (type(expr).__name__, expr)
        if type(expr).__name__ == "VarExpr":
            # Captured variables are passed separately to the renderer, so
            # their names must not create distinct render functions.
            return ("VarExpr",)
        if isinstance(expr, (list, tuple)):
            return tuple(self._expr_struct_key(e) for e in expr)
        if hasattr(expr, "__dataclass_fields__"):
            return (
                type(expr).__name__,
                tuple(
                    (field, self._expr_struct_key(getattr(expr, field)))
                    for field in expr.__dataclass_fields__
                ),
            )
        return (type(expr).__name__, repr(expr))

    def _emit_t_string(self, node):
        captures = []

        for kind, val in node.parts:
            if kind == "lit":
                continue

            for name in self._var_names(val):
                name = self._resolve_alias(name)

                if name not in captures:
                    captures.append(name)

        ptrs = []

        for name in captures:
            val = self.get_var(name)
            ptr = self._promote_to_alloca(
                name,
                val.type,
                val,
            )
            ptrs.append(ptr)

        shape = (
            tuple(
                (
                    kind,
                    val if kind == "lit" else self._expr_struct_key(val),
                )
                for kind, val in node.parts
            ),
            tuple(p.type for p in ptrs),
        )

        if shape in self._render_funcs:
            render_name = self._render_funcs[shape]
        else:
            render_name = f"__threadon_render_{self._render_seq}"
            self._render_seq += 1
            self._render_funcs[shape] = render_name
            self._build_render_function(
                render_name,
                node,
                captures,
                ptrs,
            )

        tmpl = self.new_temp("String")

        self.current_block.add_instr(
            IRInstr(
                "template_new",
                [render_name] + ptrs,
                result=tmpl,
            )
        )

        return tmpl

    def _build_render_function(
        self,
        render_name,
        node,
        captures,
        ptrs,
    ):
        render = IRFunction(render_name, [], "String")
        self.module.add_func(render)

        entry = IRBlock("entry")
        render.add_block(entry)

        saved_func = self.current_func
        saved_block = self.current_block
        saved_env = self.env_stack
        saved_ptrs = self.ptr_vars
        saved_aliases = self.aliases
        saved_tc = self.temp_counter
        saved_seq = self._if_seq

        self.current_func = render
        self.current_block = entry
        self.env_stack = []
        self.ptr_vars = {}
        self.aliases = {}
        self.temp_counter = 0
        self._if_seq = 0

        self.push_env()

        payload = self.new_temp("TemplatePayload")

        entry.add_instr(
            IRInstr(
                "param",
                ["payload"],
                result=payload,
            )
        )

        render.payload_param_name = payload.name

        for i, name in enumerate(captures):
            vtype = ptrs[i].type[:-1]

            pv = self.new_temp(vtype)

            entry.add_instr(
                IRInstr(
                    "tmpl_payload_val",
                    [i, vtype],
                    result=pv,
                )
            )

            self.env_stack[-1][name] = pv

        parts = [
            self._interp_part_to_string(p)
            for p in node.parts
        ]

        res = self.new_temp("String")

        entry.add_instr(
            IRInstr(
                "tmpl_concat",
                parts,
                result=res,
            )
        )

        entry.set_terminator(
            IRInstr("ret", [res])
        )

        self.current_func = saved_func
        self.current_block = saved_block
        self.env_stack = saved_env
        self.ptr_vars = saved_ptrs
        self.aliases = saved_aliases
        self.temp_counter = saved_tc
        self._if_seq = saved_seq

    def _fill_default_args(self, func_name, args, self_slots):
        params = self.func_params.get(func_name)

        if params is not None:
            if self_slots:
                params = params[1:]

            for _, _, default in params[len(args):]:
                if default is None:
                    raise compile_error(
                        f"Missing argument for call to '{func_name}'"
                    )

                args.append(self.emit_expr(default))

        return args

    def _emit_method_call(self, expr):
        obj_val = self.emit_expr(expr.obj)
        is_mutator = self._is_list_mutator(expr)
        owner = expr.owner or expr.obj_type
        obj_type = expr.obj_type

        # Handle SIMD.sum() - horizontal reduction
        if is_simd_type(obj_type) and expr.method == "sum" and not expr.args:
            return self._emit_simd_sum(obj_val, obj_type)

        # Dynamic Python object method call
        if obj_type in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            return self._emit_pyclass_method_call(expr, obj_val)

        if owner != obj_type:
            owner_fields = self.module.types.get(owner, {})

            parts = [owner]

            for fname in owner_fields:
                fv = self.new_temp(owner_fields[fname])

                self.current_block.add_instr(
                    IRInstr(
                        "field",
                        [obj_val, fname],
                        result=fv,
                    )
                )

                parts.append(fname)
                parts.append(fv)

            self_val = self.new_temp(owner)

            self.current_block.add_instr(
                IRInstr(
                    "struct_init",
                    parts,
                    result=self_val,
                )
            )
        else:
            self_val = obj_val

        args = [
            self.emit_expr(a)
            for a in expr.args
        ]


        if is_mutator:
            params = None
            ret_type = expr.ret_type or "Unknown"
            if (
                isinstance(obj_type, str)
                and obj_type.startswith("List[")
                and expr.method in ("append", "insert", "remove", "reserve", "with_capacity")
                and args
            ):
                elem_type = obj_type[5:-1]
                if is_union_type(elem_type):
                    args[-1] = self._wrap_union(args[-1], elem_type)
        else:
            args = self._fill_default_args(
                expr.func_name,
                args,
                self_slots=True,
            )

            params = self.func_params.get(
                expr.func_name
            )
            if params is not None:
                args = [
                    self._wrap_union(a, params[i + 1][1])
                    for i, a in enumerate(args)
                ]

            ret_type = self.func_returns.get(
                expr.func_name,
                expr.ret_type or "Unknown",
            )
        call_name = expr.func_name
        if is_mutator:
            call_name = f"list.{expr.func_name}"
        v = self.new_temp(ret_type)

        self.current_block.add_instr(
            IRInstr(
                "call",
                [call_name] + [self_val] + args,
                result=v,
            )
        )

        return v

    def _emit_pyclass_method_call(self, expr, obj_val):
        # Dynamic Python object method dispatch.
        # Calls runtime helper: __threadon_py_method_call(obj, method, argc, a0,a1,a2,a3) -> PyClass
        # All arguments must be PyClass handles; box non-PyClass values.
        method_name = self._emit_const_string(expr.method)
        arg_vals = [self.emit_expr(a) for a in expr.args]
        
        args = []
        for arg_val in arg_vals:
            arg_type = arg_val.type
            if arg_type in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                args.append(arg_val)
            else:
                # Box the value as a PyClass handle by creating a Python object
                boxed = self._box_to_pyclass(arg_val, arg_type)
                args.append(boxed)
        
        # pad to 4 args with null PyClass values
        while len(args) < 4:
            nullv = self.new_temp("PyClass")
            self.current_block.add_instr(IRInstr("const", ["__threadon_null__"], result=nullv))
            args.append(nullv)
        # argc
        argc = self.new_temp("Int64")
        self.current_block.add_instr(IRInstr("const", [len(expr.args)], result=argc))
        ret_type = expr.ret_type or "PyClass"
        v = self.new_temp(ret_type)
        self.current_block.add_instr(
            IRInstr(
                "call",
                ["__threadon_py_method_call", obj_val, method_name, argc] + args[:4],
                result=v,
            )
        )
        return v

    def _box_to_pyclass(self, val, typ):
        """Convert a native Threadon value to a PyClass handle by creating a Python object."""
        # For now, emit a call to a runtime helper that does the boxing
        # This is a placeholder - we'll use the existing marshaling logic
        if typ in ("Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64"):
            # Convert integer to Python int and get handle
            helper = "__threadon_box_int"
        elif typ in ("Float32", "Float64"):
            helper = "__threadon_box_float"
        elif typ == "Bool":
            helper = "__threadon_box_bool"
        elif typ == "String":
            helper = "__threadon_box_pystring"
        elif typ.startswith("List["):
            # Box list to PyList handle first, then treat as PyClass
            return self._emit_box_list_to_pylist_from_val(val, typ)
        elif typ.startswith("Dict["):
            # Box dict to PyDict handle first, then treat as PyClass
            return self._emit_box_dict_to_pydict_from_val(val, typ)
        else:
            # Default: treat as already a handle
            return val
        
        boxed = self.new_temp("PyClass")
        self.current_block.add_instr(
            IRInstr("call", [helper, val], result=boxed)
        )
        return boxed

    def _box_to_pyhandle(self, val, typ, target_type):
        """Convert a native Threadon value to a specific Py* handle type."""
        # For PyFloat/PyInt/PyBool/PyString, we box the value and return the specific handle type
        if target_type == "PyFloat" and typ in ("Float32", "Float64"):
            helper = "__threadon_box_float"
        elif target_type == "PyInt" and typ in ALL_INT_TYPES:
            helper = "__threadon_box_int"
        elif target_type == "PyBool" and typ == "Bool":
            helper = "__threadon_box_bool"
        elif target_type == "PyString" and typ == "String":
            helper = "__threadon_box_pystring"
        elif target_type == "PyList" and typ.startswith("List["):
            return self._emit_box_list_to_pylist_from_val(val, typ)
        elif target_type == "PyDict" and typ.startswith("Dict["):
            return self._emit_box_dict_to_pydict_from_val(val, typ)
        else:
            # Fall back to generic PyClass boxing
            return self._box_to_pyclass(val, typ)
        
        boxed = self.new_temp(target_type)
        self.current_block.add_instr(
            IRInstr("call", [helper, val], result=boxed)
        )
        return boxed

    def _emit_box_list_to_pylist(self, expr):
        """Emit code to convert a Threadon List literal to a PyList handle by directly building Python list."""
        elems = [self.emit_expr(e) for e in expr.elements]
        
        if not elems:
            # Empty list: create empty Python list
            v = self.new_temp("PyList")
            self.current_block.add_instr(
                IRInstr("call", ["__threadon_box_empty_list"], result=v)
            )
            return v
        
        # Determine element type
        elem_type = elems[0].type
        
        # Box each element to a PyClass handle first
        boxed_elems = [self._box_to_pyhandle(e, e.type, "PyClass") for e in elems]
        
        # Use fixed-argument function (max 20 elements)
        max_args = 20
        if len(boxed_elems) > max_args:
            raise compile_error(f"List literal too large for boxing (max {max_args} elements)")
        
        # Pad with null handles
        null_handle = self.new_temp("PyClass")
        self.current_block.add_instr(IRInstr("const", ["__threadon_null__"], result=null_handle))
        while len(boxed_elems) < max_args:
            boxed_elems.append(null_handle)
        
        # Emit element type as string constant
        elem_type_str = self._emit_const_string(elem_type)
        count_val = self._emit_const_int(len(boxed_elems))
        
        # Call helper that takes element type, count, and fixed number of handles
        args = ["__threadon_box_list_from_handles", elem_type_str, count_val] + boxed_elems
        v = self.new_temp("PyList")
        self.current_block.add_instr(
            IRInstr("call", args, result=v)
        )
        return v

    def _emit_box_dict_to_pydict(self, expr):
        """Emit code to convert a Threadon Dict literal to a PyDict handle by directly building Python dict."""
        keys = [self.emit_expr(k) for k in expr.keys]
        vals = [self.emit_expr(v) for v in expr.values]
        
        if not keys:
            # Empty dict: create empty Python dict
            v = self.new_temp("PyDict")
            self.current_block.add_instr(
                IRInstr("call", ["__threadon_box_empty_dict"], result=v)
            )
            return v
        
        # Determine key type (assume all keys have same type)
        key_type = keys[0].type
        
        # Box each key to PyClass handle
        boxed_keys = [self._box_to_pyhandle(k, k.type, "PyClass") for k in keys]
        
        # Box each value to PyClass handle (each value can have different type)
        # Special handling for List values: use _emit_box_list_to_pylist_from_val to get proper PyList handle
        boxed_vals = []
        for v in vals:
            v_type = v.type
            if isinstance(v_type, str) and v_type.startswith("List["):
                # For list values, use the list boxing function which properly boxes elements
                boxed_vals.append(self._emit_box_list_to_pylist_from_val(v, v_type))
            else:
                boxed_vals.append(self._box_to_pyhandle(v, v_type, "PyClass"))
        
        # Interleave keys and values: key0, val0, key1, val1, ...
        interleaved = []
        for bk, bv in zip(boxed_keys, boxed_vals):
            interleaved.append(bk)
            interleaved.append(bv)
        
        # Emit key type as string constant
        key_type_str = self._emit_const_string(key_type)
        # For val_type, we use "PyClass" since values are already boxed to PyClass handles
        val_type_str = self._emit_const_string("PyClass")
        count_val = self._emit_const_int(len(keys))
        
        if len(keys) > 10:
            raise compile_error("Dict literal too large for boxing (max 10 pairs)")
        
        # Call the variadic C function
        args = ["__threadon_box_dict_from_handles", key_type_str, val_type_str, count_val] + interleaved
        v = self.new_temp("PyDict")
        self.current_block.add_instr(
            IRInstr("call", args, result=v)
        )
        return v

    def _emit_box_list_to_pylist_from_val(self, val, typ):
        """Convert an already-emitted List value to a PyList handle."""
        # val is a List struct {len, cap, data}; extract components and pass to helper
        # The List struct is {i64 len, i64 cap, i8* data}; we need len and data
        # Use extractvalue instructions to get the components (indices 0 and 2)
        len_val = self.new_temp("Int64")
        self.current_block.add_instr(
            IRInstr("extractvalue", [val, "0"], result=len_val)
        )
        data_val = self.new_temp("i8*")
        self.current_block.add_instr(
            IRInstr("extractvalue", [val, "2"], result=data_val)
        )
        
        boxed = self.new_temp("PyList")
        self.current_block.add_instr(
            IRInstr("call", ["__threadon_box_list_from_struct", len_val, data_val], result=boxed)
        )
        return boxed

    def _emit_box_dict_to_pydict_from_val(self, val, typ):
        """Convert an already-emitted Dict value to a PyDict handle."""
        # val is a Dict struct {len, keys, values}; extract components
        len_val = self.new_temp("Int64")
        self.current_block.add_instr(
            IRInstr("extractvalue", [val, "0"], result=len_val)
        )
        keys_val = self.new_temp("i8**")
        self.current_block.add_instr(
            IRInstr("extractvalue", [val, "1"], result=keys_val)
        )
        values_val = self.new_temp("i8**")
        self.current_block.add_instr(
            IRInstr("extractvalue", [val, "2"], result=values_val)
        )
        
        boxed = self.new_temp("PyDict")
        self.current_block.add_instr(
            IRInstr("call", ["__threadon_box_dict_from_struct", len_val, keys_val, values_val], result=boxed)
        )
        return boxed

    def _emit_box_dict_to_pydict(self, expr):
        """Emit code to convert a Threadon Dict literal to a PyDict handle by directly building Python dict."""
        keys = [self.emit_expr(k) for k in expr.keys]
        vals = [self.emit_expr(v) for v in expr.values]
        
        if not keys:
            # Empty dict: create empty Python dict
            v = self.new_temp("PyDict")
            self.current_block.add_instr(
                IRInstr("call", ["__threadon_box_empty_dict"], result=v)
            )
            return v
        
        # Determine key type (assume all keys have same type)
        key_type = keys[0].type
        
        # Box each key to PyClass handle
        boxed_keys = [self._box_to_pyhandle(k, k.type, "PyClass") for k in keys]
        
        # Box each value to PyClass handle (each value can have different type)
        # Special handling for List values: use _emit_box_list_to_pylist_from_val to get proper PyList handle
        boxed_vals = []
        for v in vals:
            v_type = v.type
            if isinstance(v_type, str) and v_type.startswith("List["):
                # For list values, use the list boxing function which properly boxes elements
                boxed_vals.append(self._emit_box_list_to_pylist_from_val(v, v_type))
            else:
                boxed_vals.append(self._box_to_pyhandle(v, v_type, "PyClass"))
        
        # Interleave keys and values: key0, val0, key1, val1, ...
        interleaved = []
        for bk, bv in zip(boxed_keys, boxed_vals):
            interleaved.append(bk)
            interleaved.append(bv)
        
        # Emit key type as string constant
        key_type_str = self._emit_const_string(key_type)
        # For val_type, we use "PyClass" since values are already boxed to PyClass handles
        val_type_str = self._emit_const_string("PyClass")
        count_val = self._emit_const_int(len(keys))
        
        if len(keys) > 10:
            raise compile_error("Dict literal too large for boxing (max 10 pairs)")
        
        # Call the variadic C function
        args = ["__threadon_box_dict_from_handles", key_type_str, val_type_str, count_val] + interleaved
        v = self.new_temp("PyDict")
        self.current_block.add_instr(
            IRInstr("call", args, result=v)
        )
        return v

    def _emit_class_init(self, expr):
        init_name = expr.init_name

        args = [
            self.emit_expr(a)
            for a in expr.args
        ]

        if init_name is None:
            v = self.new_temp(expr.class_name)

            self.current_block.add_instr(
                IRInstr(
                    "undef",
                    [],
                    result=v,
                )
            )

            return v

        self_val = self.new_temp(expr.class_name)

        self.current_block.add_instr(
            IRInstr(
                "undef",
                [],
                result=self_val,
            )
        )

        args = self._fill_default_args(
            init_name,
            args,
            self_slots=True,
        )

        params = self.func_params.get(
            init_name
        )
        if params is not None:
            args = [
                self._wrap_union(a, params[i + 1][1])
                for i, a in enumerate(args)
            ]

        ret_type = self.func_returns.get(
            init_name,
            expr.class_name,
        )

        is_inherited = ret_type != expr.class_name

        if is_inherited:
            base_fields = self.module.types.get(ret_type, {})
            all_fields = self.module.types.get(expr.class_name, {})

            parts = [ret_type]
            for fname in base_fields:
                fv = self.new_temp(base_fields[fname])
                self.current_block.add_instr(
                    IRInstr("field", [self_val, fname], result=fv)
                )
                parts.append(fname)
                parts.append(fv)
            call_self = self.new_temp(ret_type)
            self.current_block.add_instr(
                IRInstr("struct_init", parts, result=call_self)
            )
        else:
            call_self = self_val

        v = self.new_temp(ret_type)

        self.current_block.add_instr(
            IRInstr(
                "call",
                [init_name] + [call_self] + args,
                result=v,
            )
        )

        if not is_inherited:
            return v

        parts = [expr.class_name]
        for fname in all_fields:
            if fname in base_fields:
                fv = self.new_temp(base_fields[fname])
                self.current_block.add_instr(
                    IRInstr("field", [v, fname], result=fv)
                )
            else:
                fv = self.new_temp(all_fields[fname])
                self.current_block.add_instr(
                    IRInstr("field", [self_val, fname], result=fv)
                )
            parts.append(fname)
            parts.append(fv)
        d = self.new_temp(expr.class_name)
        self.current_block.add_instr(
            IRInstr("struct_init", parts, result=d)
        )

        return d

    def _emit_short_circuit_expr(self, expr):
        """Emit ``and``/``or`` with a conditional branch around the RHS."""
        left = self.emit_expr(expr.left)
        if left.type != "Bool":
            raise compile_error(
                f"operator '{expr.op}' is not supported for "
                f"'{left.type}' and '{getattr(expr.right, 'type', 'Unknown')}'",
                line=getattr(expr, "lineno", None),
            )

        left_block = self.current_block
        seq = self.temp_counter
        rhs_block = IRBlock(f"boolrhs{seq}")
        merge_block = IRBlock(f"boolmerge{seq}")
        self.current_func.add_block(rhs_block)
        self.current_func.add_block(merge_block)

        if expr.op == "and":
            true_target = rhs_block.label
            false_target = merge_block.label
        else:
            true_target = merge_block.label
            false_target = rhs_block.label

        left_block.set_terminator(
            IRInstr(
                "cond_br",
                [left, true_target, false_target],
            )
        )

        self.current_block = rhs_block
        right = self.emit_expr(expr.right)
        if right.type != "Bool":
            raise compile_error(
                f"operator '{expr.op}' is not supported for "
                f"'{left.type}' and '{right.type}'",
                line=getattr(expr, "lineno", None),
            )

        rhs_end = self.current_block
        if rhs_end.terminator is None:
            rhs_end.set_terminator(
                IRInstr("br", [merge_block.label])
            )

        self.current_block = merge_block
        result = self.new_temp("Bool")
        merge_block.add_instr(
            IRPhi(
                result,
                [
                    (left_block.label, left),
                    (rhs_end.label, right),
                ],
            )
        )
        return result

    def emit_expr(self, expr):
        if isinstance(expr, LiteralExpr):
            t = expr.type
            val = expr.value.value

            v = self.new_temp(t)

            self.current_block.add_instr(
                IRInstr(
                    "const",
                    [val],
                    result=v,
                )
            )

            return v

        if isinstance(expr, CastExpr):
            src = self.emit_expr(
                expr.expr
            )

            v = self.new_temp(
                expr.target_type
            )

            self.current_block.add_instr(
                IRInstr(
                    "cast",
                    [
                        src,
                        expr.target_type,
                    ],
                    result=v,
                )
            )

            return v

        if isinstance(expr, InterpolatedStringExpr):
            return self.emit_interpolated_string(expr)

        if isinstance(expr, VarExpr):
            if self._is_local_var(expr.name):
                return self.get_var(expr.name)
            if hasattr(self, 'comptime_values') and expr.name in self.comptime_values:
                ctype, cval = self.comptime_values[expr.name]
                v = self.new_temp(ctype)
                self.current_block.add_instr(
                    IRInstr(
                        "const",
                        [cval],
                        result=v,
                    )
                )
                return v
            if hasattr(self, 'module_var_names') and expr.name in self.module_var_names:
                v = self.new_temp(self._type_of_module_var(expr.name))
                self.current_block.add_instr(
                    IRInstr(
                        "global_load",
                        [expr.name],
                        result=v,
                    )
                )
                return v
            return self.get_var(expr.name)

        if isinstance(expr, RefExpr):
            src = self.emit_expr(
                expr.inner
            )

            v = self.new_temp(
                src.type
            )

            self.current_block.add_instr(
                IRInstr(
                    "ref_copy",
                    [src],
                    result=v,
                )
            )

            return v

        if isinstance(expr, UnaryExpr):
            operand = self.emit_expr(
                expr.expr
            )

            op_map = {
                "-": "neg",
                "+": "pos",
                "not": "not",
            }

            op = op_map.get(
                expr.op,
                expr.op,
            )

            v = self.new_temp(
                operand.type
            )

            self.current_block.add_instr(
                IRInstr(
                    op,
                    [operand],
                    result=v,
                )
            )

            return v

        if isinstance(expr, BinaryExpr):
            if expr.op in ("and", "or"):
                return self._emit_short_circuit_expr(expr)

            left = self.emit_expr(
                expr.left
            )

            right = self.emit_expr(
                expr.right
            )

            if expr.op == "+" and left.type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool") and right.type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
                v = self.new_temp("String")
                self.current_block.add_instr(
                    IRInstr(
                        "str_concat",
                        [left, right],
                        result=v,
                    )
                )
                return v

            if is_simd_type(left.type) or is_simd_type(right.type):
                if left.type != right.type:
                    raise compile_error(
                        f"SIMD operator '{expr.op}' requires matching types, "
                        f"got '{left.type}' and '{right.type}'",
                        line=getattr(expr, "lineno", None),
                    )
                simd_ops = {
                    "+": "add", "-": "sub", "*": "mul", "/": "div",
                    "//": "floordiv", "%": "mod",
                    "<": "cmp_lt", ">": "cmp_gt", "<=": "cmp_le",
                    ">=": "cmp_ge", "==": "cmp_eq", "!=": "cmp_ne",
                }
                if expr.op not in simd_ops:
                    raise compile_error(
                        f"SIMD does not support operator '{expr.op}'",
                        line=getattr(expr, "lineno", None),
                    )
                op = simd_ops[expr.op]
                vtype = (
                    simd_with_leaf(left.type, "Bool")
                    if op.startswith("cmp_")
                    else left.type
                )
                v = self.new_temp(vtype)
                self.current_block.add_instr(
                    IRInstr(op, [left, right], result=v)
                )
                return v

            op_map = {
                "<": "cmp_lt",
                ">": "cmp_gt",
                "<=": "cmp_le",
                ">=": "cmp_ge",
                "==": "cmp_eq",
                "!=": "cmp_ne",
                "+": "add",
                "-": "sub",
                "*": "mul",
                "/": "div",
                "//": "floordiv",
                "**": "pow",
                "%": "mod",
            }

            op = op_map.get(
                expr.op,
                expr.op,
            )

            if op.startswith("cmp_"):
                vtype = "Bool"
            elif op in ("and", "or"):
                if left.type != "Bool" or right.type != "Bool":
                    raise compile_error(
                        f"operator '{expr.op}' is not supported for "
                        f"'{left.type}' and '{right.type}'",
                        line=getattr(expr, "lineno", None),
                    )
                vtype = "Bool"
            elif is_union_type(left.type) or is_union_type(right.type):
                lms = union_members(left.type) if is_union_type(left.type) else [left.type]
                rms = union_members(right.type) if is_union_type(right.type) else [right.type]
                result_members = set()
                for lm in lms:
                    for rm in rms:
                        result_members.add(common_numeric_type(lm, rm))
                if len(result_members) == 1:
                    vtype = result_members.pop()
                else:
                    vtype = union_str(result_members)
            else:
                numeric = set(ALL_INT_TYPES) | set(FLOAT_TYPES) | {"Bool"}
                if left.type not in numeric or right.type not in numeric:
                    raise compile_error(
                        f"operator '{expr.op}' is not supported for "
                        f"'{left.type}' and '{right.type}'",
                        line=getattr(expr, "lineno", None),
                    )
                vtype = common_numeric_type(left.type, right.type)

            v = self.new_temp(vtype)

            self.current_block.add_instr(
                IRInstr(
                    op,
                    [left, right],
                    result=v,
                )
            )

            return v

        if isinstance(expr, CallExpr):
            # Special case for type() - it's a compile-time function
            if expr.func_name == "type" and len(expr.args) == 1:
                # Get the type of the argument expression
                arg_type = self._get_expr_type(expr.args[0])
                # Return the type name as a string constant
                v = self.new_temp("String")
                self.current_block.add_instr(
                    IRInstr(
                        "const",
                        [f'"{arg_type}"'],
                        result=v,
                    )
                )
                return v

            args = [
                self.emit_expr(a)
                for a in expr.args
            ]

            params = self.func_params.get(
                expr.func_name
            )

            if params is not None:
                if len(expr.args) > len(params):
                    raise compile_error(
                        f"too many arguments for '{expr.func_name}': "
                        f"expected {len(params)}, got {len(expr.args)}",
                        line=getattr(expr, "lineno", None),
                    )
                for _, _, default in params[
                    len(expr.args):
                ]:
                    if default is None:
                        raise compile_error(
                            f"Missing argument for call to '{expr.func_name}'",
                            line=getattr(expr, "lineno", None),
                        )

                    args.append(
                        self.emit_expr(default)
                    )

                # Aggregate arguments are passed by value.  Keep a separate
                # reference for the callee so its mutations trigger COW
                # instead of changing the caller's backing buffer.
                owned_args = []
                for a in args:
                    if (
                        isinstance(a, SSAValue)
                        and self._type_has_managed(a.type)
                    ):
                        copied = self.new_temp(a.type)
                        self.current_block.add_instr(
                            IRInstr("ref_copy", [a], result=copied)
                        )
                        owned_args.append(copied)
                    else:
                        owned_args.append(a)
                args = owned_args

                args = [
                    self._wrap_union(a, params[i][1])
                    for i, a in enumerate(args)
                ]

            ret_type = self.func_returns.get(
                expr.func_name
            )

            if ret_type is None:
                if expr.func_name == "dict_key":
                    coll_type = args[0].type
                    bracket = coll_type[5:-1]
                    comma_idx = None
                    depth = 0
                    for ci, ch in enumerate(bracket):
                        if ch == "[":
                            depth += 1
                        elif ch == "]":
                            depth -= 1
                        elif ch == "," and depth == 0:
                            comma_idx = ci
                            break
                    ret_type = (
                        bracket[:comma_idx].strip()
                        if comma_idx is not None
                        else bracket.strip()
                    )
                else:
                    ret_type = BUILTIN_SIGS.get(
                        expr.func_name,
                        ("", "Unknown"),
                    )[1]

            v = self.new_temp(
                ret_type
            )

            self.current_block.add_instr(
                IRInstr(
                    "call",
                    [expr.func_name] + args,
                    result=v,
                )
            )

            return v

        if isinstance(expr, StructInitExpr):
            args = [expr.struct_name]

            for fname, fexpr in (
                expr.fields.items()
            ):
                args.append(fname)
                args.append(
                    self._copy_shared(self.emit_expr(fexpr))
                )

            v = self.new_temp(
                expr.struct_name
            )

            self.current_block.add_instr(
                IRInstr(
                    "struct_init",
                    args,
                    result=v,
                )
            )

            return v

        if isinstance(expr, MethodCallExpr):
            return self._emit_method_call(expr)

        if isinstance(expr, ClassInitExpr):
            return self._emit_class_init(expr)

        if isinstance(expr, ListLiteralExpr):
            # Check if this literal needs to be boxed to a PyList handle
            if getattr(expr, "_box_to_py", None) == "list":
                return self._emit_box_list_to_pylist(expr)
            
            elems = [
                self.emit_expr(e)
                for e in expr.elements
            ]

            if expr.type is not None and is_simd_type(expr.type):
                simd_elem, simd_size = simd_elem_and_size(expr.type)
                if len(elems) != simd_size:
                    raise compile_error(
                        f"SIMD literal requires exactly {simd_size} elements, "
                        f"got {len(elems)}",
                        line=getattr(expr, "lineno", None),
                    )
                v = self.new_temp(expr.type)
                self.current_block.add_instr(
                    IRInstr(
                        "simd_init",
                        [simd_elem, str(simd_size)] + elems,
                        result=v,
                    )
                )
                return v

            if expr.type is not None and is_simdmatrix_type(expr.type):
                # SIMDMatrix initialization from list literal
                # For empty list, create zero-initialized flat vector
                elem_type, vector_width, row_count = simdmatrix_elem_width_rows(expr.type)
                flat_lanes = simdmatrix_flat_lanes(expr.type)
                if len(elems) == 0:
                    # Zero initialization
                    v = self.new_temp(expr.type)
                    self.current_block.add_instr(
                        IRInstr(
                            "simdmatrix_init",
                            [elem_type, str(vector_width), str(row_count), str(flat_lanes)],
                            result=v,
                        )
                    )
                    return v
                # Non-empty list: flatten elements
                if len(elems) != flat_lanes:
                    raise compile_error(
                        f"SIMDMatrix literal requires exactly {flat_lanes} elements, "
                        f"got {len(elems)}",
                        line=getattr(expr, "lineno", None),
                    )
                v = self.new_temp(expr.type)
                self.current_block.add_instr(
                    IRInstr(
                        "simdmatrix_init",
                        [elem_type, str(vector_width), str(row_count), str(flat_lanes)] + elems,
                        result=v,
                    )
                )
                return v

            if (
                expr.type is not None
                and expr.type.startswith("List[")
            ):
                elem_type = expr.type[5:-1]

            elif elems:
                elem_type = elems[0].type

            else:
                elem_type = "Unknown"

            if is_union_type(elem_type):
                elems = [self._wrap_union(e, elem_type) for e in elems]

            v = self.new_temp(
                f"List[{elem_type}]"
            )

            self.current_block.add_instr(
                IRInstr(
                    "list_init",
                    [elem_type] + elems,
                    result=v,
                )
            )

            return v

        if isinstance(expr, PythonExpr):
            # Python expression: evaluate at runtime with variable injection
            # We need to collect all Py* variables in scope that are already defined
            py_vars = []
            for var_name, var_type in self.var_types.items():
                if var_type in ("PyDict", "PyList", "PyClass", "PyInt", "PyFloat", "PyBool", "PyString"):
                    # Check if variable is already defined (in env_stack)
                    if self._is_local_var(var_name):
                        py_vars.append(var_name)
            
            # Create a string constant for the python code
            code_str = self._emit_const_string(expr.code)
            # Create count constant
            count_val = self.new_temp("Int64")
            self.current_block.add_instr(
                IRInstr("const", [str(len(py_vars))], result=count_val)
            )
            
            # Build the call arguments: code_str, count, then pairs of (var_name, handle)
            if getattr(expr, "type", None) == "PyString":
                call_args = ["python_eval_python_string_with_handles", code_str, count_val]
            else:
                call_args = ["python_eval_python_with_handles", code_str, count_val]
            for var_name in py_vars:
                # Emit string constant for variable name
                name_str = self._emit_const_string(var_name)
                call_args.append(name_str)
                # Variable handle
                var_handle = self.get_var(var_name)
                call_args.append(var_handle)
            
            if getattr(expr, "type", None) == "PyString":
                v = self.new_temp("PyString")
            else:
                v = self.new_temp("PyClass")
            self.current_block.add_instr(
                IRInstr(
                    "call",
                    call_args,
                    result=v,
                )
            )
            return v

        if isinstance(expr, DictLiteralExpr):
            # Check if this literal needs to be boxed to a PyDict handle
            if getattr(expr, "_box_to_py", None) == "dict":
                return self._emit_box_dict_to_pydict(expr)
            
            keys_vals = []
            for k in expr.keys:
                keys_vals.append(self.emit_expr(k))
            for v in expr.values:
                keys_vals.append(self.emit_expr(v))

            if (
                expr.type is not None
                and expr.type.startswith("Dict[")
            ):
                inner = expr.type[5:-1]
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
                    key_type = inner[:comma_idx].strip()
                    val_type = inner[comma_idx + 1:].strip()
                else:
                    key_type = "Unknown"
                    val_type = "Unknown"
            elif keys_vals:
                key_type = keys_vals[0].type
                val_type = keys_vals[len(expr.keys)].type
            else:
                key_type = "Unknown"
                val_type = "Unknown"

            if is_union_type(key_type):
                keys_vals[:len(expr.keys)] = [
                    self._wrap_union(k, key_type)
                    for k in keys_vals[:len(expr.keys)]
                ]
            if is_union_type(val_type):
                keys_vals[len(expr.keys):] = [
                    self._wrap_union(v, val_type)
                    for v in keys_vals[len(expr.keys):]
                ]

            v = self.new_temp(
                f"Dict[{key_type},{val_type}]"
            )

            self.current_block.add_instr(
                IRInstr(
                    "dict_init",
                    [key_type, val_type] + keys_vals,
                    result=v,
                )
            )

            return v

        if isinstance(expr, IndexExpr):
            obj = self.emit_expr(
                expr.obj
            )

            idx = self.emit_expr(
                expr.index
            )

            obj_type = obj.type

            if is_simd_type(obj_type):
                elem_type, _ = simd_elem_and_size(obj_type)
                v = self.new_temp(elem_type)
                self.current_block.add_instr(
                    IRInstr("simd_get", [obj, idx], result=v)
                )
                return v

            if is_simdmatrix_type(obj_type):
                # SIMDMatrix[row] returns a SIMD vector (row)
                elem_type, vector_width, _ = simdmatrix_elem_width_rows(obj_type)
                v = self.new_temp(f"SIMD[{elem_type},{vector_width}]")
                self.current_block.add_instr(
                    IRInstr("simdmatrix_get", [obj, idx], result=v)
                )
                return v

            if (
                isinstance(obj_type, str)
                and obj_type.startswith("List[")
            ):
                elem_type = obj_type[5:-1]
                v = self.new_temp(elem_type)
                self.current_block.add_instr(
                    IRInstr(
                        "list_get",
                        [obj, idx],
                        result=v,
                    )
                )
                return v

            if (
                isinstance(obj_type, str)
                and obj_type.startswith("Dict[")
            ):
                inner = obj_type[5:-1]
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
                    key_type = inner[:comma_idx].strip()
                    val_type = inner[comma_idx + 1:].strip()
                else:
                    key_type = inner.strip()
                    val_type = "Unknown"
                idx = self._wrap_union(idx, key_type)
                v = self.new_temp(val_type)
                self.current_block.add_instr(
                    IRInstr(
                        "dict_get",
                        [obj, idx],
                        result=v,
                    )
                )
                return v

            if (
                isinstance(obj_type, str)
                and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool")
            ):
                v = self.new_temp("String")
                self.current_block.add_instr(
                    IRInstr(
                        "string_get",
                        [obj, idx],
                        result=v,
                    )
                )
                return v

            v = self.new_temp("Unknown")
            self.current_block.add_instr(
                IRInstr(
                    "list_get",
                    [obj, idx],
                    result=v,
                )
            )
            return v

        if isinstance(expr, SliceExpr):
            obj = self.emit_expr(
                expr.obj
            )

            start = None
            end = None
            if expr.start is not None:
                start = self.emit_expr(
                    expr.start
                )
            if expr.end is not None:
                end = self.emit_expr(
                    expr.end
                )

            obj_type = obj.type

            if (
                isinstance(obj_type, str)
                and obj_type.startswith("List[")
            ):
                v = self.new_temp(obj_type)
                self.current_block.add_instr(
                    IRInstr(
                        "list_slice",
                        [obj, start, end],
                        result=v,
                    )
                )
                return v

            if (
                isinstance(obj_type, str)
                and obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool")
            ):
                v = self.new_temp("String")
                self.current_block.add_instr(
                    IRInstr(
                        "string_slice",
                        [obj, start, end],
                        result=v,
                    )
                )
                return v

            v = self.new_temp("Unknown")
            self.current_block.add_instr(
                IRInstr(
                    "list_slice",
                    [obj, start, end],
                    result=v,
                )
            )
            return v

        if isinstance(expr, FieldAccessExpr):
            base = self.emit_expr(
                expr.obj
            )

            ftype = self.module.types.get(
                base.type,
                {},
            ).get(
                expr.field,
                "Unknown",
            )

            v = self.new_temp(
                ftype
            )

            self.current_block.add_instr(
                IRInstr(
                    "field",
                    [
                        base,
                        expr.field,
                    ],
                    result=v,
                )
            )

            return v

        raise compile_error(
            f"Unknown expr type: "
            f"{type(expr).__name__}"
        )
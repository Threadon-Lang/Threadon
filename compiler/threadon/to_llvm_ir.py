import struct
import re 
import math
import sys
import os

from .errors import ThreadonError, abort, compile_error
from .builtins import (
    BUILTIN_SIGS,
    common_numeric_type,
    is_simd_type,
    is_simdmatrix_type,
    is_union_type,
    simd_elem_and_size,
    simd_flat_lanes,
    simd_leaf_type,
    simdmatrix_elem_width_rows,
    simdmatrix_flat_lanes,
    union_members,
)
from .to_high_ir import SSAValue, IRPhi

FLOAT_LLVM_TYPES = ("half", "float", "double")

LIST_MUTATOR_BUILTINS = ("append", "pop", "insert", "remove")

INT_LLVM_BITS = {"i8": 8, "i16": 16, "i32": 32, "i64": 64, "i256": 256}

THREADON_INT_BITS = {
    "Int8": 8, "Int16": 16, "Int32": 32, "Int64": 64, "Int256": 256,
    "UInt8": 8, "UInt16": 16, "UInt32": 32, "UInt64": 64, "UInt256": 256,
}

class _NullOut:
    def append(self, line):
        pass

class LLVMIRCompiler:


    def __init__(self,debug_mode=False,max_stack_depth=10_000,flag_inf=False):

        if max_stack_depth > 500_000:
            raise compile_error("Current stack depth is to big")

        self.module = None
        self.struct_field_indices = {}
        self.used_intrinsics = set()
        self.used_c_runtime = set()
        self.used_bigint_helpers = set()
        self.used_pow_widths = set()
        self.string_globals = {}
        self.out = []
        self.debug_mode = debug_mode
        self.flag_inf = flag_inf
        self.max_stack_depth = max_stack_depth
        self.block_end_label = {}
        self.used_checked_pow_widths = set()
        self.used_list_print = set()
        self.used_simd_print = set()
        self.used_dict_print = set()
        self.used_struct_print = set()
        self.used_union_print = set()
        self.templates_enabled = False
        self._tmp_seq = 0
        self.current_func = None
        self.union_types = {}
        self._union_seq = 0
        self._closure_types = {}
        self.module_globals = set()
        self.used_gc = False

    def compile(self, module, native_exports=None):
        self.module = module 
        self.used_gc = False
        self.native_symbols = {}
        self.func_name_set = {f.name for f in module.funcs}
        self.has_module_threads = "__threadon_module_threads" in self.func_name_set
        self.has_module_var_init = "__threadon_module_vars_init" in self.func_name_set
        for exp in (native_exports or []):
            qname = f"{exp['module']}.{exp['name']}"
            self.native_symbols[qname] = (exp["name"], exp["ret"], exp["args"])
        for name, fields in module.types.items():
            self.struct_field_indices[name] = {}
            for idx, (fname, _) in enumerate(fields.items()):
                self.struct_field_indices[name][fname] = idx

        self.templates_enabled = any(
            instr.op in ("template_new", "tmpl_concat", "tmpl_payload_val")
            for func in module.funcs
            for block in func.blocks
            for instr in block.instructions
        )

        self.thread_spawns = []
        self.threads_used = False
        for func in module.funcs:
            for block in func.blocks:
                for instr in block.instructions:
                    if instr.op == "thread_spawn":
                        self.threads_used = True
                        self.thread_spawns.append(
                            {
                                "seq": str(instr.args[0]),
                                "name": str(instr.args[1]),
                                "body": str(instr.args[2]),
                                "vals": [
                                    self.to_llvm_type(
                                        v.type
                                    )
                                    for v in instr.args[3:]
                                ],
                            }
                        )

        for spawn in self.thread_spawns:
            if spawn["vals"]:
                closure_name = f"%__thread_closure_{spawn['seq']}"
                self._closure_types[closure_name] = spawn["vals"]

        self.out.append('; ModuleID = "main"')
        self.out.append('source_filename = "main"')
        self.out.append("")

        for name, fields in module.types.items():
            llvm_fields = ", ".join(self.to_llvm_type(ft) for ft in fields.values())
            self.out.append(f"%struct.{name} = type {{ {llvm_fields} }}")
        if module.types:
            self.out.append("")

        self._collect_union_types()

        for ustr, uname in self.union_types.items():
            member_types = ", ".join(
                self.to_llvm_type(m) for m in union_members(ustr)
            )
            self.out.append(f"%{uname} = type {{ i8, {member_types} }}")
        if self.union_types:
            self.out.append("")

        # Emit module-level variable globals
        for name, var_type, init_val in getattr(module, 'module_vars', []):
            # For Bool, store as i8 (atomic requires byte-sized)
            if var_type == "Bool":
                llvm_type = "i8"
                align = "1"
                if init_val is not None:
                    const = "1" if init_val else "0"
                else:
                    const = "0"
            else:
                llvm_type = self.to_llvm_type(var_type)
                align = "32" if llvm_type == "i256" else "4"
                if init_val is not None:
                    const = self._const_literal(init_val, var_type)
                else:
                    const = "zeroinitializer"
            self.out.append(f"@{name} = global {llvm_type} {const}, align {align}")
            self.module_globals.add(name)
        if getattr(module, 'module_vars', []):
            self.out.append("")

        if self.threads_used:
            for spawn in self.thread_spawns:
                if spawn["vals"]:
                    closure_name = f"%__thread_closure_{spawn['seq']}"
                    closure_def = f"{closure_name} = type {{ {', '.join(spawn['vals']) } }}"
                    self.out.append(closure_def)
            self.out.append(
                "@__threadon_thread_handles = internal global [1024 x i64] zeroinitializer"
            )
            self.out.append(
                "@__threadon_thread_count = internal global i64 0"
            )
            self.out.append("")

        for func in module.funcs:
            self.emit_function(func)

        if self.threads_used:
            self.used_gc = True
            self._emit_threading_runtime()

        self._emit_native_declares()

        emitted_list = set()
        emitted_simd = set()
        emitted_dict = set()
        emitted_struct = set()
        emitted_union = set()
        while True:
            p_list = set(self.used_list_print) - emitted_list
            p_simd = set(self.used_simd_print) - emitted_simd
            p_dict = set(self.used_dict_print) - emitted_dict
            p_struct = set(self.used_struct_print) - emitted_struct
            p_union = set(self.used_union_print) - emitted_union
            if not p_list and not p_simd and not p_dict and not p_struct and not p_union:
                break
            for elem_t in p_list:
                self._emit_list_str_helper(elem_t)
                emitted_list.add(elem_t)
            for simd_t in p_simd:
                self._emit_simd_str_helper(simd_t)
                emitted_simd.add(simd_t)
            for kv_t in p_dict:
                self._emit_dict_str_helper(kv_t)
                emitted_dict.add(kv_t)
            for stype in p_struct:
                self._emit_struct_str_helper(stype)
                emitted_struct.add(stype)
            for utype in p_union:
                self._emit_union_str_helper(utype)
                emitted_union.add(utype)

        self._emit_bigint_helpers()

        if self.templates_enabled:
            self._emit_template_runtime()

        self.out.append("")
        if "input_helper" in self.used_c_runtime:
            self._emit_input_helper()
        
        self.used_c_runtime.add("fprintf")
        self.used_c_runtime.add("exit")
        self.used_c_runtime.add("fflush")
        self.used_c_runtime.add("fgets")
        self.used_c_runtime.add("strcspn")


        err_fmt = (
            "\x1b[1;31m[RUNTIME ERROR]\x1b[0m\n"
            "\x1b[33m│\x1b[0m \x1b[1m%s\x1b[0m\n"
            "\x1b[33m├─>\x1b[0m \x1b[90mLocation:\x1b[0m \x1b[36m%s\x1b[0m\n"
            "\x1b[33m└─>\x1b[0m \x1b[90mProcess terminated with exit code 1\x1b[0m\n"
        )
        fmt_g = self._string_global(err_fmt)
        fmt_sz = len(err_fmt.encode("utf-8")) + 1

        self.out.append("")
        self.out.append("define void @__threadon_debug_error(i8* %msg, i8* %ctx) {")
        self.out.append("  %se = load i8*, i8** @stderr")
        self.out.append(f"  %fmt = getelementptr inbounds [{fmt_sz} x i8], [{fmt_sz} x i8]* {fmt_g}, i64 0, i64 0")
        self.out.append("  call i32 (i8*, i8*, ...) @fprintf(i8* %se, i8* %fmt, i8* %msg, i8* %ctx)")
        self.out.append("  call void @exit(i32 1)")
        self.out.append("  unreachable")
        self.out.append("}")

        self._emit_stack_overflow_protection()

        if self.used_intrinsics:
            self.out.append("")
            for intrin in sorted(self.used_intrinsics):
                if intrin.startswith("llvm.pow.f"):
                    suffix = intrin.rsplit(".", 1)[1]
                    t = {"f16": "half", "f32": "float", "f64": "double"}[suffix]
                    self.out.append(f"declare {t} @{intrin}({t}, {t}) #0")
                elif intrin == "llvm.pow.i32":
                    self.out.append("declare i32 @llvm.pow.i32(i32, i32) #0")
                elif intrin.startswith(("llvm.floor.f", "llvm.ceil.f")):
                    suffix = intrin.rsplit(".", 1)[1]
                    t = {"f16": "half", "f32": "float", "f64": "double"}[suffix]
                    self.out.append(f"declare {t} @{intrin}({t}) #0")
                elif intrin.startswith("llvm.memcpy."):
                    self.out.append(f"declare void @{intrin}(i8*, i8*, i64, i1) #0")
                elif intrin.startswith("llvm.experimental.vector.reduce.fadd.v"):
                    # Vector reduction intrinsic: returns vector with sum in first element
                    # Format: llvm.experimental.vector.reduce.fadd.v{N}{float_suffix}
                    # Example: llvm.experimental.vector.reduce.fadd.v8f32
                    parts = intrin.split("fadd.v")
                    lanes = int(parts[1][0])
                    suffix = parts[1][1:]
                    t = {"f16": "half", "f32": "float", "f64": "double"}[suffix]
                    vec_type = f"<{lanes} x {t}>"
                    self.out.append(f"declare {vec_type} @{intrin}({vec_type}) #0")
            self.out.append("")
            self.out.append('attributes #0 = { nounwind readnone speculatable willreturn }')

        if self.string_globals:
            self.out.append("")
            for content, gname in self.string_globals.items():
                raw = content.encode("utf-8", "replace")
                escaped = "".join(f"\\{b:02x}" for b in raw) + "\\00"
                size = len(raw) + 1
                padded = ((size + 7) // 8) * 8
                escaped += "\\00" * (padded - size)
                self.out.append(f'{gname} = private unnamed_addr constant [{padded} x i8] c"{escaped}" align 8')

        if self.used_c_runtime:
            self.out.append("")
            if "printf" in self.used_c_runtime:
                self.out.append("declare i32 @printf(i8*, ...)")
            if "fprintf" in self.used_c_runtime:
                self.out.append("declare i32 @fprintf(i8*, i8*, ...)")
            if "fflush" in self.used_c_runtime:
                self.out.append("declare i32 @fflush(i8*)")
                self.out.append("@stdout = external global i8*")
            if "fgets" in self.used_c_runtime:
                self.out.append("declare i8* @fgets(i8*, i32, i8*)")
                self.out.append("@stdin = external global i8*")
            if "strcspn" in self.used_c_runtime:
                self.out.append("declare i64 @strcspn(i8*, i8*)")
            if "strtol" in self.used_c_runtime:
                self.out.append("declare i64 @strtol(i8*, i8**, i32)")
            if "strtoull" in self.used_c_runtime:
                self.out.append("declare i64 @strtoull(i8*, i8**, i32)")
            if "__threadon_py_method_call" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_py_method_call(i8*, i8*, i64, i8*, i8*, i8*, i8*)")
            if "python_eval_python_with_vars" in self.used_c_runtime:
                self.out.append("declare i8* @python_eval_python_with_vars(i8*, i8*)")
            if "python_eval_python_with_handles" in self.used_c_runtime:
                self.out.append("declare i8* @python_eval_python_with_handles(i8*, i64, ...)")
            if "python_eval_python_string" in self.used_c_runtime:
                self.out.append("declare i8* @python_eval_python_string(i8*)")
            if "python_eval_python_string_with_handles" in self.used_c_runtime:
                self.out.append("declare i8* @python_eval_python_string_with_handles(i8*, i64, ...)")
            if "__threadon_box_int" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_int(i64)")
            if "__threadon_box_float" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_float(double)")
            if "__threadon_box_bool" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_bool(i32)")
            if "__threadon_box_string" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_string(i8*)")
            if "__threadon_box_empty_list" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_empty_list()")
            if "__threadon_box_empty_dict" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_empty_dict()")
            if "__threadon_box_list_from_handles" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_list_from_handles(i8*, i64, ...)")
            if "__threadon_box_dict_from_handles" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_dict_from_handles(i8*, i8*, i64, ...)")
            if "__threadon_box_list_from_struct" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_list_from_struct(i64, i8*)")
            if "__threadon_box_dict_from_struct" in self.used_c_runtime:
                self.out.append("declare i8* @__threadon_box_dict_from_struct(i64, i8*, i8*)")
            if "strtod" in self.used_c_runtime:
                self.out.append("declare double @strtod(i8*, i8**)")
            if "errno" in self.used_c_runtime:
                self.out.append("declare i32* @__errno_location()")
            if "strcasecmp" in self.used_c_runtime:
                self.out.append("declare i32 @strcasecmp(i8*, i8*)")
            if "strcmp" in self.used_c_runtime:
                self.out.append("declare i32 @strcmp(i8*, i8*)")
            if "exit" in self.used_c_runtime:
                self.out.append("declare void @exit(i32)")
            if "fprintf" in self.used_c_runtime:
                self.out.append("@stderr = external global i8*")
            if "snprintf" in self.used_c_runtime:
                self.out.append("declare i32 @snprintf(i8*, i64, i8*, ...)")
            if "strlen" in self.used_c_runtime:
                self.out.append("declare i64 @strlen(i8*)")
            if self.threads_used:
                # pthread_self etc. are declared by gc_runtime.ll; thread spawn
                # and join are emitted here, so declare them explicitly.
                self.out.append("declare i32 @pthread_create(i64*, i8*, i8* (i8*)*, i8*)")
                self.out.append("declare i32 @pthread_join(i64, i8**)")
            self.out.append("")

        self._wrap_main_with_thread_join()

        if self.used_gc:
            self._emit_gc_runtime()

        return "\n".join(self.out)

    def _emit_gc_runtime(self):
        """Append the precompiled manual collector to this module.

        gc_runtime.ll is produced from gc_runtime.c by build_gc_runtime.sh.
        That script removes the ModuleID/source_filename/target lines and
        renames clang's private string constants so they cannot collide with
        generated ones. Keeping the runtime in IR means both `lli` and native
        executables get identical GC behaviour.
        """
        runtime_path = os.path.join(os.path.dirname(__file__), "gc_runtime.ll")
        with open(runtime_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

        # The runtime declares libc symbols itself (printf for GC stats,
        # malloc/free/pthread_* for the allocator and collector). Remove any
        # backend declarations for the same symbols: LLVM rejects a second
        # declaration even if only the pointer types differ.
        runtime_decls = set()
        for line in lines:
            if line.startswith("declare "):
                match = re.search(r"@([^\s(]+)", line)
                if match:
                    runtime_decls.add(match.group(0))
        filtered = []
        for line in self.out:
            if line.startswith("declare "):
                match = re.search(r"@([^\s(]+)", line)
                if match and match.group(0) in runtime_decls:
                    continue
            filtered.append(line)
        self.out = filtered

        self.out.append("")
        self.out.append("; ---- manual garbage collector runtime ----")
        self.out.extend(lines)

    def _register_union(self, t):
        if t not in self.union_types:
            self.union_types[t] = f"union{self._union_seq}"
            self._union_seq += 1
        return f"%{self.union_types[t]}"

    def _register_nested_unions(self, t):
        """Register unions nested inside container/pointer type strings."""
        if not isinstance(t, str):
            return
        if is_union_type(t):
            self._register_union(t)
            return
        if t.endswith("*"):
            self._register_nested_unions(t[:-1])
            return
        if is_simd_type(t):
            elem, _ = simd_elem_and_size(t)
            self._register_nested_unions(elem)
            return
        if t.startswith("List[") and t.endswith("]"):
            self._register_nested_unions(t[5:-1])
            return
        if t.startswith("Dict[") and t.endswith("]"):
            inner = t[5:-1]
            depth = 0
            for i, ch in enumerate(inner):
                if ch == '[':
                    depth += 1
                elif ch == ']':
                    depth -= 1
                elif ch == ',' and depth == 0:
                    self._register_nested_unions(inner[:i].strip())
                    self._register_nested_unions(inner[i + 1:].strip())
                    return
            self._register_nested_unions(inner.strip())

    def _collect_union_types(self):
        for _, var_type, _ in getattr(self.module, 'module_vars', []):
            self._register_nested_unions(var_type)
        for func in self.module.funcs:
            self._register_nested_unions(func.return_type)
            for param_type in getattr(func, 'param_types', []):
                self._register_nested_unions(param_type)
            for block in func.blocks:
                for instr in block.instructions:
                    if instr.result is not None:
                        self._register_nested_unions(instr.result.type)
                    for a in instr.args:
                        if isinstance(a, SSAValue):
                            self._register_nested_unions(a.type)
                        else:
                            self._register_nested_unions(a)

    def to_llvm_type(self, t):
        if t is None:
            return "void"
        if is_union_type(t):
            return self._register_union(t)
        if t == "TemplatePayload":
            return "i8**"
        if isinstance(t, str) and t.endswith("*"):
            base = self.to_llvm_type(t[:-1])
            return f"{base}*"
        if t == "int" or t == "Unknown" or t in THREADON_INT_BITS:
            return f"i{THREADON_INT_BITS.get(t, 32)}"
        if t == "float" or t in ("Float16", "Float32", "Float64"):
            return {"Float16": "half", "Float32": "float", "Float64": "double"}.get(t, "float")
        if t == "bool" or t in ("Bool", "Boolean"):
            return "i1"
        if t in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            return "i8*"
        if t == "NoneType":
            return "i8"
        # Array types: i8* [N] -> [N x i8*]
        if isinstance(t, str) and t.endswith("]") and " [" in t:
            parts = t.split(" [")
            base = parts[0].strip()
            size = parts[1].rstrip("]").strip()
            base_llvm = self.to_llvm_type(base)
            return f"[{size} x {base_llvm}]"
        if is_simd_type(t):
            # LLVM does not permit vectors of vectors: nested SIMD types are
            # lowered to a single flat vector of the innermost scalar type.
            leaf = simd_leaf_type(t)
            return f"<{simd_flat_lanes(t)} x {self.to_llvm_type(leaf)}>"
        if is_simdmatrix_type(t):
            # SIMDMatrix is a fixed-size List[SIMD[Elem, Width]]
            # LLVM type: { i64 len, i64 cap, <Width x Elem>* data }
            elem, width, rows = simdmatrix_elem_width_rows(t)
            if elem is None or width is None or rows is None:
                return "i32"
            elem_llvm = self.to_llvm_type(elem)
            row_vec_type = f"<{width} x {elem_llvm}>"
            return f"{{ i64, i64, {row_vec_type}* }}"
        if isinstance(t, str) and t.startswith("List[") and t.endswith("]"):
            elem = self.to_llvm_type(t[5:-1])
            return f"{{ i64, i64, {elem}* }}"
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
                key_t = inner[:comma_idx].strip()
                val_t = inner[comma_idx + 1:].strip()
            else:
                key_t = "i8"
                val_t = "i8"
            key_llvm = self.to_llvm_type(key_t)
            val_llvm = self.to_llvm_type(val_t)
            return f"{{ i64, {key_llvm}*, {val_llvm}* }}"
        if t in self.module.types:
            return f"%struct.{t}"
        for name in self.module.types:
            if name in str(t):
                return f"%struct.{name}"
        return "i32"

    def is_float_type(self, t):
        return self.to_llvm_type(t) in FLOAT_LLVM_TYPES

    def _is_unsigned(self, t):
        return isinstance(t, str) and t.startswith("UInt")

    def _function_uses_simd(self, func):
        """Check if a function uses SIMD types in params or return type."""
        if is_simd_type(func.return_type) or is_simdmatrix_type(func.return_type):
            return True
        for _, ptype, _ in func.params:
            if is_simd_type(ptype) or is_simdmatrix_type(ptype):
                return True
        # Also check instructions for SIMD operations
        for block in func.blocks:
            for instr in block.instructions:
                if instr.op in ("simd_init", "simd_get", "simd_set", "simd_sum", "simd_broadcast"):
                    return True
                if instr.result and (is_simd_type(instr.result.type) or is_simdmatrix_type(instr.result.type)):
                    return True
                for arg in instr.args:
                    if isinstance(arg, SSAValue) and (is_simd_type(arg.type) or is_simdmatrix_type(arg.type)):
                        return True
        return False

    def emit_function(self, func):
        entry = func.blocks[0] if func.blocks else None

        self.block_end_label

        param_names = []
        param_types = []
        if entry:
            for instr in entry.instructions:
                if instr.op == "param":
                    param_names.append(instr.result.name)
                    param_types.append(self.to_llvm_type(instr.result.type))

        params_str = ", ".join(f"{t} {n}" for t, n in zip(param_types, param_names))
        ret_type = "void" if func.return_type == "NoneType" else self.to_llvm_type(func.return_type)

        self.out.append(f"define {ret_type} @{func.name}({params_str}) {{")

        self.current_func = func
        self.current_func_name = func.name
        self.current_func_entry_label = func.blocks[0].label if func.blocks else None
        self._result_producers = {
            id(instr.result): instr
            for block in func.blocks
            for instr in block.instructions
            if getattr(instr, "result", None) is not None
        }
        try:
            self._release_plan = self._compute_release_plan(func)
        except ThreadonError:
            raise
        except Exception as exc:
            # A broken ownership plan used to silently become "no releases",
            # hiding leaks and compiler bugs behind valid-looking IR.
            self._error(
                f"internal error while computing the release plan for "
                f"'{func.name}': {exc}"
            )

        for block in func.blocks:
            self.emit_block(block, dry=True)
        for block in func.blocks:
            self.emit_block(block)

        self.out.append("}")
        self.out.append("")
        
    def _emit_threading_runtime(self):
        msg = "Error: too many threads (limit 1024)\n"
        msg_global = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1
        ctx_global = self._string_global("Thread.spawn")
        self.out.append("define internal void @__threadon_thread_register(i64 %tid) {")
        self.out.append("  %old = atomicrmw add i64* @__threadon_thread_count, i64 1 seq_cst")
        self.out.append("  %full = icmp uge i64 %old, 1024")
        self.out.append("  br i1 %full, label %too_many_threads, label %register_ok")
        self.out.append("too_many_threads:")
        self.out.append(
            f"  %err = getelementptr inbounds [{msg_size} x i8], "
            f"[{msg_size} x i8]* {msg_global}, i64 0, i64 0"
        )
        self.out.append(f"  call void @__threadon_debug_error(i8* %err, i8* {ctx_global})")
        self.out.append("  unreachable")
        self.out.append("register_ok:")
        self.out.append("  %idx = getelementptr inbounds [1024 x i64], [1024 x i64]* @__threadon_thread_handles, i64 0, i64 %old")
        self.out.append("  store i64 %tid, i64* %idx")
        self.out.append("  ret void")
        self.out.append("}")

        self.out.append("define internal void @__threadon_thread_join_all() {")
        self.out.append("tj_entry:")
        self.out.append("  %nh = load i64, i64* @__threadon_thread_count")
        self.out.append("  br label %jt_loop")
        self.out.append("jt_loop:")
        self.out.append("  %jt_i = phi i64 [ 0, %tj_entry ], [ %jt_next, %jt_body ]")
        self.out.append("  %jt_done = icmp ult i64 %jt_i, %nh")
        self.out.append("  br i1 %jt_done, label %jt_body, label %jt_end")
        self.out.append("jt_body:")
        self.out.append("  %jt_ptr = getelementptr inbounds [1024 x i64], [1024 x i64]* @__threadon_thread_handles, i64 0, i64 %jt_i")
        self.out.append("  %jt_h = load i64, i64* %jt_ptr")
        self.out.append("  call i32 @pthread_join(i64 %jt_h, i8* null)")
        self.out.append("  %jt_next = add i64 %jt_i, 1")
        self.out.append("  br label %jt_loop")
        self.out.append("jt_end:")
        self.out.append("  ret void")
        self.out.append("}")
        self.out.append("")

        for spawn in self.thread_spawns:
            self._emit_thread_trampoline(spawn["seq"], spawn["name"], spawn["body"], spawn["vals"])
        self.out.append("")

    def _emit_thread_trampoline(self, seq, name, body, capt_types):
        if capt_types:
            closure = f"%__thread_closure_{seq}"
        else:
            closure = None
        self.out.append(f"define internal i8* @__thread_tramp_{seq}(i8* %_cr) {{")
        if self.used_gc:
            self.out.append("  %_gcsp = alloca i8")
            self.out.append("  call void @__threadon_gc_thread_enter(i8* %_gcsp)")
        if capt_types:
            self.out.append(f"  %_cl = bitcast i8* %_cr to {closure}*")
        arg_bits = []
        for i, t in enumerate(capt_types):
            self.out.append(f"  %_cp{i} = getelementptr inbounds {closure}, {closure}* %_cl, i64 0, i32 {i}")
            self.out.append(f"  %_cv{i} = load {t}, {t}* %_cp{i}")
            arg_bits.append(f"{t} %_cv{i}")
        arg_str = ", ".join(arg_bits)
        if arg_str:
            arg_str = " " + arg_str
        self.out.append(f"  call void @{body}({arg_str})")
        if self.used_gc:
            self.out.append("  call void @__threadon_gc_thread_exit()")
        self.out.append("  ret i8* null")
        self.out.append("}")
        self.out.append("")

    def _wrap_main_with_thread_join(self):
        joined = "\n".join(self.out)
        replaced = re.sub(
            r"(define\s+i32\s+@main\([^)]*\)\s*\{)",
            r"define i32 @__threadon_real_main(){",
            joined,
            count=1,
        )
        self.out = []
        self.out.extend(replaced.split("\n"))
        if replaced == joined:
            return
        self.out.append("")
        self.out.append("define i32 @main() {")
        if self.used_gc:
            self.out.append("  %_gcsp = alloca i8")
            self.out.append("  call void @__threadon_gc_thread_enter(i8* %_gcsp)")
            for name, var_type, _ in getattr(self.module, 'module_vars', []):
                llvm_type = "i8" if var_type == "Bool" else self.to_llvm_type(var_type)
                size = self._llvm_sizeof(llvm_type)
                self.out.append(
                    f"  call void @__threadon_gc_add_root(i8* bitcast ({llvm_type}* @{name} to i8*), i64 {size})"
                )
        if getattr(self, 'has_module_var_init', False):
            self.out.append("  call void @__threadon_module_vars_init()")
        if getattr(self, 'has_module_threads', False):
            self.out.append("  call void @__threadon_module_threads()")
        self.out.append("  %_r = call i32 @__threadon_real_main()")
        if self.threads_used:
            self.out.append("  call void @__threadon_thread_join_all()")
        if self.used_gc:
            self.out.append("  call void @__threadon_gc_shutdown()")
        self.out.append("  ret i32 %_r")
        self.out.append("}")
        self.out.append("")

    def _emit_native_declares(self):
        if not self.native_symbols:
            return
        self.out.append("; native module exports")
        for _, (symbol, ret, args) in sorted(self.native_symbols.items()):
            dict_ret = ret.startswith("Dict[")
            ret_t = "void" if (ret == "NoneType" or dict_ret) else self.to_llvm_type(ret)
            arg_parts = []
            for a in args:
                llvm_t = self.to_llvm_type(a)
                if a.startswith("Dict["):
                    arg_parts.append(f"{llvm_t}*")
                else:
                    arg_parts.append(llvm_t)
            if dict_ret:
                ret_llvm = self.to_llvm_type(ret)
                arg_parts.append(f"{ret_llvm}*")
            arg_ts = ", ".join(arg_parts)
            self.out.append(f"declare {ret_t} @{symbol}({arg_ts})")
        self.out.append("")
        
    def _current_label(self):
        """Return the label of the block we are currently appending instructions to.

        ``emit_block`` sets ``_current_block_label`` at the top, but
        dict/list codegen helpers may emit inline block labels (e.g.
        ``loop:``, ``body:``, ...) that effectively start new blocks.
        We track the *last* such label so that phi nodes inserted later
        reference the correct predecessor.
        """
        return getattr(self, '_current_block_label', 'entry')

    def _advance_label(self, label):
        """Update the tracked current label (called when a new inline
        label is emitted by a codegen helper)."""
        self._current_block_label = label

    def _emit_release_lines(self, val, idx):
        if not isinstance(val, SSAValue):
            return []
        llvm_t = self.to_llvm_type(val.type)
        vop = val.name
        tag = f"{vop.lstrip('%')}_rel{idx}"
        self.used_gc = True
        lines = []
        if val.type.startswith("List["):
            elem_llvm = self.to_llvm_type(val.type[5:-1])
            data = f"%{tag}_d"
            data8 = f"%{tag}_d8"
            lines.append(f"{data} = extractvalue {llvm_t} {vop}, 2")
            lines.append(f"{data8} = bitcast {elem_llvm}* {data} to i8*")
            lines.append(f"call void @__threadon_gc_release(i8* {data8})")
        elif val.type.startswith("Dict["):
            k_ty, v_ty = self._parse_dict_kv_types(val.type)
            k_llvm = self.to_llvm_type(k_ty)
            v_llvm = self.to_llvm_type(v_ty)
            kd = f"%{tag}_kd"
            vd = f"%{tag}_vd"
            lines.append(f"{kd} = extractvalue {llvm_t} {vop}, 1")
            lines.append(f"{vd} = extractvalue {llvm_t} {vop}, 2")
            lines.append(f"%{tag}_kd8 = bitcast {k_llvm}* {kd} to i8*")
            lines.append(f"%{tag}_vd8 = bitcast {v_llvm}* {vd} to i8*")
            lines.append(f"call void @__threadon_gc_release(i8* %{tag}_kd8)")
            lines.append(f"call void @__threadon_gc_release(i8* %{tag}_vd8)")
        return lines

    def _compute_release_plan(self, func):
        """Compute safe last-use releases for List/Dict SSA values.

        Conservative: releases only when we can prove the value does not escape
        and is not needed after its last use. This avoids stale refcounts that
        block in-place COW, while keeping value semantics correct.
        """
        func.build_cfg()
        try:
            dom = func.compute_dominators()
        except Exception:
            dom = {}

        # Loop blocks via natural-loop backedges.
        loop_blocks = set()
        for block in func.blocks:
            t = block.terminator
            if not t:
                continue
            targets = []
            if t.op == "br":
                targets = [t.args[0]]
            elif t.op == "cond_br":
                targets = [t.args[1], t.args[2]]
            for tgt in targets:
                if tgt in dom.get(block.label, set()):
                    stack = [block.label]
                    while stack:
                        b = stack.pop()
                        if b in loop_blocks:
                            continue
                        loop_blocks.add(b)
                        if b == tgt:
                            continue
                        bb = func.block_map.get(b)
                        if not bb:
                            continue
                        for pred in bb.predecessors:
                            if pred not in loop_blocks:
                                stack.append(pred)
                    loop_blocks.add(tgt)

        def is_managed(val):
            return isinstance(val, SSAValue) and (
                val.type.startswith("List[") or val.type.startswith("Dict[")
            )

        # Def block for SSA values.
        def_block = {}
        param_ids = set()
        for block in func.blocks:
            for instr in block.instructions:
                r = getattr(instr, "result", None)
                if is_managed(r):
                    def_block[id(r)] = block.label
                if instr.op == "param" and isinstance(r, SSAValue):
                    param_ids.add(id(r))

        escaping = set()
        phi_used = set()
        last_use = {}
        use_count = {}

        def record_use(val, key, escapes=False):
            if not is_managed(val):
                return
            k = id(val)
            use_count[k] = use_count.get(k, 0) + 1
            last_use[k] = key
            if escapes:
                escaping.add(k)

        for block in func.blocks:
            for ii, instr in enumerate(block.instructions):
                if isinstance(instr, IRPhi):
                    for _, val in instr.incoming:
                        if is_managed(val):
                            phi_used.add(id(val))
                            record_use(val, (block.label, "term"), escapes=True)
                    continue

                op = instr.op
                args = instr.args
                esc_positions = set()
                if op in ("struct_init", "list_init", "tuple_new", "dict_init"):
                    esc_positions = set(range(len(args)))
                elif op == "store_field":
                    esc_positions = {2}
                elif op == "list_set":
                    esc_positions = {2}
                elif op == "list_append":
                    esc_positions = {1}
                elif op == "list_insert":
                    esc_positions = {2}
                elif op == "dict_set":
                    esc_positions = {1, 2}
                elif op == "global_store":
                    esc_positions = {1}
                elif op == "thread_spawn":
                    esc_positions = set(range(3, len(args)))

                for ai, arg in enumerate(args):
                    record_use(arg, (block.label, ii), escapes=(ai in esc_positions))

            t = block.terminator
            if t:
                op = t.op
                if op == "ret":
                    for a in t.args:
                        record_use(a, (block.label, "term"), escapes=True)
                elif op == "cond_br":
                    if t.args:
                        record_use(t.args[0], (block.label, "term"), escapes=False)
                elif op == "br":
                    pass
                else:
                    for a in t.args:
                        record_use(a, (block.label, "term"), escapes=False)

        plan = {}
        for block in func.blocks:
            in_loop = block.label in loop_blocks
            for ii, instr in enumerate(block.instructions):
                if isinstance(instr, IRPhi) or instr.op == "param":
                    continue
                op = instr.op
                if op in ("struct_init", "store_field", "list_set", "list_append",
                          "list_insert", "dict_set", "global_store", "thread_spawn",
                          "list_init", "dict_init", "tuple_new"):
                    continue
                for arg in instr.args:
                    if not is_managed(arg):
                        continue
                    k = id(arg)
                    if k in param_ids or k in phi_used or k in escaping:
                        continue
                    if last_use.get(k) != (block.label, ii):
                        continue
                    # In loops, only release if defined in same block (fresh per iteration).
                    if in_loop and def_block.get(k) != block.label:
                        continue
                    plan.setdefault((block.label, ii), []).append(arg)

        for key, vals in plan.items():
            seen = set()
            uniq = []
            for v in vals:
                vid = id(v)
                if vid not in seen:
                    seen.add(vid)
                    uniq.append(v)
            plan[key] = uniq
        return plan

    def emit_block(self, block, dry=False):
        if dry:
            old_out = self.out
            self.out = _NullOut()
        self.out.append(f"{block.label}:")
        last_label = block.label
        self._current_block_label = block.label

        if (block.label == getattr(self, 'current_func_entry_label', None) and
                getattr(self, 'current_func_name', None) not in
                ("__threadon_check_depth", "__threadon_decrement_depth")):
            self.out.append("  call void @__threadon_check_depth()")

        for ii, instr in enumerate(block.instructions):
            if instr.op == "param":
                continue
            lines = self.emit_instr(instr)
            if isinstance(lines, str):
                lines = [lines]
            for line in lines:
                self.out.append(f"  {line}")
                stripped = line.strip()
                if (
                    stripped.endswith(":")
                    and len(stripped) > 1
                    and re.match(r"^[A-Za-z_.][A-Za-z0-9_.]*:$", stripped)
                ):
                    last_label = stripped[:-1]
                    self._current_block_label = last_label
            if not dry:
                for val in self._release_plan.get((block.label, ii), []):
                    for rline in self._emit_release_lines(val, ii):
                        self.out.append(f"  {rline}")

        self.block_end_label[block.label] = last_label

        if block.terminator:
            if (block.terminator.op in ("ret", "ret_void") and
                    getattr(self, 'current_func_name', None) not in
                    ("__threadon_check_depth", "__threadon_decrement_depth")):
                self.out.append("  call void @__threadon_decrement_depth()")

            line = self.emit_terminator(block.terminator)
            self.out.append(f"  {line}")
        else:
            self.out.append("  unreachable")
        if dry:
            self.out = old_out
    def _emit_stack_overflow_protection(self):


        self.out.append("")
        self.out.append("@__threadon_call_depth = global i32 0")

        msg = "Error: stack overflow detected"
        msg_gname = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1

        ctx = f"Runtime stack depth exceeded (max {self.max_stack_depth})"
        ctx_gname = self._string_global(ctx)
        ctx_size = len(ctx.encode("utf-8")) + 1

        self.out.append("")
        self.out.append("define void @__threadon_check_depth() {")
        self.out.append("entry:")
        self.out.append("  %depth = load i32, i32* @__threadon_call_depth")
        self.out.append("  %new   = add i32 %depth, 1")
        self.out.append("  store i32 %new, i32* @__threadon_call_depth")
        self.out.append(f"  %cmp   = icmp sgt i32 %new, {self.max_stack_depth}")
        self.out.append("  br i1 %cmp, label %overflow, label %ok")
        self.out.append("overflow:")
        self.out.append(f"  %msg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_gname}, i64 0, i64 0")
        self.out.append(f"  %ctx = getelementptr inbounds [{ctx_size} x i8], [{ctx_size} x i8]* {ctx_gname}, i64 0, i64 0")
        self.out.append("  call void @__threadon_debug_error(i8* %msg, i8* %ctx)")
        self.out.append("  unreachable")
        self.out.append("ok:")
        self.out.append("  ret void")
        self.out.append("}")

        self.out.append("")
        self.out.append("define void @__threadon_decrement_depth() {")
        self.out.append("entry:")
        self.out.append("  %depth = load i32, i32* @__threadon_call_depth")
        self.out.append("  %new   = sub i32 %depth, 1")
        self.out.append("  store i32 %new, i32* @__threadon_call_depth")
        self.out.append("  ret void")
        self.out.append("}")
    def _add_emit(self, lines, ret):
        if ret is None:
            return
        if isinstance(ret, str):
            lines.append(ret)
        else:
            lines.extend(ret)

    def _fresh_base(self, base):
        self._tmp_seq += 1
        return f"{base}{self._tmp_seq}"

    def _fresh_reg(self, base):
        return f"%{self._fresh_base(base)}"

    def _fresh_label(self, base):
        return f"{self._fresh_base(base)}"

    def _last_block_label(self, lines, start):
        label = None
        for ln in lines[start:]:
            m = re.match(r"^(\S+):\s*$", ln)
            if m:
                label = f"%{m.group(1)}"
        return label

    def _box_union_value(self, val, target_type, source_type, target_llvm=None):
        """Box a concrete or narrower union SSA value into ``target_type``.

        Returns an SSA value string; caller must place any emitted lines before
        its own use of the value via ``_add_emit``/``extend``.
        """
        uty = self.to_llvm_type(target_type)
        if target_llvm is None:
            target_llvm = uty
        tmp = self._fresh_reg("ubx")
        if is_union_type(source_type):
            src_uty = self.to_llvm_type(source_type)
            src_members = union_members(source_type)
            dst_members = union_members(target_type)
            tag = self._fresh_reg("ubxtag")
            lines = [f"{tag} = extractvalue {src_uty} {val}, 0"]
            labels = []
            for _ in src_members:
                labels.append(self._fresh_label("ubx"))
            merge = self._fresh_label("ubxm")
            default = self._fresh_label("ubxd")
            lines.append(f"switch i8 {tag}, label %{default} [")
            for i, label in enumerate(labels):
                lines.append(f"  i8 {i}, label %{label}")
            lines.append("]")
            lines.append(f"{default}:")
            lines.append("  unreachable")
            incoming = []
            for i, member in enumerate(src_members):
                label = labels[i]
                lines.append("")
                lines.append(f"{label}:")
                mv = self._fresh_reg("ubxv")
                lines.append(
                    f"{mv} = extractvalue {src_uty} {val}, {i + 1}"
                )
                dst_idx = dst_members.index(member)
                mty = self.to_llvm_type(member)
                v0 = self._fresh_reg("ubxu")
                lines.append(
                    f"{v0} = insertvalue {uty} undef, i8 {dst_idx}, 0"
                )
                rv = self._fresh_reg("ubxr")
                lines.append(
                    f"{rv} = insertvalue {uty} {v0}, {mty} {mv}, {dst_idx + 1}"
                )
                lines.append(f"  br label %{merge}")
                incoming.append((label, rv))
            lines.append("")
            lines.append(f"{merge}:")
            incoming_str = ", ".join(
                f"[ {v}, %{label} ]" for label, v in incoming
            )
            lines.append(f"{tmp} = phi {uty} {incoming_str}")
            return tmp, lines
        tag = union_members(target_type).index(source_type)
        mty = self.to_llvm_type(source_type)
        v0 = self._fresh_reg("ubxu")
        lines = [
            f"{v0} = insertvalue {uty} undef, i8 {tag}, 0",
            f"{tmp} = insertvalue {uty} {v0}, {mty} {val}, {tag + 1}",
        ]
        return tmp, lines

    def _emit_union_eq_lines(self, out, base, utype, lhs, rhs):
        """Emit tag-dispatched equality comparison of two union SSA values.

        Only the active member is read: comparing an inactive ``String`` slot
        would call ``strcmp`` on uninitialized memory.
        """
        b = base.lstrip("%")
        uty = self.to_llvm_type(utype)
        members = union_members(utype)
        ltag = f"%{b}_ult"
        rtag = f"%{b}_urt"
        out.append(f"{ltag} = extractvalue {uty} {lhs}, 0")
        out.append(f"{rtag} = extractvalue {uty} {rhs}, 0")
        tageq = f"%{b}_ute"
        out.append(f"{tageq} = icmp eq i8 {ltag}, {rtag}")
        tagok = f"{b}_utok"
        ne = f"{b}_une"
        merge = f"{b}_umerge"
        out.append(f"br i1 {tageq}, label %{tagok}, label %{ne}")
        out.append(f"{ne}:")
        out.append(f"br label %{merge}")
        out.append(f"{tagok}:")
        out.append(f"switch i8 {ltag}, label %{ne} [")

        labels = []
        for i, _ in enumerate(members):
            lab = f"{b}_um{i}"
            labels.append(lab)
            out.append(f"  i8 {i}, label %{lab}")
        out.append("]")

        incoming = [("false", ne)]
        for i, member in enumerate(members):
            lab = labels[i]
            lv = f"%{b}_ul{i}"
            rv = f"%{b}_ur{i}"
            out.append(f"{lab}:")
            out.append(f"{lv} = extractvalue {uty} {lhs}, {i + 1}")
            out.append(f"{rv} = extractvalue {uty} {rhs}, {i + 1}")
            mllvm = self.to_llvm_type(member)
            eq = f"%{b}_ue{i}"
            if mllvm in ("half", "float", "double"):
                out.append(f"{eq} = fcmp oeq {mllvm} {lv}, {rv}")
            elif mllvm == "i8*" and member in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
                self.used_c_runtime.add("strcmp")
                sc = f"%{b}_us{i}"
                out.append(f"{sc} = call i32 @strcmp(i8* {lv}, i8* {rv})")
                out.append(f"{eq} = icmp eq i32 {sc}, 0")
            else:
                out.append(f"{eq} = icmp eq {mllvm} {lv}, {rv}")
            out.append(f"br label %{merge}")
            incoming.append((eq, lab))

        out.append(f"{merge}:")
        phi = ", ".join(f"[ {val}, %{lab} ]" for val, lab in incoming)
        final = f"%{b}_ueq"
        out.append(f"{final} = phi i1 {phi}")
        self._advance_label(merge)
        return final

    def _emit_union_const(self, res, rtype, val):
        members = union_members(rtype)
        sval = str(val)
        is_float_lit = isinstance(val, float) or (
            isinstance(val, str) and sval.lower() not in ("true", "false", "none")
            and ('.' in sval or 'e' in sval.lower() or 'inf' in sval.lower() or 'nan' in sval.lower())
        )
        if sval.lower() in ("true", "false"):
            member_type = "Bool" if "Bool" in members else members[0]
        elif is_float_lit:
            member_type = next((m for m in ("Float64", "Float32", "Float16") if m in members), members[0])
        else:
            member_type = next((m for m in ("Int64", "Int32", "Int16", "Int8", "Int1") if m in members), members[0])
        tag = members.index(member_type)
        uty = self.to_llvm_type(rtype)
        mty = self.to_llvm_type(member_type)
        tmp = f"{res}_uc"
        const_line = self._emit_const(tmp, mty, val)
        init_tmp = f"{res}_u"
        return "\n".join([
            const_line,
            f"{init_tmp} = insertvalue {uty} undef, i8 {tag}, 0",
            f"{res} = insertvalue {uty} {init_tmp}, {mty} {tmp}, {tag + 1}",
        ])

    def _emit_union_init(self, res, utype, member_type, value):
        uty = self.to_llvm_type(utype)
        members = union_members(utype)
        tag = members.index(member_type)
        val = self.operand(value)
        mty = self.to_llvm_type(member_type)
        tmp = f"{res}_u"
        return [
            f"{tmp} = insertvalue {uty} undef, i8 {tag}, 0",
            f"{res} = insertvalue {uty} {tmp}, {mty} {val}, {tag + 1}",
        ]

    def _emit_union_retag(self, res, res_type, operand):
        base = res.lstrip("%")
        src = self.operand(operand)
        src_type = operand.type
        src_uty = self.to_llvm_type(src_type)
        src_members = union_members(src_type)
        dst_uty = self.to_llvm_type(res_type)
        dst_members = union_members(res_type)
        merge = f"%{base}_merge"

        lines = [f"%{base}_tag = extractvalue {src_uty} {src}, 0"]
        lines.append("")
        lines.append(f"switch i8 %{base}_tag, label %{base}_default [")
        labels = []
        for _ in src_members:
            lab = self._fresh_label("rt")
            labels.append(lab)
            lines.append(f"  i8 {len(labels) - 1}, label %{lab}")
        lines.append("]")
        lines.append("")
        lines.append(f"{base}_default:")
        lines.append(f"  unreachable")

        incoming = []
        for i, m in enumerate(src_members):
            dst_idx = dst_members.index(m)
            mty = self.to_llvm_type(m)
            lines.append("")
            lines.append(f"{labels[i]}:")
            mv = self._fresh_reg("rtv")
            lines.append(f"  {mv} = extractvalue {src_uty} {src}, {i + 1}")
            tmp = self._fresh_reg("rtu")
            lines.append(f"  {tmp} = insertvalue {dst_uty} undef, i8 {dst_idx}, 0")
            resv = self._fresh_reg("rtr")
            lines.append(f"  {resv} = insertvalue {dst_uty} {tmp}, {mty} {mv}, {dst_idx + 1}")
            lines.append(f"  br label {merge}")
            incoming.append((labels[i], resv))

        lines.append("")
        lines.append(f"{base}_merge:")
        incoming_str = ", ".join(
            f"[ {v}, %{label} ]" for label, v in incoming
        )
        lines.append(f"{res} = phi {dst_uty} {incoming_str}")
        return lines

    def _emit_union_binary(self, res, res_type, op, left, right):
        base = res.lstrip("%")
        l = self.operand(left)
        r = self.operand(right)
        ltype = left.type
        rtype = right.type
        lms = union_members(ltype) if is_union_type(ltype) else [ltype]
        rms = union_members(rtype) if is_union_type(rtype) else [rtype]
        luty = self.to_llvm_type(ltype) if is_union_type(ltype) else None
        ruty = self.to_llvm_type(rtype) if is_union_type(rtype) else None
        is_cmp = op.startswith("cmp_")
        res_llvm = self.to_llvm_type(res_type)

        lines = []
        merge = f"%{base}_merge"

        if luty:
            lines.append(f"%{base}_ltag = extractvalue {luty} {l}, 0")
        if ruty:
            lines.append(f"%{base}_rtag = extractvalue {ruty} {r}, 0")

        if luty:
            lines.append("")
            lines.append(f"switch i8 %{base}_ltag, label %{base}_ldefault [")
            for i, _ in enumerate(lms):
                lines.append(f"  i8 {i}, label %{base}_L{i}")
            lines.append("]")
            lines.append("")
            lines.append(f"{base}_ldefault:")
            lines.append(f"  unreachable")

        incoming = []
        for i, lm in enumerate(lms):
            lv = l
            if luty:
                lv = f"%{base}_lv{i}"
                lines.append("")
                lines.append(f"{base}_L{i}:")
                lines.append(f"  {lv} = extractvalue {luty} {l}, {i + 1}")

            if ruty:
                lines.append("")
                lines.append(f"  switch i8 %{base}_rtag, label %{base}_R{i}_default [")
                for j, _ in enumerate(rms):
                    lines.append(f"    i8 {j}, label %{base}_R{i}_{j}")
                lines.append("  ]")
                lines.append("")
                lines.append(f"{base}_R{i}_default:")
                lines.append(f"  unreachable")

            for j, rm in enumerate(rms):
                c = common_numeric_type(lm, rm)
                rv = r
                leaf_label = None
                if ruty:
                    rv = f"%{base}_rv{i}_{j}"
                    leaf_label = f"%{base}_R{i}_{j}"
                    lines.append("")
                    lines.append(f"{base}_R{i}_{j}:")
                    lines.append(f"  {rv} = extractvalue {ruty} {r}, {j + 1}")
                else:
                    leaf_label = f"%{base}_L{i}"

                pair_start = len(lines)
                leaf_val = self._emit_union_pair(
                    lines, f"%{base}_p{i}_{j}", op, lv, lm, rv, rm, c,
                    res_type, is_cmp,
                )
                actual_label = (
                    self._last_block_label(lines, pair_start) or leaf_label
                )
                lines.append(f"  br label {merge}")
                incoming.append((actual_label, leaf_val))

        lines.append("")
        lines.append(f"{base}_merge:")
        incoming_str = ", ".join(
            f"[ {v}, {label} ]" for label, v in incoming
        )
        lines.append(f"{res} = phi {res_llvm} {incoming_str}")
        return lines

    def _emit_union_pair(self, lines, pair_res, op, lv, lm, rv, rm, c,
                         res_type, is_cmp):
        c_llvm = self.to_llvm_type(c)
        lv_c = lv
        if lm != c:
            tmp = f"{pair_res}_lc"
            self._add_emit(lines, self._emit_cast(tmp, c_llvm, SSAValue(lv, lm), c))
            lv_c = tmp
        rv_c = rv
        if rm != c:
            tmp = f"{pair_res}_rc"
            self._add_emit(lines, self._emit_cast(tmp, c_llvm, SSAValue(rv, rm), c))
            rv_c = tmp

        if is_cmp:
            self._add_emit(
                lines,
                self._emit_cmp(
                    pair_res, op, SSAValue(lv_c, c), SSAValue(rv_c, c)
                ),
            )
            return pair_res

        v = f"{pair_res}_a"
        self._add_emit(
            lines,
            self._emit_binary(v, op, SSAValue(lv_c, c), SSAValue(rv_c, c)),
        )

        if is_union_type(res_type):
            tag = union_members(res_type).index(c)
            uty = self.to_llvm_type(res_type)
            tmp = f"{pair_res}_u"
            lines.append(f"{tmp} = insertvalue {uty} undef, i8 {tag}, 0")
            lines.append(f"{pair_res} = insertvalue {uty} {tmp}, {c_llvm} {v}, {tag + 1}")
            return pair_res

        if res_type != c:
            conv = f"{pair_res}_c"
            self._add_emit(
                lines,
                self._emit_cast(conv, self.to_llvm_type(res_type), SSAValue(v, c), res_type),
            )
            return conv
        return v

    def _emit_union_unary(self, res, op, operand):
        base = res.lstrip("%")
        src = self.operand(operand)
        uty = self.to_llvm_type(operand.type)
        members = union_members(operand.type)
        merge = f"%{base}_merge"

        lines = [f"%{base}_tag = extractvalue {uty} {src}, 0"]
        lines.append("")
        lines.append(f"switch i8 %{base}_tag, label %{base}_default [")
        for i, _ in enumerate(members):
            lines.append(f"  i8 {i}, label %{base}_m{i}")
        lines.append("]")
        lines.append("")
        lines.append(f"{base}_default:")
        lines.append(f"  unreachable")

        incoming = []
        for i, m in enumerate(members):
            lines.append("")
            lines.append(f"{base}_m{i}:")
            mty = self.to_llvm_type(m)
            mv = f"%{base}_mv{i}"
            lines.append(f"  {mv} = extractvalue {uty} {src}, {i + 1}")
            tmpv = f"%{base}_v{i}"
            start = len(lines)
            self._add_emit(lines, self._emit_unary(tmpv, op, SSAValue(mv, m)))
            tmp = f"%{base}_u{i}"
            lines.append(f"  {tmp} = insertvalue {uty} undef, i8 {i}, 0")
            resv = f"%{base}_res{i}"
            lines.append(f"  {resv} = insertvalue {uty} {tmp}, {mty} {tmpv}, {i + 1}")
            actual_label = (
                self._last_block_label(lines, start) or f"%{base}_m{i}"
            )
            lines.append(f"  br label {merge}")
            incoming.append((actual_label, resv))

        lines.append("")
        lines.append(f"{base}_merge:")
        incoming_str = ", ".join(
            f"[ {v}, {label} ]" for label, v in incoming
        )
        lines.append(f"{res} = phi {uty} {incoming_str}")
        return lines

    def _emit_binary(self, res, op, left, right):
        l = self.operand(left)
        r = self.operand(right)
        ltype = self.to_llvm_type(left.type)
        if ltype.startswith("%struct") or ltype.startswith("{") or ltype.startswith("%union"):
            raise compile_error(
                f"operator '{op}' is not supported for "
                f"'{left.type}' and '{self._operand_type_name(right)}'"
            )
        if is_simd_type(left.type):
            if right.type != left.type:
                raise compile_error(
                    f"SIMD operands must have the same type, got "
                    f"'{left.type}' and '{right.type}'"
                )
            elem, _ = simd_elem_and_size(left.type)
            vec_type = self.to_llvm_type(left.type)
            elem_llvm = self.to_llvm_type(elem)
            elem_float = elem_llvm in FLOAT_LLVM_TYPES
            elem_unsigned = self._is_unsigned(simd_leaf_type(left.type))
            # Fuse ``acc + a * b`` into a single FMA when the target supports
            # it.  The now-dead ``fmul`` is removed by LLVM, so this reliably
            # replaces a multiply plus an add with one instruction on AVX2/
            # AVX-512 targets.
            if elem_float and elem_llvm in ("float", "double") and op == "add":
                producers = getattr(self, "_result_producers", {})
                for mul_side, addend in ((left, right), (right, left)):
                    producer = producers.get(id(mul_side))
                    if (
                        producer is not None
                        and producer.op == "mul"
                        and len(producer.args) == 2
                    ):
                        a, b = producer.args
                        suffix = self._float_suffix(elem_llvm)
                        a_op = self.operand(a)
                        b_op = self.operand(b)
                        c_op = self.operand(addend)
                        return [
                            f"{res} = call {vec_type} @llvm.fma.{suffix}"
                            f"({vec_type} {a_op}, {vec_type} {b_op}, "
                            f"{vec_type} {c_op})"
                        ]
            if elem_float and op in ("div", "floordiv", "mod"):
                # Float SIMD div/floordiv/mod: element-wise via scalar intrinsics
                # since vector intrinsics don't exist
                lines = []
                lanes = simd_flat_lanes(left.type)
                if op == "div":
                    # Vector fdiv is supported
                    return [f"{res} = fdiv {vec_type} {l}, {r}"]
                # For floordiv and mod, we need element-wise operations
                # Emit: extract each lane, do scalar op, re-insert
                current = "undef"
                for i in range(lanes):
                    lane_l = f"{res}_l{i}"
                    lane_r = f"{res}_r{i}"
                    lines.append(f"{lane_l} = extractelement {vec_type} {l}, i32 {i}")
                    lines.append(f"{lane_r} = extractelement {vec_type} {r}, i32 {i}")
                    if op == "floordiv":
                        intrin = f"llvm.floor.{self._float_suffix(elem_llvm)}"
                        self.used_intrinsics.add(intrin)
                        div = f"{res}_div{i}"
                        lines.append(f"{div} = fdiv {elem_llvm} {lane_l}, {lane_r}")
                        fl = f"{res}_fl{i}"
                        lines.append(f"{fl} = call {elem_llvm} @{intrin}({elem_llvm} {div})")
                        dst = res if i == lanes - 1 else f"{res}_p{i}"
                        lines.append(f"{dst} = insertelement {vec_type} {current}, {elem_llvm} {fl}, i32 {i}")
                        current = dst
                    elif op == "mod":
                        mod = f"{res}_mod{i}"
                        lines.append(f"{mod} = frem {elem_llvm} {lane_l}, {lane_r}")
                        dst = res if i == lanes - 1 else f"{res}_p{i}"
                        lines.append(f"{dst} = insertelement {vec_type} {current}, {elem_llvm} {mod}, i32 {i}")
                        current = dst
                return lines
            simd_op = {
                "add": "fadd" if elem_float else "add",
                "sub": "fsub" if elem_float else "sub",
                "mul": "fmul" if elem_float else "mul",
                "div": "fdiv" if elem_float else ("udiv" if elem_unsigned else "sdiv"),
                "floordiv": "udiv" if elem_unsigned else "sdiv",
                "mod": "frem" if elem_float else ("urem" if elem_unsigned else "srem"),
                "and": "and",
                "or": "or",
            }.get(op)
            if simd_op is None:
                raise compile_error(
                    f"operator '{op}' is not supported for SIMD type '{left.type}'"
                )
            return [f"{res} = {simd_op} {vec_type} {l}, {r}"]
        is_float = ltype in FLOAT_LLVM_TYPES
        unsigned = self._is_unsigned(left.type)

        if self.debug_mode and op in ("add", "sub", "mul") and not is_float:
            width = int(ltype[1:])
            max_val = (1 << width) - 1 if unsigned else (1 << (width - 1)) - 1
            min_val = 0 if unsigned else -(1 << (width - 1))
            
            bad_label = f"{res.lstrip('%')}_overflow"
            ok_label = f"{res.lstrip('%')}_ok"
            
            op_name = {"add": "addition", "sub": "subtraction", "mul": "multiplication"}[op]
            msg = f"Error: Integer overflow in {op_name}\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            
            ctx = f"Type: {left.type}, Operation: {left.name} {op} {right.name}"
            ctx_global = self._string_global(ctx)

            if ltype == "i256":
                return self._emit_i256_checked_binop(
                    res, op, l, r, unsigned, msg_global, msg_size, ctx_global
                )

            lines = []
            
            if op == "add":
                if unsigned:
                    tmp = f"{res}_tmp"
                    lines.append(f"{tmp} = add {ltype} {l}, {r}")
                    ovf = f"{res}_ovf"
                    lines.append(f"{ovf} = icmp ult {ltype} {tmp}, {l}")
                    lines.append(f"br i1 {ovf}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
                    lines.append(f"{res} = add {ltype} {l}, {r}")
                else:
                    intrin = f"llvm.sadd.with.overflow.{ltype}"
                    self.used_intrinsics.add(intrin)
                    tmp_res = f"{res}_ovf_res"
                    ovf_bit = f"{res}_ovf_bit"
                    lines.append(f"{tmp_res} = call {{{ltype}, i1}} @{intrin}({ltype} {l}, {ltype} {r})")
                    lines.append(f"{res} = extractvalue {{{ltype}, i1}} {tmp_res}, 0")
                    lines.append(f"{ovf_bit} = extractvalue {{{ltype}, i1}} {tmp_res}, 1")
                    lines.append(f"br i1 {ovf_bit}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
            
            elif op == "sub":
                if unsigned:
                    tmp = f"{res}_tmp"
                    lines.append(f"{tmp} = sub {ltype} {l}, {r}")
                    ovf = f"{res}_ovf"
                    lines.append(f"{ovf} = icmp ult {ltype} {l}, {r}")
                    lines.append(f"br i1 {ovf}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
                    lines.append(f"{res} = sub {ltype} {l}, {r}")
                else:
                    intrin = f"llvm.ssub.with.overflow.{ltype}"
                    self.used_intrinsics.add(intrin)
                    tmp_res = f"{res}_ovf_res"
                    ovf_bit = f"{res}_ovf_bit"
                    lines.append(f"{tmp_res} = call {{{ltype}, i1}} @{intrin}({ltype} {l}, {ltype} {r})")
                    lines.append(f"{res} = extractvalue {{{ltype}, i1}} {tmp_res}, 0")
                    lines.append(f"{ovf_bit} = extractvalue {{{ltype}, i1}} {tmp_res}, 1")
                    lines.append(f"br i1 {ovf_bit}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
            
            elif op == "mul":
                if unsigned:
                    tmp = f"{res}_tmp"
                    check = f"{res}_check"
                    ovf = f"{res}_ovf"
                    lines.append(f"{tmp} = mul {ltype} {l}, {r}")
                    is_zero = f"{res}_rzero"
                    lines.append(f"{is_zero} = icmp eq {ltype} {r}, 0")
                    lines.append(f"br i1 {is_zero}, label %{ok_label}, label %check_{res.lstrip('%')}")
                    lines.append("")
                    lines.append(f"check_{res.lstrip('%')}:")
                    lines.append(f"{check} = udiv {ltype} {tmp}, {r}")
                    lines.append(f"{ovf} = icmp ne {ltype} {check}, {l}")
                    lines.append(f"br i1 {ovf}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
                    lines.append(f"{res} = mul {ltype} {l}, {r}")
                else:
                    intrin = f"llvm.smul.with.overflow.{ltype}"
                    self.used_intrinsics.add(intrin)
                    tmp_res = f"{res}_ovf_res"
                    ovf_bit = f"{res}_ovf_bit"
                    lines.append(f"{tmp_res} = call {{{ltype}, i1}} @{intrin}({ltype} {l}, {ltype} {r})")
                    lines.append(f"{res} = extractvalue {{{ltype}, i1}} {tmp_res}, 0")
                    lines.append(f"{ovf_bit} = extractvalue {{{ltype}, i1}} {tmp_res}, 1")
                    lines.append(f"br i1 {ovf_bit}, label %{bad_label}, label %{ok_label}")
                    lines.append("")
                    lines.append(f"{bad_label}:")
                    lines.append(f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0")
                    lines.append(f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})")
                    lines.append("  unreachable")
                    lines.append("")
                    lines.append(f"{ok_label}:")
            
            return lines

        if op == "pow":
            if is_float:
                intrin = f"llvm.pow.{self._float_suffix(ltype)}"
                self.used_intrinsics.add(intrin)
                line = f"{res} = call {ltype} @{intrin}({ltype} {l}, {ltype} {r})"
                if self.flag_inf:
                    ctx = self._string_global(f"Float operation: {left.name} ** {right.name}")
                    return [line] + self._emit_finite_check(res, ltype, ctx)
                return line
            else:
                if self.debug_mode and ltype in INT_LLVM_BITS:
                    width = ltype[1:]
                    helper = f"__threadon_pow_{'u' if unsigned else 'i'}{width}_checked"
                    self.used_checked_pow_widths.add((width, unsigned))
                    return f"{res} = call {ltype} @{helper}({ltype} {l}, {ltype} {r})"
                if ltype == "i32":
                    self.used_intrinsics.add("llvm.pow.i32")
                    return f"{res} = call i32 @llvm.pow.i32(i32 {l}, i32 {r})"
                width = ltype[1:]
                self.used_pow_widths.add(width)
                return f"{res} = call {ltype} @__threadon_pow_i{width}({ltype} {l}, {ltype} {r})"
        if op == "floordiv" and is_float:
            intrin = f"llvm.floor.{self._float_suffix(ltype)}"
            self.used_intrinsics.add(intrin)
            tmp = f"{res}_div"
            lines = [
                f"{tmp} = fdiv {ltype} {l}, {r}",
                f"{res} = call {ltype} @{intrin}({ltype} {tmp})"
            ]
            if self.flag_inf:
                ctx = self._string_global(f"Float operation: {left.name} // {right.name}")
                return lines + self._emit_finite_check(res, ltype, ctx)
            return lines

        op_map = {
            "add": "fadd" if is_float else "add",
            "sub": "fsub" if is_float else "sub",
            "mul": "fmul" if is_float else "mul",
            "div": "fdiv" if is_float else ("udiv" if unsigned else "sdiv"),
            "floordiv": "udiv" if unsigned else "sdiv",
            "mod": "frem" if is_float else ("urem" if unsigned else "srem"),
            "and": "and",
            "or": "or",
        }
        llvm_op = op_map.get(op, "add")

        if self.debug_mode and op in ("div", "floordiv", "mod") and not is_float:
            self.used_c_runtime.add("exit")
            is_zero = f"{res}_iszero"
            bad_label = f"{res.lstrip('%')}_divzero"
            ok_label = f"{res.lstrip('%')}_divok"
            msg = "Error: Division by zero\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"Division: {left.name} {op} {right.name}")
            
            lines = [
                f"{is_zero} = icmp eq {ltype} {r}, 0",
                f"br i1 {is_zero}, label %{bad_label}, label %{ok_label}",
                "",
                f"{bad_label}:",
                f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                "  unreachable",
                "",
                f"{ok_label}:",
            ]
            
            if not unsigned and ltype in INT_LLVM_BITS:
                width = INT_LLVM_BITS[ltype]
                min_val = -(1 << (width - 1))
                of_label = f"{res.lstrip('%')}_divof"
                ok2_label = f"{res.lstrip('%')}_divok2"
                
                is_min = f"{res}_ismin"
                is_m1 = f"{res}_ism1"
                of_cond = f"{res}_divofcond"
                
                msg2 = "Error: Signed division overflow (MIN / -1)\n"
                msg2_global = self._string_global(msg2)
                msg2_size = len(msg2.encode("utf-8")) + 1
                ctx2 = self._string_global(f"Signed division: {left.name} {op} {right.name}")
                
                lines.extend([
                    f"{is_min} = icmp eq {ltype} {l}, {min_val}",
                    f"{is_m1} = icmp eq {ltype} {r}, -1",
                    f"{of_cond} = and i1 {is_min}, {is_m1}",
                    f"br i1 {of_cond}, label %{of_label}, label %{ok2_label}",
                    "",
                    f"{of_label}:",
                    f"  %{res.lstrip('%')}_emsg2 = getelementptr inbounds [{msg2_size} x i8], [{msg2_size} x i8]* {msg2_global}, i64 0, i64 0",
                    f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg2, i8* {ctx2})",
                    "  unreachable",
                    "",
                    f"{ok2_label}:",
                ])
            
            if not unsigned and not is_float and op == "floordiv":
                lines.extend(
                    self._emit_signed_floordiv_lines(res, ltype, l, r)
                )
            else:
                lines.append(f"{res} = {llvm_op} {ltype} {l}, {r}")
            return lines
        
        if self.flag_inf and is_float:
            ctx = self._string_global(f"Float operation: {left.name} {op} {right.name}")
            return [f"{res} = {llvm_op} {ltype} {l}, {r}"] + self._emit_finite_check(
                res, ltype, ctx
            )
        lines = []
        if not unsigned and not is_float and op == "floordiv":
            lines.extend(self._emit_signed_floordiv_lines(res, ltype, l, r))
        else:
            lines.append(f"{res} = {llvm_op} {ltype} {l}, {r}")
        return lines


    def _emit_signed_floordiv_lines(self, res, ltype, l, r):
        """Emit Python-style signed ``//`` without redefining ``res``."""
        q = f"{res}_fq"
        rem = f"{res}_frem"
        neg_l = f"{res}_fnl"
        neg_r = f"{res}_fnr"
        diff = f"{res}_fnd"
        nonzero = f"{res}_fnz"
        adjust = f"{res}_fadj"
        delta = f"{res}_fdelta"
        return [
            f"{q} = sdiv {ltype} {l}, {r}",
            f"{rem} = srem {ltype} {l}, {r}",
            f"{neg_l} = icmp slt {ltype} {l}, 0",
            f"{neg_r} = icmp slt {ltype} {r}, 0",
            f"{diff} = xor i1 {neg_l}, {neg_r}",
            f"{nonzero} = icmp ne {ltype} {rem}, 0",
            f"{adjust} = and i1 {diff}, {nonzero}",
            f"{delta} = select i1 {adjust}, {ltype} 1, {ltype} 0",
            f"{res} = sub {ltype} {q}, {delta}",
        ]

    def _emit_str_concat(self, res, left, right):
        self.used_c_runtime.add("strlen")
        self.used_gc = True
        self.used_c_runtime.add("memcpy")

        l = self.operand(left)
        r = self.operand(right)

        len_l = f"{res}_lenl"
        len_r = f"{res}_lenr"
        total = f"{res}_total"
        buf = f"{res}_buf"

        lines = [
            f"{len_l} = call i64 @strlen(i8* {l})",
            f"{len_r} = call i64 @strlen(i8* {r})",
            f"{total} = add i64 {len_l}, {len_r}",
            f"{total}_1 = add i64 {total}, 1",
            f"{buf} = call i8* @__threadon_gc_alloc(i64 {total}_1, i64 0)",
            f"call void @llvm.memcpy.p0i8.p0i8.i64(i8* {buf}, i8* {l}, i64 {len_l}, i1 false)",
            f"{buf}_mid = getelementptr i8, i8* {buf}, i64 {len_l}",
            f"call void @llvm.memcpy.p0i8.p0i8.i64(i8* {buf}_mid, i8* {r}, i64 {len_r}, i1 false)",
            f"{buf}_end = getelementptr i8, i8* {buf}, i64 {total}",
            f"store i8 0, i8* {buf}_end",
            f"{res} = getelementptr i8, i8* {buf}, i64 0",
        ]
        self.used_intrinsics.add("llvm.memcpy.p0i8.p0i8.i64")
        return lines


    def _emit_i256_checked_binop(self, res, op, l, r, unsigned, msg_global, msg_size, ctx_global):
        ext = "zext" if unsigned else "sext"
        ex = f"{res}_ex"
        ey = f"{res}_ey"
        p = f"{res}_p"
        t = f"{res}_t"
        te = f"{res}_te"
        ovf = f"{res}_ovf"
        llvm_op = {"add": "add", "sub": "sub", "mul": "mul"}[op]
        bad = f"{res.lstrip('%')}_overflow"
        ok = f"{res.lstrip('%')}_ok"
        return [
            f"{ex} = {ext} i256 {l} to i512",
            f"{ey} = {ext} i256 {r} to i512",
            f"{p} = {llvm_op} i512 {ex}, {ey}",
            f"{t} = trunc i512 {p} to i256",
            f"{te} = {ext} i256 {t} to i512",
            f"{ovf} = icmp ne i512 {p}, {te}",
            f"br i1 {ovf}, label %{bad}, label %{ok}",
            "",
            f"{bad}:",
            f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
            f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx_global})",
            "  unreachable",
            "",
            f"{ok}:",
            f"{res} = {llvm_op} i256 {l}, {r}",
        ]

    def _emit_union_cast_lines(self, res, rtype, src, target_type):
        """Cast the active member of a union to ``target_type`` at runtime."""
        utype = src.type
        uty = self.to_llvm_type(utype)
        members = union_members(utype)
        base = res.lstrip("%")
        src_op = self.operand(src, materialize=False)

        lines = []
        string_target = rtype == "i8*"
        if string_target:
            self.used_gc = True
            self.used_c_runtime.add("snprintf")
            lines.append(
                f"%{base}_sbuf = call i8* @__threadon_gc_alloc(i64 4096, i64 0)"
            )
        lines.extend([
            f"%{base}_tag = extractvalue {uty} {src_op}, 0",
            f"switch i8 %{base}_tag, label %{base}_udef [",
        ])
        for j in range(len(members)):
            lines.append(f"    i8 {j}, label %{base}_case{j}")
        lines.extend(["  ]", "", f"{base}_udef:", "  unreachable", ""])

        incoming = []
        for j, member in enumerate(members):
            case_label = f"{base}_case{j}"
            lines.append(f"{case_label}:")
            lines.append(
                f"%{base}_mv{j} = extractvalue {uty} {src_op}, {j + 1}"
            )
            member_val = SSAValue(f"%{base}_mv{j}", member)
            member_res = f"%{base}_m{j}"
            cast_lines = self._emit_cast(
                member_res, rtype, member_val, target_type
            )
            if isinstance(cast_lines, str):
                cast_lines = [cast_lines]
            lines.extend(cast_lines)
            pred = case_label
            for line in cast_lines:
                if line.endswith(":"):
                    pred = line.rstrip(":").strip().lstrip("%")
            result_value = member_res
            if string_target:
                fmt = self._string_global("%s")
                lines.append(
                    f"%{base}_sfmt{j} = getelementptr inbounds [3 x i8], "
                    f"[3 x i8]* {fmt}, i64 0, i64 0"
                )
                lines.append(
                    f"%{base}_scopy{j} = call i32 (i8*, i64, i8*, ...) "
                    f"@snprintf(i8* %{base}_sbuf, i64 4096, "
                    f"i8* %{base}_sfmt{j}, i8* {member_res})"
                )
                result_value = f"%{base}_sbuf"
            incoming.append((result_value, pred))
            lines.append(f"  br label %{base}_merge")
            lines.append("")

        phi = ", ".join(
            f"[ {value}, %{label} ]" for value, label in incoming
        )
        lines.append(f"{base}_merge:")
        lines.append(f"{res} = phi {rtype} {phi}")
        self._advance_label(f"{base}_merge")
        return lines

    def _emit_cast(self, res, rtype, src, target_type):
        if is_union_type(src.type):
            return self._emit_union_cast_lines(res, rtype, src, target_type)
        src_type = self.to_llvm_type(src.type)
        src_op = self.operand(src)
        src_unsigned = self._is_unsigned(src.type)
        tgt_unsigned = self._is_unsigned(target_type)

        if src_type == "i8*":
            if rtype == "i8*":
                return self._emit_identity(res, src)
            if rtype in INT_LLVM_BITS:
                if INT_LLVM_BITS[rtype] == 256:
                    # strtol/strtoull are 64-bit and saturate on larger values,
                    # so wide conversions need their own parser.
                    signed = not tgt_unsigned
                    helper = (
                        "__threadon_parse_i256"
                        if signed
                        else "__threadon_parse_u256"
                    )
                    self.used_bigint_helpers.add(
                        "parse_i256" if signed else "parse_u256"
                    )
                    pair = f"{res}_parsed"
                    tmp = f"{res}_tmp"
                    valid = f"{res}_valid"
                    lines = [
                        f"{pair} = call {{i256, i1}} @{helper}(i8* {src_op})",
                        f"{tmp} = extractvalue {{i256, i1}} {pair}, 0",
                        f"{valid} = extractvalue {{i256, i1}} {pair}, 1",
                    ]
                    if self.debug_mode:
                        msg = "Invalid integer conversion"
                        ctx = self._string_global("String → Integer cast")
                        msg_global = self._string_global(msg)
                        msg_size = len(msg.encode("utf-8")) + 1
                        emsg = f"{res.lstrip('%')}_emsg"
                        bad_label = f"{res.lstrip('%')}_badconv"
                        ok_label = f"{res.lstrip('%')}_okconv"
                        lines.extend([
                            f"br i1 {valid}, label %{ok_label}, label %{bad_label}",
                            "",
                            f"{bad_label}:",
                            f"  %{emsg} = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                            f"  call void @__threadon_debug_error(i8* %{emsg}, i8* {ctx})",
                            "  unreachable",
                            "",
                            f"{ok_label}:",
                        ])
                        self._advance_label(ok_label)
                    lines.append(f"{res} = add i256 {tmp}, 0")
                    return lines

                self.used_c_runtime.add("strtoull" if tgt_unsigned else "strtol")
                tmp = f"{res}_tmp"
                
                lines = []
                
                if self.debug_mode:
                    self.used_c_runtime.update(["exit", "errno"])
                    msg = "Invalid integer conversion"
                    ctx = self._string_global("String → Integer cast")
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    emsg = f"{res.lstrip('%')}_emsg"
                    endptr = f"{res}_endptr"
                    end_val = f"{res}_endval"
                    end_char = f"{res}_endchar"
                    has_chars = f"{res}_haschars"
                    at_end = f"{res}_atend"
                    chars_ok = f"{res}_charsok"
                    errno_ptr = f"{res}_errno"
                    errno_val = f"{res}_errnoval"
                    no_range = f"{res}_norange"
                    valid = f"{res}_valid"
                    bad_label = f"{res.lstrip('%')}_badconv"
                    ok_label = f"{res.lstrip('%')}_okconv"

                    lines.extend([
                        f"{endptr} = alloca i8*",
                        f"{errno_ptr} = call i32* @__errno_location()",
                        "store i32 0, i32* " + errno_ptr,
                        f"{tmp} = call i64 @{'strtoull' if tgt_unsigned else 'strtol'}(i8* {src_op}, i8** {endptr}, i32 10)",
                        f"{end_val} = load i8*, i8** {endptr}",
                        f"{end_char} = load i8, i8* {end_val}",
                        f"{has_chars} = icmp ne i8* {end_val}, {src_op}",
                        f"{at_end} = icmp eq i8 {end_char}, 0",
                        f"{chars_ok} = and i1 {has_chars}, {at_end}",
                        f"{errno_val} = load i32, i32* {errno_ptr}",
                        f"{no_range} = icmp eq i32 {errno_val}, 0",
                        f"{valid} = and i1 {chars_ok}, {no_range}",
                    ])
                    branch_valid = valid
                    if tgt_unsigned:
                        # strtoull accepts a leading '-' and wraps it into a
                        # huge value; an unsigned String cast must reject it.
                        first_char = f"{res}_firstchar"
                        is_minus = f"{res}_isminus"
                        valid_unsigned = f"{res}_validunsigned"
                        branch_valid = f"{res}_validfinal"
                        lines.extend([
                            f"  {first_char} = load i8, i8* {src_op}",
                            f"  {is_minus} = icmp eq i8 {first_char}, 45",
                            f"  {valid_unsigned} = xor i1 {is_minus}, true",
                            f"  {branch_valid} = and i1 {valid}, {valid_unsigned}",
                        ])
                    lines.extend([
                        f"br i1 {branch_valid}, label %{ok_label}, label %{bad_label}",
                        "",
                        f"{bad_label}:",
                        f"  %{emsg} = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{emsg}, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                    ])
                else:
                    lines.append(f"{tmp} = call i64 @{'strtoull' if tgt_unsigned else 'strtol'}(i8* {src_op}, i8** null, i32 10)")
                
                tb = INT_LLVM_BITS[rtype]
                
                if self.debug_mode and tb < 64:
                    range_bad = f"{res.lstrip('%')}_range_bad"
                    range_ok = f"{res.lstrip('%')}_range_ok"
                    range_msg = f"Error: Integer overflow in string conversion (value out of range for {target_type})\n"
                    range_msg_g = self._string_global(range_msg)
                    range_msg_sz = len(range_msg.encode("utf-8")) + 1
                    range_ctx = self._string_global(f"String → {target_type} cast")
                    range_emsg_name = f"{res.lstrip('%')}_range_emsg"
                    range_emsg = f"%{range_emsg_name}"
                    

                    if tgt_unsigned:
                        max_val = (1 << tb) - 1
                        lines.extend([
                            f"  %_{res.lstrip('%')}_toobig = icmp ugt i64 {tmp}, {max_val}",
                            f"  br i1 %_{res.lstrip('%')}_toobig, label %{range_bad}, label %{range_ok}",
                            "",
                            f"{range_bad}:",
                            f"  {range_emsg} = getelementptr inbounds [{range_msg_sz} x i8], [{range_msg_sz} x i8]* {range_msg_g}, i64 0, i64 0",
                            f"  call void @__threadon_debug_error(i8* {range_emsg}, i8* {range_ctx})",
                            "  unreachable",
                            "",
                            f"{range_ok}:",
                        ])
                    else:
                        max_val = (1 << (tb - 1)) - 1
                        min_val = -(1 << (tb - 1))
                        lines.extend([
                            f"  %_{res.lstrip('%')}_toobig = icmp sgt i64 {tmp}, {max_val}",
                            f"  %_{res.lstrip('%')}_toosmall = icmp slt i64 {tmp}, {min_val}",
                            f"  %_{res.lstrip('%')}_rangebad = or i1 %_{res.lstrip('%')}_toobig, %_{res.lstrip('%')}_toosmall",
                            f"  br i1 %_{res.lstrip('%')}_rangebad, label %{range_bad}, label %{range_ok}",
                            "",
                            f"{range_bad}:",
                            f"  {range_emsg} = getelementptr inbounds [{range_msg_sz} x i8], [{range_msg_sz} x i8]* {range_msg_g}, i64 0, i64 0",
                            f"  call void @__threadon_debug_error(i8* {range_emsg}, i8* {range_ctx})",
                            "  unreachable",
                            "",
                            f"{range_ok}:",
                        ])
                
                if tb == 64:
                    lines.append(f"{res} = add i64 {tmp}, 0")
                elif tb < 64:
                    lines.append(f"{res} = trunc i64 {tmp} to {rtype}")
                else:
                    lines.append(f"{res} = {'zext' if tgt_unsigned else 'sext'} i64 {tmp} to {rtype}")
                return lines

            if rtype in FLOAT_LLVM_TYPES:
                self.used_c_runtime.add("strtod")
                tmp = f"{res}_tmp"

                lines = []

                if self.debug_mode:
                    self.used_c_runtime.update(["exit", "errno"])
                    msg = "Invalid float conversion"
                    ctx = self._string_global("String → Float cast")
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    endptr = f"{res}_endptr"
                    end_val = f"{res}_endval"
                    end_char = f"{res}_endchar"
                    has_chars = f"{res}_haschars"
                    at_end = f"{res}_atend"
                    chars_ok = f"{res}_charsok"
                    errno_ptr = f"{res}_errno"
                    errno_val = f"{res}_errnoval"
                    no_range = f"{res}_norange"
                    valid = f"{res}_valid"
                    bad_label = f"{res.lstrip('%')}_badconv"
                    ok_label = f"{res.lstrip('%')}_okconv"

                    lines.extend([
                        f"{endptr} = alloca i8*",
                        f"{errno_ptr} = call i32* @__errno_location()",
                        "store i32 0, i32* " + errno_ptr,
                        f"{tmp} = call double @strtod(i8* {src_op}, i8** {endptr})",
                        f"{end_val} = load i8*, i8** {endptr}",
                        f"{end_char} = load i8, i8* {end_val}",
                        f"{has_chars} = icmp ne i8* {end_val}, {src_op}",
                        f"{at_end} = icmp eq i8 {end_char}, 0",
                        f"{chars_ok} = and i1 {has_chars}, {at_end}",
                        f"{errno_val} = load i32, i32* {errno_ptr}",
                        f"{no_range} = icmp eq i32 {errno_val}, 0",
                        f"{valid} = and i1 {chars_ok}, {no_range}",
                        f"br i1 {valid}, label %{ok_label}, label %{bad_label}",
                        "",
                        f"{bad_label}:",
                        f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                    ])
                else:
                    lines.append(f"{tmp} = call double @strtod(i8* {src_op}, i8** null)")

                if rtype == "double":
                    lines.append(f"{res} = fadd double {tmp}, 0.0")
                else:
                    lines.append(f"{res} = fptrunc double {tmp} to {rtype}")
                if self.flag_inf:
                    fin_ctx = self._string_global("String → Float conversion")
                    lines.extend(self._emit_finite_check(res, rtype, fin_ctx))
                return lines

            if rtype == "i1":
                self.used_c_runtime.add("strcasecmp")
                false_g = self._string_global("false")
                zero_g = self._string_global("0")
                b0 = f"{res}_b0"
                is_empty = f"{res}_isempty"
                fcmp = f"{res}_fcmp"
                is_false = f"{res}_isfalse"
                zcmp = f"{res}_zcmp"
                is_zero = f"{res}_iszero"
                any_false = f"{res}_anyfalse"
                any_false2 = f"{res}_anyfalse2"

                return [
                    f"{b0} = load i8, i8* {src_op}",
                    f"{is_empty} = icmp eq i8 {b0}, 0",
                    f"{fcmp} = call i32 @strcasecmp(i8* {src_op}, i8* {false_g})",
                    f"{is_false} = icmp eq i32 {fcmp}, 0",
                    f"{zcmp} = call i32 @strcasecmp(i8* {src_op}, i8* {zero_g})",
                    f"{is_zero} = icmp eq i32 {zcmp}, 0",
                    f"{any_false} = or i1 {is_empty}, {is_false}",
                    f"{any_false2} = or i1 {any_false}, {is_zero}",
                    f"{res} = xor i1 {any_false2}, true",
                ]
        if rtype == "i8*":
            if src_type in INT_LLVM_BITS:
                self.used_c_runtime.add("snprintf")
                self.used_gc = True
                buf = f"{res}_buf"
                if src_type == "i256":
                    self.used_bigint_helpers.add("u256" if src_unsigned else "i256")
                    helper = "__threadon_to_string_u256" if src_unsigned else "__threadon_to_string_i256"
                    return [
                        f"{buf} = call i8* @__threadon_gc_alloc(i64 256, i64 0)",
                        f"{res} = call i8* @{helper}(i256 {src_op}, i8* {buf})"
                    ]
                if src_type == "i64":
                    fmt = self._string_global("%llu" if src_unsigned else "%lld")
                    arg = f"i64 {src_op}"
                    arg_lines = []
                else:
                    fmt = self._string_global("%u" if src_unsigned else "%d")
                    arg_lines = []
                    arg = f"i32 {src_op}"
                    # C variadic arguments undergo default integer promotion;
                    # i8/i16 need an explicit extension to i32.
                    if src_type in ("i8", "i16"):
                        promoted = f"{res}_prom"
                        ext = "zext" if src_unsigned else "sext"
                        arg = f"i32 {promoted}"
                        arg_lines = [f"{promoted} = {ext} {src_type} {src_op} to i32"]
                return [
                    f"{buf} = call i8* @__threadon_gc_alloc(i64 32, i64 0)",
                    *arg_lines,
                    f"call i32 (i8*, i64, i8*, ...) @snprintf(i8* {buf}, i64 32, i8* {fmt}, {arg})",
                    f"{res} = getelementptr i8, i8* {buf}, i64 0"
                ]
            if src_type in FLOAT_LLVM_TYPES:
                self.used_c_runtime.add("snprintf")
                self.used_gc = True
                buf = f"{res}_buf"
                fmt = self._string_global("%f")
                if src_type == "double":
                    val = src_op
                    return [
                        f"{buf} = call i8* @__threadon_gc_alloc(i64 64, i64 0)",
                        f"call i32 (i8*, i64, i8*, ...) @snprintf(i8* {buf}, i64 64, i8* {fmt}, double {val})",
                        f"{res} = getelementptr i8, i8* {buf}, i64 0"
                    ]
                val = f"{res}_fd"
                return [
                    f"{buf} = call i8* @__threadon_gc_alloc(i64 64, i64 0)",
                    f"{val} = fpext {src_type} {src_op} to double",
                    f"call i32 (i8*, i64, i8*, ...) @snprintf(i8* {buf}, i64 64, i8* {fmt}, double {val})",
                    f"{res} = getelementptr i8, i8* {buf}, i64 0"
                ]
            if src_type == "i1":
                self.used_c_runtime.add("snprintf")
                t_global = self._string_global("true")
                f_global = self._string_global("false")
                sel = f"{res}_sel"
                return [
                    f"{sel} = select i1 {src_op}, i8* {t_global}, i8* {f_global}",
                    f"{res} = getelementptr i8, i8* {sel}, i64 0"
                ]
            raise compile_error(f"Cannot cast {src.type} to String")

        if src_type in INT_LLVM_BITS and rtype in INT_LLVM_BITS:
            sb, tb = INT_LLVM_BITS[src_type], INT_LLVM_BITS[rtype]
            if sb == tb:
                return f"{res} = add {rtype} {src_op}, 0"
            
            if self.debug_mode and sb > tb:
                bad_label = f"{res.lstrip('%')}_truncof"
                ok_label = f"{res.lstrip('%')}_truncok"
                
                if tgt_unsigned:
                    max_val = (1 << tb) - 1
                    msg = f"Error: Integer truncation overflow (value > {max_val})\n"
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    ctx = self._string_global(f"Int {src.type} → {target_type} cast")
                    
                    max_const = max_val
                    cmp_inst = f"{res}_toobig"
                    
                    lines = [
                        f"{cmp_inst} = icmp ugt {src_type} {src_op}, {max_const}",
                        f"br i1 {cmp_inst}, label %{bad_label}, label %{ok_label}",
                        "",
                        f"{bad_label}:",
                        f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                        f"{res} = trunc {src_type} {src_op} to {rtype}"
                    ]
                    return lines
                else:
                    max_val = (1 << (tb - 1)) - 1
                    min_val = -(1 << (tb - 1))
                    msg = f"Error: Integer truncation overflow\n"
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    ctx = self._string_global(f"Int {src.type} → {target_type} cast")
                    
                    too_big = f"{res}_toobig"
                    too_small = f"{res}_toosmall"
                    any_bad = f"{res}_anybad"
                    
                    if src_unsigned:
                        # An unsigned source can never be below the signed
                        # minimum; use an unsigned upper-bound comparison.
                        checks = [
                            f"{too_big} = icmp ugt {src_type} {src_op}, {max_val}",
                            f"br i1 {too_big}, label %{bad_label}, label %{ok_label}",
                        ]
                    else:
                        checks = [
                            f"{too_big} = icmp sgt {src_type} {src_op}, {max_val}",
                            f"{too_small} = icmp slt {src_type} {src_op}, {min_val}",
                            f"{any_bad} = or i1 {too_big}, {too_small}",
                            f"br i1 {any_bad}, label %{bad_label}, label %{ok_label}",
                        ]

                    lines = [
                        *checks,
                        "",
                        f"{bad_label}:",
                        f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                        f"{res} = trunc {src_type} {src_op} to {rtype}"
                    ]
                    return lines
            
            return f"{res} = trunc {src_type} {src_op} to {rtype}" if sb > tb else f"{res} = {'zext' if src_unsigned else 'sext'} {src_type} {src_op} to {rtype}"

        if src_type in INT_LLVM_BITS and rtype in FLOAT_LLVM_TYPES:
            line = f"{res} = {'uitofp' if src_unsigned else 'sitofp'} {src_type} {src_op} to {rtype}"
            if self.flag_inf:
                ctx = self._string_global(f"Int {src.type} → {target_type} conversion")
                return [line] + self._emit_finite_check(res, rtype, ctx)
            return line

        if src_type in FLOAT_LLVM_TYPES and rtype in INT_LLVM_BITS:
            if self.debug_mode:
                bad_label = f"{res.lstrip('%')}_fiof"
                ok_label = f"{res.lstrip('%')}_fiok"
                tb = INT_LLVM_BITS[rtype]
                
                if tgt_unsigned:
                    msg = f"Error: Float-to-integer overflow\n"
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    ctx = self._string_global(f"Float {src.type} → {target_type} cast")
                    
                    fmax = f"{res}_fmax"
                    too_big = f"{res}_toobig"
                    too_small = f"{res}_toosmall"
                    is_nan = f"{res}_isnan"
                    bad_or = f"{res}_badorb"
                    any_bad = f"{res}_anybad"
                    
                    # Compare against an exclusive bound as a floating-point
                    # literal: wide integer constants do not survive sitofp.
                    lines = [
                        f"{fmax} = fadd {src_type} 0.0, "
                        f"0x{self._float_bound_hex(float(1 << tb), src_type)}",
                        f"{too_big} = fcmp oge {src_type} {src_op}, {fmax}",
                        f"{too_small} = fcmp olt {src_type} {src_op}, 0.0",
                        f"{is_nan} = fcmp uno {src_type} {src_op}, {src_op}",
                        f"{bad_or} = or i1 {too_big}, {too_small}",
                        f"{any_bad} = or i1 {bad_or}, {is_nan}",
                        f"br i1 {any_bad}, label %{bad_label}, label %{ok_label}",
                        "",
                        f"{bad_label}:",
                        f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                        f"{res} = fptoui {src_type} {src_op} to {rtype}"
                    ]
                    return lines
                else:
                    msg = f"Error: Float-to-integer overflow\n"
                    msg_global = self._string_global(msg)
                    msg_size = len(msg.encode("utf-8")) + 1
                    ctx = self._string_global(f"Float {src.type} → {target_type} cast")
                    
                    fmax = f"{res}_fmax"
                    fmin = f"{res}_fmin"
                    too_big = f"{res}_toobig"
                    too_small = f"{res}_toosmall"
                    is_nan = f"{res}_isnan"
                    bad_or = f"{res}_badorb"
                    any_bad = f"{res}_anybad"
                    min_float = float(-(1 << (tb - 1)))
                    lower_is_inf = self._float_bound_is_inf(min_float, src_type)
                    
                    lines = [
                        f"{fmax} = fadd {src_type} 0.0, "
                        f"0x{self._float_bound_hex(float(1 << (tb - 1)), src_type)}",
                        f"{fmin} = fadd {src_type} 0.0, "
                        f"0x{self._float_bound_hex(min_float, src_type)}",
                        f"{too_big} = fcmp oge {src_type} {src_op}, {fmax}",
                        f"{too_small} = fcmp olt {src_type} {src_op}, {fmin}",
                        f"{is_nan} = fcmp uno {src_type} {src_op}, {src_op}",
                        f"{bad_or} = or i1 {too_big}, {too_small}",
                    ]
                    lower_bad = bad_or
                    if lower_is_inf:
                        # The lower bound was clamped to -inf, so ``-inf <
                        # -inf`` is false. Reject -inf explicitly.
                        at_min = f"{res}_atmin"
                        lower_bad = f"{res}_lowerbad"
                        lines.append(
                            f"{at_min} = fcmp oeq {src_type} {src_op}, {fmin}"
                        )
                        lines.append(
                            f"{lower_bad} = or i1 {bad_or}, {at_min}"
                        )
                    lines.extend([
                        f"{any_bad} = or i1 {lower_bad}, {is_nan}",
                        f"br i1 {any_bad}, label %{bad_label}, label %{ok_label}",
                        "",
                        f"{bad_label}:",
                        f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                        f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                        "  unreachable",
                        "",
                        f"{ok_label}:",
                        f"{res} = fptosi {src_type} {src_op} to {rtype}"
                    ])
                    return lines
            
            return f"{res} = {'fptoui' if tgt_unsigned else 'fptosi'} {src_type} {src_op} to {rtype}"

        if src_type in FLOAT_LLVM_TYPES and rtype in FLOAT_LLVM_TYPES:
            order = {"half": 0, "float": 1, "double": 2}
            if order[src_type] == order[rtype]:
                return f"{res} = fadd {rtype} {src_op}, 0.0"
            if order[src_type] < order[rtype]:
                return f"{res} = fpext {src_type} {src_op} to {rtype}"
            line = f"{res} = fptrunc {src_type} {src_op} to {rtype}"
            if self.flag_inf:
                ctx = self._string_global(f"Float {src.type} → {target_type} narrowing")
                return [line] + self._emit_finite_check(res, rtype, ctx)
            return line

        if rtype == "i1":
            if src_type in INT_LLVM_BITS:
                return f"{res} = icmp ne {src_type} {src_op}, 0"
            if src_type in FLOAT_LLVM_TYPES:
                return f"{res} = fcmp une {src_type} {src_op}, 0.0"
            if src_type == "i1":
                return f"{res} = xor i1 {src_op}, false"
            raise compile_error(f"Cannot cast {src.type} to Bool")

        if src_type == "i1" and rtype in INT_LLVM_BITS:
            return f"{res} = zext i1 {src_op} to {rtype}"

        if src_type == "i1" and rtype in FLOAT_LLVM_TYPES:
            return f"{res} = uitofp i1 {src_op} to {rtype}"

        raise compile_error(f"Unsupported cast from {src_type} to {rtype}")


    def _emit_bitwise(self, res, op, left, right):
        l = self.operand(left)
        r = self.operand(right)
        ltype = self.to_llvm_type(left.type)
        if ltype.startswith("%struct") or ltype.startswith("{") or ltype.startswith("%union"):
            raise compile_error(
                f"operator '{op}' is not supported for '{left.type}' and '{self._operand_type_name(right)}'"
            )
        unsigned = self._is_unsigned(left.type)
        
        if self.debug_mode and op in ("shl", "shr"):
            width = INT_LLVM_BITS.get(ltype, 64)
            bad_label = f"{res.lstrip('%')}_shftof"
            ok_label = f"{res.lstrip('%')}_shftok"
            msg = "Error: Shift amount >= bit-width\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"{op} on {left.type}")
            
            too_big = f"{res}_shftbig"
            
            lines = [
                f"{too_big} = icmp uge {ltype} {r}, {width}",
                f"br i1 {too_big}, label %{bad_label}, label %{ok_label}",
                "",
                f"{bad_label}:",
                f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                "  unreachable",
                "",
                f"{ok_label}:",
            ]
            
            op_map = {
                "shl": "shl",
                "shr": "lshr" if unsigned else "ashr",
                "bit_and": "and",
                "bit_or": "or",
                "bit_xor": "xor",
            }
            llvm_op = op_map[op]
            lines.append(f"{res} = {llvm_op} {ltype} {l}, {r}")
            return lines
        
        op_map = {
            "shl": "shl",
            "shr": "lshr" if unsigned else "ashr",
            "bit_and": "and",
            "bit_or": "or",
            "bit_xor": "xor",
        }
        llvm_op = op_map[op]
        return f"{res} = {llvm_op} {ltype} {l}, {r}"
    def emit_instr(self, instr):
        op = instr.op
        res = instr.result.name if isinstance(instr.result, SSAValue) else None
        rtype = self.to_llvm_type(instr.result.type) if isinstance(instr.result, SSAValue) else None

        if op == "const":
            val = instr.args[0]
            return self._emit_const(res, rtype, val)
        if op == "global_load":
            name = instr.args[0]
            llvm_type = self.to_llvm_type(instr.result.type)
            if llvm_type == "i1":
                # atomic i1 not allowed; load i8 then trunc
                tmp = self._fresh_reg("gload")
                out = []
                out.append(f"{tmp} = load atomic i8, i8* @{name} seq_cst, align 1")
                out.append(f"{res} = trunc i8 {tmp} to i1")
                return out
            if llvm_type.startswith(("{", "%")):
                # LLVM atomics cannot operate on aggregate values.
                return f"{res} = load {llvm_type}, {llvm_type}* @{name}, align 4"
            return f"{res} = load atomic {llvm_type}, {llvm_type}* @{name} seq_cst, align 4"
        if op == "global_store":
            name = instr.args[0]
            val = instr.args[1]
            llvm_type = self.to_llvm_type(val.type)
            val_op = self.operand(val)
            if llvm_type == "i1":
                tmp = self._fresh_reg("gstore")
                out = []
                out.append(f"{tmp} = zext i1 {val_op} to i8")
                out.append(f"store atomic i8 {tmp}, i8* @{name} seq_cst, align 1")
                return out
            lines = []
            if llvm_type.startswith(("{", "%")):
                lines.append(f"store {llvm_type} {val_op}, {llvm_type}* @{name}, align 4")
            else:
                lines.append(f"store atomic {llvm_type} {val_op}, {llvm_type}* @{name} seq_cst, align 4")
            lines.extend(
                self._emit_retain_lines(self._fresh_reg("gret"), val.type, val_op)
            )
            return lines
        if op == "global_rmw":
            name = instr.args[0]
            rmw_op = instr.args[1]
            rhs = instr.args[2]
            llvm_type = self.to_llvm_type(rhs.type)
            val_op = self.operand(rhs)
            # The result is the old value; the assignment itself has no value.
            old = self._fresh_reg("grmw")
            return (
                f"{old} = atomicrmw {rmw_op} {llvm_type}* @{name}, "
                f"{llvm_type} {val_op} seq_cst"
            )
        if op == "cast":
            return self._emit_cast(res, rtype, instr.args[0], instr.args[1])
        if op == "phi":
                    incoming = ", ".join(
                        f"[ {self.operand(v, materialize=False)}, %{self.block_end_label.get(blk, blk)} ]"
                        for blk, v in instr.incoming
                    )
                    return f"{res} = phi {rtype} {incoming}"
        if op == "undef":
            return self._emit_undef(res, rtype)

        if op == "union_init":
            return self._emit_union_init(res, instr.args[0], instr.args[1], instr.args[2])

        if op == "union_retag":
            return self._emit_union_retag(res, instr.args[0], instr.args[1])

        if op == "ref_copy":
            src = instr.args[0]
            src_op = self.operand(src, materialize=False)
            retain_lines = self._emit_retain_lines(
                f"{res}_rc", src.type, src_op
            )
            id_lines = self._emit_identity(res, src)
            if isinstance(id_lines, str):
                id_lines = [id_lines]
            return [*retain_lines, *id_lines]

        if op == "neg":
            if is_union_type(instr.args[0].type):
                return self._emit_union_unary(res, "neg", instr.args[0])
            return self._emit_unary(res, "neg", instr.args[0])
        if op == "pos":
            return self._emit_identity(res, instr.args[0])
        if op == "not":
            return self._emit_unary(res, "not", instr.args[0])

        if op == "str_concat":
            return self._emit_str_concat(res, instr.args[0], instr.args[1])

        if op in ("add", "sub", "mul", "div", "floordiv", "mod", "pow", "and", "or"):
            if (
                is_union_type(instr.args[0].type)
                or is_union_type(instr.args[1].type)
            ):
                return self._emit_union_binary(res, instr.result.type, op, instr.args[0], instr.args[1])
            return self._emit_binary(res, op, instr.args[0], instr.args[1])

        if op in ("shl", "shr", "bit_and", "bit_or", "bit_xor"):
            return self._emit_bitwise(res, op, instr.args[0], instr.args[1])

        if op in ("cmp_lt", "cmp_gt", "cmp_le", "cmp_ge", "cmp_eq", "cmp_ne"):
            if (
                is_union_type(instr.args[0].type)
                or is_union_type(instr.args[1].type)
            ):
                return self._emit_union_binary(res, instr.result.type, op, instr.args[0], instr.args[1])
            return self._emit_cmp(res, op, instr.args[0], instr.args[1])

        if op == "call":
            return self._emit_call(res, instr)

        if op == "tailcall":
            return self._emit_tailcall(res, instr)

        if op == "thread_spawn":
            return self._emit_thread_spawn(instr)

        if op == "struct_init":
            return self._emit_struct_init(res, instr)

        if op == "field":
            return self._emit_field(res, instr)

        if op == "store_field":
            return self._emit_store_field(res, instr)

        if op == "list_init":
            return self._emit_list_init(res, rtype, instr)

        if op == "list_get":
            return self._emit_list_get(res, instr)

        if op == "list_set":
            return self._emit_list_set(res, instr)

        if op == "dict_init":
            return self._emit_dict_init(res, rtype, instr)

        if op == "dict_get":
            return self._emit_dict_get(res, instr)

        if op == "dict_set":
            return self._emit_dict_set(res, instr)

        if op == "extractvalue":
            return self._emit_extractvalue(res, rtype, instr)

        if op == "string_get":
            return self._emit_string_get(res, instr)

        if op == "string_slice":
            return self._emit_string_slice(res, instr)

        if op == "list_slice":
            return self._emit_list_slice(res, instr)

        if op == "simd_init":
            return self._emit_simd_init(res, rtype, instr)

        if op == "simdmatrix_init":
            return self._emit_simdmatrix_init(res, rtype, instr)

        if op == "simd_broadcast":
            return self._emit_simd_broadcast(res, rtype, instr)

        if op == "simd_sum":
            return self._emit_simd_sum(res, rtype, instr)

        if op == "simd_get":
            return self._emit_simd_get(res, instr)

        if op == "simd_set":
            return self._emit_simd_set(res, instr)

        if op == "simdmatrix_get":
            return self._emit_simdmatrix_get(res, instr)

        if op == "simdmatrix_set":
            return self._emit_simdmatrix_set(res, instr)

        if op == "select":
            return self._emit_select(res, instr)
        if op == "alloca":
            return self._emit_alloca(res, instr.args[0])

        if op == "load":
            return self._emit_load(res, rtype, instr.args[0])

        if op == "store":
            return self._emit_store(instr.args[0], instr.args[1])

        if op == "tmpl_concat":
            return self._emit_tmpl_concat(res, instr.args)

        if op == "template_new":
            return self._emit_template_new(res, instr.args)

        if op == "tmpl_payload_val":
            return self._emit_tmpl_payload_val(res, instr.args)


            bind(instr.result.name, current)
      
        return f"; UNHANDLED INSTRUCTION: {op}"

    def _emit_alloca(self, res, var_type):
        llvm_type = self.to_llvm_type(var_type)
        return f"{res} = alloca {llvm_type}"

    def _emit_load(self, res, rtype, ptr_val):
        ptr_op = self.operand(ptr_val)
        return f"{res} = load {rtype}, {rtype}* {ptr_op}"

    def _emit_store(self, val, ptr_val):
        val_type = self.to_llvm_type(val.type)
        val_op = self.operand(val, materialize=False)
        ptr_op = self.operand(ptr_val)
        return f"store {val_type} {val_op}, {val_type}* {ptr_op}"

    def _gc_barrier_lines(self, ptr, llvm_type, hint="gcb", size=None):
        """Tell the collector about a pointer stored into a heap object."""
        self.used_gc = True
        slot = self._fresh_reg(hint)
        if size is None:
            size = self._llvm_sizeof(llvm_type)
        return [
            f"{slot} = ptrtoint {llvm_type}* {ptr} to i64",
            f"call void @__threadon_gc_barrier(i64 {slot}, i64 {size})",
        ]

    def _type_has_managed(self, t, seen=None):
        """Whether a Threadon type owns GC-backed payloads."""
        if not isinstance(t, str):
            return False
        if t.startswith("List[") or t.startswith("Dict["):
            return True
        if is_union_type(t):
            return any(self._type_has_managed(m, seen) for m in union_members(t))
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

    def _emit_retain_lines(self, base, t, val_op, seen=None):
        """Retain every GC-backed payload owned by ``val_op`` of type ``t``.

        Refcounts drive COW: when an aggregate is stored or copied, the new
        owner needs its own reference to each backing buffer.  Missing retains
        show up as aliasing after a mutation through the old name.
        """
        if not self._type_has_managed(t):
            return []
        self.used_gc = True
        llvm = self.to_llvm_type(t)
        lines = []
        if t.startswith("List["):
            elem_llvm = self.to_llvm_type(t[5:-1])
            data = f"{base}_d"
            data8 = f"{base}_d8"
            lines.extend([
                f"{data} = extractvalue {llvm} {val_op}, 2",
                f"{data8} = bitcast {elem_llvm}* {data} to i8*",
                f"call void @__threadon_gc_retain(i8* {data8})",
            ])
        elif t.startswith("Dict["):
            k_ty, v_ty = self._parse_dict_kv_types(t)
            k_llvm = self.to_llvm_type(k_ty)
            v_llvm = self.to_llvm_type(v_ty)
            kd = f"{base}_kd"
            vd = f"{base}_vd"
            lines.extend([
                f"{kd} = extractvalue {llvm} {val_op}, 1",
                f"{vd} = extractvalue {llvm} {val_op}, 2",
                f"{base}_kd8 = bitcast {k_llvm}* {kd} to i8*",
                f"{base}_vd8 = bitcast {v_llvm}* {vd} to i8*",
                f"call void @__threadon_gc_retain(i8* {base}_kd8)",
                f"call void @__threadon_gc_retain(i8* {base}_vd8)",
            ])
        elif t in self.module.types:
            if seen is None:
                seen = set()
            if t in seen:
                return []
            seen.add(t)
            for fname, ftype in self.module.types[t].items():
                if not self._type_has_managed(ftype, seen):
                    continue
                idx = self.struct_field_indices[t][fname]
                fv = f"{base}_{fname}"
                fllvm = self.to_llvm_type(ftype)
                lines.append(f"{fv} = extractvalue {llvm} {val_op}, {idx}")
                lines.extend(
                    self._emit_retain_lines(f"{fv}_r", ftype, fv, seen)
                )
        return lines

    def _error(self, msg):
        abort(msg, file=sys.stderr)

    @staticmethod
    def _operand_type_name(value):
        """Type name for diagnostics, even when an operand is a literal."""
        return getattr(value, "type", "<literal>")

    def _f64_hex(self, fval):
        return format(struct.unpack('<Q', struct.pack('<d', fval))[0], '016X')

    @staticmethod
    def _float_bound_is_inf(fval, llvm_type):
        """Whether ``fval`` is clamped to infinity in ``llvm_type``."""
        limits = {"half": 65504.0, "float": 3.4028234663852886e38}
        limit = limits.get(llvm_type)
        return limit is not None and abs(fval) > limit

    @staticmethod
    def _float_bound_hex(fval, llvm_type):
        """LLVM hex float literal for a bound, clamped to the source format."""
        if LLVMIRCompiler._float_bound_is_inf(fval, llvm_type):
            fval = math.copysign(math.inf, fval)
        return format(struct.unpack('<Q', struct.pack('<d', fval))[0], '016X')

    def _emit_const(self, res, rtype, val):
        if is_union_type(rtype):
            return self._emit_union_const(res, rtype, val)
        if isinstance(rtype, str) and rtype.startswith("%union"):
            for ustr, uname in self.union_types.items():
                if f"%{uname}" == rtype:
                    return self._emit_union_const(res, ustr, val)
        if rtype == "i8" and str(val) == "None":
            return f"{res} = add i8 0, 0"
        if rtype == "i1":
            vstr = "1" if str(val).lower() in ("true", "1") else "0"
            return f"{res} = add i1 0, {vstr}"
        if rtype == "i8*":
            return self._emit_string_const(res, val)
        if rtype in FLOAT_LLVM_TYPES:
            fval = float(val)
            if math.isinf(fval) or math.isnan(fval):
                if self.flag_inf:
                    self._error(
                        f"non-finite floating-point constant {fval} in {rtype} "
                        f"(--flag-inf enabled)"
                    )
                return f"{res} = fadd {rtype} -0.0, 0x{self._f64_hex(fval)}"
            if rtype == "float":
                fval = struct.unpack('<f', struct.pack('<f', fval))[0]
                return f"{res} = fadd float -0.0, 0x{self._f64_hex(fval)}"
            if rtype == "half":
                fval = struct.unpack('<f', struct.pack('<f', fval))[0]
                return f"{res} = fadd half -0.0, 0x{self._f64_hex(fval)}"
            return f"{res} = fadd {rtype} -0.0, 0x{self._f64_hex(fval)}"
        if isinstance(val, int) or (isinstance(val, str) and '.' not in val):
            v = int(val)
            width = int(rtype[1:])
            v %= (1 << width)
            if v >= (1 << (width - 1)):
                v -= (1 << width)
            return f"{res} = add {rtype} 0, {v}"
        if isinstance(val, str):
            if '.' in val:
                return f"{res} = fadd {rtype} -0.0, 0x{self._f64_hex(float(val))}"
        return f"{res} = add {rtype} 0, 0"
    def _emit_string_const(self, res, val):
        gname = self._string_global(val)
        size = len(val.encode("utf-8", "replace")) + 1
        return (
            f"{res} = getelementptr inbounds "
            f"[{size} x i8], [{size} x i8]* {gname}, i64 0, i64 0"
        )

    def _string_global(self, content):
        if content not in self.string_globals:
            self.string_globals[content] = f"@.str.{len(self.string_globals)}"
        return self.string_globals[content]

    def _zero_struct_lines(self, res, llvm_type):
        ptr = f"{res}_ptr"
        return [
            f"{ptr} = alloca {llvm_type}",
            f"store {llvm_type} zeroinitializer, {llvm_type}* {ptr}",
            f"{res} = load {llvm_type}, {llvm_type}* {ptr}",
        ]

    def _emit_undef(self, res, rtype):
        if rtype.startswith("%struct") and rtype.endswith("*"):
            return f"{res} = bitcast i8* null to {rtype}"
        if rtype.startswith("%struct"):
            return self._zero_struct_lines(res, rtype)
        if rtype.startswith("%union"):
            return f"{res} = select i1 false, {rtype} undef, {rtype} undef"
        if rtype.startswith("{"):
            # zero aggregate (list {i64,i64,T*} or dict {i64,K*,V*})
            inner = rtype[1:-1]
            parts = []
            depth = 0
            cur = []
            for ch in inner:
                if ch in "{[":
                    depth += 1
                elif ch in "]}":
                    depth -= 1
                if ch == "," and depth == 0:
                    parts.append("".join(cur).strip())
                    cur = []
                else:
                    cur.append(ch)
            if cur:
                parts.append("".join(cur).strip())
            if len(parts) == 3:
                f1 = "0" if parts[1] in ("i64", "i32", "i1") else "null"
                f2 = "0" if parts[2] in ("i64", "i32", "i1") else "null"
                v0 = f"{res}_z0"
                v1 = f"{res}_z1"
                return [
                    f"{v0} = insertvalue {rtype} undef, i64 0, 0",
                    f"{v1} = insertvalue {rtype} {v0}, {parts[1]} {f1}, 1",
                    f"{res} = insertvalue {rtype} {v1}, {parts[2]} {f2}, 2",
                ]
            return f"{res} = insertvalue {rtype} undef, i64 0, 0"
        if rtype in FLOAT_LLVM_TYPES:
            return f"{res} = fadd {rtype} 0.0, 0.0"
        if rtype == "i1":
            return f"{res} = xor i1 false, false"
        return f"{res} = add {rtype} 0, 0"

    def _emit_identity(self, res, src):
        src_type = self.to_llvm_type(src.type)
        src_op = self.operand(src, materialize=False)
        if src_type in FLOAT_LLVM_TYPES:
            return f"{res} = fadd {src_type} {src_op}, 0.0"
        if src_type == "i1":
            return f"{res} = xor i1 {src_op}, false"
        if src_type == "i8*" or (src_type.startswith("%struct") and src_type.endswith("*")):
            return f"{res} = getelementptr {src_type[:-1]}, {src_type} {src_op}, i32 0"
        if src_type.startswith("%struct"):
            ptr = f"{res}_ptr"
            return [
                f"{ptr} = alloca {src_type}",
                f"store {src_type} {src_op}, {src_type}* {ptr}",
                f"{res} = load {src_type}, {src_type}* {ptr}",
            ]
        if src_type.startswith("%union"):
            ptr = f"{res}_ptr"
            return [
                f"{ptr} = alloca {src_type}",
                f"store {src_type} {src_op}, {src_type}* {ptr}",
                f"{res} = load {src_type}, {src_type}* {ptr}",
            ]
        if src_type.startswith("{"):
            ptr = f"{res}_ptr"
            return [
                f"{ptr} = alloca {src_type}",
                f"store {src_type} {src_op}, {src_type}* {ptr}",
                f"{res} = load {src_type}, {src_type}* {ptr}",
            ]
        return f"{res} = add {src_type} {src_op}, 0"
    def _emit_unary(self, res, op, operand):
        src = self.operand(operand)
        src_type = self.to_llvm_type(operand.type)
        if src_type.startswith("%struct") or src_type.startswith("{") or src_type.startswith("%union"):
            raise compile_error(f"unary operator '{op}' is not supported for '{operand.type}'")
        if op == "neg":
            if src_type in FLOAT_LLVM_TYPES:
                return f"{res} = fsub {src_type} 0.0, {src}"
            if self.debug_mode and src_type in INT_LLVM_BITS:
                return self._emit_checked_neg(res, src, src_type, operand.type)
            return f"{res} = sub {src_type} 0, {src}"
        if op == "not":
            return f"{res} = xor i1 {src}, true"
        return f"; unknown unary {op}"

    def _emit_checked_neg(self, res, src, src_type, type_):
        self.used_c_runtime.add("exit")
        bad = f"{res.lstrip('%')}_negoof"
        ok = f"{res.lstrip('%')}_negok"
        if self._is_unsigned(type_):
            msg = "Error: Unsigned integer underflow in negation\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"Unary negate on {type_}")
            is_zero = f"{res}_iszero"
            return [
                f"{is_zero} = icmp eq {src_type} {src}, 0",
                f"br i1 {is_zero}, label %{ok}, label %{bad}",
                "",
                f"{bad}:",
                f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
                f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
                "  unreachable",
                "",
                f"{ok}:",
                f"{res} = sub {src_type} 0, {src}",
            ]
        width = INT_LLVM_BITS[src_type]
        min_val = -(1 << (width - 1))
        msg = "Error: Integer overflow in negation\n"
        msg_global = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1
        ctx = self._string_global(f"Unary negate on {type_}")
        is_min = f"{res}_ismin"
        return [
            f"{is_min} = icmp eq {src_type} {src}, {min_val}",
            f"br i1 {is_min}, label %{bad}, label %{ok}",
            "",
            f"{bad}:",
            f"  %{res.lstrip('%')}_emsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
            f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})",
            "  unreachable",
            "",
            f"{ok}:",
            f"{res} = sub {src_type} 0, {src}",
        ]
    def _emit_finite_check(self, res, rtype, ctx):
        self.used_c_runtime.add("exit")
        bad = f"{res.lstrip('%')}_nonfinite"
        ok = f"{res.lstrip('%')}_okfinite"
        msg = "Error: Non-finite float value (inf or NaN)\n"
        msg_global = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1
        is_nan = f"{res}_isnan"
        is_pinf = f"{res}_ispinf"
        is_ninf = f"{res}_isninf"
        bad1 = f"{res}_nonfin1"
        bad2 = f"{res}_nonfin2"
        return [
            f"{is_nan} = fcmp uno {rtype} {res}, 0.0",
            f"{is_pinf} = fcmp oeq {rtype} {res}, 0x7FF0000000000000",
            f"{is_ninf} = fcmp oeq {rtype} {res}, 0xFFF0000000000000",
            f"{bad1} = or i1 {is_nan}, {is_pinf}",
            f"{bad2} = or i1 {bad1}, {is_ninf}",
            f"br i1 {bad2}, label %{bad}, label %{ok}",
            "",
            f"{bad}:",
            f"  %{res.lstrip('%')}_femsg = getelementptr inbounds [{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0",
            f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_femsg, i8* {ctx})",
            "  unreachable",
            "",
            f"{ok}:",
        ]

    def _float_suffix(self, ltype):
        return {"half": "f16", "float": "f32", "double": "f64"}[ltype]


    def _emit_cmp(self, res, op, left, right):
        l = self.operand(left)
        r = self.operand(right)
        ltype = self.to_llvm_type(left.type)
        if ltype.startswith("%struct") or ltype.startswith("{") or ltype.startswith("%union"):
            raise compile_error(
                f"operator '{op}' is not supported for '{left.type}' and '{self._operand_type_name(right)}'"
            )
        if is_simd_type(left.type):
            if right.type != left.type:
                raise compile_error(
                    f"SIMD operands must have the same type, got "
                    f"'{left.type}' and '{right.type}'"
                )
            leaf = simd_leaf_type(left.type)
            leaf_llvm = self.to_llvm_type(leaf)
            leaf_float = leaf_llvm in FLOAT_LLVM_TYPES
            leaf_unsigned = self._is_unsigned(leaf)
            pred_map = {
                "cmp_lt": "olt" if leaf_float else ("ult" if leaf_unsigned else "slt"),
                "cmp_gt": "ogt" if leaf_float else ("ugt" if leaf_unsigned else "sgt"),
                "cmp_le": "ole" if leaf_float else ("ule" if leaf_unsigned else "sle"),
                "cmp_ge": "oge" if leaf_float else ("uge" if leaf_unsigned else "sge"),
                "cmp_eq": "oeq" if leaf_float else "eq",
                "cmp_ne": "une" if leaf_float else "ne",
            }
            pred = pred_map.get(op)
            if pred is None:
                raise compile_error(
                    f"comparison '{op}' is not supported for SIMD type '{left.type}'"
                )
            cmp_op = "fcmp" if leaf_float else "icmp"
            return f"{res} = {cmp_op} {pred} {ltype} {l}, {r}"
        if ltype == "i8*" and left.type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString") and right.type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            self.used_c_runtime.add("strcmp")
            seq = f"{res}_seq"
            lines = [f"{seq} = call i32 @strcmp(i8* {l}, i8* {r})"]
            pred_map = {
                "cmp_lt": "slt",
                "cmp_gt": "sgt",
                "cmp_le": "sle",
                "cmp_ge": "sge",
                "cmp_eq": "eq",
                "cmp_ne": "ne",
            }
            lines.append(f"{res} = icmp {pred_map[op]} i32 {seq}, 0")
            return lines
        is_float = ltype in FLOAT_LLVM_TYPES
        unsigned = self._is_unsigned(left.type)

        pred_map = {
            "cmp_lt": "olt" if is_float else ("ult" if unsigned else "slt"),
            "cmp_gt": "ogt" if is_float else ("ugt" if unsigned else "sgt"),
            "cmp_le": "ole" if is_float else ("ule" if unsigned else "sle"),
            "cmp_ge": "oge" if is_float else ("uge" if unsigned else "sge"),
            "cmp_eq": "oeq" if is_float else "eq",
            "cmp_ne": "une" if is_float else "ne",
        }
        pred = pred_map[op]
        if not is_float and ltype not in ("i1", "i8", "i16", "i32", "i64", "i128", "i256"):
            raise compile_error(f"Comparison '{op}' is not supported for LLVM type {ltype}")
        cmp_op = "fcmp" if is_float else "icmp"
        return f"{res} = {cmp_op} {pred} {ltype} {l}, {r}"
    def _emit_call(self, res, instr):
        fname = instr.args[0]
        if fname == "__threadon_py_method_call":
            self.used_c_runtime.add("__threadon_py_method_call")
        if fname == "python_eval_python_with_vars":
            self.used_c_runtime.add("python_eval_python_with_vars")
        if fname == "python_eval_python_with_handles":
            self.used_c_runtime.add("python_eval_python_with_handles")
        if fname == "python_eval_python_string":
            self.used_c_runtime.add("python_eval_python_string")
        if fname == "python_eval_python_string_with_handles":
            self.used_c_runtime.add("python_eval_python_string_with_handles")
        if fname == "__threadon_box_int":
            self.used_c_runtime.add("__threadon_box_int")
        if fname == "__threadon_box_float":
            self.used_c_runtime.add("__threadon_box_float")
        if fname == "__threadon_box_bool":
            self.used_c_runtime.add("__threadon_box_bool")
        if fname == "__threadon_box_string":
            self.used_c_runtime.add("__threadon_box_string")
        if fname == "__threadon_box_empty_list":
            self.used_c_runtime.add("__threadon_box_empty_list")
        if fname == "__threadon_box_empty_dict":
            self.used_c_runtime.add("__threadon_box_empty_dict")
        if fname == "__threadon_box_list_from_handles":
            self.used_c_runtime.add("__threadon_box_list_from_handles")
        if fname == "__threadon_box_dict_from_handles":
            self.used_c_runtime.add("__threadon_box_dict_from_handles")
        if fname == "__threadon_box_list_from_struct":
            self.used_c_runtime.add("__threadon_box_list_from_struct")
        if fname == "__threadon_box_dict_from_struct":
            self.used_c_runtime.add("__threadon_box_dict_from_struct")
        if fname in BUILTIN_SIGS or fname.startswith("list."):
            return self._emit_builtin(res, fname, instr.args[1:])
        args = instr.args[1:]
        arg_strs = []
        prefix_lines = []
        native_info = self.native_symbols.get(fname)
        dict_ret = native_info and native_info[1].startswith("Dict[")
        for i, a in enumerate(args):
            atype = self.to_llvm_type(a.type)
            aval = self.operand(a)
            if native_info and a.type.startswith("Dict["):
                ptr_t = f"{atype}*"
                ptr = f"{aval}_dptr"
                prefix_lines.append(f"  {ptr} = alloca {atype}")
                prefix_lines.append(f"  store {atype} {aval}, {atype}* {ptr}")
                arg_strs.append(f"{ptr_t} {ptr}")
            else:
                arg_strs.append(f"{atype} {aval}")
        if dict_ret:
            ret_llvm = self.to_llvm_type(native_info[1])
            sret_ptr = f"{res}_sret"
            prefix_lines.append(f"  {sret_ptr} = alloca {ret_llvm}")
            arg_strs.append(f"{ret_llvm}* {sret_ptr}")
        args_str = ", ".join(arg_strs)
        real_fname = native_info[0] if native_info else fname
        if dict_ret:
            call = f"call void @{real_fname}({args_str})"
            load = f"{res} = load {self.to_llvm_type(native_info[1])}, {self.to_llvm_type(native_info[1])}* {sret_ptr}"
            return prefix_lines + [call, load] if prefix_lines else [call, load]
        if native_info:
            real_fname = native_info[0]
        if instr.result is None or instr.result.type == "NoneType":
            call = f"call void @{real_fname}({args_str})"
            if res is None:
                return prefix_lines + [call] if prefix_lines else call
            return prefix_lines + [call, f"{res} = add i8 0, 0"]
        ret_type = self.to_llvm_type(instr.result.type)
        line = f"{res} = call {ret_type} @{real_fname}({args_str})"
        return prefix_lines + [line] if prefix_lines else line

    def _emit_builtin(self, res, fname, args):
        if fname.startswith("list."):
            fname = fname[len("list."):]
        if fname == "print":
            return self._emit_print(res, args)
        if fname == "input":
            return self._emit_input(res, args[0])
        if fname == "len":
            return self._emit_len(res, args[0])
        if fname == "dict_key":
            return self._emit_dict_key(res, args)
        if fname == "chr":
            return self._emit_chr(res, args[0])
        if fname == "collect":
            self.used_gc = True
            return "call void @__threadon_gc_collect()"
        if fname == "append":
            return self._emit_list_append(res, args)
        if fname == "pop":
            return self._emit_list_pop(res, args)
        if fname == "insert":
            return self._emit_list_insert(res, args)
        if fname == "remove":
            return self._emit_list_remove(res, args)
        if fname == "reserve":
            return self._emit_list_reserve(res, args)
        if fname == "with_capacity":
            return self._emit_list_with_capacity(res, args)

        return f"; unknown builtin {fname}"

    def _emit_len(self, res, obj):
        obj_type = obj.type
        if obj_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            self.used_c_runtime.add("strlen")
            obj_op = self.operand(obj)
            return [f"{res} = call i64 @strlen(i8* {obj_op})"]
        if is_simd_type(obj_type):
            _, count = simd_elem_and_size(obj_type)
            return [f"{res} = add i64 0, {count}"]
        obj_llvm = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        return [f"{res} = extractvalue {obj_llvm} {obj_op}, 0"]

    def _emit_chr(self, res, code):
        self.used_gc = True
        code_llvm = self.to_llvm_type(code.type)
        cv = self.operand(code)
        b = f"{res}_b"
        t = f"{res}_t"
        return [
            f"{res} = call i8* @__threadon_gc_alloc(i64 2, i64 0)",
            f"{b} = trunc {code_llvm} {cv} to i8",
            f"store i8 {b}, i8* {res}",
            f"{t} = getelementptr i8, i8* {res}, i64 1",
            f"store i8 0, i8* {t}",
        ]

    def _emit_dict_key(self, res, args):
        obj, idx = args
        key_type, _ = self._parse_dict_kv_types(obj.type)
        key_llvm = self.to_llvm_type(key_type)
        dict_llvm = self.to_llvm_type(obj.type)
        obj_op = self.operand(obj)
        idx_op = self.operand(idx)
        keys = f"{res}_keys"
        gep = f"{res}_gep"
        lines = [
            f"{keys} = extractvalue {dict_llvm} {obj_op}, 1",
            f"{gep} = getelementptr {key_llvm}, {key_llvm}* {keys}, i64 {idx_op}",
            f"{res} = load {key_llvm}, {key_llvm}* {gep}",
        ]
        return lines

    def _emit_print(self, res, args):
        self.used_c_runtime.add("printf")
        if any(is_union_type(a.type) for a in args):
            return self._emit_union_print(res, args)

        specs = []
        call_args = []
        lines = []
        for i, arg in enumerate(args):
            spec, call_arg = self._print_arg_lines(res, arg, i, lines)
            specs.append(spec)
            call_args.append(call_arg)

        fmt = " ".join(specs) + "\n"
        fmt_global = self._string_global(fmt)
        size = len(fmt.encode("utf-8")) + 1
        ptr = f"{res}_fmt"
        lines.append(
            f"{ptr} = getelementptr inbounds "
            f"[{size} x i8], [{size} x i8]* {fmt_global}, i64 0, i64 0"
        )
        arg_str = ", " + ", ".join(call_args) if call_args else ""
        lines.append(f"call i32 (i8*, ...) @printf(i8* {ptr}{arg_str})")
        return lines

    def _print_arg_lines(self, res, arg, i, lines):
        atype = self.to_llvm_type(arg.type)
        val = self.operand(arg)
        unsigned = self._is_unsigned(arg.type)

        if arg.type == "NoneType":
            none_global = self._string_global("None")
            ptr = f"{res}_none{i}"
            lines.append(f"{ptr} = getelementptr inbounds [5 x i8], [5 x i8]* {none_global}, i64 0, i64 0")
            spec = "%s"
            return spec, f"i8* {ptr}"
        if arg.type == "Bool":
            true_global = self._string_global("True")
            false_global = self._string_global("False")

            true_ptr = f"{res}_true{i}"
            false_ptr = f"{res}_false{i}"

            lines.append(
                f"{true_ptr} = getelementptr inbounds [5 x i8], [5 x i8]* {true_global}, i64 0, i64 0"
            )
            lines.append(
                f"{false_ptr} = getelementptr inbounds [6 x i8], [6 x i8]* {false_global}, i64 0, i64 0"
            )

            cmp = f"{res}_bcmp{i}"
            lines.append(f"{cmp} = icmp ne i1 {val}, 0")

            sel = f"{res}_bsel{i}"
            lines.append(
                f"{sel} = select i1 {cmp}, i8* {true_ptr}, i8* {false_ptr}"
            )

            return "%s", f"i8* {sel}"
        if is_simd_type(arg.type):
            tag = re.sub(r"[^A-Za-z0-9]", "_", arg.type)
            self.used_simd_print.add(arg.type)
            tmp = f"{res}_simd{i}"
            lines.append(
                f"{tmp} = call i8* @__threadon_simd_str_{tag}({atype} {val})"
            )
            return "%s", f"i8* {tmp}"
        if atype in ("i8", "i16", "i32", "i64"):
            if atype == "i64":
                spec = "%llu" if unsigned else "%lld"
                return spec, f"i64 {val}"
            spec = "%u" if unsigned else "%d"
            if atype != "i32":
                ext = f"{res}_ext{i}"
                lines.append(f"{ext} = {'zext' if unsigned else 'sext'} {atype} {val} to i32")
                val = ext
            return spec, f"i32 {val}"
        if atype == "i256":
            self.used_bigint_helpers.add("u256" if unsigned else "i256")
            helper = "__threadon_to_string_u256" if unsigned else "__threadon_to_string_i256"
            buf = f"{res}_b{i}"
            ptr = f"{res}_p{i}"
            tmp = f"{res}_s{i}"
            lines.append(f"{buf} = alloca [256 x i8], align 8")
            lines.append(f"{ptr} = getelementptr [256 x i8], [256 x i8]* {buf}, i64 0, i64 0")
            lines.append(f"{tmp} = call i8* @{helper}(i256 {val}, i8* {ptr})")
            return "%s", f"i8* {tmp}"
        if atype == "i1":
            btmp = f"{res}_b{i}"
            lines.append(f"{btmp} = zext i1 {val} to i32")
            return "%d", f"i32 {btmp}"
        if atype == "i8*":
            return "%s", f"i8* {val}"
        if atype in ("half", "float"):
            ext = f"{res}_fext{i}"
            lines.append(f"{ext} = fpext {atype} {val} to double")
            return "%f", f"double {ext}"
        if atype == "double":
            return "%f", f"double {val}"
        if isinstance(arg.type, str) and arg.type.startswith("List["):
            elem_t = arg.type[5:-1]
            tag = re.sub(r"[^A-Za-z0-9]", "_", elem_t)
            self.used_list_print.add(elem_t)
            tmp = f"{res}_list{i}"
            lines.append(
                f"{tmp} = call i8* @__threadon_list_str_{tag}({atype} {val})"
            )
            return "%s", f"i8* {tmp}"
        if isinstance(arg.type, str) and arg.type.startswith("Dict["):
            inner = arg.type[5:-1]
            tag = re.sub(r"[^A-Za-z0-9]", "_", inner)
            self.used_dict_print.add(inner)
            tmp = f"{res}_dict{i}"
            lines.append(
                f"{tmp} = call i8* @__threadon_dict_str_{tag}({atype} {val})"
            )
            return "%s", f"i8* {tmp}"
        if atype.startswith("%struct."):
            str_func = self._class_str_function(arg.type)
            if str_func:
                stmp = f"{res}_str{i}"
                owner = str_func.rsplit(".", 1)[0]
                if owner != arg.type:
                    owner_llvm = self.to_llvm_type(owner)
                    sub_counter = [0]

                    def mk_up(base):
                        sub_counter[0] += 1
                        return f"{res}_{base}{i}_{sub_counter[0]}"

                    upv = self._upcast_struct(lines, val, arg.type, owner, mk_up)
                    lines.append(
                        f"{stmp} = call i8* @{str_func}({owner_llvm} {upv})"
                    )
                else:
                    lines.append(
                        f"{stmp} = call i8* @{str_func}({atype} {val})"
                    )
            else:
                tag = re.sub(r"[^A-Za-z0-9]", "_", arg.type)
                self.used_struct_print.add(arg.type)
                stmp = f"{res}_st{i}"
                lines.append(
                    f"{stmp} = call i8* @__threadon_struct_str_{tag}({atype} {val})"
                )
            return "%s", f"i8* {stmp}"
        raise compile_error(f"print: unsupported type {atype}")

    def _emit_union_print(self, res, args):
        base = res.lstrip("%")
        self.used_c_runtime.add("printf")
        lines = []

        merge = f"%{base}_merge"

        union_args = []
        for i, arg in enumerate(args):
            if is_union_type(arg.type):
                uty = self.to_llvm_type(arg.type)
                val = self.operand(arg)
                tag = f"%{base}_tag{i}"
                lines.append(f"{tag} = extractvalue {uty} {val}, 0")
                union_args.append((i, tag, uty, val, union_members(arg.type)))

        def recurse(depth, selections, out):
            if depth >= len(union_args):
                sub_lines = []
                sub_specs = []
                sub_call = []
                pr_base = self._fresh_reg("pr")
                for k, arg in enumerate(selections):
                    spec, call_arg = self._print_arg_lines(pr_base, arg, k, sub_lines)
                    sub_specs.append(spec)
                    sub_call.append(call_arg)
                out.extend(sub_lines)
                fmt = " ".join(sub_specs) + "\n"
                fmt_global = self._string_global(fmt)
                size = len(fmt.encode("utf-8")) + 1
                ptr = self._fresh_reg("fmt")
                out.append(f"{ptr} = getelementptr inbounds [{size} x i8], [{size} x i8]* {fmt_global}, i64 0, i64 0")
                arg_str = ", " + ", ".join(sub_call) if sub_call else ""
                out.append(f"call i32 (i8*, ...) @printf(i8* {ptr}{arg_str})")
                out.append(f"br label {merge}")
                return
            arg_idx, tag, uty, val, members = union_args[depth]
            defl = self._fresh_label("udef")
            out.append("")
            out.append(f"switch i8 {tag}, label %{defl} [")
            labels = []
            for j in range(len(members)):
                lab = self._fresh_label("un")
                labels.append(lab)
                out.append(f"  i8 {j}, label %{lab}")
            out.append("]")
            out.append("")
            out.append(f"{defl}:")
            out.append(f"  unreachable")
            for j, m in enumerate(members):
                out.append("")
                out.append(f"{labels[j]}:")
                mty = self.to_llvm_type(m)
                vr = self._fresh_reg("mv")
                out.append(f"  {vr} = extractvalue {uty} {val}, {j + 1}")
                next_selections = list(selections)
                next_selections[arg_idx] = SSAValue(vr, m)
                recurse(depth + 1, next_selections, out)

        recurse(0, list(args), lines)

        lines.append("")
        lines.append(f"{base}_merge:")
        return lines

    def _class_str_function(self, tname):
        cls = tname
        seen = set()
        while cls is not None and cls not in seen:
            seen.add(cls)
            candidate = f"{cls}.__str__"
            if candidate in self.func_name_set:
                return candidate
            cls = self.module.class_bases.get(cls)
        return None

    def _emit_struct_string_lines(self, out, tname, value, fresh, indent="  "):
        """Return an i8* string for a struct, honouring a custom ``__str__``."""
        res = fresh("cstr")
        llvm = self.to_llvm_type(tname)
        str_func = self._class_str_function(tname)
        if str_func is not None:
            owner = str_func.rsplit(".", 1)[0]
            if owner != tname:
                owner_llvm = self.to_llvm_type(owner)
                upv = self._upcast_struct(out, value, tname, owner, fresh)
                out.append(
                    f"{indent}{res} = call i8* @{str_func}({owner_llvm} {upv})"
                )
            else:
                out.append(
                    f"{indent}{res} = call i8* @{str_func}({llvm} {value})"
                )
            return res

        tag = re.sub(r"[^A-Za-z0-9]", "_", tname)
        self.used_struct_print.add(tname)
        out.append(
            f"{indent}{res} = call i8* @__threadon_struct_str_{tag}({llvm} {value})"
        )
        return res

    def _upcast_struct(self, lines, value, src_type, dst_type, fresh):
        if src_type == dst_type:
            return value
        src_llvm = self.to_llvm_type(src_type)
        dst_llvm = self.to_llvm_type(dst_type)
        built = None
        for fname, ftype in self.module.types[dst_type].items():
            fv = fresh("uv")
            idx = self.struct_field_indices[src_type][fname]
            lines.append(f"  {fv} = extractvalue {src_llvm} {value}, {idx}")
            fllvm = self.to_llvm_type(ftype)
            if built is None:
                built = fresh("us")
                lines.append(f"  {built} = insertvalue {dst_llvm} undef, {fllvm} {fv}, {idx}")
            else:
                newb = fresh("us")
                lines.append(f"  {newb} = insertvalue {dst_llvm} {built}, {fllvm} {fv}, {idx}")
                built = newb
        return built

    def _emit_struct_str_helper(self, tname):
        fields = self.module.types[tname]
        struct_llvm = self.to_llvm_type(tname)
        tag = re.sub(r"[^A-Za-z0-9]", "_", tname)
        buf_size = 4096

        self.used_c_runtime.update(["snprintf", "strlen"])
        self.used_gc = True

        out = []
        out.append(f"define i8* @__threadon_struct_str_{tag}({struct_llvm} %v) {{")
        out.append("entry:")
        out.append(f"  %buf = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)")
        out.append("  %bufp = getelementptr i8, i8* %buf, i64 0")

        tmp = 0

        def fresh(base):
            nonlocal tmp
            tmp += 1
            return f"%{base}{tmp}"

        def ptr_and_remaining():
            off = fresh("fp")
            ptr = fresh("pp")
            rem = fresh("rm")
            out.append(f"  {off} = call i64 @strlen(i8* %bufp)")
            out.append(f"  {ptr} = getelementptr i8, i8* %bufp, i64 {off}")
            self._emit_remaining_size(out, "  ", buf_size, off, rem)
            return ptr, rem

        f_open = self._string_global("{")
        f_close = self._string_global("}")
        f_sep = self._string_global(", ")

        cop = fresh("cop")
        out.append(f"  {cop} = getelementptr inbounds [2 x i8], [2 x i8]* {f_open}, i64 0, i64 0")
        c0 = fresh("c")
        out.append(f"  {c0} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %bufp, i64 {buf_size}, i8* {cop})")

        idx = self.struct_field_indices[tname]
        for fi, (fname, ftype) in enumerate(fields.items()):
            pp, pr = ptr_and_remaining()
            if fi > 0:
                sp = fresh("sp")
                out.append(f"  {sp} = getelementptr inbounds [3 x i8], [3 x i8]* {f_sep}, i64 0, i64 0")
                cs = fresh("c")
                out.append(f"  {cs} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {pp}, i64 {pr}, i8* {sp})")
                pp, pr = ptr_and_remaining()
            nf = self._string_global(f"{fname}: ")
            cn = fresh("c")
            out.append(f"  {cn} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {pp}, i64 {pr}, i8* {nf})")
            fv = fresh("fv")
            out.append(f"  {fv} = extractvalue {struct_llvm} %v, {idx[fname]}")
            pv, vr = ptr_and_remaining()
            self._emit_snprintf_value(out, buf_size, vr, ftype, fv, pv, fresh)

        pc, cr = ptr_and_remaining()
        cc = fresh("c")
        out.append(f"  {cc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {pc}, i64 {cr}, i8* {f_close})")
        out.append("  ret i8* %bufp")
        out.append("}")
        self.out.extend(out)

    def _emit_snprintf_value(self, out, buf_size, size, ftype, value, ptr, fresh):
        f_str = self._string_global("%s")
        f_d = self._string_global("%d")
        f_u = self._string_global("%u")
        f_lld = self._string_global("%lld")
        f_llu = self._string_global("%llu")
        f_float = self._string_global("%f")
        f_llvm = self.to_llvm_type(ftype)

        if ftype == "NoneType":
            none_g = self._string_global("None")
            np = fresh("np")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {np} = getelementptr inbounds [5 x i8], [5 x i8]* {none_g}, i64 0, i64 0")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {np})")
        elif f_llvm in ("i8", "i16", "i32"):
            unsigned = self._is_unsigned(ftype)
            fg = f_u if unsigned else f_d
            ff = fresh("f")
            fc = fresh("c")
            if f_llvm == "i32":
                out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {fg}, i64 0, i64 0")
                out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, {f_llvm} {value})")
            else:
                ext = "zext" if unsigned else "sext"
                ve = fresh("ve")
                out.append(f"  {ve} = {ext} {f_llvm} {value} to i32")
                out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {fg}, i64 0, i64 0")
                out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i32 {ve})")
        elif f_llvm == "i64":
            unsigned = self._is_unsigned(ftype)
            fg = f_llu if unsigned else f_lld
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {ff} = getelementptr inbounds [5 x i8], [5 x i8]* {fg}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i64 {value})")
        elif f_llvm == "i256":
            unsigned = self._is_unsigned(ftype)
            self.used_bigint_helpers.add("u256" if unsigned else "i256")
            helper = "__threadon_to_string_u256" if unsigned else "__threadon_to_string_i256"
            eb = fresh("eb")
            ep = fresh("ep")
            es = fresh("es")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {eb} = alloca [256 x i8], align 8")
            out.append(f"  {ep} = getelementptr [256 x i8], [256 x i8]* {eb}, i64 0, i64 0")
            out.append(f"  {es} = call i8* @{helper}(i256 {value}, i8* {ep})")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {es})")
        elif f_llvm in ("half", "float"):
            ve = fresh("ve")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {ve} = fpext {f_llvm} {value} to double")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_float}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, double {ve})")
        elif f_llvm == "double":
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_float}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, double {value})")
        elif f_llvm == "i1":
            ttrue = self._string_global("true")
            tfalse = self._string_global("false")
            tpt = fresh("tpt")
            tpf = fresh("tpf")
            tsel = fresh("tsel")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {tpt} = getelementptr inbounds [5 x i8], [5 x i8]* {ttrue}, i64 0, i64 0")
            out.append(f"  {tpf} = getelementptr inbounds [6 x i8], [6 x i8]* {tfalse}, i64 0, i64 0")
            out.append(f"  {tsel} = select i1 {value}, i8* {tpt}, i8* {tpf}")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {tsel})")
        elif f_llvm == "i8*":
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {value})")
        elif isinstance(ftype, str) and ftype.startswith("List["):
            inner_elem = ftype[5:-1]
            inner_tag = re.sub(r"[^A-Za-z0-9]", "_", inner_elem)
            self.used_list_print.add(inner_elem)
            es = fresh("es")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {es} = call i8* @__threadon_list_str_{inner_tag}({f_llvm} {value})")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {es})")
        elif isinstance(ftype, str) and ftype.startswith("Dict["):
            inner_kv = ftype[5:-1]
            inner_tag = re.sub(r"[^A-Za-z0-9]", "_", inner_kv)
            self.used_dict_print.add(inner_kv)
            es = fresh("es")
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {es} = call i8* @__threadon_dict_str_{inner_tag}({f_llvm} {value})")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {es})")
        elif f_llvm.startswith("%struct."):
            es = self._emit_struct_string_lines(out, ftype, value, fresh)
            ff = fresh("f")
            fc = fresh("c")
            out.append(f"  {ff} = getelementptr inbounds [3 x i8], [3 x i8]* {f_str}, i64 0, i64 0")
            out.append(f"  {fc} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {ptr}, i64 {size}, i8* {ff}, i8* {es})")
        else:
            raise compile_error(f"struct print: unsupported field type '{ftype}'")

    def _emit_input(self, res, arg):
        self.used_c_runtime.update(["printf", "fflush", "fgets", "strcspn"])
        self.used_c_runtime.add("input_helper")
        return f"{res} = call i8* @__threadon_input(i8* {self.operand(arg)})"

    def _emit_input_helper(self):
        buf_size = 1024
        self.used_gc = True
        pfmt = self._string_global("%s")
        psize = len(b"%s") + 1
        nl = "\n"
        nl_global = self._string_global(nl)
        nl_size = len(nl.encode("utf-8")) + 1
        self.out.append("define i8* @__threadon_input(i8* %prompt) {")
        self.out.append("entry:")
        self.out.append(
            f"  %pfmt = getelementptr inbounds "
            f"[{psize} x i8], [{psize} x i8]* {pfmt}, i64 0, i64 0"
        )
        self.out.append("  call i32 (i8*, ...) @printf(i8* %pfmt, i8* %prompt)")
        self.out.append("  %so = load i8*, i8** @stdout")
        self.out.append("  %fl = call i32 @fflush(i8* %so)")
        self.out.append(f"  %buf = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)")
        self.out.append("  %si = load i8*, i8** @stdin")
        self.out.append(f"  %n = call i8* @fgets(i8* %buf, i32 {buf_size}, i8* %si)")
        self.out.append("  %ok = icmp ne i8* %n, null")
        self.out.append("  br i1 %ok, label %read_ok, label %read_eof")
        self.out.append("read_eof:")
        self.out.append("  store i8 0, i8* %buf")
        self.out.append("  br label %read_ok")
        self.out.append("read_ok:")
        self.out.append(
            f"  %nl = getelementptr inbounds "
            f"[{nl_size} x i8], [{nl_size} x i8]* {nl_global}, i64 0, i64 0"
        )
        self.out.append("  %off = call i64 @strcspn(i8* %buf, i8* %nl)")
        self.out.append("  %end = getelementptr i8, i8* %buf, i64 %off")
        self.out.append("  store i8 0, i8* %end")
        self.out.append("  ret i8* %buf")
        self.out.append("}")
        self.out.append("")

    def _const_literal(self, value, var_type):
        """Return LLVM constant representation for a literal value."""
        if var_type == "Bool":
            return "true" if value else "false"
        if var_type in (
            "Int8", "Int16", "Int32", "Int64", "Int256",
            "UInt8", "UInt16", "UInt32", "UInt64", "UInt256",
        ):
            return str(value)
        if var_type in ("Float16", "Float32", "Float64"):
            s = str(value)
            if "." not in s and "e" not in s and "E" not in s:
                s += ".0"
            return s
        if var_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            raise NotImplementedError("String globals not yet supported")
        return "zeroinitializer"

    def _emit_bigint_helpers(self):
        kinds = set(self.used_bigint_helpers)
        if "i256" in kinds:
            kinds.add("u256")
        for kind in sorted(kinds):
            if kind == "u256":
                self._emit_to_string_u256()
            elif kind == "i256":
                self._emit_to_string_i256()
            self.out.append("")

        if "parse_u256" in kinds:
            self._emit_parse_256_helper(signed=False)
            self.out.append("")
        if "parse_i256" in kinds:
            self._emit_parse_256_helper(signed=True)
            self.out.append("")

        for width, unsigned in sorted(self.used_checked_pow_widths):
            self._emit_pow_helper_checked(width, unsigned)
            self.out.append("")

        for width in sorted(self.used_pow_widths):
            self._emit_pow_helper(width)

    def _emit_pow_helper(self, width):
        """Emit the wrapping integer power helper used outside debug mode."""
        t = f"i{width}"
        self.out.append(f"define {t} @__threadon_pow_i{width}({t} %base, {t} %exp) {{")
        self.out.append("entry:")
        self.out.append(f"  %res = alloca {t}")
        self.out.append(f"  store {t} 1, {t}* %res")
        self.out.append(f"  %cnt = alloca {t}")
        self.out.append(f"  store {t} 0, {t}* %cnt")
        self.out.append("  br label %loop")
        self.out.append("loop:")
        self.out.append(f"  %c = load {t}, {t}* %cnt")
        self.out.append(f"  %go = icmp ult {t} %c, %exp")
        self.out.append("  br i1 %go, label %body, label %done")
        self.out.append("body:")
        self.out.append(f"  %r = load {t}, {t}* %res")
        self.out.append(f"  %next = mul {t} %r, %base")
        self.out.append(f"  store {t} %next, {t}* %res")
        self.out.append(f"  %inc = add {t} %c, 1")
        self.out.append(f"  store {t} %inc, {t}* %cnt")
        self.out.append("  br label %loop")
        self.out.append("done:")
        self.out.append(f"  %final = load {t}, {t}* %res")
        self.out.append(f"  ret {t} %final")
        self.out.append("}")
        self.out.append("")

    def _emit_to_string_u256(self):
        self.out.append("define i8* @__threadon_to_string_u256(i256 %v, i8* %buf) {")
        self.out.append("entry:")
        self.out.append("  %end = getelementptr i8, i8* %buf, i64 255")
        self.out.append("  store i8 0, i8* %end")
        self.out.append("  %idx0 = getelementptr i8, i8* %end, i64 -1")
        self.out.append("  %iszero = icmp eq i256 %v, 0")
        self.out.append("  br i1 %iszero, label %zero, label %loop")
        self.out.append("zero:")
        self.out.append("  store i8 48, i8* %idx0")
        self.out.append("  ret i8* %idx0")
        self.out.append("loop:")
        self.out.append("  %vphi = phi i256 [ %v, %entry ], [ %q, %cont ]")
        self.out.append("  %iphi = phi i8* [ %idx0, %entry ], [ %p, %cont ]")
        self.out.append("  %r = urem i256 %vphi, 10")
        self.out.append("  %rt = trunc i256 %r to i8")
        self.out.append("  %d = add i8 48, %rt")
        self.out.append("  store i8 %d, i8* %iphi")
        self.out.append("  %q = udiv i256 %vphi, 10")
        self.out.append("  %qd = icmp eq i256 %q, 0")
        self.out.append("  br i1 %qd, label %done, label %cont")
        self.out.append("cont:")
        self.out.append("  %p = getelementptr i8, i8* %iphi, i64 -1")
        self.out.append("  br label %loop")
        self.out.append("done:")
        self.out.append("  ret i8* %iphi")
        self.out.append("}")

    def _emit_to_string_i256(self):
        self.out.append("define i8* @__threadon_to_string_i256(i256 %v, i8* %buf) {")
        self.out.append("entry:")
        self.out.append("  %neg = icmp slt i256 %v, 0")
        self.out.append("  %negv = sub i256 0, %v")
        self.out.append("  %abs = select i1 %neg, i256 %negv, i256 %v")
        self.out.append("  %s = call i8* @__threadon_to_string_u256(i256 %abs, i8* %buf)")
        self.out.append("  br i1 %neg, label %dash, label %body")
        self.out.append("dash:")
        self.out.append("  %dp = getelementptr i8, i8* %s, i64 -1")
        self.out.append("  store i8 45, i8* %dp")
        self.out.append("  ret i8* %dp")
        self.out.append("body:")
        self.out.append("  ret i8* %s")
        self.out.append("}")
    def _emit_parse_256_helper(self, signed):
        """Emit a strict decimal parser returning ``{i256, i1}``.

        The flag is true only when the whole string was a valid decimal value
        that fits the target width.  Debug casts branch on it; normal casts use
        the wrapped numeric result.
        """
        name = "__threadon_parse_i256" if signed else "__threadon_parse_u256"
        max_ext = str((1 << 256) - 1)
        max_mag = str((1 << 255) - 1)
        prefix = [
            f"define {{i256, i1}} @{name}(i8* %s) {{",
            "entry:",
            "  %cur = alloca i8*",
            "  %acc = alloca i256",
            "  store i256 0, i256* %acc",
            "  %ok = alloca i1",
            "  store i1 true, i1* %ok",
            "  %seen = alloca i1",
            "  store i1 false, i1* %seen",
        ]
        if signed:
            prefix.extend([
                "  %neg = alloca i1",
                "  %first = load i8, i8* %s",
                "  %minus = icmp eq i8 %first, 45",
                "  %plus = icmp eq i8 %first, 43",
                "  %hassign = or i1 %minus, %plus",
                "  br i1 %hassign, label %skip_sign, label %no_sign",
                "",
                "skip_sign:",
                "  store i1 %minus, i1* %neg",
                "  %adv = getelementptr i8, i8* %s, i64 1",
                "  store i8* %adv, i8** %cur",
                "  br label %loop",
                "",
                "no_sign:",
                "  store i1 false, i1* %neg",
                "  store i8* %s, i8** %cur",
                "  br label %loop",
            ])
        else:
            prefix.extend([
                "  %first = load i8, i8* %s",
                "  %plus = icmp eq i8 %first, 43",
                "  br i1 %plus, label %skip_sign, label %no_sign",
                "",
                "skip_sign:",
                "  %adv = getelementptr i8, i8* %s, i64 1",
                "  store i8* %adv, i8** %cur",
                "  br label %loop",
                "",
                "no_sign:",
                "  store i8* %s, i8** %cur",
                "  br label %loop",
            ])
        body = [
            "",
            "loop:",
            "  %p = load i8*, i8** %cur",
            "  %c = load i8, i8* %p",
            "  %isend = icmp eq i8 %c, 0",
            "  br i1 %isend, label %done, label %digit",
            "",
            "digit:",
            "  %ge = icmp uge i8 %c, 48",
            "  %le = icmp ule i8 %c, 57",
            "  %isdigit = and i1 %ge, %le",
            "  %ok_old = load i1, i1* %ok",
            "  %ok_digit = and i1 %ok_old, %isdigit",
            "  store i1 true, i1* %seen",
            "  %d8 = sub i8 %c, 48",
            "  %d512 = zext i8 %d8 to i512",
            "  %a256 = load i256, i256* %acc",
            "  %a512 = zext i256 %a256 to i512",
            "  %ten = mul i512 %a512, 10",
            "  %next512 = add i512 %ten, %d512",
            f"  %over = icmp ugt i512 %next512, {max_ext}",
            "  %notover = xor i1 %over, true",
            "  %ok_next = and i1 %ok_digit, %notover",
            "  store i1 %ok_next, i1* %ok",
            "  %next256 = trunc i512 %next512 to i256",
            "  store i256 %next256, i256* %acc",
            "  %pnext = getelementptr i8, i8* %p, i64 1",
            "  store i8* %pnext, i8** %cur",
            "  br label %loop",
            "",
            "done:",
            "  %ok_final0 = load i1, i1* %ok",
            "  %seen_final = load i1, i1* %seen",
            "  %ok_final1 = and i1 %ok_final0, %seen_final",
            "  %a_final = load i256, i256* %acc",
        ]
        if signed:
            neg_mag = str(1 << 255)
            body.extend([
                f"  %posmax = icmp ugt i256 %a_final, {max_mag}",
                f"  %negmax = icmp ugt i256 %a_final, {neg_mag}",
                "  %neg_final = load i1, i1* %neg",
                "  %notneg = xor i1 %neg_final, true",
                "  %badpos = and i1 %posmax, %notneg",
                "  %badneg = and i1 %negmax, %neg_final",
                "  %badmag = or i1 %badpos, %badneg",
                "  %inrange = xor i1 %badmag, true",
                "  %ok_final = and i1 %ok_final1, %inrange",
                "  %negv = sub i256 0, %a_final",
                "  %value = select i1 %neg_final, i256 %negv, i256 %a_final",
            ])
        else:
            body.extend([
                "  %ok_final = add i1 %ok_final1, false",
                "  %value = add i256 %a_final, 0",
            ])
        body.extend([
            "  %r0 = insertvalue {i256, i1} undef, i256 %value, 0",
            "  %r1 = insertvalue {i256, i1} %r0, i1 %ok_final, 1",
            "  ret {i256, i1} %r1",
            "}",
        ])
        self.out.extend(prefix + body)

    def _emit_pow_helper_checked(self, width, unsigned):
        t = f"i{width}"
        ext = "zext" if unsigned else "sext"
        sign = "u" if unsigned else "i"
        self.out.append(f"define {t} @__threadon_pow_{sign}{width}_checked({t} %base, {t} %exp) {{")
        self.out.append("entry:")
        self.out.append(f"  %res = alloca {t}")
        self.out.append(f"  store {t} 1, {t}* %res")
        self.out.append(f"  %cnt = alloca {t}")
        self.out.append(f"  store {t} 0, {t}* %cnt")
        self.out.append("  br label %loop")
        self.out.append("loop:")
        self.out.append(f"  %c = load {t}, {t}* %cnt")
        self.out.append(f"  %cmp = icmp ult {t} %c, %exp")
        self.out.append("  br i1 %cmp, label %body, label %done")
        self.out.append("body:")
        self.out.append(f"  %r0 = load {t}, {t}* %res")
        if width == 256:
            self.out.append(f"  %re = {ext} {t} %r0 to i512")
            self.out.append(f"  %be = {ext} {t} %base to i512")
            self.out.append("  %pe = mul i512 %re, %be")
            self.out.append(f"  %ovf_val = trunc i512 %pe to {t}")
            self.out.append(f"  %pte = {ext} {t} %ovf_val to i512")
            self.out.append("  %ovf_bit = icmp ne i512 %pe, %pte")
        else:
            self.out.append(f"  %ovf_res = call {{{t}, i1}} @llvm.{'umul' if unsigned else 'smul'}.with.overflow.{t}({t} %r0, {t} %base)")
            self.out.append(f"  %ovf_val = extractvalue {{{t}, i1}} %ovf_res, 0")
            self.out.append(f"  %ovf_bit = extractvalue {{{t}, i1}} %ovf_res, 1")
        self.out.append("  br i1 %ovf_bit, label %overflow, label %cont")
        self.out.append("overflow:")

        msg = "Error: Integer overflow in power operation\n"
        msg_g = self._string_global(msg)
        msg_sz = len(msg.encode("utf-8")) + 1
        ctx = self._string_global(f"{sign}{width} power overflow")
        self.out.append(f"  %emsg = getelementptr inbounds [{msg_sz} x i8], [{msg_sz} x i8]* {msg_g}, i64 0, i64 0")
        self.out.append(f"  call void @__threadon_debug_error(i8* %emsg, i8* {ctx})")
        self.out.append("  unreachable")
        self.out.append("cont:")
        self.out.append(f"  store {t} %ovf_val, {t}* %res")
        self.out.append(f"  %c1 = load {t}, {t}* %cnt")
        self.out.append(f"  %n = add {t} %c1, 1")
        self.out.append(f"  store {t} %n, {t}* %cnt")
        self.out.append("  br label %loop")
        self.out.append("done:")
        self.out.append(f"  %r = load {t}, {t}* %res")
        self.out.append(f"  ret {t} %r")
        self.out.append("}")
        if width != 256:
            self.used_intrinsics.add(f"llvm.{'umul' if unsigned else 'smul'}.with.overflow.{t}")

    def _emit_tailcall(self, res, instr):
        fname = instr.args[0]
        args = instr.args[1:]
        arg_strs = []
        for a in args:
            atype = self.to_llvm_type(a.type)
            aval = self.operand(a)
            arg_strs.append(f"{atype} {aval}")
        args_str = ", ".join(arg_strs)
        ret_type = self.to_llvm_type(instr.result.type)
        return f"{res} = tail call {ret_type} @{fname}({args_str})"

    def _emit_thread_spawn(self, instr):
        seq = str(instr.args[0])
        body = str(instr.args[2])
        vals = instr.args[3:]
        capt_types = [
            self.to_llvm_type(v.type)
            for v in vals
        ]
        closure = f"%__thread_closure_{seq}" if capt_types else None

        out = []

        if closure is not None:
            bytes = self._llvm_sizeof(closure)
            cl_fl = self._fresh_reg("cl")
            out.append(f"{cl_fl} = call i8* @__threadon_gc_alloc(i64 {bytes}, i64 0)")
            cl_ll = self._fresh_reg("cll")
            out.append(
                f"{cl_ll} = bitcast i8* {cl_fl} to {closure}*"
            )
            for i, (val, t) in enumerate(zip(vals, capt_types)):
                f = self._fresh_reg("cf")
                out.append(
                    f"{f} = getelementptr inbounds {closure}, {closure}* {cl_ll}, i64 0, i32 {i}"
                )
                out.append(
                    f"  store {t} {self.operand(val)}, {t}* {f}"
                )
                out.extend(self._gc_barrier_lines(f, t, "gcbcl"))
            closure_arg = cl_fl
        else:
            closure_arg = "null"

        tid = self._fresh_reg("tid")
        out.append(f"{tid} = alloca i64")
        rc = self._fresh_reg("rc")
        out.append(
            f"{rc} = call i32 @pthread_create(i64* {tid}, i8* null, i8* (i8*)* @__thread_tramp_{seq}, i8* {closure_arg})"
        )
        ok = self._fresh_reg("ok")
        out.append(f"{ok} = icmp eq i32 {rc}, 0")
        out.append(f"br i1 {ok}, label %con{seq}_reg, label %con{seq}_skip")
        out.append(f"con{seq}_reg:")
        tv = self._fresh_reg("tv")
        out.append(f"{tv} = load i64, i64* {tid}")
        out.append(f"call void @__threadon_thread_register(i64 {tv})")
        out.append(f"br label %con{seq}_done")
        out.append(f"con{seq}_skip:")
        out.append(f"br label %con{seq}_done")
        out.append(f"con{seq}_done:")
        return out

    @staticmethod
    def _union_str_tag(utype):
        return re.sub(r"[^A-Za-z0-9]", "_", utype)

    def _emit_union_str_helper(self, utype):
        """Emit ``@__threadon_union_str_<tag>`` formatting a union value."""
        uty = self.to_llvm_type(utype)
        members = union_members(utype)
        tag = self._union_str_tag(utype)
        buf_size = 4096
        self.used_c_runtime.update(["snprintf", "strlen"])

        tmp = 0

        def fresh(base):
            nonlocal tmp
            tmp += 1
            return f"%{base}{tmp}"

        out = [
            f"define i8* @__threadon_union_str_{tag}({uty} %u) {{",
            "entry:",
            "  %tag = extractvalue " + uty + " %u, 0",
            "  switch i8 %tag, label %udef [",
        ]
        for j in range(len(members)):
            out.append(f"    i8 {j}, label %case{j}")
        out.extend([
            "  ]",
            "",
            "udef:",
            "  unreachable",
        ])
        for j, member in enumerate(members):
            out.append("")
            out.append(f"case{j}:")
            mv = fresh("mv")
            out.append(f"  {mv} = extractvalue {uty} %u, {j + 1}")
            mstr = self._value_to_string_lines(
                out, member, mv, fresh("vs"), "  ", buf_size
            )
            out.append(f"  ret i8* {mstr}")
        out.extend(["}", ""])
        for line in out:
            self.out.append(line)

    def _emit_simd_str_helper(self, simd_type):
        vec_llvm = self.to_llvm_type(simd_type)
        leaf = simd_leaf_type(simd_type)
        leaf_llvm = self.to_llvm_type(leaf)
        tag = re.sub(r"[^A-Za-z0-9]", "_", simd_type)
        lanes = simd_flat_lanes(simd_type)
        buf_size = 4096
        self.used_c_runtime.update(["snprintf", "strlen"])
        self.used_gc = True

        tmp = 0

        def fresh(base):
            nonlocal tmp
            tmp += 1
            return f"%{base}{tmp}"

        out = [
            f"define i8* @__threadon_simd_str_{tag}({vec_llvm} %v) {{",
            "entry:",
            f"  %buf = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)",
        ]

        def write_at(off):
            ptr = fresh("sp")
            out.append(f"  {ptr} = getelementptr i8, i8* %buf, i64 {off}")
            rem = fresh("srem")
            self._emit_remaining_size(out, "  ", buf_size, off, rem)
            return ptr, rem

        def write_literal(text, offset=None):
            if offset is None:
                offset = fresh("soff")
                out.append(f"  {offset} = call i64 @strlen(i8* %buf)")
            off = offset
            ptr, rem = write_at(off)
            fmt = fresh("sfmt")
            size = len(text) + 1
            out.append(
                f"  {fmt} = getelementptr inbounds [{size} x i8], [{size} x i8]* "
                f"{self._string_global(text)}, i64 0, i64 0"
            )
            out.append(
                f"  call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* {ptr}, i64 {rem}, i8* {fmt})"
            )

        def write_value(value):
            off = fresh("voff")
            out.append(f"  {off} = call i64 @strlen(i8* %buf)")
            ptr, rem = write_at(off)
            unsigned = self._is_unsigned(leaf)
            arg = value
            if leaf_llvm in ("i8", "i16", "i32", "i64"):
                if leaf_llvm == "i64":
                    fmt_text = "%llu" if unsigned else "%lld"
                else:
                    fmt_text = "%u" if unsigned else "%d"
                    if leaf_llvm != "i32":
                        ext = fresh("vext")
                        op = "zext" if unsigned else "sext"
                        out.append(f"  {ext} = {op} {leaf_llvm} {value} to i32")
                        arg = ext
            elif leaf_llvm in ("half", "float", "double"):
                fmt_text = "%f"
                if leaf_llvm != "double":
                    ext = fresh("fe")
                    out.append(f"  {ext} = fpext {leaf_llvm} {value} to double")
                    arg = ext
            elif leaf_llvm == "i1":
                tptr = fresh("tptr")
                fptr = fresh("fptr")
                sel = fresh("tsel")
                out.append(
                    f"  {tptr} = getelementptr inbounds [5 x i8], [5 x i8]* "
                    f"{self._string_global('true')}, i64 0, i64 0"
                )
                out.append(
                    f"  {fptr} = getelementptr inbounds [6 x i8], [6 x i8]* "
                    f"{self._string_global('false')}, i64 0, i64 0"
                )
                out.append(f"  {sel} = select i1 {value}, i8* {tptr}, i8* {fptr}")
                arg = sel
                fmt_text = "%s"
            elif leaf_llvm == "i256":
                self.used_bigint_helpers.add("u256" if unsigned else "i256")
                helper = (
                    "__threadon_to_string_u256" if unsigned
                    else "__threadon_to_string_i256"
                )
                bigbuf = fresh("bigbuf")
                bigptr = fresh("bigptr")
                arg = fresh("bigstr")
                out.append(f"  {bigbuf} = alloca [256 x i8], align 8")
                out.append(
                    f"  {bigptr} = getelementptr [256 x i8], [256 x i8]* {bigbuf}, i64 0, i64 0"
                )
                out.append(f"  {arg} = call i8* @{helper}(i256 {value}, i8* {bigptr})")
                fmt_text = "%s"
            else:
                raise compile_error(
                    f"SIMD print: unsupported element type '{leaf}'"
                )
            fmt = fresh("vfmt")
            size = len(fmt_text) + 1
            out.append(
                f"  {fmt} = getelementptr inbounds [{size} x i8], [{size} x i8]* "
                f"{self._string_global(fmt_text)}, i64 0, i64 0"
            )
            arg_type = "i8*" if fmt_text == "%s" else (
                "double" if leaf_llvm in ("half", "float", "double") else
                ("i64" if leaf_llvm == "i64" else
                 ("i256" if leaf_llvm == "i256" else "i32"))
            )
            out.append(
                f"  call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* {ptr}, i64 {rem}, i8* {fmt}, {arg_type} {arg})"
            )

        write_literal("[", "0")
        for i in range(lanes):
            if i:
                write_literal(", ")
            lane = fresh("lane")
            out.append(
                f"  {lane} = extractelement {vec_llvm} %v, i32 {i}"
            )
            write_value(lane)
        write_literal("]")
        out.append("  ret i8* %buf")
        out.append("}")
        out.append("")
        for line in out:
            self.out.append(line)

    def _emit_list_str_helper(self, elem_t):
        elem_llvm = self.to_llvm_type(elem_t)
        list_llvm = f"{{ i64, i64, {elem_llvm}* }}"
        tag = re.sub(r"[^A-Za-z0-9]", "_", elem_t)
        buf_size = 4096
        is_union = is_union_type(elem_t)

        self.used_c_runtime.update(["snprintf", "strlen"])
        self.used_gc = True
        bracket_open = self._string_global("[")
        bracket_close = self._string_global("]")
        separator = self._string_global(", ")

        tmp = 0

        def fresh(base):
            nonlocal tmp
            tmp += 1
            return f"%{base}{tmp}"

        out = []
        out.append(f"define i8* @__threadon_list_str_{tag}({list_llvm} %list) {{")
        out.append("entry:")
        out.append(f"  %len = extractvalue {list_llvm} %list, 0")
        out.append(f"  %cap = extractvalue {list_llvm} %list, 1")
        out.append(f"  %data = extractvalue {list_llvm} %list, 2")
        out.append(f"  %buf = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)")
        out.append("  %bufp = getelementptr i8, i8* %buf, i64 0")
        out.append(
            f"  %f1 = getelementptr inbounds [2 x i8], [2 x i8]* {bracket_open}, "
            "i64 0, i64 0"
        )
        out.append(
            f"  %c1 = call i32 (i8*, i64, i8*, ...) @snprintf("
            f"i8* %bufp, i64 {buf_size}, i8* %f1)"
        )
        out.append("  %e0 = icmp eq i64 %len, 0")
        out.append("  br i1 %e0, label %close, label %loop")
        out.append("")
        out.append("loop:")
        out.append("  %i = phi i64 [ 0, %entry ], [ %inc, %after ]")
        out.append("  %off = phi i64 [ 1, %entry ], [ %newoff, %after ]")
        out.append("  %nz = icmp ne i64 %i, 0")
        out.append("  br i1 %nz, label %sep, label %elem")
        out.append("")
        out.append("sep:")
        out.append("  %psep = getelementptr i8, i8* %bufp, i64 %off")
        self._emit_remaining_size(out, "  ", buf_size, "%off", "%rsep")
        out.append(
            f"  %fsep = getelementptr inbounds [3 x i8], [3 x i8]* {separator}, "
            "i64 0, i64 0"
        )
        out.append(
            f"  %csep = call i32 (i8*, i64, i8*, ...) @snprintf("
            f"i8* %psep, i64 %rsep, i8* %fsep)"
        )
        out.append("  %offsep = add i64 %off, 2")
        out.append("  br label %elem")
        out.append("")
        out.append("elem:")
        out.append("  %boff = phi i64 [ %off, %loop ], [ %offsep, %sep ]")
        out.append(
            f"  %dp = getelementptr {elem_llvm}, {elem_llvm}* %data, i64 %i"
        )
        out.append(f"  %v = load {elem_llvm}, {elem_llvm}* %dp")
        out.append("  %pe = getelementptr i8, i8* %bufp, i64 %boff")
        self._emit_remaining_size(out, "  ", buf_size, "%boff", "%relem")

        if is_union:
            estr = self._value_to_string_lines(
                out, elem_t, "%v", fresh("vs"), "  ", buf_size
            )
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {estr})"
            )
        elif elem_t.startswith("List["):
            inner_elem = elem_t[5:-1]
            inner_tag = re.sub(r"[^A-Za-z0-9]", "_", inner_elem)
            inner_llvm = self.to_llvm_type(elem_t)
            self.used_list_print.add(inner_elem)
            es = fresh("es")
            out.append(
                f"  {es} = call i8* @__threadon_list_str_{inner_tag}({inner_llvm} %v)"
            )
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {es})"
            )
        elif isinstance(elem_t, str) and elem_t.startswith("Dict["):
            inner_kv = elem_t[5:-1]
            inner_tag = re.sub(r"[^A-Za-z0-9]", "_", inner_kv)
            self.used_dict_print.add(inner_kv)
            es = fresh("es")
            out.append(
                f"  {es} = call i8* @__threadon_dict_str_{inner_tag}({elem_llvm} %v)"
            )
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {es})"
            )
        elif elem_t == "NoneType":
            np = fresh("np")
            out.append(
                f"  {np} = getelementptr inbounds [5 x i8], [5 x i8]* "
                f"{self._string_global('None')}, i64 0, i64 0"
            )
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {np})"
            )
        elif elem_llvm in ("i8", "i16", "i32", "i64"):
            unsigned = self._is_unsigned(elem_t)
            if elem_llvm == "i64":
                fmt = "%llu" if unsigned else "%lld"
                arg = "i64 %v"
            else:
                fmt = "%u" if unsigned else "%d"
                arg = "i32 %v"
                if elem_llvm != "i32":
                    ext = "zext" if unsigned else "sext"
                    ve = fresh("ve")
                    out.append(f"  {ve} = {ext} {elem_llvm} %v to i32")
                    arg = f"i32 {ve}"
            out.append(
                f"  %f = getelementptr inbounds [{len(fmt) + 1} x i8], "
                f"[{len(fmt) + 1} x i8]* {self._string_global(fmt)}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, {arg})"
            )
        elif elem_llvm == "i256":
            unsigned = self._is_unsigned(elem_t)
            self.used_bigint_helpers.add("u256" if unsigned else "i256")
            helper = (
                "__threadon_to_string_u256" if unsigned
                else "__threadon_to_string_i256"
            )
            eb = fresh("eb")
            ep = fresh("ep")
            es = fresh("es")
            out.append(f"  {eb} = alloca [256 x i8], align 8")
            out.append(
                f"  {ep} = getelementptr [256 x i8], [256 x i8]* {eb}, i64 0, i64 0"
            )
            out.append(f"  {es} = call i8* @{helper}(i256 %v, i8* {ep})")
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {es})"
            )
        elif elem_llvm in ("half", "float", "double"):
            ve = "%v"
            if elem_llvm != "double":
                ve = fresh("ve")
                out.append(f"  {ve} = fpext {elem_llvm} %v to double")
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%f')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, double {ve})"
            )
        elif elem_llvm == "i1":
            tpt = fresh("tpt")
            tpf = fresh("tpf")
            tsel = fresh("tsel")
            out.append(
                f"  {tpt} = getelementptr inbounds [5 x i8], [5 x i8]* "
                f"{self._string_global('true')}, i64 0, i64 0"
            )
            out.append(
                f"  {tpf} = getelementptr inbounds [6 x i8], [6 x i8]* "
                f"{self._string_global('false')}, i64 0, i64 0"
            )
            out.append(f"  {tsel} = select i1 %v, i8* {tpt}, i8* {tpf}")
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {tsel})"
            )
        elif elem_llvm == "i8*":
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* %v)"
            )
        elif elem_llvm.startswith("%struct."):
            es = self._emit_struct_string_lines(out, elem_t, "%v", fresh)
            out.append(
                "  %f = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"  %c = call i32 (i8*, i64, i8*, ...) @snprintf("
                f"i8* %pe, i64 %relem, i8* %f, i8* {es})"
            )
        else:
            raise compile_error(f"list print: unsupported element type '{elem_t}'")

        out.append("  br label %after")
        out.append("")
        out.append("after:")
        out.append("  %inc = add i64 %i, 1")
        out.append("  %newoff = call i64 @strlen(i8* %bufp)")
        out.append("  %done = icmp eq i64 %inc, %len")
        out.append("  br i1 %done, label %close, label %loop")
        out.append("")
        out.append("close:")
        out.append("  %coff = phi i64 [ 1, %entry ], [ %newoff, %after ]")
        out.append("  %pc = getelementptr i8, i8* %bufp, i64 %coff")
        self._emit_remaining_size(out, "  ", buf_size, "%coff", "%rclose")
        out.append(
            f"  %f2 = getelementptr inbounds [2 x i8], [2 x i8]* "
            f"{bracket_close}, i64 0, i64 0"
        )
        out.append(
            f"  %c2 = call i32 (i8*, i64, i8*, ...) @snprintf("
            f"i8* %pc, i64 %rclose, i8* %f2)"
        )
        out.append("  ret i8* %bufp")
        out.append("}")
        out.append("")

        for line in out:
            self.out.append(line)

    def _emit_dict_str_helper(self, kv_t):
        key_t, val_t = self._parse_dict_kv_types(f"Dict[{kv_t}]")
        key_llvm = self.to_llvm_type(key_t)
        val_llvm = self.to_llvm_type(val_t)
        dict_llvm = f"{{ i64, {key_llvm}*, {val_llvm}* }}"
        tag = re.sub(r"[^A-Za-z0-9]", "_", kv_t)
        buf_size = 8192

        self.used_c_runtime.update(["snprintf", "strlen"])
        self.used_gc = True
        brace_open = self._string_global("{")
        brace_close = self._string_global("}")
        kv_sep = self._string_global(": ")
        entry_sep = self._string_global(", ")

        out = []
        out.append(f"define i8* @__threadon_dict_str_{tag}({dict_llvm} %dict) {{")
        out.append("entry:")
        out.append(f"  %len = extractvalue {dict_llvm} %dict, 0")
        out.append(f"  %kd = extractvalue {dict_llvm} %dict, 1")
        out.append(f"  %vd = extractvalue {dict_llvm} %dict, 2")
        out.append(f"  %buf = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)")
        out.append("  %bufp = getelementptr i8, i8* %buf, i64 0")
        out.append(f"  %f1 = getelementptr inbounds [2 x i8], [2 x i8]* {brace_open}, i64 0, i64 0")
        out.append(f"  %c1 = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %bufp, i64 {buf_size}, i8* %f1)")
        out.append("  %e0 = icmp eq i64 %len, 0")
        out.append("  br i1 %e0, label %close, label %loop")
        out.append("")
        out.append("loop:")
        out.append("  %i = phi i64 [ 0, %entry ], [ %inc, %afterentry ]")
        out.append("  %off = phi i64 [ 1, %entry ], [ %newoff, %afterentry ]")
        out.append("  %nz = icmp ne i64 %i, 0")
        out.append("  br i1 %nz, label %sep, label %kvprint")
        out.append("")
        out.append("sep:")
        out.append("  %psep = getelementptr i8, i8* %bufp, i64 %off")
        self._emit_remaining_size(out, "  ", buf_size, "%off", "%rsep")
        out.append(f"  %fsep = getelementptr inbounds [3 x i8], [3 x i8]* {entry_sep}, i64 0, i64 0")
        out.append(f"  %csep = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %psep, i64 %rsep, i8* %fsep)")
        out.append("  %offsep = add i64 %off, 2")
        out.append("  br label %kvprint")
        out.append("")

        out.append("kvprint:")
        out.append("  %boff = phi i64 [ %off, %loop ], [ %offsep, %sep ]")
        out.append(f"  %kp = getelementptr {key_llvm}, {key_llvm}* %kd, i64 %i")
        out.append(f"  %kv = load {key_llvm}, {key_llvm}* %kp")
        out.append(f"  %vp = getelementptr {val_llvm}, {val_llvm}* %vd, i64 %i")
        out.append(f"  %vv = load {val_llvm}, {val_llvm}* %vp")
        out.append("")

        out.append("  ; format key")
        out.append(f"  %pk = getelementptr i8, i8* %bufp, i64 %boff")
        self._emit_remaining_size(out, "  ", buf_size, "%boff", "%rkey")

        kbuf = self._value_to_string_lines(
            out, key_t, "%kv", "%ks", "  ", buf_size
        )
        out.append(f"  %fk = getelementptr inbounds [3 x i8], [3 x i8]* {self._string_global('%s')}, i64 0, i64 0")
        out.append(f"  %ck = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %pk, i64 %rkey, i8* %fk, i8* {kbuf})")
        out.append(f"  %kl = call i64 @strlen(i8* %pk)")
        out.append(f"  %koff = add i64 %boff, %kl")

        out.append("  ; format ': '")
        out.append(f"  %pks = getelementptr i8, i8* %bufp, i64 %koff")
        self._emit_remaining_size(out, "  ", buf_size, "%koff", "%rksep")
        out.append(f"  %fkv = getelementptr inbounds [3 x i8], [3 x i8]* {kv_sep}, i64 0, i64 0")
        out.append(f"  %ckv = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %pks, i64 %rksep, i8* %fkv)")
        out.append(f"  %voff = add i64 %koff, 2")

        out.append("  ; format value")
        out.append(f"  %pv = getelementptr i8, i8* %bufp, i64 %voff")
        self._emit_remaining_size(out, "  ", buf_size, "%voff", "%rval")

        vbuf = self._value_to_string_lines(
            out, val_t, "%vv", "%vs", "  ", buf_size
        )
        out.append(f"  %fv = getelementptr inbounds [3 x i8], [3 x i8]* {self._string_global('%s')}, i64 0, i64 0")
        out.append(f"  %cv = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %pv, i64 %rval, i8* %fv, i8* {vbuf})")
        out.append(f"  %vl = call i64 @strlen(i8* %pv)")
        out.append(f"  %newoff = add i64 %voff, %vl")
        out.append(f"  %inc = add i64 %i, 1")
        out.append("  br label %afterentry")
        out.append("")
        out.append("afterentry:")
        out.append("  %done = icmp sge i64 %inc, %len")
        out.append("  br i1 %done, label %close, label %loop")
        out.append("")
        out.append("close:")
        out.append("  %close_off = phi i64 [ 1, %entry ], [ %newoff, %afterentry ]")
        out.append(f"  %pend = getelementptr i8, i8* %bufp, i64 %close_off")
        self._emit_remaining_size(out, "  ", buf_size, "%close_off", "%rclose")
        out.append(f"  %fc = getelementptr inbounds [2 x i8], [2 x i8]* {brace_close}, i64 0, i64 0")
        out.append(f"  %cc = call i32 (i8*, i64, i8*, ...) @snprintf(i8* %pend, i64 %rclose, i8* %fc)")
        out.append("  ret i8* %bufp")
        out.append("}")
        out.append("")

        for line in out:
            self.out.append(line)

    def _value_to_string_lines(self, out, t, val, buf, indent, buf_size):
        """Emit code converting ``val`` of Threadon type ``t`` into an i8* string."""
        if is_union_type(t):
            self.used_union_print.add(t)
            tag = self._union_str_tag(t)
            res = self._fresh_reg("ustr")
            out.append(
                f"{indent}{res} = call i8* @__threadon_union_str_{tag}({self.to_llvm_type(t)} {val})"
            )
            return res
        if t == "NoneType":
            none = self._string_global("None")
            res = self._fresh_reg("nonep")
            out.append(
                f"{indent}{res} = getelementptr inbounds [5 x i8], "
                f"[5 x i8]* {none}, i64 0, i64 0"
            )
            return res
        if isinstance(t, str) and t.startswith("List["):
            inner_t = t[5:-1]
            tag = re.sub(r"[^A-Za-z0-9]", "_", inner_t)
            self.used_list_print.add(inner_t)
            res = self._fresh_reg("lstr")
            out.append(
                f"{indent}{res} = call i8* @__threadon_list_str_{tag}({self.to_llvm_type(t)} {val})"
            )
            return res
        if isinstance(t, str) and t.startswith("Dict["):
            inner_t = t[5:-1]
            tag = re.sub(r"[^A-Za-z0-9]", "_", inner_t)
            self.used_dict_print.add(inner_t)
            res = self._fresh_reg("dstr")
            out.append(
                f"{indent}{res} = call i8* @__threadon_dict_str_{tag}({self.to_llvm_type(t)} {val})"
            )
            return res
        llvm = self.to_llvm_type(t)
        if llvm.startswith("%struct."):
            def fresh(base):
                return self._fresh_reg(base)

            return self._emit_struct_string_lines(
                out, t, val, fresh, indent=indent
            )
        fmtreg = self._fresh_reg("f")
        conv = self._fresh_reg("c")
        self.used_c_runtime.add("snprintf")
        self.used_gc = True
        out.append(
            f"{indent}{buf} = call i8* @__threadon_gc_alloc(i64 {buf_size}, i64 0)"
        )
        bufp = f"{buf}p"
        out.append(
            f"{indent}{bufp} = getelementptr i8, i8* {buf}, i64 0"
        )
        fmt = fmtreg
        if t in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            out.append(
                f"{indent}{fmt} = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"{indent}{conv} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {bufp}, "
                f"i64 {buf_size}, i8* {fmt}, {llvm} {val})"
            )
        elif t in ("Bool", "bool", "Boolean"):
            tp = f"{buf}t"
            fp = f"{buf}f"
            sel = f"{buf}s"
            out.append(
                f"{indent}{tp} = getelementptr inbounds [5 x i8], [5 x i8]* "
                f"{self._string_global('true')}, i64 0, i64 0"
            )
            out.append(
                f"{indent}{fp} = getelementptr inbounds [6 x i8], [6 x i8]* "
                f"{self._string_global('false')}, i64 0, i64 0"
            )
            out.append(f"{indent}{sel} = select i1 {val}, i8* {tp}, i8* {fp}")
            out.append(
                f"{indent}{fmt} = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%s')}, i64 0, i64 0"
            )
            out.append(
                f"{indent}{conv} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {bufp}, "
                f"i64 {buf_size}, i8* {fmt}, i8* {sel})"
            )
        elif llvm in ("i8", "i16", "i32", "i64"):
            if llvm == "i64":
                fmt = "%llu" if self._is_unsigned(t) else "%lld"
                arg = f"i64 {val}"
            else:
                fmt = "%u" if self._is_unsigned(t) else "%d"
                arg = f"i32 {val}"
                if llvm != "i32":
                    ext = f"{buf}e"
                    op = "zext" if self._is_unsigned(t) else "sext"
                    out.append(f"{indent}{ext} = {op} {llvm} {val} to i32")
                    arg = f"i32 {ext}"
            out.append(
                f"{indent}{fmtreg} = getelementptr inbounds "
                f"[{len(fmt) + 1} x i8], [{len(fmt) + 1} x i8]* "
                f"{self._string_global(fmt)}, i64 0, i64 0"
            )
            out.append(
                f"{indent}{conv} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {bufp}, "
                f"i64 {buf_size}, i8* {fmtreg}, {arg})"
            )
        elif llvm in ("half", "float", "double"):
            arg = val
            if llvm != "double":
                ext = f"{buf}e"
                out.append(f"{indent}{ext} = fpext {llvm} {val} to double")
                arg = ext
            out.append(
                f"{indent}{fmtreg} = getelementptr inbounds [3 x i8], [3 x i8]* "
                f"{self._string_global('%f')}, i64 0, i64 0"
            )
            out.append(
                f"{indent}{conv} = call i32 (i8*, i64, i8*, ...) @snprintf(i8* {bufp}, "
                f"i64 {buf_size}, i8* {fmtreg}, double {arg})"
            )
        elif llvm == "i256":
            helper = (
                "__threadon_to_string_u256"
                if self._is_unsigned(t)
                else "__threadon_to_string_i256"
            )
            self.used_bigint_helpers.add("u256" if self._is_unsigned(t) else "i256")
            out.append(
                f"{indent}{conv} = call i8* @{helper}(i256 {val}, i8* {bufp})"
            )
            return conv
        else:
            raise compile_error(f"list print: unsupported element type '{t}'")
        return bufp

    def _emit_remaining_size(self, out, indent, buf_size, off, result):
        """Compute a clamped snprintf size for a write at ``off``."""
        diff = self._fresh_reg("remd")
        cmp = self._fresh_reg("remc")
        out.append(f"{indent}{diff} = sub i64 {buf_size}, {off}")
        out.append(f"{indent}{cmp} = icmp ult i64 {off}, {buf_size}")
        out.append(f"{indent}{result} = select i1 {cmp}, i64 {diff}, i64 0")

    def _emit_struct_init(self, res, instr):
        struct_name = instr.args[0]
        llvm_type = f"%struct.{struct_name}"
        lines = []

        field_updates = []
        filled = set()
        for k in range(1, len(instr.args), 2):
            fname = instr.args[k]
            fval = instr.args[k + 1]
            ftype = self.to_llvm_type(fval.type)
            foperand = self.operand(fval, materialize=False)
            idx = self.struct_field_indices[struct_name][fname]
            field_updates.append((idx, ftype, foperand, fval.type))
            filled.add(fname)

        if not field_updates:
            return self._zero_struct_lines(res, llvm_type)

        base = f"{res}_zero"
        lines.extend(self._zero_struct_lines(base, llvm_type))
        current = base

        field_updates.sort(key=lambda x: x[0])

        for i, (idx, ftype, foperand, fval_type) in enumerate(field_updates):
            lines.extend(
                self._emit_retain_lines(
                    f"{res}_f{i}_r", fval_type, foperand
                )
            )
            if i == len(field_updates) - 1:
                lines.append(f"{res} = insertvalue {llvm_type} {current}, {ftype} {foperand}, {idx}")
            else:
                tmp = f"{res}_s{i}"
                lines.append(f"{tmp} = insertvalue {llvm_type} {current}, {ftype} {foperand}, {idx}")
                current = tmp

        return lines

    def _emit_field(self, res, instr):
        base = self.operand(instr.args[0])
        field_name = instr.args[1]
        base_type = instr.args[0].type
        if base_type in self.struct_field_indices:
            idx = self.struct_field_indices[base_type][field_name]
            llvm_type = self.to_llvm_type(base_type)
            return f"{res} = extractvalue {llvm_type} {base}, {idx}"
        return f"; unknown struct field {field_name}"

    def _emit_store_field(self, res, instr):
        base = self.operand(instr.args[0])
        field_name = instr.args[1]
        fval = instr.args[2]
        base_type = instr.args[0].type
        idx = self.struct_field_indices[base_type][field_name]
        llvm_type = self.to_llvm_type(base_type)
        ftype = self.to_llvm_type(fval.type)
        foperand = self.operand(fval, materialize=False)
        lines = self._emit_retain_lines(f"{res}_sf_r", fval.type, foperand)
        lines.append(
            f"{res} = insertvalue {llvm_type} {base}, {ftype} {foperand}, {idx}"
        )
        return lines

    def _emit_tmpl_concat(self, res, parts):
        self.used_c_runtime.add("strlen")
        self.used_gc = True
        n = len(parts)
        lines = []

        if n == 0:
            lines.append(f"{res}_arr = alloca [0 x i8*]")
        else:
            lines.append(f"{res}_arr = alloca [{n} x i8*]")

            for i, p in enumerate(parts):
                po = self.operand(p)
                lines.append(
                    f"{res}_s{i} = getelementptr "
                    f"[{n} x i8*], [{n} x i8*]* {res}_arr, i64 0, i64 {i}"
                )
                lines.append(f"store i8* {po}, i8** {res}_s{i}")

        lines.append(
            f"{res}_ptr = getelementptr "
            f"[{n if n else 0} x i8*], [{n if n else 0} x i8*]* {res}_arr, i64 0, i64 0"
        )
        lines.append(
            f"{res} = call i8* @__threadon_concat(i8** {res}_ptr, i64 {n})"
        )

        return lines

    def _emit_template_new(self, res, args):
        self.used_gc = True
        render_name = args[0]
        ptrs = args[1:]
        n = len(ptrs)
        lines = []

        lines.append(f"{res}_payload = call i8* @__threadon_gc_alloc(i64 {8 * n}, i64 0)")

        for i, p in enumerate(ptrs):
            po = self.operand(p, materialize=False)
            ptype = self.to_llvm_type(p.type)
            lines.append(
                f"{res}_pg{i} = getelementptr i8, i8* {res}_payload, i64 {8 * i}"
            )
            lines.append(f"{res}_bc{i} = bitcast {ptype} {po} to i8*")
            lines.append(f"store i8* {res}_bc{i}, i8* {res}_pg{i}")
            lines.extend(
                self._gc_barrier_lines(f"{res}_pg{i}", "i8", "gcbtp", size=8)
            )

        lines.append(
            f"{res}_fn = bitcast i8* (i8**)* @{render_name} to i8*"
        )
        lines.append(
            f"{res}_obj = call i8* "
            f"@__threadon_tmpl_new(i8* {res}_fn, i8* {res}_payload)"
        )
        lines.append(f"{res}_ti = ptrtoint i8* {res}_obj to i64")
        lines.append(f"{res}_or = or i64 {res}_ti, 1")
        lines.append(f"{res} = inttoptr i64 {res}_or to i8*")

        return lines

    def _emit_tmpl_payload_val(self, res, args):
        idx = args[0]
        vtype = args[1]
        llvm_t = self.to_llvm_type(vtype)
        payload = self.current_func.payload_param_name
        return [
            f"{res}_p = getelementptr i8**, i8** {payload}, i64 {idx}",
            f"{res}_a = load i8*, i8** {res}_p",
            f"{res}_c = bitcast i8* {res}_a to {llvm_t}*",
            f"{res} = load {llvm_t}, {llvm_t}* {res}_c",
        ]

    def _emit_template_runtime(self):
        self.used_c_runtime.add("strlen")
        self.used_gc = True

        self.out.append("")
        self.out.append("define i8* @__threadon_concat(i8** %parts, i64 %count) {")
        self.out.append("entry:")
        self.out.append("  %len = alloca i64")
        self.out.append("  store i64 0, i64* %len")
        self.out.append("  %i = alloca i64")
        self.out.append("  store i64 0, i64* %i")
        self.out.append("  br label %loop1")
        self.out.append("loop1:")
        self.out.append("  %c1 = load i64, i64* %i")
        self.out.append("  %cl = load i64, i64* %len")
        self.out.append("  %cmp1 = icmp slt i64 %c1, %count")
        self.out.append("  br i1 %cmp1, label %body1, label %done1")
        self.out.append("body1:")
        self.out.append("  %pe1 = getelementptr i8*, i8** %parts, i64 %c1")
        self.out.append("  %s1 = load i8*, i8** %pe1")
        self.out.append("  %sl = call i64 @strlen(i8* %s1)")
        self.out.append("  %nl = add i64 %cl, %sl")
        self.out.append("  store i64 %nl, i64* %len")
        self.out.append("  %n1 = add i64 %c1, 1")
        self.out.append("  store i64 %n1, i64* %i")
        self.out.append("  br label %loop1")
        self.out.append("done1:")
        self.out.append("  %tot = load i64, i64* %len")
        self.out.append("  %tot1 = add i64 %tot, 1")
        self.out.append("  %buf = call i8* @__threadon_gc_alloc(i64 %tot1, i64 0)")
        self.out.append("  %wi = alloca i64")
        self.out.append("  store i64 0, i64* %wi")
        self.out.append("  %pi = alloca i64")
        self.out.append("  store i64 0, i64* %pi")
        self.out.append("  br label %loop2")
        self.out.append("loop2:")
        self.out.append("  %c2 = load i64, i64* %pi")
        self.out.append("  %cmp2 = icmp slt i64 %c2, %count")
        self.out.append("  br i1 %cmp2, label %body2, label %done2")
        self.out.append("body2:")
        self.out.append("  %pe2 = getelementptr i8*, i8** %parts, i64 %c2")
        self.out.append("  %s2 = load i8*, i8** %pe2")
        self.out.append("  %sl2 = call i64 @strlen(i8* %s2)")
        self.out.append("  %si = alloca i64")
        self.out.append("  store i64 0, i64* %si")
        self.out.append("  br label %loop3")
        self.out.append("loop3:")
        self.out.append("  %c3 = load i64, i64* %si")
        self.out.append("  %cmp3 = icmp slt i64 %c3, %sl2")
        self.out.append("  br i1 %cmp3, label %body3, label %done3")
        self.out.append("body3:")
        self.out.append("  %sp = getelementptr i8, i8* %s2, i64 %c3")
        self.out.append("  %ch = load i8, i8* %sp")
        self.out.append("  %w = load i64, i64* %wi")
        self.out.append("  %bp = getelementptr i8, i8* %buf, i64 %w")
        self.out.append("  store i8 %ch, i8* %bp")
        self.out.append("  %nw = add i64 %w, 1")
        self.out.append("  store i64 %nw, i64* %wi")
        self.out.append("  %n3 = add i64 %c3, 1")
        self.out.append("  store i64 %n3, i64* %si")
        self.out.append("  br label %loop3")
        self.out.append("done3:")
        self.out.append("  %n4 = add i64 %c2, 1")
        self.out.append("  store i64 %n4, i64* %pi")
        self.out.append("  br label %loop2")
        self.out.append("done2:")
        self.out.append("  %fw = load i64, i64* %wi")
        self.out.append("  %fb = getelementptr i8, i8* %buf, i64 %fw")
        self.out.append("  store i8 0, i8* %fb")
        self.out.append("  ret i8* %buf")
        self.out.append("}")
        self.out.append("")

        self.out.append("define i8* @__threadon_tmpl_new(i8* %render, i8* %payload) {")
        self.out.append("entry:")
        self.out.append("  %obj = call i8* @__threadon_gc_alloc(i64 16, i64 0)")
        self.out.append("  store i8* %render, i8* %obj")
        self.out.append("  %p = getelementptr i8, i8* %obj, i64 8")
        self.out.append("  store i8* %payload, i8* %p")
        self.out.append("  ret i8* %obj")
        self.out.append("}")
        self.out.append("")

        self.out.append("define i8* @__threadon_tmpl_read(i8* %s) {")
        self.out.append("entry:")
        self.out.append("  %bi = ptrtoint i8* %s to i64")
        self.out.append("  %tag = and i64 %bi, 1")
        self.out.append("  %is0 = icmp eq i64 %tag, 0")
        self.out.append("  br i1 %is0, label %plain, label %tagged")
        self.out.append("plain:")
        self.out.append("  ret i8* %s")
        self.out.append("tagged:")
        self.out.append("  %base = and i64 %bi, -2")
        self.out.append("  %obj = inttoptr i64 %base to i8*")
        self.out.append("  %render = load i8*, i8* %obj")
        self.out.append("  %p = getelementptr i8, i8* %obj, i64 8")
        self.out.append("  %payload = load i8*, i8* %p")
        self.out.append("  %fn = bitcast i8* %render to i8* (i8*)*")
        self.out.append("  %r = call i8* %fn(i8* %payload)")
        self.out.append("  ret i8* %r")
        self.out.append("}")
        self.out.append("")

    def _split_llvm_fields(self, inner):
        fields = []
        depth = 0
        current = []
        for ch in inner:
            if ch in "{<":
                depth += 1
            elif ch in "}>":
                depth -= 1
            if ch == "," and depth == 0:
                fields.append("".join(current).strip())
                current = []
            else:
                current.append(ch)
        if current:
            fields.append("".join(current).strip())
        return fields

    def _size_and_align(self, llvm_type):
        if llvm_type in ("i1", "i8"):
            return (1, 1)
        if llvm_type in ("i16", "half"):
            return (2, 2)
        if llvm_type in ("i32", "float"):
            return (4, 4)
        if llvm_type in ("i64", "double", "i8*"):
            return (8, 8)
        if llvm_type == "i256":
            return (32, 32)
        # Vector types: <N x T>
        if llvm_type.startswith("<") and llvm_type.endswith(">"):
            # Parse <N x T>
            inner = llvm_type[1:-1]
            if " x " in inner:
                n_str, elem_type = inner.split(" x ", 1)
                try:
                    n = int(n_str.strip())
                    elem_size, elem_align = self._size_and_align(elem_type.strip())
                    return (n * elem_size, elem_align)
                except ValueError:
                    pass
        if llvm_type.endswith("*"):
            return (8, 8)
        if llvm_type.startswith("%union"):
            union_type = next(
                (u for u, name in self.union_types.items()
                 if f"%{name}" == llvm_type),
                None,
            )
            if union_type is None:
                raise compile_error(
                    f"Cannot determine layout of unknown union '{llvm_type}'"
                )
            size = 1
            max_align = 1
            for m in union_members(union_type):
                fs, fa = self._size_and_align(self.to_llvm_type(m))
                size = (size + fa - 1) // fa * fa
                size += fs
                max_align = max(max_align, fa)
            size = (size + max_align - 1) // max_align * max_align
            return (size, max_align)
        if llvm_type.startswith("%struct."):
            name = llvm_type[len("%struct."):]
            fields = self.module.types.get(name)
            if fields is None:
                raise compile_error(f"Cannot determine layout of unknown struct '{name}'")
            size = 0
            max_align = 1
            for ftype in fields.values():
                fs, fa = self._size_and_align(self.to_llvm_type(ftype))
                size = (size + fa - 1) // fa * fa
                size += fs
                max_align = max(max_align, fa)
            size = (size + max_align - 1) // max_align * max_align
            return (size, max_align)
        if llvm_type.startswith("{") and llvm_type.endswith("}"):
            inner = llvm_type[1:-1].strip()
            size = 0
            max_align = 1
            for field in self._split_llvm_fields(inner):
                fs, fa = self._size_and_align(field)
                size = (size + fa - 1) // fa * fa
                size += fs
                max_align = max(max_align, fa)
            size = (size + max_align - 1) // max_align * max_align
            return (size, max_align)
        if llvm_type.startswith("%__thread_closure_"):
            fields = self._closure_types.get(llvm_type)
            if fields is None:
                raise compile_error(f"Unknown closure type '{llvm_type}'")
            size = 0
            max_align = 1
            for ftype in fields:
                fs, fa = self._size_and_align(ftype)
                size = (size + fa - 1) // fa * fa
                size += fs
                max_align = max(max_align, fa)
            size = (size + max_align - 1) // max_align * max_align
            return (size, max_align)
        raise compile_error(f"Cannot determine size of LLVM type '{llvm_type}'")

    def _llvm_sizeof(self, llvm_type):
        size, _ = self._size_and_align(llvm_type)
        return size

    def _emit_list_init(self, res, rtype, instr):
        elem_type = instr.args[0]
        elems = instr.args[1:]
        elem_llvm = self.to_llvm_type(elem_type)
        n = len(elems)
        elem_size = self._llvm_sizeof(elem_llvm)
        total = n * elem_size
        self.used_gc = True
        lines = []
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        data = f"{res}_data"
        lines.append(f"{data} = bitcast i8* {raw} to {elem_llvm}*")
        for i, e in enumerate(elems):
            val = self.operand(e)
            box_lines = []
            if e.type != elem_type:
                val, box_lines = self._box_union_value(val, elem_type, e.type)
                lines.extend(box_lines)
            lines.extend(
                self._emit_retain_lines(f"{res}_e{i}_r", e.type, val)
            )
            if i == 0:
                lines.append(f"store {elem_llvm} {val}, {elem_llvm}* {data}")
                lines.extend(self._gc_barrier_lines(data, elem_llvm, "gcbli"))
            else:
                ptr = f"{res}_p{i}"
                lines.append(
                    f"{ptr} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {i}"
                )
                lines.append(f"store {elem_llvm} {val}, {elem_llvm}* {ptr}")
                lines.extend(self._gc_barrier_lines(ptr, elem_llvm, "gcbli"))
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {rtype} undef, i64 {n}, 0")
        lines.append(f"{v1} = insertvalue {rtype} {v0}, i64 {n}, 1")
        lines.append(f"{res} = insertvalue {rtype} {v1}, {elem_llvm}* {data}, 2")
        return lines

    def _emit_list_access_lines(self, res, instr):
        obj = instr.args[0]
        idx = instr.args[1]
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        idx_op = self.operand(idx)
        idx_llvm = self.to_llvm_type(idx.type)

        lenv = f"{res}_len"
        capv = f"{res}_cap"
        data = f"{res}_data"
        lines = [
            f"{lenv} = extractvalue {llvm_type} {obj_op}, 0",
            f"{capv} = extractvalue {llvm_type} {obj_op}, 1",
            f"{data} = extractvalue {llvm_type} {obj_op}, 2",
        ]

        if is_union_type(idx.type):
            idx_cast = f"{res}_idx_cast"
            lines.extend(self._emit_union_cast_lines(idx_cast, "i64", idx, "Int64"))
            idx = SSAValue(idx_cast, "Int64")
            idx_op = idx_cast
            idx_llvm = "i64"

        self._emit_wide_index_guard(
            res,
            "lx",
            idx,
            lines,
            "Error: List index out of bounds\n",
            f"List index on {obj_type}",
        )

        if idx_llvm == "i64":
            idx64 = f"{res}_idx64"
            lines.append(f"{idx64} = add i64 {idx_op}, 0")
        elif idx_llvm == "i256":
            idx64 = f"{res}_idx64"
            lines.append(f"{idx64} = trunc i256 {idx_op} to i64")
        elif idx_llvm in INT_LLVM_BITS:
            ext = "zext" if self._is_unsigned(idx.type) else "sext"
            idx64 = f"{res}_idx64"
            lines.append(f"{idx64} = {ext} {idx_llvm} {idx_op} to i64")
        else:
            raise compile_error(f"list index must be an integer, got {idx.type}")

        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: List index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"List index on {obj_type}")
            bad = f"{res.lstrip('%')}_oob"
            ok = f"{res.lstrip('%')}_ok"
            oob = f"{res}_oobc"
            if self._is_unsigned(idx.type):
                lines.append(f"{oob} = icmp uge i64 {idx64}, {lenv}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            else:
                neg = f"{res}_neg"
                lines.append(f"{neg} = icmp slt {idx_llvm} {idx_op}, 0")
                lines.append(f"br i1 {neg}, label %{bad}, label %chk_{res.lstrip('%')}")
                lines.append(f"chk_{res.lstrip('%')}:")
                lines.append(f"{oob} = icmp uge i64 {idx64}, {lenv}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{res.lstrip('%')}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{ok}:")
            self._advance_label(ok)

        return lines, elem_llvm, lenv, data

    def _emit_list_get(self, res, instr):
        lines, elem_llvm, _, _ = self._emit_list_access_lines(res, instr)
        idx64 = f"{res}_idx64"
        data = f"{res}_data"
        gep = f"{res}_gep"
        lines.append(f"{gep} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {idx64}")
        lines.append(f"{res} = load {elem_llvm}, {elem_llvm}* {gep}")
        obj = instr.args[0]
        elem_type = obj.type[5:-1]
        lines.extend(
            self._emit_retain_lines(f"{res}_get_r", elem_type, res)
        )
        return lines

    def _emit_list_set(self, res, instr):
        obj = instr.args[0]
        val = instr.args[2]
        lines, elem_llvm, lenv, data = self._emit_list_access_lines(res, instr)
        idx64 = f"{res}_idx64"
        llvm_type = self.to_llvm_type(obj.type)
        obj_op = self.operand(obj)
        self.used_gc = True
        val_op = self.operand(val, materialize=False)
        lines.extend(
            self._emit_retain_lines(f"{res}_set_r", val.type, val_op)
        )

        pred = self._current_label()
        fast = f"{res.lstrip('%')}_setfast"
        slow = f"{res.lstrip('%')}_setslow"
        done = f"{res.lstrip('%')}_setdone"
        data_i8 = f"{res}_data_i8"
        uniq = f"{res}_uniq"
        lines.append(f"{data_i8} = bitcast {elem_llvm}* {data} to i8*")
        lines.append(f"{uniq} = call i64 @__threadon_gc_is_unique(i8* {data_i8})")
        lines.append(f"{res}_uniq_bool = icmp ne i64 {uniq}, 0")
        lines.append(f"br i1 {res}_uniq_bool, label %{fast}, label %{slow}")

        # Fast path: mutate in place when the backing buffer is unique.
        lines.append(f"{fast}:")
        fgep = f"{res}_fgep"
        lines.append(f"{fgep} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {idx64}")
        lines.append(f"store {elem_llvm} {self.operand(val, materialize=False)}, {elem_llvm}* {fgep}")
        lines.extend(self._gc_barrier_lines(fgep, elem_llvm, "gcbls"))
        fv0 = f"{res}_fv0"
        fv1 = f"{res}_fv1"
        lines.append(f"{fv0} = insertvalue {llvm_type} {obj_op}, i64 {lenv}, 0")
        lines.append(f"{fv1} = insertvalue {llvm_type} {fv0}, i64 {lenv}, 1")
        fres = f"{res}_fast"
        lines.append(f"{fres} = insertvalue {llvm_type} {fv1}, {elem_llvm}* {data}, 2")
        lines.append(f"br label %{done}")

        # Slow path: COW copy.
        lines.append(f"{slow}:")
        self._advance_label(slow)
        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_tot"
        lines.append(f"{total} = mul i64 {lenv}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{res}_ndata"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")

        copy_lines, copy_end = self._emit_copy_range_lines(
            res, "setcp", slow, data, new_data, lenv, elem_llvm
        )
        lines.extend(copy_lines)

        gep = f"{res}_gep"
        lines.append(f"{gep} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {idx64}")
        lines.append(f"store {elem_llvm} {self.operand(val, materialize=False)}, {elem_llvm}* {gep}")
        lines.extend(self._gc_barrier_lines(gep, elem_llvm, "gcbls"))
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {lenv}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {lenv}, 1")
        sres = f"{res}_slow"
        lines.append(f"{sres} = insertvalue {llvm_type} {v1}, {elem_llvm}* {new_data}, 2")
        slow_end = copy_end if copy_end else slow
        lines.append(f"br label %{done}")

        lines.append(f"{done}:")
        self._advance_label(done)
        lines.append(
            f"{res} = phi {llvm_type} [ {fres}, %{fast} ], [ {sres}, %{slow_end} ]"
        )
        return lines

    def _emit_slice_bound_lines(self, res, tag, lines, idx, len_reg):
        if idx is None:
            bound = None
            return bound
        idx64 = self._emit_idx64_lines(res, tag, idx, lines)

        neg = f"{res}_{tag}_neg"
        adj = f"{res}_{tag}_adj"
        pick = f"{res}_{tag}_pick"
        hi = f"{res}_{tag}_hi"
        cl_hi = f"{res}_{tag}_clhi"
        lo = f"{res}_{tag}_lo"
        cl_lo = f"{res}_{tag}_cllo"
        lines.append(f"{neg} = icmp slt i64 {idx64}, 0")
        lines.append(f"{adj} = add i64 {idx64}, {len_reg}")
        lines.append(f"{pick} = select i1 {neg}, i64 {adj}, i64 {idx64}")
        lines.append(f"{hi} = icmp sgt i64 {pick}, {len_reg}")
        lines.append(f"{cl_hi} = select i1 {hi}, i64 {len_reg}, i64 {pick}")
        lines.append(f"{lo} = icmp slt i64 {cl_hi}, 0")
        lines.append(f"{cl_lo} = select i1 {lo}, i64 0, i64 {cl_hi}")
        return cl_lo

    def _emit_string_get(self, res, instr):
        obj = instr.args[0]
        idx = instr.args[1]
        obj_op = self.operand(obj)
        lines = []
        idx64 = self._emit_idx64_lines(
            res,
            "gi",
            idx,
            lines,
            "Error: String index out of bounds\n",
            f"String index on {obj.type}",
        )

        if self.debug_mode:
            self.used_c_runtime.add("exit")
            self.used_c_runtime.add("strlen")
            len_reg = f"{res}_len"
            lines.append(f"{len_reg} = call i64 @strlen(i8* {obj_op})")
            neg = f"{res}_neg"
            oob = f"{res}_oobc"
            bad = f"{res.lstrip('%')}_oob"
            ok = f"{res.lstrip('%')}_ok"
            msg = "Error: String index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"String index on {obj.type}")
            lines.append(f"{neg} = icmp slt i64 {idx64}, 0")
            lines.append(f"br i1 {neg}, label %{bad}, label %{ok}")
            lines.append(f"{ok}:")
            lines.append(f"{oob} = icmp uge i64 {idx64}, {len_reg}")
            lines.append(f"br i1 {oob}, label %{bad}, label %{res.lstrip('%')}_get")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{res.lstrip('%')}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{res.lstrip('%')}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{res.lstrip('%')}_get:")

        self.used_gc = True
        buf = f"{res}_buf"
        lines.append(f"{buf} = call i8* @__threadon_gc_alloc(i64 2, i64 0)")
        gep = f"{res}_gep"
        lines.append(f"{gep} = getelementptr i8, i8* {obj_op}, i64 {idx64}")
        byte = f"{res}_byte"
        lines.append(f"{byte} = load i8, i8* {gep}")
        lines.append(f"store i8 {byte}, i8* {buf}")
        tail = f"{res}_tail"
        lines.append(f"{tail} = getelementptr i8, i8* {buf}, i64 1")
        lines.append(f"store i8 0, i8* {tail}")
        lines.append(f"{res} = getelementptr i8, i8* {buf}, i64 0")
        return lines

    def _emit_string_slice(self, res, instr):
        obj = instr.args[0]
        start = instr.args[1]
        end = instr.args[2]
        obj_op = self.operand(obj)
        self.used_c_runtime.add("strlen")
        self.used_gc = True
        self.used_intrinsics.add("llvm.memcpy.p0i8.p0i8.i64")
        lines = []
        len_reg = f"{res}_len"
        lines.append(f"{len_reg} = call i64 @strlen(i8* {obj_op})")

        s_reg = self._emit_slice_bound_lines(res, "ss", lines, start, len_reg)
        if s_reg is None:
            s_zero = f"{res}_szero"
            lines.append(f"{s_zero} = add i64 0, 0")
            s_reg = s_zero
        e_reg = self._emit_slice_bound_lines(res, "se", lines, end, len_reg)
        if e_reg is None:
            e_reg = len_reg

        swc = f"{res}_swc"
        lines.append(f"{swc} = icmp sgt i64 {s_reg}, {e_reg}")
        diff = f"{res}_diff"
        lines.append(f"{diff} = sub i64 {e_reg}, {s_reg}")
        cnt = f"{res}_cnt"
        lines.append(f"{cnt} = select i1 {swc}, i64 0, i64 {diff}")

        total = f"{res}_tot"
        lines.append(f"{total} = add i64 {cnt}, 1")
        buf = f"{res}_buf"
        lines.append(f"{buf} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        srcp = f"{res}_srcp"
        lines.append(f"{srcp} = getelementptr i8, i8* {obj_op}, i64 {s_reg}")
        lines.append(
            f"call void @llvm.memcpy.p0i8.p0i8.i64(i8* {buf}, i8* {srcp}, i64 {cnt}, i1 false)"
        )
        tail = f"{res}_tail"
        lines.append(f"{tail} = getelementptr i8, i8* {buf}, i64 {cnt}")
        lines.append(f"store i8 0, i8* {tail}")
        lines.append(f"{res} = getelementptr i8, i8* {buf}, i64 0")
        return lines

    def _emit_list_slice(self, res, instr):
        obj = instr.args[0]
        start = instr.args[1]
        end = instr.args[2]
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        self.used_gc = True
        lines = []
        len_reg = f"{res}_len"
        cap_reg = f"{res}_cap"
        lines.append(f"{len_reg} = extractvalue {llvm_type} {obj_op}, 0")
        lines.append(f"{cap_reg} = extractvalue {llvm_type} {obj_op}, 1")
        data = f"{res}_data"
        lines.append(f"{data} = extractvalue {llvm_type} {obj_op}, 2")

        s_reg = self._emit_slice_bound_lines(res, "ls", lines, start, len_reg)
        if s_reg is None:
            s_zero = f"{res}_szero"
            lines.append(f"{s_zero} = add i64 0, 0")
            s_reg = s_zero
        e_reg = self._emit_slice_bound_lines(res, "le", lines, end, len_reg)
        if e_reg is None:
            e_reg = len_reg

        swc = f"{res}_swc"
        lines.append(f"{swc} = icmp sgt i64 {s_reg}, {e_reg}")
        diff = f"{res}_diff"
        lines.append(f"{diff} = sub i64 {e_reg}, {s_reg}")
        cnt = f"{res}_cnt"
        lines.append(f"{cnt} = select i1 {swc}, i64 0, i64 {diff}")

        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_tot"
        lines.append(f"{total} = mul i64 {cnt}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        ndata = f"{res}_ndata"
        lines.append(f"{ndata} = bitcast i8* {raw} to {elem_llvm}*")
        srcp = f"{res}_srcp"
        lines.append(
            f"{srcp} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {s_reg}"
        )
        pred = self._current_label()
        copy_lines, _ = self._emit_copy_range_lines(
            res, "sl", pred, srcp, ndata, cnt, elem_llvm
        )
        lines.extend(copy_lines)
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {cnt}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {cnt}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {elem_llvm}* {ndata}, 2")
        return lines

    def _simd_flatten_values(self, values, lines):
        """Flatten SIMD operands into leaf scalars, emitting extractelements."""
        flat = []
        for val in values:
            if is_simd_type(val.type):
                vec_type = self.to_llvm_type(val.type)
                scalar_type = self.to_llvm_type(simd_leaf_type(val.type))
                operand = self.operand(val, materialize=False)
                for i in range(simd_flat_lanes(val.type)):
                    lane = self._fresh_reg("simdlane")
                    lines.append(
                        f"{lane} = extractelement {vec_type} {operand}, i32 {i}"
                    )
                    flat.append((lane, scalar_type))
            else:
                flat.append((self.operand(val, materialize=False), self.to_llvm_type(val.type)))
        return flat

    def _emit_simd_init(self, res, rtype, instr):
        simd_type = instr.result.type
        vec_type = rtype or self.to_llvm_type(simd_type)
        scalar_type = self.to_llvm_type(simd_leaf_type(simd_type))
        lines = []
        flat = self._simd_flatten_values(instr.args[2:], lines)
        expected = simd_flat_lanes(simd_type)
        if len(flat) != expected:
            raise compile_error(
                f"SIMD literal requires exactly {expected} lanes, got {len(flat)}"
            )
        current = "undef"
        for i, (lane, _) in enumerate(flat):
            dst = res if i == expected - 1 else f"{res}_in{i}"
            lines.append(
                f"{dst} = insertelement {vec_type} {current}, {scalar_type} {lane}, i32 {i}"
            )
            current = dst
        return lines

    def _emit_simdmatrix_init(self, res, rtype, instr):
        """Emit SIMDMatrix initialization as fixed-size List[SIMD[Elem, Width]]."""
        simdmatrix_type = instr.result.type
        elem_type, vector_width, row_count = simdmatrix_elem_width_rows(simdmatrix_type)
        flat_lanes = simdmatrix_flat_lanes(simdmatrix_type)
        scalar_type = self.to_llvm_type(elem_type)
        row_vec_type = f"<{vector_width} x {scalar_type}>"
        # Result type is { i64 len, i64 cap, <Width x Elem>* data }
        struct_type = rtype or self.to_llvm_type(simdmatrix_type)
        lines = []
        
        # Args: [elem_type, vector_width, row_count, flat_lanes, ...elements]
        element_args = instr.args[4:] if len(instr.args) > 4 else []
        
        self.used_gc = True
        
        # Allocate row_count row vectors
        elem_llvm = self.to_llvm_type(elem_type)
        row_size = self._llvm_sizeof(row_vec_type)
        total_bytes = f"{res}_total_bytes"
        lines.append(f"{total_bytes} = mul i64 {row_count}, {row_size}")
        raw_ptr = f"{res}_raw_ptr"
        lines.append(f"{raw_ptr} = call i8* @__threadon_gc_alloc(i64 {total_bytes}, i64 0)")
        data_ptr = f"{res}_data_ptr"
        lines.append(f"{data_ptr} = bitcast i8* {raw_ptr} to {row_vec_type}*")
        
        zero_val = "0" if elem_type in ("Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64") else "0.0"
        
        if not element_args:
            # Zero initialization - fill each row with zeros
            current_row = "undef"
            for i in range(vector_width):
                dst = f"{res}_zero_row_part{i}" if i < vector_width - 1 else f"{res}_zero_row"
                lines.append(f"{dst} = insertelement {row_vec_type} {current_row}, {scalar_type} {zero_val}, i32 {i}")
                current_row = dst
            # Store the zero row to all row_count positions
            for row_idx in range(row_count):
                row_ptr = f"{res}_row_ptr_{row_idx}"
                lines.append(f"{row_ptr} = getelementptr {row_vec_type}, {row_vec_type}* {data_ptr}, i64 {row_idx}")
                lines.append(f"store {row_vec_type} {current_row}, {row_vec_type}* {row_ptr}")
        else:
            # Check if all elements are the same constant (broadcast case)
            first_val = None
            all_same = True
            for arg in element_args:
                if hasattr(arg, 'type') and arg.type in ("Int8", "Int16", "Int32", "Int64", 
                                                          "UInt8", "UInt16", "UInt32", "UInt64",
                                                          "Float16", "Float32", "Float64"):
                    if hasattr(arg, 'value') and hasattr(arg.value, 'value'):
                        val = arg.value.value
                    elif hasattr(arg, 'value'):
                        val = arg.value
                    else:
                        all_same = False
                        break
                    if first_val is None:
                        first_val = val
                    elif val != first_val:
                        all_same = False
                        break
                else:
                    all_same = False
                    break
            
            if all_same and first_val is not None:
                # Broadcast case - create one row with the value, store to all rows
                current_row = "undef"
                for i in range(vector_width):
                    dst = f"{res}_bc_row_part{i}" if i < vector_width - 1 else f"{res}_bc_row"
                    lines.append(f"{dst} = insertelement {row_vec_type} {current_row}, {scalar_type} {first_val}, i32 {i}")
                    current_row = dst
                for row_idx in range(row_count):
                    row_ptr = f"{res}_row_ptr_{row_idx}"
                    lines.append(f"{row_ptr} = getelementptr {row_vec_type}, {row_vec_type}* {data_ptr}, i64 {row_idx}")
                    lines.append(f"store {row_vec_type} {current_row}, {row_vec_type}* {row_ptr}")
            else:
                # General case - flatten and store row by row
                flat = self._simd_flatten_values(element_args, lines)
                if len(flat) != flat_lanes:
                    raise compile_error(
                        f"SIMDMatrix literal requires exactly {flat_lanes} lanes, got {len(flat)}"
                    )
                
                for row_idx in range(row_count):
                    row_ptr = f"{res}_row_ptr_{row_idx}"
                    lines.append(f"{row_ptr} = getelementptr {row_vec_type}, {row_vec_type}* {data_ptr}, i64 {row_idx}")
                    
                    current_row = "undef"
                    row_start = row_idx * vector_width
                    for i in range(vector_width):
                        flat_idx = row_start + i
                        if flat_idx < len(flat):
                            lane, _ = flat[flat_idx]
                        else:
                            lane = f"{scalar_type} {zero_val}"
                        dst = f"{res}_row_{row_idx}_part{i}" if i < vector_width - 1 else f"{res}_row_{row_idx}"
                        lines.append(f"{dst} = insertelement {row_vec_type} {current_row}, {scalar_type} {lane}, i32 {i}")
                        current_row = dst
                    lines.append(f"store {row_vec_type} {current_row}, {row_vec_type}* {row_ptr}")
        
        # Build result struct: { len, cap, data_ptr } - len=cap=row_count (fixed size)
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {struct_type} undef, i64 {row_count}, 0")
        lines.append(f"{v1} = insertvalue {struct_type} {v0}, i64 {row_count}, 1")
        lines.append(f"{res} = insertvalue {struct_type} {v1}, {row_vec_type}* {data_ptr}, 2")
        return lines

    def _emit_simd_broadcast(self, res, rtype, instr):
        """Broadcast a scalar value to all lanes of a SIMD vector."""
        simd_type = instr.result.type
        vec_type = rtype or self.to_llvm_type(simd_type)
        scalar_type = self.to_llvm_type(simd_leaf_type(simd_type))
        lanes = simd_flat_lanes(simd_type)
        lines = []
        # Get the scalar operand
        scalar = instr.args[2]
        scalar_op = self.operand(scalar)
        # Create vector by inserting the scalar into each lane
        current = "undef"
        for i in range(lanes):
            dst = res if i == lanes - 1 else f"{res}_bc{i}"
            lines.append(
                f"{dst} = insertelement {vec_type} {current}, {scalar_type} {scalar_op}, i32 {i}"
            )
            current = dst
        return lines

    def _emit_simd_sum(self, res, rtype, instr):
        """Emit horizontal sum reduction using llvm.vector.reduce.fadd intrinsic."""
        simd_val = instr.args[2]
        vec_type = self.to_llvm_type(simd_val.type)
        scalar_type = self.to_llvm_type(simd_leaf_type(simd_val.type))
        lanes = simd_flat_lanes(simd_val.type)
        lines = []
        val_op = self.operand(simd_val)

        if lanes == 1:
            lines.append(f"{res} = {val_op}")
            return lines

        # Determine if float or integer
        leaf = simd_leaf_type(instr.args[2].type)
        is_float = leaf in ("Float16", "Float32", "Float64")

        if is_float:
            # Use FMA-based horizontal sum for better performance
            # Use llvm.fma intrinsic for vector FMA: fma(a, b, c) = a * b + c
            lanes = simd_flat_lanes(simd_val.type)
            vec_type = self.to_llvm_type(simd_val.type)
            
            # Create 1.0 vector once (outside the loop)
            one_vec = f"{res}_one"
            lines.append(f"{one_vec} = insertelement {vec_type} undef, float 1.0, i32 0")
            # Duplicate 1.0 across all lanes
            dup_one = f"{res}_dup_one"
            mask_str = ", ".join(["i32 0"] * lanes)
            lines.append(f"{dup_one} = shufflevector {vec_type} {one_vec}, {vec_type} undef, <{lanes} x i32> <{mask_str}>")
            
            # For horizontal sum, we can use FMA with 1.0 as multiplier: fma(x, 1.0, y) = x + y
            # This enables FMA instruction usage on supported architectures
            current = val_op
            step = 0
            stride = lanes // 2
            while stride >= 1:
                mask_parts = []
                for i in range(lanes):
                    if i < stride:
                        mask_parts.append(f"i32 {i + stride}")
                    else:
                        mask_parts.append("i32 0")
                mask_str = ", ".join(mask_parts)
                step += 1
                shuffled = f"{res}_shuf{step}"
                added = f"{res}_add{step}"
                lines.append(
                    f"{shuffled} = shufflevector {vec_type} {current}, {vec_type} {current}, <{lanes} x i32> <{mask_str}>"
                )
                # fma(current, 1.0, shuffled) = current + shuffled
                lines.append(f"{added} = call {vec_type} @llvm.fma.{self._float_suffix(scalar_type)}({vec_type} {current}, {vec_type} {dup_one}, {vec_type} {shuffled})")
                current = added
                stride //= 2
            lines.append(f"{res} = extractelement {vec_type} {current}, i32 0")
            return lines
        else:
            # For integers, use shuffle+add tree (no intrinsic available)
            add_instr = "add"
            current = val_op
            stride = lanes // 2
            step = 0
            while stride >= 1:
                mask_parts = []
                for i in range(lanes):
                    if i < stride:
                        mask_parts.append(f"i32 {i + stride}")
                    else:
                        mask_parts.append("i32 0")
                mask_str = ", ".join(mask_parts)
                step += 1
                shuffled = f"{res}_shuf{step}"
                added = f"{res}_add{step}"
                lines.append(
                    f"{shuffled} = shufflevector {vec_type} {current}, {vec_type} {current}, <{lanes} x i32> <{mask_str}>"
                )
                lines.append(f"{added} = {add_instr} {vec_type} {current}, {shuffled}")
                current = added
                stride //= 2
            lines.append(f"{res} = extractelement {vec_type} {current}, i32 0")
        return lines

    def _emit_simd_get(self, res, instr):
        obj, idx = instr.args
        obj_type = obj.type
        elem_type, simd_size = simd_elem_and_size(obj_type)
        vec_type = self.to_llvm_type(obj_type)
        scalar_type = self.to_llvm_type(simd_leaf_type(obj_type))
        lines = []
        idx64 = self._emit_idx64_lines(
            res, "simd", idx, lines,
            "Error: SIMD index out of bounds\n",
            f"SIMD index on {obj_type}",
        )
        idx_llvm = self.to_llvm_type(idx.type)
        idx_op = self.operand(idx)
        base = res.lstrip("%")
        # Bounds check: handle negative indices Python-style (wrap around)
        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: SIMD index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"SIMD index on {obj_type}")
            base = res.lstrip("%")
            bad = f"{base}_oob"
            ok = f"{base}_ok"
            oob = f"%{base}_oobc"
            if self._is_unsigned(idx.type):
                lines.append(f"{oob} = icmp uge i64 {idx64}, {simd_size}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            else:
                neg = f"%{base}_neg"
                lines.append(f"{neg} = icmp slt {idx_llvm} {idx_op}, 0")
                lines.append(f"br i1 {neg}, label %{bad}, label %chk_{base}")
                lines.append(f"chk_{base}:")
                lines.append(f"{oob} = icmp uge i64 {idx64}, {simd_size}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{base}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{base}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{ok}:")
            lines.append(f"  br label %after_bounds_{base}")
            lines.append(f"after_bounds_{base}:")
        # For non-debug, apply Python-style negative index wrap-around
        unsigned = self._is_unsigned(idx.type)
        if not self.debug_mode and not unsigned:
            neg_check = f"%{base}_negc"
            pos_idx = f"%{base}_pos"
            lines.append(f"{neg_check} = icmp slt {idx_llvm} {idx_op}, 0")
            lines.append(
                f"{pos_idx} = select i1 {neg_check}, "
                f"i64 {simd_size}, i64 0"
            )
            adj_idx = f"%{base}_adj"
            lines.append(f"{adj_idx} = add i64 {idx64}, {pos_idx}")
            idx64 = adj_idx
        inner_lanes = simd_flat_lanes(elem_type) if is_simd_type(elem_type) else 1
        base_mul = f"{res}_base"
        lines.append(f"{base_mul} = mul i64 {idx64}, {inner_lanes}")
        obj_op = self.operand(obj, materialize=False)
        if inner_lanes == 1:
            lines.append(
                f"{res} = extractelement {vec_type} {obj_op}, i64 {base_mul}"
            )
            return lines
        result_vec = self.to_llvm_type(elem_type)
        current = "undef"
        for j in range(inner_lanes):
            off = f"{res}_off{j}"
            lines.append(f"{off} = add i64 {base_mul}, {j}")
            lane = f"{res}_lane{j}"
            lines.append(
                f"{lane} = extractelement {vec_type} {obj_op}, i64 {off}"
            )
            dst = res if j == inner_lanes - 1 else f"{res}_part{j}"
            lines.append(
                f"{dst} = insertelement {result_vec} {current}, {scalar_type} {lane}, i32 {j}"
            )
            current = dst
        return lines

    def _emit_simd_set(self, res, instr):
        obj, idx, val = instr.args
        obj_type = obj.type
        elem_type, simd_size = simd_elem_and_size(obj_type)
        vec_type = self.to_llvm_type(obj_type)
        scalar_type = self.to_llvm_type(simd_leaf_type(obj_type))
        lines = []
        idx64 = self._emit_idx64_lines(
            res, "simds", idx, lines,
            "Error: SIMD index out of bounds\n",
            f"SIMD index on {obj_type}",
        )
        idx_llvm = self.to_llvm_type(idx.type)
        idx_op = self.operand(idx)
        base = res.lstrip("%")
        # Bounds check: handle negative indices Python-style (wrap around)
        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: SIMD index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"SIMD index on {obj_type}")
            bad = f"{base}_oob"
            ok = f"{base}_ok"
            oob = f"%{base}_oobc"
            if self._is_unsigned(idx.type):
                lines.append(f"{oob} = icmp uge i64 {idx64}, {simd_size}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            else:
                neg = f"%{base}_neg"
                lines.append(f"{neg} = icmp slt {idx_llvm} {idx_op}, 0")
                lines.append(f"br i1 {neg}, label %{bad}, label %chk_{base}")
                lines.append(f"chk_{base}:")
                lines.append(f"{oob} = icmp uge i64 {idx64}, {simd_size}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{base}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{base}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{ok}:")
            lines.append(f"  br label %after_bounds_{base}")
            lines.append(f"after_bounds_{base}:")
        # For non-debug, apply Python-style negative index wrap-around
        unsigned = self._is_unsigned(idx.type)
        if not self.debug_mode and not unsigned:
            neg_check = f"%{base}_negc"
            pos_idx = f"%{base}_pos"
            lines.append(f"{neg_check} = icmp slt {idx_llvm} {idx_op}, 0")
            lines.append(
                f"{pos_idx} = select i1 {neg_check}, "
                f"i64 {simd_size}, i64 0"
            )
            adj_idx = f"%{base}_adj"
            lines.append(f"{adj_idx} = add i64 {idx64}, {pos_idx}")
            idx64 = adj_idx
        inner_lanes = simd_flat_lanes(val.type) if is_simd_type(val.type) else 1
        base_mul = f"{res}_base"
        lines.append(f"{base_mul} = mul i64 {idx64}, {inner_lanes}")
        current = self.operand(obj, materialize=False)
        if inner_lanes == 1:
            lines.append(
                f"{res} = insertelement {vec_type} {current}, "
                f"{scalar_type} {self.operand(val, materialize=False)}, i64 {base_mul}"
            )
            return lines
        flat = self._simd_flatten_values([val], lines)
        for j, (lane, _) in enumerate(flat):
            off = f"{res}_off{j}"
            lines.append(f"{off} = add i64 {base_mul}, {j}")
            dst = res if j == len(flat) - 1 else f"{res}_part{j}"
            lines.append(
                f"{dst} = insertelement {vec_type} {current}, {scalar_type} {lane}, i64 {off}"
            )
            current = dst
        return lines

    def _emit_simdmatrix_get(self, res, instr):
        """Emit SIMDMatrix[row] - extract a SIMD vector row (List[SIMD] style)."""
        obj, idx = instr.args
        obj_type = obj.type
        elem_type, vector_width, row_count = simdmatrix_elem_width_rows(obj_type)
        row_vec_type = self.to_llvm_type(f"SIMD[{elem_type},{vector_width}]")
        lines = []
        idx64 = self._emit_idx64_lines(
            res, "smxg", idx, lines,
            "Error: SIMDMatrix index out of bounds\n",
            f"SIMDMatrix index on {obj_type}",
        )
        idx_llvm = self.to_llvm_type(idx.type)
        idx_op = self.operand(idx)
        base = res.lstrip("%")
        # Bounds check
        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: SIMDMatrix index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"SIMDMatrix index on {obj_type}")
            bad = f"{base}_oob"
            ok = f"{base}_ok"
            oob = f"%{base}_oobc"
            if self._is_unsigned(idx.type):
                lines.append(f"{oob} = icmp uge i64 {idx64}, {row_count}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            else:
                neg = f"%{base}_neg"
                lines.append(f"{neg} = icmp slt {idx_llvm} {idx_op}, 0")
                lines.append(f"br i1 {neg}, label %{bad}, label %chk_{base}")
                lines.append(f"chk_{base}:")
                lines.append(f"{oob} = icmp uge i64 {idx64}, {row_count}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{base}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{base}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{ok}:")
            lines.append(f"  br label %after_bounds_{base}")
            lines.append(f"after_bounds_{base}:")
        # For non-debug, apply Python-style negative index wrap-around
        unsigned = self._is_unsigned(idx.type)
        if not self.debug_mode and not unsigned:
            neg_check = f"%{base}_negc"
            pos_idx = f"%{base}_pos"
            lines.append(f"{neg_check} = icmp slt {idx_llvm} {idx_op}, 0")
            lines.append(
                f"{pos_idx} = select i1 {neg_check}, "
                f"i64 {row_count}, i64 0"
            )
            adj_idx = f"%{base}_adj"
            lines.append(f"{adj_idx} = add i64 {idx64}, {pos_idx}")
            idx64 = adj_idx
        
        # List-style access: struct is { i64 len, i64 cap, <Width x Elem>* data }
        obj_op = self.operand(obj, materialize=False)
        base = res.lstrip("%")
        data_ptr = f"%{base}_data_ptr_get"
        lines.append(f"{data_ptr} = extractvalue {self.to_llvm_type(obj_type)} {obj_op}, 2")
        
        # Get row pointer: data_ptr + idx64
        row_ptr = f"{res}_row_ptr"
        lines.append(f"{row_ptr} = getelementptr {row_vec_type}, {row_vec_type}* {data_ptr}, i64 {idx64}")
        
        # Load the row directly
        lines.append(f"{res} = load {row_vec_type}, {row_vec_type}* {row_ptr}")
        return lines

    def _emit_simdmatrix_set(self, res, instr):
        """Emit SIMDMatrix[row] = value - set a SIMD vector row (List[SIMD] style)."""
        obj, idx, val = instr.args
        obj_type = obj.type
        elem_type, vector_width, row_count = simdmatrix_elem_width_rows(obj_type)
        row_vec_type = self.to_llvm_type(f"SIMD[{elem_type},{vector_width}]")
        lines = []
        idx64 = self._emit_idx64_lines(
            res, "smxs", idx, lines,
            "Error: SIMDMatrix index out of bounds\n",
            f"SIMDMatrix set on {obj_type}",
        )
        idx_llvm = self.to_llvm_type(idx.type)
        idx_op = self.operand(idx)
        base = res.lstrip("%")
        # Bounds check (similar to get)
        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: SIMDMatrix index out of bounds\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"SIMDMatrix set on {obj_type}")
            bad = f"{base}_oob"
            ok = f"{base}_ok"
            oob = f"%{base}_oobc"
            if self._is_unsigned(idx.type):
                lines.append(f"{oob} = icmp uge i64 {idx64}, {row_count}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            else:
                neg = f"%{base}_neg"
                lines.append(f"{neg} = icmp slt {idx_llvm} {idx_op}, 0")
                lines.append(f"br i1 {neg}, label %{bad}, label %chk_{base}")
                lines.append(f"chk_{base}:")
                lines.append(f"{oob} = icmp uge i64 {idx64}, {row_count}")
                lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
            lines.append(f"{bad}:")
            lines.append(
                f"  %{base}_emsg = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"  call void @__threadon_debug_error(i8* %{base}_emsg, i8* {ctx})"
            )
            lines.append("  unreachable")
            lines.append(f"{ok}:")
            lines.append(f"  br label %after_bounds_{base}")
            lines.append(f"after_bounds_{base}:")
        # For non-debug, apply Python-style negative index wrap-around
        unsigned = self._is_unsigned(idx.type)
        if not self.debug_mode and not unsigned:
            neg_check = f"%{base}_negc"
            pos_idx = f"%{base}_pos"
            lines.append(f"{neg_check} = icmp slt {idx_llvm} {idx_op}, 0")
            lines.append(
                f"{pos_idx} = select i1 {neg_check}, "
                f"i64 {row_count}, i64 0"
            )
            adj_idx = f"%{base}_adj"
            lines.append(f"{adj_idx} = add i64 {idx64}, {pos_idx}")
            idx64 = adj_idx
        
        # List-style access: struct is { i64 len, i64 cap, <Width x Elem>* data }
        obj_op = self.operand(obj, materialize=False)
        base = res.lstrip("%")
        data_ptr = f"%{base}_data_ptr_set"
        lines.append(f"{data_ptr} = extractvalue {self.to_llvm_type(obj_type)} {obj_op}, 2")
        
        # Get row pointer: data_ptr + idx64
        row_ptr = f"{res}_row_ptr"
        lines.append(f"{row_ptr} = getelementptr {row_vec_type}, {row_vec_type}* {data_ptr}, i64 {idx64}")
        
        # Store the row directly
        val_op = self.operand(val, materialize=False)
        lines.append(f"store {row_vec_type} {val_op}, {row_vec_type}* {row_ptr}")
        
        # Rebuild the matrix struct (fields unchanged)
        struct_type = self.to_llvm_type(obj_type)
        len_val = f"%{base}_len"
        cap_val = f"%{base}_cap"
        data_ptr_val = f"%{base}_data_ptr_rebuild"
        lines.append(f"{len_val} = extractvalue {struct_type} {obj_op}, 0")
        lines.append(f"{cap_val} = extractvalue {struct_type} {obj_op}, 1")
        lines.append(f"{data_ptr_val} = extractvalue {struct_type} {obj_op}, 2")
        v0 = f"%{base}_v0"
        v1 = f"%{base}_v1"
        lines.append(f"{v0} = insertvalue {struct_type} undef, i64 {len_val}, 0")
        lines.append(f"{v1} = insertvalue {struct_type} {v0}, i64 {cap_val}, 1")
        lines.append(f"{res} = insertvalue {struct_type} {v1}, {row_vec_type}* {data_ptr_val}, 2")
        return lines

    def _emit_wide_index_guard(self, res, tag, idx, lines, msg, ctx):
        """Reject i256 indices that cannot be represented as an i64 offset.

        LLVM truncates i256 to i64 by discarding the high bits.  Without this
        guard, an index such as 2**64 silently becomes 0 and passes the later
        bounds check.
        """
        if not self.debug_mode or self.to_llvm_type(idx.type) != "i256":
            return
        self.used_c_runtime.add("exit")
        base = res.lstrip("%")
        idx_op = self.operand(idx, materialize=False)
        bad = f"{base}_{tag}_wide_bad"
        ok = f"{base}_{tag}_wide_ok"
        max_i64 = str((1 << 63) - 1)
        min_i64 = str(-(1 << 63))
        if self._is_unsigned(idx.type):
            too_big = f"{res}_{tag}_wide_big"
            lines.append(f"{too_big} = icmp ugt i256 {idx_op}, {max_i64}")
            bad_cond = too_big
        else:
            too_big = f"{res}_{tag}_wide_big"
            too_small = f"{res}_{tag}_wide_small"
            lines.append(f"{too_big} = icmp sgt i256 {idx_op}, {max_i64}")
            lines.append(f"{too_small} = icmp slt i256 {idx_op}, {min_i64}")
            bad_cond = f"{res}_{tag}_wide_badcond"
            lines.append(f"{bad_cond} = or i1 {too_big}, {too_small}")
        lines.append(f"br i1 {bad_cond}, label %{bad}, label %{ok}")
        lines.append(f"{bad}:")
        msg_global = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1
        ctx_global = self._string_global(ctx)
        lines.append(
            f"  %{base}_{tag}_wide_msg = getelementptr inbounds "
            f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
        )
        lines.append(
            f"  call void @__threadon_debug_error(i8* %{base}_{tag}_wide_msg, i8* {ctx_global})"
        )
        lines.append("  unreachable")
        lines.append(f"{ok}:")
        self._advance_label(ok)

    def _emit_idx64_lines(self, res, tag, idx, lines, msg=None, ctx=None):
        if is_union_type(idx.type):
            idx_cast = f"{res}_{tag}_idx_cast"
            lines.extend(self._emit_union_cast_lines(idx_cast, "i64", idx, "Int64"))
            idx = SSAValue(idx_cast, "Int64")
        self._emit_wide_index_guard(
            res,
            tag,
            idx,
            lines,
            msg or "Error: List index out of bounds\n",
            ctx or f"{tag} index",
        )
        idx_llvm = self.to_llvm_type(idx.type)
        idx_op = self.operand(idx)
        idx64 = f"{res}_{tag}_idx64"
        max_i64 = str((1 << 63) - 1)
        unsigned = self._is_unsigned(idx.type)
        if idx_llvm == "i64":
            if unsigned:
                # A u64 above INT64_MAX becomes negative when reinterpreted as
                # i64, which would wrongly trigger negative-index handling.
                huge = f"{res}_{tag}_idxhuge"
                lines.append(f"{huge} = icmp ugt i64 {idx_op}, {max_i64}")
                lines.append(
                    f"{idx64} = select i1 {huge}, i64 {max_i64}, i64 {idx_op}"
                )
            else:
                lines.append(f"{idx64} = add i64 {idx_op}, 0")
        elif idx_llvm == "i256":
            if unsigned:
                huge = f"{res}_{tag}_idxhuge"
                clamped = f"{res}_{tag}_idxclamped"
                lines.append(f"{huge} = icmp ugt i256 {idx_op}, {max_i64}")
                lines.append(
                    f"{clamped} = select i1 {huge}, i256 {max_i64}, i256 {idx_op}"
                )
                lines.append(f"{idx64} = trunc i256 {clamped} to i64")
            else:
                lines.append(f"{idx64} = trunc i256 {idx_op} to i64")
        elif idx_llvm in INT_LLVM_BITS:
            ext = "zext" if unsigned else "sext"
            lines.append(
                f"{idx64} = {ext} {idx_llvm} {idx_op} to i64"
            )
        else:
            raise compile_error(
                f"list mutator index must be an integer, got {idx.type}"
            )
        return idx64

    def _emit_copy_range_lines(self, res, tag, pred_label, src_op, dst_op, count_reg, elem_llvm):
        base = f"{res.lstrip('%')}_{tag}"
        loop = f"{base}_loop"
        body = f"{base}_body"
        nxt = f"{base}_nxt"
        done = f"{base}_done"
        iphi = f"{res}_{tag}_iphi"
        lines = [
            f"br label %{loop}",
            f"{loop}:",
            f"{iphi} = phi i64 [ 0, %{pred_label} ], [ {iphi}_next, %{nxt} ]",
        ]
        cond = f"{res}_{tag}_cond"
        lines.append(f"{cond} = icmp sge i64 {iphi}, {count_reg}")
        lines.append(f"br i1 {cond}, label %{done}, label %{body}")
        lines.append(f"{body}:")
        sg = f"{res}_{tag}_sg"
        sv = f"{res}_{tag}_sv"
        lines.append(
            f"{sg} = getelementptr {elem_llvm}, {elem_llvm}* {src_op}, i64 {iphi}"
        )
        lines.append(f"{sv} = load {elem_llvm}, {elem_llvm}* {sg}")
        dg = f"{res}_{tag}_dg"
        lines.append(
            f"{dg} = getelementptr {elem_llvm}, {elem_llvm}* {dst_op}, i64 {iphi}"
        )
        lines.append(f"store {elem_llvm} {sv}, {elem_llvm}* {dg}")
        lines.append(f"br label %{nxt}")
        lines.append(f"{nxt}:")
        lines.append(f"{iphi}_next = add i64 {iphi}, 1")
        lines.append(f"br label %{loop}")
        lines.append(f"{done}:")
        return lines, done

    def _emit_list_append(self, res, args):
        obj, val = args
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        val_op = self.operand(val, materialize=False)
        box_lines = []
        if val.type != elem_type:
            val_op, box_lines = self._box_union_value(
                val_op, elem_type, val.type, elem_llvm
            )
        self.used_gc = True

        lenv = f"{res}_len"
        capv = f"{res}_cap"
        data = f"{res}_data"
        lines = [
            f"{lenv} = extractvalue {llvm_type} {obj_op}, 0",
            f"{capv} = extractvalue {llvm_type} {obj_op}, 1",
            f"{data} = extractvalue {llvm_type} {obj_op}, 2",
        ]
        new_len = f"{res}_nlen"
        lines.append(f"{new_len} = add i64 {lenv}, 1")
        lines.extend(box_lines)
        lines.extend(
            self._emit_retain_lines(f"{res}_app_r", val.type, val_op)
        )

        fast = f"{res.lstrip('%')}_appfast"
        slow = f"{res.lstrip('%')}_appslow"
        done = f"{res.lstrip('%')}_appdone"
        data_i8 = f"{res}_data_i8"
        uniq = f"{res}_uniq"
        has_cap = f"{res}_hascap"
        can_fast = f"{res}_canfast"
        lines.append(f"{data_i8} = bitcast {elem_llvm}* {data} to i8*")
        lines.append(f"{uniq} = call i64 @__threadon_gc_is_unique(i8* {data_i8})")
        lines.append(f"{res}_uniq_bool = icmp ne i64 {uniq}, 0")
        lines.append(f"{has_cap} = icmp ult i64 {lenv}, {capv}")
        lines.append(f"{can_fast} = and i1 {res}_uniq_bool, {has_cap}")
        lines.append(f"br i1 {can_fast}, label %{fast}, label %{slow}")

        # Fast path: unique buffer with spare capacity.
        lines.append(f"{fast}:")
        fgep = f"{res}_fgep"
        lines.append(f"{fgep} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {lenv}")
        lines.append(f"store {elem_llvm} {val_op}, {elem_llvm}* {fgep}")
        lines.extend(self._gc_barrier_lines(fgep, elem_llvm, "gcbla"))
        fv0 = f"{res}_fv0"
        fv1 = f"{res}_fv1"
        lines.append(f"{fv0} = insertvalue {llvm_type} {obj_op}, i64 {new_len}, 0")
        lines.append(f"{fv1} = insertvalue {llvm_type} {fv0}, i64 {capv}, 1")
        fres = f"{res}_fast"
        lines.append(f"{fres} = insertvalue {llvm_type} {fv1}, {elem_llvm}* {data}, 2")
        lines.append(f"br label %{done}")

        # Slow path: COW with amortized growth.
        lines.append(f"{slow}:")
        self._advance_label(slow)
        grow = f"{res}_grow"
        cap2 = f"{res}_cap2"
        cap4 = f"{res}_cap4"
        use_grow = f"{res}_usegrow"
        final_cap = f"{res}_fcap"
        lines.append(f"{grow} = mul i64 {capv}, 2")
        lines.append(f"{cap2} = icmp ugt i64 {grow}, {new_len}")
        lines.append(f"{cap4} = select i1 {cap2}, i64 {grow}, i64 {new_len}")
        lines.append(f"{use_grow} = icmp ult i64 {cap4}, 4")
        lines.append(f"{final_cap} = select i1 {use_grow}, i64 4, i64 {cap4}")
        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_tot"
        lines.append(f"{total} = mul i64 {final_cap}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{res}_ndata"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")

        copy_lines, copy_end = self._emit_copy_range_lines(
            res, "copy", slow, data, new_data, lenv, elem_llvm
        )
        lines.extend(copy_lines)

        gep = f"{res}_gep"
        lines.append(f"{gep} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {lenv}")
        lines.append(f"store {elem_llvm} {val_op}, {elem_llvm}* {gep}")
        lines.extend(self._gc_barrier_lines(gep, elem_llvm, "gcbla"))

        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {new_len}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {final_cap}, 1")
        sres = f"{res}_slow"
        lines.append(f"{sres} = insertvalue {llvm_type} {v1}, {elem_llvm}* {new_data}, 2")
        slow_end = copy_end if copy_end else slow
        lines.append(f"br label %{done}")

        lines.append(f"{done}:")
        self._advance_label(done)
        lines.append(
            f"{res} = phi {llvm_type} [ {fres}, %{fast} ], [ {sres}, %{slow_end} ]"
        )
        return lines

    def _emit_list_pop(self, res, args):
        obj = args[0]
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)

        lenv = f"{res}_len"
        capv = f"{res}_cap"
        data = f"{res}_data"
        lines = [
            f"{lenv} = extractvalue {llvm_type} {obj_op}, 0",
            f"{capv} = extractvalue {llvm_type} {obj_op}, 1",
            f"{data} = extractvalue {llvm_type} {obj_op}, 2",
        ]

        # Empty-list pop must be checked in every build: without this guard
        # ``len - 1`` becomes -1 and is passed to the allocator as an unsigned
        # size, which can corrupt memory in release builds.
        self.used_c_runtime.add("exit")
        msg = "Error: pop on empty list\n"
        msg_global = self._string_global(msg)
        msg_size = len(msg.encode("utf-8")) + 1
        ctx = self._string_global(f"List.pop on {obj_type}")
        bad = f"{res.lstrip('%')}_oob"
        ok = f"{res.lstrip('%')}_ok"
        oob = f"{res}_oobc"
        emsg = f"{res}_emsg"
        lines.append(f"{oob} = icmp eq i64 {lenv}, 0")
        lines.append(f"br i1 {oob}, label %{bad}, label %{ok}")
        lines.append(f"{bad}:")
        lines.append(
            f"{emsg} = getelementptr inbounds "
            f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
        )
        lines.append(f"call void @__threadon_debug_error(i8* {emsg}, i8* {ctx})")
        lines.append("unreachable")
        lines.append(f"{ok}:")
        self._advance_label(ok)

        new_len = f"{res}_nlen"
        lines.append(f"{new_len} = sub i64 {lenv}, 1")
        self.used_gc = True
        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_tot"
        lines.append(f"{total} = mul i64 {new_len}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{res}_ndata"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")
        pred = self._current_label()
        copy_lines, copy_end = self._emit_copy_range_lines(
            res, "popcp", pred, data, new_data, new_len, elem_llvm
        )
        lines.extend(copy_lines)
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {new_len}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {new_len}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {elem_llvm}* {new_data}, 2")
        if copy_end:
            self._advance_label(copy_end)
        return lines

    def _emit_list_insert(self, res, args):
        obj, idx, val = args
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        val_op = self.operand(val, materialize=False)

        lenv = f"{res}_len"
        capv = f"{res}_cap"
        data = f"{res}_data"
        lines = [
            f"{lenv} = extractvalue {llvm_type} {obj_op}, 0",
            f"{capv} = extractvalue {llvm_type} {obj_op}, 1",
            f"{data} = extractvalue {llvm_type} {obj_op}, 2",
        ]
        idx64 = self._emit_idx64_lines(res, "ins", idx, lines)

        clamped = f"{res}_cl0"
        negpick = f"{res}_cl1"
        neg0 = f"{res}_cl2"
        lower = f"{res}_cl3"
        oob = f"{res}_cl4"
        cidx = f"{res}_cl5"
        lines.append(f"{clamped} = add i64 {idx64}, {lenv}")
        negc = f"{res}_cl1c"
        lines.append(f"{negc} = icmp slt i64 {idx64}, 0")
        lines.append(
            f"{negpick} = select i1 {negc}, i64 {clamped}, i64 {idx64}"
        )
        lines.append(f"{neg0} = icmp slt i64 {negpick}, 0")
        lines.append(f"{lower} = select i1 {neg0}, i64 0, i64 {negpick}")
        lines.append(f"{oob} = icmp sgt i64 {lower}, {lenv}")
        lines.append(f"{cidx} = select i1 {oob}, i64 {lenv}, i64 {lower}")

        self.used_gc = True
        lines.extend(
            self._emit_retain_lines(f"{res}_ins_r", val.type, val_op)
        )
        new_len = f"{res}_nlen"
        lines.append(f"{new_len} = add i64 {lenv}, 1")
        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_tot"
        lines.append(f"{total} = mul i64 {new_len}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{res}_ndata"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")

        pred = self._current_label()
        copy1, done1 = self._emit_copy_range_lines(
            res, "pre", pred, data, new_data, cidx, elem_llvm
        )
        lines.extend(copy1)

        gep = f"{res}_gep"
        lines.append(
            f"{gep} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {cidx}"
        )
        lines.append(f"store {elem_llvm} {val_op}, {elem_llvm}* {gep}")
        lines.extend(self._gc_barrier_lines(gep, elem_llvm, "gcbli2"))

        rem = f"{res}_rem"
        lines.append(f"{rem} = sub i64 {lenv}, {cidx}")
        c1 = f"{res}_c1"
        lines.append(f"{c1} = add i64 {cidx}, 1")
        srcp = f"{res}_srcp"
        lines.append(
            f"{srcp} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {cidx}"
        )
        dstp = f"{res}_dstp"
        lines.append(
            f"{dstp} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {c1}"
        )
        copy2, _ = self._emit_copy_range_lines(
            res, "tail", done1, srcp, dstp, rem, elem_llvm
        )
        lines.extend(copy2)

        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {new_len}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {new_len}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {elem_llvm}* {new_data}, 2")
        return lines

    def _emit_list_remove(self, res, args):
        obj, val = args
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        obj_op = self.operand(obj)
        val_op = self.operand(val, materialize=False)
        box_lines = []
        if is_union_type(elem_type) and val.type != elem_type:
            val_op, box_lines = self._box_union_value(
                val_op, elem_type, val.type
            )

        lenv = f"{res}_len"
        capv = f"{res}_cap"
        data = f"{res}_data"
        lines = box_lines + [
            f"{lenv} = extractvalue {llvm_type} {obj_op}, 0",
            f"{capv} = extractvalue {llvm_type} {obj_op}, 1",
            f"{data} = extractvalue {llvm_type} {obj_op}, 2",
        ]

        base = res.lstrip('%')
        loop = f"{base}_fld"
        body = f"{base}_flb"
        nxt = f"{base}_fln"
        nf = f"{base}_flnf"
        found = f"{base}_flf"
        merge = f"{base}_flm"
        iphi = f"{res}_fip"

        pred = self._current_label()
        lines.append(f"br label %{loop}")
        lines.append(f"{loop}:")
        lines.append(
            f"{iphi} = phi i64 [ 0, %{pred} ], [ {iphi}_next, %{nxt} ]"
        )
        cond = f"{res}_flc"
        lines.append(f"{cond} = icmp sge i64 {iphi}, {lenv}")
        lines.append(f"br i1 {cond}, label %{nf}, label %{body}")
        lines.append(f"{body}:")
        gep = f"{res}_flg"
        ld = f"{res}_flld"
        lines.append(
            f"{gep} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {iphi}"
        )
        lines.append(f"{ld} = load {elem_llvm}, {elem_llvm}* {gep}")
        if is_union_type(elem_type):
            eq = self._emit_union_eq_lines(
                lines, f"{res}_flue", elem_type, ld, val_op
            )
        elif elem_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            self.used_c_runtime.add("strcmp")
            seq = f"{res}_fls"
            lines.append(f"{seq} = call i32 @strcmp(i8* {ld}, i8* {val_op})")
            eq = f"{res}_fle"
            lines.append(f"{eq} = icmp eq i32 {seq}, 0")
        elif (
            elem_llvm in INT_LLVM_BITS
            or elem_llvm == "i1"
            or elem_llvm in FLOAT_LLVM_TYPES
            or elem_llvm.endswith("*")
        ):
            if elem_llvm in FLOAT_LLVM_TYPES:
                eq = f"{res}_fle"
                lines.append(f"{eq} = fcmp oeq {elem_llvm} {ld}, {val_op}")
            else:
                eq = f"{res}_fle"
                lines.append(f"{eq} = icmp eq {elem_llvm} {ld}, {val_op}")
        else:
            raise compile_error(
                f"'remove' is not supported for list element type {elem_type}"
            )
        lines.append(f"br i1 {eq}, label %{found}, label %{nxt}")
        lines.append(f"{nxt}:")
        lines.append(f"{iphi}_next = add i64 {iphi}, 1")
        lines.append(f"br label %{loop}")
        lines.append(f"{nf}:")

        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: List.remove: element not found\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"List.remove on {obj_type}")
            emsg = f"{res}_emsg"
            lines.append(
                f"{emsg} = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(f"call void @__threadon_debug_error(i8* {emsg}, i8* {ctx})")
            lines.append("unreachable")
        else:
            lines.append(f"br label %{merge}")

        lines.append(f"{found}:")
        self.used_gc = True
        new_len = f"{res}_flnr"
        lines.append(f"{new_len} = sub i64 {lenv}, 1")
        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_flt"
        lines.append(f"{total} = mul i64 {new_len}, {size}")
        raw = f"{res}_flraw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{res}_flnd"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")

        copy1, done1 = self._emit_copy_range_lines(
            res, "bef", found, data, new_data, iphi, elem_llvm
        )
        lines.extend(copy1)

        p1 = f"{res}_fp1"
        lines.append(f"{p1} = add i64 {iphi}, 1")
        cnt0 = f"{res}_fcnt0"
        lines.append(f"{cnt0} = sub i64 {lenv}, {iphi}")
        cnt = f"{res}_fcnt"
        lines.append(f"{cnt} = sub i64 {cnt0}, 1")
        srcp = f"{res}_fsrc"
        lines.append(
            f"{srcp} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {p1}"
        )
        dstp = f"{res}_fdst"
        lines.append(
            f"{dstp} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {iphi}"
        )
        copy2, done = self._emit_copy_range_lines(
            res, "aft", done1, srcp, dstp, cnt, elem_llvm
        )
        lines.extend(copy2)
        v0 = f"{res}_flv"
        v1f = f"{res}_flv1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {new_len}, 0")
        lines.append(f"{v1f} = insertvalue {llvm_type} {v0}, i64 {new_len}, 1")
        res_f = f"{res}_flr"
        lines.append(
            f"{res_f} = insertvalue {llvm_type} {v1f}, {elem_llvm}* {new_data}, 2"
        )
        lines.append(f"br label %{merge}")
        lines.append(f"{merge}:")
        if self.debug_mode:
            lines.append(f"{res} = phi {llvm_type} [ {res_f}, %{done} ]")
        else:
            lines.append(
                f"{res} = phi {llvm_type} [ {res_f}, %{done} ], [ {obj_op}, %{nf} ]"
            )
        return lines

    def _emit_list_reserve(self, res, args):
        """Ensure list has at least `n` capacity without changing length.
        Returns the (potentially updated) list."""
        obj, n_val = args
        obj_type = obj.type
        elem_type = obj_type[5:-1]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj.type)
        obj_op = self.operand(obj)
        n_val_op = self.operand(n_val)

        # Ensure n is i64 for comparison with capacity
        n_op = f"{res}_n64"
        lines = [
            f"{n_op} = sext i32 {n_val_op} to i64"
        ]

        # Use a fresh prefix to avoid conflicts with "res" literal
        prefix = self._fresh_reg("lrsv")
        lenv = f"{prefix}_len"
        capv = f"{prefix}_cap"
        data = f"{prefix}_data"
        lines.append(
            f"{prefix}_len = extractvalue {llvm_type} {obj_op}, 0"
        )
        lines.append(
            f"{prefix}_cap = extractvalue {llvm_type} {obj_op}, 1"
        )
        lines.append(
            f"{prefix}_data = extractvalue {llvm_type} {obj_op}, 2"
        )

        # For reserve, always reallocate (simpler, avoids complex control flow)
        # This is fine since reserve is typically called on empty/small lists
        size = self._llvm_sizeof(elem_llvm)
        total = f"{prefix}_total"
        lines.append(f"{total} = mul i64 {n_op}, {size}")
        raw = f"{prefix}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        new_data = f"{prefix}_ndata"
        lines.append(f"{new_data} = bitcast i8* {raw} to {elem_llvm}*")
        
        # Copy existing elements to new buffer (inline loop)
        prefix_nopct = prefix.lstrip('%')
        copy_loop = f"{prefix_nopct}_copy_loop"
        copy_done = f"{prefix_nopct}_copy_done"
        iphi = f"{prefix}_copy_iphi"
        
        # Pre-header for the copy loop
        pre_copy = f"{prefix_nopct}_precopy"
        lines.append(f"br label %{prefix_nopct}_precopy")
        lines.append(f"{prefix_nopct}_precopy:")
        lines.append(f"br label %{copy_loop}")
        lines.append(f"{copy_loop}:")
        lines.append(f"{iphi} = phi i64 [ 0, %{prefix_nopct}_precopy ], [ {iphi}_next, %{prefix_nopct}_copy_nxt ]")
        cond = f"{prefix}_copy_cond"
        lines.append(f"{cond} = icmp sge i64 {iphi}, {lenv}")
        lines.append(f"br i1 {cond}, label %{prefix_nopct}_copy_done, label %{prefix_nopct}_copy_body")
        
        lines.append(f"{prefix_nopct}_copy_body:")
        src_gep = f"{prefix}_copy_sg"
        lines.append(f"{src_gep} = getelementptr {elem_llvm}, {elem_llvm}* {data}, i64 {iphi}")
        lines.append(f"{prefix}_copy_sv = load {elem_llvm}, {elem_llvm}* {src_gep}")
        dst_gep = f"{prefix}_copy_dg"
        lines.append(f"{dst_gep} = getelementptr {elem_llvm}, {elem_llvm}* {new_data}, i64 {iphi}")
        lines.append(f"store {elem_llvm} {prefix}_copy_sv, {elem_llvm}* {dst_gep}")
        lines.append(f"br label %{prefix_nopct}_copy_nxt")
        
        lines.append(f"{prefix_nopct}_copy_nxt:")
        lines.append(f"{iphi}_next = add i64 {iphi}, 1")
        lines.append(f"br label %{prefix_nopct}_copy_loop")
        
        lines.append(f"{prefix_nopct}_copy_done:")
        
        # Release old buffer
        old_data_i8 = f"{prefix}_old_i8"
        lines.append(f"{old_data_i8} = bitcast {elem_llvm}* {data} to i8*")
        lines.append(f"call void @__threadon_gc_release(i8* {old_data_i8})")
        
        # Build new list with new buffer - use temporary names for insertvalue chain
        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {lenv}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {n_op}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {elem_llvm}* {new_data}, 2")
        return lines

    def _emit_list_with_capacity(self, res, args):
        """Create a new empty list with reserved capacity."""
        obj, n_val = args
        obj_type = obj.type
        elem_type = obj_type[5:-1]  # obj is List[T]
        elem_llvm = self.to_llvm_type(elem_type)
        llvm_type = self.to_llvm_type(obj_type)
        lines = []
        n_op = self._emit_idx64_lines(res, "cap", n_val, lines)

        size = self._llvm_sizeof(elem_llvm)
        total = f"{res}_total"
        lines.append(f"{total} = mul i64 {n_op}, {size}")
        raw = f"{res}_raw"
        lines.append(f"{raw} = call i8* @__threadon_gc_alloc(i64 {total}, i64 0)")
        data = f"{res}_data"
        lines.append(f"{data} = bitcast i8* {raw} to {elem_llvm}*")

        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 0, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, i64 {n_op}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {elem_llvm}* {data}, 2")
        return lines

    def _parse_dict_kv_types(self, dict_type):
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
        if comma_idx is not None:
            key_type = inner[:comma_idx].strip()
            val_type = inner[comma_idx + 1:].strip()
        else:
            key_type = "Unknown"
            val_type = "Unknown"
        return key_type, val_type

    def _emit_dict_init(self, res, rtype, instr):
        key_type = instr.args[0]
        val_type = instr.args[1]
        all_args = instr.args[2:]
        n = len(all_args) // 2
        keys = all_args[:n]
        vals = all_args[n:]
        n = len(keys)
        key_llvm = self.to_llvm_type(key_type)
        val_llvm = self.to_llvm_type(val_type)
        self.used_gc = True
        lines = []

        key_total = n * self._llvm_sizeof(key_llvm)
        keys_raw = f"{res}_kr"
        lines.append(f"{keys_raw} = call i8* @__threadon_gc_alloc(i64 {key_total}, i64 0)")
        keys_data = f"{res}_kd"
        lines.append(f"{keys_data} = bitcast i8* {keys_raw} to {key_llvm}*")

        val_total = n * self._llvm_sizeof(val_llvm)
        vals_raw = f"{res}_vr"
        lines.append(f"{vals_raw} = call i8* @__threadon_gc_alloc(i64 {val_total}, i64 0)")
        vals_data = f"{res}_vd"
        lines.append(f"{vals_data} = bitcast i8* {vals_raw} to {val_llvm}*")

        for i, (k, v) in enumerate(zip(keys, vals)):
            kval = self.operand(k)
            vval = self.operand(v)
            lines.extend(self._emit_retain_lines(f"{res}_dik{i}", k.type, kval))
            lines.extend(self._emit_retain_lines(f"{res}_div{i}", v.type, vval))
            if i == 0:
                lines.append(f"store {key_llvm} {kval}, {key_llvm}* {keys_data}")
                lines.extend(self._gc_barrier_lines(keys_data, key_llvm, "gcbdik"))
                lines.append(f"store {val_llvm} {vval}, {val_llvm}* {vals_data}")
                lines.extend(self._gc_barrier_lines(vals_data, val_llvm, "gcbdiv"))
            else:
                kptr = f"{res}_kp{i}"
                vptr = f"{res}_vp{i}"
                lines.append(
                    f"{kptr} = getelementptr {key_llvm}, {key_llvm}* {keys_data}, i64 {i}"
                )
                lines.append(f"store {key_llvm} {kval}, {key_llvm}* {kptr}")
                lines.extend(self._gc_barrier_lines(kptr, key_llvm, "gcbdik"))
                lines.append(
                    f"{vptr} = getelementptr {val_llvm}, {val_llvm}* {vals_data}, i64 {i}"
                )
                lines.append(f"store {val_llvm} {vval}, {val_llvm}* {vptr}")
                lines.extend(self._gc_barrier_lines(vptr, val_llvm, "gcbdiv"))

        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {rtype} undef, i64 {n}, 0")
        lines.append(f"{v1} = insertvalue {rtype} {v0}, {key_llvm}* {keys_data}, 1")
        lines.append(f"{res} = insertvalue {rtype} {v1}, {val_llvm}* {vals_data}, 2")
        return lines

    def _emit_dict_get(self, res, instr):
        obj = instr.args[0]
        key = instr.args[1]
        key_type, val_type = self._parse_dict_kv_types(obj.type)
        key_llvm = self.to_llvm_type(key_type)
        val_llvm = self.to_llvm_type(val_type)
        llvm_type = self.to_llvm_type(obj.type)
        obj_op = self.operand(obj)
        key_op = self.operand(key)

        count = f"{res}_cnt"
        keys = f"{res}_kd"
        vals = f"{res}_vd"
        lines = [
            f"{count} = extractvalue {llvm_type} {obj_op}, 0",
            f"{keys} = extractvalue {llvm_type} {obj_op}, 1",
            f"{vals} = extractvalue {llvm_type} {obj_op}, 2",
        ]

        base = res.lstrip('%')
        loop_label = f"{base}_loop"
        body_label = f"{base}_body"
        found_label = f"{base}_found"
        notfound_label = f"{base}_nf"
        merge_label = f"{base}_merge"
        i_var = f"{res}_i"
        iphi = f"{res}_iphi"
        pred_label = self._current_label()

        lines.append(f"br label %{loop_label}")
        self._advance_label(loop_label)
        lines.append(f"{loop_label}:")
        nxt_label = f"{base}_nxt"
        lines.append(f"{iphi} = phi i64 [ 0, %{pred_label} ], [ {i_var}_next, %{nxt_label} ]")
        cmp = f"{res}_cmp"
        lines.append(f"{cmp} = icmp sge i64 {iphi}, {count}")
        lines.append(f"br i1 {cmp}, label %{notfound_label}, label %{body_label}")
        lines.append(f"{body_label}:")

        kgep = f"{res}_kg"
        loaded_key = f"{res}_lk"
        lines.append(
            f"{kgep} = getelementptr {key_llvm}, {key_llvm}* {keys}, i64 {iphi}"
        )
        lines.append(f"{loaded_key} = load {key_llvm}, {key_llvm}* {kgep}")

        if is_union_type(key_type):
            keq = self._emit_union_eq_lines(
                lines, f"{res}_get", key_type, loaded_key, key_op
            )
        elif key_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            self.used_c_runtime.add("strcmp")
            eq = f"{res}_eq"
            lines.append(
                f"{eq} = call i32 @strcmp(i8* {loaded_key}, i8* {key_op})"
            )
            keq = f"{res}_keq"
            lines.append(f"{keq} = icmp eq i32 {eq}, 0")
        elif key_llvm in FLOAT_LLVM_TYPES:
            keq = f"{res}_keq"
            lines.append(f"{keq} = fcmp oeq {key_llvm} {loaded_key}, {key_op}")
        else:
            keq = f"{res}_keq"
            lines.append(f"{keq} = icmp eq {key_llvm} {loaded_key}, {key_op}")

        lines.append(f"br i1 {keq}, label %{found_label}, label %{base}_nxt")
        lines.append(f"{base}_nxt:")
        lines.append(f"{i_var}_next = add i64 {iphi}, 1")
        lines.append(f"br label %{loop_label}")
        lines.append(f"{found_label}:")

        vgep = f"{res}_vg"
        found_val = f"{res}_fval"
        lines.append(
            f"{vgep} = getelementptr {val_llvm}, {val_llvm}* {vals}, i64 {iphi}"
        )
        lines.append(f"{found_val} = load {val_llvm}, {val_llvm}* {vgep}")
        lines.extend(
            self._emit_retain_lines(f"{res}_dget_r", val_type, found_val)
        )
        lines.append(f"br label %{merge_label}")
        lines.append(f"{notfound_label}:")

        if self.debug_mode:
            self.used_c_runtime.add("exit")
            msg = "Error: KeyError: dict key not found\n"
            msg_global = self._string_global(msg)
            msg_size = len(msg.encode("utf-8")) + 1
            ctx = self._string_global(f"Dict index on {obj.type}")
            nf_msg = f"{res}_emsg"
            lines.append(
                f"{nf_msg} = getelementptr inbounds "
                f"[{msg_size} x i8], [{msg_size} x i8]* {msg_global}, i64 0, i64 0"
            )
            lines.append(
                f"call void @__threadon_debug_error(i8* {nf_msg}, i8* {ctx})"
            )
            lines.append("unreachable")
            lines.append(f"{merge_label}:")
            lines.append(f"{res} = phi {val_llvm} [ {found_val}, %{found_label} ]")
        else:
            lines.append(f"br label %{merge_label}")
            lines.append(f"{merge_label}:")
            lines.append(
                f"{res} = phi {val_llvm} [ {found_val}, %{found_label} ], [ zeroinitializer, %{notfound_label} ]"
            )

        return lines

    def _emit_dict_set(self, res, instr):
        obj = instr.args[0]
        key = instr.args[1]
        val = instr.args[2]
        key_type, val_type = self._parse_dict_kv_types(obj.type)
        key_llvm = self.to_llvm_type(key_type)
        val_llvm = self.to_llvm_type(val_type)
        llvm_type = self.to_llvm_type(obj.type)
        obj_op = self.operand(obj)
        key_op = self.operand(key)
        val_op = self.operand(val, materialize=False)

        old_count = f"{res}_oc"
        old_keys = f"{res}_okd"
        old_vals = f"{res}_ovd"
        lines = [
            f"{old_count} = extractvalue {llvm_type} {obj_op}, 0",
            f"{old_keys} = extractvalue {llvm_type} {obj_op}, 1",
            f"{old_vals} = extractvalue {llvm_type} {obj_op}, 2",
        ]

        self.used_gc = True
        new_count = f"{res}_nc"
        lines.append(f"{new_count} = add i64 {old_count}, 1")

        key_size = self._llvm_sizeof(key_llvm)
        val_size = self._llvm_sizeof(val_llvm)

        key_total = f"{res}_kt"
        lines.append(f"{key_total} = mul i64 {new_count}, {key_size}")
        keys_raw = f"{res}_kr"
        lines.append(f"{keys_raw} = call i8* @__threadon_gc_alloc(i64 {key_total}, i64 0)")
        new_keys = f"{res}_nkd"
        lines.append(f"{new_keys} = bitcast i8* {keys_raw} to {key_llvm}*")

        val_total = f"{res}_vt"
        lines.append(f"{val_total} = mul i64 {new_count}, {val_size}")
        vals_raw = f"{res}_vr"
        lines.append(f"{vals_raw} = call i8* @__threadon_gc_alloc(i64 {val_total}, i64 0)")
        new_vals = f"{res}_nvd"
        lines.append(f"{new_vals} = bitcast i8* {vals_raw} to {val_llvm}*")

        base = res.lstrip('%')
        loop_label = f"{base}_loop"
        body_label = f"{base}_body"
        done_label = f"{base}_done"
        nxt_label = f"{base}_nxt"
        iphi = f"{res}_iphi"
        i_var = f"{res}_i"

        pred_label = self._current_label()

        lines.append(f"br label %{loop_label}")
        self._advance_label(loop_label)
        lines.append(f"{loop_label}:")
        lines.append(f"{iphi} = phi i64 [ 0, %{pred_label} ], [ {i_var}_next, %{nxt_label} ]")
        cmp = f"{res}_cmp"
        lines.append(f"{cmp} = icmp sge i64 {iphi}, {old_count}")
        lines.append(f"br i1 {cmp}, label %{done_label}, label %{body_label}")
        lines.append(f"{body_label}:")
        self._advance_label(body_label)

        okgep = f"{res}_okg"
        old_loaded = f"{res}_ol"
        lines.append(
            f"{okgep} = getelementptr {key_llvm}, {key_llvm}* {old_keys}, i64 {iphi}"
        )
        lines.append(f"{old_loaded} = load {key_llvm}, {key_llvm}* {okgep}")

        if is_union_type(key_type):
            keq = self._emit_union_eq_lines(
                lines, f"{res}_set", key_type, old_loaded, key_op
            )
        elif key_type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString"):
            self.used_c_runtime.add("strcmp")
            seq = f"{res}_seq"
            lines.append(
                f"{seq} = call i32 @strcmp(i8* {old_loaded}, i8* {key_op})"
            )
            keq = f"{res}_keq"
            lines.append(f"{keq} = icmp eq i32 {seq}, 0")
        elif key_llvm in FLOAT_LLVM_TYPES:
            keq = f"{res}_keq"
            lines.append(f"{keq} = fcmp oeq {key_llvm} {old_loaded}, {key_op}")
        else:
            keq = f"{res}_keq"
            lines.append(f"{keq} = icmp eq {key_llvm} {old_loaded}, {key_op}")

        lines.append(f"br i1 {keq}, label %{done_label}, label %{nxt_label}")
        lines.append(f"{nxt_label}:")
        lines.append(f"{i_var}_next = add i64 {iphi}, 1")
        lines.append(f"br label %{loop_label}")
        search_pred = self._current_label()
        lines.append(f"{done_label}:")

        iphi_final = f"{res}_iphi_f"
        lines.append(
            f"{iphi_final} = phi i64 [ {iphi}, %{search_pred} ], [ {old_count}, %{loop_label} ]"
        )
        found_flag = f"{res}_found"
        lines.append(
            f"{found_flag} = phi i1 [ true, %{search_pred} ], [ false, %{loop_label} ]"
        )
        actual_count = f"{res}_ac"
        lines.append(
            f"{actual_count} = select i1 {found_flag}, i64 {old_count}, i64 {new_count}"
        )

        cpy_loop = f"{base}_cpy"
        cpy_body = f"{base}_cpyb"
        cpy_nxt = f"{base}_cpyn"
        cpy_done = f"{base}_cpyd"
        ci = f"{res}_ci"
        ciphi = f"{res}_ciphi"

        lines.append(f"br label %{cpy_loop}")
        lines.append(f"{cpy_loop}:")
        lines.append(f"{ciphi} = phi i64 [ 0, %{done_label} ], [ {ci}_next, %{cpy_nxt} ]")
        ccmp = f"{res}_ccmp"
        lines.append(f"{ccmp} = icmp sge i64 {ciphi}, {old_count}")
        lines.append(f"br i1 {ccmp}, label %{cpy_done}, label %{cpy_body}")
        lines.append(f"{cpy_body}:")

        ck_src = f"{res}_cks"
        ck_dst = f"{res}_ckd"
        lines.append(
            f"{ck_src} = getelementptr {key_llvm}, {key_llvm}* {old_keys}, i64 {ciphi}"
        )
        lines.append(
            f"{ck_dst} = getelementptr {key_llvm}, {key_llvm}* {new_keys}, i64 {ciphi}"
        )
        ck_val = f"{res}_ckv"
        lines.append(f"{ck_val} = load {key_llvm}, {key_llvm}* {ck_src}")
        lines.extend(
            self._emit_retain_lines(self._fresh_reg("dsk"), key_type, ck_val)
        )
        lines.append(f"store {key_llvm} {ck_val}, {key_llvm}* {ck_dst}")
        lines.extend(self._gc_barrier_lines(ck_dst, key_llvm, "gcbdsk"))

        cv_src = f"{res}_cvs"
        cv_dst = f"{res}_cvd"
        lines.append(
            f"{cv_src} = getelementptr {val_llvm}, {val_llvm}* {old_vals}, i64 {ciphi}"
        )
        lines.append(
            f"{cv_dst} = getelementptr {val_llvm}, {val_llvm}* {new_vals}, i64 {ciphi}"
        )
        cv_val = f"{res}_cvv"
        lines.append(f"{cv_val} = load {val_llvm}, {val_llvm}* {cv_src}")
        lines.extend(
            self._emit_retain_lines(self._fresh_reg("dsv"), val_type, cv_val)
        )
        lines.append(f"store {val_llvm} {cv_val}, {val_llvm}* {cv_dst}")
        lines.extend(self._gc_barrier_lines(cv_dst, val_llvm, "gcbdsv"))

        lines.append(f"{ci}_next = add i64 {ciphi}, 1")
        lines.append(f"br label %{cpy_nxt}")
        lines.append(f"{cpy_nxt}:")
        lines.append(f"br label %{cpy_loop}")
        lines.append(f"{cpy_done}:")

        kgend = f"{res}_kgend"
        lines.append(
            f"{kgend} = getelementptr {key_llvm}, {key_llvm}* {new_keys}, i64 {iphi_final}"
        )
        lines.extend(
            self._emit_retain_lines(self._fresh_reg("dns"), key.type, key_op)
        )
        lines.append(f"store {key_llvm} {key_op}, {key_llvm}* {kgend}")
        lines.extend(self._gc_barrier_lines(kgend, key_llvm, "gcbdsk"))
        vgend = f"{res}_vgend"
        lines.append(
            f"{vgend} = getelementptr {val_llvm}, {val_llvm}* {new_vals}, i64 {iphi_final}"
        )
        lines.extend(
            self._emit_retain_lines(self._fresh_reg("dnv"), val.type, val_op)
        )
        lines.append(f"store {val_llvm} {val_op}, {val_llvm}* {vgend}")
        lines.extend(self._gc_barrier_lines(vgend, val_llvm, "gcbdsv"))

        v0 = f"{res}_v0"
        v1 = f"{res}_v1"
        lines.append(f"{v0} = insertvalue {llvm_type} undef, i64 {actual_count}, 0")
        lines.append(f"{v1} = insertvalue {llvm_type} {v0}, {key_llvm}* {new_keys}, 1")
        lines.append(f"{res} = insertvalue {llvm_type} {v1}, {val_llvm}* {new_vals}, 2")
        return lines

    def _emit_extractvalue(self, res, rtype, instr):
        src = instr.args[0]
        idx = instr.args[1]
        src_op = self.operand(src)
        src_type = self.to_llvm_type(src.type)
        return f"{res} = extractvalue {src_type} {src_op}, {idx}"

    def _emit_select(self, res, instr):
        cond = self.operand(instr.args[0])
        tval = self.operand(instr.args[1], materialize=False)
        fval = self.operand(instr.args[2], materialize=False)
        ttype = self.to_llvm_type(instr.args[1].type)
        return f"{res} = select i1 {cond}, {ttype} {tval}, {ttype} {fval}"

    def emit_terminator(self, term):
        op = term.op
        if op == "br":
            return f"br label %{term.args[0]}"
        if op == "cond_br":
            cond = self.operand(term.args[0])
            return f"br i1 {cond}, label %{term.args[1]}, label %{term.args[2]}"
        if op == "ret":
            val = self.operand(term.args[0])
            vtype = self.to_llvm_type(term.args[0].type)
            return f"ret {vtype} {val}"
        if op == "ret_void":
            return "ret void"
        return f"; UNHANDLED TERMINATOR: {op}"


    def operand(self, val, materialize=True):
        if isinstance(val, SSAValue):
            if (
                materialize
                and self.templates_enabled
                and val.type in ("String", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString")
            ):
                tmp = f"%rt{self._tmp_seq}"
                self._tmp_seq += 1
                self.out.append(
                    f"{tmp} = call i8* "
                    f"@__threadon_tmpl_read(i8* {val.name})"
                )
                return tmp
            return val.name
        if isinstance(val, bool):
            return "true" if val else "false"
        if isinstance(val, str):
            if val.startswith('"'):
                return val
            return val
        if isinstance(val, (int, float)):
            return str(val)
        return str(val)
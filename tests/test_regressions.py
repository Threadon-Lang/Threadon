"""Regression tests for compiler, CLI and tooling bugs fixed in Threadon.

Each test names a concrete failure mode that used to produce invalid IR,
silent misbehaviour or a poor command-line experience.
"""
import itertools
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from compiler.threadon import __main__ as cli
from compiler.threadon import errors as error_module
from compiler.threadon.checker import CombinedChecker, UnreachableChecker
from compiler.threadon.compiler import compile_source
from compiler.threadon.importer import Importer
from compiler.threadon.optimalise_ir import IROptimizer
from compiler.threadon.parser import Parser
from compiler.threadon.to_high_ir import (
    IRBlock,
    IRFunction,
    IRInstr,
    IRModule,
    SSAValue,
    SSABuilder,
)
from compiler.threadon.to_llvm_ir import LLVMIRCompiler

ROOT = Path(__file__).resolve().parents[1]

_counter = itertools.count()


def new_value(type_="Int32"):
    return SSAValue(f"%reg{next(_counter)}", type_)


def const(value, type_="Int32"):
    return IRInstr("const", [value], result=new_value(type_))


def instr(op, args, type_="Int32"):
    return IRInstr(op, list(args), result=new_value(type_))


def block(label, instructions=(), terminator=None):
    result = IRBlock(label)
    for item in instructions:
        result.add_instr(item)
    if terminator is not None:
        result.set_terminator(terminator)
    return result


def function(*blocks, name="f", return_type="Int32"):
    result = IRFunction(name, [], return_type)
    for item in blocks:
        result.add_block(item)
    return result


def compile_ir(source, **kwargs):
    return compile_source(source, importer=Importer(), **kwargs)


def build_module(source):
    ast = Parser().parse(source)
    CombinedChecker().run_all(ast)
    return SSABuilder().build_from_ast(ast)


def entry_ops(module):
    return [i.op for i in module.funcs[0].blocks[0].instructions]


# --- list.pop() on an empty list --------------------------------------------

POP_SOURCE = """\
def main() -> Int32
    xs: List[Int32] = []
    xs.pop()
    return 0
"""


@pytest.mark.parametrize("debug_mode", [False, True])
def test_pop_on_empty_list_is_checked_in_every_build(debug_mode):
    ir = compile_ir(POP_SOURCE, debug_mode=debug_mode)
    assert "@__threadon_debug_error" in ir
    oob_line = next(line for line in ir.splitlines() if "_oobc = icmp eq i64" in line)
    assert ", 0" in oob_line
    branch = next(line for line in ir.splitlines() if "br i1" in line and "_oobc" in line)
    assert "_oob" in branch and "_ok" in branch


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_pop_on_empty_list_exits_with_runtime_error():
    from compile_test import run_llvm

    result = run_llvm(compile_ir(POP_SOURCE))
    assert result.returncode == 1
    assert "pop on empty list" in result.stderr


# --- thread handle table ----------------------------------------------------

THREAD_SOURCE = """\
counter: Int8 = 0
thread T() on True:
    counter += 1
def main() -> Int32
    return 0
"""


def test_thread_registration_checks_the_fixed_handle_table_size():
    ir = compile_ir(THREAD_SOURCE)
    assert "@__threadon_thread_handles = internal global [1024 x i64]" in ir
    assert "%full = icmp uge i64 %old, 1024" in ir
    assert "too_many_threads:" in ir
    lines = ir.splitlines()
    guard = next(i for i, line in enumerate(lines) if "icmp uge i64 %old" in line)
    store = next(i for i, line in enumerate(lines) if "%idx = getelementptr" in line and "%old" in line)
    assert guard < store


# --- release plan failures --------------------------------------------------

def test_release_plan_failure_is_reported_instead_of_being_swallowed(monkeypatch):
    def broken_plan(self, func):
        raise RuntimeError("broken ownership graph")

    monkeypatch.setattr(LLVMIRCompiler, "_compute_release_plan", broken_plan)
    with pytest.raises(SystemExit, match="internal error while computing the release plan"):
        compile_ir("def main() -> Int32\n    return 0\n")


# --- optimizer traps --------------------------------------------------------

def test_trapping_arithmetic_is_not_treated_as_pure():
    opt = IROptimizer()
    for op in ("div", "floordiv", "mod", "pow"):
        assert opt._is_pure(op) is False, op
    for op in ("add", "sub", "mul"):
        assert opt._is_pure(op) is True, op


def test_unused_division_is_not_dead_code():
    module = build_module(
        """\
def f(x: Int32) -> Int32
    y: Int32 = 8 // x
    return 7
"""
    )
    IROptimizer().optimize(module)
    assert "floordiv" in entry_ops(module)


def test_if_conversion_keeps_a_trapping_branch():
    module = build_module(
        """\
def f(x: Int32) -> Int32
    if x > 0:
        r: Int32 = 10 // x
    else:
        r: Int32 = 20
    return r
"""
    )
    IROptimizer().optimize(module)
    func = module.funcs[0]
    assert func.blocks[0].terminator.op == "cond_br"
    assert any(i.op == "floordiv" for b in func.blocks for i in b.instructions)


def test_bitwise_reassociation_folds_with_bitwise_operators():
    x = new_value("UInt32")
    three = const(3, "UInt32")
    four = const(4, "UInt32")
    inner = instr("bit_and", [x, three.result], "UInt32")
    outer = instr("bit_and", [inner.result, four.result], "UInt32")
    func = function(block("entry", [three, four, inner, outer], IRInstr("ret", [outer.result])))
    opt = IROptimizer()
    opt.func = func

    assert opt._reassociation() is True
    folded = opt._get_const_value(outer.args[1])
    assert folded == 0  # 3 & 4, not 3 * 4
    assert outer.args[1].type == "UInt32"  # result type, not operand type


# --- entry point and checker ------------------------------------------------

MAIN_WITH_PARAMS = """\
def main(x: Int32) -> Int32
    return x
"""


def test_main_with_parameters_is_rejected_by_checker_and_compiler():
    with pytest.raises(SystemExit, match="cannot take parameters"):
        CombinedChecker().run_all(Parser().parse(MAIN_WITH_PARAMS))
    with pytest.raises(Exception, match="cannot take parameters"):
        compile_ir(MAIN_WITH_PARAMS)


def test_unreachable_checker_handles_duplicate_statements():
    func = Parser().parse(
        """\
def f(x: Int32) -> Int32
    print("same")
    print("same")
    return 0
"""
    )[0]
    blocks = UnreachableChecker().build_cfg(func)
    entry = blocks[0]
    assert len(entry["stmts"]) == 3
    assert all(reachable for _, reachable in entry["stmts"])
    assert not any(block["name"] != "entry" for block in blocks)


def test_keyboard_interrupt_is_not_rewrapped_as_a_compiler_error(monkeypatch):
    importer = Importer()

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(importer, "load_main", interrupt)
    with pytest.raises(KeyboardInterrupt):
        compile_source("def main() -> Int32\n    return 0\n", importer=importer)


# --- CLI experience ---------------------------------------------------------

def test_help_lists_project_commands(capsys):
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for needle in ("project commands:", "init NAME", "add NAME PATH", "cache"):
        assert needle in out


def test_init_creates_a_project_directory(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init", "demo"]) == 0
    assert (tmp_path / "demo" / "threadon.toml").is_file()
    assert (tmp_path / "demo" / "src" / "main.th").is_file()

    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    assert cli.main(["init", "local", "--here"]) == 0
    assert (here / "threadon.toml").is_file()


def test_missing_external_tool_gets_a_clean_diagnostic(monkeypatch):
    def missing(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.subprocess, "run", missing)
    with pytest.raises(SystemExit, match="'lli' was not found"):
        cli.run_llvm("define i32 @main() { ret i32 0 }")
    with pytest.raises(SystemExit, match="'llc' was not found"):
        cli.build_executable("define i32 @main() { ret i32 0 }", "prog")


def test_build_executable_compiles_extra_native_sources(monkeypatch, tmp_path):
    source = tmp_path / "native.c"
    extra = tmp_path / "bridge.cpp"
    source.write_text("//")
    extra.write_text("//")
    toolchain = SimpleNamespace(
        name="c", compiler="gcc", object_args=["-c"], object_ext="o", cxx=False,
    )
    mod = SimpleNamespace(
        name="native", is_native=True, toolchain=toolchain, native_source=source,
        manifest_dir=tmp_path, links=[], flags=[], extra_sources=[extra],
    )
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    cli.build_executable("ir", tmp_path / "prog", native=[mod])
    compile_cmd = next(cmd for cmd in calls if "-c" in cmd)
    assert str(source) in compile_cmd
    assert str(extra) in compile_cmd


def test_native_shared_library_is_rebuilt_when_sources_change(monkeypatch, tmp_path):
    import os
    import time

    source = tmp_path / "m.c"
    source.write_text("int x;")
    cached = tmp_path / "m.so"
    cached.write_bytes(b"so")
    old = time.time() - 3600
    os.utime(cached, (old, old))
    toolchain = SimpleNamespace(
        name="c", compiler="gcc", shared_args=["-shared", "-fPIC"],
        object_args=["-c"], object_ext="o", cxx=False,
    )
    mod = SimpleNamespace(
        name="m", is_native=True, toolchain=toolchain, native_source=source,
        manifest_dir=tmp_path, links=[], flags=[], extra_sources=[],
    )
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    libs = cli.build_native_shared_libs([mod], output_dir=tmp_path)
    assert calls, "a stale .so must be rebuilt"
    assert libs[0] == tmp_path / "libm.so"

    os.utime(source, (old, old))
    calls.clear()
    libs = cli.build_native_shared_libs([mod], output_dir=tmp_path)
    assert calls == [], "an up-to-date .so must be reused"
    assert libs[0] == cached


def test_no_color_is_honoured_and_colors_default_to_tty(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    stderr = SimpleNamespace(isatty=lambda: False)
    monkeypatch.setattr(error_module.sys, "stderr", stderr)
    assert error_module.use_color() is False

    stderr.isatty = lambda: True
    assert error_module.use_color() is True

    monkeypatch.setenv("NO_COLOR", "1")
    assert error_module.use_color() is False

    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    stderr.isatty = lambda: False
    assert error_module.use_color() is True


# --- CI configuration -------------------------------------------------------

def test_ci_runs_pytest_from_the_checkout_and_preflights_llvm():
    workflow = (ROOT / ".github/workflows/python-package.yml").read_text()
    assert "python -m pytest" in workflow
    assert "command -v lli" in workflow
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'pythonpath = ["."]' in pyproject


# --- unions inside collections ----------------------------------------------

UNION_SOURCE = """\
def main() -> Int32:
    xs: List[Int32 | Float32] = [5, 2.5, 7]
    d: Dict[String, Int32 | Float32] = {"a": 5, "b": 2.5}
    print(xs)
    print(d)
    return 0
"""


def test_union_collection_types_are_registered_and_sized():
    ir = compile_ir(UNION_SOURCE)
    assert ir.count("%union") >= 2
    assert "__threadon_union_str_" in ir
    c = LLVMIRCompiler()
    c.compile(IRModule())
    c._register_nested_unions("List[Union[Int32|Float32]]")
    size, align = c._size_and_align(c.to_llvm_type("List[Union[Int32|Float32]]"))
    assert size > 0 and align > 0


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_union_collections_print_their_concrete_values():
    from compile_test import run_llvm

    result = run_llvm(compile_ir(UNION_SOURCE))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[5, 2.500000, 7]\n{a: 5, b: 2.500000}\n"


UNION_MUTATIONS = [
    (
        "append",
        """\
def main() -> Int32:
    xs: List[Int32 | Float32] = []
    xs.append(5)
    xs.append(2.5)
    print(xs)
    return 0
""",
        "[5, 2.500000]\n",
    ),
    (
        "insert",
        """\
def main() -> Int32:
    xs: List[Int32 | Float32] = [1, 2.5]
    xs.insert(1, 9)
    print(xs)
    return 0
""",
        "[1, 9, 2.500000]\n",
    ),
    (
        "index_assign",
        """\
def main() -> Int32:
    xs: List[Int32 | Float32] = [1, 2.5]
    xs[0] = 8
    print(xs)
    print(xs[0])
    return 0
""",
        "[8, 2.500000]\n8\n",
    ),
    (
        "union_key",
        """\
def main() -> Int32:
    d: Dict[Int32 | Float32, String] = {}
    d[5] = "five"
    d[2.5] = "twohalf"
    print(d)
    print(d[5])
    return 0
""",
        "{5: five, 2.500000: twohalf}\nfive\n",
    ),
    (
        "union_key_and_value",
        """\
def main() -> Int32:
    d: Dict[Int32 | Float32, Int32 | Float32] = {}
    d[5] = 2.5
    d[2.5] = 7
    print(d)
    return 0
""",
        "{5: 2.500000, 2.500000: 7}\n",
    ),
    (
        "retag",
        """\
def main() -> Int32:
    a: Int32 | Float32 = 5
    b: Int32 | Float32 | String = a
    print(b)
    return 0
""",
        "5\n",
    ),
    (
        "group_list",
        """\
def main() -> Int32:
    xs: List[String | Int] = [1, "2", 3]
    print(xs)
    print(xs[1])
    return 0
""",
        "[1, 2, 3]\n2\n",
    ),
    (
        "group_list_append",
        """\
def main() -> Int32:
    xs: List[Int] = []
    xs.append(7)
    xs.append(2)
    print(xs)
    return 0
""",
        "[7, 2]\n",
    ),
    (
        "group_dict_value",
        """\
def main() -> Int32:
    d: Dict[String, Float] = {"a": 2.5, "b": 1.0}
    print(d)
    return 0
""",
        "{a: 2.500000, b: 1.000000}\n",
    ),
    (
        "group_dict_key",
        """\
def main() -> Int32:
    d: Dict[Int, String] = {}
    d[5] = "five"
    d[2] = "two"
    print(d)
    print(d[5])
    return 0
""",
        "{5: five, 2: two}\nfive\n",
    ),
    (
        "group_dict_both",
        """\
def main() -> Int32:
    d: Dict[Int, Float] = {}
    d[5] = 2.5
    print(d)
    return 0
""",
        "{5: 2.500000}\n",
    ),
]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize("name,source,expected", UNION_MUTATIONS, ids=[c[0] for c in UNION_MUTATIONS])
def test_union_collection_operations(name, source, expected):
    from compile_test import run_llvm

    result = run_llvm(compile_ir(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_concrete_boxes_into_union_container_elements():
    ir = compile_ir(UNION_SOURCE)
    assert "insertvalue %union" in ir
    assert "call i8* @__threadon_union_str_" in ir


def test_parser_allows_explicit_unions_in_containers():
    ast = Parser().parse(
        """\
def main() -> Int32:
    xs: List[Int32 | Float32] = []
    d: Dict[String, Int32 | Float32] = {}
    return 0
"""
    )
    decls = [node for node in ast[0].body if type(node).__name__ == "VarDecl"]
    assert [d.var_type for d in decls] == [
        "List[Union[Float32|Int32]]",
        "Dict[String,Union[Float32|Int32]]",
    ]


@pytest.mark.parametrize(
    "declaration,expected",
    [
        (
            "xs: List[Int] = []",
            "List[Union[Int16|Int256|Int32|Int64|Int8|UInt16|UInt256|UInt32|UInt64|UInt8]]",
        ),
        (
            "d: Dict[Int, Int32] = {}",
            "Dict[Union[Int16|Int256|Int32|Int64|Int8|UInt16|UInt256|UInt32|UInt64|UInt8],Int32]",
        ),
        (
            "d: Dict[String, Int] = {}",
            "Dict[String,Union[Int16|Int256|Int32|Int64|Int8|UInt16|UInt256|UInt32|UInt64|UInt8]]",
        ),
    ],
)
def test_parser_expands_type_groups_in_containers(declaration, expected):
    ast = Parser().parse(f"def main() -> Int32:\n    {declaration}\n    return 0\n")
    decl = ast[0].body[0]
    assert decl.var_type == expected


# --- casting union values ---------------------------------------------------

UNION_CASTS = [
    (
        "to_int",
        """\
def as_int(x: Int | Float) -> Int32:
    return Int32(x)

def main() -> Int32
    print(as_int(3.75))
    print(as_int(7))
    return 0
""",
        "3\n7\n",
    ),
    (
        "to_float",
        """\
def as_float(x: Int | Float) -> Float64:
    return Float64(x)

def main() -> Int32
    print(as_float(7))
    return 0
""",
        "7.000000\n",
    ),
    (
        "to_string",
        """\
def as_str(x: Int | Float) -> String:
    return String(x)

def main() -> Int32
    print(as_str(7))
    print(as_str(2.5))
    return 0
""",
        "7\n2.500000\n",
    ),
    (
        "to_bool",
        """\
def as_bool(x: Int | Float) -> Bool:
    return Bool(x)

def main() -> Int32
    print(as_bool(1))
    print(as_bool(0))
    return 0
""",
        "True\nFalse\n",
    ),
    (
        "string_member",
        """\
def as_int(x: String | Int32) -> Int32:
    return Int32(x)

def main() -> Int32
    print(as_int("42"))
    print(as_int(7))
    return 0
""",
        "42\n7\n",
    ),
    (
        "bool_member",
        """\
def as_string(x: Bool | Int32) -> String:
    return String(x)

def main() -> Int32
    print(as_string(True))
    print(as_string(7))
    return 0
""",
        "true\n7\n",
    ),
    (
        "string_and_bool_members",
        """\
def as_bool(x: String | Bool) -> Bool:
    return Bool(x)

def main() -> Int32
    print(as_bool("false"))
    print(as_bool(True))
    return 0
""",
        "False\nTrue\n",
    ),
    (
        "number_group_to_int256",
        """\
def as_big(x: Number) -> Int256:
    return Int256(x)

def main() -> Int32
    print(as_big(3))
    print(as_big(2.5))
    return 0
""",
        "3\n2\n",
    ),
    (
        "number_group_to_string",
        """\
def as_string(x: Number) -> String:
    return String(x)

def main() -> Int32
    print(as_string(3))
    print(as_string(2.5))
    return 0
""",
        "3\n2.500000\n",
    ),
]


def test_union_cast_emits_runtime_switch_and_phi():
    source = """\
def as_int(x: Int | Float) -> Int32:
    return Int32(x)

def main() -> Int32
    print(as_int(7))
    return 0
"""
    ir = compile_ir(source)
    assert "switch i8" in ir
    assert "= phi i32" in ir
    assert "Cannot cast" not in ir


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "name,source,expected", UNION_CASTS, ids=[c[0] for c in UNION_CASTS]
)
def test_union_cast_converts_the_active_member(name, source, expected):
    from compile_test import run_llvm

    result = run_llvm(compile_ir(source))
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


def test_parser_allows_union_casts_to_supported_targets():
    p = Parser()
    p.scopes[-1]["u"] = "Union[Int32|Float32]"
    from compiler.threadon.nodes import CastExpr, VarExpr

    assert p.detect_expr_type(CastExpr("Int32", VarExpr("u"))) == "Int32"
    assert p.detect_expr_type(CastExpr("String", VarExpr("u"))) == "String"


def test_parser_rejects_union_cast_with_unsupported_member():
    p = Parser()
    p.scopes[-1]["u"] = "Union[Int32|Point]"
    p.struct_defs["Point"] = [("x", "Int32")]
    p.original_lines = [""]
    p.current_line_number = 1
    from compiler.threadon.nodes import CastExpr, VarExpr

    with pytest.raises(SystemExit, match="Cannot cast type"):
        p.detect_expr_type(CastExpr("Int32", VarExpr("u")))


def test_union_string_cast_uses_heap_buffer():
    source = """\
def as_str(x: Int | Float) -> String:
    return String(x)

def main() -> Int32
    print(as_str(7))
    return 0
"""
    ir = compile_ir(source)
    assert "__threadon_gc_alloc(i64 4096" in ir
    assert "call i32 (i8*, i64, i8*, ...) @snprintf" in ir


DEBUG_WIDE_CASTS = [
    (
        "uint64",
        """\
def f(x: Float64) -> UInt64:
    return UInt64(x)

def main() -> Int32
    print(f(2.5))
    return 0
""",
        "2\n",
    ),
    (
        "int256",
        """\
def f(x: Float32) -> Int256:
    return Int256(x)

def main() -> Int32
    print(f(2.5))
    return 0
""",
        "2\n",
    ),
    (
        "union_number_int256",
        """\
def f(x: Number) -> Int256:
    return Int256(x)

def main() -> Int32
    print(f(3))
    print(f(2.5))
    return 0
""",
        "3\n2\n",
    ),
]


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "name,source,expected", DEBUG_WIDE_CASTS, ids=[c[0] for c in DEBUG_WIDE_CASTS]
)
def test_debug_float_to_wide_integer_cast_accepts_in_range_values(
    name, source, expected
):
    from compile_test import run_llvm

    result = run_llvm(compile_ir(source, debug_mode=True))
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "target,value",
    [
        ("UInt64", "1.8446744073709552e19"),
        ("Int256", "1e100"),
        ("Int64", "9.223372036854776e18"),
    ],
)
def test_debug_float_to_wide_integer_cast_rejects_overflow(target, value):
    from compile_test import run_llvm

    source = f"""\
def f(x: Float64) -> {target}:
    return {target}(x)

def main() -> Int32
    print(f({value}))
    return 0
"""
    result = run_llvm(compile_ir(source, debug_mode=True))
    assert result.returncode != 0
    assert "Float-to-integer overflow" in result.stderr


# --- additional compiler bug regressions -----------------------------------


def _run_source(source, *, debug=False, stdin=None):
    from compile_test import run_llvm

    return run_llvm(compile_ir(source, debug_mode=debug), input=stdin)


WHILE_TRUE_SOURCE = """\
def f() -> Int32:
    while True:
        return 1

def main() -> Int32
    print(f())
    return 0
"""


def test_unterminated_string_literal_reports_lexical_error():
    source = 'def main() -> Int32:\n    print("abc)\n    return 0\n'
    with pytest.raises(Exception, match="Unterminated string literal"):
        compile_ir(source)


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_while_true_returning_body_is_accepted():
    result = _run_source(WHILE_TRUE_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n"


def test_unterminated_loop_block_gets_unreachable_terminator():
    llvm = compile_ir(WHILE_TRUE_SOURCE)
    assert "whilemerge:\n  unreachable" in llvm


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_extra_varargs_are_adapted_to_declared_element_type():
    source = """\
def f(a: Int32, *rest: List[Int64]) -> Int64
    return Int64(len(rest))

def main() -> Int32
    print(f(1, 2))
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "declaration,literal",
    [
        ("Dict[Int32 | Float32, Int64]", "{5: 1}"),
        ("Dict[Int64, Int32 | Float32]", "{1: 5}"),
    ],
)
def test_dict_literal_with_union_side_adapts_other_side(declaration, literal):
    source = f"""\
def main() -> Int32:
    d: {declaration} = {literal}
    print(len(d))
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_dict_index_literal_is_adapted_to_key_type():
    source = """\
def main() -> Int32:
    d: Dict[Int64, String] = {Int64(5): "x"}
    print(d[5])
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "x\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_dict_key_builtin_literal_is_adapted_to_key_type():
    source = """\
def main() -> Int32:
    d: Dict[String, Int32] = {"a": 1}
    print(dict_key(d, 0))
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "a\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "source,expected",
    [
        (
            """\
def second(xs: List[Int32], i: Int) -> Int32
    return xs[i]

def main() -> Int32
    print(second([1, 2, 3], 2))
    return 0
""",
            "3\n",
        ),
        (
            """\
def ch(s: String, i: Int) -> String
    return s[i]

def main() -> Int32
    print(ch("abc", 1))
    return 0
""",
            "b\n",
        ),
        (
            """\
def ins(i: Int) -> List[Int32]
    xs: List[Int32] = [1, 2]
    xs.insert(i, 9)
    return xs

def main() -> Int32
    print(ins(1))
    return 0
""",
            "[1, 9, 2]\n",
        ),
        (
            """\
def sl(i: Int) -> List[Int32]
    xs: List[Int32] = [1, 2, 3]
    return xs[i:]

def main() -> Int32
    print(sl(1))
    return 0
""",
            "[2, 3]\n",
        ),
    ],
    ids=["list-index", "string-index", "insert", "slice"],
)
def test_integer_group_indices_are_lowered(source, expected):
    result = _run_source(source, debug=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_narrow_integer_to_string_cast_promotes_varargs():
    source = """\
def main() -> Int32
    a: Int8 = Int8(-5)
    b: Int16 = Int16(-5)
    c: UInt8 = UInt8(251)
    print(String(a))
    print(String(b))
    print(String(c))
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "-5\n-5\n251\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "source,expected",
    [
        (
            """\
def main() -> Int32
    d: Dict[Int8, Int16] = {Int8(-5): Int16(-7)}
    print(d)
    return 0
""",
            "{-5: -7}\n",
        ),
        (
            """\
def main() -> Int32
    d: Dict[String, Float32] = {"x": 2.5}
    print(d)
    return 0
""",
            "{x: 2.500000}\n",
        ),
    ],
)
def test_dict_print_promotes_variadic_arguments(source, expected):
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_input_calls_do_not_share_one_buffer():
    source = """\
def main() -> Int32
    a: String = input("A: ")
    b: String = input("B: ")
    print(a)
    print(b)
    return 0
"""
    result = _run_source(source, stdin="first\nsecond\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "A: B: first\nsecond\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "source,expected",
    [
        (
            'def main() -> Int32\n    d: Dict[Int32 | String, Int32] = {1: 10}\n'
            '    print(d[1])\n    return 0\n',
            "10\n",
        ),
        (
            'def main() -> Int32\n    d: Dict[Int32 | String, Int32] = {"x": 10}\n'
            '    print(d["x"])\n    return 0\n',
            "10\n",
        ),
        (
            'def main() -> Int32\n    d: Dict[Int32 | String, Int32] = {}\n'
            '    d[1] = 7\n    print(d[1])\n    return 0\n',
            "7\n",
        ),
        (
            'def main() -> Int32\n    d: Dict[Int32 | String, Int32] = {}\n'
            '    d["x"] = 7\n    print(d["x"])\n    return 0\n',
            "7\n",
        ),
    ],
    ids=["get-int", "get-string", "set-int", "set-string"],
)
def test_union_equality_only_reads_active_member(source, expected):
    for debug in (False, True):
        result = _run_source(source, debug=debug)
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_large_list_print_does_not_overflow_buffer():
    source = """\
def main() -> Int32
    xs: List[Int32] = []
    i: Int32 = 0
    while i < 1500:
        xs.append(123456)
        i = i + 1
    print(len(xs))
    print(xs)
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("1500\n[123456, ")
    assert result.stdout.endswith("\n")


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_large_dict_print_and_set_do_not_corrupt_phi_nodes():
    source = """\
def main() -> Int32
    d: Dict[Int32, Int32] = {}
    i: Int32 = 0
    while i < 1000:
        d[i] = i
        i = i + 1
    print(len(d))
    print(d)
    return 0
"""
    for debug in (False, True):
        result = _run_source(source, debug=debug)
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("1000\n{0: 0, 1: 1, ")


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_struct_print_returns_heap_buffer():
    source = """\
struct Point:
    x: Int32
    y: String

def main() -> Int32
    p: Point = Point(x = 1, y = "abc")
    print(p)
    return 0
"""
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "{x: 1, y: abc}\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "source,expected",
    [
        ("""\
def f(xs: List[Int32]) -> List[Int32]
    xs[0] = 99
    return xs

def main() -> Int32
    a: List[Int32] = [1, 2]
    b: List[Int32] = f(a)
    print(a)
    print(b)
    return 0
""", "[1, 2]\n[99, 2]\n"),
        ("""\
def f(d: Dict[String, Int32]) -> Dict[String, Int32]
    d["a"] = 99
    return d

def main() -> Int32
    a: Dict[String, Int32] = {"a": 1}
    b: Dict[String, Int32] = f(a)
    print(a)
    print(b)
    return 0
""", "{a: 1}\n{a: 99}\n"),
        ("""\
def f(xs: List[Int32]) -> List[Int32]
    xs.append(3)
    return xs

def main() -> Int32
    a: List[Int32] = [1, 2]
    b: List[Int32] = f(a)
    print(a)
    print(b)
    return 0
""", "[1, 2]\n[1, 2, 3]\n"),
    ],
    ids=["list-set", "dict-set", "list-append"],
)
def test_aggregate_function_parameters_keep_value_semantics(source, expected):
    result = _run_source(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "value,expected",
    [("-128.0", "-128\n"), ("-129.0", None)],
)
def test_debug_float_to_int8_signed_minimum_bound(value, expected):
    source = f"""\
def main() -> Int32
    x: Float32 = Float32({value})
    y: Int8 = Int8(x)
    print(y)
    return 0
"""
    result = _run_source(source, debug=True)
    if expected is None:
        assert result.returncode != 0
        assert "Float-to-integer overflow" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "value,expected",
    [("127", "127\n"), ("18446744073709551615", None)],
)
def test_debug_unsigned_to_signed_truncation_uses_unsigned_bounds(value, expected):
    source = f"""\
def main() -> Int32
    x: UInt64 = UInt64({value})
    y: Int8 = Int8(x)
    print(y)
    return 0
"""
    result = _run_source(source, debug=True)
    if expected is None:
        assert result.returncode != 0
        assert "Integer truncation overflow" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout == expected


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
@pytest.mark.parametrize(
    "conversion,error",
    [
        ('Int32("123abc")', "Invalid integer conversion"),
        ('Int64("9223372036854775808")', "Invalid integer conversion"),
        ('Float32("3.5abc")', "Invalid float conversion"),
    ],
)
def test_debug_string_cast_rejects_trailing_garbage_and_overflow(
    conversion, error
):
    target, literal = conversion.split("(", 1)
    source = f"""\
def main() -> Int32
    x: {target} = {target}({literal}
    print(x)
    return 0
"""
    result = _run_source(source, debug=True)
    assert result.returncode != 0
    assert error in result.stderr


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_debug_string_cast_still_accepts_valid_values():
    source = """\
def main() -> Int32
    i: Int32 = Int32("-123")
    f: Float32 = Float32("3.5")
    print(i)
    print(f)
    return 0
"""
    result = _run_source(source, debug=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "-123\n3.500000\n"

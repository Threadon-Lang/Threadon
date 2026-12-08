import io
import os
import re
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compiler.threadon.checker import CombinedChecker
from compiler.threadon.compiler import compile_source
from compiler.threadon.importer import Importer
from compiler.threadon.optimalise_ir import IROptimizer
from compiler.threadon.parser import Parser
from compiler.threadon.to_high_ir import SSABuilder
from compiler.threadon.to_llvm_ir import LLVMIRCompiler

COMPLEX_SOURCE = """
struct Z:
    z: Int32

struct Point:
    x: Int32
    y: Int32
    z: Z

def clamp(n: Int32, lo: Int32, hi: Int32) -> Int32
    if n < lo:
        result: Int32 = lo
    elif n > hi:
        result: Int32 = hi
    else:
        result: Int32 = n
    return result

def poly(v: Int32) -> Int32
    result: Int32 = v * v * 3 - v * 5 + 7
    return result

def average(a: Float32, b: Float32) -> Float32
    s: Float32 = (a + b) ** 2.0 / 2.0
    return s

def run() -> Int32
    a: Int32 = 10
    b: Int32 = 87
    p: Point = Point(x=a, y=b, z=Z(z=3))
    c: Int32 = clamp(p.y, 0, 100)
    d: Int32 = poly(c)
    e: Int32 = d // 2
    f: Int32 = e % 1000
    g: Int32 = -f + p.z.z * 2
    ref: Int32 = g^
    h: Bool = ref > 0
    if h:
        i: Int32 = ref + 1
    else:
        i: Int32 = ref - 1
    return i
"""

POW_I32_IMPL = """
define i32 @llvm.pow.i32(i32 %base, i32 %exp) {
entry:
  %res = alloca i32
  store i32 1, i32* %res
  %cnt = alloca i32
  store i32 0, i32* %cnt
  br label %loop

loop:
  %c = load i32, i32* %cnt
  %cmp = icmp slt i32 %c, %exp
  br i1 %cmp, label %body, label %done

body:
  %r0 = load i32, i32* %res
  %m = mul i32 %r0, %base
  store i32 %m, i32* %res
  %c1 = load i32, i32* %cnt
  %n = add i32 %c1, 1
  store i32 %n, i32* %cnt
  br label %loop

done:
  %r = load i32, i32* %res
  ret i32 %r
}
"""
HARNESS_MAIN = """
declare i32 @printf(i8*, ...)

@.int_fmt = private unnamed_addr constant [4 x i8] c"%d\n\0"
@.float_fmt = private unnamed_addr constant [4 x i8] c"%f\n\0"

define i32 @main() {
  %r = call i32 @run()
  %fmt1 = getelementptr inbounds [4 x i8], [4 x i8]* @.int_fmt, i64 0, i64 0
  %p1 = call i32 (i8*, ...) @printf(i8* %fmt1, i32 %r)
  %f = call float @average(float 1.5, float 2.5)
  %fd = fpext float %f to double
  %fmt2 = getelementptr inbounds [6 x i8], [6 x i8]* @.float_fmt, i64 0, i64 0
  %p2 = call i32 (i8*, ...) @printf(i8* %fmt2, double %fd)
  ret i32 0
}
"""


def compile_program(source, inline_threshold=0):
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            parser = Parser()
            ast = parser.parse(source)
            CombinedChecker().run_all(ast)
            module = SSABuilder().build_from_ast(ast)
            IROptimizer(inline_threshold=inline_threshold).optimize(module)
    except BaseException as e:
        raise RuntimeError(f"compiler error:\n{buf.getvalue()}") from e
    return LLVMIRCompiler().compile(module)


def patch_llvm(llvm):
    llvm = re.sub(
        r"declare i32 @llvm\.pow\.i32\(i32, i32\) #\d+\n",
        POW_I32_IMPL + "\n",
        llvm,
    )
    return llvm + "\n" + HARNESS_MAIN + "\n"


def run_llvm(llvm, input=None, loads=None, env=None):
    with tempfile.NamedTemporaryFile("w", suffix=".ll", delete=False) as f:
        f.write(llvm)
        path = f.name
    try:
        cmd = ["lli"]
        for so in (loads or []):
            cmd.append("-load")
            cmd.append(str(so))
        import ctypes.util
        libatomic = ctypes.util.find_library("atomic")
        if libatomic:
            cmd.append("-load")
            cmd.append(libatomic)
        cmd.append(path)
        run_env = os.environ.copy()
        if env:
            run_env.update(env)
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, input=input,
            env=run_env,
        )
    finally:
        Path(path).unlink(missing_ok=True)
    return result


def compile_and_run(inline_threshold):
    llvm = compile_program(COMPLEX_SOURCE, inline_threshold=inline_threshold)
    llvm = patch_llvm(llvm)
    return run_llvm(llvm)


def test_complex_program_runs():
    result = compile_and_run(inline_threshold=0)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "-134\n8.000000\n"


def test_complex_program_inlined():
    result = compile_and_run(inline_threshold=10000)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "-134\n8.000000\n"


def compile_stdlib_run(source, inline_threshold=0, input=None, env=None):
    llvm = compile_source(source, importer=Importer(), inline_threshold=inline_threshold,debug_mode=True)
    return run_llvm(llvm, input=input, env=env)


def test_multi_arg_print():
    result = compile_stdlib_run(
        """
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=3, y=4)
    print("x =", p.x)
    print("sum =", p.x + p.y)
    print("flag =", p.x < p.y)
    print()
    print("text", 5, 2.5, True)
    return 0
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "x = 3\nsum = 7\nflag = True\n\ntext 5 2.500000 True\n"


def test_builtin_print_and_conversions():
    result = compile_stdlib_run(
        """
def main() -> Int32
    print("hello world")
    print(42)
    print(3.14)
    print(True)
    print(Int32(3.7))
    print(Int32(True))
    print(Float32(5))
    print(Bool(7))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "hello world\n42\n3.140000\nTrue\n3\n1\n5.000000\nTrue\n"


def test_string_conversions():
    result = compile_stdlib_run(
        """
def main() -> Int32
    print(Int32("123"))
    print(Float32("3.5"))
    print(Bool("true"))
    print(Bool("False"))
    print(Bool("0"))
    n: Int32 = Int32(input("Enter a number: "))
    print(n * 2)
    return 0
""",
        input="21\n",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "123\n3.500000\nTrue\nFalse\nFalse\nEnter a number: 42\n"


def test_string_conversion_invalid_errors():
    result = compile_stdlib_run(
        """
def main() -> Int32
    print(Int32("abc"))
    return 0
""",
    )
    assert result.returncode != 0
    assert "Invalid integer conversion" in result.stderr


def test_int_and_string_zero_constants_distinct():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = "0"
    n: Int32 = 0
    print(Int32(s) + 1)
    print(n)
    return 0
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n0\n"


def test_builtin_input():
    result = compile_stdlib_run(
        """
def main() -> Int32
    n: String = input("Give a name: ")
    print("Hello,")
    print(n)
    return 0
""",
        input="Joep\n",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Give a name: Hello,\nJoep\n"


def test_input_empty_on_eof():
    result = compile_stdlib_run(
        """
def main() -> Int32
    n: String = input("Give a name: ")
    print(n)
    return 0
""",
        input="",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Give a name: \n"


def test_field_assign():
    result = compile_stdlib_run(
        """
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=0, y=0)
    print(p.x)
    print(p.y)
    p.x = 3
    p.y = p.x + 1
    print(p.x)
    print(p.y)
    if p.x < 5:
        p.x = 10
    print(p.x)
    print(p.y)
    return 0
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0\n0\n3\n4\n10\n4\n"


def test_expr_statement():
    result = compile_stdlib_run(
        """
def main() -> Int32
    print(Int32(2.5) + 1)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "3\n"


def test_stdlib_helpers():
    source = """
from math import abs, max_int, min_int, clamp_int, is_even, is_odd

def add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    print(abs(-7))
    print(max_int(3, 9))
    print(min_int(2, 8))
    print(clamp_int(150, 0, 100))
    print(clamp_int(-5, 0, 100))
    print(is_even(4))
    print(is_even(5))
    print(is_odd(7))
    print(add(add(1, 2), 3))
    return 0
"""
    for threshold in (0, 10000):
        result = compile_stdlib_run(source, inline_threshold=threshold)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "7\n9\n2\n100\n0\nTrue\nFalse\nTrue\n6\n"


def test_default_parameters_runtime():
    source = """
def add(a: Int32, b: Int32 = 5, c: Int32 = 10) -> Int32
    return a + b + c

def greet(name: String = "world") -> String
    return name

def main() -> Int32
    print(add(1))
    print(add(1, 2))
    print(add(1, 2, 3))
    print(greet())
    print(greet("threadon"))
    return 0
"""
    for threshold in (0, 10000):
        result = compile_stdlib_run(source, inline_threshold=threshold)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "16\n13\n6\nworld\nthreadon\n"


def test_default_parameters_error_cases():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
def f(a: Int32, b: Int32 = 2) -> Int32
    return a + b
def main() -> Int32
    print(f())
    return 0
""",
            importer=Importer(),
        )
    assert "expects between 1 and 2 arguments, got 0" in str(excinfo.value)


def test_float_inf_constant_errors_with_flag():
    source = """
def main() -> Int32
    x: Float64 = 1.0e400
    print(x)
    return 0
"""
    with pytest.raises(SystemExit):
        compile_source(source, importer=Importer(), debug_mode=True, flag_inf=True)


def test_float_inf_constant_allowed_without_flag():
    source = """
def main() -> Int32
    a: Float64 = 1.0e400
    b: Float32 = -1.0e400
    print(a, b)
    return 0
"""
    llvm = compile_source(source, importer=Importer(), debug_mode=True)
    assert "0x7FF0000000000000" in llvm
    result = run_llvm(llvm)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "inf -inf\n"


def test_float_inf_runtime_errors_with_flag():
    source = """
def main() -> Int32
    x: Float64 = Float64(input("n> "))
    print(x * 2.0)
    return 0
"""
    llvm = compile_source(
        source, importer=Importer(), debug_mode=True, flag_inf=True
    )
    result = run_llvm(llvm, input="1e308\n")
    assert result.returncode == 1, result.stdout
    assert "Non-finite float value" in result.stderr

    ok = compile_source(source, importer=Importer(), debug_mode=True)
    result = run_llvm(ok, input="1e308\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("inf\n")


def test_float_div_zero_not_folded():
    source = """
def main() -> Int32
    a: Float64 = 1.0
    b: Float64 = 0.0
    c: Float64 = a / b
    print(c)
    return 0
"""
    result = run_llvm(compile_source(source, importer=Importer(), debug_mode=True))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "inf\n"


def test_signed_exponent_float_literals():
    source = """
def main() -> Int32
    a: Float64 = 1e-3
    b: Float32 = 1.5e-2
    c: Float64 = 2.5e3
    d: Float64 = 1e+2
    print(a, b, c, d)
    print(2e2, 1.23e1, 1e-1)
    return 0
"""
    result = run_llvm(compile_source(source, importer=Importer(), debug_mode=True))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0.001000 0.015000 2500.000000 100.000000\n200.000000 12.300000 0.100000\n"


def test_module_level_float_exponent_literal():
    source = """
rate: Float64 = 1e-3
def main() -> Int32
    print(rate)
    return 0
"""
    result = run_llvm(compile_source(source, importer=Importer(), debug_mode=True))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0.001000\n"


def test_exponent_float_constant_folding():
    source = """
def main() -> Int32
    x: Float64 = 1e-3 + 2.0e-3
    y: Float64 = 1e-3 * 4.0
    z: Float64 = 1e-3 / 2.0e-3
    print(x, y, z)
    return 0
"""
    result = run_llvm(compile_source(source, importer=Importer(), debug_mode=True))
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0.003000 0.004000 0.500000\n"


def test_none_type_variables():
    source = """
def noop() -> NoneType
    return None

def take(x: NoneType) -> NoneType
    return x

def main() -> Int32
    ab: NoneType = None
    cd: NoneType
    ef: NoneType = noop()
    if ab == None:
        ab = None
    cd = ef
    take(ab)
    take(ef)
    print(1)
    return 0
"""
    for threshold in (0, 10000):
        result = compile_stdlib_run(source, inline_threshold=threshold)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "1\n"


def test_print_none_type():
    source = """
def noop() -> NoneType
    return None

def main() -> Int32
    ab: NoneType = None
    ac: NoneType = noop()
    print(ab, ac)
    print("x", ab, 5)
    return 0
"""
    for threshold in (0, 10000):
        result = compile_stdlib_run(source, inline_threshold=threshold)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "None None\nx None 5\n"


def test_list_literal_get_set_print():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3, 4]
    xs[3] = 2
    print(xs)
    print(xs[0] + xs[1])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3, 2]\n3\n"


def test_list_float_string_bool_none():
    result = compile_stdlib_run(
        """
def main() -> Int32
    fs: List[Float64] = [1.5, 2.5]
    print(fs)
    ss: List[String] = ["a", "bb"]
    print(ss)
    bs: List[Bool] = [True, False]
    print(bs)
    ns: List[NoneType] = [None, None]
    print(ns)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "[1.500000, 2.500000]\n[a, bb]\n[true, false]\n[None, None]\n"
    )


def test_list_empty_and_reassign():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = []
    print(xs)
    xs = [1, 2]
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[]\n[1, 2]\n"


def test_list_append_pop():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs.append(4)
    print(xs)
    xs.append(5)
    print(xs)
    xs.pop()
    print(xs)
    while len(xs) > 0:
        xs.pop()
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3, 4]\n[1, 2, 3, 4, 5]\n[1, 2, 3, 4]\n[]\n"


def test_list_insert():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs.insert(0, 9)
    print(xs)
    xs.insert(1, 7)
    print(xs)
    xs.insert(100, 5)
    print(xs)
    xs.insert(-1, 6)
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "[9, 1, 2, 3]\n[9, 7, 1, 2, 3]\n[9, 7, 1, 2, 3, 5]\n"
        "[9, 7, 1, 2, 3, 6, 5]\n"
    )


def test_list_remove():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3, 2]
    xs.remove(2)
    print(xs)
    xs.remove(1)
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 3, 2]\n[3, 2]\n"


def test_list_remove_missing_non_debug_noop():
    llvm = compile_source(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs.remove(99)
    print(xs)
    return 0
""",
        importer=Importer(),
        debug_mode=False,
    )
    result = run_llvm(llvm)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3]\n"


def test_list_remove_missing_debug_errors():
    llvm = compile_source(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs.remove(99)
    return 0
""",
        importer=Importer(),
        debug_mode=True,
    )
    result = run_llvm(llvm)
    assert result.returncode != 0
    assert "List.remove: element not found" in result.stderr


def test_list_pop_empty_debug_errors():
    llvm = compile_source(
        """
def main() -> Int32
    xs: List[Int32] = []
    xs.pop()
    return 0
""",
        importer=Importer(),
        debug_mode=True,
    )
    result = run_llvm(llvm)
    assert result.returncode != 0
    assert "pop on empty list" in result.stderr


def test_list_mutator_float_string():
    result = compile_stdlib_run(
        """
def main() -> Int32
    fs: List[Float32] = [1.5, 2.5]
    fs.append(3.5)
    print(fs)
    fs.remove(2.5)
    print(fs)
    fs.insert(0, 0.5)
    print(fs)
    ss: List[String] = ["a", "b"]
    ss.append("c")
    print(ss)
    ss.remove("b")
    print(ss)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        "[1.500000, 2.500000, 3.500000]\n[1.500000, 3.500000]\n"
        "[0.500000, 1.500000, 3.500000]\n[a, b, c]\n[a, c]\n"
    )


def test_list_mutator_in_struct():
    result = compile_stdlib_run(
        """
struct Bag:
    items: List[Int32]

def main() -> Int32
    b: Bag = Bag(items=[1, 2, 3])
    b.items.append(4)
    print(b.items)
    b.items.insert(0, 9)
    print(b.items)
    b.items.pop()
    print(b.items)
    b.items.remove(2)
    print(b.items)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3, 4]\n[9, 1, 2, 3, 4]\n[9, 1, 2, 3]\n[9, 1, 3]\n"


def test_list_mutator_on_nested_index():
    result = compile_stdlib_run(
        """
def main() -> Int32
    grid: List[List[Int32]] = [[1, 2], [3, 4]]
    grid[0].append(9)
    print(grid)
    grid[1].insert(0, 8)
    print(grid)
    grid[1].remove(8)
    print(grid)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[[1, 2, 9], [3, 4]]\n[[1, 2, 9], [8, 3, 4]]\n[[1, 2, 9], [3, 4]]\n"


def test_list_mutator_in_control_flow():
    result = compile_stdlib_run(
        """
def main() -> Int32
    flag: Bool = True
    xs: List[Int32] = [1, 2, 3]
    if flag:
        xs.append(4)
    else:
        xs.pop()
    print(xs)
    xb: List[Int32] = [1, 2, 3]
    if not flag:
        xb.append(4)
    else:
        xb.pop()
    print(xb)
    ys: List[Int32] = []
    n: Int32 = 0
    while n < 3:
        ys.append(n)
        n += 1
    print(ys)
    while len(ys) > 0:
        ys.pop()
    print(ys)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3, 4]\n[1, 2]\n[0, 1, 2]\n[]\n"


def test_list_mutator_shares_no_buffer_on_append():
    result = compile_stdlib_run(
        """
def main() -> Int32
    a: List[Int32] = [1, 2, 3]
    b: List[Int32] = a
    b.append(9)
    print(a)
    print(b)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3]\n[1, 2, 3, 9]\n"


def test_list_mutator_remove_shares_no_buffer():
    result = compile_stdlib_run(
        """
def main() -> Int32
    a: List[Int32] = [1, 2, 3]
    b: List[Int32] = a
    b.remove(2)
    print(a)
    print(b)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3]\n[1, 3]\n"


def test_user_function_named_append_not_eaten_by_mutator():
    """A user `def append` returning a List must be called, not inlined
    as the list mutator (same-name collision)."""
    result = compile_stdlib_run(
        """
def append(xs: List[Int32], v: Int32) -> List[Int32]
    return xs

def main() -> Int32
    ys: List[Int32] = [1, 2]
    ys = append(ys, 9)
    print(ys)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2]\n"


def test_mutator_statement_inside_same_named_function():
    result = compile_stdlib_run(
        """
def append(xs: List[Int32], v: Int32) -> List[Int32]
    xs.append(v)
    return xs

def main() -> Int32
    ys: List[Int32] = [1, 2]
    ys = append(ys, 9)
    print(ys)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 9]\n"


def test_list_mutator_with_256bit_elements_and_index():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[UInt256] = [1, 2, 3]
    xs.append(4)
    xs.pop()
    xs.insert(0, 9)
    xs.remove(2)
    i: Int256 = 2
    xs[i] = 7
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[9, 1, 7]\n"


def test_list_print_256bit_elements():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int256] = [1, 2, 3]
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3]\n"


def test_list_mutator_literal_adapt_float_string():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int8] = []
    xs.append(1)
    xs.append(2)
    print(xs)
    xs.insert(0, 9)
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2]\n[9, 1, 2]\n"


def test_list_mutator_arg_type_errors():
    for source, needle in [
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.foo()\n"
            "    return 0\n",
            "is not a class",
        ),
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.append()\n"
            "    return 0\n",
            "expects 1 argument",
        ),
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.append(1, 2)\n"
            "    return 0\n",
            "expects 1 argument",
        ),
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.append(3.0)\n"
            "    return 0\n",
            "expects type Int32",
        ),
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.pop(1)\n"
            "    return 0\n",
            "expects 0 arguments",
        ),
        (
            "def main() -> Int32\n"
            "    xs: List[Int32] = [1]\n"
            "    xs.insert(-0.5, 1)\n"
            "    return 0\n",
            "index must be an integer",
        ),
    ]:
        _expect_compile_error(source, needle)


def _expect_compile_error(source, needle):
    import io
    import contextlib

    buf = io.StringIO()
    try:
        with contextlib.redirect_stderr(buf):
            if isinstance(compile_source(source, importer=Importer(), debug_mode=True), str):
                pytest.fail(f"expected compile error containing {needle!r}")
    except (SystemExit, RuntimeError) as e:
        if isinstance(e, RuntimeError):
            buf.write(str(e))
    assert needle in buf.getvalue(), buf.getvalue()


def test_list_type_adapts_literals():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int64] = [1, 2, 3]
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 2, 3]\n"


def test_list_as_function_param_and_return():
    result = compile_stdlib_run(
        """
def first(xs: List[Int32]) -> Int32
    return xs[0]

def sum2(xs: List[Int32]) -> Int32
    return xs[0] + xs[1]

def make() -> List[Int32]
    return [7, 8, 9]

def main() -> Int32
    xs: List[Int32] = [10, 20, 30]
    print(first(xs))
    print(first(make()))
    print(sum2([5, 6]))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "10\n7\n11\n"


def test_list_in_struct():
    result = compile_stdlib_run(
        """
struct Bag:
    items: List[Int32]

def main() -> Int32
    b: Bag = Bag(items=[1, 2, 3])
    b.items[1] = 7
    print(b.items)
    print(b.items[0] + b.items[1] + b.items[2])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 7, 3]\n11\n"


def test_list_index_types():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [10, 20, 30]
    i8: Int8 = 2
    ui: UInt64 = 0
    print(xs[i8])
    print(xs[ui])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "30\n10\n"


def test_list_index_out_of_bounds_errors():
    for src in (
        """
def main() -> Int32
    xs: List[Int32] = [1, 2]
    print(xs[5])
    return 0
""",
        """
def main() -> Int32
    xs: List[Int32] = [1, 2]
    print(xs[-1])
    return 0
""",
    ):
        result = compile_stdlib_run(src)
        assert result.returncode != 0
        assert "List index out of bounds" in result.stderr


def test_index_assign_uses_values():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    i: Int32 = 1
    xs[i] = xs[0] + xs[2]
    print(xs)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[1, 4, 3]\n"


def test_nested_list_chained_index():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xd: List[List[Int32]] = [[1, 2], [3, 4]]
    xd[0][1] = 9
    print(xd)
    print(xd[1][0])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[[1, 9], [3, 4]]\n3\n"


def test_deeply_nested_list_print():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xdd: List[List[List[Int32]]] = [[[1, 3]]]
    print(xdd)
    xdd[0][0][1] = 7
    print(xdd)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[[[1, 3]]]\n[[[1, 7]]]\n"


def test_nested_list_struct_field():
    result = compile_stdlib_run(
        """
struct Grid:
    rows: List[List[Int32]]

def main() -> Int32
    g: Grid = Grid(rows=[[1, 2], [3, 4]])
    g.rows[1][0] = 8
    print(g.rows)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[[1, 2], [8, 4]]\n"


if __name__ == "__main__":
    test_complex_program_runs()
    test_complex_program_inlined()
    test_builtin_print_and_conversions()
    test_multi_arg_print()
    test_string_conversions()
    test_string_conversion_invalid_errors()
    test_int_and_string_zero_constants_distinct()
    test_builtin_input()
    test_input_empty_on_eof()
    test_field_assign()
    test_expr_statement()
    test_stdlib_helpers()
    test_default_parameters_runtime()
    test_default_parameters_error_cases()
    test_float_inf_constant_errors_with_flag()
    test_float_inf_constant_allowed_without_flag()
    test_float_inf_runtime_errors_with_flag()
    test_float_div_zero_not_folded()
    test_signed_exponent_float_literals()
    test_module_level_float_exponent_literal()
    test_exponent_float_constant_folding()
    test_none_type_variables()
    test_print_none_type()
    test_list_literal_get_set_print()
    test_list_float_string_bool_none()
    test_list_empty_and_reassign()
    test_list_type_adapts_literals()
    test_list_as_function_param_and_return()
    test_list_in_struct()
    test_list_index_types()
    test_list_index_out_of_bounds_errors()
    test_index_assign_uses_values()
    test_nested_list_chained_index()
    test_deeply_nested_list_print()
    test_nested_list_struct_field()
    print("compile_test OK")


CLASS_INHERITANCE_SOURCE = """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def get_brand(self: Car):
        return self.brand
    def mileage(self: Car) -> Int32:
        return 0

class DMW(Car):
    def __init__(self DMW):
        self.brand = "DMW"
    def mileage(self: DMW) -> Int32:
        return 100

def main() -> Int32
    c: Car = Car("BMW")
    d: DMW = DMW()
    print(c.get_brand())
    print(d.get_brand())
    print(c.mileage() + d.mileage())
    return 0
"""


def test_class_inheritance_and_override():
    result = compile_stdlib_run(CLASS_INHERITANCE_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "BMW\nDMW\n100\n"


def test_class_inheritance_inlined():
    result = compile_stdlib_run(CLASS_INHERITANCE_SOURCE, inline_threshold=10000)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "BMW\nDMW\n100\n"


CLASS_DERIVED_FIELDS_SOURCE = """
class Base:
    x: Int32
    def __init__(self: Base, x: Int32):
        self.x = x

class Mid(Base):
    y: Int32
    def add(self: Mid) -> Int32:
        return self.x + self.y

class Deep(Mid):
    def twice(self: Deep) -> Int32:
        return self.x * 2

def main() -> Int32
    m: Mid = Mid(3)
    m.y = 4
    print(m.add())
    d: Deep = Deep(5)
    print(d.twice())
    return 0
"""


def test_class_derived_own_fields():
    result = compile_stdlib_run(CLASS_DERIVED_FIELDS_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "7\n10\n"


def test_class_derived_own_fields_inlined():
    result = compile_stdlib_run(CLASS_DERIVED_FIELDS_SOURCE, inline_threshold=10000)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "7\n10\n"


ZERO_FIELDS_SOURCE = """
class Base:
    x: Int32
    def __init__(self: Base, x: Int32):
        self.x = x

class Sub(Base):
    y: Int32

struct Pair:
    a: Int8
    b: Float64
    c: Bool

def main() -> Int32
    s: Sub = Sub(2)
    print(s.y)
    u: Sub
    print(u.x + u.y)
    p: Pair = Pair(a=7)
    print(p.a)
    print(p.b)
    print(p.c)
    t: Pair
    print(t.a)
    print(t.b)
    print(t.c)
    return 0
"""


def test_unset_fields_default_to_zero():
    result = compile_stdlib_run(ZERO_FIELDS_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "0\n0\n7\n0.000000\nFalse\n0\n0.000000\nFalse\n"


CLASS_COUNTER_SOURCE = """
class Counter:
    def __init__(self: Counter, start: Int32 = 5):
        self.count: Int32 = start
    def bump(self: Counter, amount: Int32 = 1) -> Int32:
        self.count = self.count + amount
        return self.count
    def get(self: Counter) -> Int32:
        return self.count

def main() -> Int32
    c: Counter = Counter()
    c.bump()
    n: Int32 = c.bump(2)
    print(n)
    print(c.get())
    return 0
"""


def test_class_methods_default_args_and_value_semantics():
    result = compile_stdlib_run(CLASS_COUNTER_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "7\n5\n"


CLASS_STRUCT_FIELD_SOURCE = """
class Vec2:
    def __init__(self: Vec2, x: Int32, y: Int32):
        self.x: Int32 = x
        self.y: Int32 = y
    def sum(self: Vec2) -> Int32:
        return self.x + self.y

struct Pair:
    a: Vec2
    b: Vec2

def main() -> Int32
    p: Pair = Pair(a=Vec2(1, 2), b=Vec2(3, 4))
    print(p.a.sum() + p.b.sum())
    return 0
"""


def test_class_inside_struct_multiple_field_decls():
    result = compile_stdlib_run(CLASS_STRUCT_FIELD_SOURCE)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "10\n"


def test_class_field_assign():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def get_brand(self: Car):
        return self.brand
def main() -> Int32
    c: Car = Car("BMW")
    c.brand = "Audi"
    print(c.get_brand())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Audi\n"


def test_class_without_constructor():
    result = compile_stdlib_run(
        """
class Tag:
    def label(self: Tag):
        return "tag"
def main() -> Int32
    t: Tag = Tag()
    print(t.label())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "tag\n"


def test_class_method_returns_class():
    result = compile_stdlib_run(
        """
class Vec2:
    def __init__(self: Vec2, x: Int32):
        self.x: Int32 = x
    def scaled(self: Vec2, k: Int32) -> Vec2:
        r: Vec2 = Vec2(self.x * k)
        return r
    def get(self: Vec2) -> Int32:
        return self.x
def main() -> Int32
    v: Vec2 = Vec2(3)
    w: Vec2 = v.scaled(4)
    print(w.get())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "12\n"


def test_class_chained_method_call():
    result = compile_stdlib_run(
        """
class Vec2:
    def __init__(self: Vec2, x: Int32):
        self.x: Int32 = x
    def get(self: Vec2) -> Int32:
        return self.x
class Holder:
    def __init__(self: Holder, v: Vec2):
        self.v: Vec2 = v
    def inner(self: Holder) -> Vec2:
        return self.v
def main() -> Int32
    h: Holder = Holder(Vec2(9))
    print(h.inner().get())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "9\n"


def test_print_struct():
    result = compile_stdlib_run(
        """
struct Point:
    x: Int32
    y: Int32

struct Line:
    a: Point
    b: Point

def main() -> Int32
    p: Point = Point(x=3, y=4)
    l: Line = Line(a=Point(x=1, y=2), b=Point(x=3, y=4))
    print(p)
    print(l)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "{x: 3, y: 4}\n{a: {x: 1, y: 2}, b: {x: 3, y: 4}}\n"


def test_print_struct_field_types():
    result = compile_stdlib_run(
        """
struct Empty:

struct Mix:
    s: String
    n: NoneType
    f: Float64
    big: Int256
    flag: Bool

def main() -> Int32
    e: Empty = Empty()
    m: Mix = Mix(s="hi", n=None, f=2.25, big=123456789012345678901234567890, flag=True)
    print(e)
    print(m)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == "{}\n{s: hi, n: None, f: 2.250000, big: 123456789012345678901234567890, flag: true}\n"
    )


def test_print_list_of_structs():
    result = compile_stdlib_run(
        """
struct Vec:
    x: Float32
    y: Bool

def main() -> Int32
    v: Vec = Vec(x=1.5, y=True)
    l: List[Vec] = [Vec(x=0.0, y=False), v]
    print(l)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[{x: 0.000000, y: false}, {x: 1.500000, y: true}]\n"


def test_print_class_without_str():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand

def main() -> Int32
    c: Car = Car("BMW")
    print(c)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "{brand: BMW}\n"


def test_print_class_with_str():
    result = compile_stdlib_run(
        """
class Bike:
    def __init__(self: Bike, brand: String):
        self.brand: String = brand
    def __str__(self: Bike) -> String:
        return f"Bike({self.brand})"

def main() -> Int32
    b: Bike = Bike("Gazelle")
    print(b)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Bike(Gazelle)\n"


def test_print_class_with_str_no_field_use():
    result = compile_stdlib_run(
        """
class Thing:
    def __init__(self: Thing, n: Int32):
        self.n: Int32 = n
    def __str__(self: Thing) -> String:
        return f"Thing({self.n})"

def main() -> Int32
    t: Thing = Thing(7)
    print(t)
    print(t.__str__())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Thing(7)\nThing(7)\n"


def test_string_alignment_tagged_pointers():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def get_brand(self: Car):
        return self.brand
class DMW(Car):
    def __init__(self: DMW):
        self.brand = "DMW"
def main() -> Int32
    du: DMW = DMW()
    b: String = du.get_brand()
    print(b)
    s: String = f"brand={b}"
    print(s)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "DMW\nbrand=DMW\n"


def test_print_inherited_str():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def __str__(self: Car) -> String:
        return f"Car(brand={self.brand})"
class DMW(Car):
    def __init__(self: DMW):
        self.brand = "DMW"
def main() -> Int32
    du: DMW = DMW()
    print(du)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Car(brand=DMW)\n"


def test_print_inherited_str_extra_fields():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def __str__(self: Car) -> String:
        return f"Car(brand={self.brand})"
class Truck(Car):
    def __init__(self: Truck, brand: String, capacity: Int32):
        self.brand = brand
        self.capacity: Int32 = capacity
def main() -> Int32
    t: Truck = Truck("Volvo", 5000)
    print(t)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Car(brand=Volvo)\n"


def test_print_overridden_str():
    result = compile_stdlib_run(
        """
class Car:
    def __init__(self: Car, brand: String):
        self.brand: String = brand
    def __str__(self: Car) -> String:
        return f"Car(brand={self.brand})"
class Boat(Car):
    def __init__(self: Boat, brand: String):
        self.brand = brand
    def __str__(self: Boat) -> String:
        return f"Boat(brand={self.brand})"
def main() -> Int32
    b: Boat = Boat("Sunseeker")
    print(b)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Boat(brand=Sunseeker)\n"


def test_thread_basic_spawn():
    result = compile_stdlib_run(
        """
thread worker() on True:
    print("hello from thread")
def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "hello from thread" in out
    assert "main done" in out


def test_thread_cond_false_no_spawn():
    result = compile_stdlib_run(
        """
thread worker() on False:
    print("should not appear")
def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "should not appear" not in out
    assert "main done" in out


def test_thread_capture_by_value():
    result = compile_stdlib_run(
        """
thread capture() on True:
    print("captured: 42")
def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout.strip().splitlines()
    assert "captured: 42" in out
    assert "main done" in out


def test_thread_exit_ends_thread():
    result = compile_stdlib_run(
        """
thread exit_test() on True:
    print("before exit")
    thread_exit()
    print("after exit - should not appear")
def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "before exit" in out
    assert "after exit - should not appear" not in out
    assert "main done" in out


def test_thread_multiple_threads():
    result = compile_stdlib_run(
        """
thread t1() on True:
    print("thread 1")
thread t2() on True:
    print("thread 2")
thread t3() on True:
    print("thread 3")
def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "thread 1" in out
    assert "thread 2" in out
    assert "thread 3" in out
    assert "main done" in out


def test_thread_module_level():
    result = compile_stdlib_run(
        """
thread Worker1() on True:
    print("module thread 1")

thread Worker2() on True:
    print("module thread 2")

def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "module thread 1" in out
    assert "module thread 2" in out
    assert "main done" in out


def test_module_level_statement_error():
    # standalone statements at module level are rejected (silently ignored before)
    from compiler.threadon.compiler import compile_source
    with pytest.raises(RuntimeError) as e:
        compile_source(
            """
x: Int32 = 42
x = 99
def main() -> Int32
    return 0
""",
            importer=Importer(),
        )
    assert "Statements are not allowed at module level" in str(e.value)


def test_module_variable_read_write():
    result = compile_stdlib_run(
        """
x: Int32 = 5
def main() -> Int32
    print("x =", x)
    x = 42
    print("x now =", x)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout.strip().splitlines()
    assert "x = 5" in out
    assert "x now = 42" in out


def test_module_variable_atomic_race():
    # Two threads increment a shared global many times.  Each increment must
    # be an atomic read-modify-write, otherwise updates are lost.
    source = """
counter: Int32 = 0
finished: Int32 = 0

thread IncA() on True:
    for _ in range(0, 50):
        counter += 1
    finished += 1

thread IncB() on True:
    for _ in range(0, 50):
        counter += 1
    finished += 1

def main() -> Int32
    while finished < 2:
        counter = counter + 0
    print("counter =", counter)
    return 0
"""
    llvm = compile_source(source, importer=Importer())
    assert "atomicrmw add i32* @counter" in llvm
    result = run_llvm(llvm)
    assert result.returncode == 0, result.stderr
    assert "counter = 100" in result.stdout


def test_thread_inside_function_error():
    # threads are only allowed at module level
    from compiler.threadon.importer import Importer
    from compiler.threadon.checker import CombinedChecker
    from compiler.threadon.to_high_ir import SSABuilder
    import io
    from contextlib import redirect_stdout

    src = """
def foo() -> NoneType
    thread Bad() on True:
        print("oops")
    return
def main() -> Int32
    return 0
"""
    importer = Importer()
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            ast = importer.load_main(src)
            # should raise during parsing
        assert False, "expected error"
    except SystemExit:
        pass
    err = buf.getvalue()
    assert "only allowed at module level" in err


def test_thread_exit_in_module_thread():
    result = compile_stdlib_run(
        """
thread ExitDemo() on True:
    print("before exit")
    thread_exit()
    print("after exit - never")

def main() -> Int32
    print("main continues")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "before exit" in out
    assert "after exit - never" not in out
    assert "main continues" in out


def test_thread_condition_false_module():
    result = compile_stdlib_run(
        """
flag: Bool = False
thread Cond() on flag:
    print("should not appear")

def main() -> Int32
    print("main done")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    out = set(result.stdout.strip().splitlines())
    assert "should not appear" not in out
    assert "main done" in out


def test_string_indexing():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = "hello"
    print(s[0])
    print(s[1])
    print(s[4])
    i: Int32 = 2
    print(s[i])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "h\ne\no\nl\n"


def test_string_index_out_of_bounds_errors():
    for src in (
        """
def main() -> Int32
    s: String = "hi"
    print(s[5])
    return 0
""",
        """
def main() -> Int32
    s: String = "hi"
    print(s[-1])
    return 0
""",
    ):
        result = compile_stdlib_run(src)
        assert result.returncode != 0
        assert "String index out of bounds" in result.stderr


def test_string_slicing():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = "hello"
    print(s[1:4])
    print(s[:2])
    print(s[2:])
    print(s[:])
    print(s[0:0])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "ell\nhe\nllo\nhello\n\n"


def test_string_slice_negative_and_clamped():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = "hello"
    print(s[-3:-1])
    print(s[-100:100])
    print(s[3:1])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "ll\nhello\n\n"


def test_list_slicing():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3, 4, 5]
    print(xs[1:3])
    print(xs[:2])
    print(xs[2:])
    print(xs[:])
    print(xs[1:1])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[2, 3]\n[1, 2]\n[3, 4, 5]\n[1, 2, 3, 4, 5]\n[]\n"


def test_list_slice_negative_and_clamped():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3, 4, 5]
    print(xs[-3:-1])
    print(xs[-100:100])
    print(xs[3:1])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "[3, 4]\n[1, 2, 3, 4, 5]\n[]\n"


def test_inline_list_literal_indexing():
    result = compile_stdlib_run(
        """
def main() -> Int32
    print([10, 20, 30][1])
    print([10, 20, 30][2])
    print([10, 20, 30][0:2])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "20\n30\n[10, 20]\n"


def test_sliced_list_iterator():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Int32] = [1, 2, 3, 4]
    for y in xs[1:3]:
        print(y)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\n3\n"


def test_string_comparison_by_content():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = "hello"
    print(s[1:4] == "ell")
    print("ell" == s[1:4])
    print(s[1:4] != "xyz")
    print(s[:] == "hello")
    print(s[0:5] == "hello")
    print("hello" == "hello")
    print("abc" == "xyz")
    print("aaa" < "bbb")
    print("bbb" > "aaa")
    print("a" <= "a")
    print("b" >= "a")
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == "True\nTrue\nTrue\nTrue\nTrue\nTrue\nFalse\nTrue\nTrue\nTrue\nTrue\n"
    )


def test_gc_alloc_routes_heap_objects():
    llvm = compile_source(
        """
def main() -> Int32
    s: String = "a" + "b"
    print(s)
    return 0
""",
        importer=Importer(),
    )
    assert "call i8* @__threadon_gc_alloc(" in llvm
    assert "call void @__threadon_gc_thread_enter(" in llvm
    assert "call i8* @malloc(" not in llvm
    assert "pthread_create" not in llvm


def test_collect_builtin_adds_runtime_without_allocations():
    llvm = compile_source(
        """
def main() -> Int32
    collect()
    return 0
""",
        importer=Importer(),
    )
    assert "call void @__threadon_gc_collect()" in llvm
    assert "call i8* @__threadon_gc_alloc(" not in llvm


def test_gc_runtime_skipped_for_scalar_only_program():
    llvm = compile_source(
        """
def main() -> Int32
    x: Int32 = 1 + 2
    print(x)
    return 0
""",
        importer=Importer(),
    )
    assert "__threadon_gc_alloc" not in llvm
    assert "@__threadon_gc_shutdown" not in llvm


def test_gc_collects_long_string_chain():
    # 8000 concatenations allocate a total of ~320 MB. Without the periodic
    # collect() calls the process would need that much memory just for the
    # intermediate buffers.
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = ""
    i: Int64 = 0
    while i < 8000:
        s = s + "abcdefghij"
        if i % 100 == 0:
            collect()
        i += 1
    print(len(s))
    collect()
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "80000\n"


def test_gc_stats_report_pause_timings():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = ""
    i: Int64 = 0
    while i < 1000:
        s = s + "abcdefghij"
        i += 1
    print(len(s))
    collect()
    collect()
    return 0
""",
        env={"THREADON_GC_STATS": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert "[gc] collections=2 " in result.stdout
    assert "snapshot_max=" in result.stdout
    assert "mark_max=" in result.stdout
    assert "sweep_max=" in result.stdout


def test_gc_does_not_collect_automatically():
    result = compile_stdlib_run(
        """
def main() -> Int32
    s: String = ""
    i: Int64 = 0
    while i < 1000:
        s = s + "abcdefghij"
        i += 1
    print(len(s))
    return 0
""",
        env={"THREADON_GC_STATS": "1"},
    )
    assert result.returncode == 0, result.stderr
    assert "[gc] collections=0 " in result.stdout


def test_gc_with_threads_and_lists():
    result = compile_stdlib_run(
        """
thread worker() on True:
    xs: List[String] = ["a", "b"]
    xs.append("c")
    print(len(xs))
    collect()

def main() -> Int32
    ys: List[String] = ["x", "y", "z"]
    print(len(ys))
    collect()
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert "3" in result.stdout.strip().splitlines()


def test_puredef_compiles_and_runs():
    result = compile_stdlib_run(
        """
from math import abs
puredef absolute(x: Int32) -> Int32
    return abs(x)
puredef sum_abs(a: Int32, b: Int32) -> Int32
    return absolute(a) + absolute(b)
def main() -> Int32
    print(sum_abs(-3, 4))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "7\n"


def test_puredef_rejects_native_calls():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
from time import now
puredef f() -> Int64
    return now()
def main() -> Int64
    return f()
""",
            importer=Importer(),
        )
    assert "may not call native function 'time.now'" in str(excinfo.value)


def test_puredef_loop_with_std_range_runs():
    result = compile_stdlib_run(
        """
puredef total() -> Int64
    sum: Int64 = 0
    for i in range(5):
        sum += i
    return sum
def main() -> Int32
    print(total())
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "10\n"


def test_puredef_math_abs_runs():
    result = compile_stdlib_run(
        """
import math
puredef distance(x: Int32) -> Int32
    return math.abs(x)
def main() -> Int32
    print(distance(-7))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "7\n"


def test_puredef_methods_and_constructor_run():
    result = compile_stdlib_run(
        """
class P:
    x: Int32
    puredef __init__(self: P, x: Int32)
        self.x = x
    puredef twice(self: P) -> Int32
        return self.x * 2
puredef combo(p: P) -> Int32
    return p.twice() + p.twice()
def main() -> Int32
    p: P = P(3)
    print(combo(p))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "12\n"


def test_puredef_imported_from_registered_source_runs():
    importer = Importer()
    importer.register_source(
        "puremath",
        """
puredef double(x: Int32) -> Int32
    return x * 2
""",
    )
    result = run_llvm(
        compile_source(
            """
from puremath import double
puredef f(x: Int32) -> Int32
    return double(x)
def main() -> Int32
    print(f(21))
    return 0
""",
            importer=importer,
        )
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "42\n"


def test_puredef_rejects_global_writes():
    _expect_compile_error(
        """
counter: Int32 = 0
puredef f() -> Int32
    counter = 1
    return counter
def main() -> Int32
    return f()
""",
        "may not write global variable 'counter'",
    )


def test_puredef_rejects_print():
    _expect_compile_error(
        """
puredef f() -> Int32
    print("side effect")
    return 1
def main() -> Int32
    return f()
""",
        "may not call non-pure function 'print'",
    )


def test_puredef_rejects_native_method_calls():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
from torch import Tensor
puredef f(t: Tensor) -> Float64
    return t.sum()
def main() -> Float64
    return f(Tensor([]))
""",
            importer=Importer(),
        )
    assert "may not call native function 'torch.Tensor___sum'" in str(excinfo.value)


def test_puredef_rejects_imported_non_pure_function():
    importer = Importer()
    importer.register_source(
        "helper",
        """
def impure() -> Int32
    return 1
""",
    )
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
from helper import impure
puredef f() -> Int32
    return impure()
def main() -> Int32
    return f()
""",
            importer=importer,
        )
    assert "may not call non-pure function 'helper.impure'" in str(excinfo.value)


def test_puredef_can_call_every_std_and_math_helper():
    result = compile_stdlib_run(
        """
import math
from math import abs, max_int, min_int, clamp_int, is_even, is_odd
puredef std_helpers(x: Int32) -> Int32
    return abs(x) + max_int(x, 1) + min_int(x, 10) + clamp_int(x, 0, 5) + Int32(is_even(x)) + Int32(is_odd(x))
puredef math_helpers(x: Int32) -> Int64
    return Int64(math.abs(x)) + Int64(math.iabs(x)) + Int64(math.pow_int(2, 3)) + math.factorial(5) + Int64(math.gcd(12, 8)) + math.lcm(3, 4) + Int64(math.sign(x)) + Int64(math.is_prime(7)) + Int64(math.integer_sqrt(20)) + math.trunc_f(3.9) + math.floor_f(-1.2) + math.ceil_f(1.2) + math.round_f(2.5) + Int64(math.sqrt_f(9.0)) + Int64(math.hypot_f(3.0, 4.0)) + Int64(math.pi()) + Int64(math.e()) + Int64(math.to_radians(180.0)) + Int64(math.to_degrees(3.141592653589793)) + Int64(math.clamp_f(5.0, 0.0, 3.0)) + Int64(math.lerp_f(0.0, 10.0, 0.5))
def main() -> Int32
    print(std_helpers(-3))
    print(math_helpers(-2))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\n362\n"


def test_list_equality_gives_clear_error():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
def main() -> Int32
    a: List[Int32] = [1]
    b: List[Int32] = [1]
    if a == b:
        return 1
    return 0
""",
            importer=Importer(),
        )
    assert "Equality comparison is not supported for type 'List[Int32]'" in str(excinfo.value)


def test_dict_equality_gives_clear_error():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
def main() -> Int32
    a: Dict[String, Int32] = {"k": 1}
    b: Dict[String, Int32] = {"k": 1}
    if a != b:
        return 1
    return 0
""",
            importer=Importer(),
        )
    assert "Equality comparison is not supported for type 'Dict[String,Int32]'" in str(excinfo.value)


def test_nested_list_function_roundtrip():
    result = compile_stdlib_run(
        """
def build(n: Int32) -> List[List[Int32]]
    out: List[List[Int32]] = []
    i: Int32 = 0
    while i < n:
        row: List[Int32] = []
        j: Int32 = 0
        while j < n:
            row.append(i * n + j)
            j += 1
        out.append(row)
        i += 1
    return out

def sum_grid(xs: List[List[Int32]]) -> Int32
    total: Int32 = 0
    i: Int32 = 0
    while i < Int32(len(xs)):
        row: List[Int32] = xs[i]
        j: Int32 = 0
        while j < Int32(len(row)):
            total += row[j]
            j += 1
        i += 1
    return total

def main() -> Int32
    g: List[List[Int32]] = build(3)
    print(len(g))
    print(g[2][2])
    print(sum_grid(g))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "3\n8\n36\n"


def test_nested_string_list_functions():
    result = compile_stdlib_run(
        """
def join_rows(rows: List[List[String]]) -> String
    out: String = ""
    i: Int32 = 0
    while i < Int32(len(rows)):
        row: List[String] = rows[i]
        j: Int32 = 0
        while j < Int32(len(row)):
            if j > 0:
                out = out + ","
            out = out + row[j]
            j += 1
        if i + 1 < Int32(len(rows)):
            out = out + ";"
        i += 1
    return out

def main() -> Int32
    rows: List[List[String]] = [["a", "bb"], ["c"]]
    print(join_rows(rows))
    rows[1].append("d")
    print(join_rows(rows))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "a,bb;c\na,bb;c,d\n"


def test_list_of_dicts_and_dict_of_lists():
    result = compile_stdlib_run(
        """
def main() -> Int32
    xs: List[Dict[String, Int32]] = []
    a: Dict[String, Int32] = {"x": 1}
    b: Dict[String, Int32] = {"x": 2}
    xs.append(a)
    xs.append(b)
    print(len(xs))
    print(xs[0]["x"])
    print(xs[1]["x"])

    m: Dict[String, List[Int32]] = {}
    m["nums"] = [1, 2, 3]
    nums: List[Int32] = m["nums"]
    nums.append(4)
    m["nums"] = nums
    out: List[Int32] = m["nums"]
    print(len(out))
    print(out[3])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\n1\n2\n4\n4\n"


def test_nested_list_in_class_field():
    result = compile_stdlib_run(
        """
class Grid:
    rows: List[List[Int32]]

    def __init__(self: Grid, rows: List[List[Int32]])
        self.rows = rows

    def get(self: Grid, r: Int32, c: Int32) -> Int32
        row: List[Int32] = self.rows[r]
        return row[c]

def main() -> Int32
    g: Grid = Grid([[1, 2], [3, 4]])
    print(g.get(1, 0))
    g.rows[0][1] = 9
    print(g.rows[0][1])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "3\n9\n"


def test_list_set_is_cow():
    result = compile_stdlib_run(
        """
def main() -> Int32
    a: List[Int32] = [1, 2, 3]
    b: List[Int32] = a
    b[0] = 99
    print(a[0])
    print(b[0])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n99\n"


def test_nested_list_element_alias_is_cow():
    result = compile_stdlib_run(
        """
def main() -> Int32
    rows: List[List[Int32]] = [[1, 2], [3, 4]]
    row: List[Int32] = rows[0]
    row[0] = 99
    print(rows[0][0])
    print(row[0])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n99\n"


def test_nested_list_returned_element_alias_is_cow():
    result = compile_stdlib_run(
        """
def get_row(xs: List[List[Int32]]) -> List[Int32]
    return xs[0]

def main() -> Int32
    xs: List[List[Int32]] = [[1, 2], [3, 4]]
    r: List[Int32] = get_row(xs)
    r[0] = 99
    print(xs[0][0])
    print(r[0])
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "1\n99\n"


def test_dict_get_missing_list_value_is_keyerror_in_debug():
    result = compile_stdlib_run(
        """
def main() -> Int32
    m: Dict[String, List[Int32]] = {}
    xs: List[Int32] = m["missing"]
    print(len(xs))
    return 0
"""
    )
    assert result.returncode != 0
    assert "KeyError" in result.stderr


def test_dict_list_value_mutation_cow():
    result = compile_stdlib_run(
        """
def main() -> Int32
    m: Dict[String, List[Int32]] = {}
    m["a"] = [1, 2]
    xs: List[Int32] = m["a"]
    xs.append(3)
    print(len(m["a"]))
    print(len(xs))
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\n3\n"


def test_field_assign_through_index():
    result = compile_stdlib_run(
        """
struct Item:
    name: String

def main() -> Int32
    xs: List[Item] = [Item(name="a"), Item(name="b")]
    xs[0].name = "z"
    print(xs[0].name)
    print(xs[1].name)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "z\nb\n"


def test_nested_field_assign():
    result = compile_stdlib_run(
        """
struct Inner:
    v: Int32

struct Outer:
    i: Inner

def main() -> Int32
    o: Outer = Outer(i=Inner(v=1))
    o.i.v = 2
    print(o.i.v)
    return 0
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "2\n"


def test_cannot_redefine_builtin_collect():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
def collect() -> NoneType:
    print("lol")
    return None

def main() -> Int32
    collect()
    return 0
""",
            importer=Importer(),
        )
    assert "Cannot redefine builtin/standard library function 'collect'" in str(excinfo.value)


def test_cannot_redefine_builtin_input():
    with pytest.raises(RuntimeError) as excinfo:
        compile_source(
            """
def input() -> NoneType:
    print("lol 2")
    return None

def main() -> Int32
    x: String = input("test")
    return 0
""",
            importer=Importer(),
        )
    assert "Cannot redefine builtin/standard library function 'input'" in str(excinfo.value)

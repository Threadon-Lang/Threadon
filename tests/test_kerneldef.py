import shutil

import pytest

from compile_test import run_llvm
from compiler.threadon.compiler import build_kernel_ir, compile_source
from compiler.threadon.importer import Importer
from compiler.threadon.lexer import Lexer, TokenType
from compiler.threadon.parser import Parser


def _run(source):
    return run_llvm(compile_source(source, importer=Importer()))


def test_kerneldef_is_a_keyword():
    lexer = Lexer("kerneldef")
    tokens = []
    while True:
        token = lexer.next_token()
        tokens.append(token)
        if token.type == TokenType.EOF:
            break
    assert [(t.type, t.value) for t in tokens[:2]] == [
        (TokenType.KERNELDEF, "kerneldef"),
        (TokenType.EOF, None),
    ]


def test_parser_marks_kernel_functions():
    source = """\
kerneldef add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return add(1, 2)
"""
    funcs = Parser().parse(source)
    assert funcs[0].kernel is True
    assert funcs[1].kernel is False


def test_kernel_functions_have_a_separate_ir_module():
    source = """\
kerneldef add(a: Int32, b: Int32) -> Int32
    return a + b

kerneldef twice(x: Int32) -> Int32
    return add(x, x)

def main() -> Int32
    return twice(2)
"""
    module = build_kernel_ir(source, importer=Importer())
    assert module.target == "cpu"
    assert list(module.functions) == ["add", "twice"]
    assert str(module).startswith("kernel module (target=cpu)")
    assert all(f.is_kernel for f in module.ir_functions())


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_kerneldef_runs_on_cpu():
    source = """\
kerneldef add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    print(add(2, 3))
    return 0
"""
    result = _run(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "5\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_kerneldef_can_call_another_kerneldef():
    source = """\
kerneldef twice(x: Int32) -> Int32
    return x * 2

kerneldef four(x: Int32) -> Int32
    return twice(twice(x))

def main() -> Int32
    print(four(3))
    return 0
"""
    result = _run(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "12\n"


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_kerneldef_accepts_lists_and_floats():
    source = """\
kerneldef total(xs: List[Float32]) -> Float32
    result: Float32 = 0.0
    for x in xs:
        result += x
    return result

def main() -> Int32
    xs: List[Float32] = [1.0, 2.0, 3.0]
    print(total(xs))
    return 0
"""
    result = _run(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "6.000000\n"


def test_kerneldef_cannot_read_or_write_globals():
    read = """\
g: Int32 = 1

kerneldef bad() -> Int32
    return g

def main() -> Int32
    return bad()
"""
    write = """\
g: Int32 = 1

kerneldef bad() -> Int32
    g = 2
    return g

def main() -> Int32
    return bad()
"""
    mutate = """\
g: List[Int32] = [1]

kerneldef bad() -> Int64
    g.append(2)
    return len(g)

def main() -> Int32
    return 0
"""
    comptime = """\
comptime N: Int32 = 1

kerneldef good() -> Int32
    return N

def main() -> Int32
    return good()
"""
    for source in (read, write, mutate):
        with pytest.raises(Exception, match="may not access global variable 'g'"):
            compile_source(source, importer=Importer())
    # comptime variables are inlined as constants, so they're allowed
    compile_source(comptime, importer=Importer())


def test_kerneldef_cannot_call_non_kernel_functions():
    plain = """\
def helper() -> Int32
    return 1

kerneldef bad() -> Int32
    return helper()

def main() -> Int32
    return bad()
"""
    builtin = """\
kerneldef bad() -> Int32
    print(1)
    return 1

def main() -> Int32
    return bad()
"""
    with pytest.raises(Exception, match="may only call other kerneldef functions, got 'helper'"):
        compile_source(plain, importer=Importer())
    with pytest.raises(Exception, match="may only call other kerneldef functions, got 'print'"):
        compile_source(builtin, importer=Importer())


@pytest.mark.parametrize(
    "ptype,value",
    [
        ("String", '"x"'),
        ("Dict[String,Int32]", '{"a": 1}'),
    ],
)
def test_kerneldef_rejects_non_kernel_types(ptype, value):
    source = (
        f"kerneldef bad() -> {ptype}\n"
        f"    return {value}\n"
        "\n"
        "def main() -> Int32\n"
        "    return 0\n"
    )
    with pytest.raises(Exception, match="kerneldef return type must be"):
        compile_source(source, importer=Importer())


def test_kerneldef_accepts_bool_return_type():
    source = """\
kerneldef is_positive(x: Int32) -> Bool
    return x > 0

def main() -> Int32
    return 0
"""
    compile_source(source, importer=Importer())


def test_kerneldef_checks_elif_conditions():
    source = """\
g: Int32 = 0

def setg(x: Int32) -> Int32
    g = x
    return x

kerneldef bad(x: Int32) -> Int32
    if x == 0:
        return 0
    elif setg(x) == 1:
        return 1
    return 2

def main() -> Int32
    return bad(1)
"""
    with pytest.raises(Exception, match="may only call other kerneldef functions, got 'setg'"):
        compile_source(source, importer=Importer())

    global_source = """\
g: Int32 = 1

kerneldef bad(x: Int32) -> Int32
    if x == 0:
        return 0
    elif g == 1:
        return 1
    return 2

def main() -> Int32
    return bad(1)
"""
    with pytest.raises(Exception, match="may not access global variable 'g'"):
        compile_source(global_source, importer=Importer())


def test_kerneldef_field_assign_reports_kernel_error_not_attribute_error():
    source = """\
struct S:
    x: Int32

g: S = S(x=1)

kerneldef bad() -> Int32
    g.x = 2
    return 1

def main() -> Int32
    return bad()
"""
    with pytest.raises(Exception, match="may not access global variable 'g'"):
        compile_source(source, importer=Importer())


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_kerneldef_accepts_numeric_type_groups():
    source = """\
kerneldef add(a: Int, b: Int) -> Int
    return a + b

def main() -> Int32
    print(add(1, 2))
    return 0
"""
    result = _run(source)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "3\n"


def test_kerneldef_is_only_allowed_at_module_level():
    source = """\
def main() -> Int32
    kerneldef inner() -> Int32
        return 1
    return inner()
"""
    with pytest.raises(Exception, match="Nested function definitions are not allowed"):
        compile_source(source, importer=Importer())


def test_kerneldef_is_not_allowed_as_a_method():
    source = """\
class C:
    kerneldef bad(self) -> Int32
        return 1

def main() -> Int32
    return 0
"""
    with pytest.raises(Exception, match="kerneldef is only allowed at module level"):
        compile_source(source, importer=Importer())

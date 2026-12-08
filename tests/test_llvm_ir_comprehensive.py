"""
Comprehensive LLVM IR generation unit tests.
"""
import pytest

from compiler.threadon.importer import Importer
from compiler.threadon.parser import Parser
from compiler.threadon.checker import CombinedChecker
from compiler.threadon.to_high_ir import SSABuilder
from compiler.threadon.to_llvm_ir import LLVMIRCompiler


def compile_to_llvm(code: str):
    """Compile Threadon source to LLVM IR."""
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    module = SSABuilder().build_from_ast(ast)
    return LLVMIRCompiler().compile(module)


def compile_to_llvm_with_optimizer(code: str, inline_threshold: int = 0):
    """Compile Threadon source to LLVM IR with optimizer."""
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    module = SSABuilder().build_from_ast(ast)
    from compiler.threadon.optimalise_ir import IROptimizer
    IROptimizer(inline_threshold=inline_threshold).optimize(module)
    return LLVMIRCompiler().compile(module)


# =============================================================================
# BASIC IR GENERATION TESTS
# =============================================================================

class TestBasicIRGeneration:
    """Tests for basic LLVM IR generation."""

    def test_empty_function(self):
        llvm = compile_to_llvm("def main() -> Int32\n    return 0\n")
        assert "define i32 @__threadon_real_main()" in llvm
        # The return value is stored in a temp then returned
        assert "add i32 0, 0" in llvm
        assert "ret i32 %t0" in llvm

    def test_function_with_params(self):
        llvm = compile_to_llvm("def add(a: Int32, b: Int32) -> Int32\n    return a + b\n")
        assert "define i32 @add(i32 %t0, i32 %t1)" in llvm
        assert "add i32" in llvm

    def test_main_wrapper(self):
        llvm = compile_to_llvm("def main() -> Int32\n    return 0\n")
        # The user-facing main is a wrapper that calls __threadon_real_main
        assert "define i32 @main()" in llvm
        assert "call i32 @__threadon_real_main()" in llvm

    def test_multiple_functions(self):
        llvm = compile_to_llvm("""
def helper(x: Int32) -> Int32
    return x * 2

def main() -> Int32
    return helper(5)
""")
        assert "define i32 @helper(i32 %t0)" in llvm
        assert "call i32 @helper(i32 %t0)" in llvm


# =============================================================================
# VARIABLE AND CONSTANT TESTS
# =============================================================================

class TestVariablesAndConstants:
    """Tests for variable and constant handling in IR."""

    def test_local_variables(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    x: Int32 = 1
    y: Int32 = 2
    z: Int32 = x + y
    return z
""")
        # Optimizer constant folds, so check for the computed result
        assert "add i32" in llvm
        assert "ret i32" in llvm

    def test_constants(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    return 42
""")
        assert "add i32 0, 42" in llvm
        assert "ret i32 %t0" in llvm

    def test_float_constants(self):
        llvm = compile_to_llvm("""
def main() -> Float32
    return 3.14
""")
        assert "ret float" in llvm


# =============================================================================
# CONTROL FLOW TESTS
# =============================================================================

class TestControlFlowIR:
    """Tests for control flow in IR."""

    def test_if_statement(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    x: Int32 = 5
    if x > 0:
        return 1
    return 0
""")
        assert "icmp sgt i32" in llvm
        assert "br i1" in llvm

    def test_while_loop(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    i: Int32 = 0
    while i < 10:
        i = i + 1
    return i
""")
        assert "icmp slt i32" in llvm
        assert "br i1" in llvm

    def test_for_loop(self):
        llvm = compile_to_llvm("""
def main() -> Int64
    sum: Int64 = 0
    for i in range(0, 10):
        sum = sum + i
    return sum
""")
        assert "call i32 @std.range" in llvm


# =============================================================================
# FUNCTION CALL TESTS
# =============================================================================

class TestFunctionCalls:
    """Tests for function calls in IR."""

    def test_direct_call(self):
        llvm = compile_to_llvm("""
def add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return add(1, 2)
""")
        assert "call i32 @add(i32 %t0, i32 %t1)" in llvm

    def test_recursive_call(self):
        llvm = compile_to_llvm("""
def factorial(n: Int32) -> Int32
    if n <= 1:
        return 1
    return n * factorial(n - 1)

def main() -> Int32
    return factorial(5)
""")
        assert "call i32 @factorial(i32" in llvm

    def test_stdlib_call(self):
        llvm = compile_to_llvm("""
import math

def main() -> Int32
    return math.abs(-5)
""")
        assert "call i32 @math.abs(i32 %t1)" in llvm


# =============================================================================
# STRUCT AND CLASS TESTS
# =============================================================================

class TestStructAndClassIR:
    """Tests for struct and class IR generation."""

    def test_struct_creation(self):
        llvm = compile_to_llvm("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=1, y=2)
    return p.x + p.y
""")
        assert "%struct.Point = type { i32, i32 }" in llvm
        assert "insertvalue" in llvm
        assert "extractvalue" in llvm

    def test_struct_field_access(self):
        llvm = compile_to_llvm("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=1, y=2)
    p.x = 5
    return p.x + p.y
""")
        assert "extractvalue" in llvm
        assert "insertvalue" in llvm


# =============================================================================
# LIST AND DICT TESTS
# =============================================================================

class TestListAndDictIR:
    """Tests for list and dict IR generation."""

    def test_list_creation(self):
        llvm = compile_to_llvm("""
def main() -> List[Int32]
    xs: List[Int32] = [1, 2, 3]
    return xs
""")
        # List creation uses GC allocation
        assert "__threadon_gc_alloc" in llvm

    def test_list_indexing(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    xs: List[Int32] = [10, 20, 30]
    return xs[1]
""")
        # List indexing uses getelementptr and load directly
        assert "getelementptr" in llvm
        assert "load i32" in llvm


# =============================================================================
# CAST EXPRESSION TESTS
# =============================================================================

class TestCastIR:
    """Tests for cast expression IR generation."""

    def test_int_to_float_cast(self):
        llvm = compile_to_llvm("""
def main() -> Float32
    x: Int32 = 5
    y: Float32 = Float32(x)
    return y
""")
        assert "sitofp i32" in llvm or "uitofp i32" in llvm

    def test_float_to_int_cast(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    x: Float32 = 5.7
    y: Int32 = Int32(x)
    return y
""")
        assert "fptosi float" in llvm or "fptoui float" in llvm


# =============================================================================
# UNION TYPE TESTS
# =============================================================================

class TestUnionIR:
    """Tests for union type IR generation."""

    def test_union_creation(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    x: Int64 | Float32 = 1
    return 0
""")
        assert "insertvalue" in llvm

    def test_union_cast(self):
        llvm = compile_to_llvm("""
def main() -> Int64
    x: Int64 | Float32 = 1
    y: Int64 = Int64(x)
    return y
""")
        assert "extractvalue" in llvm


# =============================================================================
# OPERATOR OVERLOADING TESTS
# =============================================================================

class TestOperatorOverloadingIR:
    """Tests for operator overloading IR generation."""

    def test_add_overload(self):
        llvm = compile_to_llvm("""
class Vec2:
    x: Int32
    y: Int32

    def __init__(self: Vec2, x: Int32, y: Int32)
        self.x = x
        self.y = y

    def __add__(self: Vec2, other: Vec2) -> Vec2
        return Vec2(x=self.x + other.x, y=self.y + other.y)

def main() -> Int32
    a: Vec2 = Vec2(x=1, y=2)
    b: Vec2 = Vec2(x=3, y=4)
    c: Vec2 = a + b
    return c.x + c.y
""")
        assert "call %struct.Vec2 @Vec2.__add__" in llvm


# =============================================================================
# OPTIMIZER TESTS
# =============================================================================

class TestOptimizer:
    """Tests for IR optimizer."""

    def test_constant_folding(self):
        llvm = compile_to_llvm_with_optimizer("""
def main() -> Int32
    x: Int32 = 1 + 2
    return x
""")
        # Should fold 1 + 2 = 3
        assert "add i32 0, 3" in llvm
        assert "ret i32 %t2" in llvm

    def test_dead_code_elimination(self):
        llvm = compile_to_llvm_with_optimizer("""
def main() -> Int32
    x: Int32 = 1
    y: Int32 = 2
    return x
""")
        # y should be eliminated
        assert "y" not in llvm or "store i32 2" not in llvm


# =============================================================================
# UNION TYPE TESTS
# =============================================================================

class TestUnionTypeIR:
    """Tests for union type IR generation."""

    def test_union_variable(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    x: Int64 | Float32 = 1
    return 0
""")
        assert "union" in llvm.lower()

    def test_union_cast(self):
        llvm = compile_to_llvm("""
def main() -> Int64
    x: Int64 | Float32 = 1
    y: Int64 = Int64(x)
    return y
""")
        assert "extractvalue" in llvm


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
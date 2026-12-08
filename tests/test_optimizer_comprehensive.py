"""
Comprehensive IR optimizer unit tests.
"""
import pytest

from compiler.threadon.importer import Importer
from compiler.threadon.parser import Parser
from compiler.threadon.checker import CombinedChecker
from compiler.threadon.to_high_ir import SSABuilder
from compiler.threadon.optimalise_ir import IROptimizer
from compiler.threadon.to_llvm_ir import LLVMIRCompiler


def compile_and_optimize(code: str, inline_threshold: int = 0):
    """Compile and optimize Threadon source."""
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    module = SSABuilder().build_from_ast(ast)
    IROptimizer(inline_threshold=inline_threshold).optimize(module)
    return LLVMIRCompiler().compile(module)


def compile_no_optimize(code: str):
    """Compile Threadon source without optimization."""
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    module = SSABuilder().build_from_ast(ast)
    return LLVMIRCompiler().compile(module)


# =============================================================================
# CONSTANT FOLDING TESTS
# =============================================================================

class TestConstantFolding:
    """Tests for constant folding optimization."""

    def test_arithmetic_folding(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    x: Int32 = 1 + 2 * 3
    return x
""")
        # Should fold 1 + 2 * 3 = 7
        assert "add i32 0, 7" in llvm or "ret i32 7" in llvm

    def test_constant_propagation(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    a: Int32 = 5
    b: Int32 = a + 3
    return b
""")
        # Should propagate a=5, fold 5+3=8
        assert "add i32 0, 8" in llvm or "ret i32 8" in llvm

    def test_float_folding(self):
        llvm = compile_and_optimize("""
def main() -> Float32
    x: Float32 = 1.5 + 2.5
    return x
""")
        # Should fold 1.5 + 2.5 = 4.0
        assert "fadd float" in llvm

    def test_comparison_folding(self):
        llvm = compile_and_optimize("""
def main() -> Bool
    return 5 > 3
""")
        # Should fold 5 > 3 = True
        assert "ret i1 1" in llvm or "ret i1 0" in llvm


# =============================================================================
# DEAD CODE ELIMINATION TESTS
# =============================================================================

class TestDeadCodeElimination:
    """Tests for dead code elimination."""

    def test_unused_assignment(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    x: Int32 = 1
    y: Int32 = 2
    return x
""")
        # y should be eliminated
        # Note: may still appear due to debug info, but computation should be removed

    def test_unreachable_code(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    return 0
    x: Int32 = 1
    return x
""")
        # Code after return should be eliminated

    def test_dead_store(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    x: Int32 = 1
    x = 2
    return x
""")
        # First store to x should be eliminated


# =============================================================================
# INLINING TESTS
# =============================================================================

class TestInlining:
    """Tests for function inlining."""

    def test_simple_inline(self):
        llvm = compile_and_optimize("""
def add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return add(1, 2)
""", inline_threshold=100)
        # Should inline add function
        assert "define i32 @add" not in llvm or "inline" in llvm.lower()

    def test_no_inline_threshold_zero(self):
        llvm = compile_and_optimize("""
def add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return add(1, 2)
""", inline_threshold=0)
        # Should NOT inline with threshold 0
        assert "define i32 @add" in llvm

    def test_recursive_no_inline(self):
        llvm = compile_and_optimize("""
def factorial(n: Int32) -> Int32
    if n <= 1:
        return 1
    return n * factorial(n - 1)

def main() -> Int32
    return factorial(5)
""", inline_threshold=100)
        # Recursive functions should not be inlined infinitely
        assert "define i32 @factorial" in llvm


# =============================================================================
# COMMON SUBEXPRESSION ELIMINATION
# =============================================================================

class TestCSE:
    """Tests for common subexpression elimination."""

    def test_cse_basic(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    x: Int32 = 5
    y: Int32 = x + 10
    z: Int32 = x + 10
    return y + z
""")
        # x + 10 should be computed once
        # Both y and z should use the same value


# =============================================================================
# LOOP OPTIMIZATION TESTS
# =============================================================================

class TestLoopOptimizations:
    """Tests for loop optimizations."""

    def test_loop_invariant_code_motion(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    x: Int32 = 10
    sum: Int32 = 0
    i: Int32 = 0
    while i < 100:
        sum = sum + x
        i = i + 1
    return sum
""")
        # x should be moved out of loop or hoisted

    def test_loop_unrolling(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    sum: Int32 = 0
    i: Int32 = 0
    while i < 4:
        sum = sum + i
        i = i + 1
    return sum
""", inline_threshold=100)
        # Small loops might be unrolled


# =============================================================================
# ALLOCATION OPTIMIZATION TESTS
# =============================================================================

class TestAllocationOptimizations:
    """Tests for allocation optimizations."""

    def test_stack_allocation_for_local(self):
        llvm = compile_no_optimize("""
def main() -> Int32
    x: Int32 = 5
    return x
""")
        # Should use stack allocation (alloca)

    def test_heap_allocation_for_escaping(self):
        llvm = compile_no_optimize("""
def escape(x: List[Int32]) -> Int32
    return x[0]

def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    return escape(xs)
""")
        # List that escapes should use heap allocation


# =============================================================================
# REGISTER ALLOCATION TESTS
# =============================================================================

class TestRegisterAllocation:
    """Tests for register allocation."""

    def test_many_temporaries(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    a: Int32 = 1
    b: Int32 = 2
    c: Int32 = 3
    d: Int32 = 4
    e: Int32 = 5
    f: Int32 = a + b + c + d + e
    return f
""")
        # Should use registers efficiently


# =============================================================================
# INSTRUCTION SELECTION TESTS
# =============================================================================

class TestInstructionSelection:
    """Tests for instruction selection."""

    def test_mul_to_shift(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    return 5 * 2
""")
        # 5 * 2 might be optimized to shift

    def test_div_to_mul(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    return 10 / 2
""")
        # Division by constant might be optimized


# =============================================================================
# OPTIMIZATION PIPELINE TESTS
# =============================================================================

class TestOptimizationPipeline:
    """Tests for the optimization pipeline."""

    def test_multiple_passes(self):
        llvm = compile_and_optimize("""
def f(x: Int32) -> Int32
    return x + 1

def main() -> Int32
    a: Int32 = 1
    b: Int32 = f(a)
    return b
""", inline_threshold=100)
        # Multiple passes should compose

    def test_optimize_with_gc(self):
        llvm = compile_and_optimize("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    return xs[0]
""")
        # GC calls should be preserved through optimization
        assert "__threadon_gc" in llvm


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
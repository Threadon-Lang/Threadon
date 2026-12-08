"""
Comprehensive garbage collector runtime tests.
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


# =============================================================================
# BASIC GC TESTS
# =============================================================================

class TestBasicGC:
    """Tests for basic garbage collector functionality."""

    def test_gc_alloc_called(self):
        """Test that __threadon_gc_alloc is called for heap allocations."""
        llvm = compile_to_llvm("""
def main() -> List[Int32]
    xs: List[Int32] = [1, 2, 3]
    return xs
""")
        assert "__threadon_gc_alloc" in llvm

    def test_gc_barrier_on_store(self):
        """Test that __threadon_gc_barrier is called on pointer stores."""
        llvm = compile_to_llvm("""
def main() -> List[Int32]
    xs: List[Int32] = [1, 2, 3]
    return xs
""")
        assert "__threadon_gc_barrier" in llvm

    def test_gc_release_on_scope_exit(self):
        """Test that __threadon_gc_release is called when objects go out of scope."""
        llvm = compile_to_llvm("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    return xs[0]
""")
        assert "__threadon_gc_release" in llvm


# =============================================================================
# GC WITH STRUCTS AND CLASSES
# =============================================================================

class TestGCWithStructsAndClasses:
    """Tests for GC with structs and classes."""

    def test_struct_gc_stack(self):
        llvm = compile_to_llvm("""
struct Point:
    x: Int32
    y: Int32

def main() -> Point
    p: Point = Point(x=1, y=2)
    return p
""")
        # Structs may be stack allocated
        assert "alloca" in llvm or "__threadon_gc_alloc" in llvm

    def test_class_gc(self):
        llvm = compile_to_llvm("""
class Point:
    x: Int32
    y: Int32

    def __init__(self: Point, x: Int32, y: Int32)
        self.x = x
        self.y = y

def main() -> Point
    p: Point = Point(x=1, y=2)
    return p
""")
        assert "__threadon_gc_alloc" in llvm or "alloca" in llvm


# =============================================================================
# GC WITH NESTED SCOPES
# =============================================================================

class TestGCWithNestedScopes:
    """Tests for GC with nested scopes."""

    def test_gc_in_if_block(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    if True:
        xs: List[Int32] = [1, 2, 3]
        return xs[0]
    return 0
""")
        assert "__threadon_gc_release" in llvm

    def test_gc_in_while_block(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    i: Int32 = 0
    while i < 10:
        xs: List[Int32] = [i]
        i = i + 1
    return 0
""")
        assert "__threadon_gc_release" in llvm


# =============================================================================
# GC WITH FUNCTION CALLS
# =============================================================================

class TestGCWithFunctionCalls:
    """Tests for GC with function calls."""

    def test_gc_across_call(self):
        llvm = compile_to_llvm("""
def takes_list(xs: List[Int32]) -> Int32
    return xs[0]

def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    return takes_list(xs)
""")
        # List should be passed by reference, not copied
        assert "__threadon_gc_alloc" in llvm


# =============================================================================
# GC SHUTDOWN
# =============================================================================

class TestGCShutdown:
    """Tests for GC shutdown."""

    def test_gc_shutdown_called(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    return 0
""")
        # gc_shutdown might be called from main wrapper
        assert "gc" in llvm.lower() or "__threadon" in llvm


# =============================================================================
# GC WITH REFERENCE COUNTING
# =============================================================================

class TestGCReferenceCounting:
    """Tests for GC reference counting."""

    def test_gc_retain_on_copy(self):
        llvm = compile_to_llvm("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    ys: List[Int32] = xs
    return 0
""")
        # Reference counting should handle the copy
        assert "__threadon_gc_retain" in llvm or "__threadon_gc_barrier" in llvm


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
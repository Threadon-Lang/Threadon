"""
Comprehensive kernel/kerneldef unit tests.
"""
import pytest

from compiler.threadon.importer import Importer
from compiler.threadon.parser import Parser
from compiler.threadon.checker import CombinedChecker


def check_ok(code: str):
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    return True


def check_fail(code: str):
    p = Parser()
    ast = p.parse(code)
    with pytest.raises(SystemExit):
        CombinedChecker().run_all(ast)
    return True


# =============================================================================
# BASIC KERNEL TESTS
# =============================================================================

class TestBasicKernels:
    """Tests for basic kernel definitions."""

    def test_simple_kernel(self):
        check_ok("""
kerneldef add_arrays(a: List[Int32], b: List[Int32], out: List[Int32])
    i: Int32 = 0
    while i < len(a):
        out[i] = a[i] + b[i]
        i = i + 1

def main() -> Int32
    return 0
""")

    def test_kernel_with_params(self):
        check_ok("""
kerneldef process(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return 0
""")

    def test_kernel_return_type(self):
        check_ok("""
kerneldef compute() -> Int32
    return 42

def main() -> Int32
    return 0
""")


# =============================================================================
# KERNEL CONTROL FLOW
# =============================================================================

class TestKernelControlFlow:
    """Tests for kernel control flow."""

    def test_kernel_while(self):
        check_ok("""
kerneldef loop_sum(n: Int32) -> Int32
    i: Int32 = 0
    sum: Int32 = 0
    while i < n:
        sum = sum + i
        i = i + 1
    return sum

def main() -> Int32
    return 0
""")

    def test_kernel_if(self):
        check_ok("""
kerneldef conditional(x: Int32) -> Int32
    if x > 0:
        return 1
    else:
        return 0

def main() -> Int32
    return 0
""")


# =============================================================================
# KERNEL WITH LOCAL VARIABLES
# =============================================================================

class TestKernelLocalVariables:
    """Tests for kernel local variables."""

    def test_kernel_locals(self):
        check_ok("""
kerneldef local_vars() -> Int32
    x: Int32 = 10
    y: Int32 = 20
    z: Int32 = x + y
    return z

def main() -> Int32
    return 0
""")

    def test_kernel_array_access(self):
        check_ok("""
kerneldef array_ops(a: List[Int32], out: List[Int32])
    i: Int32 = 0
    while i < len(a):
        out[i] = a[i] * 2
        i = i + 1

def main() -> Int32
    return 0
""")


# =============================================================================
# KERNEL ERROR CASES
# =============================================================================

class TestKernelErrors:
    """Tests for kernel error detection."""

    def test_kernel_no_variadic(self):
        check_fail("""
kerneldef bad(*args: Int32) -> Int32
    return 0

def main() -> Int32
    return 0
""")

    def test_kernel_no_default_params(self):
        check_fail("""
kerneldef bad(x: Int32 = 5) -> Int32
    return x

def main() -> Int32
    return 0
""")

    def test_kernel_in_function(self):
        check_fail("""
def outer() -> Int32
    kerneldef inner() -> Int32
        return 0
    return 0

def main() -> Int32
    return 0
""")

    def test_kernel_in_if(self):
        check_fail("""
def main() -> Int32
    if True:
        kerneldef inner() -> Int32
            return 0
    return 0
""")


# =============================================================================
# KERNEL TYPE CHECKING
# =============================================================================

class TestKernelTypeChecking:
    """Tests for kernel type checking."""

    def test_kernel_type_mismatch(self):
        check_fail("""
kerneldef bad() -> Int32
    return "hello"

def main() -> Int32
    return 0
""")

    def test_kernel_arg_mismatch(self):
        check_fail("""
kerneldef takes_int(x: Int32) -> Int32
    return x

def main() -> Int32
    return 0
""")


# =============================================================================
# KERNEL VS REGULAR FUNCTION
# =============================================================================

class TestKernelVsFunction:
    """Tests distinguishing kernels from regular functions."""

    def test_both_kernel_and_function(self):
        check_ok("""
kerneldef k_add(a: Int32, b: Int32) -> Int32
    return a + b

def f_add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return 0
""")

    def test_kernel_calls_function(self):
        check_ok("""
def helper(x: Int32) -> Int32
    return x * 2

kerneldef kernel() -> Int32
    return helper(5)

def main() -> Int32
    return 0
""")

    def test_function_calls_kernel(self):
        check_ok("""
kerneldef k_add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    x: Int32 = k_add(1, 2)
    return x
""")


# =============================================================================
# KERNEL IN CLASSES/STRUCTS
# =============================================================================

class TestKernelInStructs:
    """Tests for kernels in structs/classes."""

    def test_kernel_in_class(self):
        check_ok("""
class Processor:
    def __init__(self: Processor, value: Int32)
        self.value = value

    kerneldef process(self: Processor, x: Int32) -> Int32
        return self.value + x

def main() -> Int32
    return 0
""")


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
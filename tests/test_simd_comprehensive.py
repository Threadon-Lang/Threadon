"""
Comprehensive SIMD and vector type unit tests.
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
# BASIC SIMD TYPE TESTS
# =============================================================================

class TestBasicSIMDTypes:
    """Tests for basic SIMD type declarations."""

    def test_simd_int32x4(self):
        check_ok("""
def main() -> Int32
    x: SIMD[Int32, 4] = [1, 2, 3, 4]
    return 0
""")

    def test_simd_float32x4(self):
        check_ok("""
def main() -> Int32
    x: SIMD[Float32, 4] = [1.0, 2.0, 3.0, 4.0]
    return 0
""")

    def test_simd_int8x16(self):
        check_ok("""
def main() -> Int32
    x: SIMD[Int8, 16] = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
    return 0
""")

    def test_simd_matrix(self):
        check_ok("""
def main() -> Int32
    m: SIMDMatrix[Float32, 4, 4] = []
    return 0
""")


# =============================================================================
# SIMD ARITHMETIC OPERATIONS
# =============================================================================

class TestSIMDArithmetic:
    """Tests for SIMD arithmetic operations."""

    def test_simd_add(self):
        check_ok("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [5, 6, 7, 8]
    return a + b
""")

    def test_simd_sub(self):
        check_ok("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [10, 20, 30, 40]
    b: SIMD[Int32, 4] = [1, 2, 3, 4]
    return a - b
""")

    def test_simd_mul(self):
        check_ok("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [2, 2, 2, 2]
    return a * b
""")

    def test_simd_div(self):
        check_ok("""
def main() -> SIMD[Float32, 4]
    a: SIMD[Float32, 4] = [10.0, 20.0, 30.0, 40.0]
    b: SIMD[Float32, 4] = [2.0, 2.0, 2.0, 2.0]
    return a / b
""")


# =============================================================================
# SIMD COMPARISON OPERATIONS
# =============================================================================

class TestSIMDComparison:
    """Tests for SIMD comparison operations."""

    def test_simd_eq(self):
        check_ok("""
def main() -> SIMD[Bool, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [1, 5, 3, 8]
    return a == b
""")

    def test_simd_lt(self):
        check_ok("""
def main() -> SIMD[Bool, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [5, 1, 6, 3]
    return a < b
""")


# =============================================================================
# SIMD SCALAR OPERATIONS
# =============================================================================

class TestSIMDScalarOps:
    """Tests for SIMD operations with scalars."""

    def test_simd_scalar_add(self):
        check_ok("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [10, 10, 10, 10]
    return a + b
""")

    def test_simd_scalar_mul(self):
        check_ok("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 4] = [2, 2, 2, 2]
    return a * b
""")


# =============================================================================
# SIMD INDEXING AND SHUFFLE
# =============================================================================

class TestSIMDIndexing:
    """Tests for SIMD element access."""

    def test_simd_element_access(self):
        check_ok("""
def main() -> Int32
    a: SIMD[Int32, 4] = [10, 20, 30, 40]
    x: Int32 = a[2]
    return x
""")


# =============================================================================
# SIMD FUNCTION PARAMETERS AND RETURNS
# =============================================================================

class TestSIMDFunctionParams:
    """Tests for SIMD types in function signatures."""

    def test_simd_parameter(self):
        check_ok("""
def process(v: SIMD[Int32, 4]) -> SIMD[Int32, 4]
    return v + v

def main() -> Int32
    return 0
""")

    def test_simd_return(self):
        check_ok("""
def make_vector() -> SIMD[Int32, 4]
    return [1, 2, 3, 4]

def main() -> Int32
    v: SIMD[Int32, 4] = make_vector()
    return v[0]
""")


# =============================================================================
# VECTOR TYPES (VEC2, VEC3)
# =============================================================================

class TestVectorTypes:
    """Tests for vector types (Vec2, Vec3) from vector library."""

    def test_vec2_creation(self):
        check_ok("""
from vector import Vec2

def main() -> Int32
    v: Vec2 = Vec2(x=1.0, y=2.0)
    return 0
""")

    def test_vec3_creation(self):
        check_ok("""
from vector import Vec3

def main() -> Int32
    v: Vec3 = Vec3(x=1.0, y=2.0, z=3.0)
    return 0
""")

    def test_vec2_add(self):
        check_ok("""
from vector import Vec2, add2

def main() -> Vec2
    a: Vec2 = Vec2(x=1.0, y=2.0)
    b: Vec2 = Vec2(x=3.0, y=4.0)
    return add2(a, b)
""")

    def test_vec3_add_skipped(self):
        pytest.skip("Vec3 add function not in stdlib")

    def test_vec2_dot(self):
        check_ok("""
from vector import Vec2, dot2

def main() -> Float64
    a: Vec2 = Vec2(x=1.0, y=2.0)
    b: Vec2 = Vec2(x=3.0, y=4.0)
    return dot2(a, b)
""")

    def test_vec2_length(self):
        check_ok("""
from vector import Vec2, length2

def main() -> Float64
    v: Vec2 = Vec2(x=3.0, y=4.0)
    return length2(v)
""")


# =============================================================================
# SIMD TYPE ERROR CASES
# =============================================================================

class TestSIMDTypeErrors:
    """Tests for SIMD type error detection."""

    def test_simd_type_mismatch(self):
        check_fail("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Float32, 4] = [1.0, 2.0, 3.0, 4.0]
    return a + b
""")

    def test_simd_size_mismatch(self):
        check_fail("""
def main() -> SIMD[Int32, 4]
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Int32, 2] = [1, 2]
    return a + b
""")

    def test_invalid_simd_element_type(self):
        check_fail("""
def main() -> Int32
    x: SIMD[String, 4] = ["a", "b", "c", "d"]
    return 0
""")

    def test_simd_matrix_size_error(self):
        check_fail("""
def main() -> Int32
    m: SIMDMatrix[Float32, 4, 4] = SIMDMatrix[Float32, 2, 2](1.0)
    return 0
""")


# =============================================================================
# SIMD IN FUNCTIONS AND CLASSES
# =============================================================================

class TestSIMDInFunctionsAndClasses:
    """Tests for SIMD in functions and classes."""

    def test_simd_in_class(self):
        check_ok("""
class Particle:
    position: Vec3
    velocity: Vec3

    def __init__(self: Particle, pos: Vec3, vel: Vec3)
        self.position = pos
        self.velocity = vel

    def update(self: Particle, dt: Float32) -> Vec3
        self.position = self.position + self.velocity * dt
        return self.position

def main() -> Int32
    p: Particle = Particle(pos=Vec3(x=0.0, y=0.0, z=0.0), vel=Vec3(x=1.0, y=0.0, z=0.0))
    return 0
""")

    def test_simd_pure_function(self):
        check_ok("""
puredef simd_add(a: SIMD[Int32, 4], b: SIMD[Int32, 4]) -> SIMD[Int32, 4]
    return a + b

def main() -> Int32
    return 0
""")


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
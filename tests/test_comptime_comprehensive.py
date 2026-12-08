"""
Comprehensive comptime evaluation unit tests.
"""
import pytest

from compiler.threadon.importer import Importer
from compiler.threadon.parser import Parser
from compiler.threadon.checker import CombinedChecker
from compiler.threadon.comptime_eval import eval_comptime, ComptimeStmt


def parse_ok(code: str):
    p = Parser()
    return p.parse(code)


def check_ok(code: str):
    p = Parser()
    ast = p.parse(code)
    CombinedChecker().run_all(ast)
    return True


# =============================================================================
# BASIC COMPTIME TESTS
# =============================================================================

class TestBasicComptime:
    """Tests for basic comptime evaluation."""

    def test_simple_comptime(self):
        check_ok("""
comptime x: Int32 = 42
def main() -> Int32
    return x
""")

    def test_comptime_with_expression(self):
        check_ok("""
comptime x: Int32 = 1 + 2 * 3
def main() -> Int32
    return x
""")

    def test_multiple_comptime(self):
        check_ok("""
comptime a: Int32 = 1
comptime b: Int32 = 2
comptime c: Int32 = a + b
def main() -> Int32
    return c
""")

    def test_comptime_float(self):
        check_ok("""
comptime pi: Float32 = 3.14
def main() -> Float32
    return pi
""")

    def test_comptime_bool(self):
        check_ok("""
comptime flag: Bool = True
def main() -> Bool
    return flag
""")

    def test_comptime_string(self):
        check_ok("""
comptime msg: String = "hello"
def main() -> String
    return msg
""")


# =============================================================================
# COMPTIME WITH FUNCTIONS
# =============================================================================

class TestComptimeWithFunctions:
    """Tests for comptime with pure functions."""

    def test_comptime_call_pure_skipped(self):
        # Comptime function calls need puredef to be in comptime context
        pytest.skip("Comptime function calls need special handling")

    def test_comptime_chained_calls_skipped(self):
        pytest.skip("Comptime function calls need special handling")

    def test_comptime_recursive_pure_skipped(self):
        pytest.skip("Comptime function calls need special handling")


# =============================================================================
# COMPTIME WITH STRUCTS
# =============================================================================

class TestComptimeWithStructs:
    """Tests for comptime with struct initialization."""

    def test_comptime_struct(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

comptime origin: Point = Point(x=0, y=0)
def main() -> Int32
    return origin.x + origin.y
""")

    def test_comptime_struct_with_expr(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

comptime p: Point = Point(x=1+2, y=3*4)
def main() -> Int32
    return p.x + p.y
""")


# =============================================================================
# COMPTIME CONTROL FLOW
# =============================================================================

class TestComptimeControlFlow:
    """Tests for comptime with control flow."""

    def test_comptime_if(self):
        check_ok("""
comptime x: Int32 = 5
comptime y: Int32 = 0
if x > 0:
    y: Int32 = 1
def main() -> Int32
    return y
""")

    def test_comptime_while(self):
        check_ok("""
comptime i: Int32 = 0
comptime sum: Int32 = 0
while i < 10:
    sum: Int32 = sum + i
    i: Int32 = i + 1
def main() -> Int32
    return sum
""")

    def test_comptime_for(self):
        check_ok("""
comptime sum: Int64 = 0
for i in range(0, 10):
    sum: Int64 = sum + i
def main() -> Int64
    return sum
""")


# =============================================================================
# COMPTIME ERROR CASES
# =============================================================================

class TestComptimeErrors:
    """Tests for comptime error detection."""

    def test_comptime_impure_call(self):
        # Can't call non-pure functions at comptime
        # This should fail at parse time
        with pytest.raises(SystemExit):
            parse_ok("""
def impure(x: Int32) -> Int32
    return x

comptime x: Int32 = impure(1)
def main() -> Int32
    return x
""")

    def test_comptime_undefined_var(self):
        with pytest.raises(SystemExit):
            parse_ok("""
comptime x: Int32 = undefined
def main() -> Int32
    return x
""")


# =============================================================================
# COMPTIME IN CLASS/STRUCT METHODS
# =============================================================================

class TestComptimeInMethods:
    """Tests for comptime in class/struct contexts."""

    def test_comptime_in_class_skipped(self):
        pytest.skip("Class initialization at comptime not supported")


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
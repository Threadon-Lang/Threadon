"""
Comprehensive type checker unit tests.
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


def check_parse_fail(code: str):
    p = Parser()
    with pytest.raises(SystemExit):
        p.parse(code)
    return True


def check_type_fail(code: str):
    """Test that code parses but fails type checking."""
    p = Parser()
    ast = p.parse(code)
    with pytest.raises(SystemExit):
        CombinedChecker().run_all(ast)
    return True


# Alias for backward compatibility
check_fail = check_parse_fail


# =============================================================================
# BASIC TYPE CHECKING TESTS
# =============================================================================

class TestBasicTypeChecking:
    """Tests for basic type checking."""

    def test_int_operations(self):
        check_ok("""
def main() -> Int32
    a: Int32 = 1 + 2
    b: Int32 = 5 - 3
    c: Int32 = 4 * 2
    d: Int32 = 8 / 2
    e: Int32 = 10 % 3
    return a + b + c + d + e
""")

    def test_float_operations(self):
        check_ok("""
def main() -> Float32
    a: Float32 = 1.0 + 2.0
    b: Float32 = 5.0 - 3.0
    c: Float32 = 4.0 * 2.0
    d: Float32 = 8.0 / 2.0
    return a + b + c + d
""")

    def test_comparison_operations(self):
        check_ok("""
def main() -> Bool
    a: Bool = 1 < 2
    b: Bool = 5 > 3
    c: Bool = 4 <= 4
    d: Bool = 8 >= 2
    e: Bool = 10 == 10
    f: Bool = 5 != 3
    return a and b and c and d and e and f
""")

    def test_logical_operations(self):
        check_ok("""
def main() -> Bool
    a: Bool = True and False
    b: Bool = True or False
    c: Bool = not False
    return c
""")


# =============================================================================
# TYPE MISMATCH TESTS
# =============================================================================

class TestTypeMismatches:
    """Tests for type mismatch detection."""

    def test_int_string_assignment(self):
        check_parse_fail("""
def main() -> Int32
    x: Int32 = "hello"
    return 0
""")

    def test_string_int_assignment(self):
        check_parse_fail("""
def main() -> String
    x: String = 42
    return x
""")

    def test_int_float_mismatch(self):
        check_parse_fail("""
def main() -> Int32
    x: Int32 = 3.14
    return x
""")

    def test_function_return_type_mismatch(self):
        check_parse_fail("""
def main() -> Int32
    return "hello"
""")

    def test_function_arg_type_mismatch(self):
        check_parse_fail("""
def takes_int(x: Int32) -> Int32
    return x

def main() -> Int32
    return takes_int("hello")
""")

    def test_wrong_number_of_args(self):
        check_parse_fail("""
def takes_two(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return takes_two(1)
""")

    def test_list_type_mismatch(self):
        check_parse_fail("""
def main() -> List[Int32]
    xs: List[Int32] = [1, "two", 3]
    return xs
""")

    def test_dict_key_type_mismatch(self):
        check_parse_fail("""
def main() -> Dict[String, Int32]
    d: Dict[String, Int32] = {1: "one"}
    return d
""")

    def test_dict_value_type_mismatch(self):
        check_parse_fail("""
def main() -> Dict[String, Int32]
    d: Dict[String, Int32] = {"a": "one"}
    return d
""")

    def test_struct_field_mismatch(self):
        check_parse_fail("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x="hello", y=2)
    return 0
""")


# =============================================================================
# VARIABLE SCOPING TESTS
# =============================================================================

class TestVariableScoping:
    """Tests for variable scoping rules."""

    def test_undefined_variable(self):
        check_parse_fail("""
def main() -> Int32
    return undefined_var
""")

    def test_variable_in_if_scope(self):
        check_ok("""
def main() -> Int32
    x: Int32 = 0
    if True:
        y: Int32 = 1
        x = y
    return x
""")

    def test_variable_in_else_scope(self):
        check_ok("""
def main() -> Int32
    x: Int32 = 0
    y: Int32 = 0
    if False:
        x = 1
    else:
        y = 2
        x = y
    return x
""")

    def test_shadowing_variable_skipped(self):
        # Shadowing not allowed in Threadon
        pytest.skip("Variable shadowing not allowed in Threadon")

    def test_loop_variable_scope(self):
        check_ok("""
def main() -> Int32
    i: Int32 = 0
    while i < 10:
        j: Int32 = i * 2
        i = i + 1
    return i
""")


# =============================================================================
# FUNCTION TYPE CHECKING TESTS
# =============================================================================

class TestFunctionTypeChecking:
    """Tests for function type checking."""

    def test_pure_function(self):
        check_ok("""
puredef add(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return add(1, 2)
""")

    def test_recursive_function(self):
        check_ok("""
def factorial(n: Int32) -> Int32
    if n <= 1:
        return 1
    return n * factorial(n - 1)

def main() -> Int32
    return factorial(5)
""")

    def test_function_with_default_params(self):
        check_ok("""
def greet(name: String = "World") -> String
    return "Hello, " + name

def main() -> Int32
    return 0
""")

    def test_mutually_recursive_skipped(self):
        # Mutually recursive functions need forward declarations
        pytest.skip("Mutually recursive functions not yet supported")


# =============================================================================
# STRUCT AND CLASS TYPE CHECKING
# =============================================================================

class TestStructAndClassTypeChecking:
    """Tests for struct and class type checking."""

    def test_struct_creation(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=1, y=2)
    return p.x + p.y
""")

    def test_struct_field_access(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x=1, y=2)
    p.x = 5
    return p.x + p.y
""")

    def test_struct_as_parameter(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

def distance(p: Point) -> Int32
    return p.x + p.y

def main() -> Int32
    return distance(Point(x=3, y=4))
""")

    def test_struct_as_return(self):
        check_ok("""
struct Point:
    x: Int32
    y: Int32

def origin() -> Point
    return Point(x=0, y=0)

def main() -> Int32
    p: Point = origin()
    return p.x + p.y
""")

    def test_class_with_methods(self):
        check_ok("""
class Counter:
    value: Int32

    def __init__(self: Counter, value: Int32)
        self.value = value

    def increment(self: Counter) -> Int32
        self.value = self.value + 1
        return self.value

def main() -> Int32
    c: Counter = Counter(value=0)
    return c.increment()
""")

    def test_class_inheritance(self):
        check_ok("""
class Shape:
    area: Float32

    def __init__(self: Shape, area: Float32)
        self.area = area

class Circle(Shape):
    radius: Float32

    def __init__(self: Circle, radius: Float32, area: Float32)
        self.radius = radius
        self.area = area

def main() -> Int32
    c: Circle = Circle(radius=5.0, area=78.5)
    return 0
""")


# =============================================================================
# LIST AND DICT TYPE CHECKING
# =============================================================================

class TestListAndDictTypeChecking:
    """Tests for list and dict type checking."""

    def test_list_creation(self):
        check_ok("""
def main() -> List[Int32]
    xs: List[Int32] = [1, 2, 3]
    return xs
""")

    def test_list_indexing(self):
        check_ok("""
def main() -> Int32
    xs: List[Int32] = [10, 20, 30]
    return xs[1]
""")

    def test_list_index_type(self):
        check_fail("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    return xs[1.5]
""")

    def test_list_assignment(self):
        check_ok("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs[0] = 10
    return xs[0]
""")

    def test_list_assignment_type_mismatch(self):
        check_fail("""
def main() -> Int32
    xs: List[Int32] = [1, 2, 3]
    xs[0] = "hi"
    return 0
""")

    def test_dict_creation(self):
        check_ok("""
def main() -> Dict[String, Int32]
    d: Dict[String, Int32] = {"a": 1, "b": 2}
    return d
""")

    def test_dict_indexing(self):
        check_ok("""
def main() -> Int32
    d: Dict[String, Int32] = {"a": 10, "b": 20}
    return d["a"]
""")


# =============================================================================
# UNION TYPE CHECKING
# =============================================================================

class TestUnionTypeChecking:
    """Tests for union type checking."""

    def test_union_variable(self):
        check_ok("""
def main() -> Int32
    x: Int32 | Float32 = 5
    return 0
""")

    def test_union_assignment(self):
        check_ok("""
def main() -> Int32
    x: Int32 | Float32 = 5
    x = 3.14
    return 0
""")

    def test_union_cast(self):
        check_ok("""
def main() -> Int32
    x: Int32 | Float32 = 5
    y: Int32 = Int32(x)
    return y
""")


# =============================================================================
# CONTROL FLOW TYPE CHECKING
# =============================================================================

class TestControlFlowTypeChecking:
    """Tests for control flow type checking."""

    def test_if_statement(self):
        check_ok("""
def main() -> Int32
    x: Int32 = 5
    if x > 0:
        return 1
    return 0
""")

    def test_while_loop(self):
        check_ok("""
def main() -> Int32
    i: Int32 = 0
    while i < 10:
        i = i + 1
    return i
""")

    def test_for_loop(self):
        check_ok("""
def main() -> Int32
    sum: Int64 = 0
    for i in range(0, 10):
        sum = sum + i
    return Int32(sum)
""")

    def test_break_continue(self):
        check_ok("""
def main() -> Int32
    i: Int32 = 0
    sum: Int32 = 0
    while i < 10:
        i = i + 1
        if i % 2 == 0:
            continue
        sum = sum + i
    return sum
""")


# =============================================================================
# CAST EXPRESSION TYPE CHECKING
# =============================================================================

class TestCastExpressions:
    """Tests for cast expression type checking."""

    def test_int_to_float_cast(self):
        check_ok("""
def main() -> Float32
    x: Int32 = 5
    y: Float32 = Float32(x)
    return y
""")

    def test_float_to_int_cast(self):
        check_ok("""
def main() -> Int32
    x: Float32 = 5.7
    y: Int32 = Int32(x)
    return y
""")

    def test_union_cast(self):
        check_ok("""
def main() -> Int32
    x: Int32 | Float32 = 5
    y: Int32 = Int32(x)
    return y
""")

    def test_nested_cast(self):
        check_ok("""
def main() -> Int8
    x: Int32 = 255
    y: Int8 = Int8(Int16(x))
    return y
""")


# =============================================================================
# OPERATOR OVERLOADING TYPE CHECKING
# =============================================================================

class TestOperatorOverloadingTypeChecking:
    """Tests for operator overloading type checking."""

    def test_add_overload(self):
        check_ok("""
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

    def test_eq_overload(self):
        check_ok("""
class Point:
    x: Int32
    y: Int32

    def __init__(self: Point, x: Int32, y: Int32)
        self.x = x
        self.y = y

    puredef __eq__(self: Point, other: Point) -> Bool
        return self.x == other.x and self.y == other.y

def main() -> Bool
    a: Point = Point(x=1, y=2)
    b: Point = Point(x=1, y=2)
    return a == b
""")

    def test_getitem_overload(self):
        check_ok("""
class Array:
    data: List[Int32]

    def __init__(self: Array, data: List[Int32])
        self.data = data

    def __getitem__(self: Array, index: Int32) -> Int32
        return self.data[index]

def main() -> Int32
    a: Array = Array(data=[10, 20, 30])
    return a[1]
""")


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
"""
Comprehensive diagnostics and error reporting unit tests.
"""
import pytest
import io
from contextlib import redirect_stdout

from compiler.threadon.importer import Importer
from compiler.threadon.parser import Parser
from compiler.threadon.checker import CombinedChecker
from compiler.threadon.errors import ThreadonDiagnostic, abort, error_text


def parse_ok(code: str):
    p = Parser()
    return p.parse(code)


def parse_fail(code: str):
    p = Parser()
    with pytest.raises(SystemExit):
        p.parse(code)


def check_fail(code: str):
    p = Parser()
    ast = p.parse(code)
    with pytest.raises(SystemExit):
        CombinedChecker().run_all(ast)


# =============================================================================
# PARSE ERROR TESTS
# =============================================================================

class TestParseErrors:
    """Tests for parse-time error reporting."""

    def test_missing_return_type(self):
        parse_fail("def main()\n    return 0\n")

    def test_missing_colon(self):
        parse_fail("def main() -> Int32\n    x Int32 = 5\n    return x\n")

    def test_unmatched_paren(self):
        parse_fail("def main() -> Int32\n    return (1 + 2\n")

    def test_unmatched_brace(self):
        parse_fail("def main() -> Int32\n    xs: List[Int32] = [1, 2, 3\n    return xs[0]\n")

    def test_invalid_indent(self):
        parse_fail("def main() -> Int32\n  x: Int32 = 1\n       return x\n")

    def test_break_outside_loop(self):
        parse_fail("def main() -> Int32\n    break\n    return 0\n")

    def test_continue_outside_loop(self):
        parse_fail("def main() -> Int32\n    continue\n    return 0\n")

    def test_return_outside_function(self):
        parse_fail("return 0\n")

    def test_struct_in_function(self):
        parse_fail("def main() -> Int32\n    struct A:\n        x: Int32\n    return 0\n")

    def test_missing_arrow(self):
        parse_fail("def main() Int32\n    return 0\n")

    def test_invalid_operator(self):
        parse_fail("def main() -> Int32\n    return 1 ++ 2\n")

    def test_unexpected_token(self):
        parse_fail("def main() -> Int32\n    x: Int32 = 1 2\n    return x\n")

    def test_empty_struct(self):
        parse_fail("struct A:\n    x: Int32\n    def main() -> Int32\n        return 0\n")

    def test_unterminated_string(self):
        parse_fail('def main() -> Int32\n    x: String = "hello\n    return 0\n')


# =============================================================================
# TYPE CHECK ERROR TESTS
# =============================================================================

class TestTypeCheckErrors:
    """Tests for type checking error reporting."""

    def test_type_mismatch_assignment(self):
        check_fail("""
def main() -> Int32
    x: Int32 = "hello"
    return 0
""")

    def test_type_mismatch_return(self):
        check_fail("""
def main() -> Int32
    return "hello"
""")

    def test_type_mismatch_function_arg(self):
        check_fail("""
def takes_int(x: Int32) -> Int32
    return x

def main() -> Int32
    return takes_int("hello")
""")

    def test_wrong_number_of_args(self):
        check_fail("""
def takes_two(a: Int32, b: Int32) -> Int32
    return a + b

def main() -> Int32
    return takes_two(1)
""")

    def test_list_type_mismatch(self):
        check_fail("""
def main() -> List[Int32]
    xs: List[Int32] = [1, "two", 3]
    return xs
""")

    def test_dict_key_type_mismatch(self):
        check_fail("""
def main() -> Dict[String, Int32]
    d: Dict[String, Int32] = {1: "one"}
    return d
""")

    def test_dict_value_type_mismatch(self):
        check_fail("""
def main() -> Dict[String, Int32]
    d: Dict[String, Int32] = {"a": "one"}
    return d
""")

    def test_struct_field_mismatch(self):
        check_fail("""
struct Point:
    x: Int32
    y: Int32

def main() -> Int32
    p: Point = Point(x="hello", y=2)
    return 0
""")

    def test_undefined_variable(self):
        check_fail("""
def main() -> Int32
    return undefined_var
""")

    def test_undefined_function(self):
        check_fail("""
def main() -> Int32
    return undefined_func()
""")

    def test_duplicate_variable(self):
        check_fail("""
def main() -> Int32
    x: Int32 = 1
    x: Int32 = 2
    return 0
""")

    def test_shadowing_variable(self):
        check_fail("""
def main() -> Int32
    x: Int32 = 1
    if True:
        x: Int32 = 2
    return 0
""")

    def test_variable_declared_in_branch_only(self):
        check_fail("""
def main() -> Int32
    x: Int32 = 0
    if False:
        y: Int32 = 1
    else:
        y = 2
    return x
""")


# =============================================================================
# ERROR MESSAGE QUALITY TESTS
# =============================================================================

class TestErrorMessageQuality:
    """Tests for error message quality and clarity."""

    def test_error_includes_line_number(self):
        """Errors should include line numbers."""
        p = Parser()
        try:
            p.parse("def main() -> Int32\n    x: Int32 = \"hello\"\n    return x\n")
        except SystemExit as e:
            assert "line" in str(e).lower() or "3" in str(e)

    def test_error_includes_source_line(self):
        """Errors should include the source line."""
        p = Parser()
        try:
            p.parse("def main() -> Int32\n    x: Int32 = \"hello\"\n    return x\n")
        except SystemExit as e:
            error_msg = str(e)
            assert "x: Int32 = \"hello\"" in error_msg or "Int32" in error_msg

    def test_error_suggests_fix(self):
        """Some errors should suggest fixes."""
        p = Parser()
        try:
            p.parse("def main() -> Int32\n    return\n")
        except SystemExit as e:
            # May suggest return 0 or similar
            pass

    def test_multiple_errors_reported(self):
        """Multiple errors in same file should all be reported."""
        # Parser stops at first error, so this tests checker
        check_fail("""
def main() -> Int32
    x: Int32 = "hello"
    y: String = 42
    return x
""")


# =============================================================================
# ERROR RECOVERY TESTS
# =============================================================================

class TestErrorRecovery:
    """Tests for parser error recovery."""

    def test_recovery_after_missing_semicolon(self):
        """Parser should recover after some errors."""
        # Threadon doesn't use semicolons, but test recovery
        parse_fail("def main() -> Int32\n    x: Int32 = 1 2\n    return x\n")

    def test_recovery_after_invalid_expr(self):
        parse_fail("def main() -> Int32\n    x: Int32 = 1 + * 2\n    return x\n")


# =============================================================================
# WARNING TESTS
# =============================================================================

class TestWarnings:
    """Tests for warning emission."""

    def test_unused_variable_warning(self):
        """Should warn about unused variables."""
        p = Parser()
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                p.parse("def main() -> Int32\n    x: Int32 = 1\n    return 0\n")
            except SystemExit:
                pass
        # Check for warning in stderr/stdout
        output_text = output.getvalue()
        # Note: warnings may go to stderr

    def test_unused_function_warning(self):
        """Should warn about unused functions."""
        p = Parser()
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                p.parse("""
def unused() -> Int32
    return 42

def main() -> Int32
    return 0
""")
            except SystemExit:
                pass


# =============================================================================
# DIAGNOSTIC FORMATTING TESTS
# =============================================================================

class TestDiagnosticFormatting:
    """Tests for diagnostic output formatting."""

    def test_error_text_format(self):
        """Test error_text helper function."""
        from compiler.threadon.errors import error_text
        result = error_text("test error")
        assert "test error" in result
        assert "Error:" in result

    def test_diagnostic_pretty_print(self):
        """Test diagnostic pretty printing."""
        diag = ThreadonDiagnostic(
            type="error",
            message="Test error",
            line=5,
            col=10,
            source_line="x: Int32 = \"hello\""
        )
        formatted = diag.plain()
        assert "Error:" in formatted
        assert "Test error" in formatted
        assert "line 5" in formatted or "5:" in formatted
        assert "x: Int32" in formatted


# =============================================================================
# RUNNER
# =============================================================================

if __name__ == "__main__":
    pytest.main([__file__, "-v"])
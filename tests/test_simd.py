"""Tests for SIMD (fixed-length vector) type."""
import shutil
import pytest

from compile_test import run_llvm
from compiler.threadon.compiler import compile_source
from compiler.threadon.importer import Importer


def _run(source, debug_mode=False):
    llvm = compile_source(source, importer=Importer(), debug_mode=debug_mode)
    return run_llvm(llvm)


def test_simd_basic_literal():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [1, 2, 3, 4]
    print(v)
    print(len(v))
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1, 2, 3, 4]" in result.stdout
    assert "4" in result.stdout


def test_simd_arithmetic_int():
    src = """
def main() -> Int32
    a: SIMD[Int32, 4] = [10, 20, 30, 40]
    b: SIMD[Int32, 4] = [1, 2, 3, 4]
    print(a + b)
    print(a - b)
    print(a * b)
    print(a / b)
    print(a // b)
    print(a % b)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[11, 22, 33, 44]" in result.stdout
    assert "[9, 18, 27, 36]" in result.stdout
    assert "[10, 40, 90, 160]" in result.stdout
    assert "[10, 10, 10, 10]" in result.stdout  # division
    assert "[0, 0, 0, 0]" in result.stdout  # remainder


def test_simd_arithmetic_float():
    src = """
def main() -> Int32
    a: SIMD[Float32, 3] = [10.0, 20.0, 30.0]
    b: SIMD[Float32, 3] = [3.0, 4.0, 5.0]
    print(a + b)
    print(a / b)
    print(a // b)
    print(a % b)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[13.000000, 24.000000, 35.000000]" in result.stdout
    assert "[3.333333, 5.000000, 6.000000]" in result.stdout
    assert "[3.000000, 5.000000, 6.000000]" in result.stdout  # floordiv
    assert "[1.000000, 0.000000, 0.000000]" in result.stdout  # remainder


def test_simd_comparison():
    src = """
def main() -> Int32
    a: SIMD[Int32, 3] = [1, 5, 3]
    b: SIMD[Int32, 3] = [2, 5, 1]
    print(a < b)
    print(a > b)
    print(a <= b)
    print(a >= b)
    print(a == b)
    print(a != b)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[true, false, false]" in result.stdout
    assert "[false, false, true]" in result.stdout
    assert "[true, true, false]" in result.stdout
    assert "[false, true, true]" in result.stdout
    assert "[false, true, false]" in result.stdout
    assert "[true, false, true]" in result.stdout


def test_simd_nested():
    src = """
def main() -> Int32
    nested: SIMD[SIMD[Int32, 2], 3] = [[1, 2], [3, 4], [5, 6]]
    print(nested)
    inner: SIMD[Int32, 2] = nested[1]
    print(inner)
    print(nested[0][1])
    nested[2] = [7, 8]
    print(nested)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1, 2, 3, 4, 5, 6]" in result.stdout
    assert "[3, 4]" in result.stdout
    assert "2" in result.stdout
    assert "[1, 2, 3, 4, 7, 8]" in result.stdout


def test_simd_index_access():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [10, 20, 30, 40]
    print(v[0])
    print(v[1])
    print(v[3])
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "10" in result.stdout
    assert "20" in result.stdout
    assert "40" in result.stdout


def test_simd_index_assignment():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [1, 2, 3, 4]
    v[1] = 99
    print(v)
    v[3] = 88
    print(v)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1, 99, 3, 4]" in result.stdout
    assert "[1, 99, 3, 88]" in result.stdout


def test_simd_negative_index():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [10, 20, 30, 40]
    print(v[-1])
    print(v[-2])
    print(v[-4])
    v[-1] = 99
    v[-3] = 88
    print(v)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "40" in result.stdout
    assert "30" in result.stdout
    assert "10" in result.stdout
    assert "[10, 88, 30, 99]" in result.stdout


@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_simd_out_of_bounds_debug():
    src = """
def main() -> Int32
    v: SIMD[Int32, 3] = [1, 2, 3]
    print(v[5])
    return 0
"""
    result = _run(src, debug_mode=True)
    assert result.returncode != 0
    assert "SIMD index out of bounds" in result.stderr


@pytest.mark.skipif(shutil.which("lli") is None, reason="lli not available")
def test_simd_negative_index_debug():
    src = """
def main() -> Int32
    v: SIMD[Int32, 3] = [1, 2, 3]
    print(v[-1])
    return 0
"""
    result = _run(src, debug_mode=True)
    assert result.returncode != 0
    assert "SIMD index out of bounds" in result.stderr


def test_simd_kerneldef():
    src = """
kerneldef simd_add(a: SIMD[Int32, 4], b: SIMD[Int32, 4]) -> SIMD[Int32, 4]
    return a + b

kerneldef simd_scale(v: SIMD[Float32, 3], s: Float32) -> SIMD[Float32, 3]
    scale_vec: SIMD[Float32, 3] = [s, s, s]
    return v * scale_vec

def main() -> Int32
    x: SIMD[Int32, 4] = [1, 2, 3, 4]
    y: SIMD[Int32, 4] = [10, 20, 30, 40]
    print(simd_add(x, y))
    f: SIMD[Float32, 3] = [1.0, 2.0, 3.0]
    print(simd_scale(f, 2.0))
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[11, 22, 33, 44]" in result.stdout
    assert "[2.000000, 4.000000, 6.000000]" in result.stdout


def test_simd_various_int_types():
    src = """
def main() -> Int32
    a: SIMD[Int8, 4] = [1, 2, 3, 4]
    b: SIMD[Int8, 4] = [10, 20, 30, 40]
    print("Int8:", a + b)

    c: SIMD[UInt8, 4] = [200, 210, 220, 230]
    d: SIMD[UInt8, 4] = [10, 20, 30, 40]
    print("UInt8:", c + d)
    print("UInt8 div:", c / d)
    print("UInt8 mod:", c % d)

    e: SIMD[Int16, 3] = [1000, 2000, 3000]
    f: SIMD[Int16, 3] = [10, 20, 30]
    print("Int16:", e * f)

    g: SIMD[Int64, 2] = [10000000000, 20000000000]
    h: SIMD[Int64, 2] = [100, 200]
    print("Int64:", g / h)

    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[11, 22, 33, 44]" in result.stdout
    assert "[210, 230, 250, 14]" in result.stdout  # UInt8 wrap


def test_simd_in_struct():
    src = """
struct Wrapper:
    data: SIMD[Int32, 3]

def main() -> Int32
    w: Wrapper = Wrapper(data=[1, 2, 3])
    print(w.data)
    print(w.data[1])
    w.data[0] = 99
    print(w.data)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1, 2, 3]" in result.stdout
    assert "2" in result.stdout
    assert "[99, 2, 3]" in result.stdout


def test_simd_bool_element():
    src = """
def main() -> Int32
    a: SIMD[Int32, 3] = [1, 2, 3]
    b: SIMD[Int32, 3] = [2, 2, 2]
    m: SIMD[Bool, 3] = a < b
    print(m)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[true, false, false]" in result.stdout


def test_simd_length_constant():
    src = """
def main() -> Int32
    v: SIMD[Int32, 5] = [1, 2, 3, 4, 5]
    n: Int64 = len(v)
    print(n)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "5" in result.stdout


def test_simd_mismatched_type_error():
    src = """
def main() -> Int32
    a: SIMD[Int32, 4] = [1, 2, 3, 4]
    b: SIMD[Float32, 4] = [1.0, 2.0, 3.0, 4.0]
    print(a + b)
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "matching types" in str(e) or "must have the same type" in str(e)


def test_simd_wrong_length_error():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [1, 2, 3]
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "expects type SIMD" in str(e) or "got List" in str(e)


def test_simd_invalid_element_type():
    src = """
def main() -> Int32
    v: SIMD[String, 4] = ["a", "b", "c", "d"]
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "integer or a float" in str(e) or "must be SIMD" in str(e)


def test_simd_no_resize():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [1, 2, 3, 4]
    v.append(5)
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "fixed length" in str(e) or "cannot be resized" in str(e)


def test_simd_no_slice():
    src = """
def main() -> Int32
    v: SIMD[Int32, 4] = [1, 2, 3, 4]
    s = v[1:3]
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "Unknown variable" in str(e) or "slice" in str(e).lower()


def test_simd_pow_rejected():
    src = """
def main() -> Int32
    a: SIMD[Int32, 3] = [1, 2, 3]
    b: SIMD[Int32, 3] = [2, 2, 2]
    print(a ** b)
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "does not support operator" in str(e) or "not supported" in str(e)


def test_simd_bool_literal():
    src = """
def main() -> Int32
    m: SIMD[Bool, 3] = [True, True, False]
    print(m)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[true, true, false]" in result.stdout


def test_simd_mixed_scalar_not_allowed():
    src = """
def main() -> Int32
    a: SIMD[Int32, 3] = [1, 2, 3]
    print(a + 1)
    return 0
"""
    try:
        compile_source(src, importer=Importer())
        assert False, "Should have raised error"
    except Exception as e:
        assert "matching types" in str(e) or "requires matching" in str(e)


def test_simd_broadcast_declaration():
    src = """
def main() -> Int32
    x: SIMD[Float16, 3] = 4.0
    print(x)
    y: SIMD[Int32, 4] = 7
    print(y)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[4.000000, 4.000000, 4.000000]" in result.stdout
    assert "[7, 7, 7, 7]" in result.stdout


def test_simd_broadcast_assignment():
    src = """
def main() -> Int32
    x: SIMD[Float32, 3] = [1.0, 2.0, 3.0]
    print("initial:", x)
    x = 5.0
    print("after broadcast:", x)
    y: SIMD[Int32, 4] = [1, 2, 3, 4]
    print("int initial:", y)
    y = 99
    print("int broadcast:", y)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1.000000, 2.000000, 3.000000]" in result.stdout
    assert "[5.000000, 5.000000, 5.000000]" in result.stdout
    assert "[1, 2, 3, 4]" in result.stdout or "[1.000000, 2.000000, 3.000000, 4.000000]" in result.stdout
    assert "[99, 99, 99, 99]" in result.stdout


def test_simd_sum():
    src = """
def main() -> Int32
    v: SIMD[Float32, 8] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    s: Float32 = v.sum()
    print(s)
    v2: SIMD[Int32, 4] = [10, 20, 30, 40]
    s2: Int32 = v2.sum()
    print(s2)
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "36.000000" in result.stdout  # 1+2+3+4+5+6+7+8 = 36
    assert "100" in result.stdout  # 10+20+30+40 = 100


def test_simd_list_reserve_and_with_capacity():
    src = """
def main() -> Int32
    xs: List[SIMD[Int32, 4]] = []
    xs.reserve(8)
    xs.append([1, 2, 3, 4])
    ys: List[SIMD[Int32, 4]] = xs.with_capacity(8)
    ys.append([5, 6, 7, 8])
    print(len(xs))
    print(xs[0])
    print(len(ys))
    print(ys[0])
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "1\n[1, 2, 3, 4]\n1\n[5, 6, 7, 8]" in result.stdout


def test_simdmatrix_row_access():
    src = """
def main() -> Int32
    m: SIMDMatrix[Float32, 4, 2] = []
    m[0] = [1.0, 2.0, 3.0, 4.0]
    m[1] = [5.0, 6.0, 7.0, 8.0]
    print(m[0])
    print(m[1])
    m[0][1] = 9.0
    print(m[0])
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[1.000000, 2.000000, 3.000000, 4.000000]" in result.stdout
    assert "[5.000000, 6.000000, 7.000000, 8.000000]" in result.stdout
    assert "[1.000000, 9.000000, 3.000000, 4.000000]" in result.stdout


def test_simdmatrix_broadcast_row():
    src = """
def main() -> Int32
    m: SIMDMatrix[Int32, 4, 2] = []
    m[0] = 7
    m[1] = [1, 2, 3, 4]
    print(m[0])
    print(m[1])
    return 0
"""
    result = _run(src)
    assert result.returncode == 0, result.stderr
    assert "[7, 7, 7, 7]" in result.stdout
    assert "[1, 2, 3, 4]" in result.stdout


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
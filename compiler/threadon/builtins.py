BUILTIN_SIGS = {
    "print": ([("values", "poly*")], "NoneType"),
    "input": ([("prompt", "String")], "String"),
    "len": ([("coll", "poly")], "Int64"),
    "dict_key": ([("dict", "poly"), ("index", "Int64")], "poly"),
    "chr": ([("code", "Int32")], "String"),
    "type": ([("value", "poly")], "String"),
    "thread_exit": ([], "NoneType"),
    "collect": ([], "NoneType"),
}


def is_list_type(t):
    if not isinstance(t, str):
        return False
    return t.startswith("List[") and t.endswith("]")


def is_dict_type(t):
    if not isinstance(t, str):
        return False
    return t.startswith("Dict[") and t.endswith("]")


def _split_top_level(text, sep=","):
    """Split ``text`` on ``sep`` occurrences outside brackets/angle brackets."""
    parts = []
    depth = 0
    start = 0
    for i, ch in enumerate(text):
        if ch in "[<":
            depth += 1
        elif ch in "]>":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


def is_simd_type(t):
    """Whether ``t`` is a SIMD type string (e.g. ``SIMD[Int32,4]``)."""
    if not isinstance(t, str):
        return False
    return (
        t.startswith("SIMD[") and t.endswith("]")
    ) or (
        t.startswith("simd<") and t.endswith(">")
    )


def is_simdmatrix_type(t):
    """Whether ``t`` is a SIMDMatrix type string (e.g. ``SIMDMatrix[Float32,8,256]``)."""
    if not isinstance(t, str):
        return False
    return t.startswith("SIMDMatrix[") and t.endswith("]")


def simdmatrix_elem_width_rows(t):
    """Return ``(element_type, vector_width, row_count)`` for a SIMDMatrix type, or ``(None, None, None)``."""
    if not is_simdmatrix_type(t):
        return None, None, None
    inner = t[11:-1]  # Remove "SIMDMatrix[" and "]"
    parts = _split_top_level(inner)
    if len(parts) != 3:
        return None, None, None
    try:
        vector_width = int(parts[1].strip())
        row_count = int(parts[2].strip())
    except (TypeError, ValueError):
        return None, None, None
    return parts[0].strip(), vector_width, row_count


def simdmatrix_flat_lanes(t):
    """Total number of scalar lanes when a SIMDMatrix type is flattened."""
    elem, width, rows = simdmatrix_elem_width_rows(t)
    if elem is None:
        return 0
    return width * rows


def simdmatrix_leaf_type(t):
    """Scalar element type of a SIMDMatrix type."""
    elem, _, _ = simdmatrix_elem_width_rows(t)
    return elem


def is_valid_simdmatrix_type(t):
    """Validate a SIMDMatrix type."""
    elem, width, rows = simdmatrix_elem_width_rows(t)
    if elem is None or width is None or rows is None:
        return False
    if width <= 0 or rows <= 0:
        return False
    allowed = set(ALL_INT_TYPES) | set(FLOAT_TYPES) | {"Bool"}
    return elem in allowed


def simd_elem_and_size(t):
    """Return ``(element_type, size)`` for a SIMD type, or ``(None, None)``."""
    if not is_simd_type(t):
        return None, None
    if t.startswith("SIMD["):
        inner = t[5:-1]
    else:  # legacy ``simd<T, N>`` spelling
        inner = t[5:-1]
    parts = _split_top_level(inner)
    if len(parts) != 2:
        return None, None
    try:
        size = int(parts[1].strip())
    except (TypeError, ValueError):
        return None, None
    return parts[0].strip(), size


def simd_shape(t):
    """Lane counts of a SIMD type, outermost first."""
    if not is_simd_type(t):
        return ()
    elem, size = simd_elem_and_size(t)
    return (size,) + simd_shape(elem)


def simd_flat_lanes(t):
    """Total number of scalar lanes when a SIMD type is flattened."""
    shape = simd_shape(t)
    lanes = 1
    for size in shape:
        lanes *= size
    return lanes


def simd_leaf_type(t):
    """Scalar element type at the innermost level of a SIMD type."""
    while is_simd_type(t):
        t, _ = simd_elem_and_size(t)
    return t


def simd_with_leaf(t, leaf):
    """Replace the innermost element type of a SIMD type with ``leaf``."""
    if not is_simd_type(t):
        return leaf
    elem, size = simd_elem_and_size(t)
    return f"SIMD[{simd_with_leaf(elem, leaf)},{size}]"


def is_valid_simd_type(t, allow_bool=False):
    """Validate a SIMD type and its (possibly nested) element type."""
    if not is_simd_type(t):
        return False
    elem, size = simd_elem_and_size(t)
    if elem is None or size is None or size <= 0:
        return False
    if is_simd_type(elem):
        return is_valid_simd_type(elem, allow_bool=allow_bool)
    allowed = set(ALL_INT_TYPES) | set(FLOAT_TYPES)
    if allow_bool:
        allowed.add("Bool")
    return elem in allowed


def dict_kv_types(t):
    inner = t[5:-1]
    comma_idx = None
    depth = 0
    for ci, ch in enumerate(inner):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        elif ch == "," and depth == 0:
            comma_idx = ci
            break
    if comma_idx is not None:
        return inner[:comma_idx].strip(), inner[comma_idx + 1:].strip()
    return inner.strip(), "Unknown"

INT_TYPES = ("Int8", "Int16", "Int32", "Int64", "Int256")
UINT_TYPES = ("UInt8", "UInt16", "UInt32", "UInt64", "UInt256")
ALL_INT_TYPES = INT_TYPES + UINT_TYPES
FLOAT_TYPES = ("Float16", "Float32", "Float64")

NUMERIC_TYPES = ALL_INT_TYPES + FLOAT_TYPES

PRINTABLE_TYPES = ALL_INT_TYPES + FLOAT_TYPES + ("Bool", "String", "NoneType", "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString")
CONVERTIBLE_TO_INT = FLOAT_TYPES + ALL_INT_TYPES + ("Bool", "String")
CONVERTIBLE_TO_FLOAT = ALL_INT_TYPES + FLOAT_TYPES + ("String",)
CONVERTIBLE_TO_BOOL = ALL_INT_TYPES + FLOAT_TYPES + ("String",)

# A type group is a set of types that a variable may take on. The compiler
# expands a group to its concrete members at parse time and stores a value as a
# tagged union, so every error involving a group is caught at compile time.
GROUP_DEFS = {
    "Int": ALL_INT_TYPES,
    "Float": FLOAT_TYPES,
    "Number": NUMERIC_TYPES,
    "Builtin": ALL_INT_TYPES + FLOAT_TYPES + ("Bool", "String", "NoneType"),
}


def is_group(name):
    return name in GROUP_DEFS


def group_members(name):
    """Concrete member types of a group keyword (or None)."""
    return GROUP_DEFS.get(name)


def union_str(members):
    """Canonical string for a union type, e.g. 'Union[Int32|Int64]'."""
    return "Union[" + "|".join(sorted(members)) + "]"


def union_members(t):
    """Member types of a 'Union[...]' string, or None."""
    if isinstance(t, str) and t.startswith("Union[") and t.endswith("]"):
        inner = t[len("Union["):-1]
        if not inner:
            return ()
        return tuple(sorted(inner.split("|")))
    return None


def is_union_type(t):
    return union_members(t) is not None


def expand_type(t):
    """Concrete members a type annotation can hold.

    Groups and unions expand to their members; any other type is its own
    single member.
    """
    if is_group(t):
        return tuple(group_members(t))
    m = union_members(t)
    if m is not None:
        return m
    return (t,)


def _int_width(t):
    return int(t[4:] if t.startswith("UInt") else t[3:])


def common_numeric_type(a, b):
    """Type used when two numeric types are combined in one operation.

    Returns None when the two types cannot be combined.
    """
    if a in ALL_INT_TYPES and b in ALL_INT_TYPES:
        if a == b:
            return a
        aw, bw = _int_width(a), _int_width(b)
        if aw != bw:
            return a if aw > bw else b
        if a.startswith("UInt") or b.startswith("UInt"):
            return "UInt" + str(aw)
    if a in FLOAT_TYPES and b in FLOAT_TYPES:
        if a == b:
            return a
        order = {"Float16": 0, "Float32": 1, "Float64": 2}
        return a if order[a] > order[b] else b
    if a in ALL_INT_TYPES and b in FLOAT_TYPES:
        return b
    if a in FLOAT_TYPES and b in ALL_INT_TYPES:
        return a
    return None


def _is_printable(t, aggregate_types=None):
    if t in PRINTABLE_TYPES:
        return True
    if is_union_type(t):
        return all(
            _is_printable(m, aggregate_types) for m in union_members(t)
        )
    if aggregate_types and t in aggregate_types:
        return True
    if is_simd_type(t):
        return _is_printable(simd_leaf_type(t), aggregate_types)
    if isinstance(t, str) and t.startswith("List[") and t.endswith("]"):
        return _is_printable(t[5:-1], aggregate_types)
    if isinstance(t, str) and t.startswith("Dict[") and t.endswith("]"):
        inner = t[5:-1]
        comma_idx = None
        depth = 0
        for ci, ch in enumerate(inner):
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
            elif ch == ',' and depth == 0:
                comma_idx = ci
                break
        if comma_idx is not None:
            key_type = inner[:comma_idx].strip()
            val_type = inner[comma_idx + 1:].strip()
        else:
            key_type = inner.strip()
            val_type = "Unknown"
        return _is_printable(key_type, aggregate_types) and _is_printable(val_type, aggregate_types)
    return False


def builtin_return_type(func_name, arg_types, aggregate_types=None):

    params, ret = BUILTIN_SIGS[func_name]

    n_varargs = sum(1 for _, p in params if p.endswith("*"))
    n_fixed = len(params) - n_varargs
    if len(arg_types) < n_fixed or (n_varargs == 0 and len(arg_types) != len(params)):
        n = len(params)
        raise ValueError(
            f"Function '{func_name}' expects {n} argument"
            f"{'' if n == 1 else 's'}, got {len(arg_types)}"
        )

    for (arg_type, (param_name, param_type)) in zip(arg_types, params):
        if param_type == "poly" or param_type.endswith("*"):
            continue
        if arg_type != param_type:
            raise ValueError(
                f"Function '{func_name}' argument '{param_name}' "
                f"expects type {param_type}, got {arg_type}"
            )

    if func_name == "print":
        for arg_type in arg_types:
            if not _is_printable(arg_type, aggregate_types):
                raise ValueError(
                    f"Function 'print' cannot print a value of type {arg_type}"
                )
        return "NoneType"

    if func_name == "len":
        for arg_type in arg_types:
            if arg_type == "String":
                continue
            if not (is_list_type(arg_type) or is_dict_type(arg_type) or is_simd_type(arg_type)):
                raise ValueError(
                    f"Function 'len' expects a String, List, Dict or SIMD, got {arg_type}"
                )
        return "Int64"

    if func_name == "dict_key":
        arg_type = arg_types[0]
        if not is_dict_type(arg_type):
            raise ValueError(
                f"Function 'dict_key' expects a Dict, got {arg_type}"
            )
        return dict_kv_types(arg_type)[0]


    return ret
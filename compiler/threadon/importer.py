from pathlib import Path
import subprocess
import shlex
import sysconfig
import os
import re

from .errors import ThreadonError, error_text
from .nodes import (
    ClassDef, FunctionDef, VarDecl,
)

MODULE_EXTENSION = ".th"
MANIFEST_FILENAME = "manifest"
STDLIB_DIR = Path(__file__).resolve().parent.parent / "stdlib"


class ImporterError(ThreadonError):
    """Manifest/import problem rendered through the central diagnostics."""

    def __init__(self, message):
        super().__init__(error_text(message))


class Toolchain:

    def __init__(self, name, compiler, shared_args, object_args,
                 object_ext="o", cxx=False):
        self.name = name
        self.compiler = compiler
        self.shared_args = list(shared_args)
        self.object_args = list(object_args)
        self.object_ext = object_ext
        self.cxx = cxx

LANGUAGES = {
    "threadon": None,
    "c": Toolchain("c", "gcc", ["-shared", "-fPIC"], ["-c"], object_ext="o"),
    "cpp": Toolchain("cpp", "g++", ["-shared", "-fPIC"], ["-c"], object_ext="o", cxx=True),
    "c++": Toolchain("c++", "g++", ["-shared", "-fPIC"], ["-c"], object_ext="o", cxx=True),
    "rust": Toolchain(
        "rust",
        "rustc",
        ["--crate-type", "cdylib"],
        ["--crate-type", "staticlib"],
        object_ext="a",
    ),
    "python": Toolchain(
        "python",
        "g++",
        ["-shared", "-fPIC"],
        ["-c", "-fPIC"],
        object_ext="so",
        cxx=True,
    ),
}


def toolchain_for(lang):
    if lang in LANGUAGES:
        return LANGUAGES[lang]
    raise ImporterError(f"unknown language '{lang}'")


SCALAR_TYPES = {
    "Int8", "Int16", "Int32", "Int64", 
    "UInt8", "UInt16", "UInt32", "UInt64", 
    "Float16", "Float32", "Float64", 
    "Bool", "String", "NoneType",
    "PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool", "PyString",
}

C_SCALAR_TYPES = {
    "Int8": "int8_t",
    "Int16": "int16_t",
    "Int32": "int32_t",
    "Int64": "int64_t",
    "UInt8": "uint8_t",
    "UInt16": "uint16_t",
    "UInt32": "uint32_t",
    "UInt64": "uint64_t",
    "Float16": "_Float16",
    "Float32": "float",
    "Float64": "double",
    "Bool": "bool",
    "String": "char*",
    "NoneType": "void",
    "PyClass": "char*",
    "PyFunction": "char*",
    "PyDict": "char*",
    "PyInt": "char*",
    "PyList": "char*",
    "PyFloat": "char*",
    "PyBool": "char*",
    "PyString": "char*",
}


class ThType:


    def __init__(self, kind, params=None):
        self.kind = kind
        self.params = params or []

    def __repr__(self):
        if not self.params:
            return self.kind
        return f"{self.kind}[{', '.join(repr(p) for p in self.params)}]"

    @property
    def is_list(self):
        return self.kind == "List"

    @property
    def is_dict(self):
        return self.kind == "Dict"

    @property
    def is_scalar(self):
        return self.kind in SCALAR_TYPES

    def manifest_token(self):

        if not self.params:
            return self.kind
        return f"{self.kind}[{','.join(p.manifest_token() for p in self.params)}]"

    def elem(self):

        if self.kind != "List":
            raise ImporterError(f"'{self!r}' is not a List type")
        return self.params[0]

    def key_type(self):
        if self.kind != "Dict":
            raise ImporterError(f"'{self!r}' is not a Dict type")
        return self.params[0]

    def value_type(self):
        if self.kind != "Dict":
            raise ImporterError(f"'{self!r}' is not a Dict type")
        return self.params[1]


_COMPOUND_RE = re.compile(r"^(List|Dict)\[(.+)\]$")


def _split_top_level_commas(s, path):

    parts, depth, cur = [], 0, []
    for ch in s:
        if ch == "[":
            depth += 1
            cur.append(ch)
        elif ch == "]":
            depth -= 1
            if depth < 0:
                raise ImporterError(f"Manifest '{path}': unbalanced brackets in type")
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if depth != 0:
        raise ImporterError(f"Manifest '{path}': unbalanced brackets in type")
    parts.append("".join(cur))
    return [p.strip() for p in parts]


def parse_type(token, path="<manifest>"):

    token = token.strip()
    m = _COMPOUND_RE.match(token)
    if not m:
        if token not in SCALAR_TYPES:
            raise ImporterError(
                f"Manifest '{path}': unknown type '{token}' "
                f"(known scalars: {', '.join(sorted(SCALAR_TYPES))}, "
                "or List[T] / Dict[K,V])"
            )
        return ThType(token)

    kind, inner = m.group(1), m.group(2)
    inner = inner.strip()
    if not inner:
        raise ImporterError(f"Manifest '{path}': '{kind}[...]' needs type parameter(s)")

    if kind == "List":
        return ThType("List", [parse_type(inner, path)])

    parts = _split_top_level_commas(inner, path)
    if len(parts) != 2:
        raise ImporterError(
            f"Manifest '{path}': 'Dict[...]' takes exactly two type parameters "
            "(key,value), e.g. Dict[String,Float64]"
        )
    key_t = parse_type(parts[0], path)
    val_t = parse_type(parts[1], path)
    if not key_t.is_scalar:
        raise ImporterError(
            f"Manifest '{path}': Dict key type must be a scalar, got '{key_t!r}'"
        )
    return ThType("Dict", [key_t, val_t])


class Manifest:

    def __init__(self, module=None, lang="threadon", source=None, flags=None,
                 links=None, exports=None, classes=None, extra_sources=None):
        self.module = module
        self.lang = lang
        self.source = source
        self.flags = flags or []
        self.links = links or []
        self.exports = exports or []
        self.classes = classes or {}
        self.extra_sources = extra_sources or []


def parse_manifest(text, path):
    man = Manifest()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        directive = parts[0]
        if directive == "module":
            if len(parts) < 2:
                raise ImporterError(f"Manifest '{path}': 'module' needs a name")
            man.module = parts[1]
        elif directive == "lang":
            if len(parts) < 2:
                raise ImporterError(f"Manifest '{path}': 'lang' needs a value")
            if parts[1] not in LANGUAGES:
                raise ImporterError(
                    f"Manifest '{path}': unknown language '{parts[1]}' "
                    f"(known: {', '.join(LANGUAGES)})"
                )
            man.lang = parts[1]
        elif directive == "type":
            raise ImporterError(
                f"Manifest '{path}': directive 'type' was replaced by 'lang' "
                "(e.g. 'lang cpp' instead of 'type native')"
            )
        elif directive == "source":
            if len(parts) < 2:
                raise ImporterError(f"Manifest '{path}': 'source' needs a file")
            man.source = parts[1]
        elif directive == "flag":
            man.flags.extend(parts[1:])
        elif directive == "link":
            man.links.extend(parts[1:])
        elif directive == "extra":
            man.extra_sources.extend(parts[1:])
        elif directive == "export":
            if len(parts) < 3:
                raise ImporterError(
                    f"Manifest '{path}': 'export' needs a name and return type"
                )
            name, ret = parts[1], parts[2]
            parse_type(ret, path)
            for arg in parts[3:]:
                parse_type(arg, path)
            man.exports.append((name, ret, parts[3:]))
        elif directive == "class":
            if len(parts) < 3:
                raise ImporterError(
                    f"Manifest '{path}': 'class' needs a name and declaration"
                )
            class_name = parts[1]
            if class_name not in man.classes:
                man.classes[class_name] = {"init_args": [], "methods": []}
            if parts[2] == "init":
                # Format: class ClassName init ArgType ... [required N]
                init_args = parts[3:]
                required_count = 0
                if "required" in init_args:
                    req_idx = init_args.index("required")
                    required_count = int(init_args[req_idx + 1])
                    init_args = init_args[:req_idx]
                for arg in init_args:
                    parse_type(arg, path)
                man.classes[class_name]["init_args"] = init_args
                man.classes[class_name]["required_count"] = required_count
            elif parts[2] == "method":
                if (
                    len(parts) < 6
                    or "->" not in parts
                    or parts.index("->") != len(parts) - 2
                ):
                    raise ImporterError(
                        f"Manifest '{path}': 'class' method needs: "
                        "method <name> [ArgType ...] -> RetType"
                    )
                method_name = parts[3]
                arrow_idx = parts.index("->")
                arg_types = parts[4:arrow_idx]
                ret_type = parts[arrow_idx + 1]
                for arg in arg_types:
                    parse_type(arg, path)
                parse_type(ret_type, path)
                man.classes[class_name]["methods"].append(
                    (method_name, arg_types, ret_type)
                )
            else:
                raise ImporterError(
                    f"Manifest '{path}': unknown class declaration '{parts[2]}' "
                    "(expected 'init' or 'method')"
                )
        else:
            raise ImporterError(
                f"Manifest '{path}': unknown directive '{directive}'"
            )
    return man


class Module:

    def __init__(self, name: str, source: str, ast=None):
        self.name = name
        self.source = source
        self.ast = ast
        self.func_sigs = {}
        self.func_var_sigs = {}
        self.struct_defs = {}
        self.class_defs = {}
        self.class_ast = {}
        self.class_method_map = {}
        self.func_exports = set()
        self.struct_exports = set()
        self.class_exports = set()
        self.var_exports = set()
        self.lang = "threadon"
        self.toolchain = None
        self.manifest_dir = None
        self.flags = []
        self.links = []
        self.exports = []
        self.native_source = None
        self.is_native = False
        self.extra_sources = []

    def __repr__(self):
        return f"Module({self.name!r})"


def _python_include_dirs():
    try:
        out = subprocess.check_output(
            ["python3-config", "--includes"], text=True
        ).strip()
        flags = shlex.split(out)
        if flags:
            return flags
    except Exception:
        pass

    include_dir = sysconfig.get_paths().get("include")
    if include_dir and (Path(include_dir) / "Python.h").exists():
        return [
            f"-I{include_dir}",
            f"-I{include_dir}/cpython",
            f"-I{include_dir}/internal",
        ]

    for cand in [
        "/usr/include/python3.13",
        "/usr/include/python3.13/cpython",
        "/usr/include/python3.13/internal",
    ]:
        if Path(cand).exists():
            return [
                "-I/usr/include/python3.13",
                "-I/usr/include/python3.13/cpython",
                "-I/usr/include/python3.13/internal",
            ]

    raise ImporterError("Cannot locate Python.h for python native module")


def _python_link_flags():
    try:
        out = subprocess.check_output(
            ["python3-config", "--embed", "--ldflags"], text=True
        ).strip()
        return shlex.split(out)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    try:
        out = subprocess.check_output(
            ["python3-config", "--ldflags"], text=True
        ).strip()
        return shlex.split(out)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []


def default_torch_root():
    try:
        import torch
        root = Path(torch.__file__).parent
        if (root / "include").is_dir() and (root / "lib").is_dir():
            return str(root)
    except Exception:
        pass
    return "/home/joep/.local/lib/python3.13/site-packages/torch"


def expand_native_flags(module):
    # Only modules that actually reference $TORCH_ROOT need torch installed.
    # Importing torch costs ~2s, so don't do it for every native module (e.g.
    # the `time` stdlib module). Note that
    # `os.environ.setdefault("TORCH_ROOT", default_torch_root())` would still
    # evaluate default_torch_root() even when TORCH_ROOT is already set.
    raw_flags = " ".join((module.flags or []) + (module.links or []))
    if "$TORCH_ROOT" in raw_flags or "${TORCH_ROOT}" in raw_flags:
        if "TORCH_ROOT" not in os.environ:
            os.environ["TORCH_ROOT"] = default_torch_root()
    flags = [os.path.expandvars(f) for f in (module.flags or [])]
    links = [os.path.expandvars(l) for l in (module.links or [])]
    return flags, links


def native_link_flags(links):
    """Turn manifest ``link`` entries into compiler link arguments.

    Flag-like tokens and path-like tokens are passed through verbatim; bare
    names become ``-lNAME``.
    """
    flags = []
    for link in links or []:
        if (
            link.startswith("-")
            or os.path.isabs(link)
            or link.startswith(("./", "../", "~"))
            or "/" in link
        ):
            flags.append(link)
        else:
            flags.append(f"-l{link}")
    return flags


def build_native(module):
    tc = module.toolchain
    env = os.environ.copy()
    module.flags, module.links = expand_native_flags(module)

    includes = _python_include_dirs() if tc.name == "python" else []
    link_extra = _python_link_flags() if tc.name == "python" else []
    libs = ["-ldl", "-lm"] + shlex.split(" ".join(link_extra))

    if tc.name == "rust":
        src = str(module.native_source)
        out = Path(module.manifest_dir) / f"{module.name}.so"
        cmd = ["rustc", "--crate-type=cdylib", src, "-o", str(out)]
        subprocess.check_call(cmd, env=env)
        return out

    # Cache: skip rebuild if .so is newer than all sources
    out = Path(module.manifest_dir) / f"{module.name}.so"
    src_paths = []
    for src in [module.native_source] + module.extra_sources:
        src_path = Path(src)
        if not src_path.is_absolute():
            src_path = module.manifest_dir / src_path
        src_paths.append(src_path)
    if out.exists():
        try:
            out_m = out.stat().st_mtime
            if all(p.exists() and p.stat().st_mtime <= out_m for p in src_paths):
                return out
        except Exception:
            pass

    objects = []
    for src_path in src_paths:
        obj = module.manifest_dir / f"{src_path.stem}.o"
        cmd = [tc.compiler] + tc.object_args + includes + module.flags + [str(src_path), "-o", str(obj)]
        subprocess.check_call(cmd, env=env)
        objects.append(str(obj))
    link_flags = native_link_flags(module.links)

    cmd = [tc.compiler] + tc.shared_args + objects + libs + link_flags + ["-o", str(out)]

    subprocess.check_call(cmd, env=env)

    return out


class Importer:

    def __init__(self, search_paths=None):
        self.sources = {}
        self.search_paths = [Path(p) for p in (search_paths or [])]
        if STDLIB_DIR.is_dir():
            self.search_paths.append(STDLIB_DIR)
        # Add build stdlib directory for native modules (python_native, etc.)
        build_stdlib = Path(__file__).resolve().parents[2] / "build" / "lib" / "stdlib"
        if build_stdlib.is_dir() and build_stdlib not in self.search_paths:
            self.search_paths.append(build_stdlib)
        self.cache = {}
        self._loading = []

    def add_search_path(self, path):
        self.search_paths.insert(0, Path(path))

    def register_source(self, name, source):
        self.sources[name] = source

    def ensure_python_native(self):
        """Load python_native module if available and not already loaded."""
        if "python_native" in self.cache:
            return self.cache["python_native"]
        try:
            return self.load("python_native")
        except ImporterError:
            # python_native not available, that's OK
            return None

    def _find_manifest_path(self, name):
        if name in self.sources:
            return None
        rel = Path(*name.split("."))
        for base in self.search_paths:
            path = base / rel / MANIFEST_FILENAME
            if path.is_file():
                return path
        return None

    def _load_manifest(self, name):
        path = self._find_manifest_path(name)
        if path is None:
            return None
        man = parse_manifest(path.read_text(), path)
        if man.module != name:
            raise ImporterError(
                f"Manifest '{path}' declares module '{man.module}', "
                f"but it was imported as '{name}'"
            )
        return man

    def _find_source_path(self, name):
        """Path of the Threadon source that ``find_source`` would read."""
        rel = Path(*name.split("."))
        plain = rel.with_suffix(MODULE_EXTENSION)

        # Search one directory at a time. A plain module in an earlier search
        # path must win over a bundled manifest in a later one; scanning all
        # manifests first would let stdlib shadow a local math.th, for example.
        for base in self.search_paths:
            manifest_path = base / rel / MANIFEST_FILENAME
            if manifest_path.is_file():
                man = parse_manifest(manifest_path.read_text(), manifest_path)
                if man.lang != "threadon":
                    return None
                source_name = man.source or f"{name.split('.')[-1]}.th"
                source_path = manifest_path.parent / source_name
                return source_path if source_path.is_file() else None

            path = base / plain
            if path.is_file():
                return path

        return None

    def find_source(self, name):
        if name in self.sources:
            return self.sources[name]

        source_path = self._find_source_path(name)
        return source_path.read_text() if source_path is not None else None

    def _generate_python_wrapper(self, name, man, manifest_path):
        pyfile = manifest_path.parent / man.source
        wrapper = manifest_path.parent / f"{man.module}_pywrap.cpp"

        exports = []
        for export_name, ret, args in man.exports:
            exports.append((export_name, ret, args))

        classes = {}
        for class_name, class_info in man.classes.items():
            classes[class_name] = class_info

        code = self._emit_python_wrapper(name, pyfile, exports, classes)
        wrapper.write_text(code)
        return wrapper


    def _c_type_for(self, t: ThType):
        if t.is_scalar:
            return C_SCALAR_TYPES[t.kind]
        if t.is_list:
            return self._list_struct_name(t)
        if t.is_dict:
            return self._dict_struct_name(t)
        raise ImporterError(f"no native C type for '{t!r}'")

    def _list_struct_name(self, t: ThType):
        elem = t.elem()
        return f"ThList_{self._type_name_part(elem)}"

    def _dict_struct_name(self, t: ThType):
        k = self._type_name_part(t.key_type())
        v = self._type_name_part(t.value_type())
        return f"ThDict_{k}_{v}"

    def _type_name_part(self, t: ThType):
        if t.is_list:
            return self._list_struct_name(t)
        if t.is_dict:
            return self._dict_struct_name(t)
        return t.kind

    def _collect_compound_types(self, types, out):

        for t in types:
            if t.is_list:
                self._collect_compound_types([t.elem()], out)
                key = t.manifest_token()
                if key not in out:
                    out[key] = t
            elif t.is_dict:
                self._collect_compound_types([t.key_type(), t.value_type()], out)
                key = t.manifest_token()
                if key not in out:
                    out[key] = t

    def _emit_list_struct_defs(self, all_types):
        compound_types = {}
        self._collect_compound_types(all_types, compound_types)

        lines = []
        for t in compound_types.values():
            if t.is_list:
                sname = self._list_struct_name(t)
                elem_c = self._c_type_for(t.elem())
                lines.append(f"struct {sname} {{ long long len; {elem_c}* data; }};")
            elif t.is_dict:
                sname = self._dict_struct_name(t)
                key_c = self._c_type_for(t.key_type())
                val_c = self._c_type_for(t.value_type())
                lines.append(
                    f"struct {sname} {{ long long len; {key_c}* keys; {val_c}* values; }};"
                )
        return lines, compound_types

    def _emit_py_to_native_scalar(self, out, dst, src_pyobj, t: ThType, fresh):
        if t.kind == "Float64":
            out.append(f"    {dst} = PyFloat_AsDouble({src_pyobj});")
        elif t.kind == "Int64":
            out.append(f"    {dst} = PyLong_AsLongLong({src_pyobj});")
        elif t.kind == "Bool":
            out.append(f"    {dst} = PyObject_IsTrue({src_pyobj}) ? true : false;")
        elif t.kind == "String":
            v = fresh("s")
            out.append(f"    const char* {v} = PyUnicode_AsUTF8({src_pyobj});")
            out.append(f"    {dst} = {v} ? strdup({v}) : nullptr;")
        elif t.kind in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
            # Store PyObject* as a printable hex handle so it can round-trip and be printed safely.
            buf = fresh("buf")
            out.append(f"    Py_INCREF({src_pyobj});")
            out.append(f"    char {buf}[64]; snprintf({buf}, sizeof({buf}), \"pyobj:%p\", (void*){src_pyobj});")
            out.append(f"    {dst} = strdup({buf});")
        else:
            raise ImporterError(f"cannot marshal scalar type '{t!r}' from Python")

    def _emit_py_to_native_list(self, out, dst_var, src_pyobj, t: ThType, fresh):

        elem_t = t.elem()
        elem_c = self._c_type_for(elem_t)
        n = fresh("n")
        i = fresh("i")
        item = fresh("item")

        out.append(f"    Py_ssize_t {n} = PySequence_Size({src_pyobj});")
        out.append(f"    {dst_var}.len = (long long){n};")
        out.append(f"    {dst_var}.data = ({elem_c}*)malloc(sizeof({elem_c}) * (size_t){n});")
        out.append(f"    for (Py_ssize_t {i} = 0; {i} < {n}; {i}++) {{")
        out.append(f"        PyObject* {item} = PySequence_GetItem({src_pyobj}, {i});")
        if elem_t.is_list:
            self._emit_py_to_native_list(
                out, f"{dst_var}.data[{i}]", item, elem_t, fresh
            )
        elif elem_t.is_dict:
            self._emit_py_to_native_dict(
                out, f"{dst_var}.data[{i}]", item, elem_t, fresh
            )
        else:
            self._emit_py_to_native_scalar(
                out, f"{dst_var}.data[{i}]", item, elem_t, fresh
            )
        out.append(f"        Py_DECREF({item});")
        out.append("    }")

    def _emit_py_to_native_dict(self, out, dst_var, src_pyobj, t: ThType, fresh):

        key_t = t.key_type()
        val_t = t.value_type()
        key_c = self._c_type_for(key_t)
        val_c = self._c_type_for(val_t)

        n = fresh("n")
        items = fresh("items")
        i = fresh("i")
        pair = fresh("pair")
        k = fresh("k")
        v = fresh("v")

        out.append(f"    Py_ssize_t {n} = PyDict_Size({src_pyobj});")
        out.append(f"    {dst_var}.len = (long long){n};")
        out.append(f"    {dst_var}.keys = ({key_c}*)malloc(sizeof({key_c}) * (size_t){n});")
        out.append(f"    {dst_var}.values = ({val_c}*)malloc(sizeof({val_c}) * (size_t){n});")
        out.append(f"    PyObject* {items} = PyDict_Items({src_pyobj});")
        out.append(f"    for (Py_ssize_t {i} = 0; {i} < {n}; {i}++) {{")
        out.append(f"        PyObject* {pair} = PyList_GetItem({items}, {i});")
        out.append(f"        PyObject* {k} = PyTuple_GetItem({pair}, 0);")
        out.append(f"        PyObject* {v} = PyTuple_GetItem({pair}, 1);")
        self._emit_py_to_native_scalar(out, f"{dst_var}.keys[{i}]", k, key_t, fresh)
        if val_t.is_list:
            self._emit_py_to_native_list(out, f"{dst_var}.values[{i}]", v, val_t, fresh)
        elif val_t.is_dict:
            self._emit_py_to_native_dict(out, f"{dst_var}.values[{i}]", v, val_t, fresh)
        else:
            self._emit_py_to_native_scalar(out, f"{dst_var}.values[{i}]", v, val_t, fresh)
        out.append("    }")
        out.append(f"    Py_DECREF({items});")

    def _emit_native_to_py_scalar(self, out, dst_pyobj, src, t: ThType):
        if t.kind == "Float64":
            out.append(f"    PyObject* {dst_pyobj} = PyFloat_FromDouble({src});")
        elif t.kind == "Int64":
            out.append(f"    PyObject* {dst_pyobj} = PyLong_FromLongLong({src});")
        elif t.kind == "Bool":
            out.append(f"    PyObject* {dst_pyobj} = PyBool_FromLong({src} ? 1 : 0);")
        elif t.kind == "String":
            out.append(f"    PyObject* {dst_pyobj} = PyUnicode_FromString({src} ? {src} : \"\");")
        elif t.kind in ("PyClass", "PyFunction", "PyDict", "PyInt", "PyList", "PyFloat", "PyBool"):
            out.append(f"    PyObject* {dst_pyobj} = Py_None;")
            out.append(f"    if ({src} && strncmp({src}, \"pyobj:\", 6) == 0) {{")
            out.append(f"        void* _p = nullptr;")
            out.append(f"        sscanf({src} + 6, \"%p\", &_p);")
            out.append(f"        if (_p) {dst_pyobj} = (PyObject*)_p;")
            out.append(f"    }} else if ({src}) {{")
            out.append(f"        {dst_pyobj} = PyUnicode_FromString({src});")
            out.append(f"    }}")
            out.append(f"    Py_INCREF({dst_pyobj});")
        else:
            raise ImporterError(f"cannot marshal scalar type '{t!r}' to Python")

    def _emit_native_to_py_list(self, out, dst_pyobj, src_var, t: ThType, fresh):
        elem_t = t.elem()
        lst = fresh("lst")
        i = fresh("i")
        out.append(f"    PyObject* {lst} = PyList_New({src_var}.len);")
        out.append(f"    for (long long {i} = 0; {i} < {src_var}.len; {i}++) {{")
        if elem_t.is_list:
            sub = fresh("sub")
            self._emit_native_to_py_list(out, sub, f"{src_var}.data[{i}]", elem_t, fresh)
            out.append(f"        PyList_SetItem({lst}, {i}, {sub});")
        elif elem_t.is_dict:
            sub = fresh("sub")
            self._emit_native_to_py_dict(out, sub, f"{src_var}.data[{i}]", elem_t, fresh)
            out.append(f"        PyList_SetItem({lst}, {i}, {sub});")
        else:
            item = fresh("it")
            self._emit_native_to_py_scalar(out, item, f"{src_var}.data[{i}]", elem_t)
            out.append(f"        PyList_SetItem({lst}, {i}, {item});")
        out.append("    }")
        out.append(f"    PyObject* {dst_pyobj} = {lst};")

    def _emit_native_to_py_dict(self, out, dst_pyobj, src_var, t: ThType, fresh):

        key_t = t.key_type()
        val_t = t.value_type()
        d = fresh("d")
        i = fresh("i")
        out.append(f"    PyObject* {d} = PyDict_New();")
        out.append(f"    for (long long {i} = 0; {i} < {src_var}.len; {i}++) {{")
        kobj = fresh("kobj")
        self._emit_native_to_py_scalar(out, kobj, f"{src_var}.keys[{i}]", key_t)
        if val_t.is_list:
            vobj = fresh("vobj")
            self._emit_native_to_py_list(out, vobj, f"{src_var}.values[{i}]", val_t, fresh)
        elif val_t.is_dict:
            vobj = fresh("vobj")
            self._emit_native_to_py_dict(out, vobj, f"{src_var}.values[{i}]", val_t, fresh)
        else:
            vobj = fresh("vobj")
            self._emit_native_to_py_scalar(out, vobj, f"{src_var}.values[{i}]", val_t)
        out.append(f"        PyDict_SetItem({d}, {kobj}, {vobj});")
        out.append(f"        Py_DECREF({kobj});")
        out.append(f"        Py_DECREF({vobj});")
        out.append("    }")
        out.append(f"    PyObject* {dst_pyobj} = {d};")

    def _emit_python_wrapper(self, module_name, pyfile, exports, classes=None):
        classes = classes or {}
        parsed_exports = []
        all_types = []
        for func, ret_tok, arg_toks in exports:
            ret_t = parse_type(ret_tok)
            arg_ts = [parse_type(a) for a in arg_toks]
            parsed_exports.append((func, ret_t, arg_ts))
            all_types.append(ret_t)
            all_types.extend(arg_ts)

        emitted_names = {func for func, _, _ in parsed_exports}
        for class_name, class_info in classes.items():
            init_name = f"{class_name}___init__"
            if init_name not in emitted_names:
                emitted_names.add(init_name)
                parsed_exports.append(
                    (init_name, class_name, list(class_info["init_args"]))
                )
            for method_name, arg_types, ret_type in class_info["methods"]:
                thunk_name = f"{class_name}___{method_name}"
                if thunk_name not in emitted_names:
                    emitted_names.add(thunk_name)
                    parsed_exports.append(
                        (thunk_name, ret_type, list(arg_types))
                    )

        lines = []
        lines.append('#include <Python.h>')
        lines.append('#include <cstdlib>')
        lines.append('#include <cstring>')
        lines.append('#include <cstdio>')
        lines.append('extern "C" {')
        lines.append('static bool _py_init = false;')

        pydir = str(pyfile.parent.resolve()).replace('\\', '\\\\').replace('"', '\\"')
        # For python.<pkg> modules, import the real package name.
        pymod = module_name
        is_auto_python_pkg = pymod.startswith("python.")
        if is_auto_python_pkg:
            pymod = pymod[len("python."):]
        # Also add site-packages dirs from venv if present
        venv_sp = os.environ.get("THREADON_VENV_SITEPACKAGES", "").replace('\\', '\\\\').replace('"', '\\"')
        cwd = os.getcwd().replace('\\', '\\\\').replace('"', '\\"')

        lines.append('static void ensure_init() {')
        lines.append('    if (!_py_init) {')
        lines.append('        Py_Initialize();')
        lines.append(f'        PyRun_SimpleString("import sys, os; cwd=os.getcwd(); (cwd not in sys.path) and sys.path.insert(0, cwd)");')
        if venv_sp:
            lines.append(f'        PyRun_SimpleString("import sys; sys.path.insert(0, \\"{venv_sp}\\")");')
        # For local python source modules (not auto-imported python.<pkg> packages),
        # add the source directory so `import <module>` finds the .py file.
        # Auto-imported python packages must NOT add the cache dir first, because
        # the cache may contain a dummy shim that shadows the real package.
        if not is_auto_python_pkg:
            lines.append(f'        PyRun_SimpleString("import sys; sys.path.insert(0, \\"{pydir}\\")");')
        else:
            # Keep cache dir available only as a fallback (end of path) if needed.
            lines.append(f'        PyRun_SimpleString("import sys; p=\\"{pydir}\\"; (p in sys.path) or sys.path.append(p)");')
        lines.append('        _py_init = true;')
        lines.append('    }')
        lines.append('}')
        lines.append('static void __threadon_py_flush_stdio(void) {')
        lines.append('    PyObject *ptype=NULL,*pvalue=NULL,*ptb=NULL;')
        lines.append('    int had = PyErr_Occurred() ? 1 : 0;')
        lines.append('    if (had) PyErr_Fetch(&ptype,&pvalue,&ptb);')
        lines.append('    PyObject *so = PySys_GetObject((char*)"stdout");')
        lines.append('    if (so) { PyObject *fr = PyObject_CallMethod(so, (char*)"flush", NULL); Py_XDECREF(fr); if (PyErr_Occurred()) PyErr_Clear(); }')
        lines.append('    PyObject *se = PySys_GetObject((char*)"stderr");')
        lines.append('    if (se) { PyObject *fr = PyObject_CallMethod(se, (char*)"flush", NULL); Py_XDECREF(fr); if (PyErr_Occurred()) PyErr_Clear(); }')
        lines.append('    if (had) PyErr_Restore(ptype,pvalue,ptb);')
        lines.append('}')
        lines.append('static void __threadon_py_report_error(void) {')
        lines.append('    if (!PyErr_Occurred()) { __threadon_py_flush_stdio(); return; }')
        lines.append('    __threadon_py_flush_stdio();')
        lines.append('    PyErr_Print();')
        lines.append('}')
        lines.append('} // extern C (init helpers stay C-linkage-free of struct ABI concerns)')
        lines.append('')

        struct_lines, _ = self._emit_list_struct_defs(all_types)
        lines.extend(struct_lines)
        lines.append('')

        for class_name, class_info in classes.items():
            lines.append(f'struct {class_name} {{')
            lines.append(f'    char* __handle;')
            lines.append(f'}};')
        lines.append('')

        lines.append('extern "C" {')

        modname = pymod
        seq = [0]

        def fresh(base):
            seq[0] += 1
            return f"_{base}{seq[0]}"

        for func, ret_t, arg_ts in parsed_exports:
            is_class_method = False
            for class_name, class_info in classes.items():
                if func == f"{class_name}___init__":
                    lines.append(self._emit_class_init_thunk(class_name, class_info, modname, fresh))
                    is_class_method = True
                    break
                for method_name, _, _ in class_info["methods"]:
                    if func == f"{class_name}___{method_name}":
                        lines.append(self._emit_class_method_thunk(class_name, method_name, class_info, modname, fresh))
                        is_class_method = True
                        break
                if is_class_method:
                    break
            if not is_class_method:
                lines.append(self._emit_export_thunk(func, ret_t, arg_ts, modname, fresh))

        lines.append("} // extern C")
        return '\n'.join(lines)

    def _emit_export_thunk(self, func, ret_t: ThType, arg_ts, modname, fresh):
        c_ret = self._c_type_for(ret_t)
        dict_ret = ret_t.is_dict
        param_parts = []
        for i, t in enumerate(arg_ts):
            if t.is_dict:
                param_parts.append(f"{self._c_type_for(t)}* a{i}")
            else:
                param_parts.append(f"{self._c_type_for(t)} a{i}")
        if dict_ret:
            param_parts.append(f"{c_ret}* _sret_out")
        params = ", ".join(param_parts)
        nargs = len(arg_ts)

        out = []
        out.append(f"{'void' if dict_ret else c_ret} {func}({params}) {{")
        out.append("    ensure_init();")

        if nargs == 0:
            out.append("    PyObject* args = nullptr;")
        else:
            out.append(f"    PyObject* args = PyTuple_New({nargs});")
            for i, t in enumerate(arg_ts):
                pyv = fresh("pyv")
                src_var = f"(*a{i})" if t.is_dict else f"a{i}"
                if t.is_list:
                    self._emit_native_to_py_list(out, pyv, f"a{i}", t, fresh)
                elif t.is_dict:
                    self._emit_native_to_py_dict(out, pyv, src_var, t, fresh)
                else:
                    self._emit_native_to_py_scalar(out, pyv, f"a{i}", t)
                out.append(f"    PyTuple_SetItem(args, {i}, {pyv});")

        out.append(f'    PyObject* mod = PyImport_ImportModule("{modname}");')
        out.append(f"    if (!mod) {{ __threadon_py_report_error(); {'*_sret_out = ' + self._zero_c_value(ret_t) + ';' if dict_ret else 'return ' + self._zero_c_value(ret_t) + ';'} }}")
        out.append(f'    PyObject* f = PyObject_GetAttrString(mod, "{func}");')
        out.append("    Py_DECREF(mod);")
        out.append(f"    if (!f || !PyCallable_Check(f)) {{ __threadon_py_report_error(); Py_XDECREF(f); {'*_sret_out = ' + self._zero_c_value(ret_t) + ';' if dict_ret else 'return ' + self._zero_c_value(ret_t) + ';'} }}")

        out.append("    PyObject* r = PyObject_CallObject(f, args);")
        out.append("    Py_DECREF(f);")
        if nargs > 0:
            out.append("    Py_DECREF(args);")
        out.append(f"    if (!r) {{ __threadon_py_report_error(); {'*_sret_out = ' + self._zero_c_value(ret_t) + ';' if dict_ret else 'return ' + self._zero_c_value(ret_t) + ';'} }}")

        if ret_t.kind == "NoneType":
            out.append("    Py_DECREF(r);")
            out.append("    return;")
        elif ret_t.is_list:
            out.append(f"    {self._c_type_for(ret_t)} out;")
            self._emit_py_to_native_list(out, "out", "r", ret_t, fresh)
            out.append("    Py_DECREF(r);")
            out.append("    return out;")
        elif ret_t.is_dict:
            out.append(f"    auto& _dout = *_sret_out;")
            self._emit_py_to_native_dict(out, "_dout", "r", ret_t, fresh)
            out.append("    Py_DECREF(r);")
            out.append("    return;")
        else:
            outv = fresh("out")
            self._emit_py_to_native_scalar(out, f"{c_ret} {outv}", "r", ret_t, fresh)
            out.append("    Py_DECREF(r);")
            out.append(f"    return {outv};")

        out.append("}")
        return "\n".join(out)

    def _emit_class_init_thunk(self, class_name, class_info, modname, fresh):
        arg_types = class_info["init_args"]
        required_count = class_info.get("required_count", len(arg_types))
        total_args = len(arg_types)

        param_parts = [f"{class_name} self"]
        for i, at in enumerate(arg_types):
            param_parts.append(f"{C_SCALAR_TYPES[at]} a{i}")
        params = ", ".join(param_parts)

        out = []
        out.append(f"{class_name} {class_name}___init__({params}) {{")
        out.append("    ensure_init();")

        # Total number of arguments the Python callable expects
        py_nargs = total_args
        out.append(f"    PyObject* args = PyTuple_New({py_nargs});")

        for i in range(total_args):
            pyv = fresh("pyv")
            if i < required_count:
                # Required argument: must be provided
                th = parse_type(arg_types[i])
                self._emit_native_to_py_scalar(out, pyv, f"a{i}", th)
            else:
                # Optional argument: pass None if not provided (null or empty string)
                out.append(f"    if (a{i} && a{i}[0] != '\\0') {{")
                th = parse_type(arg_types[i])
                self._emit_native_to_py_scalar(out, pyv, f"a{i}", th)
                out.append(f"    }} else {{")
                out.append(f"        {pyv} = Py_None; Py_INCREF(Py_None);")
                out.append(f"    }}")
            out.append(f"    PyTuple_SetItem(args, {i}, {pyv});")

        out.append(f'    PyObject* mod = PyImport_ImportModule("{modname}");')
        out.append("    if (!mod) { __threadon_py_report_error(); return {nullptr}; }")
        out.append(f'    PyObject* cls = PyObject_GetAttrString(mod, "{class_name}");')
        out.append("    Py_DECREF(mod);")
        out.append("    if (!cls || !PyCallable_Check(cls)) { __threadon_py_report_error(); Py_XDECREF(cls); return {nullptr}; }")

        out.append("    PyObject* obj = PyObject_CallObject(cls, args);")
        out.append("    Py_DECREF(cls);")
        out.append("    Py_DECREF(args);")
        out.append("    if (!obj) { __threadon_py_report_error(); return {nullptr}; }")

        out.append(f"    {class_name} result;")
        out.append("    result.__handle = (char*)obj;")
        out.append("    return result;")
        out.append("}")
        return "\n".join(out)

    def _emit_class_method_thunk(self, class_name, method_name, class_info, modname, fresh):
        method_info = None
        for mn, arg_types, ret_type in class_info["methods"]:
            if mn == method_name:
                method_info = (arg_types, ret_type)
                break

        arg_types, ret_type = method_info
        c_ret = C_SCALAR_TYPES[ret_type]

        param_parts = [f"{class_name} self"]
        for i, at in enumerate(arg_types):
            param_parts.append(f"{C_SCALAR_TYPES[at]} a{i}")
        params = ", ".join(param_parts)

        out = []
        out.append(f"{c_ret} {class_name}___{method_name}({params}) {{")
        out.append("    ensure_init();")

        nargs = len(arg_types)
        if nargs == 0:
            out.append("    PyObject* args = PyTuple_New(0);")
        else:
            out.append(f"    PyObject* args = PyTuple_New({nargs});")
            for i, arg_type in enumerate(arg_types):
                th = parse_type(arg_type)
                pyv = fresh("pyv")
                self._emit_native_to_py_scalar(out, pyv, f"a{i}", th)
                out.append(f"    PyTuple_SetItem(args, {i}, {pyv});")

        out.append(f"    PyObject* f = PyObject_GetAttrString((PyObject*)self.__handle, \"{method_name}\");")
        out.append("    if (!f || !PyCallable_Check(f)) { __threadon_py_report_error(); Py_XDECREF(f); return 0; }")

        out.append("    PyObject* r = PyObject_CallObject(f, args);")
        out.append("    Py_DECREF(f);")
        out.append("    Py_DECREF(args);")
        out.append("    if (!r) { __threadon_py_report_error(); return 0; }")

        outv = fresh("out")
        self._emit_py_to_native_scalar(out, f"{c_ret} {outv}", "r", parse_type(ret_type), fresh)
        out.append("    Py_DECREF(r);")
        out.append(f"    return {outv};")
        out.append("}")
        return "\n".join(out)

    def _zero_c_value(self, t: ThType):
        if t.is_list:
            sname = self._list_struct_name(t)
            return f"{sname}{{0, nullptr}}"
        if t.is_dict:
            sname = self._dict_struct_name(t)
            return f"{sname}{{0, nullptr, nullptr}}"
        return {
            "Float64": "0.0",
            "Int64": "0",
            "Bool": "false",
            "String": "nullptr",
            "NoneType": "",
            "PyClass": "nullptr",
            "PyFunction": "nullptr",
        }[t.kind]

    def _build_native_module(self, name, man, manifest_path):
        module = Module(name, None, None)
        module.lang = man.lang
        module.toolchain = toolchain_for(man.lang)
        module.is_native = True
        module.manifest_dir = manifest_path.parent
        module.flags = list(man.flags)
        module.links = list(man.links)
        module.exports = [(n, r, list(a)) for n, r, a in man.exports]

        manifest_dir = manifest_path.parent.resolve()
        module.manifest_dir = manifest_dir

        if man.source:
            module.native_source = manifest_dir / man.source

        importer_dir = Path(__file__).resolve().parent

        if man.lang == "python":
            if man.source.endswith(".py"):
                wrapper_cpp = self._generate_python_wrapper(name, man, manifest_path)
                module.native_source = wrapper_cpp

            # For auto-imported Python packages (dummy source __threadon_auto__.py),
            # don't include python_bridge.cpp - they should use python_native's functions
            is_auto_import = man.source == "__threadon_auto__.py"
            if not is_auto_import:
                candidates = [
                    manifest_path.parent / "python_bridge.cpp",
                    importer_dir / "python_bridge.cpp",
                ]

                bridge_cpp = None
                for c in candidates:
                    if c.exists():
                        bridge_cpp = c
                        break

                if bridge_cpp is None:
                    raise ImporterError("python_bridge.cpp missing")

                module.extra_sources = [bridge_cpp] + [manifest_dir / s for s in man.extra_sources]
            else:
                # Auto-imported packages use python_native's bridge functions
                module.extra_sources = [manifest_dir / s for s in man.extra_sources]

        else:
            module.extra_sources = [manifest_dir / s for s in man.extra_sources]

        for export_name, ret, args in man.exports:
            module.func_exports.add(export_name)
            qname = f"{name}.{export_name}"
            params = [(f"a{i}", t, None) for i, t in enumerate(args)]
            module.func_sigs[qname] = (params, ret)

        for class_name, class_info in man.classes.items():
            qname = f"{name}.{class_name}"

            handle_field = VarDecl("__handle", "String", None)
            fields = [handle_field]

            method_map = {}

            init_qname = f"{qname}___init__"
            init_params = [("self", qname, None)]
            for i, arg_type in enumerate(class_info["init_args"]):
                init_params.append((f"a{i}", arg_type, None))
            init_func = FunctionDef(
                name=init_qname,
                params=init_params,
                return_type=qname,
                body=[],
            )
            module.func_sigs[init_qname] = (init_params, qname)
            method_map["__init__"] = init_qname

            methods = [init_func]
            for method_name, arg_types, ret_type in class_info["methods"]:
                method_qname = f"{qname}___{method_name}"
                params = [("self", qname, None)]
                for i, arg_type in enumerate(arg_types):
                    params.append((f"a{i}", arg_type, None))
                func = FunctionDef(
                    name=method_qname,
                    params=params,
                    return_type=ret_type,
                    body=[],
                )
                methods.append(func)
                module.func_sigs[method_qname] = (params, ret_type)
                method_map[method_name] = method_qname

            class_def = ClassDef(
                name=qname,
                base=None,
                fields=fields,
                methods=methods,
                own_fields=fields,
            )

            module.class_defs[qname] = fields
            module.class_ast[qname] = class_def
            module.class_method_map[qname] = method_map
            module.class_exports.add(class_name)

            module.exports.append((f"{class_name}___init__", qname,
                                   [qname] + class_info["init_args"]))
            for method_name, arg_types, ret_type in class_info["methods"]:
                module.exports.append((f"{class_name}___{method_name}", ret_type,
                                       [qname] + arg_types))

        out = build_native(module)
        module.native_binary = out
        return module

    def load(self, name):
        if name in self.cache:
            return self.cache[name]

        if name in self._loading:
            chain = " -> ".join(self._loading + [name])
            raise ImporterError(f"Circular import detected: {chain}")

        # Resolve source first so a plain module in an early search path wins
        # over a native manifest in a later one. Native modules have no
        # Threadon source, so find_source() returns None for them.
        source = self.find_source(name)
        source_path = self._find_source_path(name)
        manifest_path = self._find_manifest_path(name)
        man = self._load_manifest(name) if manifest_path is not None else None

        # Auto-generate manifest for python.<package> imports when no manifest exists.
        if man is None and source is None and name.startswith("python."):
            man, manifest_path = self._auto_python_manifest(name)

        if source is None and man is not None and man.lang != "threadon":
            module = self._build_native_module(name, man, manifest_path)
            self.cache[name] = module
            return module

        if source is None:
            raise ImporterError(
                f"Module '{name}' not found"
                f" (searched: {', '.join(str(p) for p in self.search_paths)})"
            )

        self._loading.append(name)

        from .parser import Parser

        try:
            parser = Parser(importer=self, module_name=name)
            ast = parser.parse(source)
        finally:
            self._loading.pop()

        module = Module(name, source, ast)
        module.func_sigs = parser.func_sigs
        module.func_var_sigs = parser.func_var_sigs
        module.struct_defs = parser.struct_defs
        module.class_defs = parser.class_defs
        module.class_ast = parser.class_ast
        module.class_method_map = parser.class_method_map
        module.func_exports = set(parser.qfunc.keys())
        module.struct_exports = set(parser.qstruct.keys())
        module.class_exports = set(parser.qclass.keys())
        module.var_exports = {
            node.name for node in ast if type(node).__name__ == "VarDecl"
        }
        module.comptime_values = parser.comptime_values

        if (
            man is not None
            and source_path is not None
            and manifest_path is not None
            and source_path.parent == manifest_path.parent
        ):
            module.manifest_dir = manifest_path.parent
            module.lang = man.lang
            module.flags = list(man.flags)
            module.links = list(man.links)

        self.cache[name] = module
        return module

    def _find_venv_sitepackages(self):
        candidates = []
        # explicit env
        v = os.environ.get("VIRTUAL_ENV")
        if v:
            candidates.append(Path(v))
        # common local venvs
        for base in [Path.cwd(), *self.search_paths]:
            for name in (".venv", "venv"):
                candidates.append(Path(base) / name)
        for venv in candidates:
            if not venv.is_dir():
                continue
            # unix layout
            for p in sorted(venv.glob("lib/python*/site-packages")):
                if p.is_dir():
                    return p
            # windows layout
            p = venv / "Lib" / "site-packages"
            if p.is_dir():
                return p
        return None

    def _auto_python_manifest(self, name):
        pkg = name[len("python."):]
        # fast in-process cache
        cache = getattr(self, '_auto_py_manifest_cache', None)
        if cache is None:
            cache = {}
            self._auto_py_manifest_cache = cache
        if name in cache:
            return cache[name]

        # disk cache: reuse generated manifest if present
        cache_dir = Path(os.environ.get("THREADON_PY_MANIFEST_CACHE", "/tmp/opencode/threadon-pycache")) / name.replace('.', '/')
        manifest_path = cache_dir / "manifest"
        if manifest_path.exists():
            try:
                manifest_text = manifest_path.read_text()
                man = parse_manifest(manifest_text, manifest_path)
                cache[name] = (man, manifest_path)
                return cache[name]
            except Exception:
                pass
        # map python.requests.session -> requests.session (submodule) but keep top-level package
        top_pkg = pkg.split(".")[0]
        site = self._find_venv_sitepackages()
        py_exec = "python3"
        if site:
            # try venv python
            venv_root = site.parent.parent.parent
            cand = venv_root / "bin" / "python"
            if cand.exists():
                py_exec = str(cand)
            os.environ.setdefault("THREADON_VENV_SITEPACKAGES", str(site))

        script = r"""
import sys, os, inspect, json, importlib
pkg = sys.argv[1]
try:
    mod = importlib.import_module(pkg)
except Exception as e:
    print(json.dumps({"error": str(e)}))
    sys.exit(1)
exports = []
classes = []
seen = set()
for n in dir(mod):
    if n.startswith('_'):
        continue
    try:
        obj = getattr(mod, n)
    except Exception:
        continue
    if inspect.isfunction(obj) or inspect.isbuiltin(obj) or inspect.ismethod(obj):
        try:
            sig = inspect.signature(obj)
        except Exception:
            sig = None
        params = []
        required_count = 0
        if sig:
            for pn, p in sig.parameters.items():
                if pn in ('self','cls'): continue
                if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                    continue
                # Use PyClass for all Python object arguments
                params.append('PyClass')
                if p.default is inspect.Parameter.empty:
                    required_count += 1
        # If there are required params, include them + up to 4 optional.
        # If no required params (like DataFrame), only include 1 optional param (the first one, usually 'data').
        if required_count > 0:
            params = params[:required_count + 4]
        else:
            params = params[:1]  # Only first optional param (usually 'data')
        exports.append({"name": n, "ret": "PyClass", "args": params, "required_count": required_count})
    elif inspect.isclass(obj):
        # expose class as a constructor function returning PyClass
        params = []
        required_count = 0
        try:
            sig = inspect.signature(obj)
            for pn, p in sig.parameters.items():
                if pn in ('self','cls'): continue
                if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                    continue
                # Use PyClass for all Python object arguments
                params.append('PyClass')
                if p.default is inspect.Parameter.empty:
                    required_count += 1
        except Exception:
            pass
        if required_count > 0:
            params = params[:required_count + 4]
        else:
            params = params[:1]
        exports.append({"name": n, "ret": "PyClass", "args": params, "required_count": required_count})
print(json.dumps({"exports": exports}))
"""
        env = os.environ.copy()
        if site:
            # ensure site-packages is visible
            pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = str(site) + (":" + pp if pp else "")
        try:
            out = subprocess.check_output([py_exec, "-c", script, top_pkg], text=True, env=env, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError as e:
            raise ImporterError(
                f"Cannot auto-import python package '{top_pkg}': {e.output.strip()}\n"
                f"Install it in a venv (e.g. .venv) or set VIRTUAL_ENV."
            )
        # take last line that looks like json
        data = None
        for line in out.splitlines()[::-1]:
            line=line.strip()
            if line.startswith('{'):
                try:
                    data = __import__('json').loads(line)
                    break
                except Exception:
                    continue
        if not data or 'error' in (data or {}):
            err = (data or {}).get('error', out.strip())
            raise ImporterError(f"Cannot auto-import python package '{top_pkg}': {err}")
        exports = data.get('exports', [])

        # Build manifest text
        # Use a non-colliding dummy source name; the real package is imported by
        # module name at runtime. Naming this <top_pkg>.py would shadow the real
        # package when the cache dir is on sys.path.
        dummy_source = "__threadon_auto__.py"
        lines = [f"module {name}", "lang python", f"source {dummy_source}", ""]
        cpp_keywords = {'delete','default','new','class','template','operator','switch','case','return','if','else','for','while','do','break','continue','goto','try','catch','throw','namespace','using','static','const','volatile','inline','virtual','explicit','friend','public','private','protected','true','false','nullptr','this','sizeof','typedef','typename','union','struct','enum','auto','register','extern','mutable','const_cast','dynamic_cast','reinterpret_cast','static_cast','asm','export','signed','unsigned','void','int','long','short','char','float','double','bool'}
        for ex in exports:
            en = ex['name']
            # sanitize to valid identifier
            if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', en):
                continue
            if en in cpp_keywords:
                continue
            args = ex.get('args', [])
            ret = ex.get('ret', 'PyClass')
            parts = ["export", en, ret] + args
            lines.append(" ".join(parts))
        manifest_text = "\n".join(lines) + "\n"

        # Write to cache dir
        cache_dir = Path(os.environ.get("THREADON_PY_MANIFEST_CACHE", "/tmp/opencode/threadon-pycache")) / name.replace('.', '/')
        cache_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = cache_dir / "manifest"
        manifest_path.write_text(manifest_text)
        # create dummy source file so wrapper build has a source path; wrapper imports the real package by name.
        src = cache_dir / dummy_source
        if not src.exists():
            src.write_text(f"# auto-import shim for {top_pkg}\n")
        man = parse_manifest(manifest_text, manifest_path)
        cache = getattr(self, '_auto_py_manifest_cache', None)
        if cache is not None:
            cache[name] = (man, manifest_path)
        return man, manifest_path

    def load_main(self, source, module_name=""):
        from .parser import Parser

        self._main_parser = Parser(importer=self, module_name=module_name)
        return self._main_parser.parse(source)

    def modules(self):
        return list(self.cache.values())
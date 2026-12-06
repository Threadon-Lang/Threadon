#!/usr/bin/env python3
"""Manifest generation tool for Python packages."""

import sys
import os
import inspect
import subprocess
import tempfile


CPP_KEYWORDS = {
    'bool', 'double', 'long', 'short', 'void', 'int', 'float', 'char', 'class',
    'struct', 'union', 'enum', 'template', 'typename', 'namespace', 'operator',
    'new', 'delete', 'this', 'nullptr', 'true', 'false', 'const', 'volatile',
    'static', 'inline', 'virtual', 'explicit', 'friend', 'public', 'protected',
    'private', 'mutable', 'thread_local', 'alignas', 'alignof', 'decltype',
    'noexcept', 'static_assert', 'override', 'final', 'export', 'import',
    'module', 'requires', 'concept', 'constexpr', 'consteval', 'constinit',
    'co_await', 'co_yield', 'co_return', 'uint', 'ulong', 'ushort',
    'uint8_t', 'uint16_t', 'uint32_t', 'uint64_t', 'int8_t', 'int16_t',
    'int32_t', 'int64_t', 'size_t', 'ptrdiff_t', 'wchar_t', 'char16_t',
    'char32_t', 'bool_t'
}


def sanitize_class_name(name):
    """Sanitize class name to avoid C++ keywords."""
    return name + '_' if name in CPP_KEYWORDS else name


def simplify_type(type_str):
    """Simplify complex type annotations to simple Threadon types."""
    if not isinstance(type_str, str):
        return str(type_str)
    
    # If it contains complex type syntax, simplify
    if any(c in type_str for c in ' |[]<>') or ' ' in type_str:
        return 'PyClass' if 'class' in type_str.lower() or 'type' in type_str.lower() else 'Any'
    
    return type_str


def generate_manifest_script(package_name, venv_path):
    """Generate a script that introspects a Python package and outputs a Threadon manifest."""
    script_lines = [
        "import sys",
        "import os",
        "import inspect",
        f'sys.path.insert(0, "{package_name}/lib/python3.13/site-packages")',
        f"import {package_name}",
        f'pkg = sys.modules["{package_name}"]',
        "pkg_path = os.path.dirname(pkg.__file__)",
        "",
        f'print("module python.{package_name}")',
        'print("lang python")',
        'print("source __init__.py")',
        "",
        "# Get all public attributes",
        "class_names = set()",
        "for name in dir(pkg):",
        "    if name.startswith('_'):",
        "        continue",
        "    obj = getattr(pkg, name)",
        "    if inspect.isclass(obj):",
        "        class_names.add(name)",
        "",
        "for name in dir(pkg):",
        "    if name.startswith('_'):",
        "        continue",
        "    obj = getattr(pkg, name)",
        "    if inspect.isclass(obj):",
        "        # Sanitize class name (C++ keywords)",
        "        cpp_keywords = {'bool', 'double', 'long', 'short', 'void', 'int', 'float', 'char', 'class', 'struct', 'union', 'enum', 'template', 'typename', 'namespace', 'operator', 'new', 'delete', 'this', 'nullptr', 'true', 'false', 'const', 'volatile', 'static', 'inline', 'virtual', 'explicit', 'friend', 'public', 'protected', 'private', 'mutable', 'thread_local', 'alignas', 'alignof', 'decltype', 'noexcept', 'static_assert', 'override', 'final', 'export', 'import', 'module', 'requires', 'concept', 'constexpr', 'consteval', 'constinit', 'co_await', 'co_yield', 'co_return', 'uint', 'ulong', 'ushort', 'uint8_t', 'uint16_t', 'uint32_t', 'uint64_t', 'int8_t', 'int16_t', 'int32_t', 'int64_t', 'size_t', 'ptrdiff_t', 'wchar_t', 'char16_t', 'char32_t', 'bool_t'}",
        "        safe_class_name = name + '_' if name in cpp_keywords else name",
        "        # Get __init__ signature",
        "        init_sig = None",
        "        try:",
        "            init_sig = inspect.signature(obj.__init__)",
        "        except:",
        "            pass",
        "        if init_sig:",
        "            params = []",
        "            for pname, param in init_sig.parameters.items():",
        "                if pname == 'self':",
        "                    continue",
        "                annotation = param.annotation",
        "                if annotation != inspect.Parameter.empty:",
        "                    ann_str = str(annotation)",
        "                    # Simplify complex argument types",
        "                    if any(c in ann_str for c in ' |[]<>') or ' ' in ann_str:",
        "                        params.append('Any')",
        "                    else:",
        "                        params.append(ann_str)",
        "                else:",
        "                    params.append('Any')",
        "            print('class ' + safe_class_name + ' init ' + ' '.join(params) + ' -> PyClass')",
        "        else:",
        "            print('class ' + safe_class_name + ' init -> PyClass')",
        "        for mname, method in inspect.getmembers(obj, predicate=inspect.isfunction):",
        "            if mname.startswith('_'):",
        "                continue",
        "            try:",
        "                sig = inspect.signature(method)",
        "                params = []",
        "                for pname, param in sig.parameters.items():",
        "                    if pname == 'self':",
        "                        continue",
        "                    annotation = param.annotation",
        "                    if annotation != inspect.Parameter.empty:",
        "                        ann_str = str(annotation)",
        "                        # Simplify complex argument types",
        "                        if any(c in ann_str for c in ' |[]<>') or ' ' in ann_str:",
        "                            params.append('Any')",
        "                        else:",
        "                            params.append(ann_str)",
        "                    else:",
        "                        params.append('Any')",
        "                ret = sig.return_annotation",
        "                if ret != inspect.Signature.empty:",
        "                    params.append('->')",
        "                    # Map known class return types to PyClass",
        "                    ret_str = str(ret)",
        "                    if ret_str in class_names:",
        "                        params.append('PyClass')",
        "                    else:",
        "                        # Simplify complex return types",
        "                        if any(c in ret_str for c in ' |[]<>') or ' ' in ret_str:",
        "                            params.append('PyClass')",
        "                        else:",
        "                            params.append(ret_str)",
        "                print('class ' + safe_class_name + ' method ' + mname + ' ' + ' '.join(params))",
        "            except:",
        "                pass",
        "    elif inspect.isfunction(obj):",
        "        try:",
        "            sig = inspect.signature(obj)",
        "            params = []",
        "            for pname, param in sig.parameters.items():",
        "                annotation = param.annotation",
        "                if annotation != inspect.Parameter.empty:",
        "                    ann_str = str(annotation)",
        "                    # Simplify complex argument types",
        "                    if any(c in ann_str for c in ' |[]<>') or ' ' in ann_str:",
        "                        params.append('Any')",
        "                    else:",
        "                        params.append(ann_str)",
        "                else:",
        "                    params.append('Any')",
        "            ret = sig.return_annotation",
        "            if ret != inspect.Signature.empty:",
        "                params.append('->')",
        "                # Map known class return types to PyClass",
        "                ret_str = str(ret)",
        "                if ret_str in class_names:",
        "                    params.append('PyClass')",
        "                else:",
        "                    # Simplify complex return types",
        "                    if any(c in ret_str for c in ' |[]<>') or ' ' in ret_str:",
        "                        params.append('PyClass')",
        "                    else:",
        "                        params.append(ret_str)",
        "                print('export ' + name + ' ' + ' '.join(params))",
        "        except:",
        "            pass",
    ]
    return '\n'.join(script_lines)


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Generate Threadon manifest for Python package')
    parser.add_argument('package', help='Package name')
    parser.add_argument('--venv', default='.venv', help='Virtual environment path')
    parser.add_argument('-o', '--output', help='Output manifest file')
    args = parser.parse_args()
    
    if args.output:
        script = generate_manifest_script(args.package, args.venv)
        with open(args.output, 'w') as f:
            f.write(args.package)
        # Actually run the script
        import subprocess
        import tempfile
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
            f.write('\n'.join([
                "import sys",
                "import os",
                "import inspect",
                f'sys.path.insert(0, "{args.venv}/lib/python3.13/site-packages")',
                f"import {args.package}",
                f'pkg = sys.modules["{args.package}"]',
                "pkg_path = os.path.dirname(pkg.__file__)",
                "",
                f'print("module python.{args.package}")',
                'print("lang python")',
                'print("source __init__.py")',
                "",
                "# Get all public attributes",
                "class_names = set()",
                "for name in dir(pkg):",
                "    if name.startswith('_'):",
                "        continue",
                "    obj = getattr(pkg, name)",
                "    if inspect.isclass(obj):",
                "        class_names.add(name)",
                "",
                "for name in dir(pkg):",
                "    if name.startswith('_'):",
                "        continue",
                "    obj = getattr(pkg, name)",
                "    if inspect.isclass(obj):",
                "        # Sanitize class name (C++ keywords)",
                "        cpp_keywords = {'bool', 'double', 'long', 'short', 'void', 'int', 'float', 'char', 'class', 'struct', 'union', 'enum', 'template', 'typename', 'namespace', 'operator', 'new', 'delete', 'this', 'nullptr', 'true', 'false', 'const', 'volatile', 'static', 'inline', 'virtual', 'explicit', 'friend', 'public', 'protected', 'private', 'mutable', 'thread_local', 'alignas', 'alignof', 'decltype', 'noexcept', 'static_assert', 'override', 'final', 'export', 'import', 'module', 'requires', 'concept', 'constexpr', 'consteval', 'constinit', 'co_await', 'co_yield', 'co_return', 'uint', 'ulong', 'ushort', 'uint8_t', 'uint16_t', 'uint32_t', 'uint64_t', 'int8_t', 'int16_t', 'int32_t', 'int64_t', 'size_t', 'ptrdiff_t', 'wchar_t', 'char16_t', 'char32_t', 'bool_t'}",
                "        safe_class_name = name + '_' if name in cpp_keywords else name",
                "        # Get __init__ signature",
                "        init_sig = None",
                "        try:",
                "            init_sig = inspect.signature(obj.__init__)",
                "        except:",
                "            pass",
                "        if init_sig:",
                "            params = []",
                "            for pname, param in init_sig.parameters.items():",
                "                if pname == 'self':",
                "                    continue",
                "                annotation = param.annotation",
                "                if annotation != inspect.Parameter.empty:",
        "                    params.append('Any')",
                "                else:",
        "                    params.append('Any')",
        "            print('class ' + safe_class_name + ' init ' + ' '.join(params) + ' -> PyClass')",
        "        else:",
        "            print('class ' + safe_class_name + ' init -> PyClass')",
        "        for mname, method in inspect.getmembers(obj, predicate=inspect.isfunction):",
        "            if mname.startswith('_'):",
        "                continue",
        "            try:",
        "                sig = inspect.signature(method)",
        "                params = []",
        "                for pname, param in sig.parameters.items():",
        "                    if pname == 'self':",
        "                        continue",
        "                    annotation = param.annotation",
        "                    if annotation != inspect.Parameter.empty:",
        "                        params.append('Any')",
        "                    else:",
        "                        params.append('Any')",
        "                ret = sig.return_annotation",
        "                if ret != inspect.Signature.empty:",
        "                    params.append('->')",
        "                    # Map known class return types to PyClass",
        "                    ret_str = str(ret)",
        "                    if ret_str in class_names:",
        "                        params.append('PyClass')",
        "                    else:",
        "                        params.append('PyClass')",
        "                print('class ' + safe_class_name + ' method ' + mname + ' ' + ' '.join(params))",
        "            except:",
        "            pass",
        "    elif inspect.isfunction(obj):",
        "        try:",
        "            sig = inspect.signature(obj)",
        "            params = []",
        "            for pname, param in sig.parameters.items():",
        "                annotation = param.annotation",
        "                if annotation != inspect.Parameter.empty:",
        "                    params.append('Any')",
        "                else:",
        "                    params.append('Any')",
        "            ret = sig.return_annotation",
        "            if ret != inspect.Signature.empty:",
        "                params.append('->')",
        "                # Map known class return types to PyClass",
        "                ret_str = str(ret)",
        "                if ret_str in class_names:",
        "                    params.append('PyClass')",
        "                else:",
        "                    params.append('PyClass')",
        "                print('export ' + name + ' ' + ' '.join(params))",
        "        except:",
        "            pass",
        )
    ]
    script = '\n'.join(script_lines)
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False) as f:
        f.write(script)
        script_path = f.name
    
    try:
        venv_python = os.path.join(os.getcwd(), '.venv', 'bin', 'python')
        if not os.path.exists(venv_python):
            venv_python = 'python3'
        result = subprocess.run([venv_python, script_path], capture_output=True, text=True)
        if result.returncode != 0:
            print(f"Error generating manifest: {result.stderr}", file=sys.stderr)
            return 1
        
        with open(args.output, 'w') as f:
            f.write(result.stdout)
        return 0
    finally:
        os.unlink(script_path)
    return 0


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Generate Threadon manifest for Python package')
    parser.add_argument('package', help='Package name')
    parser.add_argument('--venv', default='.venv', help='Virtual environment path')
    parser.add_argument('-o', '--output', help='Output manifest file')
    args = parser.parse_args()
    
    sys.exit(main())
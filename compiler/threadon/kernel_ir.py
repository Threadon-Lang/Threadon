"""Separate intermediate representation for ``kerneldef`` functions.

The CPU backend currently lowers these functions with the regular LLVM
backend.  Keeping them in their own module makes the boundary explicit so a
future GPU backend can consume kernel IR directly.
"""
from __future__ import annotations

from .to_high_ir import IRFunction, SSABuilder


class KernelIRFunction(IRFunction):
    """A lowered kernel function.

    It is compatible with the CPU code generator, but is marked so it can be
    identified and consumed by a future GPU code generator.
    """

    def __init__(self, name, params, return_type):
        super().__init__(name, params, return_type)
        self.is_kernel = True
        self.target = "cpu"

    def __str__(self):
        return "kernel " + super().__str__()


class KernelIRModule:
    """The separate IR module produced for all kerneldefs in a program."""

    def __init__(self):
        self.functions = {}
        self.target = "cpu"

    def add_function(self, func: KernelIRFunction):
        if func.name in self.functions:
            raise ValueError(f"Duplicate kernel function '{func.name}'")
        self.functions[func.name] = func

    def ir_functions(self):
        return list(self.functions.values())

    def __str__(self):
        out = [f"kernel module (target={self.target})", ""]
        for func in self.functions.values():
            out.append(str(func))
            out.append("")
        return "\n".join(out).rstrip()


class KernelIRBuilder(SSABuilder):
    """Lower kerneldef functions into a :class:`KernelIRModule`."""

    def __init__(self, comptime_values=None, native_sigs=None):
        cv = comptime_values or {}
        super().__init__()
        self.comptime_values = cv
        if native_sigs:
            for qname, (params, return_type) in native_sigs.items():
                self.func_sigs[qname] = (params, return_type)
                self.func_returns[qname] = return_type

    def build_kernels(self, funcs):
        for func in funcs:
            self._register_func(func)
        for func in funcs:
            self.emit_function(func)

        result = KernelIRModule()
        for func in self.module.funcs:
            kernel_func = KernelIRFunction(
                func.name,
                func.params,
                func.return_type,
            )
            kernel_func.blocks = func.blocks
            kernel_func.block_map = func.block_map
            result.add_function(kernel_func)
        return result

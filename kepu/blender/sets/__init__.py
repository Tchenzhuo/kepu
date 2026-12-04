"""Macro set builders (V2 module 3), loaded by kit.py inside Blender.

    BUILDERS[name](K, params)   K = the kit namespace (prim, mat, light, support, ...)
    DEFAULTS[name]              world / fog parameters applied before the set is built

render3d.kit_signature hashes every file in this package for shots that use one of these sets."""
from .macro import BUILDERS, DEFAULTS

__all__ = ["BUILDERS", "DEFAULTS"]

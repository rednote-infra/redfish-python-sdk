"""Compatibility module alias for the consolidated OEM implementation."""
import sys

from ..oem_extractors import enginetech as _implementation

sys.modules[__name__] = _implementation

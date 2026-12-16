"""Compatibility module alias for the consolidated OEM implementation."""
import sys

from ..oem_extractors import update as _implementation

sys.modules[__name__] = _implementation

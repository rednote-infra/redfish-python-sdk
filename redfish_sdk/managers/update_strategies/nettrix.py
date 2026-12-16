"""Compatibility module alias for the consolidated OEM implementation."""
import sys

from ..oem_extractors import nettrix as _implementation

sys.modules[__name__] = _implementation

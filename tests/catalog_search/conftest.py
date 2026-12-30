"""Catalog search tests: pure unit tests, em-products and SP-API faked.

``em_tasks/__init__`` imports the private ``cmutils`` package; stub it when it
is not installed so these tests run in a bare venv (pytest + requests).
"""

from __future__ import annotations

import sys
import types

import pytest

try:  # pragma: no cover - depends on the environment
  import cmutils.config_loaders  # noqa: F401
except ImportError:  # pragma: no cover
  cmutils = types.ModuleType("cmutils")
  loaders = types.ModuleType("cmutils.config_loaders")

  class IniConfigLoader:  # minimal stand-in
    def __init__(self, *args, **kwargs):
      pass

    def load(self):
      return {}

  loaders.IniConfigLoader = IniConfigLoader
  cmutils.config_loaders = loaders
  sys.modules["cmutils"] = cmutils
  sys.modules["cmutils.config_loaders"] = loaders


def pytest_collection_modifyitems(items):
  for item in items:
    if "catalog_search" in str(item.fspath):
      item.add_marker(pytest.mark.unit)

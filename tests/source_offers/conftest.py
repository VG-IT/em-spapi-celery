"""Source offer report tests: pure unit tests, em-products / SP-API / ES faked.

``em_tasks/__init__`` imports the private ``cmutils`` package; stub it when it
is not installed so these tests run in a bare venv (pytest + requests).
"""

from __future__ import annotations

import importlib.util
import os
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

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def pytest_collection_modifyitems(items):
  for item in items:
    if "source_offers" in str(item.fspath):
      item.add_marker(pytest.mark.unit)


class Forbidden(Exception):
  pass


class BadRequest(Exception):
  pass


class InvalidAsin(Exception):
  pass


class Throttled(Exception):
  pass


class NotFound(Exception):
  pass


def _module(name, **attrs):
  module = types.ModuleType(name)
  module.__dict__.update(attrs)
  return module


@pytest.fixture
def task_module(monkeypatch):
  """``em_tasks.tasks.spapi_update_item_offers_task`` loaded from its file with
  stand-ins for SP-API and dropshipping (not used by these tests)."""
  stubs = {
    "sp_api": _module("sp_api"),
    "sp_api.base": _module("sp_api.base"),
    "sp_api.base.exceptions": _module(
      "sp_api.base.exceptions",
      SellingApiForbiddenException=Forbidden,
      SellingApiBadRequestException=BadRequest,
    ),
    "dropshipping": _module("dropshipping"),
    "dropshipping.spapi": _module("dropshipping.spapi"),
    "dropshipping.spapi.exceptions": _module(
      "dropshipping.spapi.exceptions", SellingApiInvalidAsinException=InvalidAsin
    ),
    "em_tasks.spapi": _module(
      "em_tasks.spapi", exceptions_to_retry=(Throttled,), exceptions_not_retry=(NotFound,)
    ),
  }
  for name, module in stubs.items():
    monkeypatch.setitem(sys.modules, name, module)
  path = os.path.join(ROOT, "em_tasks", "tasks", "spapi_update_item_offers_task.py")
  spec = importlib.util.spec_from_file_location("spapi_update_item_offers_task_under_test", path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  module.Throttled = Throttled
  module.InvalidAsin = InvalidAsin
  return module

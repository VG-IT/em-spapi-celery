"""Live offer check tests: pure unit tests, all HTTP faked.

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
    if "live_offers" in str(item.fspath):
      item.add_marker(pytest.mark.unit)


class FakeResponse:
  def __init__(self, status_code=200, body=None):
    self.status_code = status_code
    self._body = body if body is not None else {}
    self.content = b"x" if body is not None else b""
    self.ok = 200 <= status_code < 400
    self.text = str(body)

  def json(self):
    if isinstance(self._body, Exception):
      raise self._body
    return self._body


class FakeSession:
  """Routes GET/POST by (method, path suffix) to queued responses."""

  def __init__(self):
    self.routes: dict[tuple[str, str], list] = {}
    self.calls: list[dict] = []
    self.headers: dict[str, str] = {}

  def add(self, method, path, *responses):
    self.routes.setdefault((method, path), []).extend(responses)
    return self

  def _dispatch(self, method, url, **kwargs):
    self.calls.append({"method": method, "url": url, **kwargs})
    for (m, path), queue in self.routes.items():
      if m == method and url.split("?")[0].endswith(path) and queue:
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        return response
    raise AssertionError(f"unexpected {method} {url}")

  def get(self, url, **kwargs):
    return self._dispatch("GET", url, **kwargs)

  def post(self, url, **kwargs):
    return self._dispatch("POST", url, **kwargs)

  def request(self, method, url, **kwargs):
    return self._dispatch(method, url, **kwargs)

  def mount(self, *args):
    pass


@pytest.fixture
def fake_session():
  return FakeSession()

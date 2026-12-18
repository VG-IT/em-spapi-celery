"""SpapiUpdateCatalogItemsTask: the optional max_retries and the additive
return keys catalog fill relies on. SP-API packages are stubbed (they are
private / not installed in the unit-test venv)."""

from __future__ import annotations

import importlib.util
import os
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TASK_FILE = os.path.join(
  ROOT, "em_tasks", "tasks", "spapi_update_catalog_items_task.py"
)


class Throttled(Exception):
  pass


class NotFound(Exception):
  pass


class Forbidden(Exception):
  pass


@pytest.fixture
def task_module(monkeypatch):
  exc = types.ModuleType("sp_api.base.exceptions")
  exc.SellingApiForbiddenException = Forbidden
  exc.SellingApiBadRequestException = type("BadRequest", (Exception,), {})
  exc.SellingApiException = type("SellingApiException", (Exception,), {})
  ds_exc = types.ModuleType("dropshipping.spapi.exceptions")
  ds_exc.SellingApiInvalidAsinException = type("InvalidAsin", (Exception,), {})
  spapi = types.ModuleType("em_tasks.spapi")
  spapi.exceptions_to_retry = (Throttled,)
  spapi.exceptions_not_retry = (NotFound, Forbidden)
  parser = types.ModuleType("em_tasks.spapi.spapi_catalog_items_parser")
  parser.SpapiCatalogItemsParser = type("SpapiCatalogItemsParser", (), {})
  stubs = {
    "sp_api": types.ModuleType("sp_api"),
    "sp_api.base": types.ModuleType("sp_api.base"),
    "sp_api.base.exceptions": exc,
    "dropshipping": types.ModuleType("dropshipping"),
    "dropshipping.spapi": types.ModuleType("dropshipping.spapi"),
    "dropshipping.spapi.exceptions": ds_exc,
    "em_tasks.spapi": spapi,
    "em_tasks.spapi.spapi_catalog_items_parser": parser,
  }
  for name, module in stubs.items():
    monkeypatch.setitem(__import__("sys").modules, name, module)
  spec = importlib.util.spec_from_file_location(
    "catalog_items_task_under_test", TASK_FILE
  )
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  monkeypatch.setattr(module.time, "sleep", lambda s: None)
  return module


class ProductService:
  def __init__(self):
    self.saved = {}

  def save_products(self, index, docs):
    self.saved.setdefault(index, []).extend(docs)

  def ensure_indice(self, index, settings=None):
    pass


WORKER = {"worker_id": "w@h", "pid": 1}


def make(module, outcomes, **kwargs):
  outcomes = list(outcomes)

  class Task(module.SpapiUpdateCatalogItemsTask):
    calls = 0

    def search_catalog_items(self, spapi, marketplace, asins):
      Task.calls += 1
      outcome = outcomes.pop(0)
      if isinstance(outcome, Exception):
        raise outcome
      return outcome

  service = ProductService()
  return (
    Task(None, service, "DE", ["B000000001", "B000000002"], WORKER, **kwargs),
    Task,
    service,
  )


def test_return_keys(task_module):
  info = {
    "B000000001": {"asin": "B000000001", "weight": 0.4, "lwh": 0},
    "B000000002": {"asin": "B000000002", "weight": 0, "lwh": 0},
  }
  task, _, service = make(task_module, [{"B000000001": info["B000000001"]}])
  out = task.run()
  assert out["asins_saved"] == ["B000000001"]
  assert out["asins_missing"] == ["B000000002"]
  assert (
    out["asins_with_weight"] == ["B000000001"] and out["asins_with_dimensions"] == []
  )
  assert out["saved_catalog"] == 1 and out["saved_missing"] == 1  # old keys unchanged
  assert [d["_id"] for d in service.saved["amz_products_api_de_v2"]] == ["B000000001"]
  assert [d["_id"] for d in service.saved["amz_products_missing"]] == ["de:B000000002"]


def test_api_failure_keys_are_empty(task_module):
  task, _, _ = make(task_module, [NotFound("x")])
  out = task.run()
  assert (
    out["api_failed"] == 1 and out["asins_saved"] == [] and out["asins_missing"] == []
  )


def test_max_retries_raises_the_last_throttle(task_module):
  task, cls, _ = make(
    task_module, [Throttled("1"), Throttled("2"), Throttled("3")], max_retries=2
  )
  with pytest.raises(Throttled):
    task.run()
  assert cls.calls == 3


def test_default_keeps_retrying(task_module):
  task, cls, _ = make(task_module, [Throttled("1")] * 5 + [{}])
  out = task.run()
  assert cls.calls == 6 and out["asins_missing"] == ["B000000001", "B000000002"]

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


class BadRequest(Exception):
  """Like sp_api's: .message and an .error list."""

  def __init__(self, message, errors=None):
    super().__init__(message)
    self.message = message
    self.error = errors or [{"code": "InvalidInput", "message": message}]


class InvalidAsin(BadRequest):
  pass


@pytest.fixture
def task_module(monkeypatch):
  exc = types.ModuleType("sp_api.base.exceptions")
  exc.SellingApiForbiddenException = Forbidden
  exc.SellingApiBadRequestException = BadRequest
  exc.SellingApiException = type("SellingApiException", (Exception,), {})
  ds_exc = types.ModuleType("dropshipping.spapi.exceptions")
  ds_exc.SellingApiInvalidAsinException = InvalidAsin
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


ASINS = [f"B00000000{i}" for i in range(1, 7)]


def searcher(module, bad, answer_none=()):
  """A task whose fake SP-API rejects any request holding an ASIN in ``bad``
  (naming it when ``bad[asin]`` is True) and returns the rest."""
  calls = []

  class Task(module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      calls.append(list(asins))
      hit = [a for a in asins if a in bad]
      if hit:
        named = [a for a in hit if bad[a]]
        if named:
          raise BadRequest(f"InvalidInput: {named[0]} is an invalid ASIN for marketplace X")
        raise InvalidAsin("Invalid ASIN(s) in the request")
      if any(a in answer_none for a in asins):
        return None
      return {a: {"asin": a} for a in asins}

  service = ProductService()
  return Task(None, service, "DE", list(ASINS), WORKER, max_retries=3), calls, service


def test_named_invalid_asin_is_set_aside_and_the_rest_asked_again(task_module):
  task, calls, service = searcher(task_module, {"B000000003": True})
  out = task.run()
  assert out["api_failed"] == 0
  assert out["asins_invalid"] == ["B000000003"]
  assert sorted(out["asins_saved"]) == sorted(a for a in ASINS if a != "B000000003")
  assert out["asins_missing"] == []
  assert len(calls) == 2 and "B000000003" not in calls[1]
  assert [d["_id"] for d in service.saved["amz_products_missing"]] == ["de:B000000003"]


def test_unnamed_invalid_asins_are_found_by_halving(task_module):
  task, calls, _ = searcher(task_module, {"B000000002": False, "B000000005": False})
  out = task.run()
  assert sorted(out["asins_invalid"]) == ["B000000002", "B000000005"]
  assert sorted(out["asins_saved"]) == ["B000000001", "B000000003", "B000000004", "B000000006"]
  assert out["api_failed"] == 0
  assert len(calls) < 2 * len(ASINS)


def test_bad_request_not_about_asins_fails_the_task_as_before(task_module):
  class Task(task_module.SpapiUpdateCatalogItemsTask):
    calls = 0

    def search_catalog_items(self, spapi, marketplace, asins):
      Task.calls += 1
      raise BadRequest("Invalid marketplaceIds")

  out = Task(None, ProductService(), "DE", list(ASINS), WORKER).run()
  assert out["api_failed"] == 1 and Task.calls == 1
  assert out["asins_invalid"] == [] and "Invalid marketplaceIds" in out["api_error"]


def test_no_answer_for_a_part_fails_the_task(task_module):
  task, _, _ = searcher(task_module, {"B000000001": True}, answer_none=("B000000004",))
  out = task.run()
  assert out["api_failed"] == 1 and out["asins_saved"] == []


def test_throttled_split_request_still_retries(task_module):
  state = {"throttled": False}

  class Task(task_module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      if "B000000001" in asins:
        raise BadRequest("InvalidInput: B000000001 is an invalid ASIN for marketplace X")
      if not state["throttled"]:
        state["throttled"] = True
        raise Throttled("slow down")
      return {a: {"asin": a} for a in asins}

  out = Task(None, ProductService(), "DE", ["B000000001", "B000000002"], WORKER, max_retries=2).run()
  assert out["asins_invalid"] == ["B000000001"] and out["asins_saved"] == ["B000000002"]

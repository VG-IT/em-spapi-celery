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


class SellingApiError(Exception):
  """Stands in for sp_api's SellingApiException, the base of all below."""


class Throttled(SellingApiError):
  pass


class NotFound(SellingApiError):
  pass


class Forbidden(SellingApiError):
  pass


class BadRequest(SellingApiError):
  """Like sp_api's: .message from the first entry of the .error list, and
  str() is not the message."""

  def __init__(self, message, errors=None):
    super().__init__(errors, {"x-amzn-RequestId": "hidden"})
    self.error = errors if errors is not None else [{"code": "InvalidInput", "message": message}]
    if self.error:
      self.message = self.error[0].get("message")


class InvalidAsin(BadRequest):
  pass


@pytest.fixture
def task_module(monkeypatch):
  exc = types.ModuleType("sp_api.base.exceptions")
  exc.SellingApiForbiddenException = Forbidden
  exc.SellingApiBadRequestException = BadRequest
  exc.SellingApiException = SellingApiError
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


def searcher(module, bad, answer_none=(), throttled=(), asins=ASINS):
  """A task whose fake SP-API rejects any request holding an ASIN of
  ``bad`` as invalid, naming it when ``bad[asin]`` is True; requests holding
  one of ``throttled`` are throttled, of ``answer_none`` get no answer; the
  rest are returned."""
  calls, sleeps = [], []
  module.time.sleep = sleeps.append

  class Task(module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      calls.append(list(asins))
      hit = [a for a in asins if a in bad]
      if hit:
        named = [a for a in hit if bad[a]]
        if named:
          raise BadRequest(f"InvalidInput: {named[0]} is an invalid ASIN for marketplace X")
        raise InvalidAsin("Invalid ASIN(s) in the request")
      if any(a in throttled for a in asins):
        raise Throttled("slow down")
      if any(a in answer_none for a in asins):
        return None
      return {a: {"asin": a} for a in asins}

  service = ProductService()
  task = Task(None, service, "DE", list(asins), WORKER, max_retries=1)
  return task, calls, service, sleeps


def missing_ids(service):
  return [d["_id"] for d in service.saved.get("amz_products_missing", [])]


def test_named_invalid_asin_is_set_aside_and_the_rest_asked_again(task_module):
  task, calls, service, sleeps = searcher(task_module, {"B000000003": True})
  out = task.run()
  assert out["api_failed"] == 0
  assert out["asins_invalid"] == ["B000000003"] and out["asins_unresolved"] == []
  assert sorted(out["asins_saved"]) == sorted(a for a in ASINS if a != "B000000003")
  assert out["asins_missing"] == []
  assert calls == [ASINS, [a for a in ASINS if a != "B000000003"]]
  assert sleeps == [task_module.ISOLATE_PAUSE_SECONDS]
  assert missing_ids(service) == ["de:B000000003"]


def test_unnamed_invalid_asins_are_found_by_halving(task_module):
  task, calls, _, _ = searcher(task_module, {"B000000002": False, "B000000005": False})
  out = task.run()
  assert out["asins_invalid"] == ["B000000002", "B000000005"]
  assert sorted(out["asins_saved"]) == ["B000000001", "B000000003", "B000000004", "B000000006"]
  assert out["api_failed"] == 0 and out["asins_unresolved"] == []
  # [1-6] → [1-3] → [1], [2-3] → [2], [3]; [4-6] → [4], [5-6] → [5], [6]
  assert len(calls) == 11


def test_a_400_naming_asins_without_saying_invalid_fails_as_before(task_module):
  """Echoing the identifiers is not a verdict on them: nothing is set aside
  or written to the missing index."""
  class Task(task_module.SpapiUpdateCatalogItemsTask):
    calls = 0

    def search_catalog_items(self, spapi, marketplace, asins):
      Task.calls += 1
      raise BadRequest("Invalid request parameter identifiers: " + ",".join(asins))

  service = ProductService()
  out = Task(None, service, "DE", list(ASINS), WORKER).run()
  assert out["api_failed"] == 1 and Task.calls == 1
  assert out["asins_invalid"] == [] and "identifiers" in out["api_error"]
  assert missing_ids(service) == []


def test_an_error_naming_every_asin_is_split_not_trusted(task_module):
  calls = []

  class Task(task_module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      calls.append(list(asins))
      if "B000000002" in asins:
        raise InvalidAsin("Invalid ASIN(s): " + ", ".join(asins))
      return {a: {"asin": a} for a in asins}

  out = Task(None, ProductService(), "DE", ["B000000001", "B000000002"], WORKER).run()
  assert out["asins_invalid"] == ["B000000002"] and out["asins_saved"] == ["B000000001"]
  assert calls == [["B000000001", "B000000002"], ["B000000001"], ["B000000002"]]


def test_asins_are_named_as_whole_words_only(task_module):
  # XB000000003 is not B000000003: nothing named, so the request is halved.
  calls = []

  class Task(task_module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      calls.append(list(asins))
      if "B000000004" in asins:
        raise InvalidAsin("XB000000003 is an invalid ASIN for marketplace X")
      return {a: {"asin": a} for a in asins}

  asins = ["B000000003", "B000000004"]
  out = Task(None, ProductService(), "DE", asins, WORKER).run()
  assert out["asins_invalid"] == ["B000000004"] and out["asins_saved"] == ["B000000003"]
  assert calls == [asins, ["B000000003"], ["B000000004"]]


def test_the_request_budget_leaves_the_rest_unresolved_and_keeps_what_is_settled(task_module, monkeypatch):
  monkeypatch.setattr(task_module, "ISOLATE_MAX_REQUESTS", 2)
  task, calls, service, _ = searcher(task_module, {"B000000002": False, "B000000005": False})
  out = task.run()
  # [1-3] and then [1] spend the budget; [2-3] and [4-6] are left.
  assert calls == [ASINS, ASINS[:3], ASINS[:1]]
  assert out["api_failed"] == 0 and out["asins_saved"] == ["B000000001"] and out["asins_invalid"] == []
  assert sorted(out["asins_unresolved"]) == ASINS[1:]
  assert out["asins_missing"] == [] and missing_ids(service) == []


def test_the_deadline_stops_isolating(task_module, monkeypatch):
  monkeypatch.setattr(task_module, "ISOLATE_DEADLINE_SECONDS", 0)
  task, calls, _, _ = searcher(task_module, {"B000000003": True})
  out = task.run()
  assert len(calls) == 1
  assert out["asins_invalid"] == ["B000000003"]
  assert sorted(out["asins_unresolved"]) == sorted(a for a in ASINS if a != "B000000003")


def test_the_deadline_counts_from_the_task_start(task_module, monkeypatch):
  """A first request slowed down by throttling leaves isolating less time."""
  clock = {"now": 1000.0}
  monkeypatch.setattr(task_module.time, "monotonic", lambda: clock["now"])
  task, calls, _, _ = searcher(task_module, {"B000000003": True})
  original = task.search_catalog_items

  def slow_first(spapi, marketplace, asins):
    clock["now"] += task_module.ISOLATE_DEADLINE_SECONDS  # the first request took it all
    return original(spapi, marketplace, asins)

  task.search_catalog_items = slow_first
  out = task.run()
  assert len(calls) == 1 and out["asins_invalid"] == ["B000000003"]
  assert len(out["asins_unresolved"]) == 5


def test_a_part_throttled_past_max_retries_is_unresolved_and_the_rest_kept(task_module):
  task, _, service, _ = searcher(task_module, {"B000000001": False}, throttled=("B000000006",))
  out = task.run()
  assert out["api_failed"] == 0
  assert out["asins_invalid"] == ["B000000001"]
  assert sorted(out["asins_saved"]) == ["B000000002", "B000000003"]
  assert out["asins_unresolved"] == ["B000000004", "B000000005", "B000000006"]
  assert missing_ids(service) == ["de:B000000001"]


def test_a_part_with_no_answer_is_unresolved_and_the_rest_kept(task_module):
  task, _, _, _ = searcher(task_module, {"B000000001": False}, answer_none=("B000000003",))
  out = task.run()
  assert out["api_failed"] == 0
  assert out["asins_invalid"] == ["B000000001"]
  assert out["asins_unresolved"] == ["B000000002", "B000000003"]
  assert sorted(out["asins_saved"]) == ["B000000004", "B000000005", "B000000006"]


def test_throttling_inside_a_split_request_is_still_retried(task_module):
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
  assert out["asins_unresolved"] == []


def test_duplicate_asins_are_looked_up_and_reported_once(task_module):
  asins = ["B000000001", "B000000002", "B000000001", "B000000003"]
  task, calls, service, _ = searcher(task_module, {"B000000001": False}, asins=asins)
  out = task.run()
  assert calls[0] == ["B000000001", "B000000002", "B000000003"]
  assert out["asins_invalid"] == ["B000000001"]
  assert missing_ids(service) == ["de:B000000001"]


def test_forbidden_inside_isolating_is_raised(task_module):
  class Task(task_module.SpapiUpdateCatalogItemsTask):
    def search_catalog_items(self, spapi, marketplace, asins):
      if len(asins) > 1:
        raise InvalidAsin("Invalid ASIN(s) in the request")
      raise Forbidden("denied")

  with pytest.raises(Forbidden):
    Task(None, ProductService(), "DE", ["B000000001", "B000000002"], WORKER).run()


def test_error_text_is_each_message_once_and_never_the_headers(task_module):
  error = BadRequest("B000000001 is an invalid ASIN", [
    {"code": "InvalidInput", "message": "B000000001 is an invalid ASIN", "details": "marketplace X"},
  ])
  assert task_module._error_text(error) == "B000000001 is an invalid ASIN marketplace X"
  assert task_module._error_text(BadRequest(None, [])) == ""
  assert "hidden" not in task_module._describe(BadRequest(None, []))
  assert task_module._error_text(ValueError("plain")) == "plain"

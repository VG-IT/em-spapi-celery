from __future__ import annotations

import pytest

from em_tasks.catalog_fill.processor import CatalogFillProcessor
from em_tasks.live_offers.models import ProviderAuthError


class Throttled(Exception):
  pass


class Forbidden(Exception):
  pass


class FakeClient:
  def __init__(self):
    self.submitted = []

  def submit_catalog_fetch_results(self, results):
    self.submitted.extend(results)
    return {"updated": len(results), "ignored": []}


class FakeTask:
  def __init__(self, outcome):
    self.outcome = outcome

  def run(self):
    if isinstance(self.outcome, Exception):
      raise self.outcome
    return self.outcome


def processor(outcome, client=None):
  calls = []

  def factory(marketplace, asins, worker):
    calls.append((marketplace, asins, worker))
    return FakeTask(outcome)

  p = CatalogFillProcessor(
    client or FakeClient(), factory, retry_errors=(Throttled,), auth_errors=(Forbidden,)
  )
  return p, calls


def rows(marketplace, asins):
  return [
    {
      "id": i,
      "provider": "spapi",
      "marketplace": marketplace,
      "source_product_id": asin,
    }
    for i, asin in enumerate(asins, start=1)
  ]


ASINS = ["B000000001", "B000000002", "B000000003"]


def by_id(client):
  return {r["id"]: r for r in client.submitted}


def test_outcomes_per_row():
  outcome = {
    "api_failed": 0,
    "asins_saved": ["B000000001", "B000000002"],
    "asins_missing": ["B000000003"],
    "asins_with_weight": ["B000000001"],
    "asins_with_dimensions": ["B000000001", "B000000002"],
  }
  client = FakeClient()
  p, calls = processor(outcome, client)
  stats = p.process("de", rows("DE", ASINS), worker={"worker_id": "w"})
  assert calls == [("DE", ASINS, {"worker_id": "w"})]
  got = by_id(client)
  assert got[1] == {
    "id": 1,
    "outcome": "fetched",
    "has_weight": True,
    "has_dimensions": True,
  }
  assert got[2]["has_weight"] is False and got[2]["has_dimensions"] is True
  assert got[3]["outcome"] == "not_found"
  assert stats.submitted == 3 and stats.with_weight == 1


def test_duplicate_asins_fetched_once_and_answered_for_each_row():
  client = FakeClient()
  p, calls = processor({"asins_saved": ["B000000001"], "asins_missing": []}, client)
  p.process("DE", rows("DE", ["b000000001", "B000000001"]))
  assert calls[0][1] == ["B000000001"]
  assert [r["outcome"] for r in client.submitted] == ["fetched", "fetched"]


def test_api_failure_is_unknown_and_counts_an_attempt():
  client = FakeClient()
  p, _ = processor({"api_failed": 1}, client)
  p.process("DE", rows("DE", ASINS))
  assert {r["outcome"] for r in client.submitted} == {"unknown"}
  assert not any(r.get("release") for r in client.submitted)


def test_throttle_releases_rows():
  client = FakeClient()
  p, _ = processor(Throttled("quota"), client)
  p.process("DE", rows("DE", ASINS))
  assert all(
    r["release"] is True and r["outcome"] == "unknown" for r in client.submitted
  )


def test_forbidden_releases_rows_then_raises():
  client = FakeClient()
  p, _ = processor(Forbidden("denied"), client)
  with pytest.raises(ProviderAuthError):
    p.process("DE", rows("DE", ASINS))
  assert len(client.submitted) == 3 and all(r["release"] for r in client.submitted)


def test_other_error_is_unknown_and_recorded():
  client = FakeClient()
  p, _ = processor(RuntimeError("es down"), client)
  stats = p.process("DE", rows("DE", ASINS))
  assert {r["outcome"] for r in client.submitted} == {"unknown"}
  assert "es down" in stats.errors[0]


def test_wrong_marketplace_and_bad_asin_are_not_fetched():
  client = FakeClient()
  p, calls = processor({"asins_saved": ["B000000001"]}, client)
  p.process(
    "DE",
    rows("DE", ["B000000001"])
    + [
      {"id": 7, "marketplace": "JP", "source_product_id": "B000000007"},
      {"id": 8, "marketplace": "DE", "source_product_id": "not-an-asin"},
    ],
  )
  assert calls[0][1] == ["B000000001"]
  got = by_id(client)
  assert got[7]["release"] is True and got[8]["outcome"] == "not_found"


def test_invalid_asin_is_not_found_and_the_rest_keep_their_outcome():
  client = FakeClient()
  outcome = {
    "api_failed": 0,
    "asins_saved": ["B000000001"],
    "asins_missing": ["B000000003"],
    "asins_invalid": ["B000000002"],
    "asins_with_weight": [],
    "asins_with_dimensions": [],
  }
  p, _ = processor(outcome, client)
  p.process("DE", rows("DE", ASINS))
  out = by_id(client)
  assert out[1]["outcome"] == "fetched"
  assert out[2]["outcome"] == "not_found" and "invalid ASIN" in out[2]["error"]
  assert out[3]["outcome"] == "not_found" and out[3]["error"] == "SP-API returned no item"


def test_unresolved_asin_is_released_without_counting_an_attempt():
  client = FakeClient()
  outcome = {
    "api_failed": 0,
    "asins_saved": ["B000000001"],
    "asins_missing": [],
    "asins_invalid": ["B000000002"],
    "asins_unresolved": ["B000000003"],
  }
  p, _ = processor(outcome, client)
  p.process("DE", rows("DE", ASINS))
  out = by_id(client)
  assert out[1]["outcome"] == "fetched" and out[2]["outcome"] == "not_found"
  assert out[3]["outcome"] == "unknown" and out[3]["release"] is True


def test_api_failure_carries_the_error():
  client = FakeClient()
  p, _ = processor({"api_failed": 1, "api_error": "BadRequest: bad marketplace"}, client)
  p.process("DE", rows("DE", ASINS[:1]))
  assert by_id(client)[1]["error"] == "SP-API catalog request failed: BadRequest: bad marketplace"

from __future__ import annotations

import pytest

from em_tasks.live_offers import build_processor
from em_tasks.live_offers.models import (
  IN_STOCK,
  UNKNOWN,
  OfferCheckResult,
  ProviderAuthError,
  ProviderThrottled,
)
from em_tasks.live_offers.processor import LiveOfferCheckProcessor
from em_tasks.live_offers.providers.base import OfferProvider


class FakeClient:
  def __init__(self):
    self.submitted = []
    self.calls = []
    self.fail_submit = False

  def submit_offer_check_results(self, results):
    if self.fail_submit:
      raise RuntimeError("em-products down")
    self.calls.append([r["id"] for r in results])
    self.submitted.extend(results)
    return {"updated": len(results), "ignored": []}


class FakeProvider(OfferProvider):
  def __init__(self, name, behaviour=None):
    super().__init__()
    self.name = name
    self.behaviour = behaviour or {}
    self.calls = []

  def check(self, marketplace, checks, on_result=None):
    self.calls.append((marketplace, [c.id for c in checks]))
    self.requests_made += 1
    error = self.behaviour.get(marketplace)
    if error:
      raise error
    results = []
    for c in checks:
      self._emit(
        results, OfferCheckResult(id=c.id, availability=IN_STOCK, price=1.0), on_result
      )
    return results


def rows(provider, marketplace, ids):
  return [
    {
      "id": i,
      "provider": provider,
      "marketplace": marketplace,
      "source": f"AMZ_{marketplace}",
      "source_product_id": f"B{i:09d}",
      "attempts": 1,
    }
    for i in ids
  ]


def test_checks_given_rows_and_submits_one_result_each():
  client, spapi = FakeClient(), FakeProvider("spapi")
  stats = LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "DE", range(1, 21)), marketplace="DE"
  )
  assert spapi.calls == [("DE", list(range(1, 21)))]
  assert stats.received == stats.submitted == 20
  assert stats.requests["spapi"] == 1
  assert {r["availability"] for r in client.submitted} == {IN_STOCK}
  assert client.calls == [[i] for i in range(1, 21)]  # one call per product


def test_a_result_is_submitted_before_the_next_product_is_fetched():
  client = FakeClient()

  class Watching(FakeProvider):
    def check(self, marketplace, checks, on_result=None):
      results = []
      for c in checks:
        self.calls.append(len(client.submitted))
        self._emit(results, OfferCheckResult(id=c.id, availability=IN_STOCK), on_result)
      return results

  spapi = Watching("spapi")
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "DE", [1, 2, 3])
  )
  assert spapi.calls == [0, 1, 2]
  assert len(client.submitted) == 3


def test_wrong_queue_rows_are_released_in_batches_of_500():
  client, spapi = FakeClient(), FakeProvider("spapi")
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "JP", range(1, 1202)), marketplace="DE"
  )
  assert [len(c) for c in client.calls] == [500, 500, 201]
  assert all(r["release"] is True for r in client.submitted)
  assert spapi.calls == []


def test_rows_of_another_marketplace_are_released_not_checked():
  client, spapi = FakeClient(), FakeProvider("spapi")
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "DE", [1]) + rows("spapi", "JP", [2]), marketplace="DE"
  )
  assert spapi.calls == [("DE", [1])]
  by_id = {r["id"]: r for r in client.submitted}
  assert by_id[2]["release"] is True and by_id[2]["availability"] == UNKNOWN
  assert "release" not in by_id[1]


def test_provider_not_configured_releases_rows():
  client = FakeClient()
  stats = LiveOfferCheckProcessor(client, {}).process(
    "spapi", rows("spapi", "US", [1, 2])
  )
  assert [r["release"] for r in client.submitted] == [True, True]
  assert any("not configured" in e for e in stats.errors)


def test_provider_exception_releases_the_rows_never_oos():
  client = FakeClient()
  spapi = FakeProvider("spapi", {"DE": RuntimeError("boom")})
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "DE", [1, 2])
  )
  assert {r["availability"] for r in client.submitted} == {UNKNOWN}
  assert "boom" in client.submitted[0]["error"]
  assert all(r["release"] is True for r in client.submitted)  # queued again


def test_failure_after_some_results_keeps_them_and_releases_the_rest():
  class Breaks(FakeProvider):
    def check(self, marketplace, checks, on_result=None):
      on_result(OfferCheckResult(id=checks[0].id, availability=IN_STOCK))
      raise RuntimeError("boom")

  client = FakeClient()
  LiveOfferCheckProcessor(client, {"spapi": Breaks("spapi")}).process(
    "spapi", rows("spapi", "DE", [1, 2, 3])
  )
  by_id = {r["id"]: r for r in client.submitted}
  assert len(client.submitted) == 3
  assert by_id[1]["availability"] == IN_STOCK and "release" not in by_id[1]
  assert by_id[2]["release"] is True and by_id[3]["release"] is True


def test_throttle_releases_the_rows():
  client = FakeClient()
  spapi = FakeProvider("spapi", {"US": ProviderThrottled("slow down")})
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", rows("spapi", "US", range(1, 21))
  )
  assert len(client.submitted) == 20
  assert all(
    r["release"] is True and r["availability"] == UNKNOWN for r in client.submitted
  )


def test_auth_error_releases_then_raises():
  client = FakeClient()
  spapi = FakeProvider("spapi", {"US": ProviderAuthError("forbidden")})
  with pytest.raises(ProviderAuthError):
    LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
      "spapi", rows("spapi", "US", [1])
    )
  assert client.submitted[0]["id"] == 1 and client.submitted[0]["release"] is True


def test_missing_result_is_released():
  class Partial(FakeProvider):
    def check(self, marketplace, checks, on_result=None):
      self.requests_made += 1
      return [OfferCheckResult(id=checks[0].id, availability=IN_STOCK)]

  client = FakeClient()
  LiveOfferCheckProcessor(client, {"spapi": Partial("spapi")}).process(
    "spapi", rows("spapi", "US", [1, 2])
  )
  by_id = {r["id"]: r for r in client.submitted}
  assert by_id[1]["availability"] == IN_STOCK and "release" not in by_id[1]
  assert by_id[2]["availability"] == UNKNOWN and by_id[2]["release"] is True


def test_submit_failure_is_recorded_not_raised():
  client = FakeClient()
  client.fail_submit = True
  stats = LiveOfferCheckProcessor(client, {"spapi": FakeProvider("spapi")}).process(
    "spapi", rows("spapi", "US", [1])
  )
  assert stats.submitted == 0 and any("submit" in e for e in stats.errors)


def test_build_processor_from_config():
  config = {
    "em_products": {"base_url": "https://products.example", "token": "t"},
    "ebay": {"client_id": "cid", "client_secret": "secret"},
  }
  processor = build_processor(config, spapi_products_api_factory=lambda m: None)
  assert set(processor.providers) == {"spapi"}  # eBay is not served here

  none = build_processor(
    {
      "em_products": {"base_url": "https://p"},
      "live_offer_check": {"spapi_enabled": "false"},
    },
    spapi_products_api_factory=lambda m: None,
  )
  assert none.providers == {}


def test_a_bad_claim_row_with_an_id_is_released_not_left_to_the_lease():
  client, spapi = FakeClient(), FakeProvider("spapi")
  LiveOfferCheckProcessor(client, {"spapi": spapi}).process(
    "spapi", [{"id": 7}, {"provider": "spapi"}] + rows("spapi", "US", [1])
  )
  by_id = {r["id"]: r for r in client.submitted}
  assert by_id[7]["release"] is True
  assert set(by_id) == {1, 7}

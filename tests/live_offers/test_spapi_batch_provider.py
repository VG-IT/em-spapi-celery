"""Bulk checks: getItemOffersBatch, 20 ASINs per request."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from em_tasks.live_offers.models import ENDED, IN_STOCK, OOS, UNKNOWN, ProviderAuthError
from em_tasks.live_offers.processor import LiveOfferCheckProcessor
from em_tasks.live_offers.providers.spapi import (
  GET_ITEM_OFFERS_BATCH_PACER,
  RequestPacer,
  SpapiBatchOfferProvider,
)
from em_tasks.live_offers.recorder import OfferRecorder
from em_tasks.spapi import Spapi
from tests.live_offers.fixtures import (
  INVALID_ASIN_ERROR,
  THROTTLED_ERROR,
  spapi_batch,
  spapi_item,
  spapi_offer,
  spapi_offers_payload,
)
from tests.live_offers.test_recorder import OfferService
from tests.live_offers.test_spapi_provider import ApiResponse, Clock, SpApiError, checks, in_stock_item

DE = "A1PA6795UKMFR9"


class BatchApi:
  """Answers getItemOffersBatch from a dict ASIN -> item response, or raises
  the queued errors first. There is no getItemOffers."""

  def __init__(self, items=None, errors=None):
    self.items = items or {}
    self.errors = list(errors or [])
    self.requests = []

  def get_item_offers_batch(self, requests):
    self.requests.append(requests)
    if self.errors:
      raise self.errors.pop(0)
    asins = [r["uri"].split("/")[5] for r in requests]
    return ApiResponse(spapi_batch(*[self.items[a] for a in asins if a in self.items]))


def provider(api, clock=None, service=None):
  clock = clock or Clock()
  recorder = OfferRecorder(Spapi({}).convert_item_offers, lambda: service, clock=clock) if service else None
  return SpapiBatchOfferProvider(
    lambda mp: api, pacer=RequestPacer(10.0, sleep=clock.sleep, clock=clock), recorder=recorder
  )


def asins(count):
  return ["B{:09d}".format(i) for i in range(1, count + 1)]


def test_twenty_asins_per_request_ten_seconds_apart():
  clock, names = Clock(), asins(45)
  api = BatchApi({a: in_stock_item(a) for a in names})
  p = provider(api, clock)
  results = p.check("de", checks(*names, marketplace="DE"))
  assert [len(r) for r in api.requests] == [20, 20, 5]
  assert api.requests[0][0] == {
    "uri": "/products/pricing/v0/items/B000000001/offers", "method": "GET", "MarketplaceId": DE, "ItemCondition": "New"}
  assert clock.sleeps == [10.0, 10.0]
  assert p.requests_made == 3
  assert [(r.id, r.availability, r.price) for r in results] == [(i, IN_STOCK, 5.0) for i in range(1, 46)]


def test_every_item_of_a_response_is_read_on_its_own():
  api = BatchApi({
    "B000000001": in_stock_item("B000000001"),
    "B000000002": spapi_item("B000000002", payload=spapi_offers_payload("B000000002", [])),
    "B0BADBADBA": spapi_item("B0BADBADBA", status_code=400, errors=INVALID_ASIN_ERROR),
    "B000000004": spapi_item("B000000004", status_code=429, errors=THROTTLED_ERROR),
  })
  service = OfferService()
  results = provider(api, service=service).check(
    "US", checks("B000000001", "B000000002", "B0BADBADBA", "B000000004", "B000000005", "short"))
  by_id = {r.id: r for r in results}
  assert [by_id[i].availability for i in range(1, 7)] == [IN_STOCK, OOS, ENDED, UNKNOWN, UNKNOWN, UNKNOWN]
  # Throttled, and left out of the response: queued again. Not an ASIN: failed.
  assert [bool(by_id[i].release) for i in (4, 5, 6)] == [True, True, False]
  assert by_id[1].to_payload()["offers"][0]["price"] == 5.0

  # One save of what settled, with the documents of a refresh.
  [(offer_type, rows, country, condition)] = service.saved
  assert (offer_type, country, condition) == ("lowest_offer_listings", "us", "new")
  assert {a: len(row["offers"]) for a, row in rows.items()} == {"B000000001": 1, "B000000002": 0, "B0BADBADBA": 0}
  assert rows["B0BADBADBA"]["errors"] == INVALID_ASIN_ERROR


def test_a_throttled_request_is_tried_twice_then_the_rest_is_released():
  names = asins(45)
  throttled = SpApiError(429, "slow down", THROTTLED_ERROR)
  api = BatchApi({a: in_stock_item(a) for a in names}, errors=[throttled])
  assert {r.availability for r in provider(api).check("DE", checks(*names, marketplace="DE"))} == {IN_STOCK}
  assert len(api.requests) == 4

  api = BatchApi(errors=[throttled, throttled])
  results = provider(api).check("DE", checks(*names, marketplace="DE"))
  assert len(api.requests) == 2
  assert len(results) == 45 and all(r.release for r in results)


def test_a_refused_request_counts_as_an_attempt_a_failed_one_does_not():
  api = BatchApi(errors=[SpApiError(400, "Malformed request")])
  [result] = provider(api).check("US", checks("B000000001"))
  assert (result.availability, bool(result.release)) == (UNKNOWN, False)
  for error in (SpApiError(503, "unavailable"), ConnectionError("reset")):
    [result] = provider(BatchApi(errors=[error])).check("US", checks("B000000001"))
    assert (result.availability, result.release) == (UNKNOWN, True)


def test_refused_credentials_stop_the_worker():
  with pytest.raises(ProviderAuthError):
    provider(BatchApi(errors=[SpApiError(403, "forbidden")])).check("US", checks("B000000001"))


def test_the_results_of_a_message_are_posted_together():
  posts = []
  client = SimpleNamespace(submit_offer_check_results=lambda rows: posts.append([r["id"] for r in rows]) or {"updated": len(rows)})
  names = asins(20)
  rows = [{"id": c.id, "provider": "spapi", "marketplace": "DE", "source": "AMZ_DE", "source_product_id": c.source_product_id,
           "attempts": 1} for c in checks(*names, marketplace="DE")]
  target = provider(BatchApi({a: in_stock_item(a) for a in names}))
  stats = LiveOfferCheckProcessor(client, {"spapi": target}).process("spapi", rows, marketplace="DE")
  assert posts == [list(range(1, 21))]
  assert (stats.submitted, stats.requests["spapi"]) == (20, 1)


def test_bulk_checks_and_bulk_refreshes_share_one_pacer(monkeypatch):
  assert SpapiBatchOfferProvider(lambda mp: None).pacer is GET_ITEM_OFFERS_BATCH_PACER
  assert GET_ITEM_OFFERS_BATCH_PACER.min_interval == 10.0
  waits = []
  monkeypatch.setattr(GET_ITEM_OFFERS_BATCH_PACER, "wait", lambda: waits.append(1))
  spapi = Spapi({})
  monkeypatch.setattr(spapi, "get_products_api", lambda mp: BatchApi({"B000000001": in_stock_item("B000000001")}))
  assert spapi.get_item_offers_batch("us", ["B000000001"], "new")["B000000001"]["offers"]
  assert waits == [1]

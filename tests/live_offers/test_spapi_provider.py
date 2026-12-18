from __future__ import annotations

import pytest

from em_tasks.live_offers.models import (
  ENDED,
  IN_STOCK,
  OOS,
  UNKNOWN,
  OfferCheck,
  ProviderAuthError,
  ProviderThrottled,
)
from em_tasks.live_offers.providers.spapi import SpapiOfferProvider
from tests.live_offers.fixtures import (
  INVALID_ASIN_ERROR,
  THROTTLED_ERROR,
  money,
  spapi_batch,
  spapi_item,
  spapi_offer,
  spapi_offers_payload,
)


class SpApiError(Exception):
  """Shaped like python-amazon-sp-api SellingApiException (.code, .message)."""

  def __init__(self, code, message):
    super().__init__(message)
    self.code = code
    self.message = message


class ApiResponse:
  def __init__(self, payload):
    self.payload = payload


class FakeProductsApi:
  """Answers getItemOffersBatch from a dict ASIN -> item response, or raises."""

  def __init__(self, items=None, bad_asins=(), errors=None):
    self.items = items or {}
    self.bad_asins = set(bad_asins)
    self.errors = list(errors or [])
    self.calls = []

  def get_item_offers_batch(self, requests):
    asins = [r["uri"].split("/")[-2] for r in requests]
    self.calls.append(asins)
    if self.errors:
      raise self.errors.pop(0)
    if self.bad_asins & set(asins):
      raise SpApiError(
        400,
        "Request has an invalid ASIN: {}".format(
          sorted(self.bad_asins & set(asins))[0]
        ),
      )
    return ApiResponse(spapi_batch(*[self.items[a] for a in asins if a in self.items]))


def checks(*asins, marketplace="US"):
  return [
    OfferCheck(id=i + 1, provider="spapi", marketplace=marketplace, source_product_id=a)
    for i, a in enumerate(asins)
  ]


def provider(api):
  return SpapiOfferProvider(lambda marketplace: api, sleep=lambda s: None)


def test_buy_box_price_wins():
  api = FakeProductsApi(
    {
      "B000000001": spapi_item(
        "B000000001",
        payload=spapi_offers_payload(
          "B000000001",
          [
            spapi_offer(19.0, 0, seller="CHEAP"),
            spapi_offer(21.0, 2.5, seller="BB", buy_box=True, prime=True, fba=True),
          ],
          buy_box={
            "condition": "New",
            "LandedPrice": money(23.5),
            "ListingPrice": money(21.0),
            "Shipping": money(2.5),
          },
        ),
      ),
    }
  )
  [result] = provider(api).check("us", checks("B000000001"))
  assert result.availability == IN_STOCK
  assert (result.price, result.shipping_price, result.currency) == (23.5, 2.5, "USD")
  assert result.offer_count == 2
  assert result.result["seller_id"] == "BB"
  assert result.result["price_source"] == "buy_box"
  assert result.result["is_prime"] is True


def test_lowest_landed_offer_without_buy_box():
  api = FakeProductsApi(
    {
      "B000000002": spapi_item(
        "B000000002",
        payload=spapi_offers_payload(
          "B000000002",
          [
            spapi_offer(10.0, 9.0, currency="JPY"),
            spapi_offer(15.0, 0.0, currency="JPY"),
          ],
        ),
      ),
    }
  )
  [result] = provider(api).check("JP", checks("B000000002", marketplace="JP"))
  assert result.availability == IN_STOCK
  assert (result.price, result.shipping_price, result.currency) == (15.0, 0.0, "JPY")
  assert result.result["price_source"] == "lowest_offer"


def test_no_buyable_offers_is_oos():
  api = FakeProductsApi(
    {
      "B000000003": spapi_item(
        "B000000003",
        payload=spapi_offers_payload(
          "B000000003", [], total=0, status="NoBuyableOffers"
        ),
      ),
    }
  )
  [result] = provider(api).check("US", checks("B000000003"))
  assert result.availability == OOS
  assert result.offer_count == 0
  assert result.price is None


def test_per_item_invalid_asin_is_ended_and_throttle_is_unknown():
  api = FakeProductsApi(
    {
      "B0BADBADBA": spapi_item(
        "B0BADBADBA", status_code=400, errors=INVALID_ASIN_ERROR
      ),
      "B000000004": spapi_item("B000000004", status_code=429, errors=THROTTLED_ERROR),
      "B000000005": spapi_item(
        "B000000005", status_code=404, errors=[{"code": "NotFound", "message": "x"}]
      ),
    }
  )
  results = {
    r.id: r
    for r in provider(api).check("US", checks("B0BADBADBA", "B000000004", "B000000005"))
  }
  assert results[1].availability == ENDED
  assert results[2].availability == UNKNOWN and "QuotaExceeded" in results[2].error
  assert results[2].release and results[2].to_payload()["release"] is True
  assert not results[1].release and "release" not in results[3].to_payload()
  assert results[3].availability == ENDED


def test_batch_level_invalid_asin_is_isolated_by_halving():
  good = ["B00000000{}".format(i) for i in range(1, 8)]
  items = {
    a: spapi_item(a, payload=spapi_offers_payload(a, [spapi_offer(5.0)])) for a in good
  }
  api = FakeProductsApi(items, bad_asins={"B0BADBADBA"})
  p = provider(api)
  results = {r.id: r for r in p.check("US", checks(*good, "B0BADBADBA"))}
  assert results[8].availability == ENDED
  assert all(results[i].availability == IN_STOCK for i in range(1, 8))
  assert p.requests_made == len(api.calls) < 8  # not one call per ASIN


def test_more_than_twenty_asins_take_two_requests():
  asins = ["B{:09d}".format(i) for i in range(21)]
  items = {
    a: spapi_item(a, payload=spapi_offers_payload(a, [spapi_offer(5.0)])) for a in asins
  }
  api = FakeProductsApi(items)
  p = provider(api)
  results = p.check("US", checks(*asins))
  assert len(results) == 21 and p.requests_made == 2
  assert [len(c) for c in api.calls] == [20, 1]


def test_asin_missing_from_response_stays_unknown():
  api = FakeProductsApi(
    {
      "B000000001": spapi_item(
        "B000000001", payload=spapi_offers_payload("B000000001", [spapi_offer(5.0)])
      )
    }
  )
  results = {
    r.id: r for r in provider(api).check("US", checks("B000000001", "B000000009"))
  }
  assert results[2].availability == UNKNOWN


def test_malformed_asin_is_unknown_without_a_call():
  api = FakeProductsApi()
  p = provider(api)
  [result] = p.check("US", checks("not-an-asin"))
  assert result.availability == UNKNOWN and p.requests_made == 0


def test_batch_throttled_twice_raises_throttled():
  api = FakeProductsApi(
    errors=[SpApiError(429, "throttled"), SpApiError(429, "throttled")]
  )
  with pytest.raises(ProviderThrottled):
    provider(api).check("US", checks("B000000001"))
  assert len(api.calls) == 2


def test_batch_throttled_once_then_ok():
  api = FakeProductsApi(
    {
      "B000000001": spapi_item(
        "B000000001", payload=spapi_offers_payload("B000000001", [spapi_offer(5.0)])
      )
    },
    errors=[SpApiError(429, "throttled")],
  )
  [result] = provider(api).check("US", checks("B000000001"))
  assert result.availability == IN_STOCK


def test_forbidden_raises_auth_error():
  api = FakeProductsApi(
    errors=[SpApiError(403, "Access to requested resource is denied.")]
  )
  with pytest.raises(ProviderAuthError):
    provider(api).check("US", checks("B000000001"))


def test_unsupported_marketplace_is_unknown():
  [result] = provider(FakeProductsApi()).check(
    "XX", checks("B000000001", marketplace="XX")
  )
  assert result.availability == UNKNOWN

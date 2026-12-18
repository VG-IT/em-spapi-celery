from __future__ import annotations

import pytest

from em_tasks.live_offers.models import (
  ENDED,
  IN_STOCK,
  OOS,
  UNKNOWN,
  OfferCheck,
  ProviderAuthError,
)
from em_tasks.live_offers.providers.spapi import (
  GET_ITEM_OFFERS_PACER,
  RequestPacer,
  SpapiOfferProvider,
)
from tests.live_offers.fixtures import (
  INVALID_ASIN_ERROR,
  THROTTLED_ERROR,
  money,
  spapi_item,
  spapi_offer,
  spapi_offers_payload,
)


class SpApiError(Exception):
  """Shaped like python-amazon-sp-api SellingApiException (.code, .message,
  .error)."""

  def __init__(self, code, message, error=None):
    super().__init__(message)
    self.code = code
    self.message = message
    self.error = error if error is not None else [{"code": str(code), "message": message}]


class ApiResponse:
  def __init__(self, payload):
    self.payload = payload


class FakeProductsApi:
  """Answers getItemOffers from a dict ASIN -> item response (the shape of a
  batch item: a non-200 status raises like sp_api does), or raises the queued
  errors first. There is no getItemOffersBatch."""

  def __init__(self, items=None, errors=None):
    self.items = items or {}
    self.errors = list(errors or [])
    self.calls = []

  def get_item_offers(self, asin, item_condition, **kwargs):
    self.calls.append((asin, item_condition, kwargs.get("MarketplaceId")))
    if self.errors:
      raise self.errors.pop(0)
    item = self.items.get(asin)
    if item is None:
      raise SpApiError(404, "Item not found")
    status = item["status"]["statusCode"]
    body = item.get("body") or {}
    if status != 200:
      errors = body.get("errors") or []
      raise SpApiError(status, errors[0]["message"] if errors else "error", errors)
    return ApiResponse(body.get("payload"))


class Clock:
  def __init__(self):
    self.now = 100.0
    self.sleeps = []

  def __call__(self):
    return self.now

  def sleep(self, seconds):
    self.sleeps.append(seconds)
    self.now += seconds


def checks(*asins, marketplace="US"):
  return [
    OfferCheck(id=i + 1, provider="spapi", marketplace=marketplace, source_product_id=a)
    for i, a in enumerate(asins)
  ]


def provider(api, clock=None):
  clock = clock or Clock()
  pacer = RequestPacer(sleep=clock.sleep, clock=clock)
  return SpapiOfferProvider(lambda marketplace: api, sleep=clock.sleep, pacer=pacer)


def in_stock_item(asin, price=5.0):
  return spapi_item(asin, payload=spapi_offers_payload(asin, [spapi_offer(price)]))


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


def test_one_get_item_offers_request_per_asin():
  api = FakeProductsApi({a: in_stock_item(a) for a in ("B000000001", "B000000002")})
  p = provider(api)
  results = p.check("de", checks("b000000001", "B000000002", marketplace="DE"))
  assert [r.availability for r in results] == [IN_STOCK, IN_STOCK]
  assert api.calls == [
    ("B000000001", "New", "A1PA6795UKMFR9"),
    ("B000000002", "New", "A1PA6795UKMFR9"),
  ]
  assert p.requests_made == 2


def test_requests_are_spaced_two_seconds_apart_across_tasks():
  clock = Clock()
  api = FakeProductsApi({a: in_stock_item(a) for a in ("B000000001", "B000000002")})
  p = provider(api, clock)
  p.check("US", checks("B000000001"))
  assert clock.sleeps == []
  clock.now += 0.5
  p.check("US", checks("B000000002"))
  assert clock.sleeps == [1.5]


def test_providers_share_the_process_pacer_by_default():
  p = SpapiOfferProvider(lambda marketplace: None)
  assert p.pacer is GET_ITEM_OFFERS_PACER and GET_ITEM_OFFERS_PACER.min_interval == 2.0


def test_invalid_and_not_found_asins_are_ended_and_other_errors_released():
  api = FakeProductsApi(
    {
      "B0BADBADBA": spapi_item("B0BADBADBA", status_code=400, errors=INVALID_ASIN_ERROR),
      "B000000006": spapi_item(
        "B000000006", status_code=500, errors=[{"code": "InternalFailure", "message": "x"}]
      ),
      "B000000007": in_stock_item("B000000007"),
    }
  )
  results = {
    r.id: r
    for r in provider(api).check(
      "US", checks("B0BADBADBA", "B000000005", "B000000006", "B000000007")
    )
  }
  assert results[1].availability == ENDED and results[1].result["reason"] == "invalid_asin"
  assert results[2].availability == ENDED and results[2].result["reason"] == "not_found"
  assert results[3].availability == UNKNOWN and "InternalFailure" in results[3].error
  assert results[3].release
  assert results[4].availability == IN_STOCK


def test_network_error_releases_the_row_and_goes_on():
  api = FakeProductsApi(
    {"B000000002": in_stock_item("B000000002")},
    errors=[ConnectionError("reset by peer")],
  )
  results = {r.id: r for r in provider(api).check("US", checks("B000000001", "B000000002"))}
  assert results[1].release and "ConnectionError" in results[1].error
  assert results[2].availability == IN_STOCK


def test_each_result_is_handed_over_as_soon_as_it_is_known():
  api = FakeProductsApi(
    {"B000000001": in_stock_item("B000000001"), "B000000002": in_stock_item("B000000002")}
  )
  seen = []

  def on_result(result):
    seen.append((result.id, len(api.calls)))

  provider(api).check("US", checks("B000000001", "B000000002"), on_result=on_result)
  assert seen == [(1, 1), (2, 2)]  # reported before the next request


def test_throttled_twice_releases_this_and_the_remaining_checks():
  api = FakeProductsApi(
    {"B000000001": in_stock_item("B000000001")},
    errors=[],
  )
  p = provider(api)
  original = api.get_item_offers

  def get_item_offers(asin, condition, **kwargs):
    if asin == "B000000002":
      api.calls.append((asin, condition, kwargs.get("MarketplaceId")))
      raise SpApiError(429, "throttled", THROTTLED_ERROR)
    return original(asin, condition, **kwargs)

  api.get_item_offers = get_item_offers
  results = p.check("US", checks("B000000001", "B000000002", "B000000003"))
  assert [r.availability for r in results] == [IN_STOCK, UNKNOWN, UNKNOWN]
  assert [r.release for r in results] == [False, True, True]
  assert [asin for asin, _, _ in api.calls] == ["B000000001", "B000000002", "B000000002"]


def test_throttled_once_then_ok():
  api = FakeProductsApi(
    {"B000000001": in_stock_item("B000000001")},
    errors=[SpApiError(429, "throttled")],
  )
  [result] = provider(api).check("US", checks("B000000001"))
  assert result.availability == IN_STOCK and len(api.calls) == 2


def test_malformed_asin_is_unknown_without_a_call():
  api = FakeProductsApi()
  p = provider(api)
  [result] = p.check("US", checks("not-an-asin"))
  assert result.availability == UNKNOWN and p.requests_made == 0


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


@pytest.mark.parametrize("payload", [{}, {"status": "Success"}])
def test_a_200_without_offer_data_is_released_never_oos(payload):
  api = FakeProductsApi({"B000000001": spapi_item("B000000001", payload=payload)})
  [result] = provider(api).check("US", checks("B000000001"))
  assert result.release and result.availability == UNKNOWN


def test_lwa_authorization_error_raises_auth_error():
  class AuthorizationError(Exception):  # sp_api.auth.exceptions, no .code
    pass

  api = FakeProductsApi(errors=[AuthorizationError("invalid_grant")])
  with pytest.raises(ProviderAuthError):
    provider(api).check("US", checks("B000000001"))

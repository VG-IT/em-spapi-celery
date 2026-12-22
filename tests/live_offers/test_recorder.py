from __future__ import annotations

from em_tasks.live_offers.models import ENDED, IN_STOCK, OOS, UNKNOWN
from em_tasks.live_offers.providers.spapi import RequestPacer, SpapiOfferProvider
from em_tasks.live_offers.recorder import OfferRecorder
from em_tasks.spapi import Spapi
from tests.live_offers.fixtures import spapi_item, spapi_offer, spapi_offers_payload
from tests.live_offers.test_spapi_provider import Clock, FakeProductsApi, SpApiError, checks

ASIN = "B000000001"


class OfferService:
  def __init__(self, error=None, result=True):
    self.saved = []
    self.error = error
    self.result = result

  def save_item_offers(self, offer_type, offers, country, condition):
    if self.error:
      raise self.error
    self.saved.append((offer_type, offers, country, condition))
    return self.result


def check(api, service, convert=None):
  clock = Clock()
  recorder = OfferRecorder(convert or Spapi({}).convert_item_offers, lambda: service)
  provider = SpapiOfferProvider(
    lambda mp: api, sleep=clock.sleep, pacer=RequestPacer(sleep=clock.sleep, clock=clock), recorder=recorder
  )
  [result] = provider.check("us", checks(ASIN))
  return result


def in_stock():
  return FakeProductsApi({ASIN: spapi_item(ASIN, payload=spapi_offers_payload(ASIN, [spapi_offer(19.0, 2.5, seller="S1", fba=True)]))})


def test_in_stock_saves_the_offers_and_reports_them():
  service = OfferService()
  result = check(in_stock(), service)
  assert result.availability == IN_STOCK
  [offer] = result.to_payload()["offers"]
  assert (offer["price"], offer["product_price"], offer["shipping_price"], offer["currency"]) == (21.5, 19.0, 2.5, "USD")
  assert (offer["seller_id"], offer["fba"]) == ("S1", True)
  assert {"subcondition", "domestic", "rating", "feedback", "shipping_time"} <= set(offer)
  [(offer_type, rows, country, condition)] = service.saved
  assert (offer_type, country, condition) == ("lowest_offer_listings", "us", "new")
  assert rows[ASIN]["offers"][0]["price"] == 21.5 and rows[ASIN]["summary"] == ""


def test_out_of_stock_and_gone_listings_are_saved_without_offers():
  empty = FakeProductsApi({ASIN: spapi_item(ASIN, payload=spapi_offers_payload(ASIN, []))})
  gone = FakeProductsApi(errors=[SpApiError(400, f"{ASIN} is an invalid ASIN for marketplace US")])
  for api, availability in ((empty, OOS), (gone, ENDED)):
    service = OfferService()
    result = check(api, service)
    assert (result.availability, result.offers) == (availability, [])
    assert service.saved[0][1][ASIN]["offers"] == []


def test_a_failed_fetch_leaves_the_offer_index_alone():
  service = OfferService()
  result = check(FakeProductsApi(errors=[SpApiError(500, "Internal")]), service)
  assert (result.availability, result.release, result.offers) == (UNKNOWN, True, None)
  assert "offers" not in result.to_payload()
  assert service.saved == []


def test_a_failed_save_does_not_change_the_result():
  for service in (OfferService(error=RuntimeError("ES down")), OfferService(result=False)):
    result = check(in_stock(), service)
    assert result.availability == IN_STOCK and len(result.offers) == 1


def test_offers_that_cannot_be_read_are_left_out_and_not_saved():
  def broken(*args):
    raise TypeError("no shipping price")

  service = OfferService()
  result = check(in_stock(), service, convert=broken)
  assert result.availability == IN_STOCK and result.offers is None
  assert service.saved == []

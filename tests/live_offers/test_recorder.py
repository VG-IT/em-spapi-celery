from __future__ import annotations

import re

from dropshipping.utils.offer_services import EsOfferService

from em_tasks.live_offers.models import ENDED, IN_STOCK, OOS, UNKNOWN
from em_tasks.live_offers.providers.spapi import RequestPacer, SpapiOfferProvider
from em_tasks.live_offers.recorder import OfferRecorder
from em_tasks.spapi import Spapi
from em_tasks.tasks.spapi_update_item_offers_task import SpapiUpdateItemOffersTask
from tests.live_offers.fixtures import spapi_item, spapi_offer, spapi_offers_payload
from tests.live_offers.test_spapi_provider import Clock, FakeProductsApi, SpApiError, checks

ASIN = "B000000001"


class OfferService:
  def __init__(self, error=None, result=True):
    self.saved = []
    self.attempts = 0
    self.error = error
    self.result = result

  def save_item_offers(self, offer_type, offers, country, condition):
    self.attempts += 1
    if self.error:
      raise self.error
    self.saved.append((offer_type, offers, country, condition))
    return self.result


def build(api, service, convert=None, clock=None):
  clock = clock or Clock()
  recorder = OfferRecorder(convert or Spapi({}).convert_item_offers, lambda: service, clock=clock)
  return SpapiOfferProvider(
    lambda mp: api, sleep=clock.sleep, pacer=RequestPacer(sleep=clock.sleep, clock=clock), recorder=recorder
  )


def check(api, service, convert=None):
  [result] = build(api, service, convert).check("us", checks(ASIN))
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


def test_the_shipping_time_keeps_what_sp_api_sent():
  delayed = spapi_offer(19.0, availability_type="FUTURE_WITH_DATE", available_date="2027-01-05T00:00:00Z", prime=True)
  bare = {k: v for k, v in spapi_offer(20.0).items() if k != "ShippingTime"}
  nulls = {**spapi_offer(20.5), "ShippingTime": {"minimumHours": None, "maximumHours": None, "availabilityType": "NOW"}}
  null = {**spapi_offer(21.0), "ShippingTime": None}
  payload = spapi_offers_payload(ASIN, [delayed, spapi_offer(19.5), bare, nulls, null])
  service = OfferService()
  result = check(FakeProductsApi({ASIN: spapi_item(ASIN, payload=payload)}), service)

  hours = {"min": 1, "max": 2, "min_hours": 24, "max_hours": 48}
  expected = [
    {**hours, "availability_type": "FUTURE_WITH_DATE", "available_date": "2027-01-05T00:00:00Z"},
    {**hours, "availability_type": "NOW"},
    {"min": 0, "max": 0, "availability_type": None},
    {"min": 0, "max": 0, "availability_type": "NOW"},
    {"min": 0, "max": 0, "availability_type": None},
  ]
  offers = result.to_payload()["offers"]
  assert [o["shipping_time"] for o in offers] == expected
  assert [o["shipping_time"] for o in service.saved[0][1][ASIN]["offers"]] == expected
  assert (offers[0]["is_featured_merchant"], offers[0]["prime_information"]["is_prime"]) == (True, True)


def test_the_saved_document_is_the_one_a_refresh_writes(monkeypatch):
  """Through the real ES offer service: same index, id and source as the
  single-ASIN refresh of the same response (the time is that of the save)."""
  payload = spapi_offers_payload(ASIN, [spapi_offer(19.0, 2.5, currency="GBP"), spapi_offer(20.0)])
  documents = []

  def bulk(service, actions):
    documents.append(actions)
    return (len(actions), [])

  monkeypatch.setattr(EsOfferService, "_bulk", bulk)
  service = EsOfferService("127.0.0.1", 9200, "", "")
  build(FakeProductsApi({ASIN: spapi_item(ASIN, payload=payload)}), service).check("UK", checks(ASIN, marketplace="UK"))

  spapi = Spapi({})
  monkeypatch.setattr(spapi, "get_products_api", lambda mp: FakeProductsApi({ASIN: spapi_item(ASIN, payload=payload)}))
  monkeypatch.setattr("em_tasks.live_offers.providers.spapi.GET_ITEM_OFFERS_PACER", RequestPacer(min_interval=0))
  SpapiUpdateItemOffersTask(spapi, service, "UK", [ASIN], single=True).run()

  [[live], [refresh]] = documents
  assert (live["_index"], live["_id"]) == ("lowest_offer_listings_uk_new", ASIN)
  for document in (live, refresh):
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", document["_source"].pop("time"))
  assert live == refresh


def test_the_result_is_reported_before_the_offers_are_saved():
  service = OfferService()
  saved_at_report = []
  build(in_stock(), service).check(
    "US", checks(ASIN), on_result=lambda result: saved_at_report.append((len(result.offers), len(service.saved)))
  )
  assert saved_at_report == [(1, 0)] and len(service.saved) == 1


def test_out_of_stock_and_gone_listings_are_saved_without_offers():
  empty = FakeProductsApi({ASIN: spapi_item(ASIN, payload=spapi_offers_payload(ASIN, []))})
  gone = FakeProductsApi(errors=[SpApiError(400, f"{ASIN} is an invalid ASIN for marketplace US")])
  for api, availability in ((empty, OOS), (gone, ENDED)):
    service = OfferService()
    result = check(api, service)
    assert (result.availability, result.offers) == (availability, [])
    row = service.saved[0][1][ASIN]
    assert row["offers"] == []
    # As in a batch refresh: the error of an unknown ASIN goes with it.
    assert [e["message"] for e in row.get("errors", [])] == ([result.error.split(": ", 1)[1]] if availability == ENDED else [])


def test_a_failed_fetch_leaves_the_offer_index_alone():
  service = OfferService()
  result = check(FakeProductsApi(errors=[SpApiError(500, "Internal")]), service)
  assert (result.availability, result.release, result.offers) == (UNKNOWN, True, None)
  assert "offers" not in result.to_payload()
  assert service.saved == []


def test_after_a_failed_save_results_go_on_and_saves_pause():
  for service in (OfferService(error=RuntimeError("ES down")), OfferService(result=False)):
    clock = Clock()
    provider = build(in_stock(), service, clock=clock)

    def run():
      [result] = provider.check("US", checks(ASIN))
      assert result.availability == IN_STOCK and len(result.offers) == 1
      return service.attempts

    assert run() == 1
    assert run() == 1  # paused
    clock.now += 60
    assert run() == 2


def test_the_offer_service_is_kept_until_a_save_fails():
  switched_off, working = OfferService(result=False), OfferService()
  services = [switched_off, working]  # a third build would fail

  recorder = OfferRecorder(None, lambda: services.pop(0), pause_seconds=0)
  row = {"asin": ASIN, "offers": [], "summary": ""}
  assert [recorder.save("US", ASIN, row) for _ in range(3)] == [False, True, True]
  assert len(working.saved) == 2 and services == []


def test_offers_that_cannot_be_read_are_left_out_and_not_saved():
  def broken(*args):
    raise TypeError("no shipping price")

  service = OfferService()
  result = check(in_stock(), service, convert=broken)
  assert result.availability == IN_STOCK and result.offers is None
  assert service.saved == []

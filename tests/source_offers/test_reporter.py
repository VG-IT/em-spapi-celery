from __future__ import annotations

import pytest

import em_tasks.source_offers as source_offers
from em_tasks.live_offers.em_products_api import (
  MAX_SOURCE_OFFERS,
  SOURCE_OFFERS_PATH,
  Client,
  EmProductsApiError,
)
from em_tasks.source_offers import SourceOfferReporter


def in_stock(asin, price=10.0):
  return {
    "asin": asin,
    "offers": [{"price": price, "currency": "USD", "is_buybox_winner": True}],
    "summary": "",
    "time": "2026-12-10T20:00:00",
  }


def missing(asin):
  return {"asin": asin, "offers": [], "summary": "", "time": "2026-12-10T20:00:00", "missing": True}


def no_offers(asin):
  return {"asin": asin, "offers": [], "summary": "", "time": "2026-12-10T20:00:00"}


class FakeClient:
  def __init__(self, fail_on_call=None):
    self.calls = []
    self.fail_on_call = fail_on_call

  def report_source_offers(self, offers, origin="bulk"):
    self.calls.append((list(offers), origin))
    if self.fail_on_call == len(self.calls):
      raise EmProductsApiError("HTTP 503", status=503)
    return {"recorded": len(offers), "events": 1, "ignored": [{"index": 0, "error": "x"}]}


def test_origin_is_set_by_the_caller():
  client = FakeClient()
  SourceOfferReporter(client, origin="live").report("us", {"B000000001": in_stock("B000000001")})
  assert [origin for _, origin in client.calls] == ["live"]


def test_origin_defaults_to_bulk():
  client = FakeClient()
  SourceOfferReporter(client).report("us", {"B000000001": in_stock("B000000001")})
  assert [origin for _, origin in client.calls] == ["bulk"]


def test_reports_rows_in_chunks_of_at_most_500_with_origin_live():
  offers = {f"B{i:09d}": in_stock(f"B{i:09d}") for i in range(1203)}
  offers["B999999999"] = missing("B999999999")
  offers["B999999998"] = no_offers("B999999998")
  client = FakeClient()
  stats = SourceOfferReporter(client, origin="live").report("us", offers)

  assert [len(rows) for rows, _ in client.calls] == [500, 500, 204]
  assert {origin for _, origin in client.calls} == {"live"}
  assert stats == {"fetched": 1205, "reported": 1204, "recorded": 1204, "events": 3, "ignored": 3}
  last = client.calls[-1][0][-1]
  assert (last["source_product_id"], last["availability"], "price" in last) == ("B999999998", "oos", False)
  first = client.calls[0][0][0]
  assert first["source"] == "AMZ_US" and first["availability"] == "in_stock" and first["price"] == 10.0
  # One report time for the whole batch.
  assert len({row["offered_at"] for rows, _ in client.calls for row in rows}) == 1


def test_chunk_size_is_capped_at_500():
  assert SourceOfferReporter(FakeClient(), chunk_size=2000).chunk_size == 500
  client = FakeClient()
  SourceOfferReporter(client, chunk_size=2).report("de", {a: in_stock(a) for a in ["B1", "B2", "B3"]})
  assert [len(rows) for rows, _ in client.calls] == [2, 1]


def test_nothing_to_report_makes_no_call():
  client = FakeClient()
  stats = SourceOfferReporter(client).report("us", {"B1": missing("B1")})
  assert client.calls == [] and stats["reported"] == 0
  assert SourceOfferReporter(client).report("us", None)["fetched"] == 0


def test_client_error_is_logged_captured_and_swallowed(monkeypatch, caplog):
  captured = []
  monkeypatch.setattr(source_offers, "sentry_sdk", type("S", (), {"capture_exception": staticmethod(captured.append)}))
  client = FakeClient(fail_on_call=1)
  offers = {f"B{i:09d}": in_stock(f"B{i:09d}") for i in range(600)}

  assert SourceOfferReporter(client).report("us", offers) is None
  assert len(client.calls) == 1  # stops at the first failed chunk
  assert isinstance(captured[0], EmProductsApiError)
  assert "SourceOfferReportFailed" in caplog.text


def test_pauses_after_a_failure_then_reports_again(monkeypatch):
  monkeypatch.setattr(source_offers, "sentry_sdk", None)
  now = [100.0]
  client = FakeClient(fail_on_call=1)
  reporter = SourceOfferReporter(client, pause_seconds=60, clock=lambda: now[0])
  offers = {"B1": in_stock("B1")}

  assert reporter.report("us", offers) is None  # fails, pauses until 160
  now[0] = 159.0
  assert reporter.report("us", offers) is None
  assert len(client.calls) == 1  # skipped without calling em-products
  now[0] = 160.0
  assert reporter.report("us", offers)["recorded"] == 1
  assert len(client.calls) == 2


def test_swallows_errors_without_sentry(monkeypatch):
  monkeypatch.setattr(source_offers, "sentry_sdk", None)

  class Broken:
    def report_source_offers(self, offers, origin="bulk"):
      raise RuntimeError("boom")

  assert SourceOfferReporter(Broken()).report("us", {"B1": in_stock("B1")}) is None


def test_bad_entry_is_skipped_not_fatal(monkeypatch):
  real = source_offers.summarize

  def flaky(marketplace, asin, item, offered_at=None):
    if asin == "B2":
      raise KeyError("odd")
    return real(marketplace, asin, item, offered_at=offered_at)

  monkeypatch.setattr(source_offers, "summarize", flaky)
  client = FakeClient()
  SourceOfferReporter(client).report("us", {a: in_stock(a) for a in ["B1", "B2", "B3"]})
  assert [row["source_product_id"] for row in client.calls[0][0]] == ["B1", "B3"]


class Response:
  def __init__(self, status_code, body):
    self.status_code = status_code
    self.ok = 200 <= status_code < 400
    self._body = body
    self.content = b"x"
    self.text = str(body)

  def json(self):
    return self._body


class Session:
  def __init__(self, response):
    self.response = response
    self.headers = {}
    self.calls = []

  def request(self, method, url, **kwargs):
    self.calls.append((method, url, kwargs))
    return self.response

  def mount(self, *args):
    pass


def test_client_report_source_offers_posts_origin_and_offers():
  session = Session(Response(200, {"status": "succeed", "data": {"recorded": 1, "events": 0, "ignored": []}}))
  client = Client(base_url="https://products.test/", token="t", session=session, retry_enabled=False)
  rows = [{"source": "AMZ_US", "source_product_id": "B1", "availability": "oos"}]

  assert client.report_source_offers(rows) == {"recorded": 1, "events": 0, "ignored": []}
  method, url, kwargs = session.calls[0]
  assert (method, url) == ("POST", "https://products.test" + SOURCE_OFFERS_PATH)
  assert kwargs["json"] == {"origin": "bulk", "offers": rows}


def test_client_report_source_offers_limits():
  session = Session(Response(200, {}))
  client = Client(base_url="https://products.test", session=session, retry_enabled=False)
  assert client.report_source_offers([]) == {"recorded": 0, "events": 0, "ignored": []}
  with pytest.raises(ValueError):
    client.report_source_offers([{}] * (MAX_SOURCE_OFFERS + 1))
  assert session.calls == []

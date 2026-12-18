from __future__ import annotations

import datetime as dt

import pytest

from em_tasks.live_offers.em_products_api import Client, EmProductsApiError
from em_tasks.live_offers.models import IN_STOCK, OfferCheck, OfferCheckResult
from tests.live_offers.conftest import FakeResponse


def test_payload_drops_empty_fields_and_truncates_error():
  result = OfferCheckResult(
    id=5,
    availability=IN_STOCK,
    price=12.5,
    currency="USD",
    error="x" * 900,
    checked_at=dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc),
  )
  payload = result.to_payload()
  assert payload["checked_at"] == "2026-12-07T12:00:00Z"
  assert "shipping_price" not in payload and "result" not in payload
  assert len(payload["error"]) == 500


def test_bad_availability_rejected():
  with pytest.raises(ValueError):
    OfferCheckResult(id=1, availability="sold_out")


def test_claim_row_normalized():
  check = OfferCheck.from_claim(
    {
      "id": "7",
      "provider": "spapi",
      "marketplace": "jp",
      "source_product_id": " 4824800811 ",
      "attempts": None,
    }
  )
  assert (check.id, check.marketplace, check.source_product_id, check.attempts) == (
    7,
    "JP",
    "4824800811",
    0,
  )


def client_with(fake_session):
  return Client(
    base_url="https://products.example/",
    token="tok",
    session=fake_session,
    retry_enabled=False,
  )


def test_claim_offer_checks(fake_session):
  fake_session.add(
    "POST",
    "/api/v1/offer_checks/claim",
    FakeResponse(
      200,
      {
        "status": "succeed",
        "data": {
          "checks": [
            {
              "id": 1,
              "provider": "spapi",
              "marketplace": "US",
              "source": "AMZ_US",
              "source_product_id": "B000000001",
              "attempts": 1,
            },
          ]
        },
      },
    ),
  )
  rows = client_with(fake_session).claim_offer_checks(
    ["spapi"], marketplaces=["us", "ca"], limit=20, worker="w1"
  )
  assert rows[0]["id"] == 1
  call = fake_session.calls[0]
  assert call["url"] == "https://products.example/api/v1/offer_checks/claim"
  assert call["json"] == {
    "providers": ["spapi"],
    "limit": 20,
    "marketplaces": ["US", "CA"],
    "worker": "w1",
  }
  assert fake_session.headers["Authorization"] == "Bearer tok"


def test_submit_offer_check_results(fake_session):
  fake_session.add(
    "POST",
    "/api/v1/offer_checks/results",
    FakeResponse(200, {"status": "succeed", "data": {"updated": 1, "ignored": [9]}}),
  )
  data = client_with(fake_session).submit_offer_check_results(
    [{"id": 1, "availability": "oos"}]
  )
  assert data == {"updated": 1, "ignored": [9]}
  assert fake_session.calls[0]["json"] == {
    "results": [{"id": 1, "availability": "oos"}]
  }


def test_submit_nothing_makes_no_call(fake_session):
  assert client_with(fake_session).submit_offer_check_results([]) == {
    "updated": 0,
    "ignored": [],
  }
  assert fake_session.calls == []


def test_failed_envelope_raises(fake_session):
  fake_session.add(
    "POST",
    "/api/v1/offer_checks/claim",
    FakeResponse(422, {"status": "failed", "error": "bad provider"}),
  )
  with pytest.raises(EmProductsApiError, match="bad provider"):
    client_with(fake_session).claim_offer_checks(["nope"])


def test_claim_offer_checks_with_lease(fake_session):
  fake_session.add(
    "POST",
    "/api/v1/offer_checks/claim",
    FakeResponse(200, {"status": "succeed", "data": {"checks": []}}),
  )
  client_with(fake_session).claim_offer_checks(
    ["spapi"], marketplaces=["de"], limit=40, lease_seconds=600
  )
  assert fake_session.calls[0]["json"] == {
    "providers": ["spapi"],
    "limit": 40,
    "marketplaces": ["DE"],
    "lease_seconds": 600,
  }


def test_claim_catalog_fetches(fake_session):
  row = {
    "id": 3,
    "provider": "spapi",
    "marketplace": "DE",
    "source": "AMZ_DE",
    "source_product_id": "B000000003",
    "attempts": 1,
  }
  fake_session.add(
    "POST",
    "/api/v1/catalog_fetches/claim",
    FakeResponse(200, {"status": "succeed", "data": {"fetches": [row]}}),
  )
  rows = client_with(fake_session).claim_catalog_fetches(
    marketplaces=["de"], limit=60, worker="d1", lease_seconds=1800
  )
  assert rows == [row]
  call = fake_session.calls[0]
  assert call["url"] == "https://products.example/api/v1/catalog_fetches/claim"
  assert call["json"] == {
    "limit": 60,
    "marketplaces": ["DE"],
    "worker": "d1",
    "lease_seconds": 1800,
  }


def test_submit_catalog_fetch_results(fake_session):
  fake_session.add(
    "POST",
    "/api/v1/catalog_fetches/results",
    FakeResponse(200, {"status": "succeed", "data": {"updated": 1, "ignored": []}}),
  )
  client = client_with(fake_session)
  payload = [{"id": 3, "outcome": "fetched", "has_weight": True}]
  assert client.submit_catalog_fetch_results(payload) == {"updated": 1, "ignored": []}
  assert fake_session.calls[0]["json"] == {"results": payload}
  assert client.submit_catalog_fetch_results([]) == {"updated": 0, "ignored": []}
  with pytest.raises(ValueError):
    client.submit_catalog_fetch_results([{"id": i} for i in range(501)])

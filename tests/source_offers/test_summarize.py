"""summarize(): one report row per entry of Spapi.get_item_offers_batch's dict.

Items are shaped like dropshipping ``SpItemOfferBatchConverter.convert`` output
(plus the default fill of ``get_item_offers_batch``); ``summary`` holds the
SP-API Summary dict where a converter passes it through, else ``''``.
"""

from __future__ import annotations

from datetime import datetime

from em_tasks.source_offers import summarize

AT = "2026-12-10T20:00:00+00:00"


def offer(price, buy_box=False, currency="USD", condition="New"):
  return {
    "asin": "B000000001",
    "country": "us",
    "condition": condition,
    "currency": currency,
    "product_price": price,
    "shipping_price": 0.0,
    "price": price,
    "is_buybox_winner": buy_box,
    "type": "SpItemOffer",
  }


def item(offers=(), summary="", errors=None, asin="B000000001"):
  out = {"asin": asin, "offers": list(offers), "summary": summary, "time": "2026-12-10T19:59:00"}
  if errors is not None:
    out["errors"] = errors
  return out


def money(amount, currency="USD"):
  return {"CurrencyCode": currency, "Amount": amount}


def test_offers_use_buy_box_winner_landed_price():
  row = summarize("us", "b000000001", item([offer(9.5), offer(12.345, buy_box=True)]), offered_at=AT)
  assert row == {
    "source": "AMZ_US",
    "source_product_id": "B000000001",
    "availability": "in_stock",
    "price": 12.35,
    "currency": "USD",
    "offered_at": AT,
  }


def test_offers_without_buy_box_use_the_lowest_landed_price_and_its_currency():
  row = summarize("de", "B000000001", item([offer(20.0, currency="EUR"), offer(18.4, currency="EUR")]), offered_at=AT)
  assert (row["source"], row["availability"], row["price"], row["currency"]) == ("AMZ_DE", "in_stock", 18.4, "EUR")
  assert isinstance(row["price"], float)


def test_offers_without_a_numeric_price_are_in_stock_without_price():
  row = summarize("us", "B000000001", item([{"price": None, "currency": "USD"}]), offered_at=AT)
  assert row["availability"] == "in_stock"
  assert "price" not in row and row["currency"] is None


def test_missing_item_is_skipped_never_oos():
  # get_item_offers_batch fills ASINs missing from the response with this.
  default_fill = {"asin": "B000000001", "offers": [], "summary": "", "time": "x", "missing": True}
  assert summarize("us", "B000000001", default_fill) is None
  assert summarize("us", "B000000001", {**item([], summary={"TotalOfferCount": 0}), "missing": True}) is None


def test_no_offers_and_no_summary_dict_is_oos():
  # Today's converter always sets summary '': the ASIN came back with status
  # OK and no New offers.
  expected = {
    "source": "AMZ_US",
    "source_product_id": "B000000001",
    "availability": "oos",
    "currency": None,
    "offered_at": AT,
  }
  assert summarize("us", "B000000001", item([], summary=""), offered_at=AT) == expected
  assert summarize("us", "B000000001", item([], summary=None), offered_at=AT) == expected
  assert summarize("us", "B000000001", {"asin": "B000000001", "offers": [], "time": "x"}, offered_at=AT) == expected


def test_summary_with_offers_count_but_no_offer_rows_is_in_stock_at_buy_box_price():
  summary = {
    "TotalOfferCount": 3,
    "BuyBoxPrices": [
      {"condition": "Used", "LandedPrice": money(5.0)},
      {"condition": "New", "LandedPrice": money(14.99)},
    ],
    "LowestPrices": [{"condition": "new", "LandedPrice": money(11.0)}],
  }
  row = summarize("us", "B000000001", item([], summary=summary), offered_at=AT)
  assert (row["availability"], row["price"], row["currency"]) == ("in_stock", 14.99, "USD")


def test_summary_without_new_buy_box_uses_the_lowest_new_landed_price():
  summary = {
    "TotalOfferCount": 2,
    "BuyBoxPrices": [{"condition": "used", "LandedPrice": money(5.0)}],
    "LowestPrices": [
      {"condition": "new", "fulfillmentChannel": "Amazon", "LandedPrice": money(13.0, "GBP")},
      {"condition": "new", "fulfillmentChannel": "Merchant", "LandedPrice": money(12.5, "GBP")},
      {"condition": "used", "LandedPrice": money(3.0, "GBP")},
    ],
  }
  row = summarize("uk", "B000000001", item([], summary=summary), offered_at=AT)
  assert (row["source"], row["price"], row["currency"]) == ("AMZ_UK", 12.5, "GBP")


def test_summary_with_offers_count_and_no_new_price_is_in_stock_without_price():
  summary = {"TotalOfferCount": 1, "LowestPrices": [{"condition": "used", "LandedPrice": money(3.0)}]}
  row = summarize("us", "B000000001", item([], summary=summary), offered_at=AT)
  assert row["availability"] == "in_stock" and "price" not in row and row["currency"] is None


def test_summary_with_zero_offers_is_oos_without_price():
  row = summarize("us", "B000000001", item([], summary={"TotalOfferCount": 0}), offered_at=AT)
  assert row == {
    "source": "AMZ_US",
    "source_product_id": "B000000001",
    "availability": "oos",
    "currency": None,
    "offered_at": AT,
  }


def test_summary_without_offer_count_is_skipped():
  assert summarize("us", "B000000001", item([], summary={})) is None


def test_invalid_asin_error_is_ended():
  errors = [{"code": "InvalidInput", "message": "B000000001 is an invalid ASIN", "details": ""}]
  row = summarize("us", "B000000001", item(errors=errors), offered_at=AT)
  assert row["availability"] == "ended" and "price" not in row


def test_asin_in_error_code_or_not_found_is_ended():
  assert summarize("us", "B1", item(errors=[{"code": "InvalidASIN", "message": "x"}]))["availability"] == "ended"
  assert summarize("us", "B1", item(errors=[{"code": "NOT_FOUND", "message": "Item not found"}]))["availability"] == "ended"


def test_other_errors_are_skipped():
  throttled = [{"code": "QuotaExceeded", "message": "You exceeded your quota for the requested resource."}]
  assert summarize("us", "B1", item(errors=throttled)) is None
  assert summarize("us", "B1", item(errors=[{"code": "InternalFailure", "message": "We encountered an internal error."}])) is None


def test_error_rule_applies_before_missing():
  errors = [{"code": "InvalidInput", "message": "B1 is an invalid ASIN"}]
  assert summarize("us", "B1", {**item(errors=errors), "missing": True})["availability"] == "ended"


def test_error_is_checked_before_offers():
  # The converter sets errors with an empty offer list; errors win either way.
  errors = [{"code": "InternalFailure", "message": "retry"}]
  assert summarize("us", "B1", item([offer(9.0)], errors=errors)) is None


def test_whole_response_as_errors_without_asin_is_skipped():
  # Converter branch for a response without MarketplaceId / ItemCondition.
  response = {"status": {"statusCode": 500}, "body": {}, "request": {"Asin": "B1"}}
  assert summarize("us", "B1", item(errors=response)) is None


def test_offered_at_defaults_to_now_in_utc():
  row = summarize("us", "B1", item([offer(9.0)]))
  parsed = datetime.fromisoformat(row["offered_at"])
  assert parsed.utcoffset().total_seconds() == 0


def test_non_dict_item_is_skipped():
  assert summarize("us", "B1", None) is None
  assert summarize("us", "B1", "") is None

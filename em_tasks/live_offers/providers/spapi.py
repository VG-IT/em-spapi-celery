"""Amazon SP-API provider: getItemOffersBatch, up to 20 ASINs per request.

Reads the raw batch responses instead of em_tasks.spapi.Spapi's converted
offers, because the converter fills ASINs missing from a response with an
empty offer list, which would read as out of stock. Each item response here
carries its own status, so a missing or failed ASIN stays ``unknown``.

Must run on the SP-API server (the credentials only work there).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable, Mapping, Sequence

from em_tasks.live_offers.models import (
  ENDED,
  IN_STOCK,
  OOS,
  OfferCheck,
  OfferCheckResult,
  ProviderAuthError,
  ProviderThrottled,
)
from em_tasks.live_offers.providers.base import OfferProvider

BATCH_SIZE = 20
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
ITEM_PATH = "/products/pricing/v0/items/{}/offers"

# Same ids as em_tasks.spapi.marketplaceIdList; repeated so this module does
# not import sp_api / dropshipping at import time.
MARKETPLACE_IDS = {
  "US": "ATVPDKIKX0DER",
  "CA": "A2EUQ1WTGCTBG2",
  "MX": "A1AM78C64UM0Y8",
  "BR": "A2Q3Y263D00KWC",
  "UK": "A1F83G8C2ARO7P",
  "DE": "A1PA6795UKMFR9",
  "ES": "A1RKKUPIHCS9HS",
  "FR": "A13V1IB3VIYZZH",
  "IT": "APJ6JRA9NG5V4",
  "BE": "AMEN7PMS3EDWL",
  "NL": "A1805IZSGTT6HS",
  "SE": "A2NODRKZP88ZB9",
  "ZA": "AE08WJ6YKNBMC",
  "PL": "A1C3SOZRARQ6R3",
  "EG": "ARBP9OOSHTCHU",
  "TR": "A33AVAJ2PDY3EV",
  "SA": "A17E79C6D8DWNP",
  "AE": "A2VIGQ35RCS4UG",
  "IN": "A21TJRUUN4KGV",
  "SG": "A19VAU5U5O7RUS",
  "AU": "A39IBJ37TRP1C6",
  "JP": "A1VC38T7YXB528",
}


def _status_code(error: Exception) -> int | None:
  code = getattr(error, "code", None)
  try:
    return int(code) if code is not None else None
  except (TypeError, ValueError):
    return None


def _message(error: Any) -> str:
  message = getattr(error, "message", None)
  return str(message if message is not None else error)


def _amount(money: Any) -> float | None:
  if not isinstance(money, Mapping) or money.get("Amount") is None:
    return None
  try:
    return round(float(money["Amount"]), 2)
  except (TypeError, ValueError):
    return None


def _currency(*moneys: Any) -> str | None:
  for money in moneys:
    if isinstance(money, Mapping) and money.get("CurrencyCode"):
      return str(money["CurrencyCode"])
  return None


class SpapiOfferProvider(OfferProvider):
  name = "spapi"

  def __init__(
    self,
    products_api_factory: Callable[[str], Any],
    condition: str = "New",
    throttle_retry_sleep: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
  ):
    """``products_api_factory(marketplace)`` returns an object with
    ``get_item_offers_batch(requests)`` (python-amazon-sp-api Products),
    e.g. ``em_tasks.spapi.Spapi(credentials).get_products_api``.
    """
    super().__init__()
    self.products_api_factory = products_api_factory
    self.condition = condition
    self.throttle_retry_sleep = throttle_retry_sleep
    self.sleep = sleep

  def check(
    self, marketplace: str, checks: Sequence[OfferCheck]
  ) -> list[OfferCheckResult]:
    marketplace = marketplace.upper()
    if marketplace not in MARKETPLACE_IDS:
      return [
        OfferCheckResult.unknown(c.id, f"unsupported marketplace {marketplace}")
        for c in checks
      ]

    results: list[OfferCheckResult] = []
    valid: list[OfferCheck] = []
    for check in checks:
      if ASIN_RE.match(check.source_product_id.upper()):
        valid.append(check)
      else:
        results.append(
          OfferCheckResult.unknown(
            check.id, f"malformed ASIN {check.source_product_id!r}"
          )
        )

    for start in range(0, len(valid), BATCH_SIZE):
      results.extend(self._check_batch(marketplace, valid[start : start + BATCH_SIZE]))
    return results

  def _check_batch(
    self, marketplace: str, checks: Sequence[OfferCheck]
  ) -> list[OfferCheckResult]:
    try:
      responses = self._request(
        marketplace, [c.source_product_id.upper() for c in checks]
      )
    except _InvalidAsin as error:
      # One bad ASIN fails the whole request: split until it is isolated
      # (as on repricer-live-check-fixes), instead of one call per ASIN.
      if len(checks) > 1:
        mid = len(checks) // 2
        return self._check_batch(marketplace, checks[:mid]) + self._check_batch(
          marketplace, checks[mid:]
        )
      return [
        OfferCheckResult(
          id=checks[0].id,
          availability=ENDED,
          error=str(error),
          result={"reason": "invalid_asin"},
        )
      ]

    by_asin: dict[str, Mapping[str, Any]] = {}
    for index, item in enumerate(responses):
      asin = self._response_asin(item)
      if asin is None and index < len(checks):
        asin = checks[index].source_product_id.upper()
      if asin:
        by_asin[asin] = item

    results = []
    for check in checks:
      item = by_asin.get(check.source_product_id.upper())
      if item is None:
        results.append(
          OfferCheckResult.unknown(check.id, "ASIN missing from batch response")
        )
      else:
        results.append(self.parse_item(check.id, item))
    return results

  def _request(self, marketplace: str, asins: Sequence[str]) -> list[Mapping[str, Any]]:
    requests = [
      {
        "uri": ITEM_PATH.format(asin),
        "method": "GET",
        "MarketplaceId": MARKETPLACE_IDS[marketplace],
        "ItemCondition": self.condition,
      }
      for asin in asins
    ]
    api = self.products_api_factory(marketplace)
    for attempt in (1, 2):
      self.requests_made += 1
      try:
        response = api.get_item_offers_batch(requests)
        break
      except Exception as error:  # sp_api exceptions carry .code
        code = _status_code(error)
        message = _message(error)
        if code == 403:
          raise ProviderAuthError(f"SP-API forbidden: {message}") from error
        if code == 400 and "asin" in message.lower():
          raise _InvalidAsin(message) from error
        if code == 429:
          if attempt == 1:
            self.sleep(self.throttle_retry_sleep)
            continue
          raise ProviderThrottled(f"SP-API throttled: {message}") from error
        raise
    payload = getattr(response, "payload", response)
    if isinstance(payload, Mapping):
      payload = payload.get("responses", [])
    return list(payload or [])

  @staticmethod
  def _response_asin(item: Mapping[str, Any]) -> str | None:
    request = item.get("request") or {}
    asin = request.get("Asin") or request.get("ASIN")
    if not asin:
      body_payload = (item.get("body") or {}).get("payload") or {}
      asin = body_payload.get("ASIN") or (body_payload.get("Identifier") or {}).get(
        "ASIN"
      )
    return str(asin).upper() if asin else None

  @classmethod
  def parse_item(cls, check_id: int, item: Mapping[str, Any]) -> OfferCheckResult:
    status = (item.get("status") or {}).get("statusCode")
    body = item.get("body") or {}
    errors = body.get("errors") or []
    error_text = "; ".join(
      f"{e.get('code')}: {e.get('message')}" for e in errors if isinstance(e, Mapping)
    )

    if status in (400, 404):
      if status == 404 or "asin" in error_text.lower():
        return OfferCheckResult(
          id=check_id,
          availability=ENDED,
          error=error_text or f"HTTP {status}",
          result={"reason": "invalid_asin" if status == 400 else "not_found"},
        )
      return OfferCheckResult.unknown(check_id, error_text or f"HTTP {status}")
    if status == 429:
      return OfferCheckResult.released(check_id, error_text or "HTTP 429")
    if status != 200:
      return OfferCheckResult.unknown(check_id, error_text or f"HTTP {status}")

    payload = body.get("payload") or {}
    summary = payload.get("Summary") or {}
    offers = [o for o in (payload.get("Offers") or []) if isinstance(o, Mapping)]
    total = summary.get("TotalOfferCount")
    offer_count = int(total) if isinstance(total, (int, float)) else len(offers)

    extras: dict[str, Any] = {"status": payload.get("status")}
    if offer_count <= 0 and not offers:
      return OfferCheckResult(
        id=check_id, availability=OOS, offer_count=0, result=extras
      )

    price, shipping, currency, source = cls._price(summary, offers)
    winner = next((o for o in offers if o.get("IsBuyBoxWinner")), None)
    chosen = winner or (min(offers, key=cls._landed) if offers else None)
    if chosen:
      prime = chosen.get("PrimeInformation") or {}
      shipping_time = chosen.get("ShippingTime") or {}
      extras.update(
        {
          "price_source": source,
          "seller_id": chosen.get("SellerId"),
          "buy_box_winner": bool(chosen.get("IsBuyBoxWinner")),
          "is_fba": chosen.get("IsFulfilledByAmazon"),
          "is_prime": prime.get("IsPrime"),
          "availability_type": shipping_time.get("availabilityType"),
          "max_shipping_hours": shipping_time.get("maximumHours"),
          "ships_from": (chosen.get("ShipsFrom") or {}).get("Country"),
        }
      )
    else:
      extras["price_source"] = source
    extras = {k: v for k, v in extras.items() if v is not None}
    return OfferCheckResult(
      id=check_id,
      availability=IN_STOCK,
      price=price,
      shipping_price=shipping,
      currency=currency,
      offer_count=offer_count,
      result=extras,
    )

  @staticmethod
  def _landed(offer: Mapping[str, Any]) -> float:
    listing = _amount(offer.get("ListingPrice"))
    if listing is None:
      return float("inf")
    return listing + (_amount(offer.get("Shipping")) or 0.0)

  @classmethod
  def _price(cls, summary: Mapping[str, Any], offers: Sequence[Mapping[str, Any]]):
    """Buy box landed price, else the lowest landed price among the offers,
    else the summary's lowest New price. Returns (price, shipping, currency, source)."""
    for buy_box in summary.get("BuyBoxPrices") or []:
      if str(buy_box.get("condition", "")).lower() != "new":
        continue
      landed = _amount(buy_box.get("LandedPrice"))
      if landed is not None:
        return (
          landed,
          _amount(buy_box.get("Shipping")),
          _currency(buy_box.get("LandedPrice"), buy_box.get("ListingPrice")),
          "buy_box",
        )
    priced = [o for o in offers if _amount(o.get("ListingPrice")) is not None]
    if priced:
      best = min(priced, key=cls._landed)
      return (
        round(cls._landed(best), 2),
        _amount(best.get("Shipping")),
        _currency(best.get("ListingPrice")),
        "lowest_offer",
      )
    lowest = [
      p
      for p in summary.get("LowestPrices") or []
      if str(p.get("condition", "")).lower() == "new"
      and _amount(p.get("LandedPrice")) is not None
    ]
    if lowest:
      best = min(lowest, key=lambda p: _amount(p.get("LandedPrice")))
      return (
        _amount(best.get("LandedPrice")),
        _amount(best.get("Shipping")),
        _currency(best.get("LandedPrice")),
        "summary_lowest",
      )
    return None, None, None, None


class _InvalidAsin(Exception):
  pass

"""Amazon SP-API provider: getItemOffers, one ASIN per request.

Live checks never use getItemOffersBatch. getItemOffers allows 0.5 requests
per second with a burst of 1: requests wait for ``GET_ITEM_OFFERS_PACER``, one
per process, which other getItemOffers callers of the process (the
single-ASIN refresh of em-spapi-celery) share. Each check gets its own
answer, handed to ``on_result`` as soon as it is known. A failed fetch
(throttled, HTTP error, network error) is released, back to em-products to
be queued again; it never reads as out of stock. Only a row that can never
be fetched (malformed ASIN, unsupported marketplace) is ``unknown``.

Must run on the SP-API server (the credentials only work there).
"""

from __future__ import annotations

import re
import threading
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
from em_tasks.live_offers.providers.base import OfferProvider, ResultCallback

MIN_INTERVAL = 2.0  # getItemOffers: 0.5 requests per second, burst 1
ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")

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


class RequestPacer:
  """Keeps the requests of one process at least ``min_interval`` seconds
  apart."""

  def __init__(
    self,
    min_interval: float = MIN_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
  ):
    self.min_interval = min_interval
    self.sleep = sleep
    self.clock = clock
    self._last: float | None = None
    self._lock = threading.Lock()

  def wait(self) -> None:
    with self._lock:
      if self._last is not None:
        wait = self.min_interval - (self.clock() - self._last)
        if wait > 0:
          self.sleep(wait)
      self._last = self.clock()


# Shared by every getItemOffers caller of the process.
GET_ITEM_OFFERS_PACER = RequestPacer()


def _status_code(error: Exception) -> int | None:
  code = getattr(error, "code", None)
  try:
    return int(code) if code is not None else None
  except (TypeError, ValueError):
    return None


def _message(error: Any) -> str:
  message = getattr(error, "message", None)
  return str(message if message is not None else error)


def _errors(error: Exception) -> list[Mapping[str, Any]]:
  """The error list of an sp_api exception (``.error``), else its message."""
  errors = getattr(error, "error", None)
  if isinstance(errors, list) and all(isinstance(e, Mapping) for e in errors):
    return errors
  return [{"code": _status_code(error), "message": _message(error)}]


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
    pacer: RequestPacer | None = None,
    recorder: Any = None,
  ):
    """``products_api_factory(marketplace)`` returns an object with
    ``get_item_offers(asin, item_condition, MarketplaceId=...)``
    (python-amazon-sp-api Products), e.g.
    ``em_tasks.spapi.Spapi(credentials).get_products_api``.
    ``recorder`` (em_tasks.live_offers.recorder.OfferRecorder) reads the
    offer list for the result, and saves each answer to the offer index
    after ``on_result`` had it.
    """
    super().__init__()
    self.products_api_factory = products_api_factory
    self.condition = condition
    self.throttle_retry_sleep = throttle_retry_sleep
    self.sleep = sleep
    self.pacer = pacer or GET_ITEM_OFFERS_PACER
    self.recorder = recorder

  def check(
    self,
    marketplace: str,
    checks: Sequence[OfferCheck],
    on_result: ResultCallback = None,
  ) -> list[OfferCheckResult]:
    marketplace = marketplace.upper()
    results: list[OfferCheckResult] = []
    if marketplace not in MARKETPLACE_IDS:
      for c in checks:
        self._emit(
          results,
          OfferCheckResult.unknown(c.id, f"unsupported marketplace {marketplace}"),
          on_result,
        )
      return results

    api = None
    for index, check in enumerate(checks):
      asin = check.source_product_id.upper()
      if not ASIN_RE.match(asin):
        self._emit(
          results,
          OfferCheckResult.unknown(
            check.id, f"malformed ASIN {check.source_product_id!r}"
          ),
          on_result,
        )
        continue
      if api is None:
        api = self.products_api_factory(marketplace)
      row = None
      try:
        result, row = self._check_one(api, marketplace, check.id, asin)
      except ProviderAuthError:
        raise
      except ProviderThrottled as error:
        # Stop calling for this task: this and the remaining rows go back
        # to pending; the results already reported stay.
        for c in checks[index:]:
          self._emit(results, OfferCheckResult.released(c.id, str(error)), on_result)
        break
      except Exception as error:  # network and other failures: queued again
        result = OfferCheckResult.released(
          check.id, f"{type(error).__name__}: {error}"
        )
      self._emit(results, result, on_result)
      if row is not None:  # last: a slow index must not hold the result up
        self.recorder.save(marketplace, asin, row)
    return results

  def _check_one(
    self, api: Any, marketplace: str, check_id: int, asin: str
  ) -> tuple[OfferCheckResult, dict[str, Any] | None]:
    """The result and the row to save to the offer index (None: nothing to
    save)."""
    for attempt in (1, 2):
      self.pacer.wait()
      self.requests_made += 1
      try:
        response = api.get_item_offers(
          asin, self.condition, MarketplaceId=MARKETPLACE_IDS[marketplace]
        )
        break
      except Exception as error:  # sp_api exceptions carry .code
        code = _status_code(error)
        message = _message(error)
        if code == 403:
          raise ProviderAuthError(f"SP-API forbidden: {message}") from error
        if code == 429:
          if attempt == 1:
            self.sleep(self.throttle_retry_sleep)
            continue
          raise ProviderThrottled(f"SP-API throttled: {message}") from error
        if code is None:
          if type(error).__name__ == "AuthorizationError":  # LWA token refused
            raise ProviderAuthError(f"SP-API authorization: {message}") from error
          raise
        # Same reading as an item status of a batch response.
        errors = _errors(error)
        result = self.parse_item(
          check_id, {"status": {"statusCode": code}, "body": {"errors": errors}}
        )
        return result, self._read_offers(marketplace, asin, result, errors=errors)
    payload = getattr(response, "payload", response)
    result = self.parse_item(
      check_id, {"status": {"statusCode": 200}, "body": {"payload": payload}}
    )
    return result, self._read_offers(marketplace, asin, result, payload=payload)

  def _read_offers(
    self, marketplace: str, asin: str, result: OfferCheckResult, payload=None, errors=None
  ) -> dict[str, Any] | None:
    """Sets ``result.offers`` and returns the row they come from. Only settled
    answers: a failed fetch says nothing about the offers."""
    if self.recorder is None or result.availability not in (IN_STOCK, OOS, ENDED):
      return None
    row = self.recorder.read(marketplace, asin, payload, errors)
    if row is not None:
      result.offers = self.recorder.offers(row)
    return row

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
      return OfferCheckResult.released(check_id, error_text or f"HTTP {status}")
    if status != 200:
      # A failed fetch: back to em-products, queued again.
      return OfferCheckResult.released(check_id, error_text or f"HTTP {status}")

    payload = body.get("payload")
    if not isinstance(payload, Mapping) or not (
      "Summary" in payload or "Offers" in payload
    ):
      # A 200 without an offer summary says nothing about stock.
      return OfferCheckResult.released(check_id, "getItemOffers returned no offer data")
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

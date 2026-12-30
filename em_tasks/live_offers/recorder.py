"""Keeps what a live check found in the offer index and in the check result.

The bulk repricer prices products from the ``lowest_offer_listings`` index;
em-products prices them from the offer list in the check result. Both get the
same offers here, in the shape of a refresh.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger("em_tasks.live_offers")

OFFER_TYPE = "lowest_offer_listings"
CONDITION = "new"
# After a failed save, save nothing for this long: every attempt may block the
# worker for seconds, and the checks waiting behind it matter more.
PAUSE_AFTER_FAILURE_SECONDS = 60.0
# What em-products (SourcePricing) picks and prices an offer from; the last two
# are only kept there, to study the offers it refuses.
FIELDS = (
  "price",
  "product_price",
  "shipping_price",
  "currency",
  "subcondition",
  "fba",
  "domestic",
  "ships_from",
  "rating",
  "feedback",
  "shipping_time",
  "seller_id",
  "is_buybox_winner",
  "is_featured_merchant",
  "prime_information",
)


class OfferRecorder:
  """``read`` and ``offers`` come before the check result is posted, ``save``
  after it. None of them raises: the check result counts without them."""

  def __init__(
    self,
    convert: Callable[..., Mapping[str, Any]],
    build_offer_service: Callable[[], Any],
    pause_seconds: float = PAUSE_AFTER_FAILURE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
  ):
    """``convert``: em_tasks.spapi.Spapi.convert_item_offers.
    ``build_offer_service()``: the ES offer service, built at the first save
    and again after a failed one."""
    self.convert = convert
    self.build_offer_service = build_offer_service
    self._offer_service: Any = None
    self.pause_seconds = pause_seconds
    self._clock = clock
    self._paused_until: float | None = None

  def read(
    self,
    marketplace: str,
    asin: str,
    payload: Mapping[str, Any] | None,
    errors: Sequence[Mapping[str, Any]] | None = None,
  ) -> dict[str, Any] | None:
    """The answer as a row of the offer index, None when it could not be read.
    ``payload`` None: the listing is gone, a row without offers and with the
    SP-API ``errors``, as from a batch refresh."""
    if payload is None:
      row = {"asin": asin, "offers": [], "summary": ""}
      if errors:
        row["errors"] = list(errors)
      return row
    try:
      return (self.convert(marketplace, asin, payload, CONDITION) or {}).get(asin)
    except Exception:
      logger.exception("[LiveOfferCheck] reading the offers of %s %s failed", marketplace, asin)
      return None

  @staticmethod
  def offers(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The offers of a row for the check result."""
    return [{k: o[k] for k in FIELDS if o.get(k) is not None} for o in row["offers"]]

  def save(self, marketplace: str, asin: str, row: Mapping[str, Any]) -> bool:
    """Writes the row to the offer index; False when it was not saved."""
    return self.save_all(marketplace, {asin: row})

  def save_all(self, marketplace: str, rows: Mapping[str, Mapping[str, Any]]) -> bool:
    """Writes the rows, by ASIN, in one request."""
    asins = ", ".join(rows)
    if self._paused_until is not None and self._clock() < self._paused_until:
      return False
    self._paused_until = None
    try:
      if self._offer_service is None:
        self._offer_service = self.build_offer_service()
      if self._offer_service.save_item_offers(
        OFFER_TYPE, dict(rows), marketplace.lower(), CONDITION
      ):
        return True
      logger.warning("[LiveOfferCheck] %s %s not saved to the offer index", marketplace, asins)
    except Exception:
      logger.exception("[LiveOfferCheck] saving %s %s to the offer index failed", marketplace, asins)
    logger.warning("[LiveOfferCheck] no saves to the offer index for %d seconds", self.pause_seconds)
    self._paused_until = self._clock() + self.pause_seconds
    # One refused login switches an EsService off for good: start anew.
    self._offer_service = None
    return False

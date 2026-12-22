"""Keeps what a live check found in the offer index and in the check result.

The bulk repricer prices products from the ``lowest_offer_listings`` index;
em-products prices them from the offer list in the check result. Both get the
same offers here, in the shape of a refresh.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

logger = logging.getLogger("em_tasks.live_offers")

OFFER_TYPE = "lowest_offer_listings"
CONDITION = "new"
# What em-products (SourcePricing) picks and prices an offer from.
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
)


class OfferRecorder:
  def __init__(
    self,
    convert: Callable[..., Mapping[str, Any]],
    offer_service: Callable[[], Any],
  ):
    """``convert``: em_tasks.spapi.Spapi.convert_item_offers.
    ``offer_service()``: the ES offer service (built on first use)."""
    self.convert = convert
    self.offer_service = offer_service

  def record(
    self, marketplace: str, asin: str, payload: Mapping[str, Any] | None
  ) -> list[dict[str, Any]] | None:
    """Saves the answer and returns its offers. ``payload`` None: the listing
    is gone, saved as an ASIN without offers. Never raises: the check result
    counts without this. Returns None when the answer could not be read."""
    try:
      row = self._row(marketplace, asin, payload)
    except Exception:
      logger.exception("[LiveOfferCheck] reading the offers of %s %s failed", marketplace, asin)
      return None
    if row is None:
      return None
    try:
      if not self.offer_service().save_item_offers(
        OFFER_TYPE, {asin: row}, marketplace.lower(), CONDITION
      ):
        logger.warning("[LiveOfferCheck] %s %s not saved to the offer index", marketplace, asin)
    except Exception:
      logger.exception("[LiveOfferCheck] saving %s %s to the offer index failed", marketplace, asin)
    return [{k: o[k] for k in FIELDS if o.get(k) is not None} for o in row["offers"]]

  def _row(self, marketplace, asin, payload):
    if payload is None:
      return {"asin": asin, "offers": [], "summary": ""}
    return (self.convert(marketplace, asin, payload, CONDITION) or {}).get(asin)

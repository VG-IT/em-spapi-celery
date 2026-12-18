"""Source offer reports: what an SP-API offer refresh saw, sent to em-products.

In em-spapi-celery only the single-ASIN refresh reports (origin ``live``);
bulk refreshes do not.

``SpapiUpdateItemOffersTask`` writes the fetched offers to Elasticsearch
(``lowest_offer_listings_<mp>_new``) and then hands the same dict to
``SourceOfferReporter.report``. Each fetched ASIN becomes one row for
em-products ``POST /api/v1/source_offers`` (contract: source offer events v1),
which keeps the latest state of each listing and records availability turns
and large price moves.

Rows are reported only when the response says something about the ASIN:

- ``errors``: ``ended`` when an error names the ASIN (invalid ASIN) or is
  NOT_FOUND; any other error (throttling, server error) is skipped.
- ``missing`` (set by ``Spapi.get_item_offers_batch`` on the entries it
  default-fills for ASINs absent from the response): skipped, never read as
  out of stock.
- offers: ``in_stock`` at the buy-box winner's landed price, else the lowest.
- no offers and an SP-API Summary dict: ``in_stock`` when ``TotalOfferCount``
  > 0 (price from the Summary), else ``oos``.
- no offers and no Summary dict: ``oos``. dropshipping
  ``SpItemOfferBatchConverter`` always sets ``summary`` to ``''``, so this is
  the normal case: SP-API returned the ASIN with status OK and no New offers,
  which the repricer already reads as no offer.

Reporting never raises: a failure is logged and sent to Sentry, and the ES
write it follows is already done.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

try:  # pragma: no cover - depends on the environment
  import sentry_sdk
except ImportError:  # pragma: no cover
  sentry_sdk = None

logger = logging.getLogger(__name__)

IN_STOCK = "in_stock"
OOS = "oos"
ENDED = "ended"

# em-products accepts bulk or live. The default stays "bulk" so a caller
# that names no origin (em-celery before it stopped reporting bulk refreshes)
# never labels a bulk refresh live; em-spapi-celery passes "live" for its
# single-ASIN refreshes.
ORIGIN = "bulk"
MAX_ROWS_PER_CALL = 500
# After a failed report, skip reports for this long, so an em-products outage
# costs one slow call per process per pause instead of one per task.
PAUSE_AFTER_FAILURE_SECONDS = 60.0


def summarize(
  marketplace: str, asin: str, item: Any, offered_at: str | None = None
) -> dict[str, Any] | None:
  """One report row for an entry of ``Spapi.get_item_offers_batch``'s dict,
  or None when the entry says nothing reliable about the listing.

  ``offered_at`` defaults to now (UTC, ISO 8601).
  """
  if not isinstance(item, Mapping):
    return None

  errors = item.get("errors")
  if errors:
    if not _listing_gone(errors):
      return None
    return _row(marketplace, asin, ENDED, None, None, offered_at)

  if item.get("missing"):
    # Default fill of an ASIN absent from the response: says nothing.
    return None

  offers = [o for o in (item.get("offers") or []) if isinstance(o, Mapping)]
  summary = item.get("summary")

  if offers:
    price, currency = _offers_price(offers)
    return _row(marketplace, asin, IN_STOCK, price, currency, offered_at)

  if not isinstance(summary, Mapping):
    # Returned with status OK and no New offers; the converter drops the
    # Summary (summary ''), so there is no offer count to read.
    return _row(marketplace, asin, OOS, None, None, offered_at)

  total = summary.get("TotalOfferCount")
  if not _is_number(total):
    # A summary without an offer count says nothing about stock.
    return None
  if float(total) > 0:
    price, currency = _summary_price(summary)
    return _row(marketplace, asin, IN_STOCK, price, currency, offered_at)
  return _row(marketplace, asin, OOS, None, None, offered_at)


class SourceOfferReporter:
  """Posts one summary row per fetched ASIN to em-products, in chunks of at
  most 500. ``client`` is an ``em_tasks.live_offers.em_products_api.Client``
  (anything with ``report_source_offers(rows, origin=...)``).

  After a failed report it skips reports for ``pause_seconds``: a report is a
  best-effort extra of the refresh and must not hold the worker up while
  em-products is down.
  """

  def __init__(
    self,
    client: Any,
    chunk_size: int = MAX_ROWS_PER_CALL,
    pause_seconds: float = PAUSE_AFTER_FAILURE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    origin: str = ORIGIN,
  ):
    self.client = client
    self.origin = origin
    self.chunk_size = max(1, min(int(chunk_size), MAX_ROWS_PER_CALL))
    self.pause_seconds = max(0.0, float(pause_seconds))
    self._clock = clock
    self._paused_until: float | None = None

  def report(
    self, marketplace: str, offers_dict: Mapping[str, Any] | None
  ) -> dict[str, int] | None:
    """Report ``offers_dict`` (ASIN -> item). Returns counts, or None when the
    report failed or was skipped after a recent failure (logged, never
    raised)."""
    try:
      if self._paused_until is not None:
        if self._clock() < self._paused_until:
          logger.debug("[SourceOfferReportPaused] %s", marketplace)
          return None
        self._paused_until = None
      rows = self.rows(marketplace, offers_dict)
      stats = {
        "fetched": len(offers_dict or {}),
        "reported": len(rows),
        "recorded": 0,
        "events": 0,
        "ignored": 0,
      }
      for start in range(0, len(rows), self.chunk_size):
        data = self.client.report_source_offers(
          rows[start : start + self.chunk_size], origin=self.origin
        )
        data = data if isinstance(data, Mapping) else {}
        stats["recorded"] += int(data.get("recorded") or 0)
        stats["events"] += int(data.get("events") or 0)
        stats["ignored"] += len(data.get("ignored") or [])
      logger.debug("[SourceOfferReport] %s %s", marketplace, stats)
      return stats
    except Exception as error:  # reporting must never break the refresh
      logger.exception("[SourceOfferReportFailed] %s", marketplace)
      _capture(error)
      self._pause()
      return None

  def _pause(self) -> None:
    try:
      if self.pause_seconds:
        self._paused_until = self._clock() + self.pause_seconds
    except Exception:  # pragma: no cover - a broken clock must not raise
      self._paused_until = None

  def rows(
    self, marketplace: str, offers_dict: Mapping[str, Any] | None
  ) -> list[dict[str, Any]]:
    offered_at = _now()
    rows = []
    for asin, item in (offers_dict or {}).items():
      try:
        row = summarize(marketplace, asin, item, offered_at=offered_at)
      except Exception:  # one odd entry must not drop the batch
        logger.warning(
          "[SourceOfferReport] skipped %s %s", marketplace, asin, exc_info=True
        )
        continue
      if row is not None:
        rows.append(row)
    return rows


def _row(marketplace, asin, availability, price, currency, offered_at):
  row: dict[str, Any] = {
    "source": "AMZ_" + str(marketplace).strip().upper(),
    "source_product_id": str(asin).strip().upper(),
    "availability": availability,
  }
  if availability == IN_STOCK and price is not None:
    row["price"] = round(float(price), 2)
  row["currency"] = currency or None
  row["offered_at"] = offered_at or _now()
  return row


def _listing_gone(errors: Any) -> bool:
  """True when an error says the ASIN itself is invalid or not found."""
  if (
    isinstance(errors, Mapping)
    or not isinstance(errors, Iterable)
    or isinstance(errors, str)
  ):
    errors = [errors]
  for error in errors:
    if isinstance(error, Mapping):
      code = str(error.get("code") or "")
      message = str(error.get("message") or "")
    else:
      code, message = "", str(error or "")
    if "asin" in code.lower() or "asin" in message.lower():
      return True
    if code.strip().upper() == "NOT_FOUND":
      return True
  return False


def _offers_price(offers: list[Mapping[str, Any]]) -> tuple[float | None, str | None]:
  """Buy-box winner's landed price, else the lowest landed price."""
  priced = [o for o in offers if _is_number(o.get("price"))]
  if not priced:
    return None, None
  winner = next((o for o in priced if o.get("is_buybox_winner")), None)
  chosen = winner or min(priced, key=lambda o: float(o["price"]))
  return float(chosen["price"]), chosen.get("currency")


def _summary_price(summary: Mapping[str, Any]) -> tuple[float | None, str | None]:
  """BuyBoxPrices LandedPrice for condition new, else the lowest LowestPrices
  LandedPrice for condition new."""
  for entry in _new_condition(summary.get("BuyBoxPrices")):
    price = _money(entry.get("LandedPrice"))
    if price:
      return price
  lowest = [
    _money(entry.get("LandedPrice"))
    for entry in _new_condition(summary.get("LowestPrices"))
  ]
  lowest = [p for p in lowest if p]
  if lowest:
    return min(lowest, key=lambda p: p[0])
  return None, None


def _new_condition(entries: Any) -> list[Mapping[str, Any]]:
  if isinstance(entries, Mapping):
    entries = [entries]
  return [
    e
    for e in (entries or [])
    if isinstance(e, Mapping) and str(e.get("condition") or "").lower() == "new"
  ]


def _money(value: Any) -> tuple[float, str | None] | None:
  if not isinstance(value, Mapping) or not _is_number(value.get("Amount")):
    return None
  return float(value["Amount"]), value.get("CurrencyCode")


def _is_number(value: Any) -> bool:
  if isinstance(value, bool):
    return False
  try:
    float(value)
  except (TypeError, ValueError):
    return False
  return True


def _now() -> str:
  return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _capture(error: BaseException) -> None:
  if sentry_sdk is None:
    return
  try:
    sentry_sdk.capture_exception(error)
  except Exception:  # pragma: no cover - Sentry must not break reporting
    pass

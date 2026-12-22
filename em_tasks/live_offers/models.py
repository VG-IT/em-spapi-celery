"""Value objects shared by live offer check providers and the processor.

See em-ops tmp/live_offer_checks/contract.md (live offer checks v1).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Mapping

IN_STOCK = "in_stock"
LIMITED = "limited"
OOS = "oos"
ENDED = "ended"
UNKNOWN = "unknown"
AVAILABILITIES = (IN_STOCK, LIMITED, OOS, ENDED, UNKNOWN)

MAX_ERROR_LENGTH = 500


def utc_now() -> dt.datetime:
  return dt.datetime.now(dt.timezone.utc)


@dataclass(frozen=True)
class OfferCheck:
  """One check claimed from em-products."""

  id: int
  provider: str
  marketplace: str
  source_product_id: str
  source: str | None = None
  attempts: int = 0

  @classmethod
  def from_claim(cls, row: Mapping[str, Any]) -> "OfferCheck":
    return cls(
      id=int(row["id"]),
      provider=str(row["provider"]),
      marketplace=str(row.get("marketplace") or "").upper(),
      source_product_id=str(row.get("source_product_id") or "").strip(),
      source=row.get("source"),
      attempts=int(row.get("attempts") or 0),
    )


@dataclass
class OfferCheckResult:
  """Normalized result of one check, as posted to /offer_checks/results."""

  id: int
  availability: str
  price: float | None = None
  currency: str | None = None
  shipping_price: float | None = None
  quantity: int | None = None
  offer_count: int | None = None
  result: dict[str, Any] = field(default_factory=dict)
  error: str | None = None
  checked_at: dt.datetime = field(default_factory=utc_now)
  # The listing's offers (OfferRecorder), what em-products prices the product
  # from; None when they are not known.
  offers: list[dict[str, Any]] | None = None
  # Not checked because of the worker, not the listing (throttled, skipped,
  # credentials refused): em-products requeues it without counting an attempt.
  release: bool = False

  def __post_init__(self):
    if self.availability not in AVAILABILITIES:
      raise ValueError(f"unknown availability {self.availability!r}")

  @classmethod
  def unknown(cls, check_id: int, error: str) -> "OfferCheckResult":
    return cls(id=check_id, availability=UNKNOWN, error=error)

  @classmethod
  def released(cls, check_id: int, error: str) -> "OfferCheckResult":
    return cls(id=check_id, availability=UNKNOWN, error=error, release=True)

  def to_payload(self) -> dict[str, Any]:
    payload: dict[str, Any] = {
      "id": self.id,
      "availability": self.availability,
      "checked_at": self.checked_at.astimezone(dt.timezone.utc)
      .isoformat()
      .replace("+00:00", "Z"),
    }
    for key in ("price", "currency", "shipping_price", "quantity", "offer_count"):
      value = getattr(self, key)
      if value is not None:
        payload[key] = value
    if self.result:
      payload["result"] = self.result
    if self.offers is not None:
      payload["offers"] = self.offers
    if self.error:
      payload["error"] = str(self.error)[:MAX_ERROR_LENGTH]
    if self.release and self.availability == UNKNOWN:
      payload["release"] = True
    return payload


class ProviderAuthError(Exception):
  """Credentials rejected (SP-API 403).

  The processor releases the checks, then re-raises so the
  Celery task can alert and stop the worker.
  """


class ProviderThrottled(Exception):
  """The provider refused the call for rate reasons; stop for this cycle."""

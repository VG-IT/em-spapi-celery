"""Provider interface for live offer checks."""

from __future__ import annotations

from typing import Sequence

from em_tasks.live_offers.models import OfferCheck, OfferCheckResult


class OfferProvider:
  """Fetches real-time offer info for checks of one marketplace.

  ``check`` must return one result per check it was given (any order).
  A check it cannot answer is ``unknown`` with an error, never ``oos``.
  It may raise ``ProviderAuthError`` / ``ProviderThrottled``; the processor
  then releases the whole group (no attempt counted).

  ``requests_made`` counts upstream calls (logged per task).
  """

  name = ""

  def __init__(self):
    self.requests_made = 0

  def check(
    self, marketplace: str, checks: Sequence[OfferCheck]
  ) -> list[OfferCheckResult]:
    raise NotImplementedError

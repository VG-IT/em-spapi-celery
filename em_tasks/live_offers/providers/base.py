"""Provider interface for live offer checks."""

from __future__ import annotations

from typing import Callable, Optional, Sequence

from em_tasks.live_offers.models import OfferCheck, OfferCheckResult

ResultCallback = Optional[Callable[[OfferCheckResult], None]]


class OfferProvider:
  """Fetches real-time offer info for checks of one marketplace.

  ``check`` must return one result per check it was given (any order), and
  call ``on_result(result)``, when given, as soon as each result is known, so
  the processor reports every product right after it was fetched. A check it
  cannot answer for good (a malformed id) is ``unknown`` with an error; one
  that failed for now (throttled, server or network error) is released;
  never ``oos``. It may raise ``ProviderAuthError`` / ``ProviderThrottled``;
  the processor then releases the rows it has no result for (no attempt
  counted).

  ``requests_made`` counts upstream calls (logged per task).
  """

  name = ""

  def __init__(self):
    self.requests_made = 0

  def check(
    self,
    marketplace: str,
    checks: Sequence[OfferCheck],
    on_result: ResultCallback = None,
  ) -> list[OfferCheckResult]:
    raise NotImplementedError

  @staticmethod
  def _emit(
    results: list[OfferCheckResult],
    result: OfferCheckResult,
    on_result: ResultCallback,
  ) -> None:
    results.append(result)
    if on_result is not None:
      on_result(result)

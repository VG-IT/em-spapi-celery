"""Checks the live offer rows one Celery task was given and posts each result
to em-products as soon as that product was fetched; those of bulk checks
together, 20 products being one request.

The dispatcher (amz-offers-task-sender ``amz_live_dispatch``) claims checks from
em-products and puts each SP-API row of one marketplace as its own message on
``SpapiSingleItemOfferUpdate_<MP>`` at priority 0 (that marketplace's SP-API
server). Nothing here calls em-ops.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from em_tasks.live_offers.models import (
  OfferCheck,
  OfferCheckResult,
  ProviderAuthError,
  ProviderThrottled,
)
from em_tasks.live_offers.providers.base import OfferProvider

logger = logging.getLogger("em_tasks.live_offers")

SUBMIT_CHUNK = 500  # rows released without a fetch, sent together


@dataclass
class CycleStats:
  received: int = 0
  submitted: int = 0
  ignored: int = 0
  requests: dict[str, int] = field(default_factory=lambda: defaultdict(int))
  by_availability: dict[str, int] = field(default_factory=lambda: defaultdict(int))
  errors: list[str] = field(default_factory=list)

  def as_dict(self) -> dict[str, Any]:
    return {
      "received": self.received,
      "submitted": self.submitted,
      "ignored": self.ignored,
      "requests": dict(self.requests),
      "by_availability": dict(self.by_availability),
      "errors": self.errors[:20],
    }


class LiveOfferCheckProcessor:
  def __init__(self, client: Any, providers: Mapping[str, OfferProvider]):
    """``client``: em_products_api.Client (submit_offer_check_results).
    ``providers``: by name (``spapi``); only those configured on this
    worker."""
    self.client = client
    self.providers = dict(providers)

  def process(
    self,
    provider: str,
    rows: Sequence[Mapping[str, Any]],
    marketplace: str | None = None,
  ) -> CycleStats:
    """Checks ``rows`` (claim rows) with ``provider`` and submits one result
    per row, each right after its product was fetched. Rows of another
    marketplace than ``marketplace`` (when given) were routed to the wrong
    deployment, and rows that failed for now are released (back to pending),
    never reported out of stock. Raises ProviderAuthError after submitting,
    so the task can stop the worker."""
    stats = CycleStats()
    checks: list[OfferCheck] = []
    wrong: list[OfferCheckResult] = []
    for row in rows:
      try:
        check = OfferCheck.from_claim(row)
      except (KeyError, TypeError, ValueError) as error:
        stats.errors.append(f"bad row {row!r}: {error}")
        row_id = _row_id(row)
        if row_id is not None:  # give it back instead of waiting out the lease
          wrong.append(OfferCheckResult.released(row_id, f"bad claim row: {error}"))
        continue
      if check.provider != provider or (
        marketplace and check.marketplace != marketplace.upper()
      ):
        wrong.append(
          OfferCheckResult.released(
            check.id, f"routed to the wrong queue ({provider} {marketplace})"
          )
        )
        continue
      checks.append(check)
    stats.received = len(checks) + len(wrong)
    if wrong:
      stats.errors.append(f"{len(wrong)} rows released without a check")
      self._submit(wrong, stats)

    target = self.providers.get(provider)
    if target is None:
      stats.errors.append(f"provider {provider} is not configured on this worker")
      self._submit(
        [
          OfferCheckResult.released(c.id, f"{provider} not configured on worker")
          for c in checks
        ],
        stats,
      )
      return stats

    auth_errors: list[ProviderAuthError] = []
    start = target.requests_made
    if checks:
      self._process(target, checks, stats, auth_errors)
    stats.requests[provider] += target.requests_made - start
    logger.info("[LiveOfferCheck] %s", stats.as_dict())
    if auth_errors:
      raise auth_errors[0]
    return stats

  # -- internals ----------------------------------------------------------

  def _process(
    self,
    provider: OfferProvider,
    checks: Sequence[OfferCheck],
    stats: CycleStats,
    auth_errors: list,
  ) -> bool:
    """Checks grouped by marketplace. Each result is submitted as soon as the
    provider has it; rows left without one are released at the end of their
    group. Returns True when the provider was throttled (the rest of the rows
    are released)."""
    groups: dict[str, list[OfferCheck]] = defaultdict(list)
    for check in checks:
      groups[check.marketplace].append(check)

    sent: set[int] = set()
    throttled = False
    for marketplace, group in groups.items():
      ids = {c.id for c in group}

      def report(result: OfferCheckResult, ids=ids) -> None:
        if result.id in ids and result.id not in sent:
          sent.add(result.id)
          self._submit([result], stats)

      if throttled or auth_errors:
        self._release_unsent(group, sent, "skipped: provider stopped this task", stats)
        continue
      try:
        # Results the provider returned without reporting them: one post.
        rest = {
          result.id: result
          for result in provider.check(marketplace, group, on_result=report)
          if result.id in ids and result.id not in sent
        }
        if rest:
          sent.update(rest)
          self._submit(list(rest.values()), stats)
        self._release_unsent(group, sent, "provider returned no result", stats)
      except ProviderAuthError as error:
        auth_errors.append(error)
        self._release_unsent(group, sent, str(error), stats)
      except ProviderThrottled as error:
        throttled = True
        self._release_unsent(group, sent, str(error), stats)
      except Exception as error:  # never let a failure read as out of stock
        logger.exception("[LiveOfferCheck] %s %s failed", provider.name, marketplace)
        stats.errors.append(f"{provider.name} {marketplace}: {error}")
        self._release_unsent(group, sent, f"{type(error).__name__}: {error}", stats)
    return throttled

  def _release_unsent(
    self,
    group: Sequence[OfferCheck],
    sent: set[int],
    error: str,
    stats: CycleStats,
  ) -> None:
    rest = [c for c in group if c.id not in sent]
    sent.update(c.id for c in rest)
    if rest:
      self._submit([OfferCheckResult.released(c.id, error) for c in rest], stats)

  def _submit(self, results: Sequence[OfferCheckResult], stats: CycleStats) -> None:
    for result in results:
      stats.by_availability[result.availability] += 1
    payloads = [r.to_payload() for r in results]
    for start in range(0, len(payloads), SUBMIT_CHUNK):
      chunk = payloads[start : start + SUBMIT_CHUNK]
      try:
        response = self.client.submit_offer_check_results(chunk) or {}
      except Exception as error:
        # The lease runs out and the dispatcher hands the checks out again.
        logger.exception("[LiveOfferCheck] submit failed for %d results", len(chunk))
        stats.errors.append(f"submit: {error}")
        continue
      stats.submitted += int(response.get("updated") or 0)
      ignored = response.get("ignored") or []
      stats.ignored += len(ignored)
      if ignored:
        logger.warning("[LiveOfferCheck] em-products ignored results for %s", ignored)


def _row_id(row: Any) -> int | None:
  try:
    return int(row["id"])
  except (KeyError, TypeError, ValueError):
    return None

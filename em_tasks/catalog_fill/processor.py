"""Fetches missing Amazon product info for the rows one Celery task was given
(``SpapiCatalogItemsUpdate_<MP>`` at priority 0, on that marketplace's SP-API
deployment's catalog worker) and posts
the outcome of each row to em-products.

Reuses ``SpapiUpdateCatalogItemsTask``, so the documents land in the same
``amz_products_api_<mp>_v2`` index that em-products ``/product_sources/details``
reads: em-ops sees the new weights with no other change.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from em_tasks.live_offers.models import ProviderAuthError

logger = logging.getLogger("em_tasks.catalog_fill")

ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")
SUBMIT_CHUNK = 500
MAX_ERROR_LENGTH = 500

FETCHED = "fetched"
NOT_FOUND = "not_found"
UNKNOWN = "unknown"


@dataclass
class FillStats:
  received: int = 0
  submitted: int = 0
  ignored: int = 0
  by_outcome: dict[str, int] = field(default_factory=lambda: defaultdict(int))
  with_weight: int = 0
  errors: list[str] = field(default_factory=list)

  def as_dict(self) -> dict[str, Any]:
    return {
      "received": self.received,
      "submitted": self.submitted,
      "ignored": self.ignored,
      "by_outcome": dict(self.by_outcome),
      "with_weight": self.with_weight,
      "errors": self.errors[:20],
    }


def _result(row_id: int, outcome: str, error: str | None = None, **extra: Any) -> dict:
  payload: dict[str, Any] = {"id": row_id, "outcome": outcome}
  payload.update({k: v for k, v in extra.items() if v is not None})
  if error:
    payload["error"] = str(error)[:MAX_ERROR_LENGTH]
  return payload


def _released(row_id: int, error: str) -> dict:
  return _result(row_id, UNKNOWN, error, release=True)


class CatalogFillProcessor:
  def __init__(
    self,
    client: Any,
    task_factory: Callable[[str, list[str], Any], Any],
    retry_errors: tuple[type[BaseException], ...] = (),
    auth_errors: tuple[type[BaseException], ...] = (),
  ):
    """``task_factory(marketplace, asins, worker)`` → object whose ``run()``
    returns the SpapiUpdateCatalogItemsTask stats dict (``api_failed``,
    ``asins_saved``, ``asins_missing``, ``asins_invalid``, ``asins_unresolved``,
    ``asins_with_weight``, ``asins_with_dimensions``). ``retry_errors``: throttling / server errors
    left after the task's own retries (rows released); ``auth_errors``:
    credentials refused (rows released, ProviderAuthError raised)."""
    self.client = client
    self.task_factory = task_factory
    self.retry_errors = tuple(retry_errors)
    self.auth_errors = tuple(auth_errors)

  def process(
    self, marketplace: str, rows: Sequence[Mapping[str, Any]], worker: Any = None
  ) -> FillStats:
    marketplace = marketplace.upper()
    stats = FillStats()
    results: list[dict] = []
    by_asin: dict[str, list[int]] = defaultdict(list)
    for row in rows:
      try:
        row_id = int(row["id"])
      except (KeyError, TypeError, ValueError) as error:
        stats.errors.append(f"bad row {row!r}: {error}")
        continue
      stats.received += 1
      row_mp = str(row.get("marketplace") or "").upper()
      if row_mp and row_mp != marketplace:
        results.append(_released(row_id, f"routed to the wrong queue ({marketplace})"))
        continue
      asin = str(row.get("source_product_id") or "").strip().upper()
      if not ASIN_RE.match(asin):
        results.append(_result(row_id, NOT_FOUND, f"invalid ASIN {asin!r}"))
        continue
      by_asin[asin].append(row_id)

    if by_asin:
      try:
        outcome = self.task_factory(marketplace, list(by_asin), worker).run() or {}
      except self.auth_errors as error:
        results.extend(
          _released(i, str(error)) for ids in by_asin.values() for i in ids
        )
        self._submit(results, stats)
        raise ProviderAuthError(f"SP-API forbidden: {error}") from error
      except self.retry_errors as error:
        results.extend(
          _released(i, f"throttled: {type(error).__name__}: {error}")
          for ids in by_asin.values()
          for i in ids
        )
      except Exception as error:  # counts as an attempt
        logger.exception("[CatalogFill] %s failed", marketplace)
        stats.errors.append(f"{marketplace}: {type(error).__name__}: {error}")
        results.extend(
          _result(i, UNKNOWN, f"{type(error).__name__}: {error}")
          for ids in by_asin.values()
          for i in ids
        )
      else:
        results.extend(self._map(by_asin, outcome))

    self._submit(results, stats)
    logger.info("[CatalogFill] %s %s", marketplace, stats.as_dict())
    return stats

  @staticmethod
  def _map(by_asin: Mapping[str, list[int]], outcome: Mapping[str, Any]) -> list[dict]:
    if outcome.get("api_failed"):
      error = "SP-API catalog request failed"
      if outcome.get("api_error"):
        error = f"{error}: {outcome['api_error']}"
      return [_result(i, UNKNOWN, error) for ids in by_asin.values() for i in ids]
    upper = lambda key: {str(a).upper() for a in outcome.get(key) or []}  # noqa: E731
    saved, missing = upper("asins_saved"), upper("asins_missing")
    invalid, unresolved = upper("asins_invalid"), upper("asins_unresolved")
    weight, dims = upper("asins_with_weight"), upper("asins_with_dimensions")
    results = []
    for asin, ids in by_asin.items():
      for row_id in ids:
        if asin in saved:
          results.append(
            _result(
              row_id, FETCHED, has_weight=asin in weight, has_dimensions=asin in dims
            )
          )
        elif asin in invalid:
          # Looked up apart from the rest of the request: only this row is
          # answered not found, the others keep their own outcome.
          results.append(
            _result(row_id, NOT_FOUND, "SP-API: invalid ASIN for the marketplace")
          )
        elif asin in unresolved:
          # Left over when isolating an invalid ASIN ran out of requests or
          # time: queued again, the attempt not counted.
          results.append(_released(row_id, "not looked up: isolating an invalid ASIN of the request ran out of budget"))
        elif asin in missing:
          results.append(_result(row_id, NOT_FOUND, "SP-API returned no item"))
        else:
          results.append(_result(row_id, UNKNOWN, "not in the task result"))
    return results

  def _submit(self, results: Sequence[dict], stats: FillStats) -> None:
    for result in results:
      stats.by_outcome[result["outcome"]] += 1
      stats.with_weight += bool(result.get("has_weight"))
    for start in range(0, len(results), SUBMIT_CHUNK):
      chunk = list(results[start : start + SUBMIT_CHUNK])
      try:
        response = self.client.submit_catalog_fetch_results(chunk) or {}
      except Exception as error:  # the lease runs out and the rows come back
        logger.exception("[CatalogFill] submit failed for %d results", len(chunk))
        stats.errors.append(f"submit: {error}")
        continue
      stats.submitted += int(response.get("updated") or 0)
      ignored = response.get("ignored") or []
      stats.ignored += len(ignored)
      if ignored:
        logger.warning("[CatalogFill] em-products ignored results for %s", ignored)

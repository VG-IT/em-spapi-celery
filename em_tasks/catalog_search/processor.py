"""Runs the keyword searches one Celery task was given and posts the ASINs
found to em-products."""

from __future__ import annotations

import datetime
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Mapping, Sequence

from em_tasks.live_offers.models import ProviderAuthError

logger = logging.getLogger("em_tasks.catalog_search")

FOUND = "found"
UNKNOWN = "unknown"
PAGE_SIZE = 20
# SP-API returns at most 1,000 results for a keyword search.
MAX_PAGES = 50
# No page is asked for this long after a search started. Throttling can hold
# every page up for more than a minute: without a limit one search keeps the
# catalog fetches waiting and outlives its lease. The dispatcher's expiry
# (SEARCH_RUN_SECONDS in amz-offers-task-sender) leaves room for it.
MAX_SECONDS = 600
MAX_ERROR_LENGTH = 500


@dataclass
class SearchStats:
  received: int = 0
  found: int = 0
  asins: int = 0
  released: int = 0
  errors: list[str] = field(default_factory=list)

  def as_dict(self) -> dict[str, Any]:
    return asdict(self)


class CatalogSearchProcessor:
  def __init__(
    self,
    client: Any,
    search: Callable[..., Any],
    parse: Callable[[Any], Mapping[str, dict]],
    save: Callable[[str, list[dict]], Any],
    pause_seconds: float = 1.0,
    retry_errors: tuple[type[BaseException], ...] = (),
    auth_errors: tuple[type[BaseException], ...] = (),
    sleep: Callable[[float], Any] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
  ):
    """``search(keywords, marketplace=, search_type=, **params)`` is
    ``Spapi.search_catalog_items``, which retries throttling itself;
    ``retry_errors`` are what is left after that (the search is released);
    ``auth_errors``: credentials refused (released, ProviderAuthError raised)."""
    self.client = client
    self.search = search
    self.parse = parse
    self.save = save
    self.pause_seconds = pause_seconds
    self.retry_errors = tuple(retry_errors)
    self.auth_errors = tuple(auth_errors)
    self.sleep = sleep
    self.clock = clock

  def process(self, marketplace: str, rows: Sequence[Mapping[str, Any]]) -> SearchStats:
    marketplace = marketplace.upper()
    stats = SearchStats(received=len(rows))
    for index, row in enumerate(rows):
      if str(row.get("marketplace") or marketplace).upper() != marketplace:
        stats.released += 1
        self._submit(stats, self._released(row["id"], f"routed to the wrong queue ({marketplace})"))
        continue
      try:
        result = self._run(marketplace, row)
      except self.auth_errors as error:
        # This search and the ones not started go back to the queue.
        for left in rows[index:]:
          self._submit(stats, self._released(left["id"], str(error)))
        raise ProviderAuthError(f"SP-API forbidden: {error}") from error
      except self.retry_errors as error:
        stats.released += 1
        result = self._released(row["id"], f"throttled: {type(error).__name__}")
      except Exception as error:  # counts as an attempt
        logger.exception("[CatalogSearch] %s %r failed", marketplace, row.get("keywords"))
        result = self._unknown(row["id"], f"{type(error).__name__}: {error}")
        stats.errors.append(result["error"])
      else:
        stats.found += 1
        stats.asins += len(result["asins"])
      self._submit(stats, result)
    return stats

  def _run(self, marketplace: str, row: Mapping[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if row.get("category_id"):
      params["classificationIds"] = str(row["category_id"])
    pages = max(1, min(int(row.get("pages") or 1), MAX_PAGES))
    asins: dict[str, None] = {}
    total = None
    token = None
    started = self.clock()
    for page in range(pages):
      if page:
        if self.clock() - started >= MAX_SECONDS:
          raise TimeoutError(f"stopped after {page} of {pages} pages in {MAX_SECONDS} seconds")
        self.sleep(self.pause_seconds)
      extra = params | ({"pageToken": token} if token else {})
      response = self.search([str(row["keywords"])], marketplace=marketplace, search_type="keywords", **extra)
      payload = getattr(response, "payload", None) or {}
      if "items" not in payload and "numberOfResults" not in payload:
        # Not an empty search, which has both. The patched SP-API client
        # returns None for a 400 (such as an unknown category), and an empty
        # payload for an error page without a JSON body.
        raise RuntimeError(f"SP-API refused page {page + 1} or answered without results")
      if total is None:
        total = payload.get("numberOfResults")
      products = self.parse(response) if payload.get("items") else {}
      # Page by page: what was found stays collected when a later page fails.
      self._save(marketplace, products)
      asins.update(dict.fromkeys(products))
      token = self._next_token(response)
      if not token:
        break
    return {"id": row["id"], "outcome": FOUND, "asins": list(asins), "total_results": total}

  @staticmethod
  def _next_token(response: Any) -> str | None:
    """python-amazon-sp-api takes ``pagination`` out of the payload."""
    return getattr(response, "next_token", None) or (getattr(response, "pagination", None) or {}).get("nextToken")

  def _save(self, marketplace: str, products: Mapping[str, dict]) -> None:
    """As SpapiUpdateCatalogItemsTask saves a refreshed product."""
    if not products:
      return
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    for product in products.values():
      product["_id"] = product["asin"]
      product["time"] = now
    if self.save("amz_products_api_{}_v2".format(marketplace.lower()), list(products.values())) is False:
      # em-ops filters what is stored: ASINs without a document are no result.
      raise RuntimeError("products could not be stored")

  @staticmethod
  def _unknown(row_id: Any, error: str) -> dict[str, Any]:
    return {"id": row_id, "outcome": UNKNOWN, "error": str(error)[:MAX_ERROR_LENGTH]}

  def _released(self, row_id: Any, error: str) -> dict[str, Any]:
    return self._unknown(row_id, error) | {"release": True}

  def _submit(self, stats: SearchStats, result: dict[str, Any]) -> None:
    try:
      response = self.client.submit_catalog_search_results([result]) or {}
    except Exception as error:  # the lease runs out and the search comes back
      logger.exception("[CatalogSearch] submit failed for search %s", result["id"])
      stats.errors.append(f"submit: {error}")
      return
    if response.get("ignored"):
      logger.warning("[CatalogSearch] em-products ignored the result of search %s", result["id"])

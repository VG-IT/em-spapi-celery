# -*- coding: utf-8 -*-

import re
import time
import datetime

from sp_api.base.exceptions import SellingApiForbiddenException, SellingApiBadRequestException, SellingApiException

from dropshipping.spapi.exceptions import SellingApiInvalidAsinException

from em_tasks import logger
from em_tasks.spapi.spapi_catalog_items_parser import SpapiCatalogItemsParser
from em_tasks.spapi import exceptions_to_retry, exceptions_not_retry


from em_tasks.tasks.task_stats_doc import build_catalog_stats_doc
from em_tasks.catalog_fill.info import has_dimensions, has_weight


TASK_STATS_INDEX = "spapi_item_catalog_task_stats"

#: The one missing-ASIN index for every marketplace (``_id = "{mp}:{asin}"``,
#: ``marketplace`` field). Replaces the legacy per-market
#: ``amz_products_missing_{mp}`` indices, which are no longer written: history was
#: backfilled by em-listing ``amz-merge-missing`` and all readers go through
#: ``delivery/missing_index.py::known_missing()``.
UNIFIED_MISSING_INDEX = "amz_products_missing"
UNIFIED_MISSING_SETTINGS = {
  "mappings": {
    "properties": {
      "asin": {"type": "keyword"},
      "marketplace": {"type": "keyword"},
      "time": {"type": "date"},
    }
  }
}
_catalog_task_stats_index_ready = False
_missing_index_ready = False


def now_ms():
  return int(time.perf_counter() * 1000)


def ensure_catalog_task_stats_index(product_service):
  """Create the unified catalog task stats index."""
  global _catalog_task_stats_index_ready
  if _catalog_task_stats_index_ready:
    return
  if product_service is None:
    return
  try:
    product_service.ensure_indice(TASK_STATS_INDEX)
  except Exception:
    logger.exception("[EnsureCatalogTaskStatsIndex] failed for %s", TASK_STATS_INDEX)
    return
  _catalog_task_stats_index_ready = True


#: Isolating invalid ASINs (see _search_isolating) spends at most this many
#: extra requests, and stops this many seconds after the task started; what
#: is left after either comes
#: back unresolved (catalog fill releases those rows), so one message stays
#: well inside its claim lease (600 s) and the Redis expiry (540 s).
ISOLATE_MAX_REQUESTS = 12
ISOLATE_DEADLINE_SECONDS = 240
#: Pause before each extra request: searchCatalogItems allows about 2
#: requests per second, shared with the bulk workers.
ISOLATE_PAUSE_SECONDS = 0.5


def _error_text(error):
  """The messages (and details) of an sp_api exception's error list, each
  once. Never ``str()`` of an sp_api exception: that is its (errors,
  headers) arguments."""
  parts = []

  def add(value):
    if value and str(value) not in parts:
      parts.append(str(value))

  add(getattr(error, 'message', None))
  errors = getattr(error, 'error', None)
  if isinstance(errors, list):
    for entry in errors:
      if isinstance(entry, dict):
        add(entry.get('message'))
        add(entry.get('details'))
  if not parts and not hasattr(error, 'error'):
    add(error)
  return ' '.join(parts)


def _is_invalid_asin(error):
  """A 400 that says an ASIN is invalid for the marketplace (Spapi turns
  those into SellingApiInvalidAsinException)."""
  return isinstance(error, SellingApiInvalidAsinException) or 'INVALID ASIN' in _error_text(error).upper()


def _named(asins, error):
  """The ASINs of ``asins`` the error names, as whole words."""
  text = _error_text(error).upper()
  return [
    asin for asin in asins
    if re.search(r'(?<![A-Z0-9])' + re.escape(asin.upper()) + r'(?![A-Z0-9])', text)
  ]


def _describe(error):
  return '{}: {}'.format(type(error).__name__, _error_text(error) or 'no message')[:300]


class _IsolationBudget():
  """Requests and time left for isolating invalid ASINs in one task."""

  def __init__(self, started):
    self.requests_left = ISOLATE_MAX_REQUESTS
    self.deadline = started + ISOLATE_DEADLINE_SECONDS
    self.exhausted = False

  def take(self):
    if self.requests_left <= 0 or time.monotonic() >= self.deadline:
      self.exhausted = True
      return False
    self.requests_left -= 1
    return True


class SpapiUpdateCatalogItemsTask():

  task_stats = {}
  minute_bucket = None
  _last_task_finish_ts = None

  def __init__(self, spapi, product_service, marketplace, asins, worker, max_retries=None):
    self.spapi = spapi
    self.product_service = product_service
    self.worker = worker
    self.marketplace = marketplace.lower()
    self.asins = asins
    # None: retry throttling/server errors until they pass (bulk queues).
    # A number: give up after that many retries and raise the last error
    # (catalog fill releases the rows instead of blocking its queue).
    self.max_retries = max_retries
    self.worker_id = worker["worker_id"]

    if self.worker_id not in SpapiUpdateCatalogItemsTask.task_stats:
      SpapiUpdateCatalogItemsTask.task_stats[self.worker_id] = {}

  def run(self):
    task_start_ms = now_ms()
    now = time.time()
    if SpapiUpdateCatalogItemsTask._last_task_finish_ts is None:
      fetch_gap_ms = 0
    else:
      fetch_gap_ms = int((now - SpapiUpdateCatalogItemsTask._last_task_finish_ts) * 1000)

    cur_time = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')

    indice_name = 'amz_products_api_{}_v2'.format(self.marketplace)

    products_info = None
    invalid_asins = []
    unresolved_asins = []
    api_error = None
    spapi_start_ms = now_ms()
    self._started = time.monotonic()
    try:
      products_info, invalid_asins, unresolved_asins = self._search_isolating(list(dict.fromkeys(self.asins)))
    except SellingApiForbiddenException:
      raise
    except exceptions_to_retry:
      # Only when max_retries ran out (_search retries them).
      raise
    except exceptions_not_retry as e:
      api_error = e
    except (SellingApiInvalidAsinException, SellingApiBadRequestException, SellingApiException) as e:
      api_error = e

    spapi_duration_ms = now_ms() - spapi_start_ms
    total_asins = len(self.asins)

    if products_info is None:
      successful_asins = 0
      failed_asins = 0
      api_failed = 1
    else:
      # failed: missing, invalid and unresolved ones alike.
      successful_asins = len(products_info)
      failed_asins = total_asins - successful_asins
      api_failed = 0

    task_duration_ms = now_ms() - task_start_ms

    self._update_task_stats(
      successful_asins=successful_asins,
      failed_asins=failed_asins,
      task_duration_ms=task_duration_ms,
      spapi_duration_ms=spapi_duration_ms,
      api_failed=api_failed,
      fetch_gap_ms=fetch_gap_ms,
    )

    self.maybe_flush()

    if products_info is None:
      return {
        "requested_asins": total_asins,
        "api_failed": 1,
        "api_error": _describe(api_error) if api_error is not None else "no response",
        "parsed_asins": 0,
        "saved_catalog": 0,
        "saved_missing": 0,
        "asins_saved": [],
        "asins_missing": [],
        "asins_invalid": [],
        "asins_unresolved": [],
        "asins_with_weight": [],
        "asins_with_dimensions": [],
      }

    returned_asins = set(products_info.keys())
    settled_elsewhere = set(invalid_asins) | set(unresolved_asins)
    missing_asins = [
      asin for asin in dict.fromkeys(self.asins) if asin not in returned_asins and asin not in settled_elsewhere
    ]
    # SP-API cannot look an invalid ASIN up in this marketplace either: the
    # missing index keeps bulk refreshes from asking for it again.
    if missing_asins or invalid_asins:
      self.save_missing_asins(missing_asins + list(invalid_asins), cur_time)

    for _, product_info in products_info.items():
      product_info['_id'] = product_info['asin']
      product_info['time'] = cur_time
    try:
      self.product_service.save_products(indice_name, list(products_info.values()))
    except Exception as e:
      logger.warning('[ProductSaveToServiceError] %s', products_info)
      logger.exception(e)
      raise e
    saved_catalog = len(products_info)

    self.maybe_flush()
    # Read by catalog fill (em_tasks.catalog_fill); the bulk task ignores it.
    return {
      "requested_asins": total_asins,
      "api_failed": api_failed,
      "parsed_asins": len(products_info),
      "saved_catalog": saved_catalog,
      "saved_missing": len(missing_asins),
      "asins_saved": list(products_info.keys()),
      "asins_missing": list(missing_asins),
      # Rejected by SP-API as invalid for the marketplace (delisted); not in
      # asins_missing. Each was looked up apart from the rest of the request.
      "asins_invalid": list(invalid_asins),
      # Not looked up: the isolating requests ran out of budget or were
      # throttled. Neither found nor missing; catalog fill releases them.
      "asins_unresolved": list(unresolved_asins),
      "asins_with_weight": [asin for asin, info in products_info.items() if has_weight(info)],
      "asins_with_dimensions": [asin for asin, info in products_info.items() if has_dimensions(info)],
    }

  def _search(self, asins):
    """search_catalog_items, retrying throttling / server errors (up to
    max_retries when set) every 3 seconds; other errors are raised."""
    retries = 0
    while True:
      try:
        return self.search_catalog_items(self.spapi, self.marketplace, asins)
      except SellingApiForbiddenException:
        raise
      except exceptions_to_retry:
        retries += 1
        if self.max_retries is not None and retries > self.max_retries:
          raise
        time.sleep(3)
      finally:
        SpapiUpdateCatalogItemsTask._last_task_finish_ts = time.time()

  def _search_isolating(self, asins):
    """Searches ``asins``; returns ``(products_info, invalid, unresolved)``.

    searchCatalogItems rejects the whole request (400) when one ASIN is
    invalid for the marketplace, and the rest would be lost with it. Only
    such an error ("invalid ASIN") starts isolating: the ASINs it names are
    set aside and the others asked for again; when it names none, or names
    every ASIN of the request, the request is split in halves until the
    rejected ones stand alone. Isolating spends at most
    ISOLATE_MAX_REQUESTS requests until ISOLATE_DEADLINE_SECONDS after the
    task started (the first request's throttling counts); ASINs not settled by
    then, or whose part was throttled past max_retries or got no answer,
    come back unresolved and what was settled is kept. Any other error of
    the first request is raised as before (so is a 400 of another kind
    during isolating). ``products_info`` is None only when the first request
    got no answer.
    """
    try:
      return self._search(asins), [], []
    except SellingApiBadRequestException as error:  # SellingApiInvalidAsinException too
      if not _is_invalid_asin(error):
        raise
      logger.info('[CatalogInvalidAsin] %s: isolating among %d ASINs: %s',
                  self.marketplace, len(asins), _describe(error))
      budget = _IsolationBudget(getattr(self, '_started', None) or time.monotonic())
      info, invalid, unresolved = self._isolate(asins, error, budget)
      if unresolved:
        logger.warning('[CatalogInvalidAsin] %s: %d ASINs left unresolved (%s)', self.marketplace,
                       len(unresolved), 'budget spent' if budget.exhausted else 'throttled or no answer')
      return info, list(dict.fromkeys(invalid)), list(dict.fromkeys(unresolved))

  def _isolate(self, asins, error, budget):
    """``asins`` were rejected with an invalid-ASIN ``error``: find which."""
    named = _named(asins, error)
    if named and len(named) < len(asins):
      for asin in named:
        logger.warning('[CatalogInvalidAsin] %s %s: %s', self.marketplace, asin, _describe(error))
      info, invalid, unresolved = self._try(
        [asin for asin in asins if asin not in named], budget
      )
      return info, named + invalid, unresolved
    if len(asins) == 1:
      logger.warning('[CatalogInvalidAsin] %s %s: %s', self.marketplace, asins[0], _describe(error))
      return {}, list(asins), []
    middle = len(asins) // 2
    left, left_invalid, left_unresolved = self._try(asins[:middle], budget)
    right, right_invalid, right_unresolved = self._try(asins[middle:], budget)
    return {**left, **right}, left_invalid + right_invalid, left_unresolved + right_unresolved

  def _try(self, asins, budget):
    """One isolating request for ``asins``, within the budget."""
    if not budget.take():
      return {}, [], list(asins)
    time.sleep(ISOLATE_PAUSE_SECONDS)
    try:
      info = self._search(asins)
    except SellingApiBadRequestException as error:
      if _is_invalid_asin(error):
        return self._isolate(asins, error, budget)
      raise
    except exceptions_to_retry:
      # Throttled past max_retries: keep what is settled, leave this part.
      return {}, [], list(asins)
    if info is None:
      return {}, [], list(asins)
    return info, [], []

  def _update_task_stats(
    self,
    successful_asins=0,
    failed_asins=0,
    task_duration_ms=0,
    spapi_duration_ms=0,
    api_failed=0,
    fetch_gap_ms=0,
  ):
    now = datetime.datetime.now(datetime.timezone.utc)
    minute_key = now.replace(second=0, microsecond=0)
    worker_id = self.worker_id

    worker_stats = SpapiUpdateCatalogItemsTask.task_stats.setdefault(worker_id, {})
    marketplace_stats = worker_stats.setdefault(self.marketplace, {})
    stats = marketplace_stats.setdefault(
      minute_key,
      {
        "num_asins": 0,
        "successful_asins": 0,
        "failed_asins": 0,
        "task_count": 0,
        "task_duration_ms": 0,
        "spapi_duration_ms": 0,
        "api_failed": 0,
        "spapi_success_duration_ms": 0,
        "spapi_success_count": 0,
        "fetch_gap_ms": 0,
        "fetch_gap_count": 0,
      },
    )

    stats["successful_asins"] += successful_asins
    stats["failed_asins"] += failed_asins
    stats["num_asins"] += successful_asins + failed_asins
    stats["task_duration_ms"] += task_duration_ms
    stats["spapi_duration_ms"] += spapi_duration_ms
    stats["task_count"] += 1
    stats["api_failed"] += api_failed
    stats["fetch_gap_ms"] += fetch_gap_ms
    stats["fetch_gap_count"] += 1

    if api_failed == 0:
      stats["spapi_success_duration_ms"] += spapi_duration_ms
      stats["spapi_success_count"] += 1

  def maybe_flush(self):
    now = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
    if SpapiUpdateCatalogItemsTask.minute_bucket is None:
      SpapiUpdateCatalogItemsTask.minute_bucket = now

    if now > SpapiUpdateCatalogItemsTask.minute_bucket:
      self._flush_stats_to_es(SpapiUpdateCatalogItemsTask.minute_bucket)
      SpapiUpdateCatalogItemsTask.minute_bucket = now

  def _flush_stats_to_es(self, minute_bucket):
    worker_stats = SpapiUpdateCatalogItemsTask.task_stats.get(self.worker_id, {})
    for marketplace, marketplace_stats in list(worker_stats.items()):
      stats = marketplace_stats.get(minute_bucket)
      if not stats:
        continue

      task_count = stats["task_count"]
      spapi_success_count = stats["spapi_success_count"]
      fetch_gap_count = stats["fetch_gap_count"]
      doc = build_catalog_stats_doc(
        doc_id=(
          f"catalog-{marketplace}-{self.worker_id}-pid{self.worker['pid']}_"
          f"{minute_bucket.isoformat()}"
        ),
        worker_id=self.worker_id,
        marketplace=marketplace,
        minute_bucket=minute_bucket,
        stats=stats,
        task_count=task_count,
        spapi_success_count=spapi_success_count,
        fetch_gap_count=fetch_gap_count,
      )

      try:
        self.product_service.save_products(TASK_STATS_INDEX, [doc])
        old_keys = [k for k in marketplace_stats if k <= minute_bucket]
        for k in old_keys:
          marketplace_stats.pop(k, None)
      except Exception:
        logger.warning("[CatalogTaskStatsSaveError] %s", doc)
        logger.exception("ES write failed")

  def save_missing_asins(self, missing_asins, cur_time):
    """Record ASINs SP-API did not return into ``amz_products_missing``.

    Failures are logged only, like every other write in this task: a missing-ASIN
    row is a hint for the re-fetch queue, not something worth failing the catalog
    write over.
    """
    global _missing_index_ready
    if not missing_asins:
      return
    try:
      if not _missing_index_ready:
        self.product_service.ensure_indice(UNIFIED_MISSING_INDEX, UNIFIED_MISSING_SETTINGS)
        _missing_index_ready = True
      docs = [{
        '_id': '{}:{}'.format(self.marketplace, asin),
        'asin': asin,
        'marketplace': self.marketplace,
        'time': cur_time,
      } for asin in missing_asins]
      self.product_service.save_products(UNIFIED_MISSING_INDEX, docs)
    except Exception as e:
      logger.warning('[MissingASINSaveError] marketplace=%s count=%s',
                     self.marketplace, len(missing_asins))
      logger.exception(e)

  def search_catalog_items(self, spapi, marketplace, asins):
    response = spapi.search_catalog_items(asins, marketplace=marketplace)
    if not response:
      return

    return SpapiCatalogItemsParser.parse(response)

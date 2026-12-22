"""Catalog fill: fetch missing Amazon product info (weights, dimensions) for
products em-ops found incomplete.

Flow (contract: live offer checks v2): em-ops asks em-products for catalog
fetches → the dispatcher (amz-offers-task-sender ``amz_live_dispatch``) claims them per
marketplace and enqueues them at priority 0 (the base list, ahead of the bulk
refreshes on ``:9``) on the bulk catalog queue ``SpapiCatalogItemsUpdate_<MP>``
→ the catalog worker on that marketplace's SP-API deployment runs
``CatalogFillProcessor``, which saves the documents like the bulk catalog task
and posts each row's outcome to em-products.
"""

from __future__ import annotations

from typing import Any, Mapping

from em_tasks.catalog_fill.processor import (  # noqa: F401
  FETCHED,
  NOT_FOUND,
  UNKNOWN,
  CatalogFillProcessor,
  FillStats,
)


def build_processor(
  config: Mapping[str, Any], spapi: Any, product_service: Any
) -> CatalogFillProcessor:
  """Processor for this deployment's SP-API credentials. ``[catalog_fill]
  max_retries`` (default 3) bounds the task's throttling retries."""
  from sp_api.base.exceptions import SellingApiForbiddenException

  from em_tasks.live_offers import build_client
  from em_tasks.spapi import exceptions_to_retry
  from em_tasks.tasks.spapi_update_catalog_items_task import (
    SpapiUpdateCatalogItemsTask,
  )

  settings = config.get("catalog_fill") or {}
  max_retries = int(settings.get("max_retries", 3))

  def task_factory(marketplace: str, asins: list[str], worker: Any):
    return SpapiUpdateCatalogItemsTask(
      spapi, product_service, marketplace, asins, worker=worker, max_retries=max_retries
    )

  return CatalogFillProcessor(
    build_client(config),
    task_factory,
    retry_errors=tuple(exceptions_to_retry),
    auth_errors=(SellingApiForbiddenException,),
  )

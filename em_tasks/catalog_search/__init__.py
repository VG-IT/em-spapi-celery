"""Keyword searches of an Amazon marketplace for em-ops' product selection.

Flow: em-ops asks em-products for a search → the dispatcher
(amz-offers-task-sender ``amz_live_dispatch``) claims it and enqueues it on the
marketplace's catalog queue ``SpapiCatalogItemsUpdate_<MP>`` → the catalog
worker runs ``CatalogSearchProcessor``: it saves what SP-API returns in the
collected products, the same documents a catalog refresh writes, and posts the
ASINs to em-products. em-ops then filters them like any collected product.
"""

from __future__ import annotations

from typing import Any, Mapping

from em_tasks.catalog_search.processor import CatalogSearchProcessor  # noqa: F401


def build_processor(config: Mapping[str, Any], spapi: Any, product_service: Any) -> CatalogSearchProcessor:
  """Processor for this deployment's SP-API credentials. ``[catalog_search]``
  (optional): ``pause_seconds`` (default 1) between pages."""
  from sp_api.base.exceptions import SellingApiForbiddenException

  from em_tasks.live_offers import build_client
  from em_tasks.spapi import exceptions_to_retry
  from em_tasks.spapi.spapi_catalog_items_parser import SpapiCatalogItemsParser

  settings = config.get("catalog_search") or {}
  return CatalogSearchProcessor(
    build_client(config),
    spapi.search_catalog_items,
    SpapiCatalogItemsParser.parse,
    product_service.save_products,
    pause_seconds=float(settings.get("pause_seconds", 1)),
    retry_errors=tuple(exceptions_to_retry),
    auth_errors=(SellingApiForbiddenException,),
  )

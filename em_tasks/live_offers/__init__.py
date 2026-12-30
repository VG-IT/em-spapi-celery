"""Live offer checks: real-time source price and stock for ordered products.

Flow (contract: live offer checks v2): em-ops queues checks in em-products →
the dispatcher (amz-offers-task-sender ``amz_live_dispatch``) claims them
per marketplace and enqueues each on
``SpapiSingleItemOfferUpdate_<MP>`` at priority 0 → the offer worker on that
marketplace's SP-API server runs
``LiveOfferCheckProcessor``, which checks them and posts normalized results
back to em-products → em-ops reads them. Bulk checks (nobody waits for them)
go to the same queue at priority 1, 20 per message and SP-API request.

This project serves Amazon SP-API only; the dispatcher lives in em-celery.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from em_tasks.live_offers.job import WorkerJob  # noqa: F401
from em_tasks.live_offers.models import (  # noqa: F401
  AVAILABILITIES,
  ENDED,
  IN_STOCK,
  LIMITED,
  OOS,
  UNKNOWN,
  OfferCheck,
  OfferCheckResult,
  ProviderAuthError,
  ProviderThrottled,
)
from em_tasks.live_offers.processor import (  # noqa: F401
  CycleStats,
  LiveOfferCheckProcessor,
)


def build_client(config: Mapping[str, Any]):
  """em-products client from the ``[em_products]`` section."""
  from em_tasks.live_offers.em_products_api import Client

  em_products = config.get("em_products") or {}
  return Client(
    base_url=em_products.get("base_url"),
    token=em_products.get("token"),
    timeout=float(em_products.get("timeout", 30)),
  )


def build_processor(
  config: Mapping[str, Any],
  spapi_products_api_factory: Callable[[str], Any],
  recorder: Any = None,
  bulk: bool = False,
) -> LiveOfferCheckProcessor:
  """Processor that checks SP-API rows with this deployment's ``[spapi]``
  credentials (``spapi_products_api_factory(marketplace)`` returns the
  products API). ``[live_offer_check] spapi_enabled = false`` switches it off:
  the rows are then released back to em-products. ``recorder``: see
  ``SpapiOfferProvider``. ``bulk``: 20 rows per request
  (``SpapiBatchOfferProvider``)."""
  from em_tasks.live_offers.providers.spapi import SpapiBatchOfferProvider, SpapiOfferProvider

  settings = config.get("live_offer_check") or {}

  providers: dict[str, Any] = {}
  if _enabled(settings.get("spapi_enabled", "true")):
    provider = SpapiBatchOfferProvider if bulk else SpapiOfferProvider
    providers["spapi"] = provider(spapi_products_api_factory, recorder=recorder)
  return LiveOfferCheckProcessor(build_client(config), providers)


def _enabled(value: Any) -> bool:
  return str(value).strip().lower() not in ("0", "false", "no", "off", "")

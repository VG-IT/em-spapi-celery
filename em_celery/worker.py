# -*- coding: utf-8 -*-

from __future__ import absolute_import

from celery import Celery
from celery.signals import worker_process_init, worker_ready
from celery.utils.log import get_logger

logger = get_logger(__name__)

app = Celery('em_celery')
app.config_from_object('em_celery.config')
app.autodiscover_tasks(['em_celery'], force=True)


@worker_process_init.connect
def _ensure_task_stats_indices_on_worker_fork(**kwargs):
  """Once per forked worker process; ensure unified catalog/offer stats indices exist."""
  try:
    from em_celery import get_product_service
    from em_tasks.tasks.spapi_update_catalog_items_task import ensure_catalog_task_stats_index
    from em_tasks.tasks.spapi_update_item_offers_task import ensure_item_offers_product_indices

    product_service = get_product_service()
    ensure_catalog_task_stats_index(product_service)
    ensure_item_offers_product_indices(product_service)
  except Exception:
    logger.exception("ensure task stats indices on worker_process_init failed")


@worker_ready.connect
def _share_batch_offer_rate(sender=None, **kwargs):
  """Bulk checks and bulk refreshes use one getItemOffersBatch quota, so they
  take turns on one token bucket: the second waits for its token in the main
  process, as a refresh always has. With a bucket each, both are started and the
  pacer sleeps in the only pool process, where every live check waits behind it."""
  from em_celery.tasks.live_tasks import bulk_offer_check_spapi
  from em_celery.tasks.spapi_update_item_offers_task import spapi_update_item_offers

  buckets = sender.task_buckets
  buckets[bulk_offer_check_spapi.name] = buckets[spapi_update_item_offers.name]


if __name__ == '__main__':
    app.start()

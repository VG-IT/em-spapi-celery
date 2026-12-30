# -*- coding: utf-8 -*-
"""Live offer checks and catalog fill on this SP-API deployment (contract: live
offer checks v2).

em-ops queues the work in em-products. The dispatcher
(amz-offers-task-sender ``amz_live_dispatch``, one host) claims it and puts
each marketplace's rows on that marketplace's queues on the shared broker.
The workers here call SP-API with this host's ``[spapi]`` credentials and
post the results straight back to em-products. Nothing here talks to em-ops.

  SpapiSingleItemOfferUpdate_<MP>   live_offer_check_spapi(marketplace, [row]), priority 0
  SpapiSingleItemOfferUpdate_<MP>   bulk_offer_check_spapi(marketplace, rows), priority 1
  SpapiCatalogItemsUpdate_<MP>      spapi_catalog_fill(marketplace, rows), priority 0, bulk ones 1
  SpapiCatalogItemsUpdate_<MP>      spapi_catalog_search(marketplace, rows), priority 1

Live offer checks have no queue of their own: each check is one message at
priority 0 (the highest: the queue's base list) on the single-ASIN offer
queue, consumed by the offer worker ahead of the ``:1`` to ``:9`` single-ASIN
refreshes (this project's senders default to 9), and answered with one
getItemOffers request (never getItemOffersBatch). All getItemOffers requests
of the process, live checks and single-ASIN refreshes, wait on one pacer (two
seconds apart). Each settled answer, once posted to em-products, is also
written to the lowest_offer_listings ES index, like a refresh: the bulk
repricer reads that index and would otherwise undo the price em-products sets
from the check.

Bulk checks (em-ops building its product selection pool: thousands, and nobody
waits for them) come on the same queue at priority 1, after every live check
and ahead of all refreshes: the workers that read this queue are those that
can answer em-products. Up to 20 per message, checked with one
getItemOffersBatch request. Bulk checks and bulk refreshes share one rate limit
(em_celery/worker.py), and all getItemOffersBatch requests of the process wait
on one pacer (ten seconds apart).

Catalog fill likewise shares the bulk catalog queue at
priority 0 (up to 20 ASINs per message): the catalog worker takes it ahead of
the bulk catalog refreshes (``:9``).

The dispatcher stays in em-celery; task names and arguments are the same on
both sides. This project serves Amazon SP-API only (no eBay).

Deploy: live offer checks run in em-spapi-celery-offer-worker (concurrency
1); catalog fill in em-spapi-celery-catalog-worker (deploy/README.md). No unit
of their own.

Config (~/.em_celery/config.ini):

  [em_products]              ; required
  base_url = https://<em-products host>
  token = <EM_PRODUCTS_API_TOKEN>

  [catalog_fill]             ; optional
  max_retries = 3            ; throttling retries before the rows are released

  [catalog_search]           ; optional
  pause_seconds = 1          ; between the pages of a keyword search
"""

from celery.utils.log import get_task_logger

from em_tasks.catalog_fill import build_processor as build_catalog_processor
from em_tasks.catalog_search import build_processor as build_search_processor
from em_tasks.live_offers import WorkerJob, build_processor
from em_tasks.live_offers.recorder import OfferRecorder

from em_celery import get_offer_service
from em_celery.tasks.base import BaseTask
from em_celery.tasks.worker_meta import build_worker_meta
from em_celery.worker import app

logger = get_task_logger(__name__)

LIVE_OFFER_CHECK_TASK = 'live_offer_check_spapi'
BULK_OFFER_CHECK_TASK = 'bulk_offer_check_spapi'
CATALOG_FILL_TASK = 'spapi_catalog_fill'
CATALOG_SEARCH_TASK = 'spapi_catalog_search'
# Of the ES client that saves live checks. With the defaults (10 seconds, 3
# retries) one save during an ES outage holds the queue for two minutes.
OFFER_INDEX_CLIENT = {'timeout': 5, 'max_retries': 0}
_jobs = {}


def _host(task):
  return getattr(task.request, 'hostname', None) or 'unknown'


def _job(task, kind, factory, label):
  """One WorkerJob per process and kind: builds the processor lazily, retries
  a failed build, alerts on repeated failures and stops this worker when
  SP-API refuses the credentials."""
  job = _jobs.get(kind)
  if job is None:
    def alert(text):
      bot = task.bot
      if bot is None:
        logger.warning('%s', text)
        return
      bot.send_message(task.group_chat_id, text)

    def on_auth_error(error):
      # Same as the bulk SP-API tasks on SellingApiForbidden: stop this worker
      # instead of hitting a refused API with every message.
      hostname = getattr(task.request, 'hostname', None)
      if hostname:
        app.control.broadcast('shutdown', destination=[hostname])

    job = WorkerJob(lambda: factory(task), label=label, alert=alert, on_auth_error=on_auth_error)
    _jobs[kind] = job
  return job


def _build_offer_processor(task, bulk=False):
  recorder = OfferRecorder(
    task.spapi.convert_item_offers, lambda: get_offer_service(**OFFER_INDEX_CLIENT))
  return build_processor(task.cfg, spapi_products_api_factory=task.spapi.get_products_api, recorder=recorder,
                         bulk=bulk)


def _build_bulk_offer_processor(task):
  return _build_offer_processor(task, bulk=True)


def _build_search_processor(task):
  return build_search_processor(task.cfg, task.spapi, task.product_service)


def _build_catalog_processor(task):
  return build_catalog_processor(task.cfg, task.spapi, task.product_service)


# One check (one getItemOffers request) per message: the getItemOffers rate,
# as for spapi_update_single_item_offer. The provider's pacer keeps the two
# tasks together at 0.5 requests per second.
@app.task(base=BaseTask, bind=True, name=LIVE_OFFER_CHECK_TASK, acks_late=False, ignore_result=True,
          rate_limit='30/m')
def live_offer_check_spapi(self, marketplace, rows):
  stats = _job(self, 'offers', _build_offer_processor, 'LiveOfferCheck').run(
    lambda p: p.process('spapi', rows, marketplace=marketplace), host=_host(self))
  logger.info('[LiveOfferCheck] %s %s', marketplace, stats)
  return stats


# Up to 20 checks (one getItemOffersBatch request) per message, on the rate
# limit of spapi_update_item_offers (em_celery/worker.py shares its bucket).
# Acknowledged late, like that task: the next message is then chosen when this
# one is done, so a live check that came meanwhile goes first. Results of a
# message that ran twice are ignored by em-products.
@app.task(base=BaseTask, bind=True, name=BULK_OFFER_CHECK_TASK, acks_late=True, ignore_result=True,
          rate_limit='6/m')
def bulk_offer_check_spapi(self, marketplace, rows):
  stats = _job(self, 'bulk_offers', _build_bulk_offer_processor, 'BulkOfferCheck').run(
    lambda p: p.process('spapi', rows, marketplace=marketplace), host=_host(self))
  logger.info('[BulkOfferCheck] %s %s', marketplace, stats)
  return stats


@app.task(base=BaseTask, bind=True, name=CATALOG_FILL_TASK, acks_late=False, ignore_result=True,
          rate_limit='1/s')
def spapi_catalog_fill(self, marketplace, rows):
  stats = _job(self, 'catalog', _build_catalog_processor, 'CatalogFill').run(
    lambda p: p.process(marketplace, rows, worker=build_worker_meta(self.request)), host=_host(self))
  logger.info('[CatalogFill] %s %s', marketplace, stats)
  return stats


# One keyword search (up to 50 pages) per message, after catalog fill
# (priority 0) and ahead of the bulk refreshes (priority 9).
@app.task(base=BaseTask, bind=True, name=CATALOG_SEARCH_TASK, acks_late=False, ignore_result=True)
def spapi_catalog_search(self, marketplace, rows):
  stats = _job(self, 'search', _build_search_processor, 'CatalogSearch').run(
    lambda p: p.process(marketplace, rows), host=_host(self))
  logger.info('[CatalogSearch] %s %s', marketplace, stats)
  return stats

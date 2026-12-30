# -*- coding: utf-8 -*-
"""Live offer check and catalog fill tasks: names and options the em-celery
dispatcher relies on, the processors they build from this host's config, and
what happens when SP-API refuses the credentials. em-products and SP-API are
faked; no broker."""

from __future__ import annotations

from unittest import mock

import pytest

from em_celery.tasks import live_tasks
from em_celery.tasks.live_tasks import live_offer_check_spapi, spapi_catalog_fill
from em_celery.worker import app
from em_tasks.live_offers.models import ProviderAuthError

CFG = {
  'em_products': {'base_url': 'https://em-products.test', 'token': 't'},
  'spapi': {'lwa_refresh_token': 'r', 'lwa_client_id': 'i', 'lwa_client_secret': 's'},
}


@pytest.fixture(autouse=True)
def fresh_jobs(monkeypatch):
  # The catalog task remembers per process that it created the missing index.
  from em_tasks.tasks import spapi_update_catalog_items_task
  monkeypatch.setattr(spapi_update_catalog_items_task, '_missing_index_ready', False)
  live_tasks._jobs.clear()
  yield
  live_tasks._jobs.clear()


def task_self(hostname='offer-worker@mi01eu', bot=True):
  self = mock.MagicMock()
  self.cfg = CFG
  self.request.hostname = hostname
  self.bot = mock.MagicMock() if bot else None
  self.group_chat_id = '-100'
  return self


def run(task, self, *args):
  return task._get_current_object().run.__func__(self, *args)


class Stats:
  errors = []

  def as_dict(self):
    return {'received': 1}


def test_task_names_and_options_match_the_dispatcher():
  offer = app.tasks['live_offer_check_spapi']
  fill = app.tasks['spapi_catalog_fill']
  assert (offer.acks_late, offer.ignore_result, offer.rate_limit) == (False, True, '30/m')
  assert (fill.acks_late, fill.ignore_result, fill.rate_limit) == (False, True, '1/s')
  search = app.tasks['spapi_catalog_search']
  assert (search.acks_late, search.ignore_result) == (False, True)


def test_offer_check_uses_this_hosts_products_api():
  self = task_self()
  processor = mock.MagicMock()
  processor.process.return_value = Stats()
  rows = [{'id': 1, 'source_product_id': 'B000000001', 'marketplace': 'UK'}]
  with mock.patch.object(live_tasks, 'build_processor', return_value=processor) as build:
    assert run(live_offer_check_spapi, self, 'UK', rows) == {'received': 1}
    run(live_offer_check_spapi, self, 'UK', rows)
  build.assert_called_once_with(CFG, spapi_products_api_factory=self.spapi.get_products_api, recorder=mock.ANY)
  recorder = build.call_args.kwargs['recorder']
  assert recorder.convert == self.spapi.convert_item_offers
  config = {'offer_service': {'host': '127.0.0.1', 'port': 9200, 'user': '', 'password': ''}}
  with mock.patch('em_celery.get_config', return_value=config):
    service = recorder.build_offer_service()
  # A client that gives up early: an ES outage must not hold the checks up.
  assert service.esclient.transport.max_retries == 0
  assert service.esclient.transport.kwargs['timeout'] == 5
  processor.process.assert_called_with('spapi', rows, marketplace='UK')


def test_auth_error_alerts_and_stops_the_worker():
  self = task_self()
  processor = mock.MagicMock()
  processor.process.side_effect = ProviderAuthError('SP-API forbidden: 403')
  with mock.patch.object(live_tasks, 'build_processor', return_value=processor), \
       mock.patch.object(app.control, 'broadcast') as broadcast:
    assert run(live_offer_check_spapi, self, 'UK', []) is None
  broadcast.assert_called_once_with('shutdown', destination=['offer-worker@mi01eu'])
  text = self.bot.send_message.call_args[0][1]
  assert text.startswith('[LiveOfferCheckAuth] Host: offer-worker@mi01eu')


def test_failure_without_telegram_is_only_logged():
  self = task_self(bot=False)
  with mock.patch.object(live_tasks, 'build_processor', side_effect=RuntimeError('no config')):
    assert run(live_offer_check_spapi, self, 'UK', []) is None


class ProductService:
  def __init__(self):
    self.saved = {}

  def save_products(self, index, docs):
    self.saved.setdefault(index, []).extend(docs)

  def ensure_indice(self, index, settings=None):
    pass


def test_catalog_fill_saves_like_the_bulk_task_and_reports_each_row():
  """Real CatalogFillProcessor + SpapiUpdateCatalogItemsTask; SP-API search and
  em-products faked."""
  self = task_self(hostname='catalog-worker@mi01eu')
  self.product_service = ProductService()
  client = mock.MagicMock()
  client.submit_catalog_fetch_results.return_value = {'updated': 2, 'ignored': []}
  parsed = {'B000000001': {'asin': 'B000000001', 'weight': 0.4, 'lwh': 0}}
  rows = [
    {'id': 11, 'source_product_id': 'B000000001', 'marketplace': 'DE'},
    {'id': 12, 'source_product_id': 'B000000002', 'marketplace': 'DE'},
  ]
  with mock.patch('em_tasks.live_offers.build_client', return_value=client), \
       mock.patch('em_tasks.tasks.spapi_update_catalog_items_task.SpapiUpdateCatalogItemsTask.search_catalog_items',
                  return_value=parsed):
    stats = run(spapi_catalog_fill, self, 'DE', rows)

  results = client.submit_catalog_fetch_results.call_args[0][0]
  assert results == [
    {'id': 11, 'outcome': 'fetched', 'has_weight': True, 'has_dimensions': False},
    {'id': 12, 'outcome': 'not_found', 'error': 'SP-API returned no item'},
  ]
  assert [d['_id'] for d in self.product_service.saved['amz_products_api_de_v2']] == ['B000000001']
  assert [d['_id'] for d in self.product_service.saved['amz_products_missing']] == ['de:B000000002']
  assert stats['submitted'] == 2 and stats['with_weight'] == 1


def test_catalog_fill_reports_an_invalid_asin_alone_and_fetches_the_rest():
  """searchCatalogItems rejects the whole request for one invalid ASIN: that
  row alone is not found; the others are asked for again and fetched."""
  from dropshipping.spapi.exceptions import SellingApiInvalidAsinException

  self = task_self(hostname='catalog-worker@mi01eu')
  self.product_service = ProductService()
  client = mock.MagicMock()
  client.submit_catalog_fetch_results.return_value = {'updated': 3, 'ignored': []}
  rows = [
    {'id': 31, 'source_product_id': 'B000000001', 'marketplace': 'DE'},
    {'id': 32, 'source_product_id': 'B000000002', 'marketplace': 'DE'},
    {'id': 33, 'source_product_id': 'B000000003', 'marketplace': 'DE'},
  ]

  def search(spapi, marketplace, asins):
    if 'B000000002' in asins:
      message = 'B000000002 is an invalid ASIN for marketplace A1PA6795UKMFR9'
      raise SellingApiInvalidAsinException([{'code': 'InvalidInput', 'message': message}], None)
    return {asin: {'asin': asin, 'weight': 0.4, 'lwh': 0} for asin in asins}

  with mock.patch('em_tasks.live_offers.build_client', return_value=client), \
       mock.patch('em_tasks.tasks.spapi_update_catalog_items_task.SpapiUpdateCatalogItemsTask.search_catalog_items',
                  autospec=True, side_effect=lambda task, *args: search(*args)) as searched:
    run(spapi_catalog_fill, self, 'DE', rows)

  assert searched.call_count == 2
  results = {r['id']: r for r in client.submit_catalog_fetch_results.call_args[0][0]}
  assert results[31]['outcome'] == 'fetched' and results[33]['outcome'] == 'fetched'
  assert results[32]['outcome'] == 'not_found' and 'invalid ASIN' in results[32]['error']
  assert sorted(d['_id'] for d in self.product_service.saved['amz_products_api_de_v2']) == ['B000000001', 'B000000003']
  assert [d['_id'] for d in self.product_service.saved['amz_products_missing']] == ['de:B000000002']


def test_catalog_fill_releases_rows_after_max_retries():
  from sp_api.base.exceptions import SellingApiRequestThrottledException

  self = task_self(hostname='catalog-worker@mi01eu')
  self.cfg = dict(CFG, catalog_fill={'max_retries': '1'})
  self.product_service = ProductService()
  client = mock.MagicMock()
  client.submit_catalog_fetch_results.return_value = {'updated': 1}
  throttled = SellingApiRequestThrottledException([{'message': 'slow down', 'code': 'QuotaExceeded'}], None)
  rows = [{'id': 21, 'source_product_id': 'B000000001', 'marketplace': 'DE'}]
  with mock.patch('em_tasks.live_offers.build_client', return_value=client), \
       mock.patch('em_tasks.tasks.spapi_update_catalog_items_task.time.sleep'), \
       mock.patch('em_tasks.tasks.spapi_update_catalog_items_task.SpapiUpdateCatalogItemsTask.search_catalog_items',
                  side_effect=throttled) as search:
    run(spapi_catalog_fill, self, 'DE', rows)

  assert search.call_count == 2
  (result,) = client.submit_catalog_fetch_results.call_args[0][0]
  assert (result['id'], result['outcome'], result['release']) == (21, 'unknown', True)


# -*- coding: utf-8 -*-
"""Live offer check and catalog fill tasks: names and options the em-celery
dispatcher relies on, the processors they build from this host's config, and
what happens when SP-API refuses the credentials. em-products and SP-API are
faked; no broker."""

from __future__ import annotations

import json
import re
from unittest import mock

import pytest
import requests
from celery.signals import worker_ready
from celery.utils.time import rate
from kombu.utils.limits import TokenBucket

from em_celery.tasks import live_tasks
from em_celery.tasks.live_tasks import (
  bulk_offer_check_spapi,
  live_offer_check_spapi,
  spapi_catalog_fill,
  spapi_catalog_search,
)
from em_celery.tasks.spapi_update_item_offers_task import spapi_update_item_offers
from em_celery.worker import app
from em_tasks.live_offers import build_processor
from em_tasks.live_offers.models import ProviderAuthError
from em_tasks.spapi import Spapi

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
  bulk = app.tasks['bulk_offer_check_spapi']
  assert (bulk.acks_late, bulk.ignore_result, bulk.rate_limit) == (True, True, '6/m')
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
  build.assert_called_once_with(CFG, spapi_products_api_factory=self.spapi.get_products_api, recorder=mock.ANY,
                                bulk=False)
  recorder = build.call_args.kwargs['recorder']
  assert recorder.convert == self.spapi.convert_item_offers
  config = {'offer_service': {'host': '127.0.0.1', 'port': 9200, 'user': '', 'password': ''}}
  with mock.patch('em_celery.get_config', return_value=config):
    service = recorder.build_offer_service()
  # A client that gives up early: an ES outage must not hold the checks up.
  assert service.esclient.transport.max_retries == 0
  assert service.esclient.transport.kwargs['timeout'] == 5
  processor.process.assert_called_with('spapi', rows, marketplace='UK')


def test_bulk_checks_have_a_processor_of_their_own():
  from em_tasks.live_offers.providers.spapi import SpapiBatchOfferProvider, SpapiOfferProvider

  self = task_self()
  built = []
  with mock.patch.object(live_tasks, 'build_processor', side_effect=lambda *a, **k: built.append(build_processor(*a, **k)) or built[-1]):
    run(live_offer_check_spapi, self, 'UK', [])
    run(bulk_offer_check_spapi, self, 'UK', [])
    run(bulk_offer_check_spapi, self, 'UK', [])
  assert [type(p.providers['spapi']) for p in built] == [SpapiOfferProvider, SpapiBatchOfferProvider]


def test_bulk_checks_and_bulk_refreshes_share_one_rate_limit():
  # The buckets of a worker's consumer: one per task, until it is ready.
  buckets = {name: TokenBucket(rate(task.rate_limit), capacity=1)
             for name, task in app.tasks.items() if getattr(task, 'rate_limit', None)}
  worker_ready.send(sender=mock.Mock(task_buckets=buckets))
  assert buckets['bulk_offer_check_spapi'].can_consume()
  assert not buckets[spapi_update_item_offers.name].can_consume()
  assert 9 < buckets[spapi_update_item_offers.name].expected_time() <= 10
  # The live checks have their own.
  assert buckets['live_offer_check_spapi'].can_consume()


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


def http_answer(status, body):
  answer = requests.Response()
  answer.status_code = status
  answer._content = body if isinstance(body, bytes) else json.dumps(body).encode()
  return answer


def run_search(answers, **row):
  """Real processor, Spapi client and parser; only HTTP and em-products faked."""
  self = task_self(hostname='catalog-worker@mi01eu')
  self.cfg = dict(CFG, catalog_search={'pause_seconds': '0'})
  self.spapi = Spapi({'refresh_token': 'r', 'lwa_app_id': 'i', 'lwa_client_secret': 's'})
  self.product_service = ProductService()
  client = mock.MagicMock()
  client.submit_catalog_search_results.return_value = {'updated': 1, 'ignored': []}
  rows = [{'id': 41, 'marketplace': 'DE', 'keywords': 'tee kanne', 'category_id': None, 'pages': 2, **row}]
  with mock.patch('em_tasks.live_offers.build_client', return_value=client), \
       mock.patch('sp_api.base.client.Client.auth', new_callable=mock.PropertyMock), \
       mock.patch('sp_api.base.client.request', side_effect=answers) as request:
    run(spapi_catalog_search, self, 'DE', rows)
  (result,) = client.submit_catalog_search_results.call_args[0][0]
  return result, self.product_service.saved, [call.kwargs['params'] for call in request.call_args_list]


def test_catalog_search_reads_the_pages_and_saves_like_the_bulk_task():
  item = {'asin': 'B000000001', 'attributes': {'item_name': [{'value': 'Kanne'}]}, 'salesRanks': [],
          'images': [{'marketplaceId': 'm', 'images': [{'link': 'https://images.test/1.jpg'}]}]}
  result, saved, params = run_search([
    http_answer(200, {'numberOfResults': 21, 'pagination': {'nextToken': 't2'}, 'items': [item]}),
    http_answer(200, {'numberOfResults': 21, 'items': [dict(item, asin='B000000002')]}),
  ])
  assert result == {'id': 41, 'outcome': 'found', 'asins': ['B000000001', 'B000000002'], 'total_results': 21}
  assert [(p['keywords'], p['pageSize'], p.get('pageToken')) for p in params] == [
    ('tee kanne', 20, None), ('tee kanne', 20, 't2')]
  first, second = saved['amz_products_api_de_v2']
  assert (first['_id'], first['title'], first['images']) == ('B000000001', 'Kanne', ['https://images.test/1.jpg'])
  assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d', first['time'])


@pytest.mark.parametrize('answer', [
  (400, {'errors': [{'code': 'InvalidInput', 'message': 'Invalid classificationIds'}]}),
  (502, b'<html>'),
])
def test_catalog_search_refused_by_sp_api_is_not_an_empty_result(answer):
  result, saved, _ = run_search([http_answer(*answer)], category_id='77')
  assert (result['outcome'], result.get('release')) == ('unknown', None)
  assert saved == {}

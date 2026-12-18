# -*- coding: utf-8 -*-
"""Source offer reports from the single-ASIN SP-API offer task
(``SpapiSingleItemOfferUpdate_<MP>``): on by default, what reaches
em-products, and that bulk refreshes are never reported. The real
SpapiUpdateItemOffersTask and SourceOfferReporter run; SP-API, ES and
em-products are faked."""

from __future__ import annotations

from unittest import mock

import pytest

from em_celery.tasks import spapi_update_item_offers_task as offers_task
from em_celery.tasks.spapi_update_item_offers_task import (
  spapi_update_item_offers,
  spapi_update_single_item_offer,
)
from em_tasks.source_offers import SourceOfferReporter

IN_STOCK = {'B000000001': {'asin': 'B000000001', 'offers': [{'price': 12.5, 'currency': 'EUR', 'is_buybox_winner': True}],
                           'summary': '', 'time': 't'}}
# Returned with no New offers (the converter's summary is always ''): oos.
NO_OFFERS = {'B000000004': {'asin': 'B000000004', 'offers': [], 'summary': '', 'time': 't'}}
# Default fill of an ASIN missing from the response: not reported.
MISSING = {'B000000002': {'asin': 'B000000002', 'offers': [], 'summary': '', 'time': 't', 'missing': True}}
EM_PRODUCTS = {'base_url': 'https://em-products.test', 'token': 't'}
ENABLED = {'source_offers': {'report_enabled': 'true'}, 'em_products': EM_PRODUCTS}


@pytest.fixture(autouse=True)
def fresh_reporter():
  offers_task._reporter_cache.clear()
  yield
  offers_task._reporter_cache.clear()


def task_self(cfg, offers=None):
  self = mock.MagicMock()
  self.cfg = cfg
  self.request.hostname = 'offer-worker@mi01eu'
  self.spapi.get_item_offers.return_value = offers
  self.spapi.get_item_offers_batch.return_value = offers
  self.offer_service.save_item_offers.return_value = True
  return self


def run_single(self, marketplace, asin):
  return spapi_update_single_item_offer._get_current_object().run.__func__(self, marketplace, asin)


def run_bulk(self, marketplace, asins):
  return spapi_update_item_offers._get_current_object().run.__func__(self, marketplace, asins)


@pytest.mark.parametrize('cfg', [
  {},  # no [em_products] base_url
  {'source_offers': {'report_enabled': 'false'}, 'em_products': EM_PRODUCTS},
  {'source_offers': {'report_enabled': 'true'}},  # no [em_products] base_url
])
def test_no_reporter_when_turned_off_or_em_products_missing(cfg):
  assert offers_task.source_offer_reporter(task_self(cfg)) is None


@pytest.mark.parametrize('cfg', [
  {'em_products': EM_PRODUCTS},  # no [source_offers] section
  {'source_offers': {'timeout': '3'}, 'em_products': EM_PRODUCTS},
])
def test_reporting_is_on_by_default(cfg):
  assert isinstance(offers_task.source_offer_reporter(task_self(cfg)), SourceOfferReporter)


def test_reporter_uses_the_configured_timeout_and_live_origin():
  cfg = {'source_offers': {'report_enabled': 'true', 'timeout': '3'}, 'em_products': EM_PRODUCTS}
  reporter = offers_task.source_offer_reporter(task_self(cfg))
  assert isinstance(reporter, SourceOfferReporter)
  assert reporter.client.timeout == 3.0
  assert reporter.origin == 'live'
  assert offers_task.source_offer_reporter(task_self(cfg)) is reporter  # once per process


@pytest.mark.parametrize('offers, availability', [(IN_STOCK, 'in_stock'), (NO_OFFERS, 'oos')])
def test_single_asin_refresh_is_reported(offers, availability):
  client = mock.MagicMock()
  client.report_source_offers.return_value = {'recorded': 1, 'events': 1, 'ignored': []}
  asin = next(iter(offers))
  self = task_self(ENABLED, offers)
  with mock.patch.object(offers_task, 'build_client', return_value=client):
    run_single(self, 'de', asin)

  self.spapi.get_item_offers.assert_called_once_with('de', asin, 'new')
  self.offer_service.save_item_offers.assert_called_once()
  (rows,), kwargs = client.report_source_offers.call_args
  assert kwargs == {'origin': 'live'}
  assert [(r['source'], r['source_product_id'], r['availability']) for r in rows] == [('AMZ_DE', asin, availability)]
  if availability == 'in_stock':
    assert (rows[0]['price'], rows[0]['currency']) == (12.5, 'EUR')


def test_missing_asin_is_not_reported():
  client = mock.MagicMock()
  with mock.patch.object(offers_task, 'build_client', return_value=client):
    run_single(task_self(ENABLED, MISSING), 'de', 'B000000002')
  client.report_source_offers.assert_not_called()


def test_bulk_refresh_is_never_reported():
  client = mock.MagicMock()
  self = task_self(ENABLED, {**IN_STOCK, **NO_OFFERS})
  with mock.patch.object(offers_task, 'build_client', return_value=client):
    run_bulk(self, 'de', ['B000000001', 'B000000004'])
  self.offer_service.save_item_offers.assert_called_once()
  client.report_source_offers.assert_not_called()


def test_em_products_down_does_not_fail_the_refresh():
  client = mock.MagicMock()
  client.report_source_offers.side_effect = RuntimeError('em-products down')
  self = task_self(ENABLED, IN_STOCK)
  with mock.patch.object(offers_task, 'build_client', return_value=client):
    run_single(self, 'de', 'B000000001')
  self.offer_service.save_item_offers.assert_called_once()

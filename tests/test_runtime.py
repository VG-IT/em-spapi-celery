# -*- coding: utf-8 -*-
"""Worker settings read by deploy/bin/run-worker.sh."""

from __future__ import annotations

import pytest

from em_celery.runtime import get_worker_settings

ENV = (
  'CELERY_QUEUES', 'CELERY_CONCURRENCY',
  'CELERY_CATALOG_QUEUES', 'CELERY_CATALOG_CONCURRENCY',
  'CELERY_OFFER_QUEUES', 'CELERY_OFFER_CONCURRENCY',
  'CELERY_CATALOG_FILL_QUEUES', 'CELERY_CATALOG_FILL_CONCURRENCY',
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
  for name in ENV:
    monkeypatch.delenv(name, raising=False)


def test_bulk_workers_unchanged(monkeypatch):
  monkeypatch.setenv('CELERY_OFFER_QUEUES', 'SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_UK:9')
  monkeypatch.setenv('CELERY_OFFER_CONCURRENCY', '4')
  offer = get_worker_settings('offer')
  assert (offer['queues'], offer['concurrency'], offer['node_name']) == (
    'SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_UK', '1', 'offer-worker@%n')
  catalog = get_worker_settings('catalog')
  assert (catalog['queues'], catalog['concurrency']) == ('SpapiCatalogItemsUpdate_US', '2')


@pytest.mark.parametrize('name', ['CELERY_OFFER_CONCURRENCY', 'CELERY_CONCURRENCY'])
def test_offer_worker_always_runs_one_process(monkeypatch, caplog, name):
  monkeypatch.setenv(name, '4')
  assert get_worker_settings('offer')['concurrency'] == '1'
  assert 'concurrency 4 ignored' in caplog.text


def test_catalog_fill_follows_the_bulk_catalog_marketplaces(monkeypatch):
  monkeypatch.setenv('CELERY_CATALOG_QUEUES', 'SpapiCatalogItemsUpdate_UK:3')
  monkeypatch.setenv('CELERY_CONCURRENCY', '4')  # legacy: not applied to catalog fill
  fill = get_worker_settings('catalog_fill')
  assert (fill['queues'], fill['concurrency'], fill['node_name']) == (
    'SpapiCatalogFill_UK', '1', 'catalog-fill-worker@%n')


def test_catalog_fill_explicit_queues(monkeypatch):
  monkeypatch.setenv('CELERY_CATALOG_FILL_QUEUES', 'SpapiCatalogFill_DE')
  monkeypatch.setenv('CELERY_CATALOG_FILL_CONCURRENCY', '2')
  fill = get_worker_settings('catalog_fill')
  assert (fill['queues'], fill['concurrency']) == ('SpapiCatalogFill_DE', '2')


def test_live_offer_checks_have_no_worker_type_of_their_own():
  # They arrive at priority 0 on the offer worker's SpapiSingleItemOfferUpdate_<MP>.
  with pytest.raises(ValueError):
    get_worker_settings('live_offer')


def test_combined_legacy_queue_list(monkeypatch):
  monkeypatch.setenv('CELERY_QUEUES', ','.join([
    'SpapiCatalogItemsUpdate_US', 'SpapiItemOffersUpdate_US', 'SpapiItemOffersUpdate_ES',
    'SpapiCatalogFill_ES',
  ]))
  assert get_worker_settings('catalog')['queues'] == 'SpapiCatalogItemsUpdate_US'
  assert get_worker_settings('offer')['queues'] == 'SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_ES'
  assert get_worker_settings('catalog_fill')['queues'] == 'SpapiCatalogFill_ES'


def test_unknown_type():
  with pytest.raises(ValueError):
    get_worker_settings('beat')

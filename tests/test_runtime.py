# -*- coding: utf-8 -*-
"""Worker settings read by deploy/bin/run-worker.sh."""

from __future__ import annotations

import pytest

from em_celery.runtime import get_worker_settings

ENV = (
  'CELERY_QUEUES', 'CELERY_CONCURRENCY',
  'CELERY_CATALOG_QUEUES', 'CELERY_CATALOG_CONCURRENCY',
  'CELERY_OFFER_QUEUES', 'CELERY_OFFER_CONCURRENCY',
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


@pytest.mark.parametrize('name', ['live_offer', 'catalog_fill'])
def test_live_checks_and_catalog_fill_have_no_worker_type_of_their_own(name):
  # They arrive at priority 0 on the offer worker's SpapiSingleItemOfferUpdate_<MP>
  # and the catalog worker's SpapiCatalogItemsUpdate_<MP>.
  with pytest.raises(ValueError):
    get_worker_settings(name)


def test_combined_legacy_queue_list(monkeypatch):
  monkeypatch.setenv('CELERY_QUEUES', ','.join([
    'SpapiCatalogItemsUpdate_US:9', 'SpapiItemOffersUpdate_US', 'SpapiItemOffersUpdate_ES',
  ]))
  assert get_worker_settings('catalog')['queues'] == 'SpapiCatalogItemsUpdate_US'
  assert get_worker_settings('offer')['queues'] == 'SpapiItemOffersUpdate_US,SpapiItemOffersUpdate_ES'


def test_unknown_type():
  with pytest.raises(ValueError):
    get_worker_settings('beat')

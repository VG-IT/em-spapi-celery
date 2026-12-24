# -*- coding: utf-8 -*-
"""Single-ASIN offer fetch via getItemOffers must match the batch path."""

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from click.testing import CliRunner

from dropshipping.utils.offer_services import EsOfferService

from em_tasks.spapi import Spapi, marketplaceIdList
from em_tasks.tasks.spapi_update_item_offers_task import SpapiUpdateItemOffersTask


ASIN = 'B000P6Q7MY'
MARKETPLACE_ID = marketplaceIdList['US']


def _single_payload():
  return {
    'ASIN': ASIN,
    'MarketplaceId': MARKETPLACE_ID,
    'ItemCondition': 'New',
    'status': 'Success',
    'Identifier': {
      'MarketplaceId': MARKETPLACE_ID,
      'ASIN': ASIN,
      'ItemCondition': 'New',
    },
    'Summary': {'TotalOfferCount': 2},
    'Offers': [
      {
        'SubCondition': 'new',
        'SellerFeedbackRating': {
          'SellerPositiveFeedbackRating': 98.0,
          'FeedbackCount': 100,
        },
        'ShippingTime': {
          'minimumHours': 24,
          'maximumHours': 48,
          'availabilityType': 'NOW',
        },
        'ListingPrice': {'CurrencyCode': 'USD', 'Amount': 19.99},
        'Shipping': {'CurrencyCode': 'USD', 'Amount': 3.99},
        'ShipsFrom': {'Country': 'US', 'State': 'CA'},
        'IsFulfilledByAmazon': True,
        'PrimeInformation': {'IsPrime': True, 'IsNationalPrime': True},
        'IsBuyBoxWinner': True,
        'SellerId': 'A1',
        'IsFeaturedMerchant': True,
      },
      {
        'SubCondition': 'new',
        'ListingPrice': {'CurrencyCode': 'USD', 'Amount': 21.0},
        'Shipping': {'CurrencyCode': 'USD', 'Amount': 0.0},
        'ShipsFrom': {'Country': 'GB'},
        'SellerId': 'A2',
      },
    ],
  }


def _batch_envelope(payload, condition='new'):
  return {'responses': [{
    'request': {
      'Asin': ASIN,
      'MarketplaceId': MARKETPLACE_ID,
      'ItemCondition': condition,
    },
    'body': {'payload': payload},
  }]}


def _strip_time(result):
  cleaned = {}
  for asin, row in result.items():
    row = dict(row)
    row.pop('time', None)
    cleaned[asin] = row
  return cleaned


class FakeProductsApi():
  def __init__(self, payload):
    self.payload = payload
    self.single_calls = []
    self.batch_calls = []

  def get_item_offers(self, asin, item_condition, **kwargs):
    self.single_calls.append((asin, item_condition, kwargs))
    return SimpleNamespace(payload=self.payload)

  def get_item_offers_batch(self, requests):
    self.batch_calls.append(requests)
    return SimpleNamespace(payload=_batch_envelope(self.payload))


def build_spapi(payload):
  spapi = Spapi({
    'refresh_token': 'refresh',
    'lwa_app_id': 'app-id',
    'lwa_client_secret': 'secret',
  })
  fake_api = FakeProductsApi(payload)
  spapi._sp_products_apis['US'] = fake_api
  return spapi, fake_api


class FakeOfferService():
  def __init__(self):
    self.saved = []

  def save_item_offers(self, offer_type, offers, marketplace, condition):
    self.saved.append((offer_type, offers, marketplace, condition))
    return True


class SingleItemOfferConversionTest(unittest.TestCase):

  def test_single_conversion_matches_batch_document(self):
    spapi, fake_api = build_spapi(_single_payload())

    single = spapi.get_item_offers('us', ASIN, 'new')

    batch = spapi.get_item_offers_batch('us', [ASIN], 'new')

    self.assertEqual(_strip_time(batch), _strip_time(single))
    self.assertEqual([(ASIN, 'new', {'MarketplaceId': MARKETPLACE_ID})],
                     fake_api.single_calls)
    self.assertEqual(1, len(fake_api.batch_calls))
    self.assertEqual(1, len(single))
    self.assertEqual([], fake_api.batch_calls[0][0].get('errors', []))

    # Same ES-facing fields as the batch converter produces.
    row = single[ASIN]
    self.assertEqual('', row['summary'])
    self.assertEqual(2, len(row['offers']))
    first = row['offers'][0]
    self.assertEqual(19.99, first['product_price'])
    self.assertEqual(3.99, first['shipping_price'])
    self.assertEqual(23.98, first['price'])
    self.assertTrue(first['is_buybox_winner'])
    self.assertTrue(first['domestic'])
    self.assertEqual('us', first['ships_from'])
    second = row['offers'][1]
    self.assertEqual('uk', second['ships_from'])
    self.assertFalse(second['domestic'])


class SingleItemOfferTaskTest(unittest.TestCase):

  def setUp(self):
    SpapiUpdateItemOffersTask.task_stats.clear()
    SpapiUpdateItemOffersTask.minute_bucket = None
    SpapiUpdateItemOffersTask._last_task_finish_ts = None

  def test_single_mode_uses_get_item_offers_and_saves_same_doc(self):
    spapi, _ = build_spapi(_single_payload())
    offer_service = FakeOfferService()

    SpapiUpdateItemOffersTask(
      spapi, offer_service, 'us', [ASIN], 'new', single=True,
    ).run()

    self.assertEqual(1, len(offer_service.saved))
    offer_type, offers, marketplace, condition = offer_service.saved[0]
    self.assertEqual('lowest_offer_listings', offer_type)
    self.assertEqual('us', marketplace)
    self.assertEqual('new', condition)
    self.assertEqual([ASIN], list(offers.keys()))
    self.assertEqual(2, len(offers[ASIN]['offers']))

  def test_batch_mode_saves_the_shipping_time_as_sent(self):
    delayed = 'B000000002'
    delayed_payload = _single_payload()
    delayed_payload['ASIN'] = delayed
    delayed_payload['Offers'][0]['ShippingTime'] = {
      'minimumHours': 0,
      'maximumHours': 36,
      'availabilityType': 'FUTURE_WITH_DATE',
      'availableDate': '2027-01-05T00:00:00Z',
    }
    spapi, fake_api = build_spapi(None)
    responses = _batch_envelope(_single_payload())['responses']
    [other] = _batch_envelope(delayed_payload)['responses']
    other['request']['Asin'] = delayed
    fake_api.get_item_offers_batch = lambda requests: SimpleNamespace(
      payload={'responses': responses + [other]})
    documents = []
    service = EsOfferService('127.0.0.1', 9200, '', '')

    with mock.patch.object(service, '_bulk', side_effect=lambda docs: documents.extend(docs) or True):
      SpapiUpdateItemOffersTask(spapi, service, 'us', [ASIN, delayed], 'new').run()

    shipping_times = {
      document['_id']: [offer['shipping_time'] for offer in json.loads(document['_source']['offers'])]
      for document in documents
    }
    not_sent = {'min': 0, 'max': 0, 'availability_type': None}
    self.assertEqual({
      ASIN: [
        {'min': 1, 'max': 2, 'availability_type': 'NOW', 'min_hours': 24, 'max_hours': 48},
        not_sent,
      ],
      delayed: [
        {
          'min': 0, 'max': 1, 'availability_type': 'FUTURE_WITH_DATE',
          'min_hours': 0, 'max_hours': 36, 'available_date': '2027-01-05T00:00:00Z',
        },
        not_sent,
      ],
    }, shipping_times)

  def test_single_mode_rejects_multiple_asins(self):
    with self.assertRaises(ValueError):
      SpapiUpdateItemOffersTask(
        None, None, 'us', ['B000000001', 'B000000002'], 'new', single=True)


class SingleItemOfferCeleryTaskTest(unittest.TestCase):

  def test_task_runs_business_task_in_single_mode(self):
    from em_celery.tasks import spapi_update_item_offers_task as mod

    self_ = mock.MagicMock()
    self_.request.hostname = 'offer-worker@testhost'
    with mock.patch.object(mod, 'build_worker_meta', return_value={'worker_id': 'w', 'pid': 1}), \
         mock.patch.object(mod, 'source_offer_reporter', return_value='reporter'), \
         mock.patch.object(mod, 'SpapiUpdateItemOffersTask') as MockBiz:
      fn = mod.spapi_update_single_item_offer._get_current_object().run.__func__
      fn(self_, 'us', ASIN, 'new')

    MockBiz.assert_called_once_with(
      self_.spapi,
      self_.offer_service,
      'us',
      [ASIN],
      'new',
      product_service=self_.product_service,
      worker={'worker_id': 'w', 'pid': 1},
      single=True,
      reporter='reporter',
    )
    MockBiz.return_value.run.assert_called_once_with()


class SingleItemOfferSenderCliTest(unittest.TestCase):

  def test_cli_enqueues_single_task_on_offer_queue(self):
    from em_celery.tools import spapi_fetch_item_offers as tool

    with mock.patch.object(tool, 'configure_sender'), \
         mock.patch.object(tool, 'normalize_broker', return_value='redis://broker/0'), \
         mock.patch.object(tool, 'broker_connection', return_value='conn') as mock_conn, \
         mock.patch.object(tool, 'spapi_update_single_item_offer') as mock_task:
      mock_task.apply_async.return_value.id = 'task-123'
      result = CliRunner().invoke(
        tool.fetch_item_offers, ['-b', 'redis://broker/0', '-m', 'us', '-a', ASIN])

    self.assertEqual(0, result.exit_code, result.output)
    mock_conn.assert_called_once_with('redis://broker/0')
    mock_task.apply_async.assert_called_once_with(
      args=('us', ASIN, 'new'),
      queue='SpapiSingleItemOfferUpdate_US',
      connection='conn',
    )

  def test_cli_rejects_invalid_asin(self):
    from em_celery.tools import spapi_fetch_item_offers as tool

    with mock.patch.object(tool, 'configure_sender'), \
         mock.patch.object(tool, 'normalize_broker', return_value='redis://broker/0'), \
         mock.patch.object(tool, 'broker_connection'), \
         mock.patch.object(tool, 'spapi_update_single_item_offer') as mock_task:
      result = CliRunner().invoke(
        tool.fetch_item_offers, ['-b', 'redis://broker/0', '-a', 'bad'])

    self.assertEqual(1, result.exit_code)
    mock_task.apply_async.assert_not_called()


if __name__ == '__main__':
  unittest.main()

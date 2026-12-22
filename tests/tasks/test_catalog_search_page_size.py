# -*- coding: utf-8 -*-
"""searchCatalogItems pages identifier searches (10 items by default): the
request must ask for one page that holds every ASIN."""

import unittest
from unittest import mock

from em_tasks.spapi import CATALOG_SEARCH_MAX_PAGE_SIZE, Spapi


def _search_params(asins, **kwargs):
  spapi = Spapi(credentials={})
  api = mock.Mock()
  api.search_catalog_items.return_value = {'items': []}
  with mock.patch.object(Spapi, 'get_catalog_items_api', return_value=api):
    spapi.search_catalog_items(asins, marketplace='de', **kwargs)
  return api.search_catalog_items.call_args.kwargs


class CatalogSearchPageSizeTest(unittest.TestCase):

  def test_identifier_search_asks_for_every_asin_in_one_page(self):
    asins = ['B0000000%02d' % i for i in range(20)]
    params = _search_params(asins)
    self.assertEqual(params['identifiers'], ','.join(asins))
    self.assertEqual(params['identifiersType'], 'ASIN')
    self.assertEqual(params['pageSize'], 20)

  def test_page_size_follows_a_short_list(self):
    self.assertEqual(_search_params(['B000000001', 'B000000002', 'B000000003'])['pageSize'], 3)

  def test_page_size_never_exceeds_the_api_maximum(self):
    asins = ['B0000000%02d' % i for i in range(25)]
    self.assertEqual(_search_params(asins)['pageSize'], CATALOG_SEARCH_MAX_PAGE_SIZE)

  def test_keyword_search_keeps_its_page_size(self):
    params = _search_params(['shoes'], search_type='keywords')
    self.assertEqual(params['keywords'], 'shoes')
    self.assertEqual(params['pageSize'], 20)


if __name__ == '__main__':
  unittest.main()

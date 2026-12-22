# -*- coding: utf-8 -*-
"""Spapi.search_catalog_items turns a 400 about an invalid ASIN into
SellingApiInvalidAsinException (what catalog isolating keys on) and passes
other 400s through, even one with an empty error list."""

import unittest
from unittest import mock

from sp_api.base.exceptions import SellingApiBadRequestException

from dropshipping.spapi.exceptions import SellingApiInvalidAsinException
from em_tasks.spapi import Spapi
from em_tasks.tasks.spapi_update_catalog_items_task import _describe, _is_invalid_asin, _named


def _search_raising(error):
  spapi = Spapi(credentials={})
  api = mock.Mock()
  api.search_catalog_items.side_effect = error
  with mock.patch.object(Spapi, 'get_catalog_items_api', return_value=api):
    spapi.search_catalog_items(['B000000001', 'B000000002'], marketplace='de')


class CatalogSearchInvalidAsinTest(unittest.TestCase):

  def test_invalid_asin_400_is_converted_and_names_the_asin(self):
    message = 'B000000002 is an invalid ASIN for marketplace A1PA6795UKMFR9'
    with self.assertRaises(SellingApiInvalidAsinException) as raised:
      _search_raising(SellingApiBadRequestException([{'code': 'InvalidInput', 'message': message}], {'h': 'x'}))
    error = raised.exception
    self.assertTrue(_is_invalid_asin(error))
    self.assertEqual(_named(['B000000001', 'B000000002'], error), ['B000000002'])

  def test_other_400_passes_through_and_is_not_about_asins(self):
    with self.assertRaises(SellingApiBadRequestException) as raised:
      _search_raising(SellingApiBadRequestException([{'code': 'InvalidInput', 'message': 'Invalid marketplaceIds'}], {}))
    self.assertNotIsInstance(raised.exception, SellingApiInvalidAsinException)
    self.assertFalse(_is_invalid_asin(raised.exception))

  def test_empty_error_list_is_a_bad_request_not_an_attribute_error(self):
    with self.assertRaises(SellingApiBadRequestException) as raised:
      _search_raising(SellingApiBadRequestException([], {'x-amzn-RequestId': 'secret-header'}))
    self.assertNotIn('secret-header', _describe(raised.exception))


if __name__ == '__main__':
  unittest.main()

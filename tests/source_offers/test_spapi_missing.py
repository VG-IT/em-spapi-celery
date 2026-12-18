"""Spapi.get_item_offers_batch marks the entries it default-fills for ASINs
missing from the response, so source offer reports skip them."""

from __future__ import annotations

import importlib.util
import os
import sys
import types

import pytest

from tests.source_offers.conftest import ROOT, _module


class SellingApiError(Exception):
  def __init__(self, *args, **kwargs):
    super().__init__(*args)
    self.message = str(args[0]) if args else ""


EXCEPTIONS = [
  "SellingApiTooLargeException",
  "SellingApiStateConflictException",
  "SellingApiUnsupportedFormatException",
  "SellingApiException",
  "SellingApiBadRequestException",
  "SellingApiNotFoundException",
  "SellingApiForbiddenException",
  "SellingApiRequestThrottledException",
  "SellingApiServerException",
  "SellingApiTemporarilyUnavailableException",
]


@pytest.fixture
def spapi_module(monkeypatch):
  exceptions = {name: type(name, (SellingApiError,), {}) for name in EXCEPTIONS}
  stubs = {
    "sp_api": _module("sp_api"),
    "sp_api.base": _module("sp_api.base"),
    "sp_api.base.exceptions": _module("sp_api.base.exceptions", **exceptions),
    "dropshipping": _module("dropshipping"),
    "dropshipping.spapi": _module(
      "dropshipping.spapi", base=object(), CatalogItems=object, CatalogItemsVersion=object, Products=object
    ),
    "dropshipping.spapi.exceptions": _module(
      "dropshipping.spapi.exceptions", SellingApiInvalidAsinException=type("InvalidAsin", (SellingApiError,), {})
    ),
    "dropshipping.utils": _module("dropshipping.utils"),
    "dropshipping.utils.offer_converters": _module(
      "dropshipping.utils.offer_converters",
      SpItemOfferConverter=object,
      SpCompetitiveOfferConverter=object,
      SpItemOfferBatchConverter=lambda: None,
    ),
  }
  for name, module in stubs.items():
    monkeypatch.setitem(sys.modules, name, module)
  path = os.path.join(ROOT, "em_tasks", "spapi", "__init__.py")
  spec = importlib.util.spec_from_file_location("em_tasks_spapi_under_test", path)
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


class Converter:
  def __init__(self, result):
    self.result = result

  def convert(self, responses):
    return dict(self.result)


def test_default_filled_entries_are_marked_missing(spapi_module):
  returned = {"asin": "B000000001", "offers": [], "summary": "", "time": "t"}
  spapi = spapi_module.Spapi({})
  spapi.sp_item_offer_batch_converter = Converter({"B000000001": returned})
  spapi.get_products_api = lambda marketplace: types.SimpleNamespace(get_item_offers_batch=lambda requests: object())

  offers = spapi.get_item_offers_batch("us", ["B000000001", "B000000002"], "New")

  assert "missing" not in offers["B000000001"]
  assert offers["B000000002"]["missing"] is True
  assert (offers["B000000002"]["offers"], offers["B000000002"]["summary"]) == ([], "")


def test_single_asin_default_fill_is_marked_missing(spapi_module):
  other = {"asin": "B000000009", "offers": [], "summary": "", "time": "t"}
  spapi = spapi_module.Spapi({})
  spapi.sp_item_offer_batch_converter = Converter({"B000000009": other})
  spapi.get_products_api = lambda marketplace: types.SimpleNamespace(
    get_item_offers=lambda asin, condition, MarketplaceId=None: types.SimpleNamespace(payload={})
  )

  offers = spapi.get_item_offers("us", "B000000001", "New")

  assert offers["B000000001"]["missing"] is True
  assert "missing" not in offers["B000000009"]


def test_single_asin_request_waits_on_the_shared_get_item_offers_pacer(spapi_module, monkeypatch):
  from em_tasks.live_offers.providers import spapi as provider_module

  events = []
  monkeypatch.setattr(
    provider_module, "GET_ITEM_OFFERS_PACER", types.SimpleNamespace(wait=lambda: events.append("wait"))
  )
  spapi = spapi_module.Spapi({})
  spapi.sp_item_offer_batch_converter = Converter({})

  def get_item_offers(asin, condition, MarketplaceId=None):
    events.append("request")
    return types.SimpleNamespace(payload={})

  spapi.get_products_api = lambda marketplace: types.SimpleNamespace(get_item_offers=get_item_offers)
  spapi.get_item_offers("us", "B000000001", "New")
  assert events == ["wait", "request"]

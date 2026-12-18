from __future__ import annotations

from em_tasks.catalog_fill.info import has_dimensions, has_weight

ZERO_DIMENSIONS = [
  {
    "marketplaceId": "A1VC38T7YXB528",
    "package": {
      "height": {"unit": "inches", "value": 0.0},
      "weight": {"unit": "pounds", "value": 0.0},
    },
  }
]


def test_zero_document_has_nothing():
  doc = {
    "weight": 0,
    "lwh": 0,
    "item_weight": 0,
    "item_package_weight": 0,
    "item_dimensions": {},
    "item_package_dimensions": {},
    "dimensions": ZERO_DIMENSIONS,
    "attributes": {},
  }
  assert not has_weight(doc) and not has_dimensions(doc)


def test_weight_from_any_source():
  assert has_weight({"item_package_weight": 0.42})
  assert has_weight({"attributes": {"item_weight": [{"unit": "grams", "value": 300}]}})
  assert has_weight(
    {"dimensions": [{"item": {"weight": {"unit": "pounds", "value": 1.2}}}]}
  )
  assert not has_weight(None)


def test_dimensions_from_any_source():
  assert has_dimensions({"lwh": 12})
  assert has_dimensions(
    {"item_package_dimensions": {"length": {"unit": "centimeters", "value": 30}}}
  )
  assert has_dimensions(
    {"dimensions": [{"package": {"width": {"unit": "inches", "value": 3}}}]}
  )
  assert not has_dimensions({"item_dimensions": {"length": {"value": 0}}})

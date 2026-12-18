"""Whether a parsed SP-API catalog item (SpapiCatalogItemsParser output, as
saved to ``amz_products_api_<mp>_v2``) carries a weight / dimensions.

Pure functions: imported by SpapiUpdateCatalogItemsTask, no SP-API imports.
"""

from __future__ import annotations

from typing import Any, Mapping

_EDGES = ("length", "width", "height")


def _positive(value: Any) -> bool:
  if isinstance(value, Mapping):
    value = value.get("value")
  try:
    return float(value) > 0
  except (TypeError, ValueError):
    return False


def _first(attributes: Mapping[str, Any], key: str) -> Any:
  value = attributes.get(key)
  if isinstance(value, list):
    return value[0] if value else None
  return value


def _dimension_sections(info: Mapping[str, Any]) -> list[Mapping[str, Any]]:
  """``dimensions`` includedData: [{marketplaceId, package: {...}, item: {...}}]."""
  sections = []
  for entry in info.get("dimensions") or []:
    if isinstance(entry, Mapping):
      for key in ("package", "item"):
        if isinstance(entry.get(key), Mapping):
          sections.append(entry[key])
  return sections


def has_weight(info: Mapping[str, Any]) -> bool:
  if not isinstance(info, Mapping):
    return False
  if any(
    _positive(info.get(k)) for k in ("weight", "item_package_weight", "item_weight")
  ):
    return True
  attributes = info.get("attributes") or {}
  if isinstance(attributes, Mapping) and any(
    _positive(_first(attributes, k)) for k in ("item_package_weight", "item_weight")
  ):
    return True
  return any(_positive(section.get("weight")) for section in _dimension_sections(info))


def has_dimensions(info: Mapping[str, Any]) -> bool:
  if not isinstance(info, Mapping):
    return False
  if _positive(info.get("lwh")):
    return True
  candidates: list[Any] = [
    info.get("item_package_dimensions"),
    info.get("item_dimensions"),
  ]
  attributes = info.get("attributes") or {}
  if isinstance(attributes, Mapping):
    candidates += [
      _first(attributes, "item_package_dimensions"),
      _first(attributes, "item_dimensions"),
    ]
  candidates += _dimension_sections(info)
  return any(
    isinstance(c, Mapping) and any(_positive(c.get(edge)) for edge in _EDGES)
    for c in candidates
  )

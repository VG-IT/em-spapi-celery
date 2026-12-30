from __future__ import annotations

from types import SimpleNamespace

import pytest

from em_tasks.catalog_search.processor import CatalogSearchProcessor
from em_tasks.live_offers.models import ProviderAuthError


class Throttled(Exception):
  pass


class Forbidden(Exception):
  pass


class FakeClient:
  def __init__(self):
    self.results = []

  def submit_catalog_search_results(self, rows):
    self.results.extend(rows)
    return {"updated": len(rows)}


def page(asins, token=None, total=None):
  payload = {"items": [{"asin": a} for a in asins], "numberOfResults": total}
  if token:
    payload["pagination"] = {"nextToken": token}
  return SimpleNamespace(payload=payload)


def build(answers):
  calls, saved = [], []
  client = FakeClient()

  def search(words, **params):
    calls.append((words, params))
    answer = answers[len(calls) - 1]
    if isinstance(answer, Exception):
      raise answer
    return answer

  processor = CatalogSearchProcessor(
    client, search, lambda r: {i["asin"]: dict(i) for i in r.payload["items"]},
    lambda index, products: saved.append((index, [p["_id"] for p in products])),
    retry_errors=(Throttled,), auth_errors=(Forbidden,), sleep=lambda s: None,
  )
  return processor, client, calls, saved


def row(**extra):
  return {"id": 1, "marketplace": "DE", "keywords": "tee kanne", "category_id": None, "pages": 5} | extra


def test_follows_pages_saves_each_and_reports_asins_in_order():
  processor, client, calls, saved = build([page(["B2", "B1"], "t2", 3), page(["B1", "B3"])])
  stats = processor.process("de", [row(category_id="77")])

  assert client.results == [{"id": 1, "outcome": "found", "asins": ["B2", "B1", "B3"], "total_results": 3}]
  assert calls[0] == (["tee kanne"], {"marketplace": "DE", "search_type": "keywords", "classificationIds": "77"})
  assert calls[1][1]["pageToken"] == "t2"
  assert saved == [("amz_products_api_de_v2", ["B2", "B1"]), ("amz_products_api_de_v2", ["B1", "B3"])]
  assert (stats.found, stats.asins) == (1, 3)


def test_stops_at_the_pages_asked_for_and_reports_an_empty_search():
  processor, client, calls, _ = build([page(["B1"], "t2")])
  processor.process("DE", [row(pages=1)])
  assert len(calls) == 1 and client.results[0]["asins"] == ["B1"]

  processor, client, _, saved = build([page([], total=0)])
  processor.process("DE", [row()])
  assert client.results == [{"id": 1, "outcome": "found", "asins": [], "total_results": 0}]
  assert saved == []


def test_throttling_releases_and_other_errors_count():
  processor, client, _, _ = build([Throttled(), ValueError("x")])
  stats = processor.process("DE", [row(), row(id=2)])
  assert client.results[0]["release"] is True
  assert "release" not in client.results[1] and client.results[1]["error"] == "ValueError: x"
  assert (stats.released, stats.errors) == (1, ["ValueError: x"])


def test_refused_credentials_release_everything_left():
  processor, client, calls, _ = build([Forbidden("no")])
  with pytest.raises(ProviderAuthError):
    processor.process("DE", [row(), row(id=2)])
  assert [(r["id"], r["release"]) for r in client.results] == [(1, True), (2, True)]
  assert len(calls) == 1


def test_a_search_of_another_marketplace_goes_back():
  processor, client, calls, _ = build([])
  processor.process("DE", [row(marketplace="JP")])
  assert client.results[0]["release"] is True and calls == []

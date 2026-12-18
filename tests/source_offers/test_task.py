"""SpapiUpdateItemOffersTask hands what it fetched to the reporter after the ES
save, whatever the save did, and never lets the reporter break the run."""

from __future__ import annotations

import pytest

OFFERS = {
  "B000000001": {"asin": "B000000001", "offers": [{"price": 9.0, "currency": "USD"}], "summary": "", "time": "t"},
}


class FakeSpapi:
  def __init__(self, result=None, errors=()):
    self.result = OFFERS if result is None else result
    self.errors = list(errors)
    self.calls = []

  def get_item_offers_batch(self, marketplace, asins, condition):
    self.calls.append((marketplace, list(asins), condition))
    if self.errors:
      raise self.errors.pop(0)
    return self.result


class FakeOfferService:
  def __init__(self, result=True, error=None, log=None):
    self.result, self.error, self.log = result, error, log if log is not None else []

  def save_item_offers(self, offer_type, offers, marketplace, condition):
    self.log.append(("save", offer_type, marketplace, condition))
    if self.error:
      raise self.error
    return self.result


class FakeReporter:
  def __init__(self, log=None, error=None):
    self.log = log if log is not None else []
    self.error = error

  def report(self, marketplace, offers):
    self.log.append(("report", marketplace, offers))
    if self.error:
      raise self.error


class NoCleanup:
  """product_service stand-in; unused without a worker."""


def build(task_module, spapi=None, offer_service=None, reporter=None, **kwargs):
  return task_module.SpapiUpdateItemOffersTask(
    spapi or FakeSpapi(),
    offer_service or FakeOfferService(),
    "US",
    ["B000000001"],
    "New",
    product_service=NoCleanup(),
    reporter=reporter,
    **kwargs,
  )


def test_reports_after_a_successful_save(task_module):
  log = []
  task = build(task_module, offer_service=FakeOfferService(log=log), reporter=FakeReporter(log))
  assert task.run() is OFFERS
  assert log == [("save", "lowest_offer_listings", "us", "new"), ("report", "us", OFFERS)]


@pytest.mark.parametrize("service", [
  lambda log: FakeOfferService(result=False, log=log),
  lambda log: FakeOfferService(error=RuntimeError("es down"), log=log),
])
def test_reports_even_when_the_save_fails(task_module, service):
  log = []
  assert build(task_module, offer_service=service(log), reporter=FakeReporter(log)).run() is OFFERS
  assert [entry[0] for entry in log] == ["save", "report"]


def test_reporter_error_never_leaves_run(task_module):
  reporter = FakeReporter(error=RuntimeError("em-products down"))
  assert build(task_module, reporter=reporter).run() is OFFERS
  assert len(reporter.log) == 1


def test_no_fetch_no_report(task_module):
  reporter = FakeReporter()
  spapi = FakeSpapi(errors=[task_module.InvalidAsin("bad")])
  assert build(task_module, spapi=spapi, reporter=reporter).run() is None
  assert reporter.log == []


def test_without_reporter_nothing_changes(task_module):
  service = FakeOfferService()
  assert build(task_module, offer_service=service).run() is OFFERS
  assert len(service.log) == 1


def test_positional_args_stay_compatible(task_module):
  service = object()
  task = task_module.SpapiUpdateItemOffersTask(FakeSpapi(), service, "DE", ["B1"], "new", "errors", "products")
  assert (task.error_service, task.product_service, task.reporter) == ("errors", "products", None)

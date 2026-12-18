from __future__ import annotations

from em_tasks.live_offers.job import ALERT_INTERVAL, WorkerJob
from em_tasks.live_offers.models import ProviderAuthError
from em_tasks.live_offers.processor import CycleStats


def raise_(error):
  def action(target):
    raise error

  return action


def test_target_built_once_and_stats_returned():
  built = []

  def factory():
    built.append(1)
    return "processor"

  job = WorkerJob(factory)
  assert job.run(lambda p: CycleStats(received=2, submitted=2))["received"] == 2
  job.run(lambda p: CycleStats())
  assert len(built) == 1


def test_auth_error_alerts_and_calls_hook_once_per_interval():
  alerts, hooks, clock = [], [], {"t": 0.0}
  job = WorkerJob(
    lambda: None,
    label="CatalogFill",
    alert=alerts.append,
    on_auth_error=hooks.append,
    clock=lambda: clock["t"],
  )
  assert job.run(raise_(ProviderAuthError("denied")), "spapi-de") is None
  job.run(raise_(ProviderAuthError("denied")), "spapi-de")
  assert (
    len(alerts) == 1 and "[CatalogFillAuth]" in alerts[0] and "spapi-de" in alerts[0]
  )
  assert len(hooks) == 2
  clock["t"] += ALERT_INTERVAL + 1
  job.run(raise_(ProviderAuthError("denied")), "spapi-de")
  assert len(alerts) == 2


def test_unexpected_error_is_captured_not_raised():
  captured, alerts = [], []
  job = WorkerJob(lambda: None, alert=alerts.append, capture_exception=captured.append)
  assert job.run(raise_(RuntimeError("em-products down"))) is None
  assert len(captured) == 1 and "em-products down" in alerts[0]


def test_errors_alert_but_return_stats():
  alerts = []
  stats = CycleStats(received=1)
  stats.errors.append("submit: timeout")
  job = WorkerJob(lambda: None, alert=alerts.append)
  assert job.run(lambda p: stats)["received"] == 1
  assert "submit: timeout" in alerts[0]


def test_failing_alert_is_swallowed():
  def alert(text):
    raise RuntimeError("telegram down")

  assert WorkerJob(lambda: None, alert=alert).run(raise_(RuntimeError("x"))) is None

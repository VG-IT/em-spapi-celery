"""Failure handling shared by the live offer and catalog fill Celery tasks,
kept here so it can be tested without a Celery worker or the server config."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Generic, TypeVar

from em_tasks.live_offers.models import ProviderAuthError

logger = logging.getLogger("em_tasks.live_offers")

ALERT_INTERVAL = 3600  # seconds between repeated alerts of the same kind

T = TypeVar("T")


class WorkerJob(Generic[T]):
  """Holds one worker object per process (built lazily by ``factory``, so
  SP-API clients are reused between tasks) and turns failures
  into alerts.

  ``alert(text)`` sends a chat message; ``on_auth_error(error)`` is called
  after a credentials failure (the Celery task shuts its worker down, as the
  bulk SP-API tasks do on SellingApiForbidden).
  """

  def __init__(
    self,
    factory: Callable[[], T],
    label: str = "LiveOfferCheck",
    alert: Callable[[str], Any] | None = None,
    on_auth_error: Callable[[Exception], Any] | None = None,
    capture_exception: Callable[[Exception], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
  ):
    self.factory = factory
    self.label = label
    self.alert = alert
    self.on_auth_error = on_auth_error
    self.capture_exception = capture_exception
    self.clock = clock
    self._target: T | None = None
    self._last_alert: dict[str, float] = {}

  @property
  def target(self) -> T:
    if self._target is None:
      self._target = self.factory()
    return self._target

  def run(self, action: Callable[[T], Any], host: str = "") -> dict[str, Any] | None:
    """Runs ``action(target)``; returns its stats as a dict, or None after
    a failure (never raises)."""
    try:
      stats = action(self.target)
    except ProviderAuthError as error:
      logger.error("[%s] auth error: %s", self.label, error)
      self._alert("auth", f"[{self.label}Auth] Host: {host}\n{error}")
      if self.on_auth_error:
        self.on_auth_error(error)
      return None
    except Exception as error:  # a failed task must not kill the worker
      logger.exception("[%s] task failed", self.label)
      if self.capture_exception:
        self.capture_exception(error)
      self._alert(
        "error", f"[{self.label}Failed] Host: {host}\n{type(error).__name__}: {error}"
      )
      return None

    errors = list(getattr(stats, "errors", None) or [])
    if errors:
      self._alert(
        "errors", f"[{self.label}Errors] Host: {host}\n" + "\n".join(errors[:5])
      )
    return stats.as_dict() if hasattr(stats, "as_dict") else stats

  def _alert(self, kind: str, text: str) -> None:
    if not self.alert:
      return
    now = self.clock()
    last = self._last_alert.get(kind)
    if last is not None and now - last < ALERT_INTERVAL:
      return
    self._last_alert[kind] = now
    try:
      self.alert(text)
    except Exception:  # alerts are best effort
      logger.exception("[%s] alert failed", self.label)

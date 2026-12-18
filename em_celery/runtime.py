# -*- coding: utf-8 -*-
"""Runtime helpers shared by workers, senders, and deployment."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from em_celery.paths import config_path, log_dir
from em_celery.scheduling.priority import base_queue_name

_LOG_FORMAT = '%(asctime)s %(name)s [%(levelname)s]: %(message)s'
_CONFIGURED_LOGGERS: set[str] = set()


def resolve_broker_url(cli_value: str | None = None) -> str:
  """Broker URL from CLI flag or BROKER_URL environment variable."""
  if cli_value:
    return cli_value

  env_url = os.getenv('BROKER_URL')
  if env_url:
    return env_url

  raise SystemExit(
    'Broker URL is required: set BROKER_URL or pass -b/--broker_url.'
  )


def setup_cli_logging(logger_name: str, log_basename: str | None = None) -> logging.Logger:
  """Configure stdout + optional rotating file logging for CLI tools.

  Under systemd, stdout is enough (journald). Set EM_SPAPI_CELERY_LOG_TO_FILE=0
  to skip file handlers.
  """
  logger = logging.getLogger(logger_name)
  if logger_name in _CONFIGURED_LOGGERS:
    return logger

  level_name = os.getenv('EM_SPAPI_CELERY_LOG_LEVEL', 'INFO').upper()
  level = getattr(logging, level_name, logging.INFO)
  logger.setLevel(level)

  if not logger.handlers:
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    logger.addHandler(stream_handler)

  write_files = os.getenv('EM_SPAPI_CELERY_LOG_TO_FILE', '1') not in ('0', 'false', 'no')
  if write_files and log_basename:
    directory = log_dir()
    os.makedirs(directory, exist_ok=True)
    log_path = os.path.join(directory, log_basename)
    file_handler = RotatingFileHandler(
      log_path, maxBytes=20 * 1024 ** 2, backupCount=5,
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    logger.addHandler(file_handler)

  _CONFIGURED_LOGGERS.add(logger_name)
  return logger


# Worker types run by deploy/bin/run-worker.sh: queue name prefixes (the
# first one names the type's marketplaces), default concurrency, and for
# catalog fill the bulk type whose marketplaces it serves when its queues are
# not set.
WORKER_TYPES = {
  'catalog': {'prefixes': ('SpapiCatalogItemsUpdate_',), 'concurrency': '2'},
  # Bulk batch offers, single-ASIN offers and live offer checks (priority 0
  # on SpapiSingleItemOfferUpdate_<MP>) share the offer worker. It always runs
  # one process: getItemOffersBatch and getItemOffers both allow a burst of 1,
  # and the getItemOffers pacer is per process, so a higher
  # CELERY_OFFER_CONCURRENCY / CELERY_CONCURRENCY is ignored with a warning.
  'offer': {
    'prefixes': ('SpapiItemOffersUpdate_', 'SpapiSingleItemOfferUpdate_'),
    'concurrency': '1',
    'max_concurrency': 1,
  },
  # Catalog fill (em_celery/tasks/live_tasks.py): one process; a higher
  # concurrency multiplies the per-process rate limit on this seller's quota,
  # so the legacy CELERY_CONCURRENCY is not applied.
  'catalog_fill': {'prefixes': ('SpapiCatalogFill_',), 'concurrency': '1', 'derive_from': 'catalog'},
}
_DEFAULT_QUEUES = {
  'catalog': 'SpapiCatalogItemsUpdate_US',
  'offer': 'SpapiItemOffersUpdate_US,SpapiSingleItemOfferUpdate_US',
}


def get_worker_settings(worker_type: str) -> dict[str, str]:
  """Worker queues/concurrency from /etc/conf.d/em_celery environment variables.

  ``catalog_fill`` listens on ``CELERY_CATALOG_FILL_QUEUES``; unset, it
  serves the marketplaces of the catalog worker
  (``SpapiCatalogItemsUpdate_UK`` → ``SpapiCatalogFill_UK``): the SP-API
  credentials of this host are the ones for those marketplaces. Live offer
  checks need no worker type of their own: they arrive on the offer worker's
  ``SpapiSingleItemOfferUpdate_<MP>``.
  """
  if worker_type not in WORKER_TYPES:
    raise ValueError(
      f'worker_type must be one of {", ".join(WORKER_TYPES)}, got {worker_type!r}'
    )

  spec = WORKER_TYPES[worker_type]
  queues = _env_queues(worker_type)
  if not queues and spec.get('derive_from'):
    queues = _derived_queues(worker_type, spec['derive_from'])
  queues = _normalize_worker_queues(queues or _DEFAULT_QUEUES[worker_type])
  concurrency = _env_concurrency(worker_type) or spec['concurrency']
  limit = spec.get('max_concurrency')
  if limit is not None and _int_or(concurrency, limit) > limit:
    logging.getLogger(__name__).warning(
      '%s worker concurrency %s ignored: running %d process(es) to stay within the SP-API quota',
      worker_type, concurrency, limit,
    )
    concurrency = str(limit)
  loglevel = (
    os.getenv('CELERY_LOGLEVEL')
    or os.getenv('EM_SPAPI_CELERY_LOG_LEVEL')
    or 'INFO'
  )

  return {
    'queues': queues,
    'concurrency': concurrency,
    'loglevel': loglevel,
    # Celery %n = short hostname; avoid %h (GCP FQDN is very long)
    'node_name': f'{worker_type.replace("_", "-")}-worker@%n',
  }


def _env_queues(worker_type: str) -> str | None:
  """CELERY_<TYPE>_QUEUES, or split CELERY_QUEUES."""
  prefix = worker_type.upper()
  specific = os.getenv(f'CELERY_{prefix}_QUEUES')
  if specific:
    return specific.strip()

  combined = os.getenv('CELERY_QUEUES')
  if not combined:
    return None

  return _split_queues_by_type(combined).get(worker_type)


def _derived_queues(worker_type: str, source_type: str) -> str:
  """The queues of ``worker_type`` for the marketplaces ``source_type`` serves."""
  source_prefix = WORKER_TYPES[source_type]['prefixes'][0]
  prefix = WORKER_TYPES[worker_type]['prefixes'][0]
  source = _env_queues(source_type) or _DEFAULT_QUEUES[source_type]
  names = []
  for raw in source.split(','):
    queue = base_queue_name(raw.strip())
    if queue.startswith(source_prefix):
      names.append(prefix + queue[len(source_prefix):])
  return ','.join(names)


def _int_or(value: str, default: int) -> int:
  try:
    return int(value)
  except (TypeError, ValueError):
    return default


def _env_concurrency(worker_type: str) -> str | None:
  prefix = worker_type.upper()
  specific = os.getenv(f'CELERY_{prefix}_CONCURRENCY')
  if specific:
    return specific.strip()
  if WORKER_TYPES[worker_type].get('derive_from'):
    return None
  value = os.getenv('CELERY_CONCURRENCY')
  return value.strip() if value else None


def _normalize_worker_queues(combined: str) -> str:
  """Strip ``:0``–``:9`` suffixes; Kombu handles priority sub-queues on the base name."""
  names: list[str] = []
  seen: set[str] = set()
  for raw in combined.split(','):
    queue = base_queue_name(raw.strip())
    if not queue or queue in seen:
      continue
    seen.add(queue)
    names.append(queue)
  return ','.join(names)


def _split_queues_by_type(combined: str) -> dict[str, str]:
  """Split a combined queue list into worker types by queue name prefix."""
  by_type: dict[str, list[str]] = {}
  for raw in (combined or '').split(','):
    queue = base_queue_name(raw.strip())
    if not queue:
      continue
    for worker_type, spec in WORKER_TYPES.items():
      if queue.startswith(spec['prefixes']):
        by_type.setdefault(worker_type, []).append(queue)
        break

  return {worker_type: ','.join(queues) for worker_type, queues in by_type.items()}


def deployment_summary() -> dict[str, str]:
  """Useful paths for ops / debugging."""
  from em_celery.paths import data_dir
  return {
    'config': config_path(),
    'log_dir': log_dir(),
    'data_dir': data_dir(),
    'broker_env': os.getenv('BROKER_URL', ''),
  }

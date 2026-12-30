"""
em-products HTTP API client for Python projects.

Copy this file into your project, or add the parent directory to PYTHONPATH.

Dependency:
    pip install requests

Usage:
    from em_products_api import Client, EmProductsApiError

    client = Client(
        base_url="https://products.everymarket.com",
        token="...",  # or EM_PRODUCTS_API_TOKEN / API_TOKEN
    )
    sources = client.list(product_ids=[1, 2, 3])
    client.batch_create(product_sources=[...])

Vendored into em-tasks from em-products ``clients/em_products_api.py``
(keep the two in sync); adds the worker calls for live offer checks
(``claim_offer_checks``, ``submit_offer_check_results``), catalog fill
(``claim_catalog_fetches``, ``submit_catalog_fetch_results``) and source offer
reports from the bulk offer refresh (``report_source_offers``).
"""

from __future__ import annotations

import os
from typing import Any, Mapping, Sequence

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

__version__ = "0.1.0"

DEFAULT_TIMEOUT = 15
PRODUCT_SOURCES_PATH = "/api/v1/product_sources"
OFFER_CHECKS_PATH = "/api/v1/offer_checks"
CATALOG_FETCHES_PATH = "/api/v1/catalog_fetches"
CATALOG_SEARCHES_PATH = "/api/v1/catalog_searches"
MAX_OFFER_CHECK_RESULTS = 500
MAX_CATALOG_FETCH_RESULTS = 500
SOURCE_OFFERS_PATH = "/api/v1/source_offers"
MAX_SOURCE_OFFERS = 500
DEFAULT_RETRY_STATUSES = [429, 500, 502, 503, 504]
DEFAULT_RETRY_OPTIONS = {
  "max": 3,
  "interval": 0.5,
  "backoff_factor": 2.0,
  "retry_statuses": DEFAULT_RETRY_STATUSES,
}


class EmProductsApiError(Exception):
  def __init__(self, message: str, status: int | None = None, body: Any = None):
    super().__init__(message)
    self.status = status
    self.body = body


class Client:
  def __init__(
    self,
    base_url: str | None = None,
    token: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    retry_enabled: bool = True,
    session: requests.Session | None = None,
    **options: Any,
  ):
    resolved_base_url = base_url or os.environ.get("EM_PRODUCTS_API_BASE_URL")
    if not resolved_base_url or not str(resolved_base_url).strip():
      raise ValueError("base_url is required")

    self.base_url = str(resolved_base_url).rstrip("/")
    self.timeout = timeout
    self.session = session or requests.Session()
    self.session.headers.setdefault("Accept", "application/json")

    resolved_token = (
      token
      if token is not None
      else (os.environ.get("EM_PRODUCTS_API_TOKEN") or os.environ.get("API_TOKEN"))
    )
    if resolved_token and str(resolved_token).strip():
      self.session.headers["Authorization"] = f"Bearer {str(resolved_token).strip()}"

    retry_option = options.get("retry", retry_enabled)
    if retry_option is not False:
      adapter = HTTPAdapter(max_retries=self._build_retry(retry_option))
      self.session.mount("http://", adapter)
      self.session.mount("https://", adapter)

  def list(self, *, product_ids: Sequence[int | str]) -> dict[str, Any]:
    ids = ",".join(str(product_id) for product_id in product_ids)
    response = self._request(
      "GET",
      PRODUCT_SOURCES_PATH,
      params={"product_ids": ids},
    )
    return response.get("data", {})

  def details(
    self,
    *,
    product_ids: Sequence[int | str] | None = None,
    skus: Sequence[str] | None = None,
    fields: Sequence[str] | None = None,
  ) -> dict[str, Any]:
    """Source product documents from Elasticsearch, at most 100 ids / skus per call."""
    if product_ids:
      params = {"product_ids": ",".join(str(product_id) for product_id in product_ids)}
    elif skus:
      params = {"skus": ",".join(skus)}
    else:
      raise ValueError("product_ids or skus is required")
    if fields:
      params["fields"] = ",".join(fields)
    response = self._request("GET", f"{PRODUCT_SOURCES_PATH}/details", params=params)
    return response.get("data", {})

  def batch_create(self, *, product_sources: Sequence[Mapping[str, Any]]) -> bool:
    self._request(
      "POST",
      PRODUCT_SOURCES_PATH,
      json_body={"product_sources": list(product_sources)},
    )
    return True

  def batch_update(self, *, product_sources: Sequence[Mapping[str, Any]]) -> bool:
    self._request(
      "PUT",
      PRODUCT_SOURCES_PATH,
      json_body={"product_sources": list(product_sources)},
    )
    return True

  def batch_destroy(self, *, products: Sequence[Mapping[str, Any]]) -> bool:
    self._request(
      "DELETE",
      PRODUCT_SOURCES_PATH,
      json_body={"products": list(products)},
    )
    return True

  def claim_offer_checks(
    self,
    providers: Sequence[str],
    marketplaces: Sequence[str] | None = None,
    limit: int = 100,
    worker: str | None = None,
    lease_seconds: int | None = None,
    bulk: bool | None = None,
  ) -> list[dict[str, Any]]:
    """Claim pending live offer checks (lease: ``lease_seconds``, em-products
    default 600).

    ``bulk``: only the bulk ones (nobody waits for them) or, False, only the
    others; None claims both.

    Returns ``[{id, provider, marketplace, source, source_product_id,
    attempts}, ...]``.
    """
    if not providers:
      raise ValueError("providers is required")
    body: dict[str, Any] = {"providers": list(providers), "limit": int(limit)}
    body.update(_claim_options(marketplaces, worker, lease_seconds))
    if bulk is not None:
      body["bulk"] = bool(bulk)
    response = self._request("POST", f"{OFFER_CHECKS_PATH}/claim", json_body=body)
    data = response.get("data", {}) if isinstance(response, dict) else {}
    return list(data.get("checks") or [])

  def submit_offer_check_results(
    self, results: Sequence[Mapping[str, Any]]
  ) -> dict[str, Any]:
    """Report check results, at most 500 per call.

    Returns ``{updated: n, ignored: [ids]}``.
    """
    rows = list(results)
    if not rows:
      return {"updated": 0, "ignored": []}
    if len(rows) > MAX_OFFER_CHECK_RESULTS:
      raise ValueError(f"at most {MAX_OFFER_CHECK_RESULTS} results per call")
    response = self._request(
      "POST", f"{OFFER_CHECKS_PATH}/results", json_body={"results": rows}
    )
    return response.get("data", {}) if isinstance(response, dict) else {}

  def report_source_offers(
    self, offers: Sequence[Mapping[str, Any]], origin: str = "bulk"
  ) -> dict[str, Any]:
    """Report what an offer fetch found, at most 500 listings per call.

    Each offer: ``{source, source_product_id, availability (in_stock |
    limited | oos | ended), price (landed: item + shipping), currency,
    offered_at (ISO 8601)}``. em-products keeps the latest state of each
    listing and records availability turns and large price moves.

    Returns ``{recorded: n, events: n, ignored: [{index, error}]}``.
    """
    rows = list(offers)
    if not rows:
      return {"recorded": 0, "events": 0, "ignored": []}
    if len(rows) > MAX_SOURCE_OFFERS:
      raise ValueError(f"at most {MAX_SOURCE_OFFERS} offers per call")
    response = self._request(
      "POST", SOURCE_OFFERS_PATH, json_body={"origin": origin, "offers": rows}
    )
    return response.get("data", {}) if isinstance(response, dict) else {}

  def claim_catalog_fetches(
    self,
    marketplaces: Sequence[str] | None = None,
    limit: int = 100,
    worker: str | None = None,
    lease_seconds: int | None = None,
    bulk: bool | None = None,
  ) -> list[dict[str, Any]]:
    """Claim pending catalog fetches (lease: ``lease_seconds``, em-products
    default 1800).

    ``bulk``: only the bulk ones (nobody waits for them) or, False, only the
    others; None claims both.

    Returns ``[{id, provider, marketplace, source, source_product_id,
    attempts}, ...]``.
    """
    body: dict[str, Any] = {"limit": int(limit)}
    body.update(_claim_options(marketplaces, worker, lease_seconds))
    if bulk is not None:
      body["bulk"] = bool(bulk)
    response = self._request("POST", f"{CATALOG_FETCHES_PATH}/claim", json_body=body)
    data = response.get("data", {}) if isinstance(response, dict) else {}
    return list(data.get("fetches") or [])

  def submit_catalog_fetch_results(
    self, results: Sequence[Mapping[str, Any]]
  ) -> dict[str, Any]:
    """Report catalog fetch outcomes, at most 500 per call.

    Returns ``{updated: n, ignored: [ids]}``.
    """
    rows = list(results)
    if not rows:
      return {"updated": 0, "ignored": []}
    if len(rows) > MAX_CATALOG_FETCH_RESULTS:
      raise ValueError(f"at most {MAX_CATALOG_FETCH_RESULTS} results per call")
    response = self._request(
      "POST", f"{CATALOG_FETCHES_PATH}/results", json_body={"results": rows}
    )
    return response.get("data", {}) if isinstance(response, dict) else {}

  def claim_catalog_searches(
    self,
    marketplaces: Sequence[str] | None = None,
    limit: int = 10,
    worker: str | None = None,
    lease_seconds: int | None = None,
  ) -> list[dict[str, Any]]:
    """Claim pending keyword searches (at most 50; lease: 60..3600 seconds,
    default 1800).

    Returns ``[{id, marketplace, keywords, category_id, pages, attempts}, ...]``.
    """
    body: dict[str, Any] = {"limit": int(limit)}
    if marketplaces:
      body["marketplaces"] = [str(m).upper() for m in marketplaces]
    if worker:
      body["worker"] = worker
    if lease_seconds is not None:
      body["lease_seconds"] = int(lease_seconds)
    response = self._request("POST", f"{CATALOG_SEARCHES_PATH}/claim", json_body=body)
    data = response.get("data", {}) if isinstance(response, dict) else {}
    return list(data.get("searches") or [])

  def submit_catalog_search_results(self, results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Report searches, at most 50 per call. Each row: ``{id, outcome:
    found|unknown, asins?, total_results?, error?, release?}``.

    Returns ``{updated: n, ignored: [ids]}``.
    """
    rows = list(results)
    if not rows:
      return {"updated": 0, "ignored": []}
    response = self._request("POST", f"{CATALOG_SEARCHES_PATH}/results", json_body={"results": rows})
    return response.get("data", {}) if isinstance(response, dict) else {}

  def _build_retry(self, retry_option: Any) -> Retry:
    options = dict(DEFAULT_RETRY_OPTIONS)
    if isinstance(retry_option, Mapping):
      options.update(retry_option)

    return Retry(
      total=int(options["max"]),
      connect=int(options["max"]),
      read=int(options["max"]),
      backoff_factor=float(options["interval"]),
      status_forcelist=list(options["retry_statuses"]),
      allowed_methods=frozenset(["GET", "POST", "PUT", "DELETE"]),
      raise_on_status=False,
      respect_retry_after_header=True,
    )

  def _request(
    self,
    method: str,
    path: str,
    params: Mapping[str, Any] | None = None,
    json_body: Mapping[str, Any] | None = None,
  ) -> Any:
    url = f"{self.base_url}{path}"

    try:
      response = self.session.request(
        method=method,
        url=url,
        params=params,
        json=json_body,
        timeout=self.timeout,
      )
    except requests.RequestException as error:
      raise EmProductsApiError(str(error)) from error

    return self._parse_response(response)

  def _parse_response(self, response: requests.Response) -> Any:
    body = self._decode_body(response)

    if not response.ok:
      raise EmProductsApiError(
        self._extract_error_message(body) or f"HTTP {response.status_code}",
        status=response.status_code,
        body=body,
      )

    if isinstance(body, dict) and str(body.get("status", "")).lower() == "failed":
      raise EmProductsApiError(
        self._extract_error_message(body) or "request failed",
        status=response.status_code,
        body=body,
      )

    return body

  def _decode_body(self, response: requests.Response) -> Any:
    if not response.content:
      return {}

    try:
      return response.json()
    except ValueError:
      return response.text

  def _extract_error_message(self, body: Any) -> str | None:
    if not isinstance(body, dict):
      return None
    error = body.get("error")
    return str(error) if error is not None else None


def _claim_options(
  marketplaces: Sequence[str] | None, worker: str | None, lease_seconds: int | None
) -> dict[str, Any]:
  options: dict[str, Any] = {}
  if marketplaces:
    options["marketplaces"] = [str(m).upper() for m in marketplaces]
  if worker:
    options["worker"] = worker
  if lease_seconds:
    options["lease_seconds"] = int(lease_seconds)
  return options

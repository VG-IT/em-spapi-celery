from __future__ import annotations

import pytest

from em_tasks.live_offers.providers import spapi


@pytest.fixture(autouse=True)
def fresh_pacers():
  """No test waits for the request another one made."""
  spapi.GET_ITEM_OFFERS_PACER._last = None
  spapi.GET_ITEM_OFFERS_BATCH_PACER._last = None

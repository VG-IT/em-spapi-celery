"""Response shapes for getItemOffersBatch.

They follow the Product Pricing v0 ItemOffersResponse model (per-item status /
body / request inside ``responses``). Values are made up.
"""

from __future__ import annotations

US = "ATVPDKIKX0DER"


def money(amount, currency="USD"):
  return {"CurrencyCode": currency, "Amount": amount}


def spapi_item(asin, status_code=200, payload=None, errors=None, marketplace_id=US):
  body = {}
  if payload is not None:
    body["payload"] = payload
  if errors is not None:
    body["errors"] = errors
  return {
    "status": {
      "statusCode": status_code,
      "reasonPhrase": "OK" if status_code == 200 else "Error",
    },
    "headers": {"x-amzn-RequestId": "req"},
    "body": body,
    "request": {"MarketplaceId": marketplace_id, "Asin": asin, "ItemCondition": "New"},
  }


def spapi_offers_payload(asin, offers, buy_box=None, total=None, status="Success"):
  summary = {
    "TotalOfferCount": len(offers) if total is None else total,
    "NumberOfOffers": [
      {"condition": "new", "fulfillmentChannel": "Merchant", "OfferCount": len(offers)}
    ],
    "LowestPrices": [
      {
        "condition": "new",
        "fulfillmentChannel": "Merchant",
        "LandedPrice": money(o["ListingPrice"]["Amount"] + o["Shipping"]["Amount"]),
        "ListingPrice": o["ListingPrice"],
        "Shipping": o["Shipping"],
      }
      for o in offers[:1]
    ],
  }
  if buy_box:
    summary["BuyBoxPrices"] = [buy_box]
  return {
    "ASIN": asin,
    "status": status,
    "ItemCondition": "New",
    "Identifier": {"MarketplaceId": US, "ASIN": asin, "ItemCondition": "New"},
    "Summary": summary,
    "Offers": offers,
  }


def spapi_offer(
  listing,
  shipping=0.0,
  seller="A1SELLER",
  buy_box=False,
  fba=False,
  prime=False,
  availability_type="NOW",
  available_date=None,
  currency="USD",
):
  return {
    "SellerId": seller,
    "SubCondition": "new",
    "ListingPrice": money(listing, currency),
    "Shipping": money(shipping, currency),
    "IsFulfilledByAmazon": fba,
    "IsBuyBoxWinner": buy_box,
    "IsFeaturedMerchant": True,
    "PrimeInformation": {"IsPrime": prime, "IsNationalPrime": prime},
    "ShippingTime": {
      "minimumHours": 24,
      "maximumHours": 48,
      "availabilityType": availability_type,
      **({"availableDate": available_date} if available_date else {}),
    },
    "ShipsFrom": {"Country": "US"},
  }


def spapi_batch(*items):
  return {"responses": list(items)}


INVALID_ASIN_ERROR = [
  {
    "code": "InvalidInput",
    "message": "Invalid ASIN B0BADBADBA for marketplace ATVPDKIKX0DER",
  }
]
THROTTLED_ERROR = [
  {
    "code": "QuotaExceeded",
    "message": "You exceeded your quota for the requested resource.",
  }
]


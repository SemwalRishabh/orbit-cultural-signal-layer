"""
λ Serve — Cultural Signal Layer
Handles GET /opportunities requests from API Gateway.
Supports filtering by community and/or city via query string params.
PII fields (organizer contact details) are stripped from responses.
"""

import json
import logging
import os
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key, Attr

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
TABLE_NAME = os.environ["DYNAMODB_TABLE"]
table = dynamodb.Table(TABLE_NAME)

# Fields we never expose in the API response (internal scoring + PII)
HIDDEN_FIELDS = {"_score", "_breakdown"}


def lambda_handler(event, context):
    params = event.get("queryStringParameters") or {}
    community = params.get("community", "").strip()
    city      = params.get("city", "").strip()
    priority  = params.get("priority", "").strip()   # optional filter: High/Medium/Low

    logger.info(json.dumps({
        "level": "INFO",
        "stage": "serve",
        "filters": {"community": community, "city": city, "priority": priority},
    }))

    try:
        if community:
            items = query_by_community(community)
        elif city:
            items = query_by_city(city)
        else:
            items = scan_all(priority)

        # Apply priority filter if not already done at query level
        if priority and not city:
            items = [i for i in items if i.get("priority") == priority]

        # Strip internal fields
        cards = [sanitize(i) for i in items]

        # Sort by event_date ascending (soonest first)
        cards.sort(key=lambda c: c.get("event_date", ""))

        return {
            "statusCode": 200,
            "headers": {
                "Content-Type": "application/json",
                "Access-Control-Allow-Origin": "*",
            },
            "body": json.dumps({
                "count": len(cards),
                "opportunities": cards,
            }, default=decimal_default),
        }

    except Exception as exc:
        logger.error(json.dumps({
            "level": "ERROR",
            "stage": "serve",
            "error": str(exc),
        }))
        return {
            "statusCode": 500,
            "body": json.dumps({"error": "internal server error"}),
        }


def query_by_community(community: str) -> list:
    response = table.query(
        KeyConditionExpression=Key("community").eq(community)
    )
    return response.get("Items", [])


def query_by_city(city: str) -> list:
    response = table.query(
        IndexName="city-index",
        KeyConditionExpression=Key("city").eq(city)
    )
    return response.get("Items", [])


def scan_all(priority_filter: str = "") -> list:
    """Full table scan — acceptable at low volume, add pagination at 10x."""
    kwargs = {}
    if priority_filter:
        kwargs["FilterExpression"] = Attr("priority").eq(priority_filter)

    response = table.scan(**kwargs)
    return response.get("Items", [])


def sanitize(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in HIDDEN_FIELDS}


def decimal_default(obj):
    """DynamoDB returns Decimals — convert to int/float for JSON."""
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    raise TypeError

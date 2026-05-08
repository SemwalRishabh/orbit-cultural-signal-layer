"""
λ Score — Cultural Signal Layer
Reads normalized events from S3 (processed/ prefix),
scores each event for brand opportunity priority,
and writes opportunity cards to DynamoDB.

Scoring model (rule-based, transparent, no ML needed at this stage):
  - Lead time:      how many days until the event?  (0–40 pts)
  - Community fit:  Tamil + South Asian events score highest  (0–30 pts)
  - Vendor access:  vendor_allowed = True  (+20 pts)
  - Confidence:     source reliability  (0–10 pts)
  Total: 0–100 → mapped to High / Medium / Low priority
"""

import json
import logging
import os
from datetime import datetime, timezone, date

import boto3
from boto3.dynamodb.conditions import Key

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

TABLE_NAME = os.environ.get("DYNAMODB_TABLE", "orbit-dev-opportunities")

def _get_table():
    dynamodb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
    return dynamodb.Table(TABLE_NAME)

def _get_s3():
    return boto3.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))

# Communities the brand (Tamil streetwear) cares most about
HIGH_FIT_COMMUNITIES = {"tamil", "south asian", "desi", "tamil diaspora"}
MED_FIT_COMMUNITIES  = {"indian", "sri lankan", "southeast asian", "multicultural"}


def lambda_handler(event, context):
    s3 = _get_s3()
    for record in event.get("Records", []):
        try:
            bucket = record["s3"]["bucket"]["name"]
            key    = record["s3"]["object"]["key"]

            obj    = s3.get_object(Bucket=bucket, Key=key)
            events = json.loads(obj["Body"].read())

            if not isinstance(events, list):
                events = [events]

            for evt in events:
                card = build_opportunity_card(evt)
                write_card(card)

                logger.info(json.dumps({
                    "level": "INFO",
                    "stage": "score",
                    "event_id": card["event_id"],
                    "priority": card["priority"],
                    "score": card["_score"],
                }))

        except Exception as exc:
            logger.error(json.dumps({
                "level": "ERROR",
                "stage": "score",
                "error": str(exc),
            }))
            raise


def score_event(evt: dict) -> tuple[int, dict]:
    """Return (total_score, score_breakdown)."""
    breakdown = {}

    # 1. Lead time (days until event)
    try:
        event_date = date.fromisoformat(evt["event_date"])
        days_until  = (event_date - date.today()).days
        if days_until >= 30:
            breakdown["lead_time"] = 40
        elif days_until >= 14:
            breakdown["lead_time"] = 25
        elif days_until >= 7:
            breakdown["lead_time"] = 10
        else:
            breakdown["lead_time"] = 0   # too close to act
    except (ValueError, KeyError):
        breakdown["lead_time"] = 0

    # 2. Community fit
    community = evt.get("community", "").lower()
    if community in HIGH_FIT_COMMUNITIES:
        breakdown["community_fit"] = 30
    elif community in MED_FIT_COMMUNITIES:
        breakdown["community_fit"] = 15
    else:
        breakdown["community_fit"] = 5

    # 3. Vendor access
    breakdown["vendor_access"] = 20 if evt.get("vendor_allowed") else 0

    # 4. Source confidence
    breakdown["confidence"] = int(float(evt.get("confidence", 0.5)) * 10)

    total = sum(breakdown.values())
    return total, breakdown


def priority_label(score: int) -> str:
    if score >= 70:
        return "High"
    elif score >= 40:
        return "Medium"
    return "Low"


def why_it_matters(evt: dict, score: int, breakdown: dict) -> str:
    reasons = []
    if breakdown.get("community_fit", 0) >= 30:
        reasons.append("strong community audience fit")
    if breakdown.get("lead_time", 0) >= 25:
        reasons.append("good lead time to prepare")
    if breakdown.get("vendor_access", 0) > 0:
        reasons.append("vendor stalls available")
    if not reasons:
        reasons.append("moderate opportunity worth monitoring")
    return ", ".join(reasons).capitalize()


def recommended_action(evt: dict, score: int) -> str:
    if score >= 70:
        return "Contact organizer this week and ask about vendor or sponsorship opportunities"
    elif score >= 40:
        return "Monitor this event and follow up if lead time allows"
    return "Add to watchlist for future editions"


def build_opportunity_card(evt: dict) -> dict:
    score, breakdown = score_event(evt)
    priority = priority_label(score)

    return {
        # DynamoDB keys
        "community":  evt.get("community", "unknown"),
        "event_date": evt.get("event_date", ""),

        # Card fields (match the spec output format)
        "event_id":              evt["event_id"],
        "event_name":            evt["event_name"],
        "city":                  evt.get("city", ""),
        "state":                 evt.get("state", ""),
        "event_type":            evt.get("event_type", ""),
        "priority":              priority,
        "why_it_matters":        why_it_matters(evt, score, breakdown),
        "recommended_next_action": recommended_action(evt, score),
        "estimated_footfall":    evt.get("estimated_footfall"),
        "vendor_allowed":        evt.get("vendor_allowed", False),
        "organizer":             evt.get("organizer", ""),
        "source_url":            evt.get("source_url", ""),
        "scored_at":             datetime.now(timezone.utc).isoformat(),

        # Internal — not exposed in API response
        "_score":     score,
        "_breakdown": json.dumps(breakdown),
    }


def write_card(card: dict):
    _get_table().put_item(Item=card)

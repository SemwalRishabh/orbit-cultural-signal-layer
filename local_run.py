#!/usr/bin/env python3
"""
local_run.py — Run the full Cultural Signal Layer pipeline locally.

No AWS account needed. Uses moto to mock S3, SQS, and DynamoDB in-process.
Loads seed data, runs all three Lambda stages, and prints opportunity cards.

Usage:
    python local_run.py
    python local_run.py --community Tamil
    python local_run.py --city Edison
    python local_run.py --priority High
"""

import argparse
import importlib.util
import json
import os
import sys

# ── Bootstrap mocked AWS environment ─────────────────────────────────────────
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID",  "local-test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "local-test")
os.environ.setdefault("PROCESSED_BUCKET", "orbit-local-processed")
os.environ.setdefault("DYNAMODB_TABLE",   "orbit-local-opportunities")
os.environ.setdefault("ENVIRONMENT", "local")
os.environ.setdefault("LOG_LEVEL",   "WARNING")

try:
    import boto3
    from moto import mock_aws
except ImportError:
    print("\n❌  Missing dependencies. Run:\n")
    print("    pip install boto3 moto[s3,sqs,dynamodb]\n")
    sys.exit(1)

SEED_FILE   = os.path.join(os.path.dirname(__file__), "seed_data", "events.json")
RAW_BUCKET  = "orbit-local-raw"
PROC_BUCKET = os.environ["PROCESSED_BUCKET"]
TABLE_NAME  = os.environ["DYNAMODB_TABLE"]
REGION      = "us-east-1"


def load_lambda(filepath, module_name):
    """Load a Lambda handler as a uniquely-named module to avoid import cache collisions."""
    spec = importlib.util.spec_from_file_location(module_name, filepath)
    mod  = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


@mock_aws
def run(community_filter="", city_filter="", priority_filter=""):
    # ── 1. Create mocked AWS resources ───────────────────────────────────────
    s3       = boto3.client("s3", region_name=REGION)
    dynamodb = boto3.resource("dynamodb", region_name=REGION)

    for bucket in [RAW_BUCKET, PROC_BUCKET]:
        s3.create_bucket(Bucket=bucket)

    dynamodb.create_table(
        TableName=TABLE_NAME,
        BillingMode="PAY_PER_REQUEST",
        KeySchema=[
            {"AttributeName": "community", "KeyType": "HASH"},
            {"AttributeName": "event_date", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "community", "AttributeType": "S"},
            {"AttributeName": "event_date", "AttributeType": "S"},
            {"AttributeName": "city",       "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[{
            "IndexName": "city-index",
            "KeySchema": [
                {"AttributeName": "city",       "KeyType": "HASH"},
                {"AttributeName": "event_date", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }],
    )

    # ── 2. Upload seed data to raw S3 bucket ─────────────────────────────────
    with open(SEED_FILE) as f:
        raw_events = json.load(f)

    s3.put_object(
        Bucket=RAW_BUCKET,
        Key="raw/events.json",
        Body=json.dumps(raw_events),
        ContentType="application/json",
    )
    print(f"📥  Loaded {len(raw_events)} seed events into mock S3")

    # ── 3. Ingest Lambda ──────────────────────────────────────────────────────
    base = os.path.dirname(os.path.abspath(__file__))
    ingest = load_lambda(os.path.join(base, "src/lambdas/ingest/handler.py"), "ingest_mod")

    ingest_event = {
        "Records": [{
            "messageId": "local-001",
            "body": json.dumps({
                "Records": [{
                    "s3": {
                        "bucket": {"name": RAW_BUCKET},
                        "object": {"key": "raw/events.json"},
                    }
                }]
            })
        }]
    }
    result = ingest.lambda_handler(ingest_event, {})
    print(f"🔄  Ingest: {result['processed']} normalized, {result['skipped']} skipped")

    # ── 4. Score Lambda ───────────────────────────────────────────────────────
    score = load_lambda(os.path.join(base, "src/lambdas/score/handler.py"), "score_mod")

    processed_objects = s3.list_objects_v2(Bucket=PROC_BUCKET, Prefix="processed/")
    total_scored = 0
    for obj in processed_objects.get("Contents", []):
        score_event_payload = {
            "Records": [{
                "s3": {
                    "bucket": {"name": PROC_BUCKET},
                    "object": {"key": obj["Key"]},
                }
            }]
        }
        score.lambda_handler(score_event_payload, {})
        events_in_file = json.loads(
            s3.get_object(Bucket=PROC_BUCKET, Key=obj["Key"])["Body"].read()
        )
        total_scored += len(events_in_file)

    print(f"⭐  Score: {total_scored} opportunity cards written to mock DynamoDB")

    # ── 5. Serve Lambda ───────────────────────────────────────────────────────
    serve = load_lambda(os.path.join(base, "src/lambdas/serve/handler.py"), "serve_mod")

    query_params = {}
    if community_filter: query_params["community"] = community_filter
    if city_filter:      query_params["city"]      = city_filter
    if priority_filter:  query_params["priority"]  = priority_filter

    response = serve.lambda_handler(
        {"queryStringParameters": query_params or None}, {}
    )
    body  = json.loads(response["body"])
    cards = body["opportunities"]

    # ── 6. Print results ──────────────────────────────────────────────────────
    print(f"\n{'═' * 62}")
    print(f"  🎯  {body['count']} opportunity card(s)")
    if community_filter: print(f"      filter: community = {community_filter}")
    if city_filter:      print(f"      filter: city      = {city_filter}")
    if priority_filter:  print(f"      filter: priority  = {priority_filter}")
    print(f"{'═' * 62}\n")

    for card in cards:
        emoji = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}.get(card["priority"], "⚪")
        print(f"{emoji}  [{card['priority']}]  {card['event_name']}")
        print(f"     📍 {card['city']}, {card.get('state', '')}  |  📅 {card['event_date']}")
        print(f"     💡 {card['why_it_matters']}")
        print(f"     ➡️  {card['recommended_next_action']}")
        extras = []
        if card.get("vendor_allowed"):       extras.append("🏪 vendor stalls available")
        if card.get("estimated_footfall"):   extras.append(f"👥 ~{card['estimated_footfall']} attendees")
        if extras: print(f"     {' | '.join(extras)}")
        print()

    if not cards:
        print("  No cards matched. Try without filters to see all events.\n")

    print(f"{'─' * 62}")
    print("  Sample JSON output (first card):\n")
    if cards:
        sample = {k: v for k, v in cards[0].items()
                  if k not in {"_score", "_breakdown", "scored_at", "ingested_at"}}
        print(json.dumps(sample, indent=2, default=str))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Cultural Signal Layer — local demo")
    parser.add_argument("--community", default="", help="e.g. Tamil")
    parser.add_argument("--city",      default="", help="e.g. Edison")
    parser.add_argument("--priority",  default="", help="High / Medium / Low")
    args = parser.parse_args()
    run(community_filter=args.community, city_filter=args.city, priority_filter=args.priority)

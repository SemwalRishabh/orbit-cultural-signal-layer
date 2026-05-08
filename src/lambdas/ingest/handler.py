"""
lambda Ingest - Cultural Signal Layer
Reads raw event records from SQS (triggered by S3 upload),
normalizes fields, deduplicates by content hash, and writes
clean events to the processed/ prefix in S3.
"""

import hashlib
import json
import logging
import os
import boto3
from datetime import datetime, timezone

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

PROCESSED_BUCKET = os.environ["PROCESSED_BUCKET"]


def lambda_handler(event, context):
    s3 = boto3.client("s3")
    processed, skipped, failed = 0, 0, 0

    for record in event.get("Records", []):
        try:
            body = json.loads(record["body"])

            # S3 event notifications can arrive in two shapes:
            # 1. Directly: {"Records": [{"s3": {...}}]}
            # 2. Via SNS wrapper: {"Message": "{\"Records\": [...]}"}
            if "Message" in body:
                body = json.loads(body["Message"])

            s3_records = body.get("Records", [])

            # Skip S3 test events
            if not s3_records or s3_records[0].get("Event") == "s3:TestEvent":
                logger.info("Skipping S3 test event")
                continue

            for s3_record in s3_records:
                source_bucket = s3_record["s3"]["bucket"]["name"]
                source_key    = s3_record["s3"]["object"]["key"]

                logger.info(json.dumps({
                    "level": "INFO",
                    "stage": "ingest",
                    "action": "read_raw",
                    "source_key": source_key,
                }))

                raw_obj    = s3.get_object(Bucket=source_bucket, Key=source_key)
                raw_events = json.loads(raw_obj["Body"].read())

                if not isinstance(raw_events, list):
                    raw_events = [raw_events]

                clean_events = []
                for evt in raw_events:
                    normalized = normalize(evt)
                    if normalized:
                        clean_events.append(normalized)
                    else:
                        skipped += 1

                if clean_events:
                    output_key = f"processed/{datetime.now(timezone.utc).strftime('%Y/%m/%d')}/{source_key.split('/')[-1]}"
                    s3.put_object(
                        Bucket=PROCESSED_BUCKET,
                        Key=output_key,
                        Body=json.dumps(clean_events, default=str),
                        ContentType="application/json",
                    )
                    processed += len(clean_events)

                    logger.info(json.dumps({
                        "level": "INFO",
                        "stage": "ingest",
                        "action": "write_processed",
                        "output_key": output_key,
                        "event_count": len(clean_events),
                    }))

        except Exception as exc:
            failed += 1
            logger.error(json.dumps({
                "level": "ERROR",
                "stage": "ingest",
                "error": str(exc),
                "record_id": record.get("messageId"),
            }))
            raise

    logger.info(json.dumps({
        "level": "INFO",
        "stage": "ingest",
        "action": "batch_complete",
        "processed": processed,
        "skipped": skipped,
        "failed": failed,
    }))

    return {"processed": processed, "skipped": skipped}


def normalize(raw: dict) -> dict | None:
    required = ["event_name", "city", "event_date"]
    if not all(raw.get(f) for f in required):
        logger.warning(json.dumps({
            "level": "WARNING",
            "stage": "ingest",
            "action": "skip_invalid",
            "reason": "missing required fields",
            "fields_present": list(raw.keys()),
        }))
        return None

    dedup_key = hashlib.sha256(
        f"{raw['event_name'].lower().strip()}:{raw['city'].lower().strip()}:{raw['event_date']}".encode()
    ).hexdigest()[:16]

    return {
        "event_id":          dedup_key,
        "event_name":        raw["event_name"].strip(),
        "city":              raw.get("city", "").strip(),
        "state":             raw.get("state_or_region", "").strip(),
        "community":         raw.get("community", "").strip(),
        "event_type":        raw.get("event_type", "unknown").strip(),
        "event_date":        raw["event_date"],
        "estimated_footfall": raw.get("estimated_footfall"),
        "vendor_allowed":    bool(raw.get("vendor_allowed", False)),
        "organizer":         raw.get("organizer_or_source", "").strip(),
        "source_url":        raw.get("source_url", ""),
        "confidence":        float(raw.get("confidence", 0.5)),
        "notes":             raw.get("notes", ""),
        "ingested_at":       datetime.now(timezone.utc).isoformat(),
    }

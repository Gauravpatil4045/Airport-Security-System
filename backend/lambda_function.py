"""
Airport Security Image Screening - Lambda Function
====================================================
Trigger : SQS queue (S3 ObjectCreated events land in SQS, which triggers this
           Lambda via an event source mapping)
Flow    : S3 -> SQS -> Lambda -> Rekognition (detect_labels) -> DynamoDB (log)
                                                               -> SNS (alert if a weapon label is found)

Why SQS in between?
  - Decouples ingestion from processing: bursts of uploads queue up instead of
    throttling/dropping Lambda invocations.
  - Automatic retry (via SQS visibility timeout) if a message fails processing.
  - Failed messages can be routed to a dead-letter queue for inspection.

Environment variables required (set in setup_infrastructure.py / console):
    DYNAMODB_TABLE   - name of the DynamoDB table used for logging results
    SNS_TOPIC_ARN    - ARN of the SNS topic used for weapon alerts
    MIN_CONFIDENCE   - (optional) minimum confidence % for Rekognition labels (default 70)
    TOP_N_LABELS     - (optional) number of top labels (by confidence) to keep (default 5)
"""

import os
import json
import urllib.parse
import logging
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
logger = logging.getLogger()
logger.setLevel(logging.INFO)

rekognition = boto3.client("rekognition")
dynamodb = boto3.resource("dynamodb")
sns = boto3.client("sns")

TABLE_NAME = os.environ.get("DYNAMODB_TABLE", "AirportSecurityDetections")
SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN")
MIN_CONFIDENCE = float(os.environ.get("MIN_CONFIDENCE", "70"))
TOP_N_LABELS = int(os.environ.get("TOP_N_LABELS", "5"))

table = dynamodb.Table(TABLE_NAME)

# Labels that Rekognition may return which indicate a weapon / prohibited item.
# Feel free to extend this list based on your screening policy.
WEAPON_LABELS = {
    "weapon",
    "gun",
    "handgun",
    "pistol",
    "rifle",
    "firearm",
    "knife",
    "blade",
    "sword",
    "dagger",
    "ammunition",
    "bullet",
    "bomb",
    "explosive",
    "grenade",
    "shotgun",
    "revolver",
    "weaponry",
}


def _to_decimal(value):
    """DynamoDB does not accept native floats - convert to Decimal."""
    return Decimal(str(round(value, 2)))


def detect_labels(bucket: str, key: str):
    """Call Rekognition on the uploaded image and return the raw label list."""
    response = rekognition.detect_labels(
        Image={"S3Object": {"Bucket": bucket, "Name": key}},
        MaxLabels=25,
        MinConfidence=MIN_CONFIDENCE,
    )
    return response.get("Labels", [])


def top_n_by_confidence(labels, n=TOP_N_LABELS):
    """Return the top-N labels sorted by confidence, descending."""
    ranked = sorted(labels, key=lambda l: l["Confidence"], reverse=True)
    return ranked[:n]


def find_weapon_labels(labels):
    """Return the subset of labels (name + confidence) that match weapon categories.
    Checked against the FULL label set returned by Rekognition (not just the
    top-N), so a weapon isn't missed just because it wasn't the top result."""
    flagged = []
    for label in labels:
        name = label["Name"]
        confidence = label["Confidence"]
        # Check the label itself and its parent categories (Rekognition returns
        # hierarchical "Parents", e.g. Handgun -> Weapon -> Gun)
        names_to_check = {name.lower()} | {p["Name"].lower() for p in label.get("Parents", [])}
        if names_to_check & WEAPON_LABELS:
            flagged.append({"name": name, "confidence": confidence})
    return flagged


def store_result(image_name, bucket, top_labels, all_label_count, weapon_flagged, timestamp):
    """Persist the detection result in DynamoDB (top-N labels only)."""
    labels_for_ddb = [
        {"name": l["Name"], "confidence": _to_decimal(l["Confidence"])} for l in top_labels
    ]
    top_confidence = _to_decimal(max((l["Confidence"] for l in top_labels), default=0))

    item = {
        "image_name": image_name,          # Partition key
        "timestamp": timestamp,            # Sort key (ISO-8601 string)
        "bucket": bucket,
        "labels": labels_for_ddb,          # top-N labels only, sorted by confidence
        "total_labels_detected": all_label_count,
        "confidence": top_confidence,
        "weapon_detected": weapon_flagged,
    }

    table.put_item(Item=item)
    logger.info("Stored top-%d labels for %s", len(labels_for_ddb), image_name)


def send_weapon_alert(image_name, bucket, flagged_labels, timestamp):
    """Publish a message to SNS when a weapon-related label is detected."""
    if not SNS_TOPIC_ARN:
        logger.warning("SNS_TOPIC_ARN not configured - skipping alert publish")
        return

    label_summary = ", ".join(
        f"{l['name']} ({l['confidence']:.1f}%)" for l in flagged_labels
    )

    message = (
        "SECURITY ALERT - Possible weapon detected\n\n"
        f"Image      : {image_name}\n"
        f"Bucket     : {bucket}\n"
        f"Timestamp  : {timestamp}\n"
        f"Flagged as : {label_summary}\n\n"
        "Please review the image immediately."
    )

    sns.publish(
        TopicArn=SNS_TOPIC_ARN,
        Subject=f"[ALERT] Weapon detected in {image_name}",
        Message=message,
    )
    logger.info("SNS alert published for %s", image_name)


def process_s3_record(record):
    """Process a single S3 ObjectCreated record (already unwrapped from SQS)."""
    bucket = record["s3"]["bucket"]["name"]
    key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
    timestamp = datetime.now(timezone.utc).isoformat()

    logger.info("Processing s3://%s/%s", bucket, key)

    all_labels = detect_labels(bucket, key)
    top_labels = top_n_by_confidence(all_labels, TOP_N_LABELS)
    flagged = find_weapon_labels(all_labels)
    weapon_detected = len(flagged) > 0

    store_result(key, bucket, top_labels, len(all_labels), weapon_detected, timestamp)

    if weapon_detected:
        send_weapon_alert(key, bucket, flagged, timestamp)

    return {
        "image_name": key,
        "weapon_detected": weapon_detected,
        "top_labels": [{"name": l["Name"], "confidence": l["Confidence"]} for l in top_labels],
    }


def lambda_handler(event, context):
    """
    Entry point. `event["Records"]` here are SQS message records (since the
    Lambda is triggered by the SQS queue, not directly by S3). Each SQS
    message body is the raw S3 event notification JSON, which itself contains
    an S3 "Records" list.
    """
    results = []
    batch_item_failures = []  # for partial-batch-failure reporting to SQS

    for sqs_record in event.get("Records", []):
        message_id = sqs_record.get("messageId")
        try:
            s3_event = json.loads(sqs_record["body"])

            # S3 test events (sent when the notification is first configured)
            # don't contain "Records" - safely skip those.
            for s3_record in s3_event.get("Records", []):
                try:
                    result = process_s3_record(s3_record)
                    results.append(result)
                except ClientError as e:
                    logger.error("AWS error processing SQS message %s: %s", message_id, e)
                    batch_item_failures.append({"itemIdentifier": message_id})
                except Exception:
                    logger.exception("Unexpected error processing SQS message %s", message_id)
                    batch_item_failures.append({"itemIdentifier": message_id})

        except (KeyError, json.JSONDecodeError):
            logger.info("Skipping non-S3 or malformed SQS message %s", message_id)

    logger.info("Batch complete: %s", json.dumps(results))

    # Returning batchItemFailures tells Lambda's SQS event source mapping to
    # only retry the messages that actually failed, not the whole batch.
    return {"batchItemFailures": batch_item_failures}

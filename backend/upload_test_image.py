"""
upload_test_image.py
======================
Simple helper to upload an image to the intake S3 bucket (which triggers the
S3 -> SQS -> Lambda pipeline) and then poll DynamoDB for the resulting
detection record. Note: because the image now passes through an SQS queue
before Lambda picks it up, results may take a few seconds longer to appear
than with a direct S3 -> Lambda trigger.

Usage:
    python upload_test_image.py --bucket my-airport-security-bucket --file suitcase.jpg
"""

import argparse
import os
import sys
import time

import boto3


def parse_args():
    parser = argparse.ArgumentParser(description="Upload an image and watch for its detection result")
    parser.add_argument("--bucket", required=True, help="S3 bucket name")
    parser.add_argument("--file", required=True, help="Path to a local image file (jpg/png)")
    parser.add_argument("--table", default="AirportSecurityDetections", help="DynamoDB table name")
    parser.add_argument("--region", default=boto3.session.Session().region_name or "us-east-1")
    parser.add_argument("--wait", type=int, default=30, help="Seconds to wait for SQS + Lambda to finish processing")
    return parser.parse_args()


def main():
    
    args = parse_args()
    session = boto3.session.Session(region_name=args.region)
    s3 = session.client("s3")
    ddb = session.resource("dynamodb")
    table = ddb.Table(args.table)

    key = os.path.basename(args.file)

    print(f"Uploading {args.file} -> s3://{args.bucket}/{key} ...")
    s3.upload_file(args.file, args.bucket, key)
    print("[ok] Upload complete. Waiting for Lambda + Rekognition to process...")

    deadline = time.time() + args.wait
    found = None
    while time.time() < deadline:
        resp = table.query(
            KeyConditionExpression=boto3.dynamodb.conditions.Key("image_name").eq(key),
            ScanIndexForward=False,
            Limit=1,
        )
        items = resp.get("Items", [])
        if items:
            found = items[0]
            break
        time.sleep(2)

    if not found:
        print("[warn] No result found yet - check CloudWatch Logs for the Lambda function.")
        return

    print("\n== Detection Result ==")
    print(f"Image           : {found['image_name']}")
    print(f"Timestamp       : {found['timestamp']}")
    print(f"Weapon detected : {found['weapon_detected']}")
    print(f"Top labels (by confidence):")
    for label in found.get("labels", []):
        print(f"  - {label['name']}: {label['confidence']}%")


if __name__ == "__main__":
    sys.exit(main())

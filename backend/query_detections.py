"""
query_detections.py
=====================
Utility to inspect stored detection results in DynamoDB.

Usage:
    python query_detections.py --table AirportSecurityDetections
    python query_detections.py --table AirportSecurityDetections --weapons-only
"""

import argparse
import sys

import boto3
from boto3.dynamodb.conditions import Attr


def parse_args():
    parser = argparse.ArgumentParser(description="List detection results from DynamoDB")
    parser.add_argument("--table", default="AirportSecurityDetections", help="DynamoDB table name")
    parser.add_argument("--region", default=boto3.session.Session().region_name or "ap-south-1")
    parser.add_argument("--weapons-only", action="store_true", help="Only show records with weapon_detected=True")
    return parser.parse_args()


def main():
    args = parse_args()
    session = boto3.session.Session(region_name=args.region)
    ddb = session.resource("dynamodb")
    table = ddb.Table(args.table)

    scan_kwargs = {}
    if args.weapons_only:
        scan_kwargs["FilterExpression"] = Attr("weapon_detected").eq(True)

    items = []
    resp = table.scan(**scan_kwargs)
    items.extend(resp.get("Items", []))
    while "LastEvaluatedKey" in resp:
        scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        resp = table.scan(**scan_kwargs)
        items.extend(resp.get("Items", []))

    if not items:
        print("No records found.")
        return

    items.sort(key=lambda i: i["timestamp"], reverse=True)

    for item in items:
        flag = "🚨 WEAPON" if item.get("weapon_detected") else "clear"
        print(f"[{flag}] {item['image_name']}  ({item['timestamp']})")
        for label in item.get("labels", []):
            print(f"    - {label['name']}: {label['confidence']}%")
        print()


if __name__ == "__main__":
    sys.exit(main())

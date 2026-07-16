"""
teardown_infrastructure.py
============================
Removes all AWS resources created by setup_infrastructure.py
(S3 bucket, SQS queue, DynamoDB table, SNS topic, IAM role, Lambda function).

Usage:
    python teardown_infrastructure.py --bucket my-airport-security-bucket \
                                       --region us-east-1
"""

import argparse
import sys

import boto3
from botocore.exceptions import ClientError


def parse_args():
    parser = argparse.ArgumentParser(description="Tear down the airport security AWS stack")
    parser.add_argument("--bucket", required=True, help="S3 bucket name used for image uploads")
    parser.add_argument("--queue", default="AirportSecurityImageQueue", help="SQS queue name")
    parser.add_argument("--table", default="AirportSecurityDetections", help="DynamoDB table name")
    parser.add_argument("--topic", default="AirportSecurityWeaponAlerts", help="SNS topic name")
    parser.add_argument("--function-name", default="AirportSecurityScreeningFunction", help="Lambda function name")
    parser.add_argument("--role-name", default="AirportSecurityLambdaRole", help="IAM role name for Lambda")
    parser.add_argument("--region", default=boto3.session.Session().region_name or "us-east-1")
    return parser.parse_args()


def empty_and_delete_bucket(s3, bucket_name):
    try:
        # Remove any leftover notification configuration first (avoids dangling refs)
        s3.put_bucket_notification_configuration(Bucket=bucket_name, NotificationConfiguration={})

        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket_name):
            objects = page.get("Contents", [])
            if objects:
                s3.delete_objects(
                    Bucket=bucket_name,
                    Delete={"Objects": [{"Key": o["Key"]} for o in objects]},
                )
        s3.delete_bucket(Bucket=bucket_name)
        print(f"[ok] Deleted S3 bucket: {bucket_name}")
    except ClientError as e:
        print(f"[warn] Could not delete bucket {bucket_name}: {e}")


def remove_event_source_mapping(lambda_client, function_name, queue_arn):
    try:
        mappings = lambda_client.list_event_source_mappings(
            FunctionName=function_name, EventSourceArn=queue_arn
        )
        for m in mappings.get("EventSourceMappings", []):
            lambda_client.delete_event_source_mapping(UUID=m["UUID"])
            print(f"[ok] Removed SQS -> Lambda event source mapping")
    except ClientError as e:
        print(f"[warn] Could not remove event source mapping: {e}")


def delete_sqs_queue(sqs, queue_name):
    try:
        resp = sqs.get_queue_url(QueueName=queue_name)
        queue_url = resp["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(
            QueueUrl=queue_url, AttributeNames=["QueueArn"]
        )["Attributes"]["QueueArn"]
        sqs.delete_queue(QueueUrl=queue_url)
        print(f"[ok] Deleted SQS queue: {queue_name}")
        return queue_arn
    except ClientError as e:
        print(f"[warn] Could not delete queue {queue_name}: {e}")
        return None


def delete_dynamodb_table(ddb, table_name):
    try:
        ddb.delete_table(TableName=table_name)
        print(f"[ok] Deleted DynamoDB table: {table_name}")
    except ClientError as e:
        print(f"[warn] Could not delete table {table_name}: {e}")


def delete_sns_topic(sns, topic_name, account_id, region):
    topic_arn = f"arn:aws:sns:{region}:{account_id}:{topic_name}"
    try:
        sns.delete_topic(TopicArn=topic_arn)
        print(f"[ok] Deleted SNS topic: {topic_name}")
    except ClientError as e:
        print(f"[warn] Could not delete topic {topic_name}: {e}")


def delete_lambda(lambda_client, function_name):
    try:
        lambda_client.delete_function(FunctionName=function_name)
        print(f"[ok] Deleted Lambda function: {function_name}")
    except ClientError as e:
        print(f"[warn] Could not delete function {function_name}: {e}")


def delete_iam_role(iam, role_name):
    try:
        iam.detach_role_policy(
            RoleName=role_name,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )
    except ClientError:
        pass
    try:
        iam.delete_role_policy(RoleName=role_name, PolicyName="AirportSecurityLambdaPolicy")
    except ClientError:
        pass
    try:
        iam.delete_role(RoleName=role_name)
        print(f"[ok] Deleted IAM role: {role_name}")
    except ClientError as e:
        print(f"[warn] Could not delete role {role_name}: {e}")


def main():
    args = parse_args()
    region = args.region

    session = boto3.session.Session(region_name=region)
    s3 = session.client("s3")
    sqs = session.client("sqs")
    ddb = session.client("dynamodb")
    sns = session.client("sns")
    iam = session.client("iam")
    lambda_client = session.client("lambda")
    sts = session.client("sts")

    account_id = sts.get_caller_identity()["Account"]

    print(f"== Tearing down Airport Security stack in {region} ==\n")

    # Remove the S3 notification config before deleting the queue so S3 never
    # points at a queue ARN that no longer exists.
    empty_and_delete_bucket_first_step = None
    try:
        s3.put_bucket_notification_configuration(Bucket=args.bucket, NotificationConfiguration={})
    except ClientError:
        pass

    queue_arn = None
    try:
        resp = sqs.get_queue_url(QueueName=args.queue)
        queue_arn = sqs.get_queue_attributes(
            QueueUrl=resp["QueueUrl"], AttributeNames=["QueueArn"]
        )["Attributes"]["QueueArn"]
    except ClientError:
        pass

    if queue_arn:
        remove_event_source_mapping(lambda_client, args.function_name, queue_arn)

    delete_lambda(lambda_client, args.function_name)
    delete_iam_role(iam, args.role_name)
    delete_sns_topic(sns, args.topic, account_id, region)
    delete_dynamodb_table(ddb, args.table)
    delete_sqs_queue(sqs, args.queue)
    empty_and_delete_bucket(s3, args.bucket)

    print("\n== Teardown complete ==")


if __name__ == "__main__":
    sys.exit(main())

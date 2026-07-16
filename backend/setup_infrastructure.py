"""
setup_infrastructure.py
========================
Provisions all AWS resources for the Airport Security Image Screening system
using boto3:

    1. S3 bucket             - image intake (upload target)
    2. SQS queue              - buffers S3 upload events for Lambda
    3. DynamoDB table         - stores image_name, top-N labels, confidence, timestamp
    4. SNS topic (+ email)    - weapon detection alerts
    5. IAM role + policy      - execution role for the Lambda function
    6. Lambda function        - packaged from lambda/lambda_function.py
    7. S3 -> SQS notification - S3 sends ObjectCreated events to the queue
    8. SQS -> Lambda mapping  - Lambda polls the queue and processes events

Pipeline: S3 -> SQS -> Lambda -> Rekognition -> DynamoDB -> SNS (on weapon)

Usage:
    python setup_infrastructure.py --bucket my-airport-security-bucket \
                                    --email security-team@example.com \
                                    --region us-east-1

Run `python setup_infrastructure.py --help` for all options.
Run `python teardown_infrastructure.py` to remove everything again.
"""

import argparse
import json
import os
import sys
import time
import zipfile

import boto3
from botocore.exceptions import ClientError

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
LAMBDA_SRC = os.path.join(THIS_DIR, "lambda", "lambda_function.py")
BUILD_DIR = os.path.join(THIS_DIR, "build")
ZIP_PATH = os.path.join(BUILD_DIR, "lambda_function.zip")


def parse_args():
    parser = argparse.ArgumentParser(description="Provision the airport security AWS stack (S3 -> SQS -> Lambda)")
    parser.add_argument("--bucket", required=True, help="S3 bucket name for image uploads (must be globally unique)")
    parser.add_argument("--queue", default="AirportSecurityImageQueue", help="SQS queue name")
    parser.add_argument("--table", default="AirportSecurityDetections", help="DynamoDB table name")
    parser.add_argument("--topic", default="AirportSecurityWeaponAlerts", help="SNS topic name")
    parser.add_argument("--function-name", default="AirportSecurityScreeningFunction", help="Lambda function name")
    parser.add_argument("--role-name", default="AirportSecurityLambdaRole", help="IAM role name for Lambda")
    parser.add_argument("--email", help="Email address to subscribe to SNS weapon alerts")
    parser.add_argument("--region", default=boto3.session.Session().region_name or "us-east-1")
    parser.add_argument("--min-confidence", default="70", help="Minimum Rekognition confidence threshold")
    parser.add_argument("--top-n-labels", default="5", help="Number of top labels (by confidence) to store per image")
    parser.add_argument("--visibility-timeout", type=int, default=90,
                         help="SQS visibility timeout in seconds (should be >= Lambda timeout)")
    return parser.parse_args()


def build_lambda_zip():
    os.makedirs(BUILD_DIR, exist_ok=True)
    if os.path.exists(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(LAMBDA_SRC, arcname="lambda_function.py")
    print(f"[ok] Packaged Lambda code -> {ZIP_PATH}")
    return ZIP_PATH


def create_s3_bucket(s3, bucket_name, region):
    try:
        if region == "us-east-1":
            s3.create_bucket(Bucket=bucket_name)
        else:
            s3.create_bucket(
                Bucket=bucket_name,
                CreateBucketConfiguration={"LocationConstraint": region},
            )
        print(f"[ok] Created S3 bucket: {bucket_name}")
    except ClientError as e:
        if e.response["Error"]["Code"] in ("BucketAlreadyOwnedByYou",):
            print(f"[skip] Bucket {bucket_name} already exists and is owned by you")
        else:
            raise

    # Block public access - images may be sensitive
    s3.put_public_access_block(
        Bucket=bucket_name,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    return bucket_name


def create_sqs_queue(sqs, queue_name, bucket_name, account_id, region, visibility_timeout):
    """Create the SQS queue and attach a policy allowing S3 to send messages to it."""
    try:
        resp = sqs.create_queue(
            QueueName=queue_name,
            Attributes={
                "VisibilityTimeout": str(visibility_timeout),
                "MessageRetentionPeriod": str(4 * 24 * 60 * 60),  # 4 days
            },
        )
        queue_url = resp["QueueUrl"]
        print(f"[ok] Created SQS queue: {queue_name}")
    except ClientError as e:
        if e.response["Error"]["Code"] == "QueueAlreadyExists":
            resp = sqs.get_queue_url(QueueName=queue_name)
            queue_url = resp["QueueUrl"]
            print(f"[skip] SQS queue {queue_name} already exists")
        else:
            raise

    queue_arn = sqs.get_queue_attributes(
        QueueUrl=queue_url, AttributeNames=["QueueArn"]
    )["Attributes"]["QueueArn"]

    # Allow S3 (from this specific bucket) to send messages to the queue
    queue_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowS3SendMessage",
                "Effect": "Allow",
                "Principal": {"Service": "s3.amazonaws.com"},
                "Action": "sqs:SendMessage",
                "Resource": queue_arn,
                "Condition": {
                    "ArnEquals": {"aws:SourceArn": f"arn:aws:s3:::{bucket_name}"},
                    "StringEquals": {"aws:SourceAccount": account_id},
                },
            }
        ],
    }
    sqs.set_queue_attributes(
        QueueUrl=queue_url,
        Attributes={"Policy": json.dumps(queue_policy)},
    )
    print(f"[ok] Granted S3 bucket permission to send messages to the queue")

    return queue_url, queue_arn


def create_dynamodb_table(ddb, table_name):
    try:
        ddb.create_table(
            TableName=table_name,
            KeySchema=[
                {"AttributeName": "image_name", "KeyType": "HASH"},
                {"AttributeName": "timestamp", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "image_name", "AttributeType": "S"},
                {"AttributeName": "timestamp", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        print(f"[ok] Creating DynamoDB table: {table_name} (waiting for ACTIVE)...")
        waiter = ddb.get_waiter("table_exists")
        waiter.wait(TableName=table_name)
        print(f"[ok] DynamoDB table active: {table_name}")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceInUseException":
            print(f"[skip] DynamoDB table {table_name} already exists")
        else:
            raise
    return table_name


def create_sns_topic(sns, topic_name, email=None):
    resp = sns.create_topic(Name=topic_name)
    topic_arn = resp["TopicArn"]
    print(f"[ok] SNS topic ready: {topic_arn}")

    if email:
        sns.subscribe(TopicArn=topic_arn, Protocol="email", Endpoint=email)
        print(f"[ok] Subscribed {email} to SNS topic (check inbox to confirm subscription)")

    return topic_arn


def create_iam_role(iam, role_name, bucket_name, table_name, topic_arn, queue_arn):
    trust_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "lambda.amazonaws.com"},
                "Action": "sts:AssumeRole",
            }
        ],
    }

    try:
        role = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            Description="Execution role for Airport Security screening Lambda",
        )
        role_arn = role["Role"]["Arn"]
        print(f"[ok] Created IAM role: {role_name}")
        # Give IAM a moment to propagate before attaching policies / creating the function
        time.sleep(8)
    except ClientError as e:
        if e.response["Error"]["Code"] == "EntityAlreadyExists":
            role = iam.get_role(RoleName=role_name)
            role_arn = role["Role"]["Arn"]
            print(f"[skip] IAM role {role_name} already exists")
        else:
            raise

    iam.attach_role_policy(
        RoleName=role_name,
        PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
    )

    inline_policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ReadUploadedImages",
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": f"arn:aws:s3:::{bucket_name}/*",
            },
            {
                "Sid": "RekognitionDetect",
                "Effect": "Allow",
                "Action": ["rekognition:DetectLabels"],
                "Resource": "*",
            },
            {
                "Sid": "WriteDetections",
                "Effect": "Allow",
                "Action": ["dynamodb:PutItem"],
                "Resource": f"arn:aws:dynamodb:*:*:table/{table_name}",
            },
            {
                "Sid": "PublishAlerts",
                "Effect": "Allow",
                "Action": ["sns:Publish"],
                "Resource": topic_arn,
            },
            {
                "Sid": "ConsumeQueue",
                "Effect": "Allow",
                "Action": [
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                ],
                "Resource": queue_arn,
            },
        ],
    }

    iam.put_role_policy(
        RoleName=role_name,
        PolicyName="AirportSecurityLambdaPolicy",
        PolicyDocument=json.dumps(inline_policy),
    )
    print(f"[ok] Attached permissions (S3 read, Rekognition, DynamoDB write, SNS publish, SQS consume)")

    return role_arn


def create_or_update_lambda(lambda_client, function_name, role_arn, zip_path,
                             table_name, topic_arn, min_confidence, top_n_labels, max_retries=6):
    with open(zip_path, "rb") as f:
        zip_bytes = f.read()

    env_vars = {
        "DYNAMODB_TABLE": table_name,
        "SNS_TOPIC_ARN": topic_arn,
        "MIN_CONFIDENCE": str(min_confidence),
        "TOP_N_LABELS": str(top_n_labels),
    }

    for attempt in range(max_retries):
        try:
            resp = lambda_client.create_function(
                FunctionName=function_name,
                Runtime="python3.12",
                Role=role_arn,
                Handler="lambda_function.lambda_handler",
                Code={"ZipFile": zip_bytes},
                Timeout=60,
                MemorySize=256,
                Environment={"Variables": env_vars},
                Description="Detects weapons in uploaded images via Rekognition (S3 -> SQS -> Lambda)",
            )
            print(f"[ok] Created Lambda function: {function_name}")
            return resp["FunctionArn"]
        except ClientError as e:
            code = e.response["Error"]["Code"]
            if code == "ResourceConflictException":
                # Function already exists - update code + config instead
                lambda_client.update_function_code(FunctionName=function_name, ZipFile=zip_bytes)
                waiter = lambda_client.get_waiter("function_updated")
                waiter.wait(FunctionName=function_name)
                resp = lambda_client.update_function_configuration(
                    FunctionName=function_name,
                    Role=role_arn,
                    Environment={"Variables": env_vars},
                    Timeout=60,
                    MemorySize=256,
                )
                print(f"[ok] Updated existing Lambda function: {function_name}")
                return resp["FunctionArn"]
            elif code == "InvalidParameterValueException" and attempt < max_retries - 1:
                # IAM role not yet propagated - wait and retry
                print("[wait] IAM role not yet propagated, retrying...")
                time.sleep(5)
                continue
            else:
                raise

    raise RuntimeError("Failed to create Lambda function after retries")


def add_sqs_trigger(lambda_client, function_name, queue_arn, batch_size=5):
    """Wire the SQS queue to the Lambda function via an event source mapping."""
    try:
        existing = lambda_client.list_event_source_mappings(
            FunctionName=function_name, EventSourceArn=queue_arn
        )
        if existing.get("EventSourceMappings"):
            print(f"[skip] SQS -> Lambda event source mapping already exists")
            return

        lambda_client.create_event_source_mapping(
            EventSourceArn=queue_arn,
            FunctionName=function_name,
            BatchSize=batch_size,
            FunctionResponseTypes=["ReportBatchItemFailures"],
        )
        print(f"[ok] SQS queue now triggers Lambda (batch size {batch_size})")
    except ClientError as e:
        raise RuntimeError(f"Failed to create SQS event source mapping: {e}")


def add_s3_to_sqs_notification(s3, bucket_name, queue_arn):
    """Configure the S3 bucket to send ObjectCreated events to the SQS queue."""
    s3.put_bucket_notification_configuration(
        Bucket=bucket_name,
        NotificationConfiguration={
            "QueueConfigurations": [
                {
                    "QueueArn": queue_arn,
                    "Events": ["s3:ObjectCreated:*"],
                }
            ]
        },
    )
    print(f"[ok] S3 bucket now sends upload events to the SQS queue")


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

    print(f"== Provisioning Airport Security stack (S3 -> SQS -> Lambda) in {region} (account {account_id}) ==\n")

    create_s3_bucket(s3, args.bucket, region)
    queue_url, queue_arn = create_sqs_queue(sqs, args.queue, args.bucket, account_id, region, args.visibility_timeout)
    create_dynamodb_table(ddb, args.table)
    topic_arn = create_sns_topic(sns, args.topic, args.email)
    role_arn = create_iam_role(iam, args.role_name, args.bucket, args.table, topic_arn, queue_arn)
    zip_path = build_lambda_zip()
    function_arn = create_or_update_lambda(
        lambda_client, args.function_name, role_arn, zip_path,
        args.table, topic_arn, args.min_confidence, args.top_n_labels,
    )
    add_sqs_trigger(lambda_client, args.function_name, queue_arn)
    add_s3_to_sqs_notification(s3, args.bucket, queue_arn)

    print("\n== Stack ready ==")
    print(f"Pipeline: S3 -> SQS ({args.queue}) -> Lambda -> Rekognition -> DynamoDB -> SNS")
    print(f"Upload an image to test:  aws s3 cp your_image.jpg s3://{args.bucket}/")
    print(f"Or run:                   python upload_test_image.py --bucket {args.bucket} --file your_image.jpg --region {region}")
    print(f"Check results in DynamoDB table: {args.table}")
    print(f"Each record stores the top {args.top_n_labels} labels by confidence.")
    if args.email:
        print(f"Confirm the SNS email subscription sent to: {args.email}")


if __name__ == "__main__":
    sys.exit(main())

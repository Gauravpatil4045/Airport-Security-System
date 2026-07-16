# Airport Security Image Screening System

A serverless AWS pipeline that screens uploaded images for weapons using
Amazon Rekognition, logs the **top 5 labels by confidence** to DynamoDB, and
sends real-time SNS alerts when a weapon is detected. Built entirely with
**boto3 / Python** (backend only, no frontend).

## Architecture

```
 Image Upload
      |
      v
 +---------+   ObjectCreated event   +---------+   polls queue    +-----------------+
 |   S3    | ----------------------> |   SQS   | ----------------> |     Lambda      |
 | bucket  |                         |  queue  |                   | (Python 3.12)   |
 +---------+                         +---------+                   +---------+--------+
                                                                              |
                                                            detect_labels()   |
                                                                              v
                                                                    +--------------------+
                                                                    |    Rekognition     |
                                                                    +--------------------+
                                                                              |
                                                           top 5 labels by confidence
                                                                              v
                                                                    +--------------------+
                                                                    |     DynamoDB       |
                                                                    | (image_name,       |
                                                                    |  top-5 labels,      |
                                                                    |  confidence,        |
                                                                    |  timestamp)         |
                                                                    +--------------------+
                                                                              |
                                                           if weapon label found
                                                                              v
                                                                    +--------------------+
                                                                    |        SNS         |
                                                                    |  (email/SMS alert) |
                                                                    +--------------------+
```

**Why SQS in between S3 and Lambda?**
- Decouples ingestion from processing — bursts of uploads queue up instead of
  throttling or dropping Lambda invocations.
- Automatic retry: if processing fails, the message becomes visible again
  after the visibility timeout instead of being silently lost.
- The Lambda reports partial batch failures back to SQS
  (`ReportBatchItemFailures`), so only the messages that actually failed are
  retried — not the whole batch.

## Project structure

```
airport-security-system/
├── lambda/
│   └── lambda_function.py     # Core Lambda handler (SQS -> Rekognition -> DynamoDB -> SNS)
├── setup_infrastructure.py    # Provisions S3, SQS, DynamoDB, SNS, IAM, Lambda, wiring
├── teardown_infrastructure.py # Tears everything back down
├── upload_test_image.py       # Uploads a test image and polls for the result
├── query_detections.py        # Lists/filters stored detection records
├── requirements.txt
└── README.md
```

## DynamoDB schema

| Attribute                | Type    | Notes                                              |
|----------------------------|---------|-------------------------------------------------------|
| `image_name`               | String  | Partition key — S3 object key                          |
| `timestamp`                | String  | Sort key — ISO-8601 UTC timestamp                       |
| `bucket`                   | String  | Source S3 bucket                                        |
| `labels`                   | List    | **Top 5** `{name, confidence}` labels, sorted by confidence, descending |
| `total_labels_detected`    | Number  | How many labels Rekognition returned in total (before trimming to top 5) |
| `confidence`               | Number  | Highest confidence score among the top 5 labels         |
| `weapon_detected`          | Boolean | `true` if any label (checked against the *full* Rekognition result, not just the top 5) matched the weapon list |

> Note: weapon detection is checked against **all** labels Rekognition
> returns, not just the stored top 5 — so a weapon with lower confidence
> than 5 other objects in the frame still triggers an alert, even if it
> doesn't make the "top 5" stored in DynamoDB.

## Prerequisites

- Python 3.9+
- AWS credentials configured (`aws configure`) with permission to create S3,
  SQS, DynamoDB, SNS, IAM, and Lambda resources.
- `pip install -r requirements.txt`

## 1. Deploy the stack

```bash
python setup_infrastructure.py \
    --bucket my-airport-security-bucket \
    --email security-team@example.com \
    --region us-east-1
```

This script:
1. Creates the S3 intake bucket (public access blocked)
2. Creates the SQS queue and grants the bucket permission to send it messages
3. Creates the DynamoDB table (`AirportSecurityDetections`, pay-per-request)
4. Creates the SNS topic and subscribes your email (confirm the subscription email)
5. Creates an IAM role scoped to only what the Lambda needs (S3 read, Rekognition, DynamoDB write, SNS publish, SQS consume)
6. Packages and deploys `lambda_function.py` as a Lambda function
7. Wires up SQS -> Lambda (event source mapping)
8. Wires up S3 -> SQS (bucket notification configuration)

Useful flags:
- `--top-n-labels` — how many top labels to store per image (default `5`)
- `--min-confidence` — minimum Rekognition confidence % to even consider a label (default `70`)
- `--visibility-timeout` — SQS visibility timeout in seconds (default `90`, should stay ≥ Lambda timeout)

Run `python setup_infrastructure.py --help` for the full list.

## 2. Test it

```bash
python upload_test_image.py --bucket my-airport-security-bucket --file suitcase.jpg --region us-east-1
```

This uploads the image (which fires the pipeline via S3 -> SQS -> Lambda) and
polls DynamoDB until the result appears, printing the top 5 labels and
whether a weapon was flagged. Because of the SQS hop, allow a few extra
seconds compared to a direct S3 -> Lambda setup (`--wait` defaults to 30s).

You can also upload directly:
```bash
aws s3 cp suitcase.jpg s3://my-airport-security-bucket/
```

## 3. Review results

```bash
python query_detections.py --table AirportSecurityDetections --region us-east-1
python query_detections.py --table AirportSecurityDetections --region us-east-1 --weapons-only
```

## 4. Tear down

```bash
python teardown_infrastructure.py --bucket my-airport-security-bucket --region us-east-1
```

This removes the event source mapping, S3 notification config, Lambda,
IAM role, SNS topic, DynamoDB table, SQS queue, and S3 bucket.

## How weapon detection works

`lambda_function.py` calls `rekognition.detect_labels()` on every uploaded
image and compares **all** returned labels (and their Rekognition-provided
parent categories) against a configurable set in `WEAPON_LABELS`:

```python
WEAPON_LABELS = {
    "weapon", "gun", "handgun", "pistol", "rifle", "firearm",
    "knife", "blade", "sword", "dagger", "ammunition", "bullet",
    "bomb", "explosive", "grenade", "shotgun", "revolver", "weaponry",
}
```

Only the **top 5 by confidence** are written to DynamoDB
(`TOP_N_LABELS` environment variable, configurable via `--top-n-labels`), but
weapon matching runs against the complete label set so nothing gets missed
due to trimming.

## How the SQS hop works

1. S3 sends an `ObjectCreated` event to the SQS queue (not directly to Lambda).
2. Lambda has an **event source mapping** on the queue — AWS automatically
   polls SQS and invokes Lambda with a batch of messages (`BatchSize=5` by default).
3. Each SQS message body contains the original S3 event JSON, which
   `lambda_function.py` unwraps (`json.loads(sqs_record["body"])`) before
   processing.
4. If a message fails to process, its ID is returned in `batchItemFailures`
   so only that message is retried, not the whole batch.

## Notes / production considerations

- For production, consider adding a **dead-letter queue** (DLQ) to the SQS
  queue so messages that repeatedly fail don't retry forever.
- Rekognition `detect_labels` is a general-purpose object/scene detector. For
  higher-accuracy weapon detection you could evaluate Amazon Rekognition
  Custom Labels trained on a security-specific dataset.
- SNS is configured for email in this example; you can add SMS or additional
  subscribers (e.g. a security operations Slack webhook via SNS -> Lambda) by
  calling `sns.subscribe()` with different protocols.
- Consider encryption at rest (SSE-KMS) for the S3 bucket, SQS queue, and
  DynamoDB table for production deployments.

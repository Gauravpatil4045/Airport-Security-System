import os
import boto3

from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS

# =====================================================
# Flask App
# =====================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")

app = Flask(__name__, static_folder=FRONTEND_DIR)
CORS(app)

# =====================================================
# AWS Configuration
# =====================================================

REGION = "ap-south-1"

BUCKET_NAME = "gaurav-airport-security-2026"

TABLE_NAME = "AirportSecurityDetections"

session = boto3.Session(region_name=REGION)

s3 = session.client("s3")

dynamodb = session.resource("dynamodb")

table = dynamodb.Table(TABLE_NAME)

# =====================================================
# Frontend
# =====================================================

@app.route("/")
def home():
    return send_from_directory(FRONTEND_DIR, "index.html")


@app.route("/<path:path>")
def frontend(path):
    return send_from_directory(FRONTEND_DIR, path)

# =====================================================
# Upload API
# =====================================================

@app.route("/upload", methods=["POST"])
def upload():

    print("\n==========================")
    print("UPLOAD REQUEST RECEIVED")
    print("==========================")

    if "image" not in request.files:

        return jsonify({

            "success": False,

            "message": "No Image Received"

        })

    image = request.files["image"]

    filename = image.filename

    print("Uploading:", filename)

    try:

        s3.upload_fileobj(

            image,

            BUCKET_NAME,

            filename

        )

        print("Uploaded Successfully")

        return jsonify({

            "success": True,

            "filename": filename,

            "message": "Uploaded Successfully"

        })

    except Exception as e:

        print(e)

        return jsonify({

            "success": False,

            "message": str(e)

        })


# =====================================================
# Detection History API
# =====================================================

@app.route("/detections")
def detections():

    try:

        response = table.scan()

        items = response.get("Items", [])

        items.sort(

            key=lambda x: x["timestamp"],

            reverse=True

        )

        return jsonify(items)

    except Exception as e:

        return jsonify({

            "success": False,

            "message": str(e)

        })


# =====================================================

if __name__ == "__main__":

    app.run(

        host="0.0.0.0",

        port=5000,

        debug=True

    )
    
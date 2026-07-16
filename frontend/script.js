// ==========================================
// Airport Security Dashboard
// ==========================================

// Flask Backend URL
const API_URL = "http://127.0.0.1:5000";

// DOM Elements
const imageInput = document.getElementById("imageInput");
const preview = document.getElementById("preview");
const statusBox = document.getElementById("status");

const totalImages = document.getElementById("totalImages");
const weaponCount = document.getElementById("weaponCount");
const safeCount = document.getElementById("safeCount");

const tableBody = document.getElementById("tableBody");

// ------------------------------------------
// Image Preview
// ------------------------------------------

imageInput.addEventListener("change", function () {

    const file = this.files[0];

    if (!file) return;

    preview.src = URL.createObjectURL(file);

    preview.classList.remove("d-none");

});
// ==========================================
// Upload Image to Flask
// ==========================================

async function uploadImage() {

    const file = imageInput.files[0];

    if (!file) {

        alert("Please select an image.");

        return;
    }

    statusBox.className = "alert alert-info";
    statusBox.innerHTML = "📤 Uploading image to S3...";

    const formData = new FormData();

    formData.append("image", file);

    try {

        const response = await fetch(API_URL + "/upload", {

            method: "POST",

            body: formData

        });

        const result = await response.json();

        if (result.success) {

            statusBox.className = "alert alert-warning";

            statusBox.innerHTML =
                "⏳ Image uploaded successfully. Waiting for Rekognition...";

            // Wait for Lambda + Rekognition
            setTimeout(loadDetections, 5000);

        }

        else {

            statusBox.className = "alert alert-danger";

            statusBox.innerHTML = result.message;

        }

    }

    catch (error) {

        console.error(error);

        statusBox.className = "alert alert-danger";

        statusBox.innerHTML =
            "❌ Cannot connect to Flask Server.";

    }

}
// ==========================================
// Load Detection History
// ==========================================

async function loadDetections() {

    try {

        const response = await fetch(API_URL + "/detections");

        const detections = await response.json();

        tableBody.innerHTML = "";

        let total = detections.length;
        let weapon = 0;
        let safe = 0;

        detections.forEach(item => {

            if (item.weapon_detected)
                weapon++;
            else
                safe++;

            const badge = item.weapon_detected
                ? "bg-danger"
                : "bg-success";

            const status = item.weapon_detected
                ? "🚨 Weapon"
                : "✅ Safe";

            const confidence =
                item.labels.length > 0
                    ? item.labels[0].confidence
                    : "-";

            const labels =
                item.labels
                    .map(label => label.name)
                    .join(", ");

            const row = `

            <tr>

                <td>${item.image_name}</td>

                <td>
                    <span class="badge ${badge}">
                        ${status}
                    </span>
                </td>

                <td>${confidence}%</td>

                <td>${labels}</td>

                <td>${new Date(item.timestamp).toLocaleString()}</td>

            </tr>

            `;

            tableBody.innerHTML += row;

        });

        totalImages.innerHTML = total;
        weaponCount.innerHTML = weapon;
        safeCount.innerHTML = safe;

        statusBox.className = "alert alert-success";
        statusBox.innerHTML = "✅ Dashboard Updated";

    }

    catch (error) {

        console.error(error);

        statusBox.className = "alert alert-danger";
        statusBox.innerHTML =
            "❌ Unable to load detections.";

    }

}
// ==========================================
// Dashboard Initialization
// ==========================================

// Load existing detections when the page opens
window.onload = function () {

    loadDetections();

};

// Refresh detection history every 10 seconds
setInterval(() => {

    loadDetections();

}, 10000);

// ==========================================
// Utility Function (Optional)
// ==========================================

function resetDashboard() {

    imageInput.value = "";

    preview.src = "";

    preview.classList.add("d-none");

    statusBox.className = "alert alert-secondary";

    statusBox.innerHTML = "Waiting for image...";

}
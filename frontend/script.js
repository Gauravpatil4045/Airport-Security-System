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
const refreshButton = document.getElementById("refreshButton");
const toggleHistoryBtn = document.getElementById("toggleHistoryBtn");
const historySection = document.getElementById("historySection");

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

    if (refreshButton) {
        refreshButton.disabled = true;
        refreshButton.innerHTML = "⏳ Refreshing...";
    }

    statusBox.className = "alert alert-info";
    statusBox.innerHTML = "🔄 Refreshing detection history...";

    try {

        const response = await fetch(API_URL + "/detections", {
            headers: { Accept: "application/json" }
        });

        if (!response.ok) {
            throw new Error(`Server returned ${response.status}`);
        }

        const payload = await response.json();
        const detections = Array.isArray(payload) ? payload : (payload.items || []);

        tableBody.innerHTML = "";

        let total = detections.length;
        let weapon = 0;
        let safe = 0;

        if (detections.length === 0) {
            tableBody.innerHTML = `
                <tr>
                    <td colspan="5" class="text-center">No detections yet...</td>
                </tr>
            `;
        }

        detections.forEach(item => {

            const isWeapon = Boolean(item.weapon_detected);
            if (isWeapon) weapon++; else safe++;

            const badge = isWeapon ? "bg-danger" : "bg-success";
            const status = isWeapon ? "🚨 Weapon" : "✅ Safe";

            const labelsList = Array.isArray(item.labels) ? item.labels : [];
            const confidence = labelsList.length > 0 ? labelsList[0].confidence : "-";
            const labels = labelsList.map(label => label.name).filter(Boolean).join(", ") || "No labels";
            const timestamp = item.timestamp ? new Date(item.timestamp).toLocaleString() : "Unknown";

            const row = `

            <tr>

                <td>${item.image_name || "Unknown image"}</td>

                <td>
                    <span class="badge ${badge}">
                        ${status}
                    </span>
                </td>

                <td>${confidence}%</td>

                <td>${labels}</td>

                <td>${timestamp}</td>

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

        tableBody.innerHTML = `
            <tr>
                <td colspan="5" class="text-center text-danger">Unable to load detections right now.</td>
            </tr>
        `;

        statusBox.className = "alert alert-danger";
        statusBox.innerHTML ="❌ Unable to load detections.";

    }

    finally {
        if (refreshButton) {
            refreshButton.disabled = false;
            refreshButton.innerHTML = "🔄 Refresh";
        }
    }

}
// ==========================================
// Dashboard Initialization
// ==========================================

function toggleHistory() {

    if (!historySection || !toggleHistoryBtn) return;

    const isHidden = historySection.classList.toggle("d-none");

    toggleHistoryBtn.setAttribute("aria-expanded", String(!isHidden));
    toggleHistoryBtn.title = isHidden ? "Show detection history" : "Hide detection history";

    if (!isHidden) {
        loadDetections();
    }

}

// Load existing detections when the page opens
window.onload = function () {

    loadDetections();

};

if (toggleHistoryBtn) {
    toggleHistoryBtn.addEventListener("click", toggleHistory);
}

if (refreshButton) {
    refreshButton.addEventListener("click", function () {
        loadDetections();
    });
}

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
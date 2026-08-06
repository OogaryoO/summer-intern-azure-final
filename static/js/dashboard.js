const statusBox = document.getElementById("status");

const dashboardContainer = document.getElementById(
    "dashboard-container"
);

const syncButton = document.getElementById(
    "sync-cost"
);

const syncResult = document.getElementById(
    "sync-result"
);

const reloadButton = document.getElementById(
    "reload-dashboard"
);

function showStatus(message, isError = false) {
    statusBox.textContent = message;
    statusBox.hidden = false;
    statusBox.classList.toggle("error", isError);
}

function showSyncResult(message, isError = false) {
    syncResult.textContent = message;
    syncResult.hidden = false;
    syncResult.classList.toggle(
        "error",
        isError
    );
}

function loadMetabaseScript(metabaseUrl) {
    return new Promise((resolve, reject) => {
        const existingScript = document.getElementById(
            "metabase-embed-script"
        );

        if (existingScript) {
            if (customElements.get("metabase-dashboard")) {
                resolve();
                return;
            }

            existingScript.addEventListener(
                "load",
                resolve,
                { once: true }
            );

            existingScript.addEventListener(
                "error",
                reject,
                { once: true }
            );

            return;
        }

        const script = document.createElement("script");

        script.id = "metabase-embed-script";
        script.src =
            `${metabaseUrl}/app/embed.js`;
        script.defer = true;

        script.addEventListener(
            "load",
            resolve,
            { once: true }
        );

        script.addEventListener(
            "error",
            () => {
                reject(
                    new Error(
                        "無法載入 Metabase 嵌入程式"
                    )
                );
            },
            { once: true }
        );

        document.head.appendChild(script);
    });
}

async function getMetabaseToken() {
    const response = await fetch(
        "/api/metabase-token",
        {
            method: "GET",
            credentials: "same-origin",
            headers: {
                "Accept": "application/json"
            }
        }
    );

    const result = await response.json();

    if (!response.ok || !result.ok) {
        throw new Error(
            result.error || "無法取得圖表存取憑證"
        );
    }

    return result;
}

async function syncCostData() {
    syncButton.disabled = true;
    reloadButton.disabled = true;

    showSyncResult("正在更新 Azure 成本資料...");

    try {
        const response = await fetch(
            "/api/cost/sync",
            {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Accept": "application/json",
                    "Content-Type": "application/json"
                }
            }
        );

        const result = await response.json();

        if (!response.ok || !result.ok) {
            throw new Error(
                result.error ||
                result.response?.error?.message ||
                "成本資料更新失敗"
            );
        }

        showSyncResult(
            `成本資料更新完成，共處理 ${result.writtenRows} 筆資料。`
        );

        await loadDashboard();

    } catch (error) {
        console.error(error);

        showSyncResult(
            `成本資料更新失敗：${error.message}`,
            true
        );

    } finally {
        syncButton.disabled = false;
        reloadButton.disabled = false;
    }
}

async function loadDashboard() {
    reloadButton.disabled = true;

    showStatus("正在載入成本圖表...");

    dashboardContainer.hidden = true;
    dashboardContainer.replaceChildren();

    try {
        const tokenData = await getMetabaseToken();

        window.metabaseConfig = {
            isGuest: true,
            instanceUrl: tokenData.metabaseUrl
        };

        await loadMetabaseScript(
            tokenData.metabaseUrl
        );

        await customElements.whenDefined(
            "metabase-dashboard"
        );

        const dashboard =
            document.createElement(
                "metabase-dashboard"
            );

        dashboard.setAttribute(
            "token",
            tokenData.token
        );

        dashboard.setAttribute(
            "with-title",
            "true"
        );

        dashboard.setAttribute(
            "with-downloads",
            "false"
        );

        dashboardContainer.appendChild(
            dashboard
        );

        dashboardContainer.hidden = false;
        statusBox.hidden = true;

    } catch (error) {
        console.error(error);

        showStatus(
            `圖表載入失敗：${error.message}`,
            true
        );

    } finally {
        if (!syncButton.disabled) {
            reloadButton.disabled = false;
        }
    }
}

reloadButton.addEventListener(
    "click",
    loadDashboard
);

document.addEventListener(
    "DOMContentLoaded",
    loadDashboard
);

syncButton.addEventListener(
    "click",
    syncCostData
);
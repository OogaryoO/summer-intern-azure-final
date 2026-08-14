const statusBox = document.getElementById("status");
const dashboardContainer = document.getElementById("dashboard-container");
const syncCostButton = document.getElementById("sync-cost");
const syncAdvisorButton = document.getElementById("sync-advisor");
const syncResult = document.getElementById("sync-result");
const reloadButton = document.getElementById("reload-dashboard");
const pageTitle = document.getElementById("page-title");
const pageDescription = document.getElementById("page-description");
const tabButtons = document.querySelectorAll(".tab-button");
const costDateFrom = document.getElementById("cost-date-from");
const costDateTo = document.getElementById("cost-date-to");
const costGranularity = document.getElementById("cost-granularity");

/*
 * 每個標籤對應的 Token API 與顯示文字。
 */
const dashboardSettings = {
    cost: {
        tokenUrl: "/api/metabase-token",
        title: "Azure 成本分析",
        description: "查看 Azure 成本與服務使用趨勢",
        loadingMessage: "正在載入 Azure 成本分析..."
    },
    advisor: {
        tokenUrl: "/api/metabase-token-advisor",
        title: "Azure 資源建議",
        description: "查看 Azure Advisor 資源最佳化建議",
        loadingMessage: "正在載入 Azure 資源建議..."
    }
};

/* 預設載入成本分析。 */
let currentDashboard = "cost";

/* 防止快速切換標籤時，前一個請求覆蓋後一個 Dashboard。 */
let dashboardRequestId = 0;

function getCurrentSettings() {
    return dashboardSettings[currentDashboard];
}

function showStatus(message, isError = false) {
    statusBox.textContent = message;
    statusBox.hidden = false;
    statusBox.classList.toggle("error", isError);
}

function showSyncResult(message, isError = false) {
    syncResult.textContent = message;
    syncResult.hidden = false;
    syncResult.classList.toggle("error", isError);
}

function clearSyncResult() {
    syncResult.textContent = "";
    syncResult.hidden = true;
    syncResult.classList.remove("error");
}

function setControlsDisabled(disabled) {
    syncCostButton.disabled = disabled;
    syncAdvisorButton.disabled = disabled;
    reloadButton.disabled = disabled;

    if (costDateFrom) {
        costDateFrom.disabled = disabled;
    }

    if (costDateTo) {
        costDateTo.disabled = disabled;
    }

    if (costGranularity) {
        costGranularity.disabled = disabled;
    }

    tabButtons.forEach(button => {
        button.disabled = disabled;
    });
}

/*
 * 更新標題、說明、同步按鈕和標籤狀態。
 */
function updatePageForDashboard() {
    const settings = getCurrentSettings();
    pageTitle.textContent = settings.title;
    pageDescription.textContent = settings.description;

    const isCostDashboard = currentDashboard === "cost";
    syncCostButton.hidden = !isCostDashboard;
    syncAdvisorButton.hidden = isCostDashboard;

    tabButtons.forEach(button => {
        const isActive = button.dataset.dashboard === currentDashboard;
        button.classList.toggle("active", isActive);
        button.setAttribute("aria-selected", isActive ? "true" : "false");
    });
}

/*
 * 根據目前標籤取得對應的 Metabase Token。
 */
async function getMetabaseToken() {
    const settings = getCurrentSettings();
    const response = await fetch(settings.tokenUrl, {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "application/json" }
    });

    let result;
    try {
        result = await response.json();
    } catch (error) {
        throw new Error("伺服器回傳的內容不是有效 JSON");
    }

    if (!response.ok || !result.ok) {
        throw new Error(result.error || "無法取得圖表存取憑證");
    }
    return result;
}

/*
 * 載入目前選取的 Dashboard。
 * token 由後端 /api/metabase-token 簽發，前端不寫死。
 */
async function loadDashboard() {
    const requestId = ++dashboardRequestId;
    const settings = getCurrentSettings();

    setControlsDisabled(true);
    showStatus(settings.loadingMessage);
    dashboardContainer.hidden = true;
    dashboardContainer.replaceChildren();

    try {
        const tokenData = await getMetabaseToken();

        // 使用者若已快速切換到別的標籤，捨棄舊結果
        if (requestId !== dashboardRequestId) {
            return;
        }

        // 由後端簽發的 token 建立 Metabase 網頁元件
        const dashboardElement = document.createElement("metabase-dashboard");
        dashboardElement.setAttribute("token", tokenData.token);
        dashboardElement.setAttribute("with-title", "true");
        dashboardElement.setAttribute("with-downloads", "true");

        dashboardContainer.replaceChildren(dashboardElement);
        dashboardContainer.hidden = false;
        statusBox.hidden = true;
    } catch (error) {
        if (requestId !== dashboardRequestId) {
            return;
        }
        showStatus(error.message || "載入圖表失敗", true);
        dashboardContainer.hidden = true;
    } finally {
        if (requestId === dashboardRequestId) {
            setControlsDisabled(false);
            updatePageForDashboard();
        }
    }
}

/*
 * 同步成本前，先更新 App Service Authentication 權杖。
 */
async function refreshAppServiceAuth() {
    const response = await fetch("/.auth/refresh", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
            Accept: "application/json"
        }
    });

    if (!response.ok) {
        throw new error(
            `登入權杖更新失敗，HTTP ${response.status}`
        );
    }
}
/*
 * 更新成本資料。
 */
// async function syncCostData() {
//     setControlsDisabled(true);
//     showSyncResult("正在更新 Azure 成本資料...");
//     try {
//         const response = await fetch("/api/cost/sync", {
//             method: "POST",
//             credentials: "same-origin",
//             headers: {
//                 Accept: "application/json",
//                 "Content-Type": "application/json"
//             }
//         });
//         const result = await response.json();
//         if (!response.ok || !result.ok) {
//             throw new Error(result.error || "更新成本資料失敗");
//         }
//         showSyncResult(`成本資料更新完成，寫入 ${result.writtenRows} 筆`);
//         await loadDashboard();
//     } catch (error) {
//         console.error(error);
//         showSyncResult(error.message || "更新成本資料失敗", true);
//     } finally {
//         setControlsDisabled(false);
//     }
// }
async function syncCostData() {
    const dateFrom = costDateFrom?.value;
    const dateTo = costDateTo?.value;
    const granularity = costGranularity?.value || "Daily";

    if (!dateFrom || !dateTo) {
        showSyncResult(
            "請選擇成本資料的開始日期與結束日期",
            true
        );
        return;
    }

    if (dateFrom > dateTo) {
        showSyncResult(
            "開始日期不可晚於結束日期",
            true
        );
        return;
    }

    setControlsDisabled(true);
    showSyncResult("正在更新登入權杖...");

    try {
        await refreshAppServiceAuth();

        showSyncResult("正在更新 Azure 成本資料...");

        const response = await fetch("/api/cost/sync", {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: {
                Accept: "application/json",
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                from: dateFrom,
                to: dateTo,
                granularity: granularity
            })
        });

        let result;

        try {
            result = await response.json();
        } catch (jsonError) {
            throw new Error(
                `成本同步 API 回傳的內容不是有效 JSON，HTTP ${response.status}`
            );
        }

        if (!response.ok || !result.ok) {
            const apiError =
                result.error ||
                result.response?.error?.message ||
                result.response?.message ||
                "更新成本資料失敗";

            throw new Error(apiError);
        }

        const receivedRows = result.receivedRows ?? 0;
        const writtenRows = result.writtenRows ?? 0;
        const deletedRows = result.deletedRows ?? 0;
        const pageCount = result.pageCount ?? 1;
        const resourceIdCoverage =
            result.resourceIdCoveragePercent;

        let message =
            `成本資料更新完成，` +
            `收到 ${receivedRows} 筆，` +
            `寫入 ${writtenRows} 筆，` +
            `取代舊資料 ${deletedRows} 筆，` +
            `共 ${pageCount} 頁`;

        if (
            resourceIdCoverage !== undefined &&
            resourceIdCoverage !== null
        ) {
            message +=
                `，ResourceId 覆蓋率 ${resourceIdCoverage}%`;
        }

        showSyncResult(message);

        await loadDashboard();
    } catch (error) {
        console.error(error);

        showSyncResult(
            error.message || "更新成本資料失敗",
            true
        );
    } finally {
        setControlsDisabled(false);
    }
}

/*
 * 更新 Advisor 資料。
 */
async function syncAdvisorData() {
    setControlsDisabled(true);
    showSyncResult("正在更新 Azure Advisor 資料...");
    try {
        const response = await fetch("/api/advisor/sync", {
            method: "POST",
            credentials: "same-origin",
            headers: {
                Accept: "application/json",
                "Content-Type": "application/json"
            }
        });
        const result = await response.json();
        if (!response.ok || !result.ok) {
            throw new Error(result.error || "更新 Advisor 資料失敗");
        }
        showSyncResult(`Advisor 資料更新完成，寫入 ${result.writtenRows} 筆`);
        await loadDashboard();
    } catch (error) {
        console.error(error);
        showSyncResult(error.message || "更新 Advisor 資料失敗", true);
    } finally {
        setControlsDisabled(false);
    }
}

/*
 * 切換成本或 Advisor。
 */
async function switchDashboard(dashboardType) {
    if (!dashboardSettings[dashboardType]) {
        return;
    }
    // 點到目前已選取的標籤，不重複載入。
    if (dashboardType === currentDashboard) {
        return;
    }
    currentDashboard = dashboardType;
    clearSyncResult();
    updatePageForDashboard();
    await loadDashboard();
}

/* 綁定標籤切換事件。 */
tabButtons.forEach(button => {
    button.addEventListener("click", () => {
        switchDashboard(button.dataset.dashboard);
    });
});

/* 綁定功能按鈕。 */
reloadButton.addEventListener("click", loadDashboard);
syncCostButton.addEventListener("click", syncCostData);
syncAdvisorButton.addEventListener("click", syncAdvisorData);

/* 頁面載入時，預設顯示成本 Dashboard。 */
document.addEventListener("DOMContentLoaded", () => {
    updatePageForDashboard();
    loadDashboard();
});

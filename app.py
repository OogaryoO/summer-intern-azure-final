import os
import json
import traceback
import urllib.request
import urllib.error
# from flask import Flask, request, jsonify
from flask import (
    Flask,
    request,
    jsonify,
    render_template
)
import hashlib
from datetime import datetime, date, timezone
from calendar import monthrange
import pyodbc
import time
import jwt

app = Flask(__name__)

ARM_BASE_URL = "https://management.azure.com"


@app.route("/")
def home():
    # return """
    # <h1>Azure Governance Dashboard</h1>
    # <ul>
    #   <li>/api/me</a></li>
    #   <li>/api/debug</a></li>
    #   <li>/.auth/refresh - 刷新 Token</a></li>
    #   <li>/api/resource-summary</a></li>
    #   <li>/api/advisor-summary </a></li>
    #   <li>/api/cost-summary</a></li>
    #   <li>/api/cost-daily </a></li>
    #   <li>/.auth/logout - 登出</a></li>
    #   <li>/api/advisor-score - Azure Advisor Score</a></li>
    # </ul>
    # """
    try:
        require_logged_in_user()
        settings = get_metabase_settings()

        return render_template(
            "dashboard.html",
            metabase_url=settings["url"]
        )
    
    except PermissionError as ex:
        return jsonify({
            "ok": False,
            "error": str(ex)
        }), 401
    
    except Exception as ex:
        return jsonify({
            "ok": False,
            "errorType": type(ex).__name__,
            "error": str(ex)
        }), 500


@app.route("/api/me")
def me():
    return jsonify({
        "userName": request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME"),
        "userId": request.headers.get("X-MS-CLIENT-PRINCIPAL-ID"),
        "hasAccessToken": request.headers.get("X-MS-TOKEN-AAD-ACCESS-TOKEN") is not None,
        "subscriptionId": os.environ.get("SUBSCRIPTION_ID")
    })


@app.route("/api/debug")
def debug():
    return jsonify({
        "hasSubscriptionId": os.environ.get("SUBSCRIPTION_ID") is not None,
        "subscriptionId": os.environ.get("SUBSCRIPTION_ID"),
        "hasAccessToken": request.headers.get("X-MS-TOKEN-AAD-ACCESS-TOKEN") is not None,
        "userName": request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME"),
        "usesRequests": False,
        "httpClient": "urllib"
    })


def get_subscription_id():
    subscription_id = os.environ.get("SUBSCRIPTION_ID")

    if not subscription_id:
        raise RuntimeError("找不到 SUBSCRIPTION_ID。請到 App Service → 環境變數新增 SUBSCRIPTION_ID。")

    return subscription_id


def get_access_token():
    token = request.headers.get("X-MS-TOKEN-AAD-ACCESS-TOKEN")

    if not token:
        raise RuntimeError(
            "找不到 X-MS-TOKEN-AAD-ACCESS-TOKEN。"
            "請確認 App Service → 驗證 → Microsoft → 權杖存放區已啟用。"
        )

    return token

def get_sql_connection():
    server = os.environ.get("SQL_SERVER")
    database = os.environ.get("SQL_DATABASE")
    username = os.environ.get("SQL_USERNAME")
    password = os.environ.get("SQL_PASSWORD")
    driver = os.environ.get("SQL_DRIVER","ODBC Driver 18 for SQL Server")

    missing = []

    if not server:
        missing.append("SQL_SERVER")
    if not database:
        missing.append("SQL_DATABASE")
    if not username:
        missing.append("SQL_USERNAME")
    if not password:
        missing.append("SQL_PASSWORD")

    if missing:
        raise RuntimeError("缺少環境變數：" + ", ".join(missing))

    connection_string = (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};"
        f"DATABASE={database};"
        f"UID={username};"
        f"PWD={password};"
        "Encrypt=yes;"
        "TrustServerCertificate=no;"
        "Connection Timeout=30;"
    )

    return pyodbc.connect(connection_string)

def parse_usage_date(value):
    text = str(value)

    return datetime.datetime.strptime(
        text,
        "%Y%m%d"
    ).date()

# def azure_rows_to_records(body, subscription_id):
#     properties = body.get("properties", {})
#     columns = properties.get("columns", [])
#     rows = properties.get("rows", [])

#     column_names = [
#         column.get("name")
#         for column in columns
#     ]

#     records = []

#     for row in rows:
#         item = dict(zip(column_names, row))

#         usage_date = item.get("UsageDate")
#         service_name = item.get("ServiceName")
#         currency = item.get("Currency")

#         cost = (
#             item.get("Cost")
#             or item.get("TotalCost")
#             or item.get("PreTaxCost")
#         )

#         if usage_date is None:
#             raise RuntimeError(
#                 "Azure 回應缺少 UsageDate"
#             )

#         if service_name is None:
#             raise RuntimeError(
#                 "Azure 回應缺少 ServiceName"
#             )

#         if currency is None:
#             raise RuntimeError(
#                 "Azure 回應缺少 Currency"
#             )

#         if cost is None:
#             raise RuntimeError(
#                 "Azure 回應缺少成本欄位"
#             )

#         cost_date = parse_usage_date(usage_date)

#         key_source = "|".join([
#             str(cost_date),
#             subscription_id,
#             str(service_name),
#             str(currency)
#         ])

#         row_key = hashlib.sha256(
#             key_source.encode("utf-8")
#         ).hexdigest()

#         records.append({
#             "cost_date": cost_date,
#             "subscription_id": subscription_id,
#             "service_name": str(service_name),
#             "currency": str(currency),
#             "actual_cost": float(cost),
#             "row_key": row_key
#         })

#     return records

def normalize_cost_date(value):
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    text = str(value).strip()

    # Cost Management 常見格式：20260814
    if len(text) == 8 and text.isdigit():
        return datetime.strptime(
            text,
            "%Y%m%d"
        ).date()

    # ISO 日期或 ISO datetime。
    if len(text) >= 10:
        try:
            return datetime.strptime(
                text[:10],
                "%Y-%m-%d"
            ).date()
        except ValueError:
            pass

    raise ValueError(
        f"無法解析 UsageDate：{value}"
    )


def get_case_insensitive(item, *names):
    normalized = {
        str(key).lower(): value
        for key, value in item.items()
    }

    for name in names:
        key = name.lower()

        if key in normalized:
            return normalized[key]

    return None


def build_cost_row_key(record):
    parts = [
        record.get("cost_date"),
        record.get("subscription_id"),
        record.get("service_name"),
        record.get("resource_group"),
        record.get("resource_type"),
        record.get("resource_id"),
        record.get("resource_location"),
        record.get("currency"),
        record.get("data_granularity")
    ]

    raw = "|".join(
        str(value or "").strip().lower()
        for value in parts
    )

    return hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()

def parse_resource_group(resource_id):
    if not resource_id:
        return None

    parts = resource_id.split("/")
    for index, part in enumerate(parts):
        if part.lower() == "resourcegroups":
            return parts[index + 1] if index + 1 < len(parts) else None
    return None


def parse_resource_type(resource_id):
    if not resource_id:
        return None

    parts = resource_id.split("/")
    for index, part in enumerate(parts):
        if part.lower() == "providers" and index + 2 < len(parts):
            return f"{parts[index + 1]}/{parts[index + 2]}"
    return None

def azure_rows_to_records(
    columns,
    rows,
    subscription_id,
    data_granularity
):
    column_names = [
        column.get("name")
        for column in columns
    ]

    if not column_names:
        raise ValueError(
            "Azure 回應沒有 properties.columns"
        )

    required_columns = {
        "Cost",
        "ServiceName"
    }

    missing_columns = required_columns.difference(
        set(column_names)
    )

    if missing_columns:
        raise ValueError(
            "Azure 回應缺少必要欄位："
            + ", ".join(sorted(missing_columns))
        )

    records = []

    for row_number, row in enumerate(rows, start=1):
        if len(row) != len(column_names):
            raise ValueError(
                f"第 {row_number} 列的欄位數與 columns 不一致"
            )

        item = dict(zip(column_names, row))
        resource_id = get_case_insensitive(
            item,
            "ResourceId",
            "InstanceId"
        )

        if not resource_id:
            continue

        raw_date = get_case_insensitive(
            item,
            "UsageDate",
            "Date"
        )

        # granularity=None 時回應可能沒有 UsageDate。
        cost_date = (
            normalize_cost_date(raw_date)
            if raw_date is not None
            else None
        )

        raw_cost = get_case_insensitive(
            item,
            "Cost",
            "PreTaxCost"
        )

        actual_cost = (
            float(raw_cost)
            if raw_cost is not None
            else 0.0
        )

        record = {
            "cost_date": cost_date,
            "subscription_id": subscription_id,
            "service_name": get_case_insensitive(
                item,
                "ServiceName"
            ),
            "resource_id": resource_id,
            "resource_group": parse_resource_group(resource_id),
            "resource_type": parse_resource_type(resource_id),
            # "resource_group": get_case_insensitive(
            #     item,
            #     "ResourceGroupName",
            #     "ResourceGroup"
            # ),
            # "resource_id": get_case_insensitive(
            #     item,
            #     "ResourceId",
            #     "InstanceId"
            # ),
            # "resource_type": get_case_insensitive(
            #     item,
            #     "ResourceType"
            # ),
            "resource_location": get_case_insensitive(
                item,
                "ResourceLocation"
            ),
            "currency": get_case_insensitive(
                item,
                "Currency",
                "BillingCurrency"
            ),
            "actual_cost": actual_cost,
            "data_granularity": data_granularity
        }

        record["row_key"] = build_cost_row_key(record)
        records.append(record)

    return records

def upsert_cost_records(records):
    sql = """
    MERGE dbo.azure_cost AS target
    USING (
        SELECT
            ? AS cost_date,
            ? AS subscription_id,
            ? AS service_name,
            ? AS currency,
            ? AS actual_cost,
            ? AS row_key
    ) AS source
    ON target.row_key = source.row_key

    WHEN MATCHED THEN
        UPDATE SET
            target.actual_cost =
                source.actual_cost,
            target.updated_at_utc =
                SYSUTCDATETIME()

    WHEN NOT MATCHED THEN
        INSERT (
            cost_date,
            subscription_id,
            service_name,
            currency,
            actual_cost,
            row_key
        )
        VALUES (
            source.cost_date,
            source.subscription_id,
            source.service_name,
            source.currency,
            source.actual_cost,
            source.row_key
        );
    """

    connection = get_sql_connection()

    try:
        cursor = connection.cursor()

        for record in records:
            cursor.execute(
                sql,
                record["cost_date"],
                record["subscription_id"],
                record["service_name"],
                record["currency"],
                record["actual_cost"],
                record["row_key"]
            )

        connection.commit()
        return len(records)

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

def upsert_advisor_records(records):

    sql = """
    MERGE dbo.azure_advisor AS target
    USING (
        SELECT
            ? AS recommendation_id,
            ? AS resource_id,
            ? AS resource_name,
            ? AS category,
            ? AS impact,
            ? AS problem,
            ? AS solution,
            ? AS monthly_savings,
            ? AS currency,
            ? AS last_updated,
            ? AS row_key
    ) AS source

    ON target.row_key = source.row_key

    WHEN MATCHED THEN
        UPDATE SET
            target.resource_id = source.resource_id,
            target.resource_name = source.resource_name,
            target.category = source.category,
            target.impact = source.impact,
            target.problem = source.problem,
            target.solution = source.solution,
            target.monthly_savings = source.monthly_savings,
            target.currency = source.currency,
            target.last_updated = source.last_updated,
            target.updated_at_utc = SYSUTCDATETIME()

    WHEN NOT MATCHED THEN
        INSERT (
            recommendation_id,
            resource_id,
            resource_name,
            category,
            impact,
            problem,
            solution,
            monthly_savings,
            currency,
            last_updated,
            row_key
        )
        VALUES (
            source.recommendation_id,
            source.resource_id,
            source.resource_name,
            source.category,
            source.impact,
            source.problem,
            source.solution,
            source.monthly_savings,
            source.currency,
            source.last_updated,
            source.row_key
        );
    """

    connection = get_sql_connection()

    try:
        cursor = connection.cursor()

        for record in records:

            cursor.execute(
                sql,
                record["recommendation_id"],
                record["resource_id"],
                record["resource_name"],
                record["category"],
                record["impact"],
                record["problem"],
                record["solution"],
                record["monthly_savings"],
                record["currency"],
                record["last_updated"],
                record["row_key"]
            )

        connection.commit()

        return len(records)

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

def insert_advisor_snapshot(records):
    sql = """
    IF NOT EXISTS
    (
        SELECT 1
        FROM dbo.azure_advisor_snapshot
        WHERE snapshot_date = CAST(GETUTCDATE() AS DATE)
        AND recommendation_id = ?
    )
    BEGIN
        INSERT INTO dbo.azure_advisor_snapshot
        (
            snapshot_date,
            recommendation_id,
            resource_id,
            resource_name,
            resource_group,
            category,
            impact,
            monthly_savings,
            currency
        )
        VALUES
        (
            CAST(GETUTCDATE() AS DATE),
            ?, ?, ?, ?, ?, ?, ?, ?
        )
    END
    """

    connection = get_sql_connection()

    try:
        cursor = connection.cursor()

        for record in records:

            resource_id = record.get("resource_id")

            resource_group = None

            if resource_id:
                parts = resource_id.split("/")

            for i, part in enumerate(parts):
                if part.lower() == "resourcegroups":
                    if i + 1 < len(parts):
                        resource_group = parts[i + 1]
                    break

            cursor.execute(
                sql,

                # IF NOT EXISTS
                record["recommendation_id"],

                # INSERT
                record["recommendation_id"],
                record["resource_id"],
                record["resource_name"],
                resource_group,
                record["category"],
                record["impact"],
                record["monthly_savings"],
                record["currency"]
            )

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

def insert_advisor_score_snapshot(scores):

    sql = """
    MERGE dbo.azure_advisor_score_snapshot AS target
    USING
    (
        SELECT
            CAST(GETUTCDATE() AS DATE) AS snapshot_date,
            ? AS category,
            ? AS score,
            ? AS potential_score_increase,
            ? AS impacted_resource_count,
            ? AS consumption_units,
            ? AS advisor_score_date
    ) AS source

    ON
        target.snapshot_date = source.snapshot_date
        AND target.category = source.category

    WHEN MATCHED THEN
        UPDATE SET
            score = source.score,
            potential_score_increase = source.potential_score_increase,
            impacted_resource_count = source.impacted_resource_count,
            consumption_units = source.consumption_units,
            advisor_score_date = source.advisor_score_date

    WHEN NOT MATCHED THEN

        INSERT
        (
            snapshot_date,
            category,
            score,
            potential_score_increase,
            impacted_resource_count,
            consumption_units,
            advisor_score_date
        )
        VALUES
        (
            source.snapshot_date,
            source.category,
            source.score,
            source.potential_score_increase,
            source.impacted_resource_count,
            source.consumption_units,
            source.advisor_score_date
        );
    """

    connection = get_sql_connection()

    try:

        cursor = connection.cursor()

        for item in scores:

            cursor.execute(
                sql,

                item.get("category"),
                item.get("score"),
                item.get("potentialScoreIncrease"),
                item.get("impactedResourceCount"),
                item.get("consumptionUnits"),
                item.get("lastUpdated")
            )

        connection.commit()

        return len(scores)

    except Exception:

        connection.rollback()
        raise

    finally:

        connection.close()

def call_arm_api(method, url, body=None):
    token = get_access_token()

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json"
    }

    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")

    req = urllib.request.Request(
        url=url,
        data=data,
        headers=headers,
        method=method
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            response_text = response.read().decode("utf-8")
            return {
                "ok": True,
                "status": response.status,
                "body": json.loads(response_text) if response_text else None
            }

    except urllib.error.HTTPError as ex:
        error_text = ex.read().decode("utf-8")
        try:
            error_body = json.loads(error_text)
        except Exception:
            error_body = error_text

        return {
            "ok": False,
            "status": ex.code,
            "body": error_body
        }

# def call_arm_api(method, url, body=None):
#     token = get_arm_access_token()

#     headers = {
#         "Authorization": f"Bearer {token}",
#         "Accept": "application/json",
#         "Content-Type": "application/json"
#     }

#     response = requests.request(
#         method=method,
#         url=url,
#         headers=headers,
#         json=body if body is not None else None,
#         timeout=120
#     )

#     try:
#         response_body = response.json()
#     except ValueError:
#         response_body = response.text

#     return {
#         "ok": response.ok,
#         "status": response.status_code,
#         "body": response_body
#     }

def get_metabase_settings():
    metabase_url = os.environ.get(
        "METABASE_URL"
    )

    cost_dashboard_id = os.environ.get(
        "METABASE_DASHBOARD_ID"
    )

    advisor_dashboard_id = os.environ.get(
        "METABASE_ADVISOR_DASHBOARD_ID"
    )

    secret = os.environ.get(
        "METABASE_EMBEDDING_SECRET"
    )

    missing = []

    if not metabase_url:
        missing.append("METABASE_URL")

    if not cost_dashboard_id:
        missing.append(
            "METABASE_DASHBOARD_ID"
        )

    if not advisor_dashboard_id:
        missing.append(
            "METABASE_ADVISOR_DASHBOARD_ID"
        )

    if not secret:
        missing.append(
            "METABASE_EMBEDDING_SECRET"
        )

    if missing:
        raise RuntimeError(
            "缺少環境變數：" +
            ", ".join(missing)
        )

    try:
        cost_dashboard_id = int(
            cost_dashboard_id
        )

        advisor_dashboard_id = int(
            advisor_dashboard_id
        )
    except ValueError:
        raise RuntimeError(
            "Metabase Dashboard ID 必須是數字"
        )

    return {
        "url": metabase_url.rstrip("/"),
        "cost_dashboard_id":
            cost_dashboard_id,
        "advisor_dashboard_id":
            advisor_dashboard_id,
        "secret": secret
    }

def require_logged_in_user():
    user_id = request.headers.get(
        "X-MS-CLIENT-PRINCIPAL-ID"
    )

    if not user_id:
        raise PermissionError(
            "使用者尚未登入入口網站"
        )

    return user_id

def create_metabase_token(dashboard_id):
    settings = get_metabase_settings()
    now = int(time.time())
    payload = {
        "resource": {"dashboard": dashboard_id},
        "params": {},
        "iat": now,
        "exp": now + 600
    }
    token = jwt.encode(payload, settings["secret"], algorithm="HS256")
    return {
        "token": token,
        "metabaseUrl": settings["url"],
        "dashboardId": dashboard_id,
        "expiresInSeconds": 600
    }

@app.route("/api/resource-summary")
def resource_summary():
    try:
        subscription_id = get_subscription_id()

        url = f"{ARM_BASE_URL}/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01"

        body = {
            "subscriptions": [subscription_id],
            "query": """
Resources
| summarize ResourceCount=count() by type
| order by ResourceCount desc
""",
            "options": {
                "$top": 1000,
                "resultFormat": "objectArray"
            }
        }

        result = call_arm_api("POST", url, body)

        if not result["ok"]:
            return jsonify({
                "ok": False,
                "source": "Azure Resource Graph",
                "httpStatus": result["status"],
                "response": result["body"]
            }), result["status"]

        return jsonify({
            "ok": True,
            "source": "Azure Resource Graph",
            "data": result["body"]
        })

    except Exception as ex:
        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            "traceback": traceback.format_exc()
        }), 500
@app.route("/api/cost-summary")
def cost_summary():
    try:
        subscription_id = get_subscription_id()

        url = (
            f"{ARM_BASE_URL}/subscriptions/{subscription_id}"
            "/providers/Microsoft.CostManagement/query"
            "?api-version=2025-03-01"
        )

        body = {
            "type": "ActualCost",
            "timeframe": "MonthToDate",
            "dataset": {
                "granularity": "None",
                "aggregation": {
                    "totalCost": {
                        "name": "Cost",
                        "function": "Sum"
                    }
                },
                "grouping": [
                    {
                        "type": "Dimension",
                        "name": "ServiceName"
                    }
                ]
            }
        }

        result = call_arm_api("POST", url, body)

        if not result["ok"]:
            return jsonify({
                "ok": False,
                "source": "Cost Management",
                "httpStatus": result["status"],
                "response": result["body"]
            }), result["status"]

        return jsonify({
            "ok": True,
            "source": "Cost Management",
            "subscriptionId": subscription_id,
            "data": result["body"]
        })

    except Exception as ex:
        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            "traceback": traceback.format_exc()
        }), 500
    
@app.route("/api/cost-daily")
def cost_daily():
    try:
        subscription_id = get_subscription_id()

        url = (
            f"{ARM_BASE_URL}/subscriptions/{subscription_id}"
            "/providers/Microsoft.CostManagement/query"
            "?api-version=2025-03-01"
        )

        body = {
            "type": "ActualCost",
            "timeframe": "MonthToDate",
            "dataset": {
                "granularity": "Daily",
                "aggregation": {
                    "totalCost": {
                        "name": "Cost",
                        "function": "Sum"
                    }
                },
                "grouping": [
                    {
                        "type": "Dimension",
                        "name": "ServiceName"
                    }
                ]
            }
        }

        result = call_arm_api("POST", url, body)

        if not result["ok"]:
            return jsonify({
                "ok": False,
                "source": "Cost Management",
                "httpStatus": result["status"],
                "response": result["body"]
            }), result["status"]

        return jsonify({
            "ok": True,
            "source": "Cost Management Daily",
            "subscriptionId": subscription_id,
            "data": result["body"]
        })

    except Exception as ex:
        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            "traceback": traceback.format_exc()
        }), 500


# def cost_sync():
#     try:
#         subscription_id = get_subscription_id()

#         url = (
#             f"{ARM_BASE_URL}/subscriptions/"
#             f"{subscription_id}"
#             "/providers/Microsoft.CostManagement/query"
#             "?api-version=2025-03-01"
#         )

#         body = {
#             "type": "ActualCost",
#             "timeframe": "MonthToDate",
#             "dataset": {
#                 "granularity": "Daily",
#                 "aggregation": {
#                     "totalCost": {
#                         "name": "Cost",
#                         "function": "Sum"
#                     }
#                 },
#                 "grouping": [
#                     {
#                         "type": "Dimension",
#                         "name": "ServiceName"
#                     }
#                 ]
#             }
#         }

#         result = call_arm_api(
#             "POST",
#             url,
#             body
#         )

#         if not result["ok"]:
#             return jsonify({
#                 "ok": False,
#                 "source": "Cost Management",
#                 "httpStatus": result["status"],
#                 "response": result["body"]
#             }), result["status"]

#         records = azure_rows_to_records(
#             result["body"],
#             subscription_id
#         )

#         written_count = upsert_cost_records(
#             records
#         )

#         return jsonify({
#             "ok": True,
#             "source": "Cost Management",
#             "subscriptionId": subscription_id,
#             "receivedRows": len(records),
#             "writtenRows": written_count
#         })

#     except Exception as ex:
#         return jsonify({
#             "ok": False,
#             "source": "Flask application",
#             "errorType": type(ex).__name__,
#             "error": str(ex),
#             "traceback": traceback.format_exc()
#         }), 500
@app.route("/api/cost/sync", methods=["POST"])
def cost_sync():
    try:
        subscription_id = get_subscription_id()
        payload = request.get_json(silent=True) or {}
        month = payload.get("month") or datetime.now(timezone.utc).strftime("%Y-%m")

        year, month_no = map(int, month.split("-"))
        last_day = monthrange(year, month_no)[1]

        # date_from = parse_iso_date(
        #     payload.get("from"),
        #     "from"
        # )
        # date_to = parse_iso_date(
        #     payload.get("to"),
        #     "to"
        # )
        date_from = date(year, month_no, 1)
        date_to = date(year, month_no, last_day)

        if date_from > date_to:
            return jsonify({
                "ok": False,
                "source": "Flask application",
                "error": "from 不可晚於 to"
            }), 400

        granularity = "Daily"

        # 小專案先限制單次查詢範圍，避免誤操作。
        date_range_days = (
            date_to - date_from
        ).days + 1

        if date_range_days > 366:
            return jsonify({
                "ok": False,
                "source": "Flask application",
                "error": "單次同步日期範圍不可超過 366 天"
            }), 400

        url = (
            f"{ARM_BASE_URL}/subscriptions/"
            f"{subscription_id}"
            "/providers/Microsoft.CostManagement/query"
            "?api-version=2025-03-01"
        )

        body = build_cost_query_body(
            date_from=date_from,
            date_to=date_to,
            granularity=granularity
        )

        query_result = fetch_all_cost_pages(
            url,
            body
        )

        column_names = [
            column.get("name")
            for column in query_result["columns"]
        ]

        app.logger.info(
            "Cost Management sync: "
            "subscription=%s, from=%s, to=%s, "
            "granularity=%s, pages=%s, rows=%s, "
            "columns=%s",
            subscription_id,
            date_from.isoformat(),
            date_to.isoformat(),
            granularity,
            query_result["pageCount"],
            len(query_result["rows"]),
            column_names
        )

        records = azure_rows_to_records(
            columns=query_result["columns"],
            rows=query_result["rows"],
            subscription_id=subscription_id,
            data_granularity=granularity
        )

        records = [
            record for record in records
            if record.get("resource_id")
        ]

        validate_cost_records(
            records=records,
            date_from=date_from,
            date_to=date_to,
            granularity=granularity
        )

        database_result = replace_cost_records(
            subscription_id=subscription_id,
            date_from=date_from,
            date_to=date_to,
            records=records
        )

        resource_id_count = sum(
            1
            for record in records
            if record.get("resource_id")
        )

        return jsonify({
            "ok": True,
            "source": "Cost Management",
            "subscriptionId": subscription_id,
            "from": date_from.isoformat(),
            "to": date_to.isoformat(),
            "granularity": granularity,
            "pageCount": query_result["pageCount"],
            "receivedRows": len(records),
            "writtenRows": database_result["writtenRows"],
            "deletedRows": database_result["deletedRows"],
            "resourceIdRows": resource_id_count,
            "resourceIdCoveragePercent": round(
                resource_id_count * 100.0 / len(records),
                2
            ),
            "columns": column_names
        })

    except ValueError as ex:
        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex)
        }), 400

    except RuntimeError as ex:
        return jsonify({
            "ok": False,
            "source": "Cost Management",
            "errorType": type(ex).__name__,
            "error": str(ex)
        }), 502

    except Exception as ex:
        app.logger.exception(
            "Cost sync failed"
        )

        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            # 正式環境建議不要將完整 traceback
            # 回傳給瀏覽器。
            "traceback": (
                traceback.format_exc()
                if app.debug
                else None
            )
        }), 500

@app.route(
    "/api/metabase-token",
    methods=["GET"]
)
def metabase_token():
    try:
        require_logged_in_user()

        settings = get_metabase_settings()

        token_data = create_metabase_token(
            settings["cost_dashboard_id"]
        )

        return jsonify({
            "ok": True,
            **token_data
        })

    except PermissionError as ex:
        return jsonify({
            "ok": False,
            "error": str(ex)
        }), 401

    except Exception as ex:
        return jsonify({
            "ok": False,
            "errorType": type(ex).__name__,
            "error": str(ex)
        }), 500

@app.route(
    "/api/metabase-token-advisor",
    methods=["GET"]
)
def metabase_token_advisor():
    try:
        require_logged_in_user()

        settings = get_metabase_settings()

        token_data = create_metabase_token(
            settings["advisor_dashboard_id"]
        )

        return jsonify({
            "ok": True,
            **token_data
        })

    except PermissionError as ex:
        return jsonify({
            "ok": False,
            "error": str(ex)
        }), 401

    except Exception as ex:
        return jsonify({
            "ok": False,
            "errorType": type(ex).__name__,
            "error": str(ex)
        }), 500
        
@app.route("/api/advisor/sync", methods=["POST"])
def advisor_sync():
    try:
        subscription_id = get_subscription_id()

        url = (
            f"{ARM_BASE_URL}/subscriptions/{subscription_id}"
            "/providers/Microsoft.Advisor/recommendations"
            "?api-version=2025-01-01"
        )

        all_recommendations = []

        while url:

            result = call_arm_api(
                "GET",
                url
            )

            if not result["ok"]:
                return jsonify({
                    "ok": False,
                    "source": "Azure Advisor",
                    "httpStatus": result["status"],
                    "response": result["body"]
                }), result["status"]

            body = result["body"]

            all_recommendations.extend(
                body.get("value", [])
            )

            url = body.get("nextLink")

        records = []

        for recommendation in all_recommendations:

            properties = (
                recommendation.get("properties") or {}
            )

            short_description = (
                properties.get("shortDescription") or {}
            )

            resource_metadata = (
                properties.get("resourceMetadata") or {}
            )

            extended_properties = (
                properties.get("extendedProperties") or {}
            )

            resource_id = (
                resource_metadata.get("resourceId")
            )

            monthly_savings = None

            for field in [
                "monthlySavingsAmount",
                "savingsAmount",
                "estimatedSavingsAmount",
                "annualSavingsAmount"
            ]:

                value = extended_properties.get(field)

                if value is None:
                    continue

                try:
                    monthly_savings = float(value)

                    if field == "annualSavingsAmount":
                        monthly_savings = (
                            monthly_savings / 12
                        )

                    break

                except Exception:
                    pass

            recommendation_id = (
                recommendation.get("name")
            )

            row_key = hashlib.sha256(
                str(recommendation_id)
                .encode("utf-8")
            ).hexdigest()

            records.append({
                "recommendation_id": recommendation_id,
                "resource_id": resource_id,
                "resource_name": (
                    properties.get("impactedValue")
                ),
                "category": (
                    properties.get("category")
                ),
                "impact": (
                    properties.get("impact")
                ),
                "problem": (
                    short_description.get("problem")
                ),
                "solution": (
                    short_description.get("solution")
                ),
                "monthly_savings": monthly_savings,
                "currency": (
                    extended_properties.get(
                        "savingsCurrency"
                    )
                ),
                "last_updated": (
                    properties.get("lastUpdated")
                ),
                "row_key": row_key
            })

        written_count = upsert_advisor_records(records)

        insert_advisor_snapshot(records)
        advisor_scores = get_advisor_score()
        insert_advisor_score_snapshot(advisor_scores)
        
        return jsonify({
            "ok": True,
            "source": "Azure Advisor",
            "subscriptionId": subscription_id,
            "receivedRows": len(records),
            "writtenRows": written_count
        })

    except Exception as ex:
        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            "traceback": traceback.format_exc()
        }), 500
    
@app.route("/api/advisor-score")
def advisor_score():

    try:
        scores = get_advisor_score()

        return jsonify({
            "ok": True,
            "data": scores
        })

    except Exception as ex:

        return jsonify({
            "ok": False,
            "source": "Flask application",
            "errorType": type(ex).__name__,
            "error": str(ex),
            "traceback": traceback.format_exc()
        }), 500
def get_advisor_score():

    subscription_id = get_subscription_id()

    url = (
        f"{ARM_BASE_URL}"
        f"/subscriptions/{subscription_id}"
        f"/providers/Microsoft.Advisor/advisorScore"
        f"?api-version=2025-01-01"
    )

    result = call_arm_api(
        "GET",
        url
    )

    if not result["ok"]:

        raise RuntimeError(
            f"Advisor Score API Error: {result['status']}"
        )

    scores = []

    for item in result["body"].get("value", []):

        score_info = (
            item.get("properties", {})
                .get("lastRefreshedScore", {})
        )

        scores.append({
            "category": item.get("name"),
            "score": score_info.get("score"),
            "potentialScoreIncrease": score_info.get(
                "potentialScoreIncrease"
            ),
            "impactedResourceCount": score_info.get(
                "impactedResourceCount"
            ),
            "consumptionUnits": score_info.get(
                "consumptionUnits"
            ),
            "lastUpdated": score_info.get(
                "date"
            )
        })

    return scores

ALLOWED_GRANULARITIES = {
    "Daily",
    "Monthly",
    "None"
}


def parse_iso_date(value, field_name):
    if not value:
        raise ValueError(f"{field_name} 為必要欄位")

    try:
        return datetime.strptime(
            value,
            "%Y-%m-%d"
        ).date()
    except ValueError:
        raise ValueError(
            f"{field_name} 格式必須為 YYYY-MM-DD"
        )


def normalize_granularity(value):
    value = value or "Daily"

    if value not in ALLOWED_GRANULARITIES:
        raise ValueError(
            "granularity 僅支援 Daily、Monthly、None"
        )

    return value

def build_cost_query_body(
    date_from,
    date_to,
    granularity="Daily"
):
    # dataset = {
    #     "aggregation": {
    #         "totalCost": {
    #             "name": "Cost",
    #             "function": "Sum"
    #         }
    #     },
    #     "grouping": [
    #         {
    #             "type": "Dimension",
    #             "name": "ServiceName"
    #         },
    #         {
    #             "type": "Dimension",
    #             "name": "ResourceGroupName"
    #         },
    #         {
    #             "type": "Dimension",
    #             "name": "ResourceType"
    #         },
    #         {
    #             "type": "Dimension",
    #             "name": "ResourceId"
    #         },
    #         {
    #             "type": "Dimension",
    #             "name": "ResourceLocation"
    #         }
    #     ]
    # }

    # if granularity != "None":
    #     dataset["granularity"] = granularity

    return {
        # "type": "ActualCost",
        # "timeframe": "Custom",
        # "timePeriod": {
        #     "from": (
        #         f"{date_from.isoformat()}T00:00:00Z"
        #     ),
        #     "to": (
        #         f"{date_to.isoformat()}T23:59:59Z"
        #     )
        # },
        # "dataset": dataset
        "type": "ActualCost",
        "timeframe": "Custom",
        "timePeriod": {
            "from": f"{date_from.isoformat()}T00:00:00Z",
            "to": f"{date_to.isoformat()}T23:59:59Z"
        },
        "dataset": {
            "granularity": "Daily",
            "aggregation": {
                "totalCost": {
                    "name": "Cost",
                    "function": "Sum"
                }
            },
            "grouping": [
                {
                    "type": "Dimension",
                    "name": "ServiceName"
                },
                {
                    "type": "Dimension",
                    "name": "ResourceId"
                }
            ]
        }
    }

def fetch_all_cost_pages(url, body):
    all_rows = []
    columns = None
    page_count = 0
    current_url = url

    while current_url:
        # Cost Management query endpoint 是 POST。
        # nextLink 也帶回 query endpoint 與 skip token，
        # 繼續使用相同 request body。
        result = call_arm_api(
            "POST",
            current_url,
            body
        )

        if not result["ok"]:
            raise RuntimeError(
                "Cost Management API 呼叫失敗："
                f"HTTP {result['status']}，"
                f"{result['body']}"
            )

        response_body = result.get("body") or {}
        properties = response_body.get("properties") or {}

        page_columns = properties.get("columns") or []
        page_rows = properties.get("rows") or []

        if columns is None:
            columns = page_columns
        else:
            first_names = [
                column.get("name")
                for column in columns
            ]
            page_names = [
                column.get("name")
                for column in page_columns
            ]

            if page_names and page_names != first_names:
                raise RuntimeError(
                    "Cost Management 分頁欄位不一致"
                )

        all_rows.extend(page_rows)
        page_count += 1

        current_url = properties.get("nextLink")

        # 防止異常 nextLink 造成無限迴圈。
        if page_count > 1000:
            raise RuntimeError(
                "Cost Management 分頁超過安全上限"
            )

    return {
        "columns": columns or [],
        "rows": all_rows,
        "pageCount": page_count
    }

def validate_cost_records(
    records,
    date_from,
    date_to,
    granularity
):
    if not records:
        raise ValueError(
            "Azure 沒有回傳任何成本資料，"
            "為避免誤刪舊資料，本次不執行資料庫更新"
        )

    for index, record in enumerate(records, start=1):
        if not record.get("service_name"):
            raise ValueError(
                f"第 {index} 筆資料缺少 service_name"
            )

        if record.get("actual_cost") is None:
            raise ValueError(
                f"第 {index} 筆資料缺少 actual_cost"
            )

        if granularity in ("Daily", "Monthly"):
            cost_date = record.get("cost_date")

            if cost_date is None:
                raise ValueError(
                    f"第 {index} 筆資料缺少 cost_date"
                )

            if not date_from <= cost_date <= date_to:
                raise ValueError(
                    f"第 {index} 筆日期超出同步範圍："
                    f"{cost_date}"
                )


UPSERT_COST_SQL = """
MERGE dbo.azure_cost WITH (HOLDLOCK) AS target
USING (
    SELECT
        CAST(? AS date) AS cost_date,
        CAST(? AS varchar(64)) AS subscription_id,
        CAST(? AS nvarchar(255)) AS service_name,
        CAST(? AS nvarchar(255)) AS resource_group,
        CAST(? AS nvarchar(2048)) AS resource_id,
        CAST(? AS nvarchar(512)) AS resource_type,
        CAST(? AS nvarchar(255)) AS resource_location,
        CAST(? AS varchar(20)) AS currency,
        CAST(? AS decimal(19, 6)) AS actual_cost,
        CAST(? AS varchar(20)) AS data_granularity,
        CAST(? AS varchar(64)) AS row_key
) AS source
ON target.row_key = source.row_key

WHEN MATCHED THEN
    UPDATE SET
        target.cost_date = source.cost_date,
        target.subscription_id = source.subscription_id,
        target.service_name = source.service_name,
        target.resource_group = source.resource_group,
        target.resource_id = source.resource_id,
        target.resource_type = source.resource_type,
        target.resource_location = source.resource_location,
        target.currency = source.currency,
        target.actual_cost = source.actual_cost,
        target.data_granularity = source.data_granularity,
        target.updated_at_utc = SYSUTCDATETIME()

WHEN NOT MATCHED THEN
    INSERT (
        cost_date,
        subscription_id,
        service_name,
        resource_group,
        resource_id,
        resource_type,
        resource_location,
        currency,
        actual_cost,
        data_granularity,
        updated_at_utc,
        row_key
    )
    VALUES (
        source.cost_date,
        source.subscription_id,
        source.service_name,
        source.resource_group,
        source.resource_id,
        source.resource_type,
        source.resource_location,
        source.currency,
        source.actual_cost,
        source.data_granularity,
        SYSUTCDATETIME(),
        source.row_key
    );
"""


def replace_cost_records(
    subscription_id,
    date_from,
    date_to,
    records
):
    connection = get_sql_connection()
    cursor = connection.cursor()

    try:
        connection.autocommit = False
        cursor.fast_executemany = True

        cursor.execute(
            """
            DELETE FROM dbo.azure_cost
            WHERE subscription_id = ?
              AND cost_date >= ?
              AND cost_date <= ?
            """,
            subscription_id,
            date_from,
            date_to
        )

        deleted_count = cursor.rowcount

        parameters = [
            (
                record["cost_date"],
                record["subscription_id"],
                record["service_name"],
                record["resource_group"],
                record["resource_id"],
                record["resource_type"],
                record["resource_location"],
                record["currency"],
                record["actual_cost"],
                record["data_granularity"],
                record["row_key"]
            )
            for record in records
        ]

        cursor.executemany(
            UPSERT_COST_SQL,
            parameters
        )

        connection.commit()

        return {
            "deletedRows": max(deleted_count, 0),
            "writtenRows": len(records)
        }

    except Exception:
        connection.rollback()
        raise

    finally:
        cursor.close()
        connection.close()
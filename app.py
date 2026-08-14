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
import datetime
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

def azure_rows_to_records(body, subscription_id):
    properties = body.get("properties", {})
    columns = properties.get("columns", [])
    rows = properties.get("rows", [])

    column_names = [
        column.get("name")
        for column in columns
    ]

    records = []

    for row in rows:
        item = dict(zip(column_names, row))

        usage_date = item.get("UsageDate")
        service_name = item.get("ServiceName")
        currency = item.get("Currency")

        cost = (
            item.get("Cost")
            or item.get("TotalCost")
            or item.get("PreTaxCost")
        )

        if usage_date is None:
            raise RuntimeError(
                "Azure 回應缺少 UsageDate"
            )

        if service_name is None:
            raise RuntimeError(
                "Azure 回應缺少 ServiceName"
            )

        if currency is None:
            raise RuntimeError(
                "Azure 回應缺少 Currency"
            )

        if cost is None:
            raise RuntimeError(
                "Azure 回應缺少成本欄位"
            )

        cost_date = parse_usage_date(usage_date)

        key_source = "|".join([
            str(cost_date),
            subscription_id,
            str(service_name),
            str(currency)
        ])

        row_key = hashlib.sha256(
            key_source.encode("utf-8")
        ).hexdigest()

        records.append({
            "cost_date": cost_date,
            "subscription_id": subscription_id,
            "service_name": str(service_name),
            "currency": str(currency),
            "actual_cost": float(cost),
            "row_key": row_key
        })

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

@app.route("/api/cost/sync", methods=["POST"])
def cost_sync():
    try:
        subscription_id = get_subscription_id()

        url = (
            f"{ARM_BASE_URL}/subscriptions/"
            f"{subscription_id}"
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

        result = call_arm_api(
            "POST",
            url,
            body
        )

        if not result["ok"]:
            return jsonify({
                "ok": False,
                "source": "Cost Management",
                "httpStatus": result["status"],
                "response": result["body"]
            }), result["status"]

        records = azure_rows_to_records(
            result["body"],
            subscription_id
        )

        written_count = upsert_cost_records(
            records
        )

        return jsonify({
            "ok": True,
            "source": "Cost Management",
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
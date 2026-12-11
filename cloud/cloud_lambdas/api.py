"""
API de operación (todas las rutas exigen X-Api-Key):

GET  /v1/health                         Estado de las laptops (latidos) y de la réplica.
POST /v1/heartbeat                      Latido de una laptop. `status: stopping` = apagado normal.
GET  /v1/attendance/{room_id}           Asistencia calculada en la nube para un aula.
PUT  /v1/backups/{name}                 Sube un respaldo (radio-map | attendance-log) a S3.
GET  /v1/backups/{name}[?version=ID]    Descarga la última versión, o una anterior.
GET  /v1/backups/{name}/versions        Historial de versiones (S3 versionado).

El radio-mapa respaldado es además el que usa el procesador: calibrar en la laptop actualiza la
réplica en la nube sin redesplegar nada.
"""
import json
import os
import time

import boto3
from boto3.dynamodb.conditions import Key

from .common import authorized, from_dynamo, is_identifier, json_body, raw_body, response

BACKUP_NAMES = {"radio-map", "attendance-log"}
MAX_BACKUP_BYTES = 5 * 1024 * 1024
_clients = {}


def _s3():
    if "s3" not in _clients:
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def _table(env_name):
    if "dynamo" not in _clients:
        _clients["dynamo"] = boto3.resource("dynamodb")
    return _clients["dynamo"].Table(os.environ[env_name])


def _backup_key(name):
    return f"backups/{name}.json"


def station_health(now=None):
    """Laptops con su antigüedad de latido. Las apagadas con normalidad no cuentan como caídas."""
    now = now or time.time()
    timeout = float(os.environ.get("HEARTBEAT_TIMEOUT_SECONDS", "90"))
    stations = []
    scan_kwargs = {}
    table = _table("STATIONS_TABLE")
    while True:
        page = table.scan(**scan_kwargs)
        for item in page.get("Items", []):
            item = from_dynamo(item)
            age = now - float(item.get("last_heartbeat", 0))
            active = bool(item.get("active", False))
            item["seconds_since_heartbeat"] = round(age, 1)
            item["state"] = "stopped" if not active else ("down" if age > timeout else "up")
            stations.append(item)
        if "LastEvaluatedKey" not in page:
            break
        scan_kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    return sorted(stations, key=lambda s: s["station_id"]), timeout


def _health():
    stations, timeout = station_health()
    down = [s["station_id"] for s in stations if s["state"] == "down"]
    return response(200, {
        "status": "degraded" if down else "ok",
        "stations_down": down,
        "heartbeat_timeout_seconds": timeout,
        "stations": stations,
        "time": time.time(),
    })


def _heartbeat(event):
    try:
        body = json_body(event) or {}
    except ValueError:
        return response(400, {"error": "JSON inválido"})
    station_id = body.get("station_id")
    if not is_identifier(station_id):
        return response(400, {"error": "station_id inválido"})
    status = body.get("status", "up")
    if status not in ("up", "stopping"):
        return response(400, {"error": "status debe ser 'up' o 'stopping'"})
    item = {
        "station_id": station_id,
        "last_heartbeat": int(time.time()),
        "active": status == "up",
        "status": status,
        "details": json.dumps({k: v for k, v in body.items() if k not in ("station_id", "status")})[:4000],
    }
    _table("STATIONS_TABLE").put_item(Item=item)
    return response(200, {"ok": True, "station_id": station_id, "active": item["active"]})


def _attendance(room_id):
    if not is_identifier(room_id):
        return response(400, {"error": "room_id inválido"})
    items, kwargs = [], {"KeyConditionExpression": Key("room_id").eq(room_id)}
    table = _table("ATTENDANCE_TABLE")
    while True:
        page = table.query(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    records = []
    for item in items:
        item = from_dynamo(item)
        item.pop("record", None)
        records.append(item)
    counts = {}
    for record in records:
        counts[record["status"]] = counts.get(record["status"], 0) + 1
    return response(200, {"room_id": room_id, "count": len(records), "by_status": counts, "records": records})


def _put_backup(name, event):
    data = raw_body(event)
    if len(data) > MAX_BACKUP_BYTES:
        return response(413, {"error": "respaldo demasiado grande"})
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return response(400, {"error": "el respaldo debe ser JSON"})
    if name == "radio-map":
        # Un radio-mapa inválido rompería el procesador: se valida antes de publicarlo.
        if not isinstance(parsed, list) or not all(
            isinstance(e, dict) and "id" in e and "floor_number" in e and isinstance(e.get("rssi_means"), dict)
            for e in parsed
        ):
            return response(400, {"error": "radio-mapa inválido: lista de puntos con id, floor_number y rssi_means"})
    result = _s3().put_object(
        Bucket=os.environ["DATA_BUCKET"],
        Key=_backup_key(name),
        Body=data,
        ContentType="application/json",
    )
    return response(200, {"ok": True, "name": name, "version_id": result.get("VersionId"), "bytes": len(data)})


def _get_backup(name, version=None):
    kwargs = {"Bucket": os.environ["DATA_BUCKET"], "Key": _backup_key(name)}
    if version:
        kwargs["VersionId"] = version
    try:
        obj = _s3().get_object(**kwargs)
    except _s3().exceptions.NoSuchKey:
        return response(404, {"error": f"no hay respaldo de {name}"})
    except Exception as error:  # versión inexistente u otro error de S3
        return response(404, {"error": str(error)})
    return {
        "statusCode": 200,
        "headers": {"content-type": "application/json", "x-version-id": obj.get("VersionId") or "",
                    "x-last-modified": obj["LastModified"].isoformat()},
        "body": obj["Body"].read().decode("utf-8"),
    }


def _list_versions(name):
    key = _backup_key(name)
    result = _s3().list_object_versions(Bucket=os.environ["DATA_BUCKET"], Prefix=key)
    versions = [
        {"version_id": v["VersionId"], "last_modified": v["LastModified"].isoformat(),
         "bytes": v["Size"], "is_latest": v["IsLatest"]}
        for v in result.get("Versions", []) if v["Key"] == key
    ]
    versions.sort(key=lambda v: v["last_modified"], reverse=True)
    return response(200, {"name": name, "versions": versions})


def handler(event, context):
    if not authorized(event):
        return response(401, {"error": "X-Api-Key inválida"})
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    parts = [p for p in event.get("rawPath", "").split("/") if p]
    query = event.get("queryStringParameters") or {}

    if parts[:1] != ["v1"]:
        return response(404, {"error": "ruta desconocida"})
    parts = parts[1:]

    if parts == ["health"] and method == "GET":
        return _health()
    if parts == ["heartbeat"] and method == "POST":
        return _heartbeat(event)
    if len(parts) == 2 and parts[0] == "attendance" and method == "GET":
        return _attendance(parts[1])
    if len(parts) >= 2 and parts[0] == "backups":
        name = parts[1]
        if name not in BACKUP_NAMES:
            return response(404, {"error": f"respaldos disponibles: {sorted(BACKUP_NAMES)}"})
        if len(parts) == 2 and method == "PUT":
            return _put_backup(name, event)
        if len(parts) == 2 and method == "GET":
            return _get_backup(name, query.get("version"))
        if len(parts) == 3 and parts[2] == "versions" and method == "GET":
            return _list_versions(name)
    return response(404, {"error": "ruta desconocida"})

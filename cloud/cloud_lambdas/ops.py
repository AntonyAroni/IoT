"""
Tareas programadas (EventBridge):

- `{"task": "monitor"}` cada minuto: publica `StationsDown` (laptops activas sin latido en más de
  HEARTBEAT_TIMEOUT_SECONDS). La alarma `StationDown` dispara el protocolo de emergencia por SNS.
  Si esta función dejara de ejecutarse, la alarma trata la falta de datos como fallo: un vigilante
  caído también avisa.
- `{"task": "snapshot"}` a diario: vuelca la tabla de asistencia a S3 (`snapshots/attendance/`),
  una copia legible e independiente de DynamoDB, además del PITR de 35 días.
"""
import json
import os
import time
from datetime import datetime, timezone

import boto3

from .api import station_health
from .common import emit_metrics, from_dynamo

_clients = {}


def _s3():
    if "s3" not in _clients:
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def _table(env_name):
    if "dynamo" not in _clients:
        _clients["dynamo"] = boto3.resource("dynamodb")
    return _clients["dynamo"].Table(os.environ[env_name])


def monitor():
    stations, timeout = station_health()
    active = [s for s in stations if s["state"] != "stopped"]
    down = [s for s in active if s["state"] == "down"]
    max_age = max((s["seconds_since_heartbeat"] for s in active), default=0.0)
    emit_metrics(
        {"StationsDown": len(down), "StationsActive": len(active), "MaxHeartbeatAgeSeconds": max_age},
        {"StationsDown": "Count", "StationsActive": "Count", "MaxHeartbeatAgeSeconds": "Seconds"},
    )
    if down:
        print(json.dumps({"level": "WARN", "msg": "laptops sin latido",
                          "stations": [s["station_id"] for s in down], "timeout": timeout}))
    return {"stations_down": [s["station_id"] for s in down], "stations_active": len(active)}


def snapshot():
    table = _table("ATTENDANCE_TABLE")
    items, kwargs = [], {}
    while True:
        page = table.scan(**kwargs)
        items.extend(from_dynamo(i) for i in page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    for item in items:
        if isinstance(item.get("record"), str):
            item["record"] = json.loads(item["record"])
    stamp = datetime.now(timezone.utc)
    key = f"snapshots/attendance/{stamp:%Y/%m/%d/%H%M%S}.json"
    _s3().put_object(
        Bucket=os.environ["DATA_BUCKET"],
        Key=key,
        Body=json.dumps({"taken_at": stamp.isoformat(), "count": len(items), "records": items},
                        ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )
    print(json.dumps({"level": "INFO", "msg": "snapshot de asistencia", "key": key, "records": len(items)}))
    return {"key": key, "records": len(items), "time": time.time()}


def handler(event, context):
    task = (event or {}).get("task")
    if task == "monitor":
        return monitor()
    if task == "snapshot":
        return snapshot()
    raise ValueError(f"tarea desconocida: {task!r}")

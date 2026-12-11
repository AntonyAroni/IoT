"""
POST /v1/scans — recepción de escaneos.

Valida y encola en SQS FIFO; no procesa. Así la API responde en milisegundos aunque llegue un
pico, y el trabajo pesado lo absorbe la cola a la velocidad que den los procesadores.

- `MessageGroupId = student_id`: los escaneos de un mismo alumno se procesan en orden (la
  máquina de asistencia depende del orden) y los de alumnos distintos en paralelo.
- `MessageDeduplicationId = scan_id`: un reintento del cliente dentro de 5 minutos no se encola
  dos veces. Pasado ese plazo lo descarta el procesador, que también es idempotente.

Cuerpo: un escaneo, o `{"scans": [...]}` con hasta 10.
Respuesta: 202 con lo aceptado y lo rechazado; 503 si SQS falla (el cliente debe reintentar).
"""
import json
import math
import os
import time
from datetime import datetime, timezone

import boto3

from .common import SCAN_ID, authorized, is_identifier, json_body, response

MAX_BATCH = 10
MAX_READINGS = 300
_sqs = None


def _client():
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def validate_scan(raw, now: float):
    """Devuelve (escaneo normalizado, None) o (None, motivo)."""
    if not isinstance(raw, dict):
        return None, "el escaneo debe ser un objeto"
    student_id, room_id = raw.get("student_id"), raw.get("room_id")
    if not is_identifier(student_id):
        return None, "student_id inválido"
    if not is_identifier(room_id):
        return None, "room_id inválido"

    readings = raw.get("readings")
    if not isinstance(readings, dict) or len(readings) > MAX_READINGS:
        return None, f"readings debe ser un objeto con hasta {MAX_READINGS} redes"
    clean_readings = {}
    for bssid, rssi in readings.items():
        value = _number(rssi)
        if not isinstance(bssid, str) or not 0 < len(bssid) <= 64 or value is None or not -130 <= value <= 0:
            return None, f"lectura inválida: {bssid!r}"
        clean_readings[bssid.lower()] = value

    timestamp = _number(raw.get("timestamp", now))
    # Se aceptan escaneos atrasados (outbox tras un corte), no del futuro.
    if timestamp is None or timestamp < 1_500_000_000 or timestamp > now + 300:
        return None, "timestamp inválido (segundos Unix)"

    scan_id = raw.get("scan_id") or f"{student_id}-{int(timestamp * 1000)}"
    if not isinstance(scan_id, str) or not SCAN_ID.match(scan_id):
        return None, "scan_id inválido"

    day = datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d")
    run_id = raw.get("run_id") or f"live-{day}"
    if not is_identifier(run_id):
        return None, "run_id inválido"

    room_ap_rssi = raw.get("room_ap_rssi")
    room_ap_rssi = _number(room_ap_rssi) if room_ap_rssi is not None else None

    scan = {
        "scan_id": scan_id,
        "run_id": run_id,
        "student_id": student_id,
        "student_name": str(raw.get("student_name") or f"Alumno {student_id}")[:80],
        "room_id": room_id,
        "target_room_id": raw.get("target_room_id") if is_identifier(raw.get("target_room_id")) else room_id,
        "timestamp": timestamp,
        "readings": clean_readings,
        "room_ap_rssi": room_ap_rssi,
        "source": str(raw.get("source") or "api")[:80],
        "ingested_at": now,
    }
    # Gancho de prueba de tolerancia a fallos (cloud/prove.py poison): un mensaje que siempre
    # falla al procesarse, para demostrar que acaba en la DLQ sin bloquear a los demás.
    if raw.get("chaos_poison") is True:
        scan["chaos_poison"] = True
    return scan, None


def handler(event, context):
    if not authorized(event):
        return response(401, {"error": "X-Api-Key inválida"})
    try:
        body = json_body(event)
    except (ValueError, UnicodeDecodeError):
        return response(400, {"error": "JSON inválido"})

    raw_scans = body.get("scans") if isinstance(body, dict) and "scans" in body else [body]
    if not isinstance(raw_scans, list) or not 1 <= len(raw_scans) <= MAX_BATCH:
        return response(400, {"error": f"envía entre 1 y {MAX_BATCH} escaneos"})

    now = time.time()
    accepted, rejected = [], []
    for index, raw in enumerate(raw_scans):
        scan, error = validate_scan(raw, now)
        if error:
            rejected.append({"index": index, "error": error})
        else:
            accepted.append(scan)

    if not accepted:
        return response(400, {"accepted": 0, "rejected": rejected})

    entries = [
        {
            "Id": str(i),
            "MessageBody": json.dumps(scan, ensure_ascii=False),
            "MessageGroupId": scan["student_id"],
            "MessageDeduplicationId": scan["scan_id"],
        }
        for i, scan in enumerate(accepted)
    ]
    try:
        result = _client().send_message_batch(QueueUrl=os.environ["QUEUE_URL"], Entries=entries)
    except Exception as error:
        print(json.dumps({"level": "ERROR", "msg": "SQS no disponible", "error": str(error)}))
        return response(503, {"error": "cola no disponible, reintenta"}, {"retry-after": "2"})

    if result.get("Failed"):
        # Reintentar el lote completo es seguro: lo ya encolado se deduplica por scan_id.
        print(json.dumps({"level": "WARN", "msg": "envío parcial a SQS", "failed": result["Failed"]}))
        return response(503, {"error": "envío parcial, reintenta"}, {"retry-after": "1"})

    return response(202, {"accepted": len(accepted), "rejected": rejected})

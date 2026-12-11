"""
Procesador de escaneos (disparado por SQS FIFO).

Ejecuta el MISMO motor que la laptop, importado de `backend/`: clasificador de piso, WKNN y la
máquina de estados de asistencia. El estado de cada alumno vive en DynamoDB en lugar de en
memoria, de modo que cualquier instancia de la Lambda puede procesar a cualquier alumno y la
función escala horizontalmente.

Diferencia con la laptop: no aplica el filtro de Kalman ni el cinemático, que guardan estado de
la sesión WebSocket. La réplica es la misma decisión de asistencia sobre posiciones algo más
ruidosas; en las pruebas el resultado de asistencia coincide (ver docs/TOLERANCIA_Y_ESCALABILIDAD.md).

Tolerancia a fallos
-------------------
- **Idempotente.** Cada registro guarda `last_ts`, la hora del último escaneo aplicado; la
  escritura es condicional (`last_ts < ts`). Un mensaje repetido o atrasado no cambia nada.
  El log de escaneos se escribe con `attribute_not_exists(scan_id)`: cada escaneo cuenta una vez.
- **Reintentos ordenados.** Si un mensaje falla, él y los siguientes del mismo alumno vuelven a
  la cola (`batchItemFailures`), como exige FIFO para no desordenarlo. Tras 5 intentos va a la
  DLQ, que dispara una alarma; los demás alumnos siguen procesándose.
- **Degradación elegante.** Si S3 no responde al refrescar el radio-mapa, se sigue usando el
  último cargado.
- **Inyección de fallos** (`CHAOS_FAILURE_RATE`): falla a propósito el primer intento de una
  fracción de mensajes, para demostrar que los reintentos no pierden datos.
"""
import json
import os
import random
import time
import uuid
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError

from backend.config import config as ips_config
from backend.domain.attendance import AttendanceRecord, Student
from backend.domain.building_models import create_building_graph
from backend.domain.fingerprint import FingerprintVector, RadioMapEntry
from backend.domain.graph import resolve_rp_room_id
from backend.repositories.radio_map_repo import InMemoryRadioMapRepository
from backend.services.attendance_tracker import AttendanceTrackerService
from backend.services.floor_classifier import FloorClassifierService
from backend.services.wknn_locator import WKNNPositioningService

from .common import emit_metrics, to_dynamo

# Identifica a esta instancia de la Lambda: contar instancias distintas en el log de escaneos
# demuestra cuántas trabajaron en paralelo durante una prueba de carga.
WORKER_ID = uuid.uuid4().hex[:10]
RADIO_MAP_KEY = os.environ.get("RADIO_MAP_KEY", "backups/radio-map.json")
REFRESH_SECONDS = float(os.environ.get("RADIO_MAP_REFRESH_SECONDS", "60"))
SCANLOG_TTL_SECONDS = 14 * 24 * 3600

_state = {"cold": True, "engine": None, "s3": None, "dynamo": None}


class PoisonTestError(Exception):
    """Mensaje marcado como envenenado por la prueba de DLQ: falla siempre."""


class ChaosError(Exception):
    """Fallo transitorio inyectado a propósito."""


def _s3():
    if _state["s3"] is None:
        _state["s3"] = boto3.client("s3")
    return _state["s3"]


def _table(env_name: str):
    if _state["dynamo"] is None:
        _state["dynamo"] = boto3.resource("dynamodb")
    return _state["dynamo"].Table(os.environ[env_name])


class _OneRecordRepo:
    """Repositorio de un solo registro: el que se leyó de DynamoDB para este escaneo."""

    def __init__(self, record, student):
        self.record, self.student, self.saved = record, student, None

    def get_record(self, student_id, room_id):
        return self.record

    def get_student(self, student_id):
        return self.student

    def save_record(self, record):
        self.saved = record


def _sync_rooms_with_radio_map(graph, floors, entries) -> None:
    """
    Centros y puertas de aula desde los puntos calibrados, igual que
    `ApplicationState.sync_room_positions_from_radio_map` en backend/main.py.
    """
    for entry in entries:
        rp = entry.reference_point
        room_id = resolve_rp_room_id(rp.id, rp.floor_number, rp.label, rp.room_id)
        if not room_id or room_id not in graph.nodes:
            continue
        text = f"{rp.label or ''} {rp.id}".lower()
        is_door = "puerta" in text or "door" in text or "entrada" in text
        if not is_door:
            graph.update_node_position(room_id, rp.position)
        for floor in floors.values():
            for room in floor.rooms:
                if room.id == room_id:
                    if is_door:
                        room.entrance = rp.position
                    else:
                        room.center = rp.position


class Engine:
    def __init__(self, entries, etag):
        self.graph, self.floors = create_building_graph(os.environ.get("BUILDING_MODEL", "epcc"))
        self.radio_map = InMemoryRadioMapRepository(None)
        for entry in entries:
            self.radio_map.save_entry(entry)
        _sync_rooms_with_radio_map(self.graph, self.floors, entries)
        self.floor_classifier = FloorClassifierService(self.radio_map)
        self.wknn = WKNNPositioningService(self.radio_map, ips_config.wknn)
        self.rooms = {room.id: room for floor in self.floors.values() for room in floor.rooms}
        self.etag = etag
        self.checked_at = time.time()
        self.points = len(entries)

    def room_info(self, room_id):
        node = self.graph.get_node(room_id)
        room = self.rooms.get(room_id)
        if node is None or room is None:
            return None
        return node.floor_number, node.position, room.bounds


def get_engine() -> Engine:
    engine, now = _state["engine"], time.time()
    if engine is not None and now - engine.checked_at < REFRESH_SECONDS:
        return engine
    bucket = os.environ["DATA_BUCKET"]
    if engine is not None:
        try:
            etag = _s3().head_object(Bucket=bucket, Key=RADIO_MAP_KEY)["ETag"]
        except ClientError as error:
            print(json.dumps({"level": "WARN", "msg": "S3 no responde; sigo con el radio-mapa cargado",
                              "error": str(error)}))
            engine.checked_at = now
            return engine
        if etag == engine.etag:
            engine.checked_at = now
            return engine
    obj = _s3().get_object(Bucket=bucket, Key=RADIO_MAP_KEY)
    entries = [RadioMapEntry.from_dict(item) for item in json.loads(obj["Body"].read())]
    _state["engine"] = Engine(entries, obj["ETag"])
    print(json.dumps({"level": "INFO", "msg": "radio-mapa cargado", "points": len(entries),
                      "etag": obj["ETag"], "worker": WORKER_ID}))
    return _state["engine"]


def _apply_attendance(scan, ts, floor, position, room_floor, room_center, room_bounds) -> str:
    table = _table("ATTENDANCE_TABLE")
    key = {"room_id": scan["room_id"], "student_id": scan["student_id"]}
    item = table.get_item(Key=key, ConsistentRead=True).get("Item")
    if item is not None and float(item.get("last_ts", 0)) >= ts:
        return "DUPLICATE_OR_STALE"

    record = AttendanceRecord.from_dict(json.loads(item["record"])) if item else None
    student = Student(scan["student_id"], scan["student_name"], scan["room_id"])
    tracker = AttendanceTrackerService(_OneRecordRepo(record, student), ips_config.attendance)
    record, changed, audit = tracker.process_student_presence(
        student_id=scan["student_id"],
        detected_floor=floor,
        position=position,
        target_room_id=scan["room_id"],
        target_room_floor=room_floor,
        target_room_center=room_center,
        strongest_rssi_to_room_ap=scan.get("room_ap_rssi"),
        target_room_bounds=room_bounds,
        now=ts,
    )
    new_item = {
        **key,
        "student_name": record.student_name,
        "status": record.status.value,
        "last_ts": ts,
        "updated_at": time.time(),
        "confirmed_at": record.confirmed_at,
        "floor": floor,
        "position": {"x": position.x, "y": position.y},
        "source": scan.get("source", "api"),
        "record": json.dumps(record.to_dict()),
    }
    try:
        table.put_item(
            Item=to_dynamo({k: v for k, v in new_item.items() if v is not None}),
            ConditionExpression="attribute_not_exists(last_ts) OR last_ts < :ts",
            ExpressionAttributeValues={":ts": to_dynamo(ts)},
        )
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return "DUPLICATE_OR_STALE"
        raise
    if changed and audit:
        # ASCII escapado: los mensajes de auditoría llevan emojis y un log nunca debe hacer
        # fallar el procesamiento, sea cual sea la codificación de la salida.
        print(json.dumps({"level": "INFO", "audit": audit, "student_id": scan["student_id"],
                          "room_id": scan["room_id"], "status": record.status.value}))
    return record.status.value


def _log_scan(scan, outcome, result, receive_count, now) -> None:
    item = {
        "run_id": scan["run_id"],
        "scan_id": scan["scan_id"],
        "student_id": scan["student_id"],
        "room_id": scan["room_id"],
        "outcome": outcome,
        "ingested_at": scan.get("ingested_at"),
        "processed_at": now,
        "latency_ms": round((now - scan.get("ingested_at", now)) * 1000, 1),
        "receive_count": receive_count,
        "worker_id": WORKER_ID,
        "cold_start": _state["cold"],
        "source": scan.get("source", "api"),
        "expires_at": int(now + SCANLOG_TTL_SECONDS),
        **result,
    }
    try:
        _table("SCANLOG_TABLE").put_item(
            Item=to_dynamo({k: v for k, v in item.items() if v is not None}),
            ConditionExpression="attribute_not_exists(scan_id)",
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def process_scan(scan: dict, receive_count: int = 1) -> str:
    if scan.get("chaos_poison"):
        raise PoisonTestError("mensaje envenenado de prueba")
    chaos_rate = float(os.environ.get("CHAOS_FAILURE_RATE", "0") or 0)
    if chaos_rate > 0 and receive_count == 1 and random.random() < chaos_rate:
        raise ChaosError(f"fallo transitorio inyectado (tasa {chaos_rate})")

    engine = get_engine()
    ts = round(float(scan["timestamp"]), 6)
    readings = {k.lower(): float(v) for k, v in scan["readings"].items()}
    info = engine.room_info(scan["room_id"])
    result = {}

    if info is None:
        outcome = "UNKNOWN_ROOM"
    elif len(readings) < ips_config.wknn.min_scan_networks:
        outcome = "IGNORED_EMPTY"
    else:
        vector = FingerprintVector(timestamp=ts, device_id=scan["student_id"], readings=readings)
        floor, _confidence = engine.floor_classifier.classify_floor(vector)
        position, _neighbors = engine.wknn.estimate_position(floor, vector)
        result = {"floor": floor, "x": round(position.x, 2), "y": round(position.y, 2)}
        room_floor, room_center, room_bounds = info
        outcome = _apply_attendance(scan, ts, floor, position, room_floor, room_center, room_bounds)

    _log_scan(scan, outcome, result, receive_count, time.time())
    return outcome


def handler(event, context):
    records = event.get("Records", [])
    failures, latencies = [], []
    failed_groups = set()
    processed = retried = 0
    for message in records:
        attributes = message.get("attributes", {})
        group = attributes.get("MessageGroupId")
        # FIFO: no se puede saltar un mensaje sin desordenar a su alumno. Tras un fallo, los
        # mensajes siguientes del MISMO alumno vuelven a la cola sin tocarlos. Los de otros
        # alumnos se procesan: devolverlos también les subiría el contador de intentos sin culpa
        # y podría mandar a la DLQ mensajes sanos.
        if group is not None and group in failed_groups:
            failures.append({"itemIdentifier": message["messageId"]})
            continue
        try:
            scan = json.loads(message["body"])
            receive_count = int(attributes.get("ApproximateReceiveCount", "1"))
            process_scan(scan, receive_count)
            _state["cold"] = False
            processed += 1
            retried += 1 if receive_count > 1 else 0
            latencies.append((time.time() - scan.get("ingested_at", time.time())) * 1000)
        except Exception as error:
            print(json.dumps({"level": "ERROR", "msg": "fallo procesando escaneo",
                              "message_id": message.get("messageId"), "group": group,
                              "error_type": type(error).__name__, "error": str(error)}))
            failures.append({"itemIdentifier": message["messageId"]})
            if group is None:
                # Sin grupo no se sabe a quién pertenece el resto: se devuelve todo, por seguridad.
                failures.extend({"itemIdentifier": m["messageId"]}
                                for m in records[records.index(message) + 1:])
                break
            failed_groups.add(group)

    emit_metrics(
        {"ScansProcessed": processed, "ScansRetried": retried, "ScansReturnedToQueue": len(failures)},
        {"ScansProcessed": "Count", "ScansRetried": "Count", "ScansReturnedToQueue": "Count",
         "EndToEndLatency": "Milliseconds"},
        values={"EndToEndLatency": latencies} if latencies else None,
    )
    return {"batchItemFailures": failures}

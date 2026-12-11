"""
Pruebas locales de las Lambdas con AWS simulado (moto): no necesitan cuenta ni credenciales.

    venv/Scripts/python -m unittest discover -s cloud/tests -p "test_*.py"

Cubren la lógica; la escalabilidad y los fallos reales se prueban contra AWS con cloud/prove.py.
"""
import json
import os
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "cloud")]

os.environ.update({
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "test",
    "AWS_SECRET_ACCESS_KEY": "test",
    "AWS_SESSION_TOKEN": "test",
})

import boto3  # noqa: E402
from moto import mock_aws  # noqa: E402

import simulation  # noqa: E402
from cloud_lambdas import api, ingest, ops, processor  # noqa: E402

API_KEY = "clave-de-prueba-123456789012345"


def http_event(method, path, body=None, api_key=API_KEY, query=None):
    headers = {"content-type": "application/json"}
    if api_key is not None:
        headers["x-api-key"] = api_key
    if body is not None and not isinstance(body, (str, bytes)):
        body = json.dumps(body)
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    return {
        "rawPath": path,
        "headers": headers,
        "body": body,
        "isBase64Encoded": False,
        "queryStringParameters": query,
        "requestContext": {"http": {"method": method}},
    }


class CloudTestCase(unittest.TestCase):
    def setUp(self):
        self.mock = mock_aws()
        self.mock.start()
        self.addCleanup(self.mock.stop)

        s3 = boto3.client("s3")
        s3.create_bucket(Bucket="datos")
        s3.put_bucket_versioning(Bucket="datos", VersioningConfiguration={"Status": "Enabled"})
        with open(simulation.DEFAULT_RADIO_MAP, "rb") as f:
            self.radio_map_bytes = f.read()
        s3.put_object(Bucket="datos", Key="backups/radio-map.json", Body=self.radio_map_bytes)

        dynamo = boto3.client("dynamodb")
        for name, keys in (("asistencia", ("room_id", "student_id")),
                           ("escaneos", ("run_id", "scan_id")),
                           ("laptops", ("station_id",))):
            dynamo.create_table(
                TableName=name,
                BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys],
                KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in zip(keys, ("HASH", "RANGE"))],
            )

        sqs = boto3.client("sqs")
        dlq = sqs.create_queue(QueueName="dlq.fifo", Attributes={"FifoQueue": "true"})["QueueUrl"]
        dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        self.queue_url = sqs.create_queue(QueueName="escaneos.fifo", Attributes={
            "FifoQueue": "true",
            "VisibilityTimeout": "0",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "5"}),
        })["QueueUrl"]
        self.sqs = sqs

        os.environ.update({
            "API_KEY": API_KEY,
            "QUEUE_URL": self.queue_url,
            "DATA_BUCKET": "datos",
            "ATTENDANCE_TABLE": "asistencia",
            "SCANLOG_TABLE": "escaneos",
            "STATIONS_TABLE": "laptops",
            "BUILDING_MODEL": "epcc",
            "CHAOS_FAILURE_RATE": "0",
            "HEARTBEAT_TIMEOUT_SECONDS": "90",
        })
        # Los clientes en caché de las Lambdas deben crearse dentro del mock de cada prueba.
        ingest._sqs = None
        processor._state.update({"cold": True, "engine": None, "s3": None, "dynamo": None})
        api._clients.clear()
        ops._clients.clear()

        self.radio_map = simulation.load_radio_map()
        self.attendance = boto3.resource("dynamodb").Table("asistencia")
        self.scanlog = boto3.resource("dynamodb").Table("escaneos")

    # ------------------------------------------------------------------ utilidades

    def journey(self, student_id="EST_01", room="S302", run_id="run1", start=1_765_000_000.0, seed=1):
        return simulation.student_scans(self.radio_map, student_id, room, start, run_id, random.Random(seed))

    def sqs_event(self, scans, receive_count=1):
        return {"Records": [
            {"messageId": f"m{i}", "body": json.dumps({**s, "ingested_at": s["timestamp"]}),
             "attributes": {"ApproximateReceiveCount": str(receive_count),
                            "MessageGroupId": s["student_id"]}}
            for i, s in enumerate(scans)
        ]}

    def status_of(self, student_id, room="S302"):
        item = self.attendance.get_item(Key={"room_id": room, "student_id": student_id}).get("Item")
        return item["status"] if item else None

    def scanlog_count(self, run_id):
        return self.scanlog.query(
            KeyConditionExpression=boto3.dynamodb.conditions.Key("run_id").eq(run_id), Select="COUNT"
        )["Count"]


class IngestTests(CloudTestCase):
    def test_encola_por_alumno_y_deduplica_por_scan_id(self):
        scans = self.journey()[:3]
        result = ingest.handler(http_event("POST", "/v1/scans", {"scans": scans}), None)
        self.assertEqual(result["statusCode"], 202, result["body"])
        self.assertEqual(json.loads(result["body"])["accepted"], 3)

        messages = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=10,
                                            AttributeNames=["All"])["Messages"]
        self.assertEqual(len(messages), 3)
        self.assertEqual({m["Attributes"]["MessageGroupId"] for m in messages}, {"EST_01"})
        self.assertEqual([json.loads(m["Body"])["scan_id"] for m in messages], [s["scan_id"] for s in scans])

    def test_sin_clave_responde_401(self):
        result = ingest.handler(http_event("POST", "/v1/scans", self.journey()[0], api_key="otra"), None)
        self.assertEqual(result["statusCode"], 401)

    def test_rechaza_lo_invalido_y_acepta_lo_valido(self):
        good = self.journey()[0]
        bad = {**good, "student_id": "<script>"}
        result = ingest.handler(http_event("POST", "/v1/scans", {"scans": [good, bad]}), None)
        body = json.loads(result["body"])
        self.assertEqual(result["statusCode"], 202)
        self.assertEqual(body["accepted"], 1)
        self.assertEqual(body["rejected"][0]["index"], 1)

        only_bad = ingest.handler(http_event("POST", "/v1/scans", bad), None)
        self.assertEqual(only_bad["statusCode"], 400)

    def test_rechaza_lotes_de_mas_de_10(self):
        scans = [self.journey(student_id=f"E{i}")[0] for i in range(11)]
        self.assertEqual(ingest.handler(http_event("POST", "/v1/scans", {"scans": scans}), None)["statusCode"], 400)


class ProcessorTests(CloudTestCase):
    def test_recorrido_completo_termina_presente(self):
        scans = self.journey()
        result = processor.handler(self.sqs_event(scans), None)
        self.assertEqual(result["batchItemFailures"], [])
        self.assertEqual(self.status_of("EST_01"), "PRESENT_CONFIRMED")
        self.assertEqual(self.scanlog_count("run1"), len(scans))

    def test_reprocesar_el_mismo_mensaje_no_cambia_nada(self):
        scans = self.journey()
        processor.handler(self.sqs_event(scans[:4]), None)
        before = self.attendance.get_item(Key={"room_id": "S302", "student_id": "EST_01"})["Item"]

        processor.handler(self.sqs_event(scans[:4], receive_count=2), None)
        after = self.attendance.get_item(Key={"room_id": "S302", "student_id": "EST_01"})["Item"]
        self.assertEqual(before["record"], after["record"])
        self.assertEqual(self.scanlog_count("run1"), 4)

    def test_un_fallo_devuelve_ese_mensaje_y_los_siguientes_en_orden(self):
        scans = self.journey()[:4]
        scans[1] = {**scans[1], "chaos_poison": True}
        result = processor.handler(self.sqs_event(scans), None)
        self.assertEqual([f["itemIdentifier"] for f in result["batchItemFailures"]], ["m1", "m2", "m3"])
        self.assertEqual(self.scanlog_count("run1"), 1)

    def test_un_fallo_no_devuelve_mensajes_de_otros_alumnos(self):
        mine = self.journey(student_id="EST_01")[:3]
        other = self.journey(student_id="EST_02", seed=2)[:3]
        mine[0] = {**mine[0], "chaos_poison": True}
        interleaved = [mine[0], other[0], mine[1], other[1], mine[2], other[2]]
        result = processor.handler(self.sqs_event(interleaved), None)
        self.assertEqual([f["itemIdentifier"] for f in result["batchItemFailures"]], ["m0", "m2", "m4"])
        self.assertEqual(self.scanlog_count("run1"), 3)

    def test_caos_falla_solo_el_primer_intento(self):
        os.environ["CHAOS_FAILURE_RATE"] = "1"
        scans = self.journey()
        first = processor.handler(self.sqs_event(scans), None)
        self.assertEqual(len(first["batchItemFailures"]), len(scans))
        self.assertIsNone(self.status_of("EST_01"))

        retry = processor.handler(self.sqs_event(scans, receive_count=2), None)
        self.assertEqual(retry["batchItemFailures"], [])
        self.assertEqual(self.status_of("EST_01"), "PRESENT_CONFIRMED")

    def test_aula_desconocida_no_se_reintenta(self):
        scan = {**self.journey()[0], "room_id": "S999"}
        result = processor.handler(self.sqs_event([scan]), None)
        self.assertEqual(result["batchItemFailures"], [])
        item = self.scanlog.get_item(Key={"run_id": "run1", "scan_id": scan["scan_id"]})["Item"]
        self.assertEqual(item["outcome"], "UNKNOWN_ROOM")

    def test_de_la_api_a_la_asistencia_pasando_por_sqs(self):
        for student in ("EST_A", "EST_B"):
            scans = self.journey(student_id=student, seed=hash(student) % 100)
            for i in range(0, len(scans), 10):
                ingest.handler(http_event("POST", "/v1/scans", {"scans": scans[i:i + 10]}), None)
        processed = 0
        while True:
            messages = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=10,
                                                AttributeNames=["All"]).get("Messages", [])
            if not messages:
                break
            event = {"Records": [{"messageId": m["MessageId"], "body": m["Body"],
                                  "attributes": m["Attributes"]} for m in messages]}
            self.assertEqual(processor.handler(event, None)["batchItemFailures"], [])
            for m in messages:
                self.sqs.delete_message(QueueUrl=self.queue_url, ReceiptHandle=m["ReceiptHandle"])
            processed += len(messages)
        self.assertEqual(processed, 2 * len(simulation.JOURNEYS["S302"]))
        self.assertEqual(self.status_of("EST_A"), "PRESENT_CONFIRMED")
        self.assertEqual(self.status_of("EST_B"), "PRESENT_CONFIRMED")


class ApiAndOpsTests(CloudTestCase):
    def test_latido_salud_y_apagado_normal(self):
        hb = api.handler(http_event("POST", "/v1/heartbeat", {"station_id": "laptop-S303", "outbox_pending": 0}), None)
        self.assertEqual(hb["statusCode"], 200)
        health = json.loads(api.handler(http_event("GET", "/v1/health"), None)["body"])
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["stations"][0]["state"], "up")

        # Sin latido durante más del límite: caída, y el vigilante lo cuenta.
        stations, _ = api.station_health(now=__import__("time").time() + 200)
        self.assertEqual(stations[0]["state"], "down")

        api.handler(http_event("POST", "/v1/heartbeat", {"station_id": "laptop-S303", "status": "stopping"}), None)
        self.assertEqual(ops.handler({"task": "monitor"}, None)["stations_down"], [])

    def test_respaldo_versionado_y_restauracion(self):
        first = json.loads(api.handler(http_event("PUT", "/v1/backups/attendance-log", [{"a": 1}]), None)["body"])
        second = json.loads(api.handler(http_event("PUT", "/v1/backups/attendance-log", [{"a": 2}]), None)["body"])
        self.assertNotEqual(first["version_id"], second["version_id"])

        versions = json.loads(api.handler(http_event("GET", "/v1/backups/attendance-log/versions"), None)["body"])
        self.assertEqual(len(versions["versions"]), 2)

        latest = api.handler(http_event("GET", "/v1/backups/attendance-log"), None)
        self.assertEqual(json.loads(latest["body"]), [{"a": 2}])
        old = api.handler(http_event("GET", "/v1/backups/attendance-log", query={"version": first["version_id"]}), None)
        self.assertEqual(json.loads(old["body"]), [{"a": 1}])

    def test_no_publica_un_radio_mapa_invalido(self):
        result = api.handler(http_event("PUT", "/v1/backups/radio-map", [{"sin": "campos"}]), None)
        self.assertEqual(result["statusCode"], 400)
        ok = api.handler(http_event("PUT", "/v1/backups/radio-map", self.radio_map_bytes), None)
        self.assertEqual(ok["statusCode"], 200)

    def test_asistencia_por_aula_y_snapshot(self):
        processor.handler(self.sqs_event(self.journey()), None)
        body = json.loads(api.handler(http_event("GET", "/v1/attendance/S302"), None)["body"])
        self.assertEqual(body["by_status"], {"PRESENT_CONFIRMED": 1})

        snap = ops.handler({"task": "snapshot"}, None)
        obj = boto3.client("s3").get_object(Bucket="datos", Key=snap["key"])
        self.assertEqual(json.loads(obj["Body"].read())["count"], 1)

    def test_rutas_protegidas(self):
        self.assertEqual(api.handler(http_event("GET", "/v1/health", api_key=None), None)["statusCode"], 401)
        self.assertEqual(api.handler(http_event("GET", "/v1/nada"), None)["statusCode"], 404)


if __name__ == "__main__":
    unittest.main()

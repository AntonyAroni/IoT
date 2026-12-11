"""
Pruebas REALES de escalabilidad y tolerancia a fallos contra el despliegue en AWS.

    python cloud/prove.py all                 todo, y escribe el informe en cloud/reports/
    python cloud/prove.py scale --students 300
    python cloud/prove.py chaos | poison | heartbeat | backup | outbox | replica

Lee la URL, la clave y el stack de cloud/.cloud.env (lo escribe deploy.py). Verifica los
resultados leyendo DynamoDB, SQS y CloudWatch directamente, como un auditor externo: no se fía
de lo que responda la propia API.
"""
import argparse
import json
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key

CLOUD_DIR = Path(__file__).resolve().parent
ROOT = CLOUD_DIR.parent
sys.path[:0] = [str(ROOT), str(CLOUD_DIR)]

import deploy  # noqa: E402
import simulation  # noqa: E402
from backend.config import CloudConfig  # noqa: E402
from backend.services.cloud_sync import CloudSync, urllib_transport  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOM = "S302"


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (k - lo), 1)


class Env:
    def __init__(self):
        env = deploy.read_env_file()
        if not env.get("IPS_CLOUD_URL"):
            sys.exit("Falta cloud/.cloud.env: ejecuta antes  python cloud/deploy.py deploy")
        self.url, self.key = env["IPS_CLOUD_URL"], env["IPS_CLOUD_API_KEY"]
        self.stack, self.region = env["IPS_CLOUD_STACK"], env["IPS_CLOUD_REGION"]
        self.session = boto3.Session(region_name=self.region)
        self.out = deploy.outputs_of(self.session.client("cloudformation"), self.stack)
        dynamo = self.session.resource("dynamodb")
        self.attendance = dynamo.Table(self.out["AttendanceTableName"])
        self.scanlog = dynamo.Table(self.out["ScanLogTableName"])
        self.sqs = self.session.client("sqs")
        self.cw = self.session.client("cloudwatch")

    def request(self, method, path, payload=None, raw=None, retries=8):
        """Petición con reintentos ante 429/5xx/red, como haría un cliente real. Devuelve (código, json, reintentos)."""
        body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
        attempt = 0
        while True:
            try:
                status, data = urllib_transport(method, f"{self.url}{path}", body,
                                                {"X-Api-Key": self.key, "Content-Type": "application/json"}, 15)
            except Exception:
                status, data = 0, b""
            if status not in (0, 429, 500, 502, 503, 504) or attempt >= retries:
                try:
                    parsed = json.loads(data) if data else None
                except ValueError:
                    parsed = data.decode(errors="replace")
                return status, parsed, attempt
            attempt += 1
            time.sleep(min(5.0, 0.2 * 2 ** attempt) * random.uniform(0.5, 1.0))

    def scanlog_items(self, run_id):
        items, kwargs = [], {"KeyConditionExpression": Key("run_id").eq(run_id)}
        while True:
            page = self.scanlog.query(**kwargs)
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def scanlog_count(self, run_id):
        total, kwargs = 0, {"KeyConditionExpression": Key("run_id").eq(run_id), "Select": "COUNT"}
        while True:
            page = self.scanlog.query(**kwargs)
            total += page["Count"]
            if "LastEvaluatedKey" not in page:
                return total
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def wait_processed(self, run_id, expected, timeout):
        start, last = time.time(), -1
        while time.time() - start < timeout:
            count = self.scanlog_count(run_id)
            if count != last:
                log(f"  procesados {count}/{expected}")
                last = count
            if count >= expected:
                return count, time.time() - start
            time.sleep(3)
        return self.scanlog_count(run_id), time.time() - start

    def statuses(self, student_ids):
        result = {}
        for sid in student_ids:
            item = self.attendance.get_item(Key={"room_id": ROOM, "student_id": sid}, ConsistentRead=True).get("Item")
            result[sid] = item["status"] if item else None
        return result

    def cleanup_students(self, student_ids):
        with self.attendance.batch_writer() as batch:
            for sid in student_ids:
                batch.delete_item(Key={"room_id": ROOM, "student_id": sid})

    def queue_depth(self, key):
        attrs = self.sqs.get_queue_attributes(
            QueueUrl=self.out[key],
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"])["Attributes"]
        return int(attrs["ApproximateNumberOfMessages"]) + int(attrs["ApproximateNumberOfMessagesNotVisible"])

    def alarm_state(self, name):
        return self.cw.describe_alarms(AlarmNames=[name])["MetricAlarms"][0]["StateValue"]

    def wait_alarm(self, name, state, timeout):
        start = time.time()
        while time.time() - start < timeout:
            current = self.alarm_state(name)
            if current == state:
                return True, time.time() - start
            time.sleep(10)
        return False, time.time() - start

    def lambda_metric(self, function, metric, stat, start, end):
        points = self.cw.get_metric_statistics(
            Namespace="AWS/Lambda", MetricName=metric, Dimensions=[{"Name": "FunctionName", "Value": function}],
            StartTime=start - timedelta(minutes=1), EndTime=end + timedelta(minutes=2), Period=60, Statistics=[stat],
        )["Datapoints"]
        if not points:
            return None
        values = [p[stat] for p in points]
        return max(values) if stat == "Maximum" else sum(values)


# ---------------------------------------------------------------------- pruebas

def run_load(env, students, prefix, workers=64, timeout=600):
    """Alumnos simulados que caminan hasta S302; cada uno envía sus escaneos en orden, uno por petición."""
    run_id = f"{prefix}-{datetime.now():%m%d%H%M%S}"
    radio_map = simulation.load_radio_map()
    rng = random.Random(42)
    start_ts = time.time() - 900
    journeys = [simulation.student_scans(radio_map, f"{run_id}-{i:04d}", ROOM, start_ts + i * 0.01, run_id,
                                         random.Random(rng.random()))
                for i in range(students)]
    total = sum(len(j) for j in journeys)
    log(f"{run_id}: {students} alumnos, {total} escaneos, {min(workers, students)} conexiones en paralelo")

    latencies, statuses, retries = [], Counter(), Counter()
    lock = threading.Lock()

    def send_student(scans):
        for scan in scans:
            t0 = time.perf_counter()
            status, _, attempts = env.request("POST", "/v1/scans", scan)
            with lock:
                latencies.append((time.perf_counter() - t0) * 1000)
                statuses[status] += 1
                retries[attempts] += 1

    sent_at = datetime.now(timezone.utc)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(workers, students)) as pool:
        list(pool.map(send_student, journeys))
    send_seconds = time.time() - t0
    accepted = statuses.get(202, 0)
    log(f"  enviados en {send_seconds:.1f} s ({accepted / send_seconds:.0f} escaneos/s), respuestas {dict(statuses)}")

    processed, wait_seconds = env.wait_processed(run_id, accepted, timeout)
    items = env.scanlog_items(run_id)
    e2e = [float(i["latency_ms"]) for i in items]
    workers_used = {i["worker_id"] for i in items}
    finals = env.statuses([j[0]["student_id"] for j in journeys])
    final_counts = Counter(finals.values())
    first_proc = min(float(i["processed_at"]) for i in items) if items else 0
    last_proc = max(float(i["processed_at"]) for i in items) if items else 0
    result = {
        "run_id": run_id,
        "students": students,
        "scans_sent": total,
        "accepted_202": accepted,
        "http_statuses": dict(statuses),
        "requests_retried": sum(n for a, n in retries.items() if a > 0),
        "send_seconds": round(send_seconds, 1),
        "ingest_rate_per_s": round(accepted / send_seconds, 1),
        "api_latency_ms_p50": percentile(latencies, 50),
        "api_latency_ms_p95": percentile(latencies, 95),
        "processed_unique": processed,
        "lost": accepted - processed,
        "processing_seconds": round(last_proc - first_proc, 1),
        "processing_rate_per_s": round(processed / max(1e-6, last_proc - first_proc), 1),
        "e2e_latency_ms_p50": percentile(e2e, 50),
        "e2e_latency_ms_p95": percentile(e2e, 95),
        "e2e_latency_ms_max": percentile(e2e, 100),
        "lambda_instances_used": len(workers_used),
        "cold_starts": sum(1 for i in items if i.get("cold_start")),
        "scans_after_retry": sum(1 for i in items if int(i["receive_count"]) > 1),
        "max_receive_count": max((int(i["receive_count"]) for i in items), default=0),
        "outcomes": dict(Counter(i["outcome"] for i in items)),
        "final_attendance": dict(final_counts),
        "all_present": final_counts.get("PRESENT_CONFIRMED", 0) == students,
        "window": [sent_at.isoformat(), datetime.now(timezone.utc).isoformat()],
    }
    end = datetime.now(timezone.utc)
    result["cw_processor_max_concurrency"] = env.lambda_metric(env.out["ProcessorFunctionName"], "ConcurrentExecutions", "Maximum", sent_at, end)
    result["cw_throttles"] = env.lambda_metric(env.out["ProcessorFunctionName"], "Throttles", "Sum", sent_at, end)
    result["cw_ingest_max_concurrency"] = env.lambda_metric(env.out["IngestFunctionName"], "ConcurrentExecutions", "Maximum", sent_at, end)
    env.cleanup_students(list(finals))
    result["passed"] = result["lost"] == 0 and accepted == total and result["all_present"]
    log(f"  => perdidos {result['lost']}, instancias Lambda {result['lambda_instances_used']}, "
        f"latencia p95 {result['e2e_latency_ms_p95']} ms, todos presentes: {result['all_present']}")
    return result


def test_scale(env, students=None):
    if students:
        level = run_load(env, students, "carga")
        return {"levels": [level], "passed": level["passed"]}
    low = run_load(env, 30, "carga")
    high = run_load(env, 300, "carga")
    passed = low["passed"] and high["passed"]
    return {"levels": [low, high], "passed": passed}


def test_chaos(env, rate=0.3, students=40):
    log(f"Activando caos: el {int(rate * 100)} % de los primeros intentos fallan (actualización del stack)")
    deploy.update_parameters(env.session, env.stack, {"ChaosFailureRate": rate})
    time.sleep(10)
    dlq_before = env.queue_depth("ScanDLQUrl")
    try:
        result = run_load(env, students, "caos", timeout=900)
    finally:
        log("Desactivando caos")
        deploy.update_parameters(env.session, env.stack, {"ChaosFailureRate": "0"})
    result["chaos_rate"] = rate
    result["dlq_new_messages"] = env.queue_depth("ScanDLQUrl") - dlq_before
    result["passed"] = result["passed"] and result["scans_after_retry"] > 0 and result["dlq_new_messages"] == 0
    return result


def test_poison(env):
    run_id = f"veneno-{datetime.now():%m%d%H%M%S}"
    radio_map = simulation.load_radio_map()
    poison = simulation.student_scans(radio_map, f"{run_id}-malo", ROOM, time.time() - 600, run_id, random.Random(1))[0]
    poison["chaos_poison"] = True
    healthy = simulation.student_scans(radio_map, f"{run_id}-sano", ROOM, time.time() - 600, run_id, random.Random(2))
    dlq_before = env.queue_depth("ScanDLQUrl")
    log(f"{run_id}: 1 mensaje envenenado + {len(healthy)} escaneos de otro alumno")
    env.request("POST", "/v1/scans", poison)
    for scan in healthy:
        env.request("POST", "/v1/scans", scan)
    t0 = time.time()
    processed, _ = env.wait_processed(run_id, len(healthy), 180)
    healthy_status = env.statuses([healthy[0]["student_id"]])[healthy[0]["student_id"]]
    log(f"  alumno sano: {processed} escaneos procesados, estado {healthy_status}. Esperando a que el veneno llegue a la DLQ (5 intentos x 30 s)...")
    dlq_seconds = None
    while time.time() - t0 < 600:
        if env.queue_depth("ScanDLQUrl") > dlq_before:
            dlq_seconds = time.time() - t0
            break
        time.sleep(10)
    log(f"  en la DLQ tras {dlq_seconds and round(dlq_seconds)} s; esperando la alarma...")
    alarm_ok, alarm_seconds = env.wait_alarm(env.out["DlqAlarmName"], "ALARM", 420)
    alarm_after = round(time.time() - t0) if alarm_ok else None
    # Runbook: inspeccionar y retirar el mensaje de la DLQ.
    inspected = None
    for _ in range(6):  # una lectura de SQS puede no devolver el mensaje: se reintenta con espera larga
        msgs = env.sqs.receive_message(QueueUrl=env.out["ScanDLQUrl"], MaxNumberOfMessages=10, WaitTimeSeconds=5,
                                       VisibilityTimeout=5, AttributeNames=["All"]).get("Messages", [])
        for m in msgs:
            body = json.loads(m["Body"])
            if body.get("run_id") == run_id:
                inspected = {"student_id": body["student_id"], "receive_count": m["Attributes"].get("ApproximateReceiveCount")}
                env.sqs.delete_message(QueueUrl=env.out["ScanDLQUrl"], ReceiptHandle=m["ReceiptHandle"])
        if inspected:
            break
    env.cleanup_students([healthy[0]["student_id"], poison["student_id"]])
    log("  mensaje retirado de la DLQ; esperando a que la alarma vuelva a OK...")
    back_ok, _ = env.wait_alarm(env.out["DlqAlarmName"], "OK", 600)
    result = {
        "run_id": run_id,
        "healthy_processed": processed,
        "healthy_status": healthy_status,
        "poison_in_dlq_after_s": dlq_seconds and round(dlq_seconds),
        "dlq_alarm_fired": alarm_ok,
        "dlq_alarm_after_s": alarm_after,
        "inspected_dlq_message": inspected,
        "dlq_alarm_back_to_ok": back_ok,
        "dlq_ok_after_s": round(time.time() - t0) if back_ok else None,
    }
    result["passed"] = processed == len(healthy) and healthy_status == "PRESENT_CONFIRMED" and dlq_seconds is not None and alarm_ok
    return result


def test_heartbeat(env):
    station = f"prueba-{datetime.now():%m%d%H%M%S}"
    alarm = env.out["StationDownAlarmName"]
    initial = env.alarm_state(alarm)
    log(f"Laptop simulada '{station}': latidos durante 60 s, luego se 'cae' (alarma ahora: {initial})")
    for beat in range(3):
        if beat:
            time.sleep(20)
        env.request("POST", "/v1/heartbeat", {"station_id": station, "rooms_connected": [ROOM]})
    last_beat = time.time()  # justo después del último latido real
    log("  ... deja de latir. Esperando detección y alarma.")
    detected = None
    while time.time() - last_beat < 300:
        _, health, _ = env.request("GET", "/v1/health")
        if station in (health or {}).get("stations_down", []):
            detected = time.time() - last_beat
            break
        time.sleep(10)
    log(f"  /v1/health la marca caída a los {detected and round(detected)} s")
    alarm_ok, _ = env.wait_alarm(alarm, "ALARM", 420)
    alarm_after = round(time.time() - last_beat) if alarm_ok else None
    log(f"  alarma en ALARM: {alarm_ok} ({alarm_after} s desde el último latido). Apagado ordenado...")
    env.request("POST", "/v1/heartbeat", {"station_id": station, "status": "stopping"})
    recovered, _ = env.wait_alarm(alarm, "OK", 420)
    env.session.resource("dynamodb").Table(env.out["StationsTableName"]).delete_item(Key={"station_id": station})
    result = {"station": station, "alarm_initial_state": initial, "detected_down_after_s": detected and round(detected),
              "alarm_fired": alarm_ok, "alarm_after_s": alarm_after, "alarm_back_to_ok": recovered,
              "timing": "desde_ultimo_latido"}
    result["passed"] = detected is not None and alarm_ok
    return result


def test_backup(env):
    status, original, _ = env.request("GET", "/v1/backups/radio-map")
    original_bytes = json.dumps(original, sort_keys=True)
    log(f"Radio-mapa actual: {len(original)} puntos. Simulo un borrado accidental (se sube una lista vacía)...")
    env.request("PUT", "/v1/backups/radio-map", raw=b"[]")
    _, broken, _ = env.request("GET", "/v1/backups/radio-map")
    _, versions, _ = env.request("GET", "/v1/backups/radio-map/versions")
    previous = versions["versions"][1]["version_id"]
    log(f"  ahora tiene {len(broken)} puntos. Historial: {len(versions['versions'])} versiones; restauro {previous}")
    t0 = time.time()
    _, restored, _ = env.request("GET", f"/v1/backups/radio-map?version={previous}")
    env.request("PUT", "/v1/backups/radio-map", raw=json.dumps(restored).encode())
    _, final, _ = env.request("GET", "/v1/backups/radio-map")
    restore_seconds = time.time() - t0
    same = json.dumps(final, sort_keys=True) == original_bytes

    pitr = env.session.client("dynamodb").describe_continuous_backups(TableName=env.out["AttendanceTableName"])
    pitr = pitr["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]
    lam = env.session.client("lambda")
    snap = json.loads(lam.invoke(FunctionName=env.out["OpsFunctionName"], Payload=b'{"task": "snapshot"}')["Payload"].read())
    s3 = env.session.client("s3")
    snap_ok = "key" in snap and s3.head_object(Bucket=env.out["DataBucketName"], Key=snap["key"])["ContentLength"] > 0
    result = {
        "points_before": len(original), "points_after_accident": len(broken), "points_after_restore": len(final),
        "identical_to_original": same, "restore_seconds": round(restore_seconds, 1),
        "versions_kept": len(versions["versions"]),
        "pitr_status": pitr["PointInTimeRecoveryStatus"],
        "pitr_restorable_from": str(pitr.get("EarliestRestorableDateTime")),
        "pitr_restorable_to": str(pitr.get("LatestRestorableDateTime")),
        "snapshot_key": snap.get("key"), "snapshot_records": snap.get("records"),
    }
    result["passed"] = same and pitr["PointInTimeRecoveryStatus"] == "ENABLED" and snap_ok
    log(f"  restaurado idéntico: {same}; PITR {result['pitr_status']}; snapshot {result['snapshot_key']}")
    return result


def test_outbox(env, students=6):
    """El CloudSync REAL de la laptop, con internet cortado y luego restablecido."""
    import tempfile
    run_id = f"outbox-{datetime.now():%m%d%H%M%S}"
    network = {"up": False}

    def flaky_transport(method, url, body, headers, timeout):
        if not network["up"]:
            raise OSError("internet cortado (simulado)")
        return urllib_transport(method, url, body, headers, timeout)

    tmp = tempfile.mkdtemp()
    cfg = CloudConfig(url=env.url, api_key=env.key, station_id=f"outbox-{run_id[-6:]}",
                      outbox_file=str(Path(tmp) / "outbox.sqlite3"))
    sync = CloudSync(cfg, transport=flaky_transport)
    radio_map = simulation.load_radio_map()
    scans = []
    for i in range(students):
        scans += simulation.student_scans(radio_map, f"{run_id}-{i}", ROOM, time.time() - 600, run_id, random.Random(i))
    log(f"{run_id}: internet CORTADO; la laptop procesa {len(scans)} escaneos de {students} alumnos")
    for scan in scans:
        sync.enqueue_scan(scan)
    sync.run_once()
    pending_offline = sync.status()["outbox_pending"]
    log(f"  en el outbox: {pending_offline}. Se reinicia la laptop (se cierra y reabre el outbox)...")
    sync._outbox.close()
    sync = CloudSync(cfg, transport=flaky_transport)
    pending_after_restart = sync.status()["outbox_pending"]
    log(f"  tras el reinicio siguen {pending_after_restart}. VUELVE internet")
    network["up"] = True
    t0 = time.time()
    while sync.status()["outbox_pending"] and time.time() - t0 < 120:
        sync._next_attempt_at = 0
        sync.run_once()
    processed, _ = env.wait_processed(run_id, len(scans), 240)
    finals = env.statuses([f"{run_id}-{i}" for i in range(students)])
    sync.stop()
    env.session.resource("dynamodb").Table(env.out["StationsTableName"]).delete_item(Key={"station_id": cfg.station_id})
    env.cleanup_students(list(finals))
    result = {"run_id": run_id, "students": students, "scans": len(scans), "pending_while_offline": pending_offline,
              "pending_after_restart": pending_after_restart, "processed_in_cloud": processed,
              "lost": len(scans) - processed, "final_attendance": dict(Counter(finals.values()))}
    result["passed"] = pending_after_restart == len(scans) and processed == len(scans)
    return result


def test_replica(env):
    other = env.out.get("ReplicaRegion")
    if not other or other == "ninguna":
        return {"skipped": "réplica en otra región desactivada (deploy.py deploy --replica)", "passed": None}
    key = {"room_id": "PRUEBA-REPLICA", "student_id": datetime.now().strftime("%H%M%S")}
    t0 = time.time()
    env.attendance.put_item(Item={**key, "status": "TEST"})
    remote = boto3.Session(region_name=other).resource("dynamodb").Table(env.out["AttendanceTableName"])
    lag = None
    while time.time() - t0 < 120:
        if remote.get_item(Key=key).get("Item"):
            lag = time.time() - t0
            break
        time.sleep(0.5)
    env.attendance.delete_item(Key=key)
    return {"replica_region": other, "replicated_after_s": lag and round(lag, 2), "passed": lag is not None}


def preflight(env):
    lam = env.session.client("lambda")
    limit = lam.get_account_settings()["AccountLimit"]["ConcurrentExecutions"]
    status, health, _ = env.request("GET", "/v1/health")
    _, radio, _ = env.request("GET", "/v1/backups/radio-map")
    return {"api": env.url, "region": env.region, "account_lambda_concurrency_limit": limit,
            "health_status": status, "radio_map_points": len(radio) if isinstance(radio, list) else None,
            "passed": status == 200 and isinstance(radio, list) and len(radio) > 0}


# ---------------------------------------------------------------------- informe

def write_report(results):
    reports = CLOUD_DIR / "reports"
    reports.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    (reports / f"prueba-{stamp}.json").write_text(json.dumps(results, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    mark = {True: "PASA", False: "FALLA", None: "OMITIDA"}
    lines = [f"# Pruebas de escalabilidad y tolerancia a fallos — {datetime.now():%d/%m/%Y %H:%M}", "",
             f"Despliegue: `{results['preflight']['api']}` ({results['preflight']['region']}). "
             f"Límite de concurrencia de Lambda de la cuenta: {results['preflight']['account_lambda_concurrency_limit']}.", "",
             "| Prueba | Resultado |", "| :--- | :--- |"]
    for name, res in results.items():
        if name != "meta":
            lines.append(f"| {name} | {mark.get(res.get('passed'))} |")
    lines.append("")
    if "scale" in results:
        lines += ["## Escalabilidad", "",
                  "| Métrica | " + " | ".join(f"{l['students']} alumnos" for l in results["scale"]["levels"]) + " |",
                  "| :--- |" + " ---: |" * len(results["scale"]["levels"])]
        rows = [("Escaneos enviados", "scans_sent"), ("Procesados (únicos)", "processed_unique"), ("Perdidos", "lost"),
                ("Ingesta (escaneos/s)", "ingest_rate_per_s"), ("Procesamiento (escaneos/s)", "processing_rate_per_s"),
                ("Instancias Lambda en paralelo", "lambda_instances_used"),
                ("Concurrencia máx. CloudWatch", "cw_processor_max_concurrency"),
                ("Latencia API p95 (ms)", "api_latency_ms_p95"), ("Latencia API→asistencia p50 (ms)", "e2e_latency_ms_p50"),
                ("Latencia API→asistencia p95 (ms)", "e2e_latency_ms_p95"), ("Peticiones reintentadas", "requests_retried"),
                ("Alumnos que terminaron Presente", "final_attendance")]
        for label, key in rows:
            lines.append(f"| {label} | " + " | ".join(str(l.get(key)) for l in results["scale"]["levels"]) + " |")
        lines.append("")
    for name in ("chaos", "outbox", "poison", "backup", "heartbeat", "replica"):
        if name in results:
            lines += [f"## {name}", "", "```json", json.dumps(results[name], indent=2, default=str, ensure_ascii=False), "```", ""]
    path = reports / f"prueba-{stamp}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


TESTS = {"scale": test_scale, "outbox": test_outbox, "chaos": test_chaos, "poison": test_poison,
         "backup": test_backup, "heartbeat": test_heartbeat, "replica": test_replica}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("test", choices=["all", "preflight", *TESTS])
    parser.add_argument("--students", type=int, default=None)
    args = parser.parse_args()
    env = Env()
    started_at = datetime.now(timezone.utc)
    results = {"preflight": preflight(env)}
    log(f"Preflight: {results['preflight']}")
    names = list(TESTS) if args.test == "all" else ([] if args.test == "preflight" else [args.test])
    for name in names:
        log(f"===== {name} =====")
        try:
            results[name] = TESTS[name](env, args.students) if name == "scale" else TESTS[name](env)
        except Exception as error:
            log(f"  ERROR: {type(error).__name__}: {error}")
            results[name] = {"error": f"{type(error).__name__}: {error}", "passed": False}
        log(f"  {name}: {'PASA' if results[name].get('passed') else results[name].get('passed')}")
    results["meta"] = {"started_at": started_at.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
                       "region": env.region}
    print(f"\nInforme: {write_report(results)}")
    print("Siguiente paso:  python cloud/informe.py   (cifras y gráficas del informe LaTeX)")


if __name__ == "__main__":
    main()

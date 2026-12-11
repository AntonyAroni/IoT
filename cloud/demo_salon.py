"""
Demostración en vivo para capturar la consola de AWS. No es una prueba: deja los datos a la vista
(alumnos en DynamoDB, mensaje en la DLQ, alarma activa) hasta que se ejecute `limpiar`.

    python cloud/demo_salon.py salon          oleadas de 1, 5 y 10 salones (40, 200 y 400 alumnos)
    python cloud/demo_salon.py veneno         un escaneo que siempre falla termina en la DLQ
    python cloud/demo_salon.py laptop-caida   la laptop del aula deja de latir: salta la alarma
    python cloud/demo_salon.py limpiar        borra lo de la demo; las alarmas vuelven a OK

Al terminar, cada comando indica qué pantalla de la consola capturar.
"""
import argparse
import json
import random
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from boto3.dynamodb.conditions import Attr

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prove import Env, log, simulation  # noqa: E402  (misma conexión y alumnos simulados que las pruebas)

ALUMNOS_POR_SALON = 40
AULAS = ["S302", "S303"]
ESTACION = "laptop-demo-S302"


def short(url_or_name):
    return url_or_name.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------- salón

def oleada(env, numero, salones, primer_salon):
    """Llegan `salones` salones a la vez; cada alumno camina hasta su aula y envía sus escaneos en orden."""
    run_id = f"demo-{datetime.now():%m%d%H%M%S}"
    radio_map = simulation.load_radio_map()
    rng = random.Random(numero)
    start_ts = time.time() - 900
    alumnos = []
    for s in range(primer_salon, primer_salon + salones):
        aula = AULAS[(s - 1) % len(AULAS)]
        for n in range(1, ALUMNOS_POR_SALON + 1):
            scans = simulation.student_scans(radio_map, f"demo-s{s:02d}-a{n:02d}", aula, start_ts, run_id,
                                             random.Random(rng.random()))
            for scan in scans:
                scan["student_name"] = f"Alumno {n:02d} - salon {s:02d}"
                scan["source"] = "demo:salon"
            alumnos.append(scans)
    total = sum(len(a) for a in alumnos)
    log(f"Oleada {numero}: {salones} salón(es), {len(alumnos)} alumnos, {total} escaneos")

    estados, lock = Counter(), threading.Lock()

    def enviar(scans):
        for scan in scans:
            status, _, _ = env.request("POST", "/v1/scans", scan)
            with lock:
                estados[status] += 1

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(64, len(alumnos))) as pool:
        list(pool.map(enviar, alumnos))
    log(f"  enviados en {time.time() - t0:.0f} s, respuestas {dict(estados)}")
    procesados, _ = env.wait_processed(run_id, estados.get(202, 0), 300)
    return {"oleada": numero, "salones": salones, "alumnos": len(alumnos), "escaneos": total, "procesados": procesados}


def cmd_salon(env, args):
    salones = [int(x) for x in args.oleadas.split(",")]
    inicio = datetime.now()
    resultados, siguiente = [], 1
    for i, n in enumerate(salones, 1):
        resultados.append(oleada(env, i, n, siguiente))
        siguiente += n
        if i < len(salones):
            log(f"  pausa de {args.pausa} s (en la consola las instancias bajan)")
            time.sleep(args.pausa)
    print()
    for r in resultados:
        print(f"  oleada {r['oleada']}: {r['salones']:>2} salón(es) = {r['alumnos']:>3} alumnos, "
              f"{r['procesados']}/{r['escaneos']} escaneos procesados")
    out = env.out
    print(f"""
Demo de {inicio:%H:%M} a {datetime.now():%H:%M}. Capturas para el informe (consola de AWS, us-east-1):
  c01_lambda_monitor.png    Lambda > Functions > {out['ProcessorFunctionName']} > Monitor (gráfica Concurrent executions)
  c02_sqs_monitoreo.png     SQS > Queues > {short(out['ScanQueueUrl'])} > Monitoring
  c03_dynamodb_salon.png    DynamoDB > Tables > {out['AttendanceTableName']} > Explore table items
  c04_dashboard.png         CloudWatch > Dashboards > ips-cloud-tablero
Los alumnos quedan en DynamoDB hasta:  python cloud/demo_salon.py limpiar""")


# ---------------------------------------------------------------------- fallos

def cmd_veneno(env, args):
    run_id = f"demo-veneno-{datetime.now():%m%d%H%M%S}"
    scan = simulation.student_scans(simulation.load_radio_map(), "demo-veneno", AULAS[0], time.time() - 600,
                                    run_id, random.Random(1))[0]
    scan["chaos_poison"] = True
    scan["student_name"] = "Escaneo danado (demo)"
    antes = env.queue_depth("ScanDLQUrl")
    status, _, _ = env.request("POST", "/v1/scans", scan)
    log(f"Escaneo envenenado enviado (HTTP {status}). SQS lo reintenta 5 veces, 30 s cada vez...")
    t0 = time.time()
    while env.queue_depth("ScanDLQUrl") <= antes and time.time() - t0 < 600:
        time.sleep(10)
    log(f"En la DLQ a los {time.time() - t0:.0f} s. La alarma y su correo llegan en unos minutos.")
    print(f"""
Capturas:
  c07_dlq_mensaje.png       SQS > Queues > {short(env.out['ScanDLQUrl'])} > Send and receive messages >
                            Poll for messages > abrir el mensaje (pestaña Body)
  c06_sqs_dlq_config.png    SQS > Queues > {short(env.out['ScanQueueUrl'])} > pestaña Dead-letter queue
El mensaje queda en la DLQ hasta:  python cloud/demo_salon.py limpiar""")


def cmd_laptop_caida(env, args):
    alarma = env.out["StationDownAlarmName"]
    log(f"Laptop '{ESTACION}' enviando latidos durante 40 s...")
    for beat in range(3):
        if beat:
            time.sleep(20)
        env.request("POST", "/v1/heartbeat", {"station_id": ESTACION, "rooms_connected": [AULAS[0]]})
    log("La laptop se 'cuelga': deja de latir sin apagarse. Esperando la alarma (unos 4-5 min)...")
    ok, segundos = env.wait_alarm(alarma, "ALARM", 600)
    log(f"Alarma {alarma}: {'ALARM' if ok else 'sin cambio'} a los {segundos:.0f} s.")
    print(f"""
Capturas:
  c09_alarmas.png           CloudWatch > Alarms > All alarms ({alarma} en "In alarm")
La laptop sigue 'caída' hasta:  python cloud/demo_salon.py limpiar""")


def cmd_limpiar(env, args):
    borrados, kwargs = 0, {"FilterExpression": Attr("student_id").begins_with("demo-"),
                           "ProjectionExpression": "room_id, student_id"}
    with env.attendance.batch_writer() as batch:
        while True:
            page = env.attendance.scan(**kwargs)
            for item in page["Items"]:
                batch.delete_item(Key={"room_id": item["room_id"], "student_id": item["student_id"]})
                borrados += 1
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    log(f"Alumnos de la demo borrados de DynamoDB: {borrados}")

    env.request("POST", "/v1/heartbeat", {"station_id": ESTACION, "status": "stopping"})
    env.session.resource("dynamodb").Table(env.out["StationsTableName"]).delete_item(Key={"station_id": ESTACION})
    log(f"Laptop '{ESTACION}' retirada")

    retirados = 0
    for _ in range(10):
        msgs = env.sqs.receive_message(QueueUrl=env.out["ScanDLQUrl"], MaxNumberOfMessages=10,
                                       WaitTimeSeconds=2, VisibilityTimeout=5).get("Messages", [])
        if not msgs:
            break
        for m in msgs:
            if json.loads(m["Body"]).get("student_id", "").startswith("demo-"):
                env.sqs.delete_message(QueueUrl=env.out["ScanDLQUrl"], ReceiptHandle=m["ReceiptHandle"])
                retirados += 1
    log(f"Mensajes de la demo retirados de la DLQ: {retirados}. Las alarmas vuelven a OK en unos minutos.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("salon")
    p.add_argument("--oleadas", default="1,5,10", help="salones por oleada (40 alumnos cada uno)")
    p.add_argument("--pausa", type=int, default=90, help="segundos entre oleadas")
    p.set_defaults(func=cmd_salon)
    sub.add_parser("veneno").set_defaults(func=cmd_veneno)
    sub.add_parser("laptop-caida").set_defaults(func=cmd_laptop_caida)
    sub.add_parser("limpiar").set_defaults(func=cmd_limpiar)
    args = parser.parse_args()
    args.func(Env(), args)


if __name__ == "__main__":
    main()

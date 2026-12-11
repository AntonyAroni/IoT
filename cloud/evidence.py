"""
Descarga las evidencias gráficas de CloudWatch como PNG (los genera AWS: GetMetricWidgetImage).

    python cloud/evidence.py --start 19:50 --end 20:30 [--date 2026-12-10] [--only 03_latencia]

Horas en hora de Lima (UTC-5); por defecto, del día de hoy. Normalmente no hace falta llamarlo:
cloud/informe.py lo usa con la ventana exacta de la última batería de pruebas.
"""
import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3

CLOUD_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CLOUD_DIR))
import deploy  # noqa: E402

LIMA = timezone(timedelta(hours=-5))


def widgets(out, region):
    q = out["ScanQueueUrl"].rsplit("/", 1)[-1]
    dlq = out["ScanDLQUrl"].rsplit("/", 1)[-1]
    proc, ing = out["ProcessorFunctionName"], out["IngestFunctionName"]
    acct = out["AlertTopicArn"].split(":")[4]
    alarm = lambda name: f"arn:aws:cloudwatch:{region}:{acct}:alarm:{name}"
    return {
        "01_instancias_lambda": {
            "title": "Instancias de Lambda en paralelo (escalado horizontal)",
            "metrics": [["AWS/Lambda", "ConcurrentExecutions", "FunctionName", proc, {"label": "Procesador", "stat": "Maximum"}],
                        ["AWS/Lambda", "ConcurrentExecutions", "FunctionName", ing, {"label": "Ingesta", "stat": "Maximum"}]],
        },
        "02_escaneos_procesados": {
            "title": "Escaneos por minuto: encolados, procesados y procesados tras reintento",
            "metrics": [["AWS/SQS", "NumberOfMessagesSent", "QueueName", q, {"label": "Encolados", "stat": "Sum"}],
                        ["IPS/Cloud", "ScansProcessed", {"label": "Procesados", "stat": "Sum"}],
                        ["IPS/Cloud", "ScansRetried", {"label": "Procesados tras reintento (caos)", "stat": "Sum"}]],
        },
        "03_latencia": {
            "title": "Latencia API -> asistencia guardada (ms)",
            "metrics": [["IPS/Cloud", "EndToEndLatency", {"label": "p50", "stat": "p50"}],
                        ["IPS/Cloud", "EndToEndLatency", {"label": "p95", "stat": "p95"}]],
        },
        "04_dlq_alarma": {
            "title": "Mensajes en la DLQ y alarma",
            "metrics": [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", dlq, {"label": "Mensajes en DLQ", "stat": "Maximum"}]],
            "annotations": {"horizontal": [{"value": 1, "label": "Umbral de la alarma (>= 1)", "color": "#d62728"}]},
        },
        "05_laptop_caida_alarma": {
            "title": "Laptops sin latido y alarma",
            "metrics": [["IPS/Cloud", "StationsDown", {"label": "Laptops caídas", "stat": "Maximum"}]],
            "annotations": {"horizontal": [{"value": 1, "label": "Umbral de la alarma (>= 1)", "color": "#d62728"}]},
        },
        "06_errores_y_limitacion": {
            "title": "Errores de Lambda y ejecuciones limitadas (throttling)",
            "metrics": [["AWS/Lambda", "Errors", "FunctionName", proc, {"label": "Errores procesador", "stat": "Sum"}],
                        ["AWS/Lambda", "Errors", "FunctionName", ing, {"label": "Errores ingesta", "stat": "Sum"}],
                        ["AWS/Lambda", "Throttles", "FunctionName", proc, {"label": "Limitadas", "stat": "Sum"}]],
        },
    }


FIGURAS = CLOUD_DIR.parent / "docs" / "informe_nube" / "figuras"


def download(start, end, folder=FIGURAS, only=None):
    """Descarga las gráficas entre dos datetime con zona horaria. Devuelve los nombres generados."""
    env = deploy.read_env_file()
    session = boto3.Session(region_name=env["IPS_CLOUD_REGION"])
    out = deploy.outputs_of(session.client("cloudformation"), env["IPS_CLOUD_STACK"])
    cw = session.client("cloudwatch")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name, spec in widgets(out, env["IPS_CLOUD_REGION"]).items():
        if only and name not in only:
            continue
        body = {"width": 1000, "height": 400, "period": 60, "timezone": "-0500",
                "start": start.isoformat(), "end": end.isoformat(), "view": "timeSeries", "stacked": False, **spec}
        png = cw.get_metric_widget_image(MetricWidget=json.dumps(body), OutputFormat="png")["MetricWidgetImage"]
        (folder / f"{name}.png").write_bytes(png)
        print(f"  {name}.png  {len(png) // 1024} KB")
        made.append(name)
    return made


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", required=True, help="HH:MM hora de Lima")
    parser.add_argument("--end", required=True)
    parser.add_argument("--date", default=None, help="AAAA-MM-DD (por defecto, hoy en Lima)")
    parser.add_argument("--out", default=str(FIGURAS))
    parser.add_argument("--only", nargs="*", help="nombres de gráficas a generar (por defecto, todas)")
    args = parser.parse_args()
    day = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else datetime.now(LIMA).date()
    to_dt = lambda hm: datetime.combine(day, datetime.strptime(hm, "%H:%M").time(), LIMA)
    download(to_dt(args.start), to_dt(args.end), args.out, args.only)


if __name__ == "__main__":
    main()

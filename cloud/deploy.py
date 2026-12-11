"""
Despliegue de la réplica en la nube, todo con CloudFormation (sin AWS CLI: usa boto3).

    python cloud/deploy.py deploy [--email tu@correo] [--replica]   crea o actualiza
    python cloud/deploy.py status                                   salidas, alarmas y colas
    python cloud/deploy.py set --chaos 0.3                          cambia parámetros (pruebas)
    python cloud/deploy.py destroy [--purge-data]                   borra todo

Credenciales: las de AWS Academy Learner Lab (AWS Details -> AWS CLI: Show) copiadas en
%USERPROFILE%\\.aws\\credentials, perfil [default]. Caducan al terminar la sesión del lab (4 h):
si da ExpiredToken, vuelve a copiarlas.

Al terminar escribe cloud/.cloud.env (no se sube a git) con la URL de la API y la clave.
"""
import argparse
import hashlib
import io
import json
import secrets
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

CLOUD_DIR = Path(__file__).resolve().parent
ROOT = CLOUD_DIR.parent
ENV_FILE = CLOUD_DIR / ".cloud.env"
BUILD_DIR = CLOUD_DIR / "build"
DEFAULT_STACK = "ips-cloud"
DEFAULT_REGION = "us-east-1"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------- utilidades

def read_env_file() -> dict:
    values = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def write_env_file(values: dict) -> None:
    lines = ["# Generado por cloud/deploy.py. NO subir a git: contiene la clave de la API."]
    lines += [f"{k}={v}" for k, v in values.items()]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def session(region: str):
    s = boto3.Session(region_name=region)
    try:
        identity = s.client("sts").get_caller_identity()
    except (NoCredentialsError, ClientError) as error:
        sys.exit(
            f"Sin credenciales de AWS válidas ({error}).\n"
            "En Learner Lab: Start Lab -> AWS Details -> AWS CLI: Show, y copia el bloque en\n"
            "  %USERPROFILE%\\.aws\\credentials   (perfil [default])"
        )
    print(f"Cuenta {identity['Account']} | {identity['Arn'].split('/')[-1]} | región {region}")
    return s


def stack_exists(cf, name) -> dict:
    try:
        stack = cf.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as error:
        if "does not exist" in str(error):
            return {}
        raise
    return {} if stack["StackStatus"] == "DELETE_COMPLETE" else stack


def outputs_of(cf, name) -> dict:
    stack = stack_exists(cf, name)
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def wait_stack(cf, name, since: float) -> str:
    """Espera a que termine la operación e imprime los eventos (con el motivo de los fallos)."""
    seen = set()
    while True:
        try:
            events = cf.describe_stack_events(StackName=name)["StackEvents"]
        except ClientError:
            events = []
        for event in reversed(events):
            if event["EventId"] in seen or event["Timestamp"].timestamp() < since - 5:
                continue
            seen.add(event["EventId"])
            reason = f" -> {event['ResourceStatusReason']}" if "FAILED" in event["ResourceStatus"] and event.get("ResourceStatusReason") else ""
            print(f"  {event['Timestamp']:%H:%M:%S} {event['ResourceStatus']:<22} {event['LogicalResourceId']}{reason}")
        stack = stack_exists(cf, name)
        status = stack.get("StackStatus", "DELETE_COMPLETE")
        if not status.endswith("_IN_PROGRESS"):
            return status
        time.sleep(5)


def apply_stack(cf, name, template_path=None, parameters=None, use_previous_template=False) -> str:
    """Crea o actualiza el stack. `parameters`: dict, o lista ya en formato de la API."""
    if isinstance(parameters, dict):
        parameters = [{"ParameterKey": k, "ParameterValue": str(v)} for k, v in parameters.items()]
    kwargs = {"StackName": name, "Parameters": parameters or [],
              "Tags": [{"Key": "proyecto", "Value": "ips-epcc"}]}
    if use_previous_template:
        kwargs["UsePreviousTemplate"] = True
    else:
        kwargs["TemplateBody"] = Path(template_path).read_text(encoding="utf-8")
    since = time.time()
    existing = stack_exists(cf, name)
    if existing.get("StackStatus") == "ROLLBACK_COMPLETE":
        print(f"El stack {name} quedó en ROLLBACK_COMPLETE tras un primer intento fallido; se borra y se recrea.")
        cf.delete_stack(StackName=name)
        wait_stack(cf, name, since)
        existing = {}
    try:
        if existing:
            print(f"Actualizando {name}...")
            cf.update_stack(**kwargs)
        else:
            print(f"Creando {name}...")
            cf.create_stack(OnFailure="ROLLBACK", **kwargs)
    except ClientError as error:
        if "No updates are to be performed" in str(error):
            print(f"{name}: sin cambios.")
            return existing["StackStatus"]
        raise
    status = wait_stack(cf, name, since)
    if status not in ("CREATE_COMPLETE", "UPDATE_COMPLETE"):
        sys.exit(f"{name} terminó en {status}. Revisa el motivo de los eventos FAILED de arriba.")
    print(f"{name}: {status}")
    return status


def build_package() -> tuple:
    """Zip determinista (mismas fechas) con backend/ y cloud_lambdas/: solo cambia si cambia el código."""
    files = []
    for folder in ("domain", "repositories", "services"):
        files += sorted((ROOT / "backend" / folder).glob("*.py"))
    files.append(ROOT / "backend" / "config.py")
    lambda_files = sorted((CLOUD_DIR / "cloud_lambdas").glob("*.py"))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        def add(path: Path, arcname: str):
            info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
        # backend/ no tiene __init__.py (paquete implícito); se añade uno vacío en el zip.
        zf.writestr(zipfile.ZipInfo("backend/__init__.py", date_time=(2026, 1, 1, 0, 0, 0)), "")
        for path in files:
            add(path, path.relative_to(ROOT).as_posix())
        for path in lambda_files:
            add(path, f"cloud_lambdas/{path.name}")
    data = buffer.getvalue()
    digest = hashlib.sha256(data).hexdigest()[:16]
    BUILD_DIR.mkdir(exist_ok=True)
    (BUILD_DIR / f"lambda-{digest}.zip").write_bytes(data)
    return data, digest


def api_request(url, api_key, method="GET", path="", body=None):
    request = urllib.request.Request(
        f"{url}{path}", data=body, method=method,
        headers={"X-Api-Key": api_key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def current_parameters(cf, name) -> dict:
    stack = stack_exists(cf, name)
    return {p["ParameterKey"]: p.get("ParameterValue") for p in stack.get("Parameters", [])}


def update_parameters(s, stack, changes: dict) -> None:
    """Cambia solo algunos parámetros, conservando la plantilla y el resto (usado por prove.py)."""
    cf = s.client("cloudformation")
    params = []
    for key in current_parameters(cf, stack):
        if key in changes:
            params.append({"ParameterKey": key, "ParameterValue": str(changes[key])})
        else:
            params.append({"ParameterKey": key, "UsePreviousValue": True})
    apply_stack(cf, stack, parameters=params, use_previous_template=True)


# ---------------------------------------------------------------------- comandos

def cmd_deploy(args):
    s = session(args.region)
    cf = s.client("cloudformation")

    apply_stack(cf, f"{args.stack}-bootstrap", CLOUD_DIR / "bootstrap.yaml")
    artifacts = outputs_of(cf, f"{args.stack}-bootstrap")["ArtifactsBucketName"]

    data, digest = build_package()
    code_key = f"lambda/code-{digest}.zip"
    s.client("s3").put_object(Bucket=artifacts, Key=code_key, Body=data)
    print(f"Código subido: s3://{artifacts}/{code_key} ({len(data) / 1024:.0f} KB)")

    previous = current_parameters(cf, args.stack)
    env = read_env_file()
    api_key = env.get("IPS_CLOUD_API_KEY") or secrets.token_urlsafe(32)
    if previous and not env.get("IPS_CLOUD_API_KEY"):
        # Stack existente sin .cloud.env local: se recupera la clave de la configuración de la Lambda.
        fn = s.client("lambda").get_function_configuration(FunctionName=f"{args.stack}-api")
        api_key = fn["Environment"]["Variables"]["API_KEY"]

    limit = s.client("lambda").get_account_settings()["AccountLimit"]["ConcurrentExecutions"]
    processor_concurrency = args.processor_concurrency or min(20, max(2, limit // 2))
    print(f"Límite de concurrencia de Lambda de la cuenta: {limit} -> procesador hasta {processor_concurrency} instancias")

    params = {
        "ArtifactsBucket": artifacts,
        "CodeKey": code_key,
        "ApiKey": api_key,
        "AlertEmail": args.email if args.email is not None else previous.get("AlertEmail", ""),
        "EnableCrossRegionReplica": "true" if args.replica else previous.get("EnableCrossRegionReplica", "false"),
        "ProcessorMaxConcurrency": processor_concurrency,
        "ChaosFailureRate": "0",
    }
    apply_stack(cf, args.stack, CLOUD_DIR / "template.yaml", params)
    out = outputs_of(cf, args.stack)
    url = out["ApiUrl"]

    write_env_file({
        "IPS_CLOUD_URL": url,
        "IPS_CLOUD_API_KEY": api_key,
        "IPS_CLOUD_STACK": args.stack,
        "IPS_CLOUD_REGION": args.region,
    })

    status, _ = api_request(url, api_key, path="/v1/backups/radio-map")
    if status == 404:
        body = (ROOT / "data" / "radio_map_real.json").read_bytes()
        status, resp = api_request(url, api_key, "PUT", "/v1/backups/radio-map", body)
        print(f"Radio-mapa inicial (data/radio_map_real.json) cargado: HTTP {status} {resp.decode()[:120]}")
    status, resp = api_request(url, api_key, path="/v1/health")
    print(f"\nGET /v1/health -> {status} {resp.decode()[:200]}")
    print(f"\nAPI:      {url}")
    print(f"Tablero:  {out['DashboardUrl']}")
    print(f"Clave y URL guardadas en {ENV_FILE}")
    if params["AlertEmail"]:
        print(f"Confirma la suscripción en el correo que AWS envió a {params['AlertEmail']}.")


def cmd_status(args):
    s = session(args.region)
    cf = s.client("cloudformation")
    stack = stack_exists(cf, args.stack)
    if not stack:
        sys.exit(f"No existe el stack {args.stack}.")
    out = outputs_of(cf, args.stack)
    print(f"Stack {args.stack}: {stack['StackStatus']}")
    for key, value in out.items():
        print(f"  {key:<24} {value}")
    sqs = s.client("sqs")
    for label, key in (("Cola", "ScanQueueUrl"), ("DLQ", "ScanDLQUrl")):
        attrs = sqs.get_queue_attributes(QueueUrl=out[key], AttributeNames=["ApproximateNumberOfMessages"])
        print(f"  {label:<24} {attrs['Attributes']['ApproximateNumberOfMessages']} mensajes")
    alarms = s.client("cloudwatch").describe_alarms(AlarmNamePrefix=args.stack)["MetricAlarms"]
    for alarm in alarms:
        print(f"  alarma {alarm['AlarmName']:<40} {alarm['StateValue']}")
    pitr = s.client("dynamodb").describe_continuous_backups(TableName=out["AttendanceTableName"])
    desc = pitr["ContinuousBackupsDescription"]["PointInTimeRecoveryDescription"]
    print(f"  PITR asistencia          {desc['PointInTimeRecoveryStatus']} (desde {desc.get('EarliestRestorableDateTime')})")


def cmd_set(args):
    s = session(args.region)
    changes = {}
    if args.chaos is not None:
        changes["ChaosFailureRate"] = args.chaos
    if args.email is not None:
        changes["AlertEmail"] = args.email
    if args.replica is not None:
        changes["EnableCrossRegionReplica"] = args.replica
    if not changes:
        sys.exit("Nada que cambiar.")
    update_parameters(s, args.stack, changes)


def _empty_bucket(s3, bucket):
    paginator = s3.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket):
        objects = [{"Key": v["Key"], "VersionId": v["VersionId"]}
                   for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
        if objects:
            s3.delete_objects(Bucket=bucket, Delete={"Objects": objects})


def cmd_destroy(args):
    s = session(args.region)
    cf = s.client("cloudformation")
    out = outputs_of(cf, args.stack)
    if out:
        since = time.time()
        cf.delete_stack(StackName=args.stack)
        print(f"Borrando {args.stack}... (el bucket de datos y la tabla de asistencia se conservan)")
        wait_stack(cf, args.stack, since)
    if args.purge_data and out:
        s3, dynamo = s.client("s3"), s.client("dynamodb")
        try:
            _empty_bucket(s3, out["DataBucketName"])
            s3.delete_bucket(Bucket=out["DataBucketName"])
            print(f"Bucket {out['DataBucketName']} borrado.")
        except ClientError as error:
            print(f"Bucket: {error}")
        try:
            table = out["AttendanceTableName"]
            replicas = dynamo.describe_table(TableName=table)["Table"].get("Replicas", [])
            for replica in replicas:
                if replica["RegionName"] != args.region:
                    dynamo.update_table(TableName=table, ReplicaUpdates=[{"Delete": {"RegionName": replica["RegionName"]}}])
                    print(f"Réplica en {replica['RegionName']} en borrado; espera y repite destroy --purge-data si falla.")
                    time.sleep(30)
            dynamo.delete_table(TableName=table)
            print(f"Tabla {table} borrada.")
        except ClientError as error:
            print(f"Tabla: {error}")
    boot = outputs_of(cf, f"{args.stack}-bootstrap")
    if boot:
        _empty_bucket(s.client("s3"), boot["ArtifactsBucketName"])
        since = time.time()
        cf.delete_stack(StackName=f"{args.stack}-bootstrap")
        wait_stack(cf, f"{args.stack}-bootstrap", since)
    print("Listo.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stack", default=read_env_file().get("IPS_CLOUD_STACK", DEFAULT_STACK))
    parser.add_argument("--region", default=read_env_file().get("IPS_CLOUD_REGION", DEFAULT_REGION))
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("deploy")
    p.add_argument("--email", default=None, help="correo para las alarmas")
    p.add_argument("--replica", action="store_true", help="réplica de la asistencia en la otra región")
    p.add_argument("--processor-concurrency", type=int, default=None)
    p.set_defaults(func=cmd_deploy)

    sub.add_parser("status").set_defaults(func=cmd_status)

    p = sub.add_parser("set")
    p.add_argument("--chaos", default=None)
    p.add_argument("--email", default=None)
    p.add_argument("--replica", choices=["true", "false"], default=None)
    p.set_defaults(func=cmd_set)

    p = sub.add_parser("destroy")
    p.add_argument("--purge-data", action="store_true")
    p.set_defaults(func=cmd_destroy)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

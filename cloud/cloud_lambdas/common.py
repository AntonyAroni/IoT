"""
Utilidades compartidas por las Lambdas: autenticación, respuestas HTTP, validación y métricas.

Las métricas se publican con Embedded Metric Format (EMF): una línea JSON en el log que
CloudWatch convierte en métrica. No hace falta permiso de `cloudwatch:PutMetricData` ni una
llamada extra por invocación.
"""
import base64
import hmac
import json
import os
import re
import time
from decimal import Decimal
from typing import Any, Dict, Iterable, Optional

IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# SQS acepta en el id de deduplicación alfanuméricos y puntuación, hasta 128 caracteres.
SCAN_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "IPS/Cloud")


def is_identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(IDENTIFIER.match(value))


def response(status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", **(headers or {})},
        "body": json.dumps(body, ensure_ascii=False, default=_json_default),
    }


def raw_body(event: dict) -> bytes:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode("utf-8")


def json_body(event: dict) -> Any:
    data = raw_body(event)
    return json.loads(data.decode("utf-8")) if data else None


def authorized(event: dict) -> bool:
    """Cabecera X-Api-Key contra la clave del despliegue, en tiempo constante."""
    expected = os.environ.get("API_KEY", "")
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    received = headers.get("x-api-key", "")
    return bool(expected) and hmac.compare_digest(expected.encode(), received.encode())


def to_dynamo(value: Any) -> Any:
    """DynamoDB no acepta float: se convierten a Decimal (recursivo)."""
    if isinstance(value, float):
        return Decimal(str(round(value, 6)))
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_dynamo(v) for v in value]
    return value


def from_dynamo(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamo(v) for v in value]
    return value


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return from_dynamo(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"No serializable: {type(value).__name__}")


def emit_metrics(metrics: Dict[str, float], units: Dict[str, str], dimensions: Optional[Dict[str, str]] = None,
                 values: Optional[Dict[str, Iterable[float]]] = None) -> None:
    """
    Escribe una línea EMF. `metrics` son valores únicos; `values`, listas de muestras (por
    ejemplo la latencia de cada escaneo del lote), que CloudWatch agrega como estadística.
    """
    dimensions = dimensions or {}
    payload: Dict[str, Any] = {**dimensions, **metrics}
    for name, samples in (values or {}).items():
        payload[name] = list(samples)
    names = list(metrics) + list(values or {})
    payload["_aws"] = {
        "Timestamp": int(time.time() * 1000),
        "CloudWatchMetrics": [{
            "Namespace": METRIC_NAMESPACE,
            "Dimensions": [list(dimensions)] if dimensions else [[]],
            "Metrics": [{"Name": n, "Unit": units.get(n, "None")} for n in names],
        }],
    }
    print(json.dumps(payload))

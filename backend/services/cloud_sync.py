"""
Sincronización de la laptop con la réplica en la nube.

Qué hace
--------
1. **Reenvía cada escaneo** que procesa la laptop a `POST /v1/scans`. La nube ejecuta el mismo
   motor (piso, WKNN y máquina de asistencia) y guarda la asistencia en DynamoDB: si la laptop se
   pierde, la asistencia del día ya está en la nube.
2. **Latido** cada `heartbeat_seconds` a `POST /v1/heartbeat`. Si deja de llegar, una alarma de
   CloudWatch avisa por correo (protocolo de emergencia en `docs/TOLERANCIA_Y_ESCALABILIDAD.md`).
   Al apagar el servidor con Ctrl+C se envía `status: stopping`, para no alarmar por un apagado
   normal.
3. **Respaldo** del radio-mapa (cuando cambia) y de la asistencia (cada pocos minutos, si cambió)
   en S3 con versiones, vía `PUT /v1/backups/{nombre}`.

Tolerancia a cortes de internet (store-and-forward)
---------------------------------------------------
El manejador del WebSocket no espera a la red: `enqueue_scan` deja el escaneo en una cola en
memoria y vuelve. Un hilo aparte lo pasa a un **outbox en SQLite** y desde ahí lo envía en lotes.
Un escaneo solo se borra del outbox cuando la nube responde 202, así que un corte de internet,
un reinicio de la laptop o un 5xx de la nube no pierden datos: se reintenta con espera exponencial
y se reenvía todo al volver. La nube es idempotente (`scan_id`), de modo que un reenvío duplicado
no cuenta dos veces.

Lo único que se puede perder es lo que está en la cola en memoria si el proceso muere de golpe,
que es menos de un segundo de escaneos.
"""
import hashlib
import json
import logging
import os
import queue
import random
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from ..config import CloudConfig

logger = logging.getLogger("ips.cloud_sync")

# (método, url, cuerpo, cabeceras, timeout) -> (código HTTP, cuerpo). Un error de red se propaga
# como excepción. Inyectable para las pruebas.
Transport = Callable[[str, str, Optional[bytes], Dict[str, str], float], Tuple[int, bytes]]

BACKUP_NAMES = ("radio-map", "attendance-log")


def urllib_transport(method: str, url: str, body: Optional[bytes],
                     headers: Dict[str, str], timeout: float) -> Tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class CloudOutbox:
    """Cola persistente de escaneos pendientes de enviar, más unos pocos valores de estado."""

    def __init__(self, path: str, max_rows: int):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.max_rows = max_rows
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        with self._lock:
            if path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS outbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " payload TEXT NOT NULL,"
                " created_at REAL NOT NULL)"
            )
            self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")

    def add_many(self, payloads: List[dict]) -> int:
        """Encola los escaneos; devuelve cuántos de los más viejos se descartaron por el tope."""
        if not payloads:
            return 0
        now = time.time()
        rows = [(json.dumps(p, ensure_ascii=False), now) for p in payloads]
        with self._lock:
            self._conn.execute("BEGIN")
            self._conn.executemany("INSERT INTO outbox (payload, created_at) VALUES (?, ?)", rows)
            (count,) = self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()
            dropped = max(0, count - self.max_rows)
            if dropped:
                self._conn.execute(
                    "DELETE FROM outbox WHERE id IN (SELECT id FROM outbox ORDER BY id LIMIT ?)",
                    (dropped,),
                )
            self._conn.execute("COMMIT")
        return dropped

    def peek(self, limit: int) -> List[Tuple[int, dict]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, payload FROM outbox ORDER BY id LIMIT ?", (limit,)
            ).fetchall()
        return [(row_id, json.loads(payload)) for row_id, payload in rows]

    def remove(self, ids: List[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._conn.executemany("DELETE FROM outbox WHERE id = ?", [(i,) for i in ids])

    def pending(self) -> int:
        with self._lock:
            (count,) = self._conn.execute("SELECT COUNT(*) FROM outbox").fetchone()
        return count

    def get_meta(self, key: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class CloudSync:
    """Outbox de escaneos, latido y respaldos hacia la API de la nube. Inerte si no hay URL."""

    TICK_SECONDS = 0.5
    MAX_BATCHES_PER_TICK = 20

    def __init__(
        self,
        cfg: CloudConfig,
        radio_map_path: Optional[str] = None,
        attendance_path: Optional[str] = None,
        status_provider: Optional[Callable[[], dict]] = None,
        transport: Optional[Transport] = None,
        clock: Callable[[], float] = time.time,
    ):
        self.cfg = cfg
        self.enabled = cfg.enabled
        self.backup_paths = {"radio-map": radio_map_path, "attendance-log": attendance_path}
        self._status_provider = status_provider or (lambda: {})
        self._transport = transport or urllib_transport
        self._clock = clock
        self._pending: "queue.Queue[dict]" = queue.Queue()
        self._outbox = CloudOutbox(cfg.outbox_file, cfg.max_outbox_rows) if self.enabled else None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._backoff = 0.0
        self._next_attempt_at = 0.0
        self._next_heartbeat_at = 0.0
        self._next_backup_check_at = {"radio-map": 0.0, "attendance-log": 0.0}

        self.stats = {
            "sent": 0,               # escaneos aceptados por la nube
            "rejected": 0,           # escaneos que la nube rechazó por inválidos (no se reintentan)
            "dropped": 0,            # descartados por el tope del outbox
            "failed_attempts": 0,    # envíos fallidos (red, 5xx, 429, credencial)
            "last_error": None,
            "last_success_at": None,
            "last_heartbeat_ok_at": None,
            "backups": {},
        }

    # ------------------------------------------------------------------ API pública

    def enqueue_scan(self, scan: dict) -> None:
        """Encola un escaneo para la nube sin bloquear al llamante."""
        if not self.enabled:
            return
        scan = dict(scan)
        scan.setdefault("source", f"laptop:{self.cfg.station_id}")
        if "scan_id" not in scan:
            millis = int(float(scan.get("timestamp", self._clock())) * 1000)
            scan["scan_id"] = f"{self.cfg.station_id}-{scan.get('student_id', 'x')}-{millis}"
        self._pending.put(scan)

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="cloud-sync", daemon=True)
        self._thread.start()
        logger.info(
            f"Réplica en la nube ACTIVA: {self.cfg.url} (estación '{self.cfg.station_id}', "
            f"{self._outbox.pending()} escaneos pendientes en el outbox)"
        )

    def stop(self, timeout: float = 5.0) -> None:
        """Apagado ordenado: guarda lo pendiente, intenta vaciar el outbox y avisa a la nube."""
        if not self.enabled:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            self._thread = None
        self._persist_pending()
        now = self._clock()
        self._next_attempt_at = 0.0
        self._drain(now)
        self._send_heartbeat("stopping")
        pending = self._outbox.pending()
        if pending:
            logger.warning(f"Quedan {pending} escaneos en el outbox: se enviarán al volver a arrancar.")
        self._outbox.close()

    def status(self) -> dict:
        if not self.enabled:
            return {"enabled": False}
        return {
            "enabled": True,
            "url": self.cfg.url,
            "station_id": self.cfg.station_id,
            "outbox_pending": self._outbox.pending() + self._pending.qsize(),
            **{k: v for k, v in self.stats.items()},
        }

    # ------------------------------------------------------------------ bucle

    def _run(self) -> None:
        while not self._stop.wait(self.TICK_SECONDS):
            try:
                self.run_once()
            except Exception as error:  # el hilo no debe morir por un fallo puntual
                logger.exception(f"Fallo en la sincronización con la nube: {error}")

    def run_once(self) -> None:
        """Un paso del bucle. Público para poder probarlo sin hilos."""
        if not self.enabled:
            return
        now = self._clock()
        self._persist_pending()
        if now >= self._next_heartbeat_at:
            self._next_heartbeat_at = now + self.cfg.heartbeat_seconds
            self._send_heartbeat("up")
        for name, period in (("radio-map", self.cfg.radio_map_check_seconds),
                             ("attendance-log", self.cfg.attendance_backup_seconds)):
            if now >= self._next_backup_check_at[name]:
                self._next_backup_check_at[name] = now + period
                self._backup_if_changed(name)
        self._drain(now)

    def _persist_pending(self) -> None:
        batch = []
        while True:
            try:
                batch.append(self._pending.get_nowait())
            except queue.Empty:
                break
        if batch:
            dropped = self._outbox.add_many(batch)
            if dropped:
                self.stats["dropped"] += dropped
                logger.warning(f"Outbox lleno: se descartaron los {dropped} escaneos más viejos.")

    def _drain(self, now: float) -> None:
        if now < self._next_attempt_at:
            return
        for _ in range(self.MAX_BATCHES_PER_TICK):
            rows = self._outbox.peek(self.cfg.batch_size)
            if not rows:
                return
            ok = self._post_scans([payload for _, payload in rows])
            if not ok:
                self._schedule_retry(now)
                return
            self._outbox.remove([row_id for row_id, _ in rows])
            self._backoff = 0.0
            self._next_attempt_at = 0.0

    # ------------------------------------------------------------------ HTTP

    def _request(self, method: str, path: str, body: Optional[bytes]) -> Tuple[int, Optional[dict]]:
        """Devuelve (código, json). Código 0 = sin conexión."""
        headers = {"Content-Type": "application/json", "X-Api-Key": self.cfg.api_key}
        try:
            status, raw = self._transport(
                method, f"{self.cfg.url}{path}", body, headers, self.cfg.request_timeout_seconds
            )
        except Exception as error:
            self.stats["last_error"] = f"sin conexión: {error}"
            return 0, None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            data = None
        if status >= 400:
            self.stats["last_error"] = f"HTTP {status}: {data}"
        return status, data

    def _post_scans(self, scans: List[dict]) -> bool:
        """True si el lote puede salir del outbox (aceptado, o rechazado por inválido)."""
        body = json.dumps({"scans": scans}, ensure_ascii=False).encode("utf-8")
        status, data = self._request("POST", "/v1/scans", body)
        if status == 202:
            rejected = len((data or {}).get("rejected", []))
            self.stats["sent"] += len(scans) - rejected
            self.stats["rejected"] += rejected
            self.stats["last_success_at"] = self._clock()
            if rejected:
                logger.warning(f"La nube rechazó {rejected} escaneos inválidos: {data.get('rejected')}")
            return True
        if status == 400:
            # Datos inválidos: reintentarlos no los arregla y bloquearían el outbox para siempre.
            self.stats["rejected"] += len(scans)
            logger.error(f"La nube rechazó un lote de {len(scans)} escaneos: {data}")
            return True
        # 0 (sin red), 401/403 (credencial), 429 (limitación) o 5xx: se conservan y se reintenta.
        self.stats["failed_attempts"] += 1
        return False

    def _schedule_retry(self, now: float) -> None:
        self._backoff = min(self.cfg.max_backoff_seconds, max(1.0, self._backoff * 2))
        jitter = random.uniform(0, self._backoff * 0.2)
        self._next_attempt_at = now + self._backoff + jitter
        logger.warning(
            f"Nube no disponible ({self.stats['last_error']}). Reintento en {self._backoff:.0f} s; "
            f"{self._outbox.pending()} escaneos esperan en el outbox."
        )

    def _send_heartbeat(self, status: str) -> None:
        try:
            extra = self._status_provider() or {}
        except Exception:
            extra = {}
        payload = {
            "station_id": self.cfg.station_id,
            "status": status,
            "outbox_pending": self._outbox.pending(),
            "scans_sent": self.stats["sent"],
            **extra,
        }
        code, _ = self._request("POST", "/v1/heartbeat", json.dumps(payload).encode("utf-8"))
        if code == 200:
            self.stats["last_heartbeat_ok_at"] = self._clock()

    def _backup_if_changed(self, name: str) -> None:
        path = self.backup_paths.get(name)
        if not path or not os.path.exists(path):
            return
        with open(path, "rb") as f:
            content = f.read()
        digest = hashlib.sha256(content).hexdigest()
        if self._outbox.get_meta(f"backup:{name}") == digest:
            return
        try:
            json.loads(content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            # A medio escribir o corrupto: no se sube; se reintenta en la próxima comprobación.
            return
        code, data = self._request("PUT", f"/v1/backups/{name}", content)
        if code == 200:
            self._outbox.set_meta(f"backup:{name}", digest)
            self.stats["backups"][name] = {
                "version_id": (data or {}).get("version_id"),
                "at": self._clock(),
            }
            logger.info(f"Respaldo '{name}' subido a la nube (versión {(data or {}).get('version_id')}).")

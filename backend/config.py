"""
Módulo de Configuración Central del Sistema IPS y Asistencia IoT.
Define hiperparámetros para WKNN, umbrales de proximidad de radiofrecuencia y ajustes de red.

Las rutas de datos se resuelven contra la raíz del proyecto, no contra el directorio de trabajo:
arrancar el servidor desde otro directorio cargaba silenciosamente 0 puntos de referencia y el
sistema aparentaba funcionar devolviendo siempre piso 1. Cada ruta admite además una variable de
entorno para despliegue.
"""
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

# backend/config.py -> backend/ -> raíz del proyecto
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_data_path(env_var: str, relative_path: str) -> str:
    """
    Resuelve una ruta de datos de forma independiente del directorio de trabajo.

    Prioridad: variable de entorno (si está definida) > ruta relativa a la raíz del proyecto.
    """
    override = os.environ.get(env_var)
    if override:
        return str(Path(override).expanduser().resolve())
    return str(PROJECT_ROOT / relative_path)


def _env_flag(env_var: str, default: bool = False) -> bool:
    """Interruptor booleano desde una variable de entorno ("1", "true", "si"...)."""
    value = os.environ.get(env_var)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


@dataclass(frozen=True)
class WKNNConfig:
    """
    Configuración para el algoritmo Weighted k-Nearest Neighbors.

    Elección de k
    -------------
    `k = 2` es el valor que minimiza el error medio (1.70 m frente a 2.03 m de k=3) y el RMSE
    en la validación LOOCV, y además acota mejor la cola del error, que es lo que importa para
    guiado paso a paso: percentil 90 de 2.74 m frente a 3.33 m. El valor anterior era 3, que
    contradecía sin explicación al "k=2 óptimo" que publicaba el propio reporte de validación.

    Salvedad: k=3 minimiza la *mediana* (1.82 m), es decir acierta más a menudo aunque falle
    peor cuando falla, y promediar más vecinos podría resultar más robusto frente al ruido real
    que el modelo sintético no reproduce. Si alguna vez se dispone de un radio-mapa de campo,
    conviene repetir el barrido antes de dar por buena esta elección.

    Reproducir: PYTHONPATH=. python calibration_tools/loocv_evaluator.py --seed 42 --repeats 30
    """
    k: int = 2
    epsilon: float = 1e-6
    default_absent_rssi: float = -105.0  # RSSI asignado cuando un AP no es detectado
    metric: str = "euclidean"  # 'euclidean' o 'manhattan'
    # Filtrado de Kalman sobre el RSSI, aplicado por sesión móvil en el manejador de WebSocket.
    # El interruptor existía pero no se consultaba en ninguna parte: el filtro se aplicaba
    # siempre. Ver `signal_filters.DEFAULT_PROCESS_NOISE` para la sintonización y su medición.
    enable_kalman_filter: bool = True

    # Selección adaptativa de k según la dispersión de los vecinos.
    #
    # Desactivada tras medirla. Con `k = 2`, `select_adaptive_k(min_k=2, max_k=k)` devuelve
    # siempre 2 y la función queda inerte. Y si se le da margen real (max_k = 4), el error
    # empeora: 2.22 m frente a 1.70 m con k fijo, y el percentil 90 pasa de 2.73 m a 3.49 m
    # (LOOCV, 20 repeticiones, semilla 42). La heurística amplía k justo cuando los vecinos
    # están dispersos, que es cuando incorporar puntos lejanos más distorsiona la estimación.
    #
    # Se conserva el interruptor y la implementación: con un radio-mapa de campo, donde la
    # densidad de puntos es irregular, la conclusión podría invertirse.
    enable_adaptive_k: bool = False

    # Ponderación por varianza al estilo Horus (Youssef & Agrawala, 2005): cada término de la
    # distancia se divide por la desviación estándar del BSSID medida en calibración, de modo
    # que un AP inestable pesa menos que uno estable. Requiere que el radio-mapa traiga
    # `rssi_std`; sin ese dato la opción no tiene efecto.
    use_std_weighting: bool = False
    min_std_dbm: float = 1.0  # Suelo de la desviación, para no dividir por valores diminutos

    # Comparación robusta a la diferencia entre teléfonos.
    #
    # La comparación original recorre la UNIÓN de redes e imputa `default_absent_rssi` a las que
    # falten en un lado. En campo (30/10) eso castigaba la antena, no la distancia: cada móvil se
    # pegaba a los puntos que calibró él mismo, y el centro de S303 (7 redes) perdía siempre
    # frente a un punto del pasadizo con 43, de modo que quien estaba dentro salía fuera.
    #
    # Con `common_aps_only` solo cuentan las redes que ven el móvil y el punto, y la distancia es
    # la media cuadrática (no la suma), para que un punto con más redes no salga más lejos por
    # tenerlas. La poca coincidencia se penaliza aparte con `coverage_penalty_db`.
    # Un punto que comparte menos de `min_common_aps` redes se descarta; si ninguno llega, se
    # vuelve a la comparación original.
    #
    # APAGADO por defecto: con los datos de campo no está demostrado que mejore. Dejando fuera
    # cada uno de los 13 puntos del radio-mapa real y usando su huella como escaneo, la unión da
    # 4,62 m de error medio y esta comparación 5,89 m (la mejor variante probada, con penalización
    # de cobertura de 30 dB, 5,05 m). Mejora mucho algunos puntos (S302_Door de 3,6 a 0,6 m) y
    # empeora otros (Hall_11 de 1,5 a 10,4 m). Esa prueba es débil, con 13 puntos de 3 móviles
    # separados 2-4 m, así que se deja disponible para medirla en campo: IPS_WKNN_COMMON_APS=1.
    # En la LOOCV sintética (un solo "móvil") no cambia nada: 1,72 m frente a 1,70 m.
    common_aps_only: bool = field(default_factory=lambda: _env_flag("IPS_WKNN_COMMON_APS"))
    min_common_aps: int = 3
    coverage_penalty_db: float = 10.0

    # Cada modelo de teléfono mide con un desfase casi constante (el mismo router: -60 dBm en
    # uno, -70 en otro). Se estima POR MÓVIL a lo largo de su sesión, como media móvil de la
    # diferencia con el punto más parecido, y se descuenta del escaneo antes de comparar.
    #
    # Estimarlo por punto, en cada comparación, costaba 0,2 m en la LOOCV sintética (1,89 m
    # frente a 1,70 m): no distingue un móvil que mide bajo de uno que está más lejos. A lo largo
    # de la sesión, en cambio, lo que persiste es el desfase del aparato.
    #
    # APAGADO por defecto: aún no se ha medido con escaneos reales de una sesión (el radio-mapa
    # solo trae huellas promediadas). Se activa con IPS_WKNN_DEVICE_OFFSET=1.
    device_offset_correction: bool = field(default_factory=lambda: _env_flag("IPS_WKNN_DEVICE_OFFSET"))
    device_offset_alpha: float = 0.1           # Peso de cada lectura nueva en la media móvil
    max_device_offset_dbm: float = 15.0        # Cota, para no absorber diferencias reales

    # Escaneos que no son una lectura nueva (prueba de campo del 06/11).
    #
    # Sin ubicación o sin permiso, Android entrega escaneos vacíos. El servidor los ubicaba en
    # el piso 1, en la posición por defecto, y contaban como "fuera del aula". Por debajo de
    # `min_scan_networks` redes el escaneo se descarta. Lo visto en campo eran escaneos con 0
    # redes; subirlo descartaría también escaneos pobres pero reales.
    #
    # Con la limitación de búsqueda Wi-Fi, Android repite el último escaneo hasta que vuelve a
    # escanear (cada 30-110 s en el Redmi de la prueba). La app lo reenvía cada 1,5 s y cada
    # copia contaba como una lectura: una sola estimación mala "duraba" un minuto y bastaba para
    # marcar una salida falsa, y una buena confirmaba la asistencia por triplicado. Con
    # `skip_repeated_scans`, un escaneo idéntico al anterior solo mantiene viva la sesión.
    min_scan_networks: int = 1
    skip_repeated_scans: bool = True

    # Una huella de calibración con menos redes no identifica el sitio y se rechaza. En campo, un
    # móvil sin permiso de ubicación subió dos veces Hall_10 con 0 redes y hubo que borrarlo a
    # mano. El punto más pobre válido de la prueba (RP_S303_Door_1) tenía 4; el mínimo se deja en
    # 1 porque las pruebas sintéticas calibran con una o dos redes.
    min_calibration_networks: int = 1


@dataclass(frozen=True)
class AttendanceConfig:
    """
    Umbrales de proximidad y permanencia para la confirmación de asistencia.

    Coherencia entre umbral de potencia y radio geométrico
    -----------------------------------------------------
    Ambos criterios describen el mismo hecho físico —"el alumno está dentro del aula"— y por
    tanto deben ser equivalentes bajo el modelo de propagación del propio proyecto,
    `RSSI = -40 - 25 * (d / 3)`:

        -50 dBm -> 1.20 m      -65 dBm -> 3.00 m
        -55 dBm -> 1.80 m      -70 dBm -> 3.60 m
        -60 dBm -> 2.40 m      -75 dBm -> 4.20 m

    El valor anterior de -55 dBm equivalía a 1.80 m del centro, es decir solo el 44.9% de la
    huella del aula (7 x 3 m). Nunca fue coherente con "dentro del aula"; pasaba inadvertido
    porque la condición de distancia lo cortocircuitaba con un `or`.

    Los valores actuales (-70 dBm ~ 3.60 m, radio 4.00 m) cubren el aula completa, incluido el
    pupitre de la esquina más lejana, que está a 3.81 m del centro. Verificado con
    `calibration_tools/threshold_tuner.py`: FAR 0.0% y FRR 0.0% con N=3 sobre 40 asistentes y
    40 peatones.
    """
    approaching_threshold_dbm: float = -70.0  # Alumno en radio de detección (zona informativa)
    classroom_threshold_dbm: float = -70.0    # Equivale a 3.60 m bajo el modelo log-distance
    confirmation_window_scans: int = 3        # Muestras continuas requeridas sobre el umbral
    window_timeout_seconds: float = 15.0      # Tiempo máximo entre lecturas consecutivas

    # Permanencia mínima exigida, en segundos, medida entre la primera y la última lectura de la
    # racha. Complementa al recuento de muestras: `confirmation_window_scans` controla CUÁNTAS
    # veces se ha visto al alumno y este parámetro CUÁNTO TIEMPO lleva dentro.
    #
    # El valor 0.0 lo desactiva y deja el criterio en solo el recuento, que es el comportamiento
    # histórico. Con un escaneo cada 1.5 s, N=3 cubre unos 4.5 segundos: basta para descartar a
    # quien *pasa* por delante de la puerta, pero no a quien *se detiene* a conversar en el
    # umbral. Para eso hay que exigir permanencia explícita (por ejemplo 300.0 para cinco
    # minutos), y entonces conviene subir también `window_timeout_seconds`, porque una racha se
    # rompe si dos lecturas consecutivas se separan más de ese intervalo.
    minimum_dwell_seconds: float = 0.0

    # Tiempo, en segundos, que un alumno ya confirmado debe pasar fuera del aula de forma
    # continuada para marcarlo como "Salió del aula". La asistencia registrada se conserva.
    # El margen absorbe lecturas sueltas mal ubicadas: con pocos puntos calibrados la posición
    # oscila, y una sola lectura fuera no significa que el alumno se haya ido. 0 lo desactiva.
    exit_grace_seconds: float = 60.0

    # Lecturas nuevas seguidas que exige cada cambio tras la confirmación. Un minuto de reloj no
    # basta: con escaneos lentos, un minuto puede ser una sola estimación mala. Salir exige
    # además del tiempo de gracia `exit_confirmation_scans` lecturas fuera, y regresar
    # `return_confirmation_scans` lecturas dentro, para cortar el vaivén Presente <-> Salió.
    exit_confirmation_scans: int = 3
    return_confirmation_scans: int = 2

    # Radios geométricos de decisión, en metros, medidos desde el centro del aula.
    # Antes estaban incrustados como literales en AttendanceTrackerService.
    classroom_radius_meters: float = 4.0      # Cubre el 100% de la huella del aula
    approaching_radius_meters: float = 9.0

    # Si el modelo del edificio da el rectángulo del aula (`Room.bounds`), "dentro" significa
    # dentro de sus paredes y no a menos de `classroom_radius_meters` del centro. El círculo de
    # 4 m no cubre el aula real de la EPCC (7,85 x 9,98 m): desde la puerta (y = 0) el centro
    # queda a 5 m y nadie sentado junto al pasadizo contaba como presente. El margen amplía el
    # rectángulo para absorber el error de posición; 0 lo ajusta a las paredes.
    room_bounds_margin_meters: float = 0.0


def _resolve_origins() -> List[str]:
    """
    Orígenes autorizados para peticiones cross-origin, desde `IPS_ALLOWED_ORIGINS`.

    Por defecto la lista está **vacía**, y es lo correcto: el tablero de aula se sirve desde el
    propio servidor (`/estacion`), usa rutas relativas y toma el host del WebSocket de
    `window.location`, así que nunca hace una petición cross-origin. Solo hay que rellenar esta
    variable si el frontend se despliega en otro dominio.
    """
    raw = os.environ.get("IPS_ALLOWED_ORIGINS", "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


@dataclass(frozen=True)
class SecurityConfig:
    """
    Control de acceso a las operaciones que modifican o destruyen datos.

    No es autenticación de usuarios: el sistema todavía no tiene padrón ni credenciales por
    alumno. Lo que cubre es el riesgo operativo de que los endpoints destructivos estén
    expuestos de forma anónima a toda la red local, donde una petición accidental durante una
    prueba borra el radio-mapa completo.

    Comportamiento:

    - Con `IPS_ADMIN_TOKEN` definido, esas operaciones exigen la cabecera `X-Admin-Token`.
    - Sin definir, solo se aceptan desde la máquina local (127.0.0.1 / ::1). Así la demostración
      y el desarrollo siguen funcionando sin configurar nada, pero la red queda cerrada.
    """
    admin_token: Optional[str] = field(
        default_factory=lambda: os.environ.get("IPS_ADMIN_TOKEN") or None
    )
    # Direcciones consideradas locales cuando no hay token configurado.
    loopback_hosts: tuple = ("127.0.0.1", "::1", "localhost", "testclient")

    @property
    def requires_token(self) -> bool:
        return self.admin_token is not None


@dataclass(frozen=True)
class ServerConfig:
    """Configuración del servidor FastAPI y WebSockets."""
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = True
    radio_map_file: str = field(
        default_factory=lambda: _resolve_data_path("IPS_RADIO_MAP_PATH", "data/radio_map.json")
    )
    # Topología del edificio: "sintetico" (va con data/radio_map.json) o "epcc" (el pabellón
    # real, para usar con un radio-mapa medido en campo). Ver backend/domain/building_models.py.
    building_model: str = field(
        default_factory=lambda: os.environ.get("IPS_BUILDING_MODEL", "sintetico").strip().lower()
    )
    device_registry_file: str = field(
        default_factory=lambda: _resolve_data_path("IPS_DEVICE_REGISTRY_PATH", "data/devices.json")
    )
    allowed_origins: List[str] = field(default_factory=_resolve_origins)
    # Dónde se guardan radio-mapa, asistencia y padrón: "json" (ficheros en data/, por defecto)
    # o "dynamodb" (tablas de AWS, para el despliegue de infra/; ver repositories/dynamodb_repos.py).
    storage_backend: str = field(
        default_factory=lambda: os.environ.get("IPS_STORAGE", "json").strip().lower()
    )
    dynamo_radio_map_table: str = field(
        default_factory=lambda: os.environ.get("IPS_DYNAMO_RADIO_MAP_TABLE", "ips-radio-map")
    )
    dynamo_attendance_table: str = field(
        default_factory=lambda: os.environ.get("IPS_DYNAMO_ATTENDANCE_TABLE", "ips-attendance")
    )
    dynamo_students_table: str = field(
        default_factory=lambda: os.environ.get("IPS_DYNAMO_STUDENTS_TABLE", "ips-students")
    )
    # Escaneos con posición real, para medir la precisión en campo (ver services/scan_recorder.py)
    scan_log_file: str = field(
        default_factory=lambda: _resolve_data_path(
            "IPS_SCAN_LOG_PATH", "data/field_captures/escaneos_con_posicion_real.jsonl")
    )
    attendance_log_file: str = field(
        default_factory=lambda: _resolve_data_path("IPS_ATTENDANCE_LOG_PATH", "data/attendance_log.json")
    )


def _default_station_id() -> str:
    """Nombre del equipo, reducido al alfabeto que acepta la nube."""
    import re
    import socket
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "-", socket.gethostname())[:48].strip("-")
    return cleaned or "laptop"


@dataclass(frozen=True)
class CloudConfig:
    """
    Réplica en la nube (ver `cloud/` y `docs/TOLERANCIA_Y_ESCALABILIDAD.md`).

    Apagada mientras no se defina `IPS_CLOUD_URL`: la laptop funciona igual que siempre. Con ella,
    cada escaneo que procesa la laptop se reenvía a la nube, que calcula la asistencia en paralelo;
    la laptop manda un latido para que una alarma avise si se cae, y respalda el radio-mapa y la
    asistencia en S3 con versiones.

    Los escaneos pasan por un outbox en disco (SQLite): si se corta internet se acumulan y se
    reenvían al volver, sin perder ninguno.
    """
    url: Optional[str] = field(
        default_factory=lambda: (os.environ.get("IPS_CLOUD_URL") or "").rstrip("/") or None
    )
    api_key: str = field(default_factory=lambda: os.environ.get("IPS_CLOUD_API_KEY", ""))
    station_id: str = field(
        default_factory=lambda: os.environ.get("IPS_STATION_ID") or _default_station_id()
    )
    outbox_file: str = field(
        default_factory=lambda: _resolve_data_path("IPS_CLOUD_OUTBOX_PATH", "data/cloud_outbox.sqlite3")
    )
    heartbeat_seconds: float = 30.0
    # Cada cuánto se comprueba si el radio-mapa cambió (se sube solo si cambió).
    radio_map_check_seconds: float = 30.0
    # Cada cuánto se respalda la asistencia de la laptop (solo si cambió).
    attendance_backup_seconds: float = 300.0
    batch_size: int = 10                 # Máximo por petición en POST /v1/scans
    max_backoff_seconds: float = 60.0    # Espera máxima entre reintentos sin conexión
    request_timeout_seconds: float = 5.0
    # Tope del outbox: ~3 h de clase con 30 alumnos. Pasado el tope se descartan los más viejos.
    max_outbox_rows: int = 200_000

    @property
    def enabled(self) -> bool:
        return bool(self.url)


@dataclass
class SystemConfig:
    wknn: WKNNConfig = field(default_factory=WKNNConfig)
    attendance: AttendanceConfig = field(default_factory=AttendanceConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    cloud: CloudConfig = field(default_factory=CloudConfig)


# Instancia global por defecto
config = SystemConfig()

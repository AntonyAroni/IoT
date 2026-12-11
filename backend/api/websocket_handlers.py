"""
Controlador de WebSockets en Tiempo Real.
Orquesta el flujo bidireccional entre Sensores Móviles (Fase 3), Estaciones de Laptop (Fase 2)
y el Cerebro de Localización (Fase 1).
"""
import json
import re
import time
import logging
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from ..domain.fingerprint import FingerprintVector
from ..domain.building import Point2D
from ..config import config

logger = logging.getLogger("ips.websockets")
router = APIRouter(tags=["WebSockets"])

# Los identificadores llegan como texto libre en la ruta del WebSocket y acaban propagándose al
# tablero del aula. Se restringen a un alfabeto seguro para que no puedan transportar marcado.
# Esto es defensa en profundidad: el frontend además escapa todo valor recibido.
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

# Código de cierre de aplicación para un identificador con formato inválido.
WS_CLOSE_INVALID_IDENTIFIER = 4400

# Código de cierre cuando falta la credencial del dispositivo o no es válida.
WS_CLOSE_UNAUTHORIZED = 4401

# Cabecera y parámetro por los que el móvil presenta su token. Se aceptan ambos porque no todos
# los clientes de WebSocket permiten fijar cabeceras en el handshake.
DEVICE_TOKEN_HEADER = "x-device-token"
DEVICE_TOKEN_QUERY = "token"


def _is_valid_identifier(value: str) -> bool:
    return bool(IDENTIFIER_PATTERN.match(value))


def _extract_device_token(websocket: WebSocket) -> str:
    """Toma el token de la cabecera, y si no viene, del parámetro de consulta."""
    from_header = websocket.headers.get(DEVICE_TOKEN_HEADER, "")
    if from_header:
        return from_header
    return websocket.query_params.get(DEVICE_TOKEN_QUERY, "")


async def _authenticate_device(websocket: WebSocket, declared_student_id: str):
    """
    Resuelve qué alumno representa esta conexión.

    Devuelve `(student_id, credencial)` si la conexión puede continuar, o `(None, None)` si ya se
    cerró por falta de credencial.

    Mientras no haya ningún dispositivo dado de alta se acepta el identificador declarado, que es
    el comportamiento histórico: exigir token de golpe rompería la demostración, el sensor virtual
    y la suite sintética, y lo previsible sería que alguien acabara desactivando la comprobación.
    En cuanto se da de alta el primer dispositivo, el token pasa a ser obligatorio.
    """
    from ..main import app_state
    registry = app_state.device_registry

    if not registry.enforcement_enabled:
        return declared_student_id, None

    token = _extract_device_token(websocket)
    credential = registry.resolve_token(token)
    if credential is None:
        logger.warning(
            f"Rechazada conexión móvil sin credencial válida "
            f"(student_id declarado: {declared_student_id!r})"
        )
        await websocket.accept()
        await websocket.close(
            code=WS_CLOSE_UNAUTHORIZED,
            reason="Se requiere un token de dispositivo válido",
        )
        return None, None

    # La identidad sale de la credencial, nunca del texto de la ruta. Si no coinciden, el
    # dispositivo está intentando declarar ser otro alumno y conviene dejar constancia.
    if declared_student_id != credential.student_id:
        logger.warning(
            f"El dispositivo '{credential.device_id}' declaró ser '{declared_student_id}' "
            f"pero su credencial corresponde a '{credential.student_id}'. Se usa la credencial."
        )

    return credential.student_id, credential


async def _reject_identifier(websocket: WebSocket, field: str, value: str) -> None:
    """
    Rechaza el handshake informando al cliente del motivo.

    Hay que aceptar la conexión antes de cerrarla: cerrar sin aceptar hace que el servidor
    responda con un HTTP 403 al handshake, y el código de cierre de aplicación nunca llega al
    cliente. Aceptando primero, el móvil recibe el 4400 y sabe que reintentar con el mismo
    identificador no puede funcionar.
    """
    logger.warning(f"Rechazada conexión con {field} inválido: {value!r}")
    await websocket.accept()
    await websocket.close(code=WS_CLOSE_INVALID_IDENTIFIER, reason=f"{field} inválido")

@router.websocket("/ws/laptop/{room_id}")
async def ws_laptop_station(websocket: WebSocket, room_id: str):
    """
    Canal de tiempo real para la laptop del aula (Fase 2).
    Recibe alertas instantáneas de alumnos aproximándose o confirmando asistencia.
    """
    from ..main import app_state
    manager = app_state.connection_manager
    attendance_repo = app_state.attendance_repo

    if not _is_valid_identifier(room_id):
        await _reject_identifier(websocket, "room_id", room_id)
        return

    await manager.connect_laptop(websocket, room_id)
    try:
        # Enviar estado inicial del aula al conectarse
        records = attendance_repo.get_room_records(room_id)
        node = app_state.graph.get_node(room_id)
        room_pos = {"x": node.position.x, "y": node.position.y} if node else None
        entrance_pos = None
        for fl in app_state.floors.values():
            for r in fl.rooms:
                if r.id == room_id:
                    entrance_pos = {"x": r.entrance.x, "y": r.entrance.y}
                    break

        await websocket.send_text(json.dumps({
            "event": "initial_state",
            "room_id": room_id,
            "room_position": room_pos,
            "entrance_position": entrance_pos,
            "timestamp": time.time(),
            "records": [r.to_dict() for r in records]
        }))

        while True:
            # Mantener la conexión abierta y responder a keep-alives / comandos
            data_text = await websocket.receive_text()
            try:
                msg = json.loads(data_text)
                if msg.get("action") == "ping":
                    await websocket.send_text(json.dumps({"event": "pong", "timestamp": time.time()}))
            except Exception:
                pass
    except WebSocketDisconnect:
        manager.disconnect_laptop(websocket, room_id)
    except Exception as e:
        logger.error(f"Error en websocket laptop {room_id}: {e}")
        manager.disconnect_laptop(websocket, room_id)

@router.websocket("/ws/mobile/{student_id}")
async def ws_mobile_sensor(websocket: WebSocket, student_id: str):
    """
    Canal de telemetría de alta frecuencia para el sensor móvil (Fase 3).
    Recibe lecturas Wi-Fi en vivo, computa posición + pistas y notifica a las estaciones de salón.
    """
    from ..main import app_state
    manager = app_state.connection_manager
    floor_clf = app_state.floor_classifier
    wknn = app_state.wknn_locator
    nav_engine = app_state.navigation_engine
    tracker = app_state.attendance_tracker
    graph = app_state.graph
    attendance_repo = app_state.attendance_repo

    from ..services.signal_filters import MultiBSSIDKalmanFilter, TrajectoryKinematicFilter2D
    from ..services.wknn_locator import DeviceOffsetEstimator
    from ..domain.attendance import Student, resolve_attendance_room

    # La validación va ANTES de reservar nada: los filtros se guardan en diccionarios del
    # estado global indexados por `student_id`, y la rama de rechazo retorna sin pasar por la
    # limpieza del `finally`. Reservarlos primero dejaba dos objetos colgados por cada intento
    # rechazado, con claves que elige quien se conecta, de modo que repetir conexiones con
    # identificadores aleatorios hacía crecer la memoria sin límite.
    if not _is_valid_identifier(student_id):
        await _reject_identifier(websocket, "student_id", student_id)
        return

    # La identidad efectiva sale de la credencial del dispositivo cuando hay alguna dada de alta.
    student_id, credential = await _authenticate_device(websocket, student_id)
    if student_id is None:
        return

    if student_id not in app_state.mobile_kalman_filters:
        app_state.mobile_kalman_filters[student_id] = MultiBSSIDKalmanFilter()
    kalman_filter = app_state.mobile_kalman_filters[student_id]

    if student_id not in app_state.mobile_trajectory_filters:
        app_state.mobile_trajectory_filters[student_id] = TrajectoryKinematicFilter2D()
    trajectory_filter = app_state.mobile_trajectory_filters[student_id]

    if student_id not in app_state.mobile_device_offsets:
        app_state.mobile_device_offsets[student_id] = DeviceOffsetEstimator(wknn.config)
    device_offset = app_state.mobile_device_offsets[student_id]

    await manager.connect_mobile(websocket, student_id)

    # Distancia de la ruta cuando el alumno empezó a navegar hacia cada destino. El motor de
    # navegación no guarda estado entre llamadas, así que la sesión la mantiene aquí para poder
    # expresar el progreso como fracción del trayecto ya recorrido.
    route_origin_distance: dict = {}

    # Último escaneo procesado y últimas respuestas, para reconocer y cubrir los repetidos.
    last_scan_signature = None
    last_mobile_feedback = None
    last_laptop_event = None

    try:
        while True:
            raw_text = await websocket.receive_text()
            received_at = time.time()
            payload = json.loads(raw_text)

            # Extraer vector de lecturas Wi-Fi
            readings = payload.get("readings", {})
            target_room_id = payload.get("target_room_id", "S302")
            timestamp = payload.get("timestamp", time.time())

            # Validación o autoregistro de usuario para permitir múltiples dispositivos
            student_obj = attendance_repo.get_student(student_id)
            if not student_obj:
                student_name = payload.get("student_name", f"Alumno {student_id}")
                student_obj = Student(id=student_id, name=student_name, enrolled_room=target_room_id,
                                      auto_registered=True)
                attendance_repo.register_student(student_obj)

            # La asistencia se evalúa en el aula asignada; el destino de la app solo guía la ruta.
            attendance_room_id = resolve_attendance_room(
                student_obj, target_room_id,
                credential.enrolled_room if credential else None,
                graph.nodes,
            )
            attendance_node = graph.get_node(attendance_room_id)
            attendance_floor = attendance_node.floor_number if attendance_node else 3
            attendance_center = attendance_node.position if attendance_node else Point2D(10.0, 2.0)
            attendance_bounds = next(
                (r.bounds for fl in app_state.floors.values() for r in fl.rooms if r.id == attendance_room_id),
                None,
            )

            raw_readings = {k.lower(): float(v) for k, v in readings.items()}

            # Un escaneo vacío o repetido no es una lectura nueva (ver WKNNConfig.min_scan_networks
            # y skip_repeated_scans): no se ubica ni cuenta para la asistencia. Solo mantiene viva
            # la sesión y repite el último estado, para que el móvil y el tablero sigan "en línea".
            # El destino forma parte de la firma: cambiarlo debe recalcular la ruta aunque el
            # escaneo sea el mismo.
            signature = (target_room_id, tuple(sorted(raw_readings.items())))
            is_empty = len(raw_readings) < config.wknn.min_scan_networks
            is_repeated = config.wknn.skip_repeated_scans and signature == last_scan_signature
            if is_empty or is_repeated:
                tracker.register_heartbeat(student_id, attendance_room_id)
                # Cada mensaje del móvil recibe respuesta. Sin un estado previo que repetir se
                # avisa del motivo; la app ignora los eventos que no son `location_update`.
                if last_mobile_feedback is not None:
                    await websocket.send_text(json.dumps({**last_mobile_feedback, "timestamp": timestamp}))
                else:
                    await websocket.send_text(json.dumps({
                        "event": "scan_ignored",
                        "timestamp": timestamp,
                        "reason": "sin_redes" if is_empty else "escaneo_repetido",
                    }))
                if last_laptop_event is not None and last_laptop_event["room_id"] == attendance_room_id:
                    await manager.broadcast_to_room(
                        attendance_room_id,
                        {**last_laptop_event["event"], "timestamp": timestamp, "audit_message": None},
                    )
                continue
            last_scan_signature = signature

            # 0. Filtrado de Kalman 1D por BSSID para atenuar fluctuaciones por multi-trayecto.
            # `enable_kalman_filter` estaba declarado en la configuración pero no se consultaba
            # en ninguna parte, de modo que el filtro se aplicaba siempre y el interruptor no
            # hacía nada.
            if config.wknn.enable_kalman_filter:
                filtered_readings = kalman_filter.filter_readings(raw_readings, timestamp)
            else:
                filtered_readings = raw_readings

            vector = FingerprintVector(
                timestamp=timestamp,
                device_id=student_id,
                readings=filtered_readings
            )

            # 1. Clasificación Jerárquica de Piso
            detected_floor, floor_confidence = floor_clf.classify_floor(vector)

            # 2. Posicionamiento 2D mediante WKNN
            raw_est_pos, neighbors = wknn.estimate_position(detected_floor, vector, device_offset)

            # 2.1 Suavizado Cinemático de Trayectoria (Anti-Teletransportación entre aulas contiguas)
            est_pos = trajectory_filter.filter_position(raw_est_pos, timestamp)

            # 3. Motor de Navegación y Pistas
            known_origin = route_origin_distance.get(target_room_id)
            route = nav_engine.compute_route(
                detected_floor, est_pos, target_room_id,
                initial_distance_meters=known_origin
            )

            # La primera ruta hacia este destino fija el origen del progreso. Si el alumno se
            # aleja y la ruta se alarga más allá del punto de partida, se reancla, de modo que
            # el progreso no quede clavado en 0% durante el resto de la sesión.
            if known_origin is None or route.total_distance_meters > known_origin:
                route_origin_distance[target_room_id] = route.total_distance_meters

            if known_origin is None and not route.has_arrived:
                # En la primera lectura el alumno está en el punto de partida por definición,
                # así que el progreso es 0% y no un valor indeterminado.
                route.progress_percentage = 0.0

            # 4. Rastreo de Asistencia y Permanencia
            # La app mide la potencia del AP de su destino: solo vale si coincide con el aula
            # donde se evalúa la asistencia.
            room_ap_rssi = payload.get("room_ap_rssi") if attendance_room_id == target_room_id else None
            record, status_changed, audit_msg = tracker.process_student_presence(
                student_id=student_id,
                detected_floor=detected_floor,
                position=est_pos,
                target_room_id=attendance_room_id,
                target_room_floor=attendance_floor,
                target_room_center=attendance_center,
                strongest_rssi_to_room_ap=room_ap_rssi,
                target_room_bounds=attendance_bounds
            )

            # 5. Respuesta en tiempo real hacia el Móvil con alta resolución métrica
            mobile_feedback = {
                "event": "location_update",
                "timestamp": timestamp,
                "student_id": student_id,
                "floor_number": detected_floor,
                "floor_confidence": floor_confidence,
                "position": {"x": est_pos.x, "y": est_pos.y},
                "active_clue": route.active_clue,
                "progress_percentage": route.progress_percentage,
                "distance_meters": route.total_distance_meters,
                "has_arrived": route.has_arrived,
                "attendance_status": record.status.value,
                "attendance_room_id": attendance_room_id
            }
            await websocket.send_text(json.dumps(mobile_feedback))
            last_mobile_feedback = mobile_feedback

            # 5.0 Réplica en la nube: el escaneo crudo (antes del Kalman), con la hora de llegada a
            # la laptop como reloj. No bloquea: va a un outbox que otro hilo envía (cloud_sync.py).
            app_state.cloud_sync.enqueue_scan({
                "student_id": student_id,
                "student_name": record.student_name,
                "room_id": attendance_room_id,
                "target_room_id": target_room_id,
                "timestamp": received_at,
                "readings": raw_readings,
                "room_ap_rssi": room_ap_rssi,
            })

            # 5.1 Escaneo con posición real: se guarda crudo (antes del Kalman) para reproducirlo
            # después con cada método de posicionamiento (calibration_tools/evaluate_field_scans.py).
            truth = app_state.scan_recorder.truth_for(student_id, payload.get("truth"))
            if truth is not None:
                app_state.scan_recorder.record(student_id, truth, raw_readings, {
                    "floor": detected_floor,
                    "x": est_pos.x,
                    "y": est_pos.y,
                    "attendance_room_id": attendance_room_id,
                    "status": record.status.value,
                })

            # 6. Notificación reactiva a la Laptop del Salón si hubo cambio de estado o proximidad
            dist_to_room = round(est_pos.distance_to(attendance_center), 2) if detected_floor == attendance_floor else 99.0
            laptop_event = {
                "event": "student_proximity",
                "timestamp": timestamp,
                "student_id": student_id,
                "student_name": record.student_name,
                "status": record.status.value,
                "floor_number": detected_floor,
                "position": {"x": est_pos.x, "y": est_pos.y},
                "distance_to_classroom": dist_to_room,
                "rssi": record.last_rssi,
                "rssi_is_measured": record.rssi_is_measured,
                "samples_in_window": record.samples_in_window,
                "confirmed_at": record.confirmed_at,
                "left_at": record.left_at,
                "audit_message": audit_msg
            }
            await manager.broadcast_to_room(attendance_room_id, laptop_event)
            last_laptop_event = {"room_id": attendance_room_id, "event": laptop_event}

            # 7. Telemetría global para Administrador
            await manager.broadcast_admin({
                "type": "telemetry",
                "student_id": student_id,
                "student_name": record.student_name,
                "floor": detected_floor,
                "pos": {"x": est_pos.x, "y": est_pos.y},
                "status": record.status.value,
                "active_clue": route.active_clue
            })

    except WebSocketDisconnect:
        manager.disconnect_mobile(websocket, student_id)
        if student_id not in manager._mobile_clients:
            app_state.mobile_kalman_filters.pop(student_id, None)
            app_state.mobile_trajectory_filters.pop(student_id, None)
            app_state.mobile_device_offsets.pop(student_id, None)
    except Exception as e:
        logger.error(f"Error en websocket móvil {student_id}: {e}")
        manager.disconnect_mobile(websocket, student_id)
        if student_id not in manager._mobile_clients:
            app_state.mobile_kalman_filters.pop(student_id, None)
            app_state.mobile_trajectory_filters.pop(student_id, None)
            app_state.mobile_device_offsets.pop(student_id, None)

@router.websocket("/ws/admin")
async def ws_admin_telemetry(websocket: WebSocket):
    """Canal para monitoreo global y auditoría del sistema."""
    from ..main import app_state
    manager = app_state.connection_manager
    await manager.connect_admin(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect_admin(websocket)

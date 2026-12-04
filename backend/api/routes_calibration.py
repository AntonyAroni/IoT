"""
Controlador HTTP: Modo Calibración y Gestión del Radio-Mapa (Fase Offline).
Permite que el sensor móvil o herramienta de calibración registre puntos de referencia (RPs).
"""
import os
import shutil
import threading
import time
from fastapi import APIRouter, HTTPException, Depends, Query, status
from .security import require_admin
from pydantic import BaseModel, Field
from typing import List, Dict, Optional, Any
from ..domain.building import Point2D
from ..domain.fingerprint import ReferencePoint, RadioMapEntry
from ..domain.graph import resolve_rp_room_id
from ..domain.mapping_grid import build_grid
from ..repositories.base import IRadioMapRepository

router = APIRouter(prefix="/api/v1/calibration", tags=["Calibration"])

def get_radio_map_repo() -> IRadioMapRepository:
    from ..main import app_state
    return app_state.radio_map_repo

class CalibrationUploadModel(BaseModel):
    rp_id: str = Field(..., description="Identificador único del punto de referencia")
    floor_number: int = Field(..., ge=1, le=4, description="Piso donde se ubica el punto")
    x: float = Field(..., description="Coordenada X en metros")
    y: float = Field(..., description="Coordenada Y en metros")
    label: str = Field(..., description="Etiqueta amigable del punto")
    room_id: Optional[str] = Field(None, description="Salón asociado si aplica")
    rssi_means: Dict[str, float] = Field(..., description="Diccionario BSSID -> RSSI promedio")
    rssi_std: Optional[Dict[str, float]] = Field(default_factory=dict)
    sample_count: int = Field(15, ge=1)
    device_id: Optional[str] = Field(None, description="Móvil que midió; sus huellas se combinan con las de otros")
    replace: bool = Field(False, description="Recalibrar: descarta las mediciones anteriores del punto")

# Las huellas de varios móviles llegan a la vez y se combinan leyendo y reescribiendo la entrada:
# sin el cerrojo, dos subidas simultáneas al mismo punto perderían una de las dos.
_record_lock = threading.Lock()

# Distancia a partir de la cual una subida con el mismo ID se considera otro sitio.
_SAME_POINT_TOLERANCE_M = 0.5

@router.post("/record")
def record_calibration_point(
    payload: CalibrationUploadModel,
    repo: IRadioMapRepository = Depends(get_radio_map_repo)
) -> Dict[str, Any]:
    """
    Registra la huella de un móvil en un Punto de Referencia.

    Varios móviles pueden calibrar el mismo punto: cada uno aporta su huella y el radio-mapa
    guarda la combinación. Si el mismo móvil vuelve a enviar el punto, su huella anterior se
    sustituye. Con `replace` se descartan las de todos y el punto empieza de cero.
    """
    from ..main import app_state
    from ..config import config
    minimum = config.wknn.min_calibration_networks
    if len(payload.rssi_means) < minimum:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"La huella de '{payload.rp_id}' trae {len(payload.rssi_means)} redes Wi-Fi y se "
                f"necesitan al menos {minimum}. Revisa que el móvil tenga la ubicación activada y "
                "el permiso de ubicación concedido, y vuelve a capturar."
            ),
        )
    resolved_room_id = resolve_rp_room_id(payload.rp_id, payload.floor_number, payload.label, payload.room_id)
    position = Point2D(x=payload.x, y=payload.y)
    device_id = (payload.device_id or "").strip() or "sin_id"

    with _record_lock:
        entry = repo.get_by_id(payload.rp_id)
        if entry is not None and not payload.replace:
            old = entry.reference_point
            # Una coordenada o un piso equivocados desde un móvil no deben mezclarse con las
            # huellas buenas de los demás (en campo, el móvil B envió puntos del 3.º como piso 1).
            if old.floor_number != payload.floor_number or old.position.distance_to(position) > _SAME_POINT_TOLERANCE_M:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"El punto '{payload.rp_id}' ya existe en piso {old.floor_number}, "
                        f"({old.position.x}, {old.position.y}) m, medido por {len(entry.contributions) or 1} móvil(es). "
                        "Revisa piso y coordenadas, o marca 'Recalibrar' para reemplazarlo."
                    ),
                )
            entry.reference_point.label = payload.label
            entry.reference_point.room_id = resolved_room_id
        else:
            entry = RadioMapEntry(
                reference_point=ReferencePoint(
                    id=payload.rp_id,
                    floor_number=payload.floor_number,
                    position=position,
                    label=payload.label,
                    room_id=resolved_room_id
                ),
                rssi_means={},
                sample_count=0
            )

        entry.add_contribution(
            device_id,
            {k.lower(): v for k, v in payload.rssi_means.items()},
            {k.lower(): v for k, v in (payload.rssi_std or {}).items()},
            payload.sample_count,
            time.time(),
        )
        repo.save_entry(entry)

    # Sincronizar en caliente la posición del aula si corresponde
    if resolved_room_id and resolved_room_id in app_state.graph.nodes:
        label_lower = (payload.label + " " + payload.rp_id).lower()
        is_door = "puerta" in label_lower or "door" in label_lower or "entrada" in label_lower
        if is_door:
            app_state.sync_room_position(resolved_room_id, entrance=Point2D(x=payload.x, y=payload.y))
        else:
            app_state.sync_room_position(resolved_room_id, center=Point2D(x=payload.x, y=payload.y))

    return {
        "status": "success",
        "message": f"Punto de Referencia '{payload.rp_id}' guardado correctamente.",
        "room_id": resolved_room_id,
        "devices": sorted(entry.contributions),
        "replaced": payload.replace,
        "total_calibrated_points": len(repo.get_all_entries())
    }

@router.get("/grid")
def get_calibration_grid(
    floor: int = Query(..., ge=1, le=4, description="Piso"),
    repo: IRadioMapRepository = Depends(get_radio_map_repo)
) -> List[Dict[str, Any]]:
    """
    Puntos a calibrar en un piso, con su estado, para que la app los ofrezca en una lista.

    Incluye la cuadrícula del modelo del edificio y, después, los puntos ya calibrados en ese
    piso que no forman parte de ella, para poder recalibrarlos.
    """
    from ..config import config
    calibrated = {e.reference_point.id: e for e in repo.get_entries_by_floor(floor)}

    def item(rp_id: str, x: float, y: float, description: str, in_grid: bool) -> Dict[str, Any]:
        entry = calibrated.get(rp_id)
        return {
            "rp_id": rp_id,
            "floor_number": floor,
            "x": round(x, 3),
            "y": round(y, 3),
            "description": description,
            "in_grid": in_grid,
            "calibrated": entry is not None,
            "devices": len(entry.contributions) if entry and entry.contributions else (1 if entry else 0),
            "networks": len(entry.rssi_means) if entry else 0,
        }

    points = [item(rp_id, pos.x, pos.y, desc, True)
              for rp_id, pos, desc in build_grid(floor, config.server.building_model)]
    grid_ids = {p["rp_id"] for p in points}
    points += [
        item(rp_id, e.reference_point.position.x, e.reference_point.position.y,
             "Calibrado fuera de la cuadrícula", False)
        for rp_id, e in sorted(calibrated.items()) if rp_id not in grid_ids
    ]
    return points

class GroundTruthModel(BaseModel):
    student_id: str = Field(..., description="Alumno cuyo móvil está en el punto")
    rp_id: Optional[str] = Field(None, description="Punto de la cuadrícula o del radio-mapa")
    floor_number: Optional[int] = Field(None, ge=1, le=4)
    x: Optional[float] = None
    y: Optional[float] = None


def _resolve_point(rp_id: str, repo: IRadioMapRepository) -> Optional[Dict[str, Any]]:
    """Posición de un punto: la calibrada si existe, si no la de la cuadrícula del edificio."""
    from ..config import config
    entry = repo.get_by_id(rp_id)
    if entry is not None:
        rp = entry.reference_point
        return {"rp_id": rp_id, "floor": rp.floor_number, "x": rp.position.x, "y": rp.position.y}
    for floor in range(1, 5):
        for grid_id, pos, _ in build_grid(floor, config.server.building_model):
            if grid_id == rp_id:
                return {"rp_id": rp_id, "floor": floor, "x": pos.x, "y": pos.y}
    return None


@router.post("/truth", dependencies=[Depends(require_admin)])
def set_ground_truth(
    payload: GroundTruthModel,
    repo: IRadioMapRepository = Depends(get_radio_map_repo)
) -> Dict[str, Any]:
    """
    Fija dónde está de verdad el móvil de un alumno, para grabar sus escaneos (prueba de precisión).

    Sirve para los móviles que no tienen la casilla "Estoy en este punto" de la app. Vale hasta
    que se borre con DELETE o se fije otra.
    """
    from ..main import app_state
    if payload.rp_id and payload.x is None:
        truth = _resolve_point(payload.rp_id, repo)
        if truth is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                                detail=f"El punto '{payload.rp_id}' no está en la cuadrícula ni en el radio-mapa.")
    elif None not in (payload.floor_number, payload.x, payload.y):
        truth = {"floor": payload.floor_number, "x": payload.x, "y": payload.y}
        if payload.rp_id:
            truth["rp_id"] = payload.rp_id
    else:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Indica rp_id, o floor_number, x e y.")
    app_state.scan_recorder.set_truth(payload.student_id, truth)
    return {"status": "success", "student_id": payload.student_id, "truth": truth}


@router.delete("/truth/{student_id}", dependencies=[Depends(require_admin)])
def clear_ground_truth(student_id: str) -> Dict[str, Any]:
    from ..main import app_state
    if not app_state.scan_recorder.clear_truth(student_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"'{student_id}' no tenía posición real fijada.")
    return {"status": "success", "student_id": student_id}


@router.get("/truth")
def get_ground_truth() -> Dict[str, Any]:
    """Posiciones reales fijadas y escaneos grabados en esta sesión del servidor."""
    from ..main import app_state
    recorder = app_state.scan_recorder
    return {"active": recorder.active_truths(), "recorded_scans": recorder.recorded,
            "file": recorder.storage_path}


@router.get("/radio-map")
def get_radio_map(repo: IRadioMapRepository = Depends(get_radio_map_repo)) -> List[Dict[str, Any]]:
    """Descarga el radio-mapa completo actual."""
    return [entry.to_dict() for entry in repo.get_all_entries()]

@router.delete("/point/{rp_id}", dependencies=[Depends(require_admin)])
def delete_calibration_point(
    rp_id: str,
    repo: IRadioMapRepository = Depends(get_radio_map_repo)
) -> Dict[str, Any]:
    """Elimina un punto de referencia específico del radio-mapa."""
    from ..main import app_state
    if not repo.delete_entry(rp_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Punto de Referencia '{rp_id}' no encontrado en el radio-mapa."
        )
    app_state.sync_room_positions_from_radio_map()
    return {
        "status": "success",
        "message": f"Punto de Referencia '{rp_id}' eliminado correctamente.",
        "total_calibrated_points": len(repo.get_all_entries())
    }

@router.delete("/point/{rp_id}/device/{device_id}", dependencies=[Depends(require_admin)])
def delete_device_contribution(
    rp_id: str,
    device_id: str,
    repo: IRadioMapRepository = Depends(get_radio_map_repo)
) -> Dict[str, Any]:
    """Descarta la huella de un móvil en un punto y recombina las de los demás."""
    from ..main import app_state
    with _record_lock:
        entry = repo.get_by_id(rp_id)
        if entry is None or not entry.remove_contribution(device_id):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"El punto '{rp_id}' no tiene mediciones del móvil '{device_id}'."
            )
        if entry.contributions:
            repo.save_entry(entry)
        else:
            repo.delete_entry(rp_id)
            app_state.sync_room_positions_from_radio_map()
    return {
        "status": "success",
        "message": f"Mediciones de '{device_id}' descartadas del punto '{rp_id}'.",
        "devices": sorted(entry.contributions),
        "total_calibrated_points": len(repo.get_all_entries())
    }

@router.delete("/radio-map", dependencies=[Depends(require_admin)])
def clear_radio_map(repo: IRadioMapRepository = Depends(get_radio_map_repo)) -> Dict[str, Any]:
    """Limpia el radio-mapa en memoria y almacenamiento creando un respaldo preventivo."""
    from ..config import config
    if config.server.radio_map_file and os.path.exists(config.server.radio_map_file):
        backup_path = config.server.radio_map_file + ".backup"
        try:
            shutil.copyfile(config.server.radio_map_file, backup_path)
        except Exception:
            pass
    repo.clear()
    return {
        "status": "success",
        "message": "Radio-mapa vaciado completamente (0 puntos). Listo para nuevo mapeo.",
        "total_calibrated_points": 0
    }

@router.post("/restore-baseline", dependencies=[Depends(require_admin)])
def restore_baseline_radio_map(repo: IRadioMapRepository = Depends(get_radio_map_repo)) -> Dict[str, Any]:
    """Restaura el radio-mapa desde el archivo de respaldo o configuración original."""
    from ..config import config, PROJECT_ROOT
    from ..main import app_state

    baseline_path = str(PROJECT_ROOT / "data" / "radio_map_baseline.json")
    backup_path = config.server.radio_map_file + ".backup"

    source_path = None
    if os.path.exists(baseline_path):
        source_path = baseline_path
    elif os.path.exists(backup_path):
        source_path = backup_path

    if source_path:
        repo.load_from_file(source_path)
        repo.save_to_file(config.server.radio_map_file)
        app_state.sync_room_positions_from_radio_map()
        return {
            "status": "success",
            "message": f"Radio-mapa restaurado exitosamente ({len(repo.get_all_entries())} puntos).",
            "total_calibrated_points": len(repo.get_all_entries())
        }
    return {
        "status": "error",
        "message": "No se encontró copia de respaldo previa (.backup) ni archivo baseline."
    }



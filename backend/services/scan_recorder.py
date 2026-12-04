"""
Grabación de Escaneos con Posición Real, para medir la precisión en campo.

La comparación por redes comunes y la corrección por teléfono no se pudieron validar con el
radio-mapa: sus huellas son promedios de calibración, no escaneos sueltos de un móvil cualquiera.
Para decidir con datos hace falta lo que ocurre en uso real: el escaneo que llega por el
WebSocket y el sitio donde de verdad estaba el móvil. Este servicio guarda ese par en un fichero
JSONL que `calibration_tools/evaluate_field_scans.py` reproduce con cada método.

La posición real llega de dos formas:
1. En el propio escaneo (`truth`), cuando el probador marca en la app "estoy en este punto".
2. Desde la laptop (`POST /api/v1/calibration/truth`), para móviles con una app anterior.

Solo se graban los escaneos con posición real. El fichero contiene BSSID reales: no se sube al
repositorio (ver .gitignore y data/field_captures/README.md).
"""
import json
import os
import threading
import time
from typing import Any, Dict, Optional


def parse_truth(raw: Any) -> Optional[Dict[str, Any]]:
    """Posición real válida ({floor, x, y} numéricos, rp_id opcional) o None."""
    if not isinstance(raw, dict):
        return None
    try:
        truth = {"floor": int(raw["floor"]), "x": float(raw["x"]), "y": float(raw["y"])}
    except (KeyError, TypeError, ValueError):
        return None
    if not 1 <= truth["floor"] <= 4:
        return None
    if raw.get("rp_id"):
        truth["rp_id"] = str(raw["rp_id"])[:64]
    return truth


class GroundTruthScanRecorder:
    def __init__(self, storage_path: Optional[str]):
        self.storage_path = storage_path
        self._truth_by_student: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.recorded = 0

    def set_truth(self, student_id: str, truth: Dict[str, Any]) -> None:
        self._truth_by_student[student_id] = truth

    def clear_truth(self, student_id: str) -> bool:
        return self._truth_by_student.pop(student_id, None) is not None

    def active_truths(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._truth_by_student)

    def truth_for(self, student_id: str, payload_truth: Any = None) -> Optional[Dict[str, Any]]:
        """La posición que trae el escaneo manda sobre la que se fijó desde la laptop."""
        return parse_truth(payload_truth) or self._truth_by_student.get(student_id)

    def record(self, student_id: str, truth: Dict[str, Any], readings: Dict[str, float],
               estimate: Dict[str, Any]) -> None:
        if not self.storage_path:
            return
        line = json.dumps({
            "t": round(time.time(), 3),
            "student_id": student_id,
            "truth": truth,
            "readings": readings,
            "server_estimate": estimate,
        }, ensure_ascii=False)
        with self._lock:
            os.makedirs(os.path.dirname(os.path.abspath(self.storage_path)), exist_ok=True)
            with open(self.storage_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self.recorded += 1

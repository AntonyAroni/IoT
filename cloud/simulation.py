"""
Alumnos simulados para las pruebas de la réplica en la nube.

Cada alumno recorre el pasadizo del 3.er piso de la EPCC hasta su aula y se queda dentro. Sus
escaneos son las huellas reales del radio-mapa (`data/radio_map_real.json`) con ruido gaussiano,
así que el procesador hace el trabajo de verdad (piso, WKNN y asistencia) y el resultado esperado
es conocido: todos deben terminar «Presente».
"""
import json
import random
from pathlib import Path
from typing import Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RADIO_MAP = PROJECT_ROOT / "data" / "radio_map_real.json"

# Recorridos sobre puntos calibrados el 30/10: pasadizo -> puerta -> centro del aula.
JOURNEYS = {
    "S302": ["RP_P3_Hall_5", "RP_P3_Hall_7", "RP_S302_Door"] + ["RP_S302_Center"] * 5,
    "S303": ["RP_P3_Hall_10", "RP_S303_Door_2"] + ["RP_S303_Center"] * 5,
}
SECONDS_BETWEEN_SCANS = 2.0


def load_radio_map(path: Optional[Path] = None) -> Dict[str, dict]:
    with open(path or DEFAULT_RADIO_MAP, "r", encoding="utf-8") as f:
        return {entry["id"]: entry for entry in json.load(f)}


def noisy_fingerprint(entry: dict, rng: random.Random, noise_db: float) -> Dict[str, float]:
    readings = {}
    for bssid, mean in entry["rssi_means"].items():
        value = mean + rng.gauss(0.0, noise_db)
        readings[bssid] = round(max(-100.0, min(-20.0, value)), 1)
    return readings


def student_scans(radio_map: Dict[str, dict], student_id: str, room_id: str, start_ts: float,
                  run_id: str, rng: random.Random, noise_db: float = 2.0) -> List[dict]:
    """Escaneos de un alumno, en orden y con 2 s de diferencia (reloj simulado)."""
    scans = []
    for i, rp_id in enumerate(JOURNEYS[room_id]):
        ts = round(start_ts + i * SECONDS_BETWEEN_SCANS, 3)
        scans.append({
            "scan_id": f"{run_id}-{student_id}-{i:03d}",
            "run_id": run_id,
            "student_id": student_id,
            "student_name": f"Alumno simulado {student_id}",
            "room_id": room_id,
            "target_room_id": room_id,
            "timestamp": ts,
            "readings": noisy_fingerprint(radio_map[rp_id], rng, noise_db),
            "source": f"prueba:{run_id}",
        })
    return scans

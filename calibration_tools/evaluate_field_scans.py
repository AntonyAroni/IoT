"""
Evaluador de Precisión en Campo: reproduce escaneos reales con cada método de posicionamiento.

Lee los escaneos grabados con su posición real (`backend/services/scan_recorder.py`) y los pasa
por el clasificador de piso y el WKNN con cada variante de comparación, contra el radio-mapa
medido. Así se decide con datos de uso real, y no con el radio-mapa, si la comparación por redes
comunes o la corrección por teléfono mejoran la posición.

Lo que importa para la asistencia es acertar el AULA, no el metro: la métrica principal es el
porcentaje de escaneos ubicados en la misma zona que la posición real (el aula, por su
rectángulo, o "fuera de las aulas" si estaba en el pasadizo).

Se reproduce solo el WKNN, sin el filtro de Kalman ni el suavizado de trayectoria del servidor;
la fila "servidor (como corrió)" muestra lo que estimó el servidor en vivo, con ambos.

Uso:
    PYTHONPATH=. python calibration_tools/evaluate_field_scans.py
    PYTHONPATH=. python calibration_tools/evaluate_field_scans.py --scans otro.jsonl --k 3
"""
import argparse
import json
import math
import os
import statistics
from typing import Dict, List, Optional, Tuple

from backend.config import WKNNConfig, config
from backend.domain.building_models import create_building_graph
from backend.domain.fingerprint import FingerprintVector
from backend.repositories.radio_map_repo import InMemoryRadioMapRepository
from backend.services.floor_classifier import FloorClassifierService
from backend.services.wknn_locator import DeviceOffsetEstimator, WKNNPositioningService
from calibration_tools.console import enable_unicode_output

METHODS: Dict[str, Dict[str, bool]] = {
    "unión (actual)": {"common_aps_only": False, "device_offset_correction": False},
    "unión + desfase por móvil": {"common_aps_only": False, "device_offset_correction": True},
    "redes comunes": {"common_aps_only": True, "device_offset_correction": False},
    "redes comunes + desfase": {"common_aps_only": True, "device_offset_correction": True},
}
SERVER_ROW = "servidor (como corrió)"

# (alumno, piso acertado, error en metros si el piso es correcto, zona acertada)
Row = Tuple[str, bool, Optional[float], bool]


def load_scans(path: str) -> List[dict]:
    scans = []
    if not os.path.exists(path):
        return scans
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                scan = json.loads(line)
                if scan.get("truth") and scan.get("readings"):
                    scans.append(scan)
    return sorted(scans, key=lambda s: s["t"])


def zone_at(floors, floor: int, x: float, y: float) -> str:
    """Aula cuyo rectángulo contiene el punto, o "fuera" (pasadizo, hall, escalera)."""
    for room in floors[floor].rooms if floor in floors else []:
        if room.bounds:
            x_min, y_min, x_max, y_max = room.bounds
            if x_min <= x <= x_max and y_min <= y <= y_max:
                return room.id
    return "fuera"


def _row(scan: dict, floors, floor: int, x: float, y: float) -> Row:
    truth = scan["truth"]
    floor_ok = floor == truth["floor"]
    error = math.hypot(x - truth["x"], y - truth["y"]) if floor_ok else None
    zone_ok = floor_ok and zone_at(floors, floor, x, y) == zone_at(floors, truth["floor"], truth["x"], truth["y"])
    return scan["student_id"], floor_ok, error, zone_ok


def replay(scans: List[dict], repo, floors, wknn_config: WKNNConfig) -> List[Row]:
    classifier = FloorClassifierService(repo)
    wknn = WKNNPositioningService(repo, wknn_config)
    offsets: Dict[str, DeviceOffsetEstimator] = {}
    rows = []
    for scan in scans:
        offset = offsets.setdefault(scan["student_id"], DeviceOffsetEstimator(wknn_config))
        vector = FingerprintVector(timestamp=scan["t"], device_id=scan["student_id"],
                                   readings={b.lower(): r for b, r in scan["readings"].items()})
        floor, _ = classifier.classify_floor(vector)
        position, _ = wknn.estimate_position(floor, vector, offset)
        rows.append(_row(scan, floors, floor, position.x, position.y))
    return rows


def as_run(scans: List[dict], floors) -> List[Row]:
    rows = []
    for scan in scans:
        est = scan.get("server_estimate") or {}
        if {"floor", "x", "y"} <= est.keys():
            rows.append(_row(scan, floors, est["floor"], est["x"], est["y"]))
    return rows


def summarize(rows: List[Row]) -> Dict[str, Optional[float]]:
    errors = [e for _, _, e, _ in rows if e is not None]
    n = len(rows)
    return {
        "n": n,
        "zone": 100.0 * sum(z for *_, z in rows) / n if n else None,
        "floor": 100.0 * sum(f for _, f, _, _ in rows) / n if n else None,
        "mean": statistics.mean(errors) if errors else None,
        "median": statistics.median(errors) if errors else None,
        "p90": statistics.quantiles(errors, n=10)[8] if len(errors) >= 2 else (errors[0] if errors else None),
    }


def evaluate(scans: List[dict], repo, floors, k: int = 2) -> Dict[str, List[Row]]:
    results = {name: replay(scans, repo, floors, WKNNConfig(k=k, **overrides))
               for name, overrides in METHODS.items()}
    results[SERVER_ROW] = as_run(scans, floors)
    return results


def _fmt(value: Optional[float], suffix: str = "") -> str:
    return "—" if value is None else f"{value:.1f}{suffix}"


def main() -> None:
    parser = argparse.ArgumentParser(description="Precisión de cada método sobre escaneos reales")
    parser.add_argument("--scans", default=config.server.scan_log_file, help="Fichero JSONL grabado")
    parser.add_argument("--map", default="data/radio_map_real.json", help="Radio-mapa medido")
    parser.add_argument("--modelo", default="epcc", help="Modelo del edificio (por defecto, EPCC)")
    parser.add_argument("--k", type=int, default=2, help="Vecinos del WKNN")
    args = parser.parse_args()

    scans = load_scans(args.scans)
    if not scans:
        print(f"No hay escaneos con posición real en {args.scans}.")
        print("Grábalos marcando 'Estoy en este punto' en la app, o con POST /api/v1/calibration/truth.")
        return

    repo = InMemoryRadioMapRepository(args.map)
    _, floors = create_building_graph(args.modelo)
    results = evaluate(scans, repo, floors, args.k)

    students = sorted({s["student_id"] for s in scans})
    points = sorted({s["truth"].get("rp_id", f"({s['truth']['x']}, {s['truth']['y']})") for s in scans})
    print("=" * 92)
    print(f" PRECISIÓN EN CAMPO — {len(scans)} escaneos, {len(students)} móviles, {len(points)} puntos")
    print(f" Radio-mapa: {args.map} ({len(repo.get_all_entries())} puntos) | k = {args.k}")
    print("=" * 92)
    print(f" {'Método':<28} {'Zona OK':>8} {'Piso OK':>8} {'Error medio':>12} {'Mediana':>9} {'P90':>7}")
    for name, rows in results.items():
        s = summarize(rows)
        print(f" {name:<28} {_fmt(s['zone'], '%'):>8} {_fmt(s['floor'], '%'):>8} "
              f"{_fmt(s['mean'], ' m'):>12} {_fmt(s['median'], ' m'):>9} {_fmt(s['p90'], ' m'):>7}")

    print("-" * 92)
    print(" Zona OK por móvil (aula correcta, o pasadizo si estaba fuera):")
    print(f" {'Móvil':<20}" + "".join(f"{name[:17]:>18}" for name in results))
    for student in students:
        cells = []
        for rows in results.values():
            s = summarize([r for r in rows if r[0] == student])
            cells.append(f"{_fmt(s['zone'], '%')} ({s['n']})")
        print(f" {student:<20}" + "".join(f"{c:>18}" for c in cells))

    ranked = sorted(
        ((name, summarize(rows)) for name, rows in results.items() if name != SERVER_ROW),
        key=lambda item: (-(item[1]["zone"] or 0), item[1]["mean"] or math.inf),
    )
    print("=" * 92)
    best, stats = ranked[0]
    print(f" Mejor método por zona acertada: {best} ({_fmt(stats['zone'], '%')}).")
    if len(scans) < 200 or len(students) < 3:
        print(" Muestra pequeña: conviene repetir con más móviles y puntos antes de cambiar el método.")
    print("=" * 92)


if __name__ == "__main__":
    enable_unicode_output()
    main()

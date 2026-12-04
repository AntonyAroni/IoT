"""
Servicio de Localización 2D: Weighted k-Nearest Neighbors (WKNN).
Calcula la coordenada métrica continua (x, y) en el plano del piso identificado
a partir del espacio de características RSSI.
"""
import math
from typing import List, Tuple, Optional, Dict
from ..domain.building import Point2D
from ..domain.fingerprint import FingerprintVector, RadioMapEntry
from ..repositories.base import IRadioMapRepository
from ..config import WKNNConfig
from .signal_filters import select_adaptive_k

def union_distance(online: Dict[str, float], entry: RadioMapEntry, config: WKNNConfig) -> Optional[float]:
    """Distancia original: unión de redes, con `default_absent_rssi` para las que falten."""
    dist_sq = 0.0
    all_bssids = set(online.keys()).union(entry.rssi_means.keys())
    if not all_bssids:
        return None

    for bssid in all_bssids:
        r_online = online.get(bssid, config.default_absent_rssi)
        r_offline = entry.rssi_means.get(bssid, config.default_absent_rssi)
        delta = r_online - r_offline

        # Ponderación por varianza (Horus): normalizar la discrepancia por la
        # desviación estándar medida en calibración, para que un AP inestable no
        # contamine la distancia tanto como uno estable.
        if config.use_std_weighting:
            std = entry.rssi_std.get(bssid)
            if std is not None:
                delta /= max(std, config.min_std_dbm)

        if config.metric == "manhattan":
            dist_sq += abs(delta)
        else:
            dist_sq += delta ** 2

    return dist_sq if config.metric == "manhattan" else math.sqrt(dist_sq)


def common_aps_distance(online: Dict[str, float], entry: RadioMapEntry, config: WKNNConfig) -> Optional[float]:
    """
    Distancia sobre las redes que ven a la vez el móvil y el punto.

    Devuelve None si comparten menos de `min_common_aps` redes. La media cuadrática hace
    comparables puntos con 7 y con 43 redes; la cobertura (redes comunes frente al menor de los
    dos conjuntos) añade hasta `coverage_penalty_db` cuando coinciden pocas, que es la señal de
    un sitio realmente distinto y no de una antena distinta.
    """
    common = [b for b in online if b in entry.rssi_means]
    if len(common) < max(1, config.min_common_aps):
        return None

    deltas = [online[b] - entry.rssi_means[b] for b in common]
    if config.use_std_weighting:
        deltas = [
            d / max(entry.rssi_std.get(b, config.min_std_dbm), config.min_std_dbm)
            for d, b in zip(deltas, common)
        ]

    if config.metric == "manhattan":
        mismatch = sum(abs(d) for d in deltas) / len(deltas)
    else:
        mismatch = math.sqrt(sum(d * d for d in deltas) / len(deltas))

    overlap = len(common) / min(len(online), len(entry.rssi_means))
    return mismatch + config.coverage_penalty_db * (1.0 - overlap)


def rank_by_distance(online: Dict[str, float], entries: List[RadioMapEntry],
                     config: WKNNConfig) -> List[Tuple[RadioMapEntry, float]]:
    """
    Puntos ordenados de más a menos parecido al escaneo.

    Usa la comparación por redes comunes si está activada y al menos un punto comparte
    suficientes redes; si no, la original, para que un escaneo pobre siga dando una posición.
    """
    if config.common_aps_only:
        ranked = [(e, d) for e in entries if (d := common_aps_distance(online, e, config)) is not None]
        if ranked:
            return sorted(ranked, key=lambda item: item[1])
    ranked = [(e, d) for e in entries if (d := union_distance(online, e, config)) is not None]
    return sorted(ranked, key=lambda item: item[1])


class DeviceOffsetEstimator:
    """
    Desfase de potencia de un móvil respecto al radio-mapa, aprendido durante su sesión.

    Tras cada posicionamiento se mide la diferencia media entre el escaneo (ya corregido) y el
    punto más parecido, en sus redes comunes, y se acumula en una media móvil exponencial. Lo
    que se desplaza al caminar se promedia; lo que queda es el desfase de la antena.
    """

    def __init__(self, config: Optional[WKNNConfig] = None):
        self.config = config or WKNNConfig()
        self.offset_dbm = 0.0

    def correct(self, online: Dict[str, float]) -> Dict[str, float]:
        """El escaneo con el desfase del móvil descontado."""
        if not self.config.device_offset_correction or self.offset_dbm == 0.0:
            return online
        return {b: r - self.offset_dbm for b, r in online.items()}

    def update(self, corrected_online: Dict[str, float], nearest: RadioMapEntry) -> None:
        common = [b for b in corrected_online if b in nearest.rssi_means]
        if not self.config.device_offset_correction or len(common) < max(1, self.config.min_common_aps):
            return
        residual = sum(corrected_online[b] - nearest.rssi_means[b] for b in common) / len(common)
        limit = self.config.max_device_offset_dbm
        updated = self.offset_dbm + self.config.device_offset_alpha * residual
        self.offset_dbm = max(-limit, min(limit, updated))


class WKNNPositioningService:
    def __init__(self, radio_map_repo: IRadioMapRepository, config: Optional[WKNNConfig] = None):
        self.radio_map_repo = radio_map_repo
        self.config = config or WKNNConfig()

    def estimate_position(
        self,
        floor_number: int,
        vector: FingerprintVector,
        device_offset: Optional[DeviceOffsetEstimator] = None,
    ) -> Tuple[Point2D, List[Tuple[RadioMapEntry, float]]]:
        """
        Estima la coordenada (x, y) en el piso especificado mediante WKNN.

        Con `device_offset`, el escaneo se corrige con el desfase aprendido de ese móvil y la
        estimación del desfase se actualiza con el resultado.

        Retorna:
            (posicion_estimada: Point2D, lista de los k vecinos más cercanos con su distancia RSSI)
        """
        floor_entries = self.radio_map_repo.get_entries_by_floor(floor_number)
        if not floor_entries:
            # Si no hay huellas en ese piso, retornar centroide por defecto (ej. 10.0, 5.0)
            return Point2D(10.0, 5.0), []

        online_readings = {k.lower(): v for k, v in vector.readings.items()}
        if device_offset is not None:
            online_readings = device_offset.correct(online_readings)

        # Puntos ordenados por menor distancia de señal (mayor similitud)
        neighbor_distances = rank_by_distance(online_readings, floor_entries, self.config)

        if not neighbor_distances:
            first_pos = floor_entries[0].reference_point.position
            return Point2D(first_pos.x, first_pos.y), []

        if device_offset is not None:
            device_offset.update(online_readings, neighbor_distances[0][0])

        # Tomar los k vecinos más cercanos (adaptativo o fijo)
        if self.config.enable_adaptive_k:
            target_k = select_adaptive_k(neighbor_distances, min_k=2, max_k=self.config.k)
        else:
            target_k = self.config.k

        k_val = min(target_k, len(neighbor_distances))
        top_k = neighbor_distances[:k_val]

        # Ponderación inversa a la distancia: w_i = 1 / (d_i + epsilon)
        weights: List[float] = []
        for _, d in top_k:
            w = 1.0 / (d + self.config.epsilon)
            weights.append(w)

        total_weight = sum(weights)
        if total_weight == 0:
            total_weight = 1.0

        est_x = sum(w * entry.reference_point.position.x for (entry, _), w in zip(top_k, weights)) / total_weight
        est_y = sum(w * entry.reference_point.position.y for (entry, _), w in zip(top_k, weights)) / total_weight

        return Point2D(round(est_x, 3), round(est_y, 3)), top_k

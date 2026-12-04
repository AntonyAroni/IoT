"""
Pruebas del Posicionamiento con Teléfonos que no Calibraron.

Reproducen lo visto en campo el 30/10: un móvil distinto al que calibró ve otras redes y mide
con otro desfase, y la comparación por unión de redes lo sacaba del aula. También fijan que
"dentro del aula" sea el rectángulo de sus paredes cuando el modelo lo conoce.
"""
import dataclasses
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from backend.config import AttendanceConfig, WKNNConfig
from backend.domain.attendance import AttendanceStatus, Student
from backend.domain.building import Point2D
from backend.domain.epcc_building import create_epcc_graph
from backend.domain.fingerprint import FingerprintVector, RadioMapEntry, ReferencePoint
from backend.main import app
from backend.repositories.attendance_repo import InMemoryAttendanceRepository
from backend.repositories.radio_map_repo import InMemoryRadioMapRepository
from backend.services.attendance_tracker import AttendanceTrackerService
from backend.services.wknn_locator import DeviceOffsetEstimator, WKNNPositioningService, rank_by_distance
from backend.tests.helpers import IsolatedAppStateMixin

ROOM_APS = [f"room_ap_{i}" for i in range(7)]
EXTRA_APS = [f"extra_ap_{j}" for j in range(36)]


def _entry_on_floor(rp_id, floor, x, y, rssi):
    rp = ReferencePoint(id=rp_id, floor_number=floor, position=Point2D(x, y), label=rp_id)
    return RadioMapEntry(reference_point=rp, rssi_means=rssi, sample_count=15)


def _entry(rp_id, x, y, rssi):
    return _entry_on_floor(rp_id, 3, x, y, rssi)


def _vector(readings):
    return FingerprintVector(timestamp=0.0, device_id="test", readings=readings)


class TestCommonApsComparison(unittest.TestCase):
    """
    Centro de S303 con 7 redes (Redmi) frente a un punto del pasadizo con 43 (OPPO).

    La comparación por redes comunes está apagada por defecto (ver WKNNConfig.common_aps_only):
    estas pruebas la activan para fijar su comportamiento.
    """

    def test_off_by_default(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            config = WKNNConfig()
        self.assertFalse(config.common_aps_only)
        self.assertFalse(config.device_offset_correction)

    def test_enabled_from_the_environment(self):
        with mock.patch.dict("os.environ", {"IPS_WKNN_COMMON_APS": "1", "IPS_WKNN_DEVICE_OFFSET": "1"}):
            config = WKNNConfig()
        self.assertTrue(config.common_aps_only)
        self.assertTrue(config.device_offset_correction)

    def setUp(self):
        self.center = _entry("RP_S303_Center", 19.58, 4.99, {ap: -50.0 - 3 * i for i, ap in enumerate(ROOM_APS)})
        hall = {ap: -65.0 - 3 * i for i, ap in enumerate(ROOM_APS)}
        hall.update({ap: -80.0 for ap in EXTRA_APS})
        self.hall = _entry("RP_P3_Hall_11", 18.9, -0.965, hall)
        # Un tercer móvil dentro del aula: ve las redes del aula como el centro y 20 más, débiles.
        self.scan = {ap: -50.0 - 3 * i for i, ap in enumerate(ROOM_APS)}
        self.scan.update({ap: -80.0 for ap in EXTRA_APS[:20]})

    def test_union_comparison_put_the_student_in_the_hallway(self):
        """El fallo de campo: con la unión de redes gana el punto que tiene más redes."""
        config = WKNNConfig(common_aps_only=False)
        nearest = rank_by_distance(self.scan, [self.center, self.hall], config)[0][0]
        self.assertEqual(nearest.reference_point.id, "RP_P3_Hall_11")

    def test_common_aps_comparison_keeps_the_student_inside(self):
        nearest = rank_by_distance(self.scan, [self.center, self.hall], WKNNConfig(common_aps_only=True))[0][0]
        self.assertEqual(nearest.reference_point.id, "RP_S303_Center")

    def test_falls_back_to_union_when_too_few_networks_are_shared(self):
        """Un escaneo que comparte menos de min_common_aps redes con todos sigue dando posición."""
        poor_scan = {ROOM_APS[0]: -50.0, "unknown_ap": -60.0}
        ranked = rank_by_distance(poor_scan, [self.center, self.hall], WKNNConfig(common_aps_only=True))
        self.assertEqual(len(ranked), 2)


class TestDeviceOffsetEstimator(unittest.TestCase):
    """Un móvil que mide 8 dB por debajo del que calibró, caminando entre cuatro puntos."""

    POINTS = {
        "RP_A": (0.0, 0.0, [-45, -60, -72, -80, -66, -58]),
        "RP_B": (4.0, 0.0, [-60, -46, -63, -74, -79, -70]),
        "RP_C": (8.0, 0.0, [-73, -62, -47, -61, -72, -81]),
        "RP_D": (12.0, 0.0, [-82, -75, -64, -48, -58, -69]),
    }
    APS = [f"ap_{i}" for i in range(6)]
    PHONE_OFFSET = -8.0

    def setUp(self):
        self.repo = InMemoryRadioMapRepository()
        for rp_id, (x, y, rssi) in self.POINTS.items():
            self.repo.save_entry(_entry(rp_id, x, y, dict(zip(self.APS, map(float, rssi)))))
        self.config = WKNNConfig(k=1, device_offset_correction=True)
        self.wknn = WKNNPositioningService(self.repo, self.config)

    def _scan_at(self, rp_id):
        return _vector({ap: r + self.PHONE_OFFSET for ap, r in zip(self.APS, self.POINTS[rp_id][2])})

    def test_offset_is_learned_while_walking(self):
        estimator = DeviceOffsetEstimator(self.config)
        for _ in range(10):
            for rp_id in self.POINTS:
                self.wknn.estimate_position(3, self._scan_at(rp_id), estimator)
        self.assertAlmostEqual(estimator.offset_dbm, self.PHONE_OFFSET, delta=0.5)
        for rp_id, (x, y, _) in self.POINTS.items():
            position, _ = self.wknn.estimate_position(3, self._scan_at(rp_id), estimator)
            self.assertEqual((position.x, position.y), (x, y), rp_id)

    def test_offset_is_bounded(self):
        config = dataclasses.replace(self.config, max_device_offset_dbm=5.0)
        estimator = DeviceOffsetEstimator(config)
        for _ in range(30):
            estimator.update({ap: -100.0 for ap in self.APS}, self.repo.get_by_id("RP_A"))
        self.assertEqual(estimator.offset_dbm, -5.0)

    def test_correction_can_be_disabled(self):
        config = dataclasses.replace(self.config, device_offset_correction=False)
        estimator = DeviceOffsetEstimator(config)
        self.wknn.estimate_position(3, self._scan_at("RP_A"), estimator)
        self.assertEqual(estimator.offset_dbm, 0.0)


class TestRoomRectangle(unittest.TestCase):
    """Caso de Lucho_picks: ubicado en la línea de la puerta, a 5 m del centro de S303."""

    DOOR_LINE = Point2D(18.8, 0.0)
    HALLWAY = Point2D(18.9, -0.965)

    def setUp(self):
        _, floors = create_epcc_graph()
        self.room = next(r for r in floors[3].rooms if r.id == "S303")
        self.repo = InMemoryAttendanceRepository()
        self.repo.register_student(Student("EST_09", "Camila", "S303"))
        self.tracker = AttendanceTrackerService(self.repo, AttendanceConfig())
        patcher = mock.patch("backend.services.attendance_tracker.time.time", side_effect=[1000.0 + i for i in range(10)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _three_readings(self, position, bounds):
        for _ in range(3):
            record, _, _ = self.tracker.process_student_presence(
                "EST_09", 3, position, "S303", 3, self.room.center, target_room_bounds=bounds)
        return record

    def test_epcc_rooms_have_their_walls(self):
        self.assertEqual(self.room.bounds, (15.70, 0.0, 23.46, 9.98))

    def test_door_line_counts_inside_the_rectangle(self):
        record = self._three_readings(self.DOOR_LINE, self.room.bounds)
        self.assertEqual(record.status, AttendanceStatus.PRESENT_CONFIRMED)

    def test_door_line_was_outside_the_4m_circle(self):
        record = self._three_readings(self.DOOR_LINE, None)
        self.assertNotEqual(record.status, AttendanceStatus.PRESENT_CONFIRMED)

    def test_hallway_is_still_outside(self):
        record = self._three_readings(self.HALLWAY, self.room.bounds)
        self.assertNotEqual(record.status, AttendanceStatus.PRESENT_CONFIRMED)


class TestScanFiltering(IsolatedAppStateMixin, unittest.TestCase):
    """Escaneos vacíos y repetidos, por el WebSocket real (prueba de campo del 06/11)."""

    INSIDE_S302 = {"ap_test_s302": -46.0, "ap_test_b": -70.0}

    def setUp(self):
        super().setUp()
        self.client = TestClient(app)
        self.radio_map_repo.save_entry(_entry_on_floor(
            "RP_TEST_S302", 3, 10.0, 2.0, {"ap_test_s302": -45.0, "ap_test_b": -70.0}))

    def _send(self, ws, readings, t):
        ws.send_json({"timestamp": t, "target_room_id": "S302", "readings": readings})
        return ws.receive_json()

    def _status(self):
        return self.attendance_repo.get_record("EST_08", "S302").status

    def test_empty_scan_is_answered_but_not_counted(self):
        """Sin redes no se ubica en el piso 1 ni cuenta como fuera del aula."""
        with self.client.websocket_connect("/ws/mobile/EST_08") as ws:
            response = self._send(ws, {}, 1000.0)
        self.assertEqual(response, {"event": "scan_ignored", "timestamp": 1000.0, "reason": "sin_redes"})
        self.assertEqual(self.attendance_repo.get_record("EST_08", "S302").samples_in_window, 0)

    def test_repeated_scan_counts_once(self):
        """Tres copias del mismo escaneo son una lectura: no confirman la asistencia."""
        with self.client.websocket_connect("/ws/mobile/EST_08") as ws:
            responses = [self._send(ws, self.INSIDE_S302, 1000.0 + i * 1.5) for i in range(3)]
        self.assertEqual(self.attendance_repo.get_record("EST_08", "S302").samples_in_window, 1)
        self.assertNotEqual(self._status(), AttendanceStatus.PRESENT_CONFIRMED)
        # El móvil sigue recibiendo su posición: la copia repite la última respuesta.
        self.assertEqual({r["event"] for r in responses}, {"location_update"})
        self.assertEqual(responses[1]["position"], responses[0]["position"])

    def test_new_scans_still_confirm(self):
        with self.client.websocket_connect("/ws/mobile/EST_08") as ws:
            for i, rssi in enumerate((-46.0, -47.0, -45.0)):
                self._send(ws, {**self.INSIDE_S302, "ap_test_s302": rssi}, 1000.0 + i * 1.5)
        self.assertEqual(self._status(), AttendanceStatus.PRESENT_CONFIRMED)

    def test_repeated_scan_with_new_target_is_processed(self):
        """Cambiar el destino recalcula la ruta aunque el escaneo no haya cambiado."""
        with self.client.websocket_connect("/ws/mobile/EST_08") as ws:
            first = self._send(ws, self.INSIDE_S302, 1000.0)
            ws.send_json({"timestamp": 1001.5, "target_room_id": "S101", "readings": self.INSIDE_S302})
            second = ws.receive_json()
        self.assertNotEqual(first["distance_meters"], second["distance_meters"])


if __name__ == "__main__":
    unittest.main()

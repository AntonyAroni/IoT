"""
Pruebas de la Grabación de Escaneos con Posición Real y de su Evaluador.

La comparación por redes comunes y la corrección por teléfono no se pudieron validar con el
radio-mapa. Estas piezas graban lo que ocurre en uso real (escaneo + sitio verdadero) y lo
reproducen con cada método.
"""
import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

from backend.api.routes_calibration import GroundTruthModel, clear_ground_truth, set_ground_truth
from backend.domain.building import Point2D
from backend.domain.epcc_building import create_epcc_graph
from backend.domain.fingerprint import RadioMapEntry, ReferencePoint
from backend.main import app
from backend.repositories.radio_map_repo import InMemoryRadioMapRepository
from backend.services.scan_recorder import GroundTruthScanRecorder, parse_truth
from backend.tests.helpers import IsolatedAppStateMixin
from calibration_tools.evaluate_field_scans import SERVER_ROW, evaluate, summarize, zone_at

AP = {"ap_a": -45.0, "ap_b": -70.0, "ap_c": -80.0}


def _entry(rp_id, floor, x, y, rssi):
    rp = ReferencePoint(id=rp_id, floor_number=floor, position=Point2D(x, y), label=rp_id)
    return RadioMapEntry(reference_point=rp, rssi_means=rssi, sample_count=15)


class TestRecordingOverWebSocket(IsolatedAppStateMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(app)
        self.radio_map_repo.save_entry(_entry("RP_TEST_S302", 3, 10.0, 2.0, AP))
        tmp = tempfile.mkdtemp()
        self.log_path = os.path.join(tmp, "escaneos.jsonl")
        self.scan_recorder.storage_path = self.log_path

    def _scan(self, readings, truth=None):
        payload = {"timestamp": 1000.0, "target_room_id": "S302", "readings": readings}
        if truth is not None:
            payload["truth"] = truth
        with self.client.websocket_connect("/ws/mobile/EST_08") as ws:
            ws.send_json(payload)
            ws.receive_json()

    def _lines(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def test_scan_with_truth_from_the_app_is_recorded_raw(self):
        truth = {"rp_id": "RP_S302_Center", "floor": 3, "x": 11.775, "y": 4.99}
        self._scan({"AP_A": -46.0, "ap_b": -71.0}, truth)
        [line] = self._lines()
        self.assertEqual(line["student_id"], "EST_08")
        self.assertEqual(line["truth"], truth)
        self.assertEqual(line["readings"], {"ap_a": -46.0, "ap_b": -71.0})
        self.assertEqual(line["server_estimate"]["floor"], 3)

    def test_scan_without_truth_is_not_recorded(self):
        self._scan({"ap_a": -46.0})
        self.assertEqual(self._lines(), [])

    def test_truth_set_from_the_laptop_applies_until_cleared(self):
        set_ground_truth(GroundTruthModel(student_id="EST_08", rp_id="RP_TEST_S302"), repo=self.radio_map_repo)
        self._scan({"ap_a": -46.0})
        self.assertEqual(self._lines()[0]["truth"], {"rp_id": "RP_TEST_S302", "floor": 3, "x": 10.0, "y": 2.0})
        clear_ground_truth("EST_08")
        self._scan({"ap_a": -47.0})
        self.assertEqual(len(self._lines()), 1)


class TestParseTruth(unittest.TestCase):
    def test_invalid_truths_are_ignored(self):
        for raw in (None, "RP_X", {"floor": 3, "x": 1.0}, {"floor": 9, "x": 1, "y": 1}, {"floor": "a", "x": 1, "y": 1}):
            self.assertIsNone(parse_truth(raw), raw)

    def test_valid_truth(self):
        self.assertEqual(parse_truth({"floor": "3", "x": "1.5", "y": 0, "rp_id": "RP_A"}),
                         {"floor": 3, "x": 1.5, "y": 0.0, "rp_id": "RP_A"})

    def test_recorder_without_file_does_nothing(self):
        GroundTruthScanRecorder(None).record("EST_08", {"floor": 3, "x": 0, "y": 0}, {}, {})


class TestEvaluator(unittest.TestCase):
    """Escaneos de dos sitios de la EPCC: el centro de S303 y el pasadizo frente a S302."""

    def setUp(self):
        _, self.floors = create_epcc_graph()
        self.repo = InMemoryRadioMapRepository()
        self.repo.save_entry(_entry("RP_S303_Center", 3, 19.58, 4.99, {"a": -45.0, "b": -70.0, "c": -80.0}))
        self.repo.save_entry(_entry("RP_P3_Hall_7", 3, 10.9, -0.965, {"a": -80.0, "b": -50.0, "c": -60.0}))
        center = {"rp_id": "RP_S303_Center", "floor": 3, "x": 19.58, "y": 4.99}
        hall = {"rp_id": "RP_P3_Hall_7", "floor": 3, "x": 10.9, "y": -0.965}
        self.scans = [
            {"t": 1.0, "student_id": "A", "truth": center, "readings": {"a": -46.0, "b": -71.0, "c": -79.0},
             "server_estimate": {"floor": 3, "x": 19.0, "y": 4.0}},
            {"t": 2.0, "student_id": "A", "truth": hall, "readings": {"a": -79.0, "b": -51.0, "c": -61.0},
             "server_estimate": {"floor": 3, "x": 18.0, "y": 2.0}},   # el servidor lo ubicó en S303
        ]

    def test_zone_is_the_room_rectangle_or_outside(self):
        self.assertEqual(zone_at(self.floors, 3, 19.58, 4.99), "S303")
        self.assertEqual(zone_at(self.floors, 3, 18.8, 0.0), "S303")     # línea de la puerta
        self.assertEqual(zone_at(self.floors, 3, 10.9, -0.965), "fuera")

    def test_every_method_is_replayed_and_the_live_run_is_reported(self):
        results = evaluate(self.scans, self.repo, self.floors, k=1)
        self.assertEqual(summarize(results["unión (actual)"])["zone"], 100.0)
        self.assertEqual(summarize(results[SERVER_ROW])["zone"], 50.0)
        for rows in results.values():
            self.assertEqual(len(rows), 2)


if __name__ == "__main__":
    unittest.main()

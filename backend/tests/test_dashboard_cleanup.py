"""
Pruebas de la Limpieza del Tablero del Aula.

«Reiniciar» deja a los alumnos como ausentes, y tras cada prueba de campo el tablero se llenaba
de nombres que ya no estaban. Se puede quitar a un alumno concreto o a todos los de pruebas
anteriores, sin tocar a los matriculados del aula ni a los conectados ahora.
"""
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from backend.config import SecurityConfig
from backend.domain.attendance import AttendanceRecord, AttendanceStatus, Student
from backend.main import app
from backend.tests.helpers import IsolatedAppStateMixin

HOUR = 3600.0


class TestDashboardCleanup(IsolatedAppStateMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("backend.api.security.config.security", SecurityConfig(admin_token=None))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(app, client=("127.0.0.1", 50000))

        now = time.time()
        # EST_09 está matriculada en S303 (padrón demo).
        self._record("EST_09", "S303", now - HOUR)
        # alex se autorregistró en una prueba anterior.
        self.attendance_repo.register_student(Student("alex", "Alumno alex", "S303", auto_registered=True))
        self._record("alex", "S303", now - HOUR, AttendanceStatus.LEFT_ROOM)
        # EST_08 está matriculado en S302, pero tiene un registro viejo en S303.
        self._record("EST_08", "S303", now - HOUR)
        # DIEGO no está en el padrón, pero está enviando lecturas ahora mismo.
        self._record("DIEGO", "S303", now - 10)

    def _record(self, student_id, room_id, last_seen, status=AttendanceStatus.ABSENT):
        self.attendance_repo.save_record(AttendanceRecord(student_id, student_id, room_id, status, last_seen))

    def _ids(self, room="S303"):
        return {r.student_id for r in self.attendance_repo.get_room_records(room)}

    def test_purge_removes_only_leftovers_from_previous_tests(self):
        response = self.client.post("/api/v1/attendance/room/S303/purge")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()["removed"]), {"alex", "EST_08"})
        self.assertEqual(self._ids(), {"EST_09", "DIEGO"})

    def test_purge_keeps_the_record_of_the_enrolled_room(self):
        """EST_08 sale del tablero de S303, no del de S302, donde está matriculado."""
        self.client.post("/api/v1/attendance/room/S303/purge")
        self.assertIn("EST_08", self._ids("S302"))

    def test_remove_one_student(self):
        response = self.client.delete("/api/v1/attendance/room/S303/student/EST_09")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("EST_09", self._ids())
        self.assertIsNotNone(self.attendance_repo.get_student("EST_09"))   # sigue en el padrón

    def test_remove_unknown_student_is_404(self):
        response = self.client.delete("/api/v1/attendance/room/S303/student/NADIE")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()

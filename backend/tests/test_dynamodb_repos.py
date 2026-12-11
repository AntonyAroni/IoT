"""
Pruebas de los Repositorios sobre DynamoDB, sin AWS.

`FakeTable` imita la parte de la interfaz de una tabla de boto3 que usan los repositorios, y
como DynamoDB rechaza los float, para que un número sin convertir a Decimal haga fallar la prueba
igual que fallaría en AWS.
"""
import unittest
from decimal import Decimal

from backend.domain.attendance import AttendanceRecord, AttendanceStatus, Student
from backend.domain.building import Point2D
from backend.domain.fingerprint import RadioMapEntry, ReferencePoint
from backend.repositories.dynamodb_repos import (
    DynamoAttendanceRepository,
    DynamoRadioMapRepository,
    from_dynamo,
    to_dynamo,
)


class FakeTable:
    def __init__(self, name, key_names, page_size=2):
        self.name = name
        self.key_names = key_names
        self.items = {}
        self.page_size = page_size   # pequeño, para ejercitar la paginación del scan
        self.writes = 0

    def _key(self, item):
        return tuple(item[k] for k in self.key_names)

    @staticmethod
    def _reject_floats(value):
        if isinstance(value, float):
            raise TypeError("Float types are not supported. Use Decimal types instead.")
        if isinstance(value, dict):
            for v in value.values():
                FakeTable._reject_floats(v)
        if isinstance(value, list):
            for v in value:
                FakeTable._reject_floats(v)

    def put_item(self, Item):
        self._reject_floats(Item)
        self.items[self._key(Item)] = Item
        self.writes += 1

    def delete_item(self, Key):
        self.items.pop(self._key(Key), None)

    def scan(self, ExclusiveStartKey=None):
        keys = sorted(self.items)
        start = keys.index(ExclusiveStartKey["k"]) + 1 if ExclusiveStartKey else 0
        page = keys[start:start + self.page_size]
        result = {"Items": [self.items[k] for k in page]}
        if start + self.page_size < len(keys):
            result["LastEvaluatedKey"] = {"k": page[-1]}
        return result


def _entry(rp_id, x=1.5, y=-0.965):
    rp = ReferencePoint(id=rp_id, floor_number=3, position=Point2D(x, y), label=rp_id)
    entry = RadioMapEntry(reference_point=rp, rssi_means={}, sample_count=0)
    entry.add_contribution("movil-a", {"aa:bb": -61.5}, {"aa:bb": 2.25}, 15, 1700000000.5)
    return entry


class TestConversions(unittest.TestCase):
    def test_floats_round_trip_through_decimal(self):
        original = {"x": 1.5, "n": 15, "nested": {"rssi": [-61.5, -70]}}
        stored = to_dynamo(original)
        self.assertIsInstance(stored["x"], Decimal)
        self.assertEqual(from_dynamo(stored), original)
        self.assertIsInstance(from_dynamo(stored)["n"], int)


class TestDynamoRadioMap(unittest.TestCase):
    def setUp(self):
        self.table = FakeTable("ips-radio-map", ["id"])

    def test_saved_entries_survive_a_restart(self):
        repo = DynamoRadioMapRepository(self.table)
        for i in range(5):
            repo.save_entry(_entry(f"RP_{i}", x=float(i)))
        restarted = DynamoRadioMapRepository(self.table)   # nueva instancia del servidor
        self.assertEqual(len(restarted.get_all_entries()), 5)
        entry = restarted.get_by_id("RP_3")
        self.assertEqual(entry.reference_point.position.x, 3.0)
        self.assertEqual(entry.contributions["movil-a"]["rssi_means"], {"aa:bb": -61.5})

    def test_empty_table_is_seeded_from_the_repository_radio_map(self):
        """Primer arranque en AWS: los 13 puntos calibrados pasan del JSON a la tabla."""
        repo = DynamoRadioMapRepository(self.table, seed_path="data/radio_map_real.json")
        self.assertEqual(len(repo.get_all_entries()), 13)
        self.assertEqual(len(self.table.items), 13)
        # Un segundo arranque no vuelve a sembrar: la tabla ya manda.
        repo.delete_entry("RP_P3_Hall_1")
        self.assertEqual(len(DynamoRadioMapRepository(self.table, seed_path="data/radio_map_real.json").get_all_entries()), 12)

    def test_delete_and_clear(self):
        repo = DynamoRadioMapRepository(self.table)
        repo.save_entry(_entry("RP_A"))
        repo.save_entry(_entry("RP_B"))
        self.assertTrue(repo.delete_entry("RP_A"))
        self.assertEqual(set(k[0] for k in self.table.items), {"RP_B"})
        repo.clear()
        self.assertEqual(self.table.items, {})

    def test_restore_rewrites_the_table(self):
        """«Restaurar baseline» carga un fichero en memoria y llama a save_to_file."""
        repo = DynamoRadioMapRepository(self.table)
        repo.save_entry(_entry("RP_OLD"))
        repo._entries = {"RP_NEW": _entry("RP_NEW")}
        repo.save_to_file("ignored.json")
        self.assertEqual(set(k[0] for k in self.table.items), {"RP_NEW"})


class TestDynamoAttendance(unittest.TestCase):
    def setUp(self):
        self.records = FakeTable("ips-attendance", ["room_id", "student_id"])
        self.students = FakeTable("ips-students", ["id"])

    def _repo(self):
        return DynamoAttendanceRepository(self.records, self.students, write_debounce_seconds=0.0)

    def test_roster_is_persisted(self):
        """El padrón vivía solo en memoria y se perdía al reiniciar."""
        repo = self._repo()
        repo.register_student(Student("EST_77", "Ana", "S303"))
        restarted = self._repo()
        self.assertEqual(restarted.get_student("EST_77").enrolled_room, "S303")
        self.assertIsNotNone(restarted.get_student("EST_08"))   # los demo también

    def test_attendance_survives_a_restart(self):
        repo = self._repo()
        record = repo.get_record("EST_08", "S302")
        record.status = AttendanceStatus.PRESENT_CONFIRMED
        record.confirmed_at = 1700000000.25
        repo.save_record(record)
        restarted = self._repo()
        restored = restarted.get_record("EST_08", "S302")
        self.assertEqual(restored.status, AttendanceStatus.PRESENT_CONFIRMED)
        self.assertEqual(restored.confirmed_at, 1700000000.25)

    def test_only_changed_records_are_written(self):
        repo = self._repo()
        before = self.records.writes
        repo.save_record(repo.get_record("EST_08", "S302"))
        self.assertEqual(self.records.writes - before, 1)

    def test_deleted_record_leaves_the_table(self):
        repo = self._repo()
        repo.save_record(AttendanceRecord("alex", "alex", "S303", AttendanceStatus.ABSENT, 1.0))
        self.assertTrue(repo.delete_record("alex", "S303"))
        self.assertNotIn(("S303", "alex"), self.records.items)
        self.assertIsNone(self._repo().get_record("alex", "S303"))


if __name__ == "__main__":
    unittest.main()

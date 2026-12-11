"""
Repositorios sobre Amazon DynamoDB, para desplegar el servidor en AWS.

Heredan de los repositorios en memoria: el servidor sigue leyendo y escribiendo en memoria, que es
lo rápido, y solo cambia dónde se persiste. En lugar de reescribir un fichero JSON, se escribe en
DynamoDB **lo que cambió**: con un escaneo cada 1,5 s por móvil, escribir todos los registros en
cada lectura multiplicaría el coste sin aportar nada.

Tablas (deben existir; se crean en modo bajo demanda con estas claves):

| Tabla | Clave | Contenido |
| :--- | :--- | :--- |
| radio-mapa | `id` | Una huella por punto de referencia (`RadioMapEntry.to_dict`) |
| asistencia | `room_id` + `student_id` | Un registro por alumno y aula (`AttendanceRecord.to_dict`) |
| padrón | `id` | Alumnos dados de alta (antes solo vivían en memoria y se perdían al reiniciar) |

Los repositorios reciben las tablas ya construidas (objetos `Table` de boto3 o cualquier objeto
con la misma interfaz), de modo que las pruebas no necesitan AWS.
"""
import json
import os
from decimal import Decimal
from typing import Any, Dict, Iterable, Optional, Set, Tuple

from ..domain.attendance import AttendanceRecord, Student
from ..domain.fingerprint import RadioMapEntry
from .attendance_repo import InMemoryAttendanceRepository
from .radio_map_repo import InMemoryRadioMapRepository


def to_dynamo(value: Dict[str, Any]) -> Dict[str, Any]:
    """DynamoDB no admite float: los números viajan como Decimal."""
    return json.loads(json.dumps(value), parse_float=Decimal)


def from_dynamo(value: Any) -> Any:
    """Vuelve a los tipos de Python: Decimal entero a int, el resto a float."""
    if isinstance(value, list):
        return [from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def scan_all(table) -> Iterable[Dict[str, Any]]:
    """Todos los elementos de una tabla, siguiendo la paginación de DynamoDB."""
    kwargs: Dict[str, Any] = {}
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            yield from_dynamo(item)
        last = page.get("LastEvaluatedKey")
        if not last:
            return
        kwargs["ExclusiveStartKey"] = last


class DynamoRadioMapRepository(InMemoryRadioMapRepository):
    """Radio-mapa en DynamoDB: una huella por punto, escrita al guardarla."""

    def __init__(self, table, seed_path: Optional[str] = None):
        self.table = table
        super().__init__(storage_path=None)
        # Valor distinto de None para que quien persiste "si hay almacenamiento" (la
        # sincronización de aulas al arrancar) también lo haga aquí.
        self.storage_path = f"dynamodb:{getattr(table, 'name', 'radio-map')}"
        self._entries = {item["id"]: RadioMapEntry.from_dict(item) for item in scan_all(table)}

        # Primer arranque en AWS: la tabla está vacía y se siembra con el radio-mapa del
        # repositorio, para no perder los puntos ya calibrados en campo.
        if not self._entries and seed_path and os.path.exists(seed_path):
            self.load_from_file(seed_path)
            self.save_to_file(seed_path)

    def save_entry(self, entry: RadioMapEntry) -> None:
        self._entries[entry.reference_point.id] = entry
        self.table.put_item(Item=to_dynamo(entry.to_dict()))

    def delete_entry(self, rp_id: str) -> bool:
        if rp_id not in self._entries:
            return False
        del self._entries[rp_id]
        self.table.delete_item(Key={"id": rp_id})
        return True

    def clear(self) -> None:
        for rp_id in list(self._entries):
            self.table.delete_item(Key={"id": rp_id})
        self._entries.clear()

    def save_to_file(self, filepath: str) -> None:
        """Vuelca a la tabla todo lo que hay en memoria (lo usa «restaurar baseline»)."""
        stored = {item["id"] for item in scan_all(self.table)}
        for rp_id in stored - set(self._entries):
            self.table.delete_item(Key={"id": rp_id})
        for entry in self._entries.values():
            self.table.put_item(Item=to_dynamo(entry.to_dict()))


class DynamoAttendanceRepository(InMemoryAttendanceRepository):
    """
    Asistencia y padrón en DynamoDB.

    Conserva la política de escritura del repositorio en memoria: las confirmaciones se
    escriben al instante y el resto se agrupa. La diferencia es que solo se escriben los
    registros que cambiaron desde la última escritura.
    """

    def __init__(self, records_table, students_table,
                 write_debounce_seconds: Optional[float] = None):
        self.records_table = records_table
        self.students_table = students_table
        self._dirty: Set[Tuple[str, str]] = set()
        self._deleted: Set[Tuple[str, str]] = set()
        self._loading = True
        kwargs = {} if write_debounce_seconds is None else {"write_debounce_seconds": write_debounce_seconds}
        super().__init__(storage_path=None, **kwargs)
        # Con storage_path definido, el repositorio base agrupa y vuelca las escrituras.
        self.storage_path = f"dynamodb:{getattr(records_table, 'name', 'attendance')}"

        for item in scan_all(students_table):
            student = Student(item["id"], item["name"], item["enrolled_room"],
                              auto_registered=item.get("auto_registered", False))
            self._students[student.id] = student
        for item in scan_all(records_table):
            record = AttendanceRecord.from_dict(item)
            self._records[self._key(record.student_id, record.room_id)] = record
        self._loading = False
        # Los alumnos demo que no estaban en la tabla se escriben una vez.
        self.flush()

    def register_student(self, student: Student) -> None:
        super().register_student(student)
        self._dirty.add((student.id, student.enrolled_room))
        if not getattr(self, "_loading", True):
            self.students_table.put_item(Item=to_dynamo({
                "id": student.id,
                "name": student.name,
                "enrolled_room": student.enrolled_room,
                "auto_registered": student.auto_registered,
            }))

    def save_record(self, record: AttendanceRecord) -> None:
        self._dirty.add((record.student_id, record.room_id))
        super().save_record(record)

    def delete_record(self, student_id: str, room_id: str) -> bool:
        if self._records.pop(self._key(student_id, room_id), None) is None:
            return False
        self._dirty.discard((student_id, room_id))
        self._deleted.add((student_id, room_id))
        self.flush()
        return True

    def save_to_file(self, filepath: str) -> None:
        """Escribe en DynamoDB los registros que cambiaron y borra los quitados del tablero."""
        if getattr(self, "_loading", True):
            return
        for student_id, room_id in self._deleted:
            self.records_table.delete_item(Key={"room_id": room_id, "student_id": student_id})
        self._deleted.clear()
        for student_id, room_id in list(self._dirty):
            record = self._records.get(self._key(student_id, room_id))
            if record is not None:
                self.records_table.put_item(Item=to_dynamo(record.to_dict()))
        self._dirty.clear()

        # Alumnos del padrón que aún no estaban en la tabla (los demo, la primera vez).
        if not getattr(self, "_students_synced", False):
            stored = {item["id"] for item in scan_all(self.students_table)}
            for student in self._students.values():
                if student.id not in stored:
                    self.students_table.put_item(Item=to_dynamo({
                        "id": student.id,
                        "name": student.name,
                        "enrolled_room": student.enrolled_room,
                        "auto_registered": student.auto_registered,
                    }))
            self._students_synced = True

    def load_from_file(self, filepath: str) -> None:
        """Sin efecto: los registros se cargan de DynamoDB al crear el repositorio."""

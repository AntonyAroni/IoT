"""
Controlador HTTP: Consulta y Gestión de Asistencia Escolar.
Permite que el Dashboard de Aula en la laptop consulte el padrón y estados en tiempo real.
"""
import time

from fastapi import APIRouter, Depends, HTTPException
from .security import require_admin
from typing import List, Dict, Any
from ..repositories.base import IAttendanceRepository
from ..domain.attendance import AttendanceStatus

router = APIRouter(prefix="/api/v1/attendance", tags=["Attendance"])

def get_attendance_repo() -> IAttendanceRepository:
    from ..main import app_state
    return app_state.attendance_repo

@router.get("/room/{room_id}")
def get_room_attendance(room_id: str, repo: IAttendanceRepository = Depends(get_attendance_repo)) -> Dict[str, Any]:
    """Retorna la lista de asistencia y métricas del aula solicitada."""
    records = repo.get_room_records(room_id)
    students = repo.get_students_for_room(room_id)

    total_enrolled = len(students)
    confirmed_count = sum(1 for r in records if r.status.counts_as_attended)
    left_count = sum(1 for r in records if r.status == AttendanceStatus.LEFT_ROOM)
    approaching_count = sum(1 for r in records if r.status in (AttendanceStatus.APPROACHING, AttendanceStatus.AT_DOOR))

    return {
        "room_id": room_id,
        "total_enrolled": total_enrolled,
        "present_confirmed": confirmed_count,
        "left_room": left_count,
        "approaching": approaching_count,
        "attendance_rate_percent": round((confirmed_count / total_enrolled * 100) if total_enrolled > 0 else 0, 1),
        "records": [r.to_dict() for r in records]
    }

@router.post("/room/{room_id}/reset", dependencies=[Depends(require_admin)])
def reset_room_attendance(room_id: str, repo: IAttendanceRepository = Depends(get_attendance_repo)) -> Dict[str, str]:
    """Reinicia la asistencia del aula para iniciar una nueva clase o demo."""
    records = repo.get_room_records(room_id)
    for r in records:
        r.status = AttendanceStatus.ABSENT
        r.confirmed_at = None
        r.outside_since = None
        r.left_at = None
        r.reset_window()
        r.last_rssi = None
        repo.save_record(r)
    return {"status": "success", "message": f"Asistencia del aula {room_id} reiniciada."}

# Un alumno con lecturas en este margen sigue conectado y no se considera de una prueba anterior.
RECENT_ACTIVITY_SECONDS = 300.0

@router.delete("/room/{room_id}/student/{student_id}", dependencies=[Depends(require_admin)])
def remove_student_from_room(room_id: str, student_id: str,
                             repo: IAttendanceRepository = Depends(get_attendance_repo)) -> Dict[str, Any]:
    """Quita a un alumno del tablero del aula (su registro, no del padrón)."""
    if not repo.delete_record(student_id, room_id):
        raise HTTPException(status_code=404, detail=f"'{student_id}' no tiene registro en {room_id}.")
    return {"status": "success", "removed": [student_id]}

@router.post("/room/{room_id}/purge", dependencies=[Depends(require_admin)])
def purge_room_leftovers(room_id: str, repo: IAttendanceRepository = Depends(get_attendance_repo)) -> Dict[str, Any]:
    """
    Quita del tablero a los alumnos de pruebas anteriores.

    «Reiniciar» los deja como ausentes, y tras cada prueba la lista se llenaba de nombres que ya
    no estaban (alex, Jhonatan, EST_11...). Se quitan los registros de quien no está matriculado
    en el aula en el padrón y no ha enviado lecturas en los últimos minutos; los matriculados se
    quedan aunque estén ausentes, porque son la lista de la clase.
    """
    now = time.time()
    removed = []
    for record in repo.get_room_records(room_id):
        student = repo.get_student(record.student_id)
        enrolled = student is not None and not student.auto_registered and student.enrolled_room == room_id
        recent = now - (record.last_seen or 0.0) < RECENT_ACTIVITY_SECONDS
        if not enrolled and not recent and repo.delete_record(record.student_id, room_id):
            removed.append(record.student_id)
    return {"status": "success", "removed": removed}

@router.get("/students")
def get_all_students(repo: IAttendanceRepository = Depends(get_attendance_repo)) -> List[Dict[str, Any]]:
    """Retorna la lista de todos los estudiantes registrados en el sistema."""
    students = repo.get_all_students()
    return [{"id": s.id, "name": s.name, "enrolled_room": s.enrolled_room} for s in students]

from pydantic import BaseModel, Field
class StudentRegisterRequest(BaseModel):
    id: str = Field(..., description="Identificador único del estudiante (ej. EST_15)")
    name: str = Field(..., description="Nombre completo del estudiante")
    enrolled_room: str = Field(..., description="Aula asignada (ej. S302)")

@router.post("/students")
def register_student_endpoint(payload: StudentRegisterRequest, repo: IAttendanceRepository = Depends(get_attendance_repo)) -> Dict[str, Any]:
    """Registra dinámicamente un nuevo estudiante en el sistema."""
    from ..domain.attendance import Student
    student = Student(id=payload.id, name=payload.name, enrolled_room=payload.enrolled_room)
    repo.register_student(student)
    return {
        "status": "success",
        "message": f"Estudiante '{student.name}' registrado exitosamente.",
        "student": {"id": student.id, "name": student.name, "enrolled_room": student.enrolled_room}
    }

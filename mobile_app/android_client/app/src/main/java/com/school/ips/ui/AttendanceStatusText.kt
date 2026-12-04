package com.school.ips.ui

/**
 * Estado de asistencia en palabras del alumno. Lo usan la pantalla y la notificación del
 * servicio, para que digan lo mismo.
 */
data class AttendanceStatusText(val title: String, val detail: String, val colorHex: String)

fun attendanceStatusText(status: String, roomId: String): AttendanceStatusText {
    val aula = roomId.ifEmpty { "tu aula" }
    return when (status) {
        "ABSENT" -> AttendanceStatusText("⚪ Ausente", "Aún no te detectamos en $aula", "#94a3b8")
        "APPROACHING" -> AttendanceStatusText("🟡 En camino a $aula", "Entra al aula para registrar tu asistencia", "#fbbf24")
        "AT_DOOR" -> AttendanceStatusText("🟠 En la puerta de $aula", "Quédate dentro unos segundos para confirmar", "#fb923c")
        "PRESENT_CONFIRMED" -> AttendanceStatusText("🟢 Presente en $aula", "Tu asistencia está registrada", "#22c55e")
        "LEFT_ROOM" -> AttendanceStatusText("🟣 Saliste de $aula", "Tu asistencia sigue registrada. Vuelve para aparecer como presente", "#a855f7")
        else -> AttendanceStatusText(status, "", "#94a3b8")
    }
}

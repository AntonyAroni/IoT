package com.school.ips.tracking

import android.content.Context
import android.media.AudioAttributes
import android.speech.tts.TextToSpeech
import android.util.Log
import com.school.ips.network.MobileNavigationFeedback
import java.util.Locale

/**
 * Guía por voz: lee las indicaciones de la ruta (calculada con Dijkstra en el servidor) y avisa
 * de los cambios de asistencia, para usar la app sin mirar la pantalla.
 *
 * El servidor envía una indicación con cada escaneo y su distancia cambia en cada una ("Avanza
 * hacia el Salón 303 (4.32 m)", "(4.18 m)"...). Leerlas todas haría hablar al móvil sin parar,
 * así que solo se habla cuando cambia la indicación en sí (sin contar los números), con un
 * recordatorio cada [REMINDER_MS] mientras se va de camino.
 */
class VoiceGuide(context: Context) : TextToSpeech.OnInitListener {

    private val tts = TextToSpeech(context.applicationContext, this)
    private var ready = false
    var enabled = true
        set(value) {
            field = value
            if (!value) tts.stop()   // Silenciar corta también la frase en curso.
        }

    private var lastClueKey = ""
    private var lastClueSpokenAt = 0L
    private var lastStatus = ""

    override fun onInit(status: Int) {
        if (status != TextToSpeech.SUCCESS) {
            Log.w("VoiceGuide", "El motor de voz no está disponible ($status)")
            return
        }
        val spanish = Locale("es", "PE")
        val result = tts.setLanguage(spanish)
        if (result == TextToSpeech.LANG_MISSING_DATA || result == TextToSpeech.LANG_NOT_SUPPORTED) {
            tts.setLanguage(Locale("es"))
        }
        // Como un navegador: baja el volumen de la música mientras habla.
        tts.setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()
        )
        ready = true
    }

    fun onFeedback(feedback: MobileNavigationFeedback) {
        if (!enabled || !ready) {
            // Aun callada, se lleva la cuenta para no soltar todo lo acumulado al activarla.
            lastStatus = feedback.attendanceStatus
            return
        }

        // Un cambio de asistencia va primero: es lo que el alumno quiere saber.
        if (feedback.attendanceStatus != lastStatus) {
            val previous = lastStatus
            lastStatus = feedback.attendanceStatus
            attendanceAnnouncement(feedback.attendanceStatus, previous, feedback.attendanceRoomId)?.let {
                speak(it)
                lastClueSpokenAt = System.currentTimeMillis()
                return
            }
        }

        // Ya dentro del aula no hace falta guiar.
        if (feedback.attendanceStatus == "PRESENT_CONFIRMED") return

        val clue = spokenClue(feedback.activeClue)
        if (clue.isBlank()) return
        val key = clue.replace(Regex("[0-9]+"), "#")
        val now = System.currentTimeMillis()
        val changed = key != lastClueKey
        val reminderDue = !feedback.hasArrived && now - lastClueSpokenAt > REMINDER_MS
        if (changed || reminderDue) {
            lastClueKey = key
            lastClueSpokenAt = now
            speak(clue)
        }
    }

    private fun attendanceAnnouncement(status: String, previous: String, roomId: String): String? {
        val aula = roomForSpeech(roomId)
        return when (status) {
            "AT_DOOR" -> "Estás en la puerta de $aula. Quédate dentro unos segundos."
            "PRESENT_CONFIRMED" ->
                if (previous == "LEFT_ROOM") "Volviste a $aula." else "Asistencia registrada en $aula."
            "LEFT_ROOM" -> "Saliste de $aula. Tu asistencia sigue registrada."
            else -> null
        }
    }

    private fun speak(text: String) {
        tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "guia")
    }

    fun shutdown() {
        tts.stop()
        tts.shutdown()
    }

    companion object {
        private const val REMINDER_MS = 30_000L

        private val EMOJI = Regex("[\\x{1F000}-\\x{1FAFF}\\x{2600}-\\x{27BF}\\x{FE0F}\\x{200D}\\x{2640}\\x{2642}]")

        /** La indicación sin los emojis con que la adorna el servidor, para mostrarla en pantalla. */
        fun displayClue(clue: String): String = clue.replace(EMOJI, "").trim()

        /**
         * La indicación tal como debe sonar: sin emojis, "(12.35 m)" como "a unos 12 metros" y
         * "nivel(es)" según el número.
         */
        fun spokenClue(clue: String): String {
            var text = displayClue(clue)
            text = Regex("\\(?\\s*(\\d+)(?:[.,]\\d+)?\\s*m\\s*\\)?").replace(text) { m ->
                val metros = m.groupValues[1].toInt()
                if (metros <= 1) "a menos de un metro" else "a unos $metros metros"
            }
            text = Regex("(\\d+) nivel\\(es\\)").replace(text) { m ->
                val n = m.groupValues[1]
                if (n == "1") "1 nivel" else "$n niveles"
            }
            return text.replace("...", ".").trim()
        }

        /** "S303" se lee como "el aula 303". */
        fun roomForSpeech(roomId: String): String {
            val digits = roomId.filter { it.isDigit() }
            return if (digits.isEmpty()) "tu aula" else "el aula $digits"
        }
    }
}

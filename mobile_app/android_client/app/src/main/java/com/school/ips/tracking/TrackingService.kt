package com.school.ips.tracking

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import com.school.ips.network.MobileNavigationFeedback
import com.school.ips.network.WebSocketClientManager
import com.school.ips.scanner.WifiReading
import com.school.ips.scanner.WifiScannerService
import com.school.ips.ui.MainActivity
import com.school.ips.ui.attendanceStatusText
import org.json.JSONObject

/**
 * Servicio en primer plano que escanea el Wi-Fi y mantiene la conexión con el servidor.
 *
 * Antes ambos vivían en la pantalla principal y morían con ella: con la pantalla apagada o la
 * app en segundo plano el móvil dejaba de enviar escaneos y se desconectaba. En la prueba del
 * 06/11 un móvil se reconectó 1.373 veces y había que mantener la app abierta en la mano, lo
 * que no sirve en una clase. Aquí siguen funcionando con el móvil bloqueado en el bolsillo,
 * con una notificación permanente que muestra el estado de asistencia.
 *
 * La pantalla se enlaza al servicio solo para mostrar lo que pasa y para calibrar.
 */
class TrackingService : Service() {

    /** Lo que la pantalla quiere saber mientras está abierta. Todo llega en el hilo principal. */
    interface Listener {
        fun onScan(readings: List<WifiReading>, scanTimestampUs: Long)
        fun onFeedback(feedback: MobileNavigationFeedback)
        fun onConnectionChanged(connected: Boolean, error: String?)
    }

    inner class LocalBinder : Binder() {
        val service: TrackingService get() = this@TrackingService
    }

    private val binder = LocalBinder()
    private lateinit var scanner: WifiScannerService
    private var wsClient: WebSocketClientManager? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private lateinit var voiceGuide: VoiceGuide

    /** Guía por voz activada. Se recuerda entre sesiones. */
    var voiceEnabled: Boolean
        get() = voiceGuide.enabled
        set(value) {
            voiceGuide.enabled = value
            getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(PREF_VOICE, value).apply()
        }

    // Configuración vigente de la sesión, para no reconectar si no cambia.
    private var serverWsUrl = ""
    private var studentId = ""
    private var deviceToken = ""
    var targetRoomId = ""
        private set

    var listener: Listener? = null

    /** Posición real a enviar con cada escaneo durante una prueba de precisión (o null). */
    var truthProvider: (() -> JSONObject?)? = null

    // Último estado conocido, para que la pantalla lo pinte al volver a abrirse.
    var lastFeedback: MobileNavigationFeedback? = null
        private set
    var isConnected = false
        private set
    var lastConnectionError: String? = null
        private set

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        voiceGuide = VoiceGuide(this).apply {
            enabled = getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(PREF_VOICE, true)
        }
        scanner = WifiScannerService(this) { readings, scanTimestampUs ->
            val readingsMap = readings.associate { it.bssid to it.rssi.toDouble() }
            // Potencia del AP del aula destino. Sin este dato el servidor deriva el RSSI de la
            // posición estimada y el tablero del docente acaba mostrando un valor calculado
            // como si fuera una medición de radio.
            val roomApRssi = strongestRssiForRoom(readings, targetRoomId)
            wsClient?.sendScanVector(readingsMap, targetRoomId, roomApRssi, truthProvider?.invoke())
            listener?.onScan(readings, scanTimestampUs)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopTracking()
            return START_NOT_STICKY
        }
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
        } else 0
        ServiceCompat.startForeground(this, NOTIFICATION_ID, buildNotification("Iniciando…", ""), type)

        // Sin el procesador despierto, el escaneo programado cada 1,5 s se detiene al bloquear
        // el móvil. Se libera al detener el servicio.
        if (wakeLock == null) {
            val power = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "ips:asistencia").apply {
                setReferenceCounted(false)
                acquire()
            }
        }
        scanner.startContinuousScanning()
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder = binder

    /**
     * Conecta (o reconecta) con el servidor para este alumno. Si nada cambió, no hace nada:
     * la pantalla lo llama cada vez que se abre.
     */
    fun configure(serverWsUrl: String, studentId: String, deviceToken: String, targetRoomId: String) {
        this.targetRoomId = targetRoomId
        if (serverWsUrl == this.serverWsUrl && studentId == this.studentId &&
            deviceToken == this.deviceToken && wsClient != null) {
            return
        }
        this.serverWsUrl = serverWsUrl
        this.studentId = studentId
        this.deviceToken = deviceToken
        lastFeedback = null

        wsClient?.disconnect()
        wsClient = WebSocketClientManager(
            serverWsUrl = serverWsUrl,
            studentId = studentId,
            deviceToken = deviceToken,
            onFeedbackReceived = { feedback ->
                lastFeedback = feedback
                val text = attendanceStatusText(feedback.attendanceStatus, feedback.attendanceRoomId)
                updateNotification(text.title, text.detail)
                voiceGuide.onFeedback(feedback)
                listener?.onFeedback(feedback)
            },
            onStatusChanged = { connected, error ->
                isConnected = connected
                lastConnectionError = error
                if (!connected) updateNotification("Sin conexión con el servidor", error ?: "Reintentando…")
                listener?.onConnectionChanged(connected, error)
            }
        )
        wsClient?.connect()
    }

    private fun stopTracking() {
        scanner.stopScanning()
        wsClient?.disconnect()
        wsClient = null
        serverWsUrl = ""
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        scanner.stopScanning()
        wsClient?.disconnect()
        voiceGuide.shutdown()
        wakeLock?.let { if (it.isHeld) it.release() }
        super.onDestroy()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val channel = NotificationChannel(CHANNEL_ID, "Registro de asistencia", NotificationManager.IMPORTANCE_LOW).apply {
            description = "Estado de tu asistencia mientras la app escanea el Wi-Fi"
            setShowBadge(false)
        }
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(channel)
    }

    private fun buildNotification(title: String, text: String): Notification {
        val openApp = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, TrackingService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentTitle(title)
            .setContentText(text)
            .setContentIntent(openApp)
            .addAction(0, "Detener", stop)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    private fun updateNotification(title: String, text: String) {
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
            .notify(NOTIFICATION_ID, buildNotification(title, text))
    }

    companion object {
        private const val CHANNEL_ID = "asistencia"
        private const val PREFS = "ips_config"
        private const val PREF_VOICE = "voice_enabled"
        private const val NOTIFICATION_ID = 1
        const val ACTION_STOP = "com.school.ips.tracking.STOP"

        /**
         * Localiza la potencia del punto de acceso del aula destino dentro de un escaneo.
         *
         * Los AP de aula siguen el convenio de nombre `AP_AULA_<numero>` en el SSID, y en el
         * radio-mapa sintético el BSSID `ap_p<piso>_room<indice>`. Se acepta cualquiera de los dos
         * para que funcione tanto con la infraestructura real como con el simulador.
         *
         * Devuelve null si el AP del aula no aparece en el escaneo, que es lo correcto: el servidor
         * marcará entonces el RSSI como estimado en lugar de presentarlo como medido.
         */
        fun strongestRssiForRoom(readings: List<WifiReading>, roomId: String): Double? {
            // "S302" -> piso 3, aula 02
            val digits = roomId.filter { it.isDigit() }
            if (digits.length < 3) return null
            val floor = digits.first()
            val roomIndex = digits.substring(1)

            val bssidConvention = "ap_p${floor}_room${roomIndex}"
            val ssidConvention = "AP_AULA_${floor}${roomIndex}"

            return readings
                .filter { it.bssid.equals(bssidConvention, ignoreCase = true) ||
                          it.ssid.equals(ssidConvention, ignoreCase = true) }
                .maxByOrNull { it.rssi }
                ?.rssi
                ?.toDouble()
        }
    }
}

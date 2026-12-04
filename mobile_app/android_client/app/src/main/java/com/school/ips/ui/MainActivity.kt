package com.school.ips.ui

import android.Manifest
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.view.View
import android.widget.*
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.school.ips.R
import com.school.ips.calibration.CalibratorManager
import com.school.ips.network.MobileNavigationFeedback
import com.school.ips.scanner.WifiReading
import com.school.ips.tracking.TrackingService
import com.school.ips.tracking.VoiceGuide
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {

    private val permissionRequestCode = 1001

    private var calibrator: CalibratorManager? = null

    // El escaneo y la conexión viven en TrackingService, que sigue con la pantalla apagada.
    // La pantalla se enlaza a él para mostrar el estado y calibrar.
    private var tracking: TrackingService? = null
    private var isBound = false
    private var serverWsUrl: String = ""
    private val trackingConnection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            val service = (binder as TrackingService.LocalBinder).service
            tracking = service
            service.listener = trackingListener
            service.truthProvider = { if (cbGroundTruth.isChecked) currentTruth() else null }
            if (serverWsUrl.isNotEmpty()) {
                service.configure(serverWsUrl, currentStudentId, currentDeviceToken, currentTargetRoomId)
            }
            renderVoiceButton(service.voiceEnabled)
            // Al volver a abrir la app, pintar lo último que sabe el servicio.
            service.lastFeedback?.let { renderFeedback(it) }
            if (service.isConnected) renderConnection(true, null)
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            tracking = null
        }
    }
    private val trackingListener = object : TrackingService.Listener {
        override fun onScan(readings: List<WifiReading>, scanTimestampUs: Long) {
            latestWifiReadings = readings
            latestScanTimestampUs = scanTimestampUs
            trackScanHealth(readings, scanTimestampUs)
            if (isAutoCapturing) captureAutoSample(readings, scanTimestampUs)
        }

        override fun onFeedback(feedback: MobileNavigationFeedback) = renderFeedback(feedback)

        override fun onConnectionChanged(connected: Boolean, error: String?) = renderConnection(connected, error)
    }

    // UI Elements - Cabecera y Servidor
    private lateinit var tvServerInfo: TextView
    private lateinit var tvConnectionStatus: TextView
    private lateinit var btnConfigServer: Button

    // UI Elements - Identidad de Alumno
    private lateinit var tvStudentInfo: TextView
    private lateinit var tvTargetRoomInfo: TextView
    private lateinit var btnConfigUser: Button

    // UI Elements - Navegación
    private lateinit var tvCurrentFloor: TextView
    private lateinit var tvActiveClue: TextView
    private lateinit var tvDistance: TextView
    private lateinit var progressBarNav: ProgressBar
    private lateinit var btnVoiceGuide: ImageButton
    private lateinit var tvAttendanceStatus: TextView
    private lateinit var tvAttendanceDetail: TextView
    private lateinit var viewStatusDot: View
    private lateinit var tvScanWarning: TextView

    // Aula donde el servidor evalúa la asistencia (la asignada), tal como la informa.
    private var attendanceRoomId: String = ""

    // Salud del escaneo, para avisar al alumno cuando su móvil no puede medir. En campo, móviles
    // sin ubicación, sin permiso o con la limitación de escaneo activa parecían funcionar y el
    // servidor los ubicaba en el piso 1 o con escaneos de hace un minuto.
    private var lastScanTimestampUs: Long = 0L
    private var lastNewScanAtMs: Long = 0L
    private var lastReadingsCount: Int = -1
    private val healthHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private val healthCheck = object : Runnable {
        override fun run() {
            refreshScanWarning()
            healthHandler.postDelayed(this, HEALTH_CHECK_INTERVAL_MS)
        }
    }

    // UI Elements - Calibrador
    private lateinit var btnToggleCalibrator: Button
    private lateinit var layoutCalibrator: LinearLayout
    private lateinit var btnTakeSample: Button
    private lateinit var btnUploadCalibration: Button
    private lateinit var tvSampleCounter: TextView
    private lateinit var etRpId: EditText
    private lateinit var etAdminToken: EditText
    private lateinit var etCoordX: EditText
    private lateinit var etCoordY: EditText
    private lateinit var spinnerFloor: Spinner
    private lateinit var cbRecalibrate: CheckBox
    private lateinit var spinnerGridPoint: Spinner
    private lateinit var cbGroundTruth: CheckBox

    // Puntos de la cuadrícula del piso elegido, en el orden del desplegable (sin la opción libre).
    private var gridPoints: List<CalibratorManager.GridPoint> = emptyList()

    // Configuración y Persistencia
    private val prefs by lazy { getSharedPreferences("ips_config", Context.MODE_PRIVATE) }
    private var currentServerIp: String = ""
    private val currentServerPort: Int = 8000

    // Identidad del alumno y aula asignada. Estaban fijados como constantes, de modo que todo
    // dispositivo con el APK instalado se identificaba como el mismo alumno. Se persisten en
    // SharedPreferences igual que la IP del servidor.
    //
    // El token del dispositivo es lo que convierte esa identidad en verificable: lo entrega el
    // servidor al dar de alta el móvil y se presenta en el handshake. Mientras el servidor no
    // tenga ningún dispositivo registrado puede quedar vacío; en cuanto se registra el primero,
    // conectar sin él devuelve un cierre 4401.
    private var currentStudentId: String = DEFAULT_STUDENT_ID
    private var currentDeviceToken: String = ""
    private var currentTargetRoomId: String = DEFAULT_ROOM_ID

    // Buffer de últimas lecturas Wi-Fi recibidas
    private var latestWifiReadings: List<WifiReading> = emptyList()
    // Marca de tiempo del escaneo del sistema al que pertenece `latestWifiReadings`.
    private var latestScanTimestampUs: Long = 0L
    private var isAutoCapturing = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        loadSavedServerConfig()
        initViews()
        initServices()
        checkAndRequestPermissions()

        // Si es la primera vez o no hay IP guardada, solicitarla al usuario
        if (currentServerIp.isEmpty()) {
            showServerConfigDialog(isFirstRun = true)
        }
    }

    private fun loadSavedServerConfig() {
        currentServerIp = prefs.getString("server_ip", "") ?: ""
        currentStudentId = prefs.getString("student_id", DEFAULT_STUDENT_ID) ?: DEFAULT_STUDENT_ID
        currentTargetRoomId = prefs.getString("target_room_id", DEFAULT_ROOM_ID) ?: DEFAULT_ROOM_ID
        currentDeviceToken = prefs.getString("device_token", "") ?: ""
    }

    private fun initViews() {
        tvServerInfo = findViewById(R.id.tvServerInfo)
        tvConnectionStatus = findViewById(R.id.tvConnectionStatus)
        btnConfigServer = findViewById(R.id.btnConfigServer)

        tvStudentInfo = findViewById(R.id.tvStudentInfo)
        tvTargetRoomInfo = findViewById(R.id.tvTargetRoomInfo)
        btnConfigUser = findViewById(R.id.btnConfigUser)

        tvCurrentFloor = findViewById(R.id.tvCurrentFloor)
        tvActiveClue = findViewById(R.id.tvActiveClue)
        tvDistance = findViewById(R.id.tvDistance)
        progressBarNav = findViewById(R.id.progressBarNav)
        btnVoiceGuide = findViewById(R.id.btnVoiceGuide)
        btnVoiceGuide.setOnClickListener {
            val service = tracking ?: return@setOnClickListener
            service.voiceEnabled = !service.voiceEnabled
            renderVoiceButton(service.voiceEnabled)
            Toast.makeText(
                this,
                if (service.voiceEnabled) "Guía por voz activada" else "Guía por voz silenciada",
                Toast.LENGTH_SHORT
            ).show()
        }
        tvAttendanceStatus = findViewById(R.id.tvAttendanceStatus)
        tvAttendanceDetail = findViewById(R.id.tvAttendanceDetail)
        viewStatusDot = findViewById(R.id.viewStatusDot)
        tvScanWarning = findViewById(R.id.tvScanWarning)

        btnToggleCalibrator = findViewById(R.id.btnToggleCalibrator)
        layoutCalibrator = findViewById(R.id.layoutCalibrator)
        btnTakeSample = findViewById(R.id.btnTakeSample)
        btnUploadCalibration = findViewById(R.id.btnUploadCalibration)
        tvSampleCounter = findViewById(R.id.tvSampleCounter)
        etRpId = findViewById(R.id.etRpId)
        etAdminToken = findViewById(R.id.etAdminToken)
        etAdminToken.setText(prefs.getString("admin_token", "") ?: "")
        etCoordX = findViewById(R.id.etCoordX)
        etCoordY = findViewById(R.id.etCoordY)
        spinnerFloor = findViewById(R.id.spinnerFloor)
        cbRecalibrate = findViewById(R.id.cbRecalibrate)
        spinnerGridPoint = findViewById(R.id.spinnerGridPoint)
        cbGroundTruth = findViewById(R.id.cbGroundTruth)
        cbGroundTruth.setOnCheckedChangeListener { _, checked ->
            if (checked && currentTruth() == null) {
                cbGroundTruth.isChecked = false
                Toast.makeText(this, "Elige primero el punto donde estás (ID, X e Y).", Toast.LENGTH_LONG).show()
            } else if (checked) {
                Toast.makeText(this, "Grabando tus escaneos en ${etRpId.text}. Quédate en el punto.", Toast.LENGTH_LONG).show()
            }
        }

        updateUserUI()

        val floorAdapter = ArrayAdapter(
            this,
            android.R.layout.simple_spinner_dropdown_item,
            arrayOf("Piso 1", "Piso 2", "Piso 3", "Piso 4")
        )
        spinnerFloor.adapter = floorAdapter

        // El piso se recuerda entre envíos y entre sesiones: en campo, un punto del 3.er piso
        // llegó como piso 1 porque el selector volvía al primero.
        spinnerFloor.setSelection(prefs.getInt("calib_floor_index", 0))
        spinnerFloor.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                prefs.edit().putInt("calib_floor_index", position).apply()
                loadGridPoints()
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }

        // Elegir un punto de la lista rellena ID y coordenadas; la primera opción deja escribirlos.
        spinnerGridPoint.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                val point = gridPoints.getOrNull(position - 1) ?: return
                // Cambiar de punto mientras se graba registraría el camino hasta el nuevo con su
                // posición: la grabación se para y se reactiva al llegar.
                if (cbGroundTruth.isChecked && point.rpId != etRpId.text.toString().trim()) {
                    cbGroundTruth.isChecked = false
                    Toast.makeText(this@MainActivity, "Grabación pausada: márcala de nuevo al llegar al punto.", Toast.LENGTH_LONG).show()
                }
                etRpId.setText(point.rpId)
                etCoordX.setText(point.x.toString())
                etCoordY.setText(point.y.toString())
            }
            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }
        setGridOptions(emptyList(), "— Punto libre (sin conexión con el servidor) —")

        btnConfigServer.setOnClickListener {
            showServerConfigDialog(isFirstRun = false)
        }

        btnConfigUser.setOnClickListener {
            showUserConfigDialog()
        }

        btnToggleCalibrator.setOnClickListener {
            if (layoutCalibrator.visibility == View.VISIBLE) {
                layoutCalibrator.visibility = View.GONE
                btnToggleCalibrator.text = "Modo Calibrador (Offline)"
            } else {
                layoutCalibrator.visibility = View.VISIBLE
                btnToggleCalibrator.text = "Volver a Navegación"
                loadGridPoints()
            }
        }
    }

    private fun updateUserUI() {
        tvStudentInfo.text = "Alumno: $currentStudentId"
        // La asistencia se marca en el aula asignada; el destino solo guía la ruta.
        tvTargetRoomInfo.text = when {
            attendanceRoomId.isEmpty() -> "Navegar a: Aula $currentTargetRoomId"
            attendanceRoomId == currentTargetRoomId -> "Tu aula: $attendanceRoomId"
            else -> "Tu aula: $attendanceRoomId · Navegar a: $currentTargetRoomId"
        }
    }

    /** Estado de asistencia en palabras del alumno, con un color por estado. */
    private fun showAttendance(status: String, roomId: String) {
        val text = attendanceStatusText(status, roomId)
        tvAttendanceStatus.text = text.title
        val color = android.graphics.Color.parseColor(text.colorHex)
        tvAttendanceStatus.setTextColor(color)
        viewStatusDot.backgroundTintList = android.content.res.ColorStateList.valueOf(color)
        tvAttendanceDetail.text = text.detail
    }

    /** Anota si llegó un escaneo nuevo y cuántas redes trae, y actualiza el aviso. */
    private fun trackScanHealth(readings: List<WifiReading>, scanTimestampUs: Long) {
        if (scanTimestampUs != lastScanTimestampUs || lastNewScanAtMs == 0L) {
            lastScanTimestampUs = scanTimestampUs
            lastNewScanAtMs = System.currentTimeMillis()
        }
        lastReadingsCount = readings.size
        refreshScanWarning()
    }

    /**
     * Motivo por el que el móvil no puede medir bien, o null si todo está en orden. Va del
     * problema más básico al más sutil: sin permiso no hay escaneo; sin ubicación llega vacío;
     * con la limitación de búsqueda Android repite el mismo escaneo durante medio minuto o más.
     */
    private fun scanProblem(): String? {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
            != PackageManager.PERMISSION_GRANTED) {
            return "Da permiso de ubicación a la app: sin él Android no deja ver las redes Wi-Fi."
        }
        val location = getSystemService(Context.LOCATION_SERVICE) as android.location.LocationManager
        val locationOn = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            location.isLocationEnabled
        } else {
            location.isProviderEnabled(android.location.LocationManager.GPS_PROVIDER) ||
                location.isProviderEnabled(android.location.LocationManager.NETWORK_PROVIDER)
        }
        if (!locationOn) {
            return "Activa la ubicación (GPS) del móvil: sin ella los escaneos Wi-Fi llegan vacíos."
        }
        val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as android.net.wifi.WifiManager
        if (!wifi.isWifiEnabled) {
            return "Activa el Wi-Fi del móvil."
        }
        if (lastReadingsCount == 0) {
            return "No se detectan redes Wi-Fi. Revisa la ubicación y el permiso de ubicación de la app."
        }
        if (lastNewScanAtMs > 0 && System.currentTimeMillis() - lastNewScanAtMs > STALE_SCAN_MS) {
            return "Tu móvil está limitando el escaneo Wi-Fi y la asistencia tardará en marcarse. " +
                "Desactiva «Limitación de búsqueda de Wi-Fi» en Opciones de desarrollador."
        }
        return null
    }

    private fun refreshScanWarning() {
        val problem = scanProblem()
        tvScanWarning.text = problem ?: ""
        tvScanWarning.visibility = if (problem == null) View.GONE else View.VISIBLE
    }

    private fun initServices() {
        updateServerConnection()

        // Un toque inicia la captura automática: cada escaneo NUEVO de Android aporta una
        // muestra hasta llegar a 15. Pulsar 15 veces era inviable, porque Android repite la
        // misma ráfaga hasta que vuelve a escanear y la app la rechazaba con razón.
        btnTakeSample.setOnClickListener {
            if (calibrator == null) {
                Toast.makeText(this, "Servicio de calibración no inicializado", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (isAutoCapturing) {
                stopAutoCapture("Captura detenida")
            } else {
                isAutoCapturing = true
                btnTakeSample.text = "Capturando… (toca para detener)"
                tvSampleCounter.text = "Muestras recolectadas: ${calibrator?.sampleCount() ?: 0} / $SAMPLES_PER_POINT — quédate quieto"
                if (latestWifiReadings.isNotEmpty()) captureAutoSample(latestWifiReadings, latestScanTimestampUs)
            }
        }

        btnUploadCalibration.setOnClickListener {
            val rpId = etRpId.text.toString().trim()
            val floor = spinnerFloor.selectedItemPosition + 1
            if (rpId.isEmpty()) {
                Toast.makeText(this, "Ingresa un ID para el punto (ej. RP_S302_Center)", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (currentServerIp.isEmpty()) {
                Toast.makeText(this, "Configura primero la IP de la laptop.", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }

            // Las coordenadas son obligatorias: un punto de referencia sin posición real no
            // sirve para nada, ni para el WKNN ni para la validación. Antes estaban fijadas en
            // el código y las capturas de campo se guardaban todas en (10.0, 2.0).
            val coordX = parseCoordinate(etCoordX.text.toString())
            val coordY = parseCoordinate(etCoordY.text.toString())
            if (coordX == null || coordY == null) {
                Toast.makeText(
                    this,
                    "Indica las coordenadas X e Y del punto, en metros. Sin posición real la " +
                        "huella no sirve como punto de referencia.",
                    Toast.LENGTH_LONG
                ).show()
                return@setOnClickListener
            }

            val cal = calibrator
            if (cal == null) {
                Toast.makeText(this, "Servicio de calibración no inicializado", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }

            // Con pocas muestras la huella refleja un instante, no el sitio: los dos primeros
            // puntos de campo llegaron con 1 y 2 muestras porque nada lo impedía.
            val samples = cal.sampleCount()
            if (samples < SAMPLES_PER_POINT) {
                Toast.makeText(
                    this,
                    "Faltan muestras: $samples / $SAMPLES_PER_POINT. Toca 'Capturar' y espera.",
                    Toast.LENGTH_LONG
                ).show()
                return@setOnClickListener
            }

            val posX = coordX
            val posY = coordY

            val adminToken = etAdminToken.text.toString().trim()
            prefs.edit().putString("admin_token", adminToken).apply()

            CoroutineScope(Dispatchers.Main).launch {
                val result = cal.uploadCalibrationPoint(
                    rpId = rpId,
                    floorNumber = floor,
                    x = posX,
                    y = posY,
                    label = "Punto Calibrado $rpId (${posX}m, ${posY}m)",
                    roomId = currentTargetRoomId.ifEmpty { null },
                    adminToken = adminToken,
                    deviceId = calibrationDeviceId(),
                    replace = cbRecalibrate.isChecked
                )
                if (result.isSuccess) {
                    tvSampleCounter.text = "Muestras recolectadas: 0 / $SAMPLES_PER_POINT"
                    // Recalibrar es para un punto concreto: el siguiente vuelve a combinarse.
                    cbRecalibrate.isChecked = false
                    Toast.makeText(this@MainActivity, "${result.getOrNull()}", Toast.LENGTH_LONG).show()
                    loadGridPoints(keepRpId = rpId)
                } else {
                    Toast.makeText(this@MainActivity, "Error al subir: ${result.exceptionOrNull()?.message}", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    private fun updateServerConnection() {
        if (currentServerIp.isEmpty()) {
            tvServerInfo.text = "Servidor: Toca 'Cambiar IP'"
            tvConnectionStatus.text = "● Sin IP"
            tvConnectionStatus.setTextColor(ContextCompat.getColor(this, android.R.color.holo_red_dark))
            return
        }

        tvServerInfo.text = "Servidor: $currentServerIp"
        tvConnectionStatus.text = "● Conectando..."
        tvConnectionStatus.setTextColor(ContextCompat.getColor(this, android.R.color.holo_orange_dark))

        var cleanHost = currentServerIp.trim()
        if (cleanHost.contains("/")) {
            val prefix = if (cleanHost.startsWith("https://")) "https://" else if (cleanHost.startsWith("http://")) "http://" else ""
            val withoutPrefix = cleanHost.removePrefix("https://").removePrefix("http://")
            val hostPart = withoutPrefix.split("/")[0]
            cleanHost = prefix + hostPart
        }

        val serverHttpUrl: String
        val serverWsUrl: String

        if (cleanHost.startsWith("https://")) {
            serverHttpUrl = cleanHost
            serverWsUrl = cleanHost.replaceFirst("https://", "wss://")
        } else if (cleanHost.startsWith("http://")) {
            serverHttpUrl = cleanHost
            serverWsUrl = cleanHost.replaceFirst("http://", "ws://")
        } else if (cleanHost.contains(".trycloudflare.com") || cleanHost.contains(".ngrok")) {
            serverHttpUrl = "https://$cleanHost"
            serverWsUrl = "wss://$cleanHost"
        } else if (cleanHost.contains(":")) {
            serverHttpUrl = "http://$cleanHost"
            serverWsUrl = "ws://$cleanHost"
        } else {
            serverHttpUrl = "http://$cleanHost:$currentServerPort"
            serverWsUrl = "ws://$cleanHost:$currentServerPort"
        }

        tvServerInfo.text = "Servidor: ${serverHttpUrl.replace("http://", "").replace("https://", "")}"
        tvConnectionStatus.text = "● Conectando..."
        tvConnectionStatus.setTextColor(ContextCompat.getColor(this, android.R.color.holo_orange_dark))

        calibrator = CalibratorManager(serverHttpUrl)

        // La conexión la abre el servicio; si aún no está enlazado, lo hará al enlazarse.
        this.serverWsUrl = serverWsUrl
        tracking?.configure(serverWsUrl, currentStudentId, currentDeviceToken, currentTargetRoomId)
    }

    private fun renderFeedback(feedback: MobileNavigationFeedback) {
        tvCurrentFloor.text = "Piso ${feedback.floorNumber}"
        tvActiveClue.text = VoiceGuide.displayClue(feedback.activeClue)
        tvDistance.text = String.format(java.util.Locale.US, "%.2f m restantes", feedback.distanceMeters)
        progressBarNav.progress = feedback.progressPercentage.toInt()
        // Antes se mostraba el código del servidor ("PRESENT_CONFIRMED") y el texto se ponía
        // verde al llegar sin volver nunca atrás: quien salía del aula seguía viéndose presente.
        // Ahora cada estado tiene sus palabras y su color.
        showAttendance(feedback.attendanceStatus, feedback.attendanceRoomId)
        if (feedback.attendanceRoomId.isNotEmpty() && feedback.attendanceRoomId != attendanceRoomId) {
            attendanceRoomId = feedback.attendanceRoomId
            updateUserUI()
        }
    }

    private fun renderVoiceButton(enabled: Boolean) {
        btnVoiceGuide.setImageResource(if (enabled) R.drawable.ic_volume_on else R.drawable.ic_volume_off)
        btnVoiceGuide.contentDescription =
            if (enabled) "Silenciar la guía por voz" else "Activar la guía por voz"
    }

    private fun renderConnection(connected: Boolean, error: String?) {
        if (connected) {
            tvConnectionStatus.text = "● Conectado"
            tvConnectionStatus.setTextColor(ContextCompat.getColor(this, android.R.color.holo_green_dark))
        } else {
            val detail = if (!error.isNullOrEmpty()) " ($error)" else ""
            tvConnectionStatus.text = "● Desconectado$detail"
            tvConnectionStatus.setTextColor(ContextCompat.getColor(this, android.R.color.holo_red_dark))
        }
    }

    private fun showUserConfigDialog() {
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 24, 48, 24)
        }

        val etStudent = EditText(this).apply {
            hint = "ID Estudiante (ej. EST_01, EST_02, EST_08)"
            setText(currentStudentId)
            setSingleLine()
        }

        val etRoom = EditText(this).apply {
            // Solo para la ruta: la asistencia se marca en el aula asignada en el servidor.
            hint = "Aula a la que navegar (ej. S302)"
            setText(currentTargetRoomId)
            setSingleLine()
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = 24 }
        }

        val etToken = EditText(this).apply {
            hint = "Token del dispositivo (lo entrega el docente al darlo de alta)"
            setText(currentDeviceToken)
            setSingleLine()
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = 24 }
        }

        layout.addView(etStudent)
        layout.addView(etRoom)
        layout.addView(etToken)

        AlertDialog.Builder(this)
            .setTitle("Perfil de Alumno / Dispositivo")
            .setMessage(
                "Personaliza tu usuario para conectar múltiples móviles a la vez sin " +
                    "interferencias. Si el servidor exige registro, pega aquí el token que te " +
                    "dieron al dar de alta este dispositivo."
            )
            .setView(layout)
            .setPositiveButton("Guardar") { _, _ ->
                val newStudent = etStudent.text.toString().trim()
                val newRoom = etRoom.text.toString().trim().uppercase()

                // El servidor cierra el handshake con el código 4400 si el identificador no
                // cumple [A-Za-z0-9_-]{1,32}. Validarlo aquí evita que el alumno vea una
                // desconexión sin explicación.
                if (!newStudent.matches(IDENTIFIER_REGEX) || !newRoom.matches(IDENTIFIER_REGEX)) {
                    Toast.makeText(
                        this,
                        "El ID de alumno y el aula solo admiten letras, números, guion y guion bajo (máx. 32).",
                        Toast.LENGTH_LONG
                    ).show()
                    return@setPositiveButton
                }

                if (newStudent.isNotEmpty() && newRoom.isNotEmpty()) {
                    currentStudentId = newStudent
                    currentTargetRoomId = newRoom
                    currentDeviceToken = etToken.text.toString().trim()
                    prefs.edit()
                        .putString("student_id", currentStudentId)
                        .putString("target_room_id", currentTargetRoomId)
                        .putString("device_token", currentDeviceToken)
                        .apply()
                    updateUserUI()
                    updateServerConnection()
                    Toast.makeText(this, "Conectando como $currentStudentId destino $currentTargetRoomId", Toast.LENGTH_SHORT).show()
                }
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun showServerConfigDialog(isFirstRun: Boolean = false) {
        val input = EditText(this).apply {
            hint = "Ej. 192.168.1.50 o URL de túnel"
            setText(currentServerIp)
            setSingleLine()
            setPadding(48, 36, 48, 36)
        }

        AlertDialog.Builder(this)
            .setTitle("Servidor IPS (Laptop o Túnel)")
            .setMessage("Ingresa la IP local de tu laptop (ej. 192.168.1.50) o la URL de túnel Cloudflare/ngrok:")
            .setView(input)
            .setPositiveButton("Guardar y Conectar") { _, _ ->
                val entered = input.text.toString().trim()
                if (entered.isNotEmpty()) {
                    currentServerIp = entered
                    prefs.edit().putString("server_ip", currentServerIp).apply()
                    updateServerConnection()
                    Toast.makeText(this, "Guardado: $currentServerIp", Toast.LENGTH_SHORT).show()
                }
            }
            .setNegativeButton(if (isFirstRun) "Configurar luego" else "Cancelar") { dialog, _ ->
                dialog.dismiss()
            }
            .setCancelable(!isFirstRun)
            .show()
    }


    private fun checkAndRequestPermissions() {
        val permissions = mutableListOf(
            Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION,
            Manifest.permission.ACCESS_WIFI_STATE,
            Manifest.permission.CHANGE_WIFI_STATE
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            permissions.add(Manifest.permission.NEARBY_WIFI_DEVICES)
            // Para la notificación del servicio. Si se niega, el servicio funciona igual; solo
            // no se ve su notificación.
            permissions.add(Manifest.permission.POST_NOTIFICATIONS)
        }

        val missing = permissions.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }

        if (missing.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, missing.toTypedArray(), permissionRequestCode)
        } else {
            startScanningPipeline()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != permissionRequestCode) return
        // Lo indispensable es la ubicación precisa: sin ella Android no entrega las redes Wi-Fi.
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
            == PackageManager.PERMISSION_GRANTED) {
            startScanningPipeline()
        } else {
            Toast.makeText(this, "Los permisos de ubicación y Wi-Fi son indispensables.", Toast.LENGTH_LONG).show()
        }
    }

    /** Arranca el servicio que escanea y se conecta, y enlaza la pantalla a él. */
    private fun startScanningPipeline() {
        val intent = Intent(this, TrackingService::class.java)
        ContextCompat.startForegroundService(this, intent)
        if (!isBound) {
            isBound = bindService(intent, trackingConnection, Context.BIND_AUTO_CREATE)
        }
        askToIgnoreBatteryOptimizations()
    }

    /**
     * Pide una vez que el sistema no duerma la app para ahorrar batería. Varios fabricantes
     * (Huawei, Xiaomi) detienen los servicios en segundo plano aunque tengan notificación.
     */
    private fun askToIgnoreBatteryOptimizations() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M || prefs.getBoolean("battery_asked", false)) return
        val power = getSystemService(Context.POWER_SERVICE) as android.os.PowerManager
        if (power.isIgnoringBatteryOptimizations(packageName)) return
        prefs.edit().putBoolean("battery_asked", true).apply()
        AlertDialog.Builder(this)
            .setTitle("Registrar asistencia con la pantalla apagada")
            .setMessage(
                "Para que la asistencia se registre con el móvil en el bolsillo, permite que la " +
                    "app no se restrinja por ahorro de batería."
            )
            .setPositiveButton("Permitir") { _, _ ->
                try {
                    startActivity(
                        Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
                            .setData(android.net.Uri.parse("package:$packageName"))
                    )
                } catch (e: Exception) {
                    Toast.makeText(this, "Ábrelo en Ajustes → Batería → Sin restricciones.", Toast.LENGTH_LONG).show()
                }
            }
            .setNegativeButton("Ahora no", null)
            .show()
    }

    override fun onResume() {
        super.onResume()
        healthHandler.post(healthCheck)
    }

    override fun onPause() {
        super.onPause()
        healthHandler.removeCallbacks(healthCheck)
    }

    override fun onDestroy() {
        // Cerrar la pantalla no detiene el registro: el servicio sigue con su notificación, que
        // es la forma de detenerlo. Solo se suelta el enlace.
        tracking?.listener = null
        tracking?.truthProvider = null
        if (isBound) {
            unbindService(trackingConnection)
            isBound = false
        }
        super.onDestroy()
    }

    private fun captureAutoSample(readings: List<WifiReading>, scanTimestampUs: Long) {
        val outcome = calibrator?.addSample(readings, scanTimestampUs) ?: return
        // Una ráfaga repetida (Android aún no ha vuelto a escanear) se ignora sin avisar: la
        // siguiente nueva llegará sola.
        if (!outcome.accepted) return
        tvSampleCounter.text = "Muestras recolectadas: ${outcome.count} / $SAMPLES_PER_POINT — quédate quieto"
        if (outcome.count >= SAMPLES_PER_POINT) {
            stopAutoCapture("¡$SAMPLES_PER_POINT muestras listas! Ya puedes pulsar 'Enviar Huella'.")
        }
    }

    private fun stopAutoCapture(message: String) {
        isAutoCapturing = false
        btnTakeSample.text = "Capturar Muestras RSSI (automático)"
        tvSampleCounter.text = "Muestras recolectadas: ${calibrator?.sampleCount() ?: 0} / $SAMPLES_PER_POINT"
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
    }

    /**
     * Coordenada en metros escrita por el usuario. Acepta coma o punto decimal: con el teclado en
     * español el separador es la coma, y `toFloatOrNull` solo entiende el punto, así que "19,58"
     * se rechazaba y el punto de calibración no llegaba a enviarse.
     */
    private fun parseCoordinate(text: String): Float? =
        text.trim().replace(',', '.').toFloatOrNull()

    /** Punto del calibrador como posición real ({rp_id, floor, x, y}), o null si falta algún dato. */
    private fun currentTruth(): org.json.JSONObject? {
        val rpId = etRpId.text.toString().trim()
        val x = parseCoordinate(etCoordX.text.toString())
        val y = parseCoordinate(etCoordY.text.toString())
        if (rpId.isEmpty() || x == null || y == null) return null
        return org.json.JSONObject().apply {
            put("rp_id", rpId)
            put("floor", spinnerFloor.selectedItemPosition + 1)
            put("x", x.toDouble())
            put("y", y.toDouble())
        }
    }

    /** Pide al servidor los puntos del piso elegido y rellena el desplegable. */
    private fun loadGridPoints(keepRpId: String? = null) {
        val cal = calibrator ?: return
        val floor = spinnerFloor.selectedItemPosition + 1
        CoroutineScope(Dispatchers.Main).launch {
            val result = cal.fetchGrid(floor)
            val points = result.getOrNull()
            if (points == null) {
                setGridOptions(emptyList(), "— Punto libre (sin conexión con el servidor) —")
                return@launch
            }
            val pending = points.count { !it.calibrated }
            setGridOptions(points, "— Elige un punto ($pending de ${points.size} por calibrar) o escribe uno —")
            val keep = points.indexOfFirst { it.rpId == keepRpId }
            if (keep >= 0) spinnerGridPoint.setSelection(keep + 1, false)
        }
    }

    private fun setGridOptions(points: List<CalibratorManager.GridPoint>, header: String) {
        gridPoints = points
        val labels = listOf(header) + points.map { p ->
            val estado = if (p.calibrated) "✓" else "○"
            val moviles = if (p.devices > 1) " · ${p.devices} móviles" else ""
            "$estado ${p.rpId} — ${p.description}$moviles"
        }
        spinnerGridPoint.adapter = ArrayAdapter(
            this, android.R.layout.simple_spinner_dropdown_item, labels
        )
    }

    /**
     * Identificador estable del móvil para el radio-mapa, p. ej. "SM-A146M-3f9a2c".
     * El modelo ayuda a reconocerlo en el servidor; el sufijo de ANDROID_ID distingue dos
     * móviles del mismo modelo.
     */
    private fun calibrationDeviceId(): String {
        val androidId = android.provider.Settings.Secure.getString(
            contentResolver, android.provider.Settings.Secure.ANDROID_ID
        ) ?: ""
        return "${Build.MODEL.replace(' ', '-')}-${androidId.take(6)}".trimEnd('-')
    }

    companion object {
        private const val DEFAULT_STUDENT_ID = "EST_08"
        private const val DEFAULT_ROOM_ID = "S302"
        private const val SAMPLES_PER_POINT = 15

        /** Cada cuánto se revisa si el móvil puede medir (ubicación, permiso, Wi-Fi). */
        private const val HEALTH_CHECK_INTERVAL_MS = 3_000L

        /**
         * Sin un escaneo nuevo en este tiempo, Android lo está limitando. Sin la limitación llega
         * uno cada 2-4 s; con ella, uno cada 30-110 s (Redmi de la prueba del 06/11).
         */
        private const val STALE_SCAN_MS = 20_000L

        /** Mismo alfabeto que valida el backend antes de aceptar el handshake del WebSocket. */
        private val IDENTIFIER_REGEX = Regex("^[A-Za-z0-9_-]{1,32}$")
    }
}

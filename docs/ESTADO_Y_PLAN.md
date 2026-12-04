# Estado y plan del equipo

Actualizado al 03/12/2026, por la noche. Rama de trabajo: `integracion/main-epcc`.

**En una frase:** el sistema funciona de punta a punta en el 3.er piso de la EPCC. Lo que falta es
afinar la precisión con datos reales y cerrar lo necesario para la entrega; lo de producción queda
como trabajo futuro.

---

## 1. Dónde estamos

El 06/11, 5 móviles marcaron asistencia en la S303, incluidos 2 que nunca calibraron. Falla la
precisión fina: la posición se desvía 3–5 m hacia el pasadizo y hubo salidas falsas.

| Fecha | Prueba | Resultado |
| :--- | :--- | :--- |
| 06/11 | 5 móviles en S303 (3 calibraron, 2 no) | Todos marcaron Presente. Salidas falsas por escaneos vacíos y por escaneos repetidos (limitación Wi-Fi de Android) |
| 30/10 | Calibración con 3 móviles a la vez | 13 puntos del 3.er piso. Dentro del aula, la posición se "pegaba" a puntos del pasadizo |
| 29/10 | Primera prueba de asistencia en S302 | Confirmó Presente; falló cuando el destino de la app era otra aula (corregido: ahora usa el aula asignada) |

---

## 2. Mejoras recientes

Probadas con 177 pruebas automáticas; aún sin commit ni prueba en el edificio salvo donde se indica.

| Mejora | Qué resuelve | Estado |
| :--- | :--- | :--- |
| Rectángulo del aula (`Room.bounds`) | "Dentro" = dentro de las paredes, no a 4 m del centro. La zona de la puerta ya cuenta | Probado en campo el 06/11 |
| Salidas falsas | Ignora escaneos vacíos (`min_scan_networks`) y repetidos (`skip_repeated_scans`); salir exige 1 min y 3 lecturas fuera (`exit_confirmation_scans`), regresar 2 dentro (`return_confirmation_scans`) | Sin probar en campo |
| Calibrar sin errores | La app ofrece la lista de puntos del piso (`GET /calibration/grid`) y rellena ID, X e Y; recuerda el piso; el servidor rechaza huellas sin redes (`min_calibration_networks`) | APK compilado |
| Puertas desde el plano | Las dos puertas de cada aula, medidas sobre el plano de señalización 1:100 (±0,2 m), en `backend/domain/epcc_building.py` | Hecho |
| Medir la precisión | Casilla «📍 Estoy en este punto» que graba escaneos con su posición real, y `evaluate_field_scans.py` que compara métodos | APK compilado |
| Comparación robusta entre teléfonos | Redes en común (`IPS_WKNN_COMMON_APS`) y desfase por móvil (`IPS_WKNN_DEVICE_OFFSET`) | **Apagado**: con el radio-mapa no mejoró (4,62 m la actual frente a 5,05–5,89 m). Se decide con la medición de campo |

Ya fusionado en `main`: calibración con varios móviles a la vez, recalibración, estado «Salió del
aula», asistencia por aula asignada y los 13 puntos del 3.er piso.

### La app del alumno (03/12)

Probado en casa con un Huawei STK-LX3: instala, arranca el servicio, conecta y envía ~40 lecturas
por minuto. Falta comprobarlo en la escuela.

| Mejora | Qué resuelve |
| :--- | :--- |
| Tarjeta de asistencia con el estado en palabras y un punto de color, y «Tu aula: S303» | Antes se veía `PRESENT_CONFIRMED` y el texto se quedaba verde aunque el alumno saliera |
| Aviso cuando el móvil no puede medir: sin permiso, ubicación o Wi-Fi apagados, sin redes, o 20 s sin escaneo nuevo | Los móviles que en campo enviaban escaneos vacíos o repetidos sin que nadie lo notara |
| Servicio en primer plano (`TrackingService`) con notificación y botón «Detener»; la reconexión no se rinde | Con la pantalla apagada o la app en segundo plano dejaba de escanear (1.373 reconexiones el 06/11) |
| Guía por voz (`VoiceGuide`): lee la ruta cuando cambia y anuncia la asistencia; icono de altavoz para silenciarla | La ruta de Dijkstra solo se veía en pantalla |

**Por comprobar:** que siga escaneando con el móvil bloqueado en el edificio. En Huawei y Xiaomi
puede hacer falta permitir el inicio automático de la app en los ajustes del teléfono.

### Por qué fallaba la precisión (06/11)

- **Escaneos vacíos.** Sin ubicación activada o sin permiso, Android envía escaneos sin redes y el
  servidor ubicaba al móvil en el piso 1.
- **Escaneos repetidos.** Con la limitación de búsqueda Wi-Fi, Android repite el mismo escaneo
  hasta 110 s. Un escaneo malo "duraba" un minuto, justo lo que bastaba para una salida falsa.
- **Huellas desiguales.** El centro de S303 tiene 7 redes y Hall_11, 43. La comparación castiga
  cada red que falta, así que dentro del aula ganaban los puntos del pasadizo.
- **Una puerta mal ubicada.** `RP_S303_Door_2` se guardó en x = 20,90, la X de Hall_12. Según el
  plano está en 22,62.

---

## 3. Calibración del 3.er piso

13 puntos calibrados. Para la entrega faltan 8 prioritarios y recalibrar una puerta: una visita de
unos 20 minutos con 3 móviles a la vez. Todas las coordenadas salen de la lista de la app.

| Zona | Calibrados | Faltan (prioridad) | Faltan (opcional) |
| :--- | :--- | :--- | :--- |
| Aula S301 | — | Centro (3,925), Puerta 1 (0,91), Puerta 2 (7,00) | — |
| Aula S302 | Centro, Puerta (en el eje, x = 11,775) | Puerta 1 (8,86) y Puerta 2 (14,92) | — |
| Aula S303 | Centro, Puerta 1 (16,90), Puerta 2 (guardada en 20,90) | Recalibrar Puerta 2 en 22,62 con «Recalibrar» | — |
| Pasadizo (y = −0,965) | Hall 1, 5, 7, 10, 11, 13, 14 y Hall_Estar | Hall 3, 9 y 12 | Hall 2, 4, 6, 8 y 15 |
| Escaleras | — | — | Oeste y Este |

Los centros de aula deberían calibrarlos 2–3 modelos de móvil distintos, para que todos los
teléfonos se ubiquen igual de bien.

---

## 4. Reparto del trabajo

Cada rol tiene una tarea cerrada y un entregable verificable; 4 de los 5 no necesitan programar.
El código lo lleva el equipo de punta a punta, sin revisión externa.

| Rol | Responsable | Tareas | Entregable |
| :--- | :--- | :--- | :--- |
| Coordinador e integrador | Luis | Servidor, compilar e instalar la app, commits, correr las pruebas, fusionar a `main`, dirigir la visita de campo | Rama integrada y fusionada, app instalada |
| Calibrador 1 | Por asignar | Calibrar S301 y el pasadizo que falta | Puntos con ✓ en la app |
| Calibrador 2 y probador | Por asignar | Calibrar los mismos puntos con otro modelo de móvil; prueba de precisión | 2 min grabados en cada punto de prueba |
| Redactor del informe | Por asignar | Antecedentes, resultados de campo con la tabla del evaluador, trabajo futuro | Capítulos actualizados |
| Presentación y demo | Por asignar | Diapositivas, guion de la demo y video de respaldo grabado en la visita | Diapositivas y video de 2–3 min |

---

## 5. Plan de 2 semanas

**Semana 1**

- [ ] Commits de las mejoras de la sección 2 (Luis)
- [ ] Instalar la app nueva por USB en los móviles de prueba y desactivar la limitación de Wi-Fi (Luis)
- [ ] Visita de campo, una tarde: calibrar los 8 puntos y recalibrar la Puerta 2 de S303, prueba de
      precisión y prueba de asistencia; probar la guía por voz y el registro con el móvil bloqueado;
      grabar el video de la demo (ver `docs/GUIA_DE_CAMPO.md`)

**Semana 2**

- [ ] Correr `evaluate_field_scans.py` y sacar la tabla de precisión real (Luis)
- [ ] Decidir si se activan `IPS_WKNN_COMMON_APS` e `IPS_WKNN_DEVICE_OFFSET` según esa tabla (Luis)
- [ ] Actualizar el informe con resultados de campo y antecedentes (redactor)
- [ ] Diapositivas y ensayo de la demo (presentación)
- [ ] Pasar las pruebas y fusionar a `main` (Luis)

---

## 6. Cambios en el código y sus pruebas

Referencia para revisar o tocar cada cambio:

| Cambio | Dónde | Pruebas |
| :--- | :--- | :--- |
| El aula del ID del punto manda sobre el destino de la app | `resolve_rp_room_id` en `backend/domain/graph.py` | `test_room_sync_from_calibration.py` |
| Estado «Salió del aula» y reglas de salida y regreso | `backend/services/attendance_tracker.py` | `test_attendance_exit.py` |
| Asistencia por aula asignada | `resolve_attendance_room` en `backend/domain/attendance.py` | `test_attendance_room_resolution.py` |
| Huellas de varios móviles y recalibración | `backend/domain/fingerprint.py`, `routes_calibration.py` | `test_calibration_multi_device.py` |
| Escaneos vacíos y repetidos, rectángulo del aula, comparación robusta | `websocket_handlers.py`, `wknn_locator.py` | `test_device_robust_positioning.py` |
| Grabación de escaneos y evaluador | `services/scan_recorder.py`, `calibration_tools/evaluate_field_scans.py` | `test_field_scan_recording.py` |
| App: lista de puntos, captura automática, coma decimal, «Recalibrar», «Estoy en este punto» | `mobile_app/android_client/` | Compilación |
| App: estado de asistencia, avisos de escaneo, servicio en primer plano y guía por voz | `ui/MainActivity.kt`, `tracking/` | Compilación y prueba en un Huawei |
| Tablero: los botones protegidos envían el token; quitar alumnos de pruebas anteriores | `frontend_stations/js/station_app.js`, `routes_attendance.py` | `test_dashboard_cleanup.py` |

---

## 7. Decisiones abiertas

- [ ] ¿`POST /calibration/record` y `PUT /building/room/{id}/position` exigen siempre el token de administrador?
- [ ] Añadir `httpx2` a un `requirements` de desarrollo, para que todos puedan correr las pruebas.
- [ ] Confirmar que los pisos 1 y 4 son iguales al 3.º (el 2.º se confirmó con su plano).
- [ ] Medir las 4 cotas marcadas como VERIFICAR en `data/planos/EPCC_nivel3.dwg`: baños, sala de estudios, vestíbulo y fondo de la escalera este. Ninguna afecta a las aulas ni al pasadizo.

---

## 8. Trabajo futuro (fuera de la entrega)

- Seguridad para producción: TLS y protección de todos los endpoints.
- Padrón real de alumnos guardado en disco; corregir la tasa de asistencia que pasa del 100 %.
- Calibrar los pisos 1, 2 y 4, y la navegación completa entre pisos por las escaleras.
- Activar la comparación robusta entre teléfonos si la medición de campo la respalda.
- Plano 2D con la posición en vivo en el tablero, y un QR para conectar el móvil sin teclear la IP.
- Medir falsos positivos y negativos de asistencia con grupos reales de alumnos.

---

## 9. Antecedentes

Ningún trabajo encontrado junta piso jerárquico, WKNN, navegación, asistencia con rechazo del
peatón y tablero en tiempo real; cada pieza sí tiene antecedentes. Las referencias salen de una
búsqueda web: hay que verificarlas en el PDF antes de citarlas.

| Trabajo | Qué aporta |
| :--- | :--- |
| [Anand et al., *Attendance Monitoring in Classroom Using Smartphone & Wi-Fi Fingerprinting* (IEEE T4E 2016)](https://www.amrita.edu/publication/attendance-monitoring-in-classroom-using-smartphone-wi-fi-fingerprinting/) | El antecedente más cercano: asistencia por fingerprinting, con reconocimiento facial contra la suplantación |
| [Khan et al., *WiFi RSS Based Automated Attendance System for Educational Institutions* (ACM 2024)](https://vtechworks.lib.vt.edu/items/7eddabcd-bddb-46a3-be35-996914de3b25/full) | Asistencia por zonas: respalda medir el acierto de aula y no el metro |
| [Kwak et al., asistencia automática con smartphone (ASEE 2016)](https://peer.asee.org/26474.pdf) | Fallos con el aula llena o el móvil en el bolsillo |
| [Identificación de piso con KNN en Android (ISPRS 2016)](https://isprs-archives.copernicus.org/articles/XLI-B4/573/2016/isprs-archives-XLI-B4-573-2016.pdf) | Primero el piso, después la posición, como nuestro clasificador |
| [*The Tale of Two Localization Technologies* (arXiv 2106.13663)](https://arxiv.org/pdf/2106.13663) | Corrige el desfase de cada modelo de teléfono: la misma idea que `IPS_WKNN_DEVICE_OFFSET` |
| [Grey Relational Analysis para smartphones heterogéneos (Sensors 2019)](https://pmc.ncbi.nlm.nih.gov/articles/PMC6767201/) | Diferencias entre routers para no calibrar cada móvil |
| [Asistencia con balizas BLE (MDPI Information 2020)](https://mdpi.com/2078-2489/11/6/329) | Alternativa con hardware extra, útil para comparar costes |

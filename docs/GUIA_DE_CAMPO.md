# Guía de campo: calibrar y medir en el edificio

Cómo preparar los móviles, calibrar el radio-mapa y medir la precisión en la EPCC. Recoge lo
aprendido en las pruebas del 29/10, 30/10 y 06/11. Una visita completa lleva **unos 60 minutos**.

---

## 1. Antes de ir

### Laptop

- [ ] Memoria libre: al menos 1 GB. Con menos, el servidor se ha cerrado solo. Cierra el navegador
      y los programas que no uses.
- [ ] Rama actualizada y la app compilada (`./gradlew assembleDebug` en `mobile_app/android_client`).

### Cada móvil

- [ ] **App nueva instalada.** Por USB es lo más rápido:
      `adb install -r mobile_app/android_client/app/build/outputs/apk/debug/app-debug.apk`.
- [ ] **Limitación de búsqueda Wi-Fi desactivada.** Por USB:
      `adb shell settings put global wifi_scan_throttle_enabled 0`. A mano: Opciones de
      desarrollador → «Limitación de búsqueda de Wi-Fi». Con ella activa, Android repite el mismo
      escaneo hasta 110 s.
- [ ] **Ubicación activada y permiso de ubicación precisa** para la app. Sin eso, Android devuelve
      escaneos vacíos.
- [ ] **Un nombre de alumno distinto por móvil.** Dos móviles con el mismo nombre mezclan sus
      posiciones.
- [ ] Anota el modelo de cada móvil: cada uno mide con un desfase distinto, y conviene saber cuál
      midió qué.

---

## 2. Al llegar

1. Laptop y móviles en **la misma red Wi-Fi**. Si la red de la escuela aísla los dispositivos entre
   sí, crea una zona Wi-Fi desde la laptop y conecta ahí los móviles.
2. Arranca el servidor desde tu terminal y déjala abierta:

   ```bash
   source venv/Scripts/activate && \
   IPS_BUILDING_MODEL=epcc IPS_RADIO_MAP_PATH=data/radio_map_real.json \
   IPS_ATTENDANCE_LOG_PATH=data/attendance_log_prueba.json IPS_ADMIN_TOKEN=<token> \
   python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
   ```

   Debe decir `Puntos de Referencia Calibrados: 13` (o los que haya).
3. Mira la IP de la laptop con `ipconfig` y ponla en cada app. **Cambia de un día a otro.**
4. Abre el tablero: `http://localhost:8000/estacion/?room=S303`.
5. Si vas a probar asistencia desde cero, reinicia el aula. Con `IPS_ADMIN_TOKEN` definido, el
   botón «Reiniciar» del tablero no envía el token y el servidor lo rechaza; hazlo así:

   ```bash
   curl -X POST http://localhost:8000/api/v1/attendance/room/S303/reset -H "X-Admin-Token: <token>"
   ```

   Después recarga el tablero (F5).

---

## 3. Calibrar (≈ 20 min)

Los puntos pendientes están en `docs/ESTADO_Y_PLAN.md`, sección 3. En la app aparecen con ○.

1. Modo Calibrador → elige el **piso** (se recuerda) → elige el **punto de la lista**: se rellenan
   ID, X e Y. No escribas coordenadas a mano.
2. Pon el token de administrador la primera vez.
3. Párate en el punto:
   - **Puerta:** en el umbral, con un pie a cada lado de la línea de la pared (y = 0).
   - **Pasadizo:** a 1 m de la pared de las aulas, en la mitad del ancho (y = −0,965).
   - **Centro de aula:** en el medio del aula (y = 4,99).
4. «Capturar»: la app junta 15 muestras sola. Sostén el móvil a la altura del pecho y, si puedes,
   gira despacio sobre ti mismo: la antena es direccional.
5. «Enviar». Debe salir ✅ y el punto pasa a ✓.

**Con varios móviles a la vez:** todos eligen el mismo punto, capturan y envían. El servidor
combina sus huellas, y el punto queda bien para cualquier teléfono.

**Para repetir un punto:** desde el mismo móvil, basta con volver a enviarlo. Para empezarlo de
cero con otra posición, marca «Recalibrar»; sin ella, el servidor rechaza el envío si el punto ya
existe a más de 0,5 m.

---

## 4. Medir la precisión (≈ 25 min)

Graba escaneos con la posición real para comparar los métodos en la laptop. En cada punto:

1. Modo Calibrador → elige el punto en la lista → marca **«📍 Estoy en este punto»**.
2. Quédate **2 minutos** quieto.
3. Al elegir el siguiente punto, la grabación se pausa sola; márcala de nuevo al llegar.

Puntos recomendados:

| Punto | Para qué |
| :--- | :--- |
| `RP_S303_Center` | Dentro del aula |
| `RP_S303_Door_1` | Borde del aula |
| `RP_P3_Hall_11` | Fuera, frente a la 303: no debe marcar presente |
| `RP_S302_Center` | Otra aula |
| `RP_P3_Hall_7` | Fuera, frente a la 302 |

Si un móvil tiene una app anterior, fija su posición desde la laptop:

```bash
curl -X POST http://localhost:8000/api/v1/calibration/truth -H "Content-Type: application/json" \
     -H "X-Admin-Token: <token>" -d '{"student_id":"alex","rp_id":"RP_S303_Center"}'
curl -X DELETE http://localhost:8000/api/v1/calibration/truth/alex -H "X-Admin-Token: <token>"
```

---

## 5. Probar la asistencia (≈ 10 min)

Con los móviles en la pantalla de navegación y el destino en la S303 (o con el alumno asignado a
ella en el padrón):

1. Entrar y quedarse 20 s → «En la puerta» → «Presente».
2. Salir al pasadizo 2 minutos → «Salió del aula».
3. Volver a entrar → «Presente».

---

## 6. Después

```bash
PYTHONPATH=. python calibration_tools/evaluate_field_scans.py
```

Compara cada método por **zona acertada** (aula correcta, o pasadizo si estaba fuera), piso y error
en metros, en total y por móvil. Para la asistencia importa la zona, no el metro.

- `data/radio_map_real.json` (el radio-mapa) se puede commitear.
- `data/field_captures/escaneos_con_posicion_real.jsonl` lleva direcciones MAC reales de los routers
  y **no se sube** (está en `.gitignore`).

**Qué esperar:** la literatura sitúa el error de WKNN en despliegues reales en 3–5 m (Bahl &
Padmanabhan 2000; Torres-Sospedra et al. 2014), frente a 1,70 m en simulación. Un resultado de
3–4 m en campo es lo esperado, y reportarlo tal cual vale más que una cifra que solo se sostiene en
simulación.

---

## 7. Problemas frecuentes

| Síntoma | Causa | Qué hacer |
| :--- | :--- | :--- |
| El móvil aparece en el **piso 1**, en (10, 5) | Escaneos vacíos: sin ubicación o sin permiso | Activar ubicación y permiso de ubicación precisa |
| La posición se queda **fija** un minuto o más | Limitación de búsqueda Wi-Fi activa | Desactivarla (sección 1) |
| Pasa a «Salió del aula» sin moverse | Posición mal estimada cerca del pasadizo | Calibrar el centro del aula con más móviles |
| Al enviar sale **409** | El punto ya existe en otro piso o a más de 0,5 m | Revisar piso y punto, o marcar «Recalibrar» |
| Al enviar sale **422** | La huella no trae redes Wi-Fi | Revisar ubicación y permiso, y volver a capturar |
| La app no conecta | IP de la laptop cambiada o distinta red | `ipconfig` y poner la IP nueva |
| El servidor se cierra solo | Poca memoria en la laptop | Liberar memoria y arrancarlo desde tu terminal |
| El tablero no cambia | Abierto en otra aula o con datos viejos | Revisar `?room=` y recargar (F5) |

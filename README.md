# 📡 Localización en Interiores (IPS) y Asistencia Automática por Wi-Fi

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![Android](https://img.shields.io/badge/Android-Kotlin-3DDC84.svg)](https://developer.android.com/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> Sistema que sabe en qué aula está cada alumno usando solo el Wi-Fi del edificio y su celular, y
> con eso **registra la asistencia sin intervención**. Con la misma posición guía al alumno hasta
> su aula. Desplegado y probado en el pabellón de la EPCC (UNSA).

| Documento | Para qué |
| :--- | :--- |
| **Este README** | Qué es, cómo funciona y cómo se levanta |
| [`docs/ESTADO_Y_PLAN.md`](docs/ESTADO_Y_PLAN.md) | Dónde estamos, qué falta y quién hace qué |
| [`docs/GUIA_DE_CAMPO.md`](docs/GUIA_DE_CAMPO.md) | Cómo calibrar y medir en el edificio |
| [`calibration_tools/validation_report.md`](calibration_tools/validation_report.md) | Validación de los algoritmos en simulación |
| [`data/field_captures/README.md`](data/field_captures/README.md) | Datos de campo y privacidad de las MAC |

---

## 🔭 Qué problema resuelve

- **Pasar lista es lento y se engaña:** 10–15 minutos por clase, firmas que se suplantan, códigos
  QR que se reenvían por WhatsApp.
- **Dentro de un edificio no hay GPS:** losas y muros bloquean la señal satelital.

**La idea:** el campus ya está lleno de routers Wi-Fi y cada alumno lleva un smartphone. Cada
rincón "oye" los routers con intensidades distintas; esa combinación es una **huella del lugar**
(*Wi-Fi fingerprinting*). Comparando lo que oye el móvil con huellas tomadas antes en puntos
conocidos, el servidor deduce dónde está.

**Lo que lo diferencia:** exige estar **dentro del aula varias lecturas seguidas**, así que no marca
a quien solo pasa por la puerta; no se engaña con una foto; no necesita hardware nuevo; y una sola
estimación de posición sirve para guiar al alumno y para el tablero del profesor.

---

## 🏛 Cómo funciona

```
 📱 App Android ── escaneos Wi-Fi (WebSocket) ──▶ 🖥️ Servidor (laptop) ── estado en vivo ──▶ 📊 Tablero del aula
    (alumno y          ◀── posición, ruta, estado ──   1. Piso: clasificador jerárquico          (navegador del
     calibrador)                                       2. Posición: WKNN (k = 2)                   profesor)
        │                                              3. Ruta: Dijkstra sobre el grafo
        └── huellas de calibración (HTTP) ──▶ Radio-mapa ──▶ 4. Asistencia: máquina de estados
```

1. **Calibración (una vez por edificio).** Con la app en *Modo Calibrador* se toman 15 escaneos en
   cada punto conocido (centro de aula, puertas, pasadizo). El servidor los guarda en el
   **radio-mapa**. Varios móviles pueden calibrar a la vez: sus huellas se combinan.
2. **Uso diario.** El móvil envía un escaneo cada 2–4 s. El servidor clasifica el **piso**, estima
   la **posición** con los 2 puntos calibrados más parecidos, calcula la **ruta** al destino y
   actualiza la **asistencia**.

### Cómo se decide la asistencia

El aula evaluada es la **asignada al alumno en el padrón**; el destino que elige en la app solo
sirve para navegar.

| Estado | Cuándo |
| :--- | :--- |
| Ausente | No se le detecta cerca del aula |
| En camino | A 9 m o menos del centro del aula |
| En la puerta | Primera lectura dentro del **rectángulo de las paredes** del aula |
| **Presente** | 3 lecturas nuevas seguidas dentro, con menos de 15 s entre ellas |
| Salió del aula | Ya confirmado, y 1 min **y** 3 lecturas seguidas fuera. La asistencia se conserva |
| Presente (regresó) | 2 lecturas seguidas dentro después de salir |

Los escaneos vacíos (móvil sin permiso de ubicación) o repetidos (Android devuelve el mismo
escaneo viejo) no cuentan como lectura.

### El edificio

| Modelo | `IPS_BUILDING_MODEL` | Uso |
| :--- | :--- | :--- |
| **EPCC real** | `epcc` | Pabellón medido sobre el plano del 3.er nivel (`data/planos/`): 3 aulas de 7,85 × 9,98 m, dos puertas cada una, pasadizo de 1,93 m, hall y escaleras oeste y este. Los pisos 1, 2 y 4 se suponen iguales |
| Sintético | `sintetico` (por defecto) | 4 pisos y 12 aulas; es el que usan `demo_runner.py` y la validación en simulación |

Coordenadas EPCC: origen en la esquina del Aula 1 junto al pasadizo; **X** crece a lo largo del
pasadizo hacia el hall, **Y** desde el pasadizo hacia la fachada (pasadizo en y = −0,965, puertas en
y = 0, centros de aula en y = 4,99).

---

## 🚀 Instalación

```bash
git clone https://github.com/AntonyAroni/IoT.git && cd IoT
python -m venv venv
source venv/Scripts/activate          # Windows (Git Bash). Linux/macOS: source venv/bin/activate
pip install -r backend/requirements.txt
pip install -r calibration_tools/requirements.txt   # NumPy, solo para las herramientas
pip install httpx2                                  # solo para ejecutar las pruebas
```

## 🖥️ Levantar el sistema en la EPCC

```bash
source venv/Scripts/activate && \
IPS_BUILDING_MODEL=epcc \
IPS_RADIO_MAP_PATH=data/radio_map_real.json \
IPS_ATTENDANCE_LOG_PATH=data/attendance_log_prueba.json \
IPS_ADMIN_TOKEN=<token> \
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Arráncalo desde tu propia terminal y déjala abierta. La laptop y los móviles deben estar en la
misma Wi-Fi; la IP de la laptop (`ipconfig`) cambia de un día a otro.

| Qué | Dónde |
| :--- | :--- |
| Tablero del aula | `http://localhost:8000/estacion/?room=S303` |
| Descarga de la app | `http://<IP de la laptop>:8000/apk` |
| API interactiva | `http://localhost:8000/docs` |

### Variables de entorno

| Variable | Por defecto | Para qué |
| :--- | :--- | :--- |
| `IPS_BUILDING_MODEL` | `sintetico` | `epcc` para el pabellón real |
| `IPS_RADIO_MAP_PATH` | `data/radio_map.json` | Radio-mapa; el real es `data/radio_map_real.json` |
| `IPS_ATTENDANCE_LOG_PATH` | `data/attendance_log.json` | Asistencia persistida |
| `IPS_ADMIN_TOKEN` | — | Sin él, las operaciones de escritura solo se aceptan desde la propia laptop |
| `IPS_SCAN_LOG_PATH` | `data/field_captures/escaneos_con_posicion_real.jsonl` | Escaneos grabados para medir la precisión |
| `IPS_DEVICE_REGISTRY_PATH` | `data/devices.json` | Credenciales por dispositivo |
| `IPS_ALLOWED_ORIGINS` | vacío | Solo si el tablero se sirve desde otro dominio |
| `IPS_WKNN_COMMON_APS` | apagado | Comparar solo redes en común (experimental, ver el plan) |
| `IPS_WKNN_DEVICE_OFFSET` | apagado | Corregir el desfase de cada teléfono (experimental) |
| `IPS_CLOUD_URL`, `IPS_CLOUD_API_KEY` | apagado | Réplica en AWS: URL y clave que deja `cloud/deploy.py` en `cloud/.cloud.env` |
| `IPS_STATION_ID` | nombre del equipo | Cómo se identifica esta laptop ante la nube |
| `IPS_CLOUD_OUTBOX_PATH` | `data/cloud_outbox.sqlite3` | Escaneos pendientes de enviar a la nube |
| `IPS_STORAGE` | `json` | `dynamodb` guarda radio-mapa, asistencia y padrón del servidor en tablas de DynamoDB (opcional) |
| `IPS_DYNAMO_RADIO_MAP_TABLE`, `IPS_DYNAMO_ATTENDANCE_TABLE`, `IPS_DYNAMO_STUDENTS_TABLE` | `ips-…` | Tablas para `IPS_STORAGE=dynamodb`; deben existir (claves en `backend/repositories/dynamodb_repos.py`) |

### En AWS

La laptop sigue siendo el servidor principal. Con `IPS_CLOUD_URL` definida, cada escaneo se copia a
una **réplica serverless** (API Gateway, Lambda, SQS, DynamoDB, S3 y alarmas por correo) definida en
CloudFormation en `cloud/template.yaml`: respaldo, backups, aviso si la laptop se cae y escalado.
Diseño, protocolos de emergencia y resultados de las pruebas en
[`docs/TOLERANCIA_Y_ESCALABILIDAD.md`](docs/TOLERANCIA_Y_ESCALABILIDAD.md); paso a paso en
[`docs/GUIA_INFORME_NUBE.md`](docs/GUIA_INFORME_NUBE.md).

Necesita un **AWS Academy Learner Lab**: las Lambdas usan su rol `LabRole`. El sandbox del curso
Cloud Architecting no sirve (no tiene ese rol y no deja crear roles).

### Seguridad

- **Operaciones de escritura** (calibrar, borrar puntos, reiniciar asistencia): con
  `IPS_ADMIN_TOKEN` exigen la cabecera `X-Admin-Token`; sin él, solo desde la propia máquina.
- **Credenciales por móvil:** `POST /api/v1/devices/enroll` da de alta un dispositivo con su token.
  Desde el primer alta, el canal `/ws/mobile/{alumno}` rechaza a quien no presente uno.
- El tráfico va **sin TLS**: es un prototipo para la red local.

---

## 📱 App Android

Proyecto en `mobile_app/android_client/` (Kotlin, Android 7.0 o superior).

```bash
cd mobile_app/android_client
./gradlew assembleDebug        # → app/build/outputs/apk/debug/app-debug.apk
```

- **Asistencia:** el estado en palabras con un punto de color («Presente en S303») y el aula
  asignada; avisa si el móvil no puede medir (ubicación, permiso, Wi-Fi o escaneo limitado).
- **Navegación:** piso y pista de la ruta, con **guía por voz** que se silencia con el icono de
  altavoz.
- **Segundo plano:** escanea y se conecta desde un servicio con notificación, así que sigue
  registrando con la pantalla apagada. Se detiene desde la notificación.
- **Modo Calibrador:** lista de puntos del piso (rellena ID, X e Y), captura automática de
  15 muestras, casilla «Recalibrar» y casilla «📍 Estoy en este punto» para medir la precisión.

En cada móvil: ubicación activada, permiso de ubicación precisa y **limitación de búsqueda Wi-Fi
desactivada** (Opciones de desarrollador). Sin eso Android devuelve escaneos vacíos o repetidos.

---

## 🧰 Herramientas (`calibration_tools/`)

| Comando (con `PYTHONPATH=.`) | Para qué |
| :--- | :--- |
| `python calibration_tools/print_mapping_grid.py --floor 3` | Cuadrícula de puntos a calibrar, derivada del modelo del edificio |
| `python calibration_tools/evaluate_field_scans.py` | Precisión real: reproduce los escaneos grabados con cada método |
| `python calibration_tools/loocv_evaluator.py --seed 42 --repeats 30` | Validación LOOCV en simulación |
| `python calibration_tools/threshold_tuner.py --seed 42` | Falsos positivos y negativos de asistencia en simulación |
| `python calibration_tools/generate_synthetic_map.py` | Regenera el radio-mapa sintético |
| `python demo_runner.py` | Demo extremo a extremo con un alumno simulado (modelo sintético) |

## 🧪 Pruebas

```bash
python -m unittest discover -s backend/tests -p "test_*.py"     # 177 pruebas
```

---

## 📈 Resultados

**En el edificio (EPCC, 3.er piso, 06/11):** con 13 puntos calibrados, 5 móviles marcaron
asistencia en la S303, incluidos 2 que nunca calibraron. La posición se desvía 3–5 m hacia el
pasadizo. Las cifras de precisión de campo salen de `evaluate_field_scans.py`; ver
[`docs/ESTADO_Y_PLAN.md`](docs/ESTADO_Y_PLAN.md).

**En simulación** (40 puntos sintéticos, LOOCV, semilla 42, 30 repeticiones): piso 100 %, error
medio 1,70 m, percentil 90 2,74 m, FAR y FRR 0 % con 3 lecturas. Son una verificación de los
algoritmos, no una medida de campo; el detalle está en
[`calibration_tools/validation_report.md`](calibration_tools/validation_report.md).

---

## 📚 Referencias

1. Bahl, P., & Padmanabhan, V. N. (2000). *RADAR: An in-building RF-based user location and tracking system.* IEEE INFOCOM.
2. Youssef, M., & Agrawala, A. (2005). *The Horus WLAN location determination system.* ACM MobiSys.
3. Mostafa, S., Harras, K. A., & Youssef, M. (2024). *A Survey of Indoor Localization Systems in Multi-Floor Environments.* IEEE Communications Surveys & Tutorials.
4. Torres-Sospedra, J., et al. (2014). *UJIIndoorLoc: A new multi-building and multi-floor database for WLAN fingerprint-based indoor localization problems.* IEEE IPIN.

Trabajos relacionados con asistencia y con la diferencia entre teléfonos: ver la sección
*Antecedentes* de [`docs/ESTADO_Y_PLAN.md`](docs/ESTADO_Y_PLAN.md).

---

## 👨‍💻 Autor y Contacto

- **Antony Aroni**
- Universidad Nacional de San Agustín (UNSA)
- Correo: `aaronij@unsa.edu.pe`
- Repositorio GitHub: [https://github.com/AntonyAroni/IoT](https://github.com/AntonyAroni/IoT)

# Escalabilidad y tolerancia a fallos

La laptop del aula sigue siendo el servidor principal: los celulares le hablan por WebSocket en la
red local, con baja latencia y sin cambios en la app. A eso se suma una **réplica serverless en
AWS**, definida entera en CloudFormation (`cloud/template.yaml`), que recibe cada escaneo, calcula
la asistencia en paralelo con el mismo motor, guarda respaldos y avisa si la laptop se cae.

```
 📱 Celular ──WebSocket──▶ 💻 Laptop ──outbox (SQLite)──▶ API Gateway ─▶ λ ingest ─▶ SQS FIFO ─▶ λ processor ─▶ DynamoDB
                            │                                                  │ 5 fallos            (PITR 35 días)
                            │                                                  ▼
                            │                                                 DLQ ─▶ alarma
                            ├── latido cada 30 s ─▶ λ api ─▶ DynamoDB ◀── λ ops (cada minuto) ─▶ alarma ─▶ SNS ─▶ 📧
                            └── radio-mapa y asistencia ─▶ S3 versionado ◀── λ ops (snapshot diario)
```

## Qué responde a la rúbrica

| Pregunta | Respuesta | Dónde |
| :--- | :--- | :--- |
| ¿Tiene respaldo? | Sí. La nube recibe cada escaneo y calcula la asistencia con el mismo motor que la laptop (réplica activa). Si la laptop se pierde, la asistencia del día ya está en DynamoDB | `cloud/cloud_lambdas/processor.py`, `backend/services/cloud_sync.py` |
| ¿Replicación? | DynamoDB, S3 y SQS replican en 3 zonas de disponibilidad. Opcional: réplica de la asistencia en otra región (`deploy.py deploy --replica`) | `AttendanceTable` (GlobalTable) |
| ¿Backups? | S3 con versiones (90 días); DynamoDB con recuperación a cualquier segundo de los últimos 35 días (PITR); snapshot diario de la asistencia en S3; los datos sobreviven al borrado del stack (`DeletionPolicy: Retain`) | `DataBucket`, `AttendanceTable`, `SnapshotSchedule` |
| ¿Protocolo de emergencia? | Latido cada 30 s y alarma por correo a los ~2 min sin latido; restauración de una laptop de reemplazo con un comando; DLQ y alarmas para los fallos de la nube | Sección «Protocolos de emergencia» |
| ¿Escala? | Todo es serverless: API Gateway y Lambda escalan solos, SQS absorbe los picos y DynamoDB está en modo bajo demanda. La cola FIFO por alumno permite procesar a muchos alumnos en paralelo sin desordenar a ninguno | Sección «Escalabilidad» |

## Tolerancia a fallos, caso por caso

| Si falla… | Qué hace el sistema | Se pierde |
| :--- | :--- | :--- |
| El internet de la laptop | Los escaneos se acumulan en el outbox en disco y se reenvían al volver, con espera exponencial (1 → 60 s) | Nada |
| La laptop se reinicia | El outbox está en SQLite: lo pendiente sigue ahí al arrancar | Nada (salvo <1 s en memoria si el proceso muere de golpe) |
| La laptop se cae | Sin latido, `/v1/health` la marca caída a los 90 s y la alarma avisa por correo. La nube ya tiene la asistencia | Nada |
| Una Lambda falla o se corta | El mensaje vuelve a SQS y se reintenta. El procesamiento es idempotente (`last_ts` y `scan_id` con escrituras condicionales): un reintento no cuenta doble | Nada |
| Un mensaje que siempre falla | Tras 5 intentos va a la DLQ (14 días) y salta la alarma. Solo se detiene ese alumno: los demás siguen | Nada: queda en la DLQ para reprocesarlo |
| Un pico de tráfico | La API responde en milisegundos porque solo encola; la cola absorbe y los procesadores escalan hasta `ProcessorMaxConcurrency`. Por encima de 500 pet/s la API responde 429 y el cliente reintenta | Nada |
| Borrado accidental del radio-mapa o la asistencia | Restaurar la versión anterior de S3 o un punto en el tiempo de DynamoDB | Nada |
| Se borra el stack | Bucket y tabla de asistencia se conservan (`Retain`) | Nada |
| S3 no responde al procesador | Sigue con el último radio-mapa cargado | Nada |
| Se cae el vigilante | La alarma trata la falta de datos como fallo y también avisa | — |

## Protocolos de emergencia

### Si llega el correo «laptop sin latido»

1. Comprobar si fue un apagado: `GET /v1/health` (o el tablero de CloudWatch). Si alguien cerró la
   tapa sin detener el servidor, basta con volver a arrancarlo; el outbox reenvía lo pendiente.
2. Si la laptop no vuelve, en otra laptop con el repositorio y `cloud/.cloud.env`:
   ```bash
   python cloud/restore_from_cloud.py        # radio-mapa y asistencia desde la nube
   ```
3. Arrancar el servidor como siempre (README) con `IPS_CLOUD_URL` e `IPS_CLOUD_API_KEY`, y poner
   la IP nueva en los celulares. La asistencia que calculó la nube está en `GET /v1/attendance/<aula>`.

### Si llega el correo «escaneos en DLQ»

1. Ver el error en el log del procesador (CloudWatch Logs, `/aws/lambda/ips-cloud-processor`, buscar `"level": "ERROR"`).
2. Corregir la causa (radio-mapa inválido, error de código) y redesplegar con `deploy.py deploy`.
3. Reprocesar desde la consola de SQS: cola `…ScanDLQ…` → *Start DLQ redrive*.

### Si alguien borró o estropeó el radio-mapa

```bash
python cloud/restore_from_cloud.py --list              # historial de versiones
python cloud/restore_from_cloud.py --version <ID>      # descarga esa versión
```

### Si hay que recuperar la asistencia de un momento concreto

DynamoDB → tabla de asistencia → *Backups* → *Restore to point in time*: crea una tabla nueva con
el estado de cualquier segundo de los últimos 35 días. También hay un snapshot diario en
`s3://<DataBucket>/snapshots/attendance/`.

## Escalabilidad

- **API Gateway HTTP** y **Lambda de ingesta**: escalan con las peticiones. La ingesta solo valida
  y encola, así que cada petición dura milisegundos.
- **SQS FIFO** con `MessageGroupId = alumno` y modo de alto rendimiento: orden dentro de cada
  alumno y paralelismo entre alumnos, sin techo global de 300 mensajes/s.
- **Lambda procesadora**: estado en DynamoDB, sin memoria compartida, así que cualquier instancia
  procesa a cualquier alumno. `deploy.py` fija el máximo de instancias según el límite de la cuenta.
- **DynamoDB en modo bajo demanda**: sin capacidad que aprovisionar.

## Desplegar y probar

Requisitos: el entorno virtual del proyecto (`pip install boto3`) y credenciales de AWS Academy
Learner Lab: *Start Lab* → *AWS Details* → *AWS CLI: Show*, copiadas en `%USERPROFILE%\.aws\credentials`
(sin extensión `.txt`). Caducan con la sesión del lab (4 h).

```bash
python cloud/deploy.py deploy --email tu@correo    # crea o actualiza todo (3-5 min la primera vez)
python cloud/deploy.py status                      # salidas, colas, alarmas y PITR
python cloud/prove.py all                          # pruebas reales (~30 min) -> cloud/reports/
python cloud/deploy.py destroy --purge-data        # borrar todo al final del curso
```

Activar la réplica en la laptop:

```bash
source cloud/.cloud.env 2>/dev/null || true   # o copiar a mano los dos valores
IPS_CLOUD_URL=<ApiUrl> IPS_CLOUD_API_KEY=<clave> IPS_BUILDING_MODEL=epcc \
IPS_RADIO_MAP_PATH=data/radio_map_real.json python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

Pruebas sin AWS (lógica, con AWS simulado):

```bash
python -m unittest discover -s cloud/tests -p "test_*.py"
python -m unittest discover -s backend/tests -p "test_*.py"
```

## Limitaciones conocidas

- La réplica no aplica el filtro de Kalman ni el cinemático de la laptop (guardan estado de la
  sesión WebSocket); decide con posiciones algo más ruidosas.
- La app no se conecta a la nube directamente: si la laptop cae, hay que levantar otra. Conectar la
  app a la nube como respaldo es trabajo futuro.
- La clave de la API está en las variables de entorno de las Lambdas y el tráfico laptop-nube va
  por HTTPS, pero no hay credenciales por laptop: es un prototipo.
- En Learner Lab las credenciales caducan cada 4 h; la infraestructura sigue funcionando, pero la
  laptop solo necesita la URL y la clave de la API, no credenciales de AWS.

## Resultados de las pruebas en AWS

Ejecutadas el 10/12/2026 (19:49–20:14, hora de Lima) en AWS Academy Learner Lab, `us-east-1`, con
`cloud/prove.py all` y `cloud/prove.py replica`. Informes completos: `cloud/reports/prueba-20261210-2011.md`
y `cloud/reports/prueba-20261210-2013.md`. Informe con gráficas: `docs/informe_nube/` (LaTeX, cifras generadas con `cloud/informe.py`). Para repetir todo en otra cuenta: [GUIA_INFORME_NUBE.md](GUIA_INFORME_NUBE.md).

| Prueba | Resultado medido | |
| :--- | :--- | :---: |
| Carga, 30 alumnos | 240/240 procesados, 0 perdidos, 7 procesadores en paralelo, latencia p95 60,1 ms | PASA |
| Carga, 300 alumnos | 2400/2400 procesados, 0 perdidos, 16 procesadores en paralelo, latencia p95 69,2 ms, 0 limitaciones | PASA |
| Corte de internet | 48 escaneos en el outbox, conservados tras reiniciar y procesados al volver la conexión; 0 perdidos | PASA |
| Caos (30 % de fallos) | 320/320 procesados, 158 recuperados por reintento, máx. 2 intentos, 0 en la DLQ, 40/40 presentes | PASA |
| Mensaje envenenado | El alumno sano no se bloqueó (8/8, Presente); el veneno llegó a la DLQ a los 152 s y saltó la alarma con su correo | PASA |
| Laptop caída | `/v1/health` la marcó caída a los ≈96 s del último latido; alarma y correo a los ≈4,3 min (261 s); vuelta a OK tras el apagado | PASA |
| Backup | Radio-mapa 13 → 0 → 13 puntos, idéntico, restaurado en 2,1 s; 2 versiones en S3; PITR activo; snapshot diario generado | PASA |
| Réplica entre regiones | Un registro escrito en `us-east-1` apareció en `us-west-2` a los 3,4 s | PASA |

Los tiempos de detección de la laptop caída de esta tabla ya están corregidos: en esa ejecución el
script marcaba el último latido 20 s tarde (76 s y 241 s en el informe). Ya está arreglado en `prove.py`.

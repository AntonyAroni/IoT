# Guía: repetir las pruebas en AWS y generar el informe

Para quien ejecute las pruebas de escalabilidad y tolerancia a fallos con **su propio AWS Academy
Learner Lab** y entregue el informe LaTeX (`docs/informe_nube/`).

No hay que escribir nada a mano: los scripts despliegan la nube, hacen las pruebas, escriben las
cifras en el informe y descargan las gráficas. Tú solo ejecutas los comandos y tomas las capturas.

**Tiempo total:** alrededor de una hora (despliegue 5 min, pruebas 30, demo y capturas 30).

---

## 0. Qué necesitas

- Windows con Python 3.10 o superior.
- Este repositorio en la rama `integracion/main-epcc`.
- Tu Learner Lab de AWS Academy, con tiempo de sesión suficiente (la sesión dura 4 h).
- Un correo al que puedas entrar desde el celular o la PC (llegan las alarmas).
- Una cuenta de Overleaf.

Abre **PowerShell** en la carpeta del repositorio. Todos los comandos se escriben ahí.

## 1. Preparar Python (una sola vez)

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt -r cloud/requirements.txt
```

Si PowerShell no deja activar el entorno, ejecuta antes
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` y responde `S`.

Las demás veces solo hace falta `.\venv\Scripts\Activate.ps1`.

## 2. Credenciales del Learner Lab (cada vez que inicias el lab)

1. En el Learner Lab pulsa **Start Lab** y espera a que el círculo junto a "AWS" se ponga verde.
2. Pulsa **AWS Details → AWS CLI: Show** y copia todo el bloque, desde `[default]` hasta el final
   de `aws_session_token`.
3. Abre el archivo de credenciales:

   ```powershell
   New-Item -ItemType Directory -Force $env:USERPROFILE\.aws | Out-Null
   notepad $env:USERPROFILE\.aws\credentials
   ```

   Si el Bloc de notas pregunta si quieres crear el archivo, responde **Sí**. Borra lo que haya,
   pega el bloque y guarda con **Ctrl+S**.

Las credenciales caducan al terminar la sesión del lab. Si un comando da `ExpiredToken` o
`voc-cancel-cred`, repite este paso.

**Nunca** pegues las credenciales en un chat, en git ni en el informe.

## 3. Desplegar la nube (5 minutos)

```powershell
python cloud/deploy.py deploy --email TU_CORREO --replica
```

- Crea todo con CloudFormation: API, Lambdas, colas, tablas, alarmas, etc.
- `--replica` añade la copia de la asistencia en otra región (`us-west-2`). Si falla en tu cuenta,
  vuelve a ejecutar el comando sin `--replica`; el informe marcará esa prueba como OMITIDA.
- Te llegará un correo **"AWS Notification - Subscription Confirmation"**. Pulsa
  **Confirm subscription**: sin eso no llegan las alarmas.
  Haz una captura de la página "Subscription confirmed" y guárdala como
  `docs/informe_nube/figuras/07_sns_suscripcion_confirmada.png` (reemplaza la que ya está).

Comprueba que todo quedó bien:

```powershell
python cloud/deploy.py status
```

Las 4 alarmas deben quedar en `OK`. Justo después de desplegar pueden salir en `INSUFFICIENT_DATA`:
espera unos 5 minutos antes del paso 4.

## 4. Pruebas reales (unos 30 minutos)

```powershell
python cloud/prove.py all
```

No cierres la terminal ni suspendas la PC. Hace, en este orden: carga de 30 y 300 alumnos, corte
de internet, caos, mensaje envenenado, backup, laptop caída y réplica. Al final escribe el informe
en `cloud/reports/prueba-AAAAMMDD-HHMM.md`.

Durante las pruebas te llegarán **4 correos de alarma**. Haz una captura de cada uno (que se vea el
asunto y el texto) y guárdala en `docs/informe_nube/figuras/` con estos nombres:

| Correo | Archivo |
| :--- | :--- |
| `ALARM: "ips-cloud-escaneos-en-dlq"` | `08_correo_dlq_alarma.png` |
| `OK: "ips-cloud-escaneos-en-dlq"` | `09_correo_dlq_ok.png` |
| `ALARM: "ips-cloud-laptop-sin-latido"` | `10_correo_laptop_alarma.png` |
| `OK: "ips-cloud-laptop-sin-latido"` | `11_correo_laptop_ok.png` |

## 5. Llenar el informe (justo después, con el lab encendido)

```powershell
python cloud/informe.py
```

Hace cuatro cosas:

1. Lee el informe de las pruebas que acabas de hacer.
2. Escribe todas las cifras en `docs/informe_nube/resultados.tex`.
3. Descarga de CloudWatch las 6 gráficas de esas pruebas a `docs/informe_nube/figuras/`.
4. Arma `docs/informe_nube_overleaf.zip` y lista las capturas que faltan.

Hazlo **en seguida**: las gráficas se descargan de AWS y necesitan el lab encendido. Si sale
"NO SE PUDIERON DESCARGAR", renueva las credenciales (paso 2) y vuelve a ejecutarlo.

## 6. Demo del salón y capturas de la consola (unos 30 minutos)

Abre la consola de AWS desde el Learner Lab (enlace **AWS** en verde) y comprueba arriba a la
derecha que la región sea **N. Virginia (us-east-1)**.

Ejecuta las tres demos, una detrás de otra. Cada una termina diciendo qué capturar y con los
nombres exactos de la cola y la tabla (llevan un sufijo aleatorio):

```powershell
python cloud/demo_salon.py salon          # 1, 5 y 10 salones de 40 alumnos (unos 6 min)
python cloud/demo_salon.py veneno         # un escaneo dañado termina en la DLQ (unos 3 min)
python cloud/demo_salon.py laptop-caida   # la laptop deja de latir y salta la alarma (unos 5 min)
```

Lo de la demo se queda a la vista (alumnos, mensaje en la DLQ, alarma activa) hasta que la limpies,
así que puedes capturar con calma. Te llegarán otra vez correos de alarma: ignóralos.

Guarda cada captura en `docs/informe_nube/figuras/` con el nombre exacto. Con **Win+Shift+S**
recortas la pantalla; luego, en la notificación del recorte, **Guardar como → PNG**.

| Archivo | Dónde en la consola |
| :--- | :--- |
| `c01_lambda_monitor.png` | Lambda → Functions → `ips-cloud-processor` → pestaña **Monitor** (gráfica *Concurrent executions*) |
| `c02_sqs_monitoreo.png` | SQS → Queues → `ips-cloud-ScanQueue-….fifo` → pestaña **Monitoring** |
| `c03_dynamodb_salon.png` | DynamoDB → Tables → `ips-cloud-AttendanceTable-…` → **Explore table items** |
| `c04_dashboard.png` | CloudWatch → Dashboards → `ips-cloud-tablero` |
| `c05_dynamodb_replica.png` | DynamoDB → `ips-cloud-AttendanceTable-…` → pestaña **Global tables** |
| `c06_sqs_dlq_config.png` | SQS → `ips-cloud-ScanQueue-….fifo` → pestaña **Dead-letter queue** |
| `c07_dlq_mensaje.png` | SQS → `ips-cloud-ScanDLQ-….fifo` → **Send and receive messages** → **Poll for messages** → abrir el mensaje |
| `c08_eventbridge_reglas.png` | Amazon EventBridge → **Rules** |
| `c09_alarmas.png` | CloudWatch → **Alarms** → All alarms (con `ips-cloud-laptop-sin-latido` en *In alarm*) |
| `c10_s3_versiones.png` | S3 → bucket `ips-cloud-databucket-…` → `backups/` → `radio-map.json` → pestaña **Versions** |
| `c11_dynamodb_pitr.png` | DynamoDB → `ips-cloud-AttendanceTable-…` → pestaña **Backups** |
| `c12_cloudformation_recursos.png` | CloudFormation → Stacks → `ips-cloud` → pestaña **Resources** |

Cuando termines las capturas:

```powershell
python cloud/demo_salon.py limpiar        # borra lo de la demo; las alarmas vuelven a OK
python cloud/informe.py --sin-graficas    # vuelve a armar el zip con tus capturas
```

El último comando debe terminar con "Están todas las capturas". Si no, te dice cuáles faltan.

## 7. Compilar en Overleaf

1. En Overleaf: **New Project → Upload Project** y elige `docs/informe_nube_overleaf.zip`.
2. Compila con **pdfLaTeX** (el compilador por defecto). El archivo principal es `main.tex`.

El informe toma las cifras de `resultados.tex`. **No lo edites a mano**: si repites las pruebas,
vuelve a ejecutar `python cloud/informe.py` y sube el zip nuevo.

Si falta una captura de correo, el PDF muestra un recuadro "Falta la captura" en su lugar. Si
falta una captura de la consola, simplemente no aparece.

## 8. Al terminar (opcional)

```powershell
python cloud/deploy.py destroy --purge-data
```

Borra toda la infraestructura **y los datos**. No se puede deshacer: hazlo solo cuando el informe
ya esté compilado y revisado.

---

## Problemas frecuentes

| Mensaje | Qué hacer |
| :--- | :--- |
| `ExpiredToken`, `voc-cancel-cred` o `InvalidClientTokenId` | Las credenciales caducaron o la sesión del lab terminó: paso 2. |
| `Falta cloud/.cloud.env` | Aún no desplegaste en esta PC: paso 3. |
| Una prueba sale `FALLA` | Vuelve a ejecutar `python cloud/prove.py all` y luego `python cloud/informe.py`; el informe usa siempre la ejecución más reciente. |
| No llegan los correos | Revisa spam y que hayas pulsado *Confirm subscription* (paso 3). Para cambiar de correo: `python cloud/deploy.py set --email OTRO_CORREO`. |
| Overleaf da un error al compilar | Copia las primeras líneas del error (panel *Logs and output files*) y pásaselas al equipo. |

**Aviso:** la cuenta del primer intento quedó desactivada al final de la sesión (el lab mostró
"AWS account deactivated"), sin motivo conocido (no fue el presupuesto: llevaba $5,9 de $50). Por eso el paso 5 va justo
después de las pruebas: si te pasa lo mismo, lo medido ya queda guardado en `cloud/reports/` y en
`docs/informe_nube/figuras/`.

## Qué hace cada script

| Script | Para qué |
| :--- | :--- |
| `cloud/deploy.py` | Crea, actualiza o borra la nube con CloudFormation (`cloud/template.yaml`). |
| `cloud/prove.py` | Pruebas reales en AWS; verifica leyendo DynamoDB, SQS y CloudWatch directamente. |
| `cloud/informe.py` | Escribe las cifras del informe, descarga las gráficas y arma el zip de Overleaf. |
| `cloud/demo_salon.py` | Demostraciones para capturar la consola (salón, mensaje dañado, laptop caída). |
| `cloud/evidence.py` | Descarga gráficas de CloudWatch para cualquier intervalo (lo usa `informe.py`). |
| `cloud/restore_from_cloud.py` | Protocolo de emergencia: recupera el radio-mapa y la asistencia desde la nube. |

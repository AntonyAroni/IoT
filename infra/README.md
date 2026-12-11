# Despliegue en AWS (infraestructura como código)

`cloudformation/ips-learner-lab.yaml` levanta el servidor en el **Sandbox del curso AWS Academy
Cloud Architecting** (o en un Learner Lab):

| Recurso | Para qué |
| :--- | :--- |
| EC2 (`t3.small`, Amazon Linux 2023) | Corre el servidor en Docker y Caddy delante |
| IP elástica + `<ip>.sslip.io` | Dirección fija con **HTTPS/WSS** y certificado válido, sin comprar dominio |
| 3 tablas DynamoDB | Radio-mapa, asistencia y padrón (`IPS_STORAGE=dynamodb`) |
| Grupo de seguridad | 443 y 80 abiertos; SSH cerrado salvo que pongas tu IP |

No crea roles IAM (el sandbox solo tiene IAM de lectura): usa el perfil existente
`EMR_EC2_DefaultRole`, que tiene acceso completo a DynamoDB. En un Learner Lab, cambia el parámetro
`InstanceProfileName` a `LabInstanceProfile`.

Límites del sandbox: 20 USD de presupuesto, sesiones de 3 h, instancias `t2`/`t3` hasta medium
(máximo 9: **lanzar más suspende la cuenta**), discos `gp2` de hasta 35 GB y sin registro de dominios.

## Desplegar

1. Sube a GitHub la rama que quieras desplegar: la instancia la clona al arrancar
   (`RepoBranch`, por defecto `integracion/main-epcc`).
2. En el sandbox: **Start Lab**, espera al círculo verde y abre la consola de AWS.
3. **CloudFormation → Crear pila → Cargar un archivo de plantilla** → `ips-learner-lab.yaml`.
4. Parámetros: un `AdminToken` de al menos 16 caracteres; el resto puede quedar por defecto.
5. Crear la pila y esperar a `CREATE_COMPLETE` (~3 min). La instancia tarda ~5 min más en
   construir la imagen y obtener el certificado.
6. En **Salidas**: `ServerUrl` va en la app («Cambiar IP», con `https://`) y `DashboardUrl` es
   el tablero.

Por línea de comandos:

```bash
aws cloudformation deploy --template-file infra/cloudformation/ips-learner-lab.yaml \
  --stack-name ips-epcc --parameter-overrides AdminToken=<token-de-16-o-mas>
aws cloudformation describe-stacks --stack-name ips-epcc --query "Stacks[0].Outputs"
```

## Qué saber

- **Sesiones del lab:** al acabar la sesión la instancia se detiene. Al volver a **Start Lab**
  arranca sola, Docker relanza los contenedores y la dirección no cambia.
- **Datos:** el radio-mapa, la asistencia y el padrón viven en DynamoDB. La primera vez, la tabla
  del radio-mapa se siembra con `data/radio_map_real.json`. Las tablas tienen `Retain`: borrar la
  pila no las borra.
- **Actualizar el código:** sube los cambios a la rama y, en la instancia,
  `cd /opt/ips/app && git pull && docker build -t ips-server . && docker rm -f ips` y vuelve a
  lanzar el contenedor con el `docker run` del `UserData`. O borra la pila y créala de nuevo: los
  datos se conservan en las tablas.
- **Token:** viaja en los datos de usuario de la instancia y queda en `/opt/ips/ips.env` (solo
  root). Es suficiente para el lab; en producción iría en Secrets Manager.
- **Escaneos de campo y dispositivos** siguen en ficheros, en `/opt/ips/data` de la instancia.
- **La app** se descarga en local (`/apk` del servidor de la laptop) o se instala por USB: la
  imagen de Docker no incluye el APK.

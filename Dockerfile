# Servidor IPS (FastAPI + WebSockets) empaquetado para el despliegue de infra/.
#
#   docker build -t ips-server .
#   docker run -p 8000:8000 -e IPS_ADMIN_TOKEN=... ips-server            # datos en JSON
#   docker run ... -e IPS_STORAGE=dynamodb -e IPS_DYNAMO_...=... ips-server # datos en DynamoDB
FROM python:3.12-slim

WORKDIR /app

COPY backend/requirements.txt backend/requirements-aws.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt -r backend/requirements-aws.txt

COPY backend/ backend/
COPY frontend_stations/ frontend_stations/
# El radio-mapa medido en la EPCC: siembra la tabla de DynamoDB en el primer arranque.
COPY data/radio_map_real.json data/radio_map_baseline.json data/

ENV IPS_BUILDING_MODEL=epcc \
    IPS_RADIO_MAP_PATH=/app/data/radio_map_real.json \
    PYTHONUNBUFFERED=1

RUN useradd --create-home ips && mkdir -p /data && chown ips /data /app/data
USER ips

EXPOSE 8000
# Detrás de Caddy: --proxy-headers para que el servidor vea la IP real de cada cliente.
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]

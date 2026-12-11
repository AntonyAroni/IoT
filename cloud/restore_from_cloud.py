"""
Protocolo de emergencia: preparar una laptop de reemplazo desde la nube.

    python cloud/restore_from_cloud.py                    radio-mapa y asistencia más recientes
    python cloud/restore_from_cloud.py --list             historial de versiones del radio-mapa
    python cloud/restore_from_cloud.py --version <ID>     una versión anterior del radio-mapa

Solo usa la API (URL y clave en cloud/.cloud.env o en IPS_CLOUD_URL / IPS_CLOUD_API_KEY); no
necesita credenciales de AWS. Guarda:

- data/radio_map_real.json        (el actual se copia antes a .backup)
- data/attendance_log.json        la asistencia que respaldó la laptop caída
- data/asistencia_nube_<aula>.json  la asistencia que calculó la nube, por aula (con --rooms)

Después basta arrancar el servidor como siempre (README, "Levantar el sistema en la EPCC").
"""
import argparse
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def get(url, key, path):
    request = urllib.request.Request(f"{url}{path}", headers={"X-Api-Key": key})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def save(path: Path, content: bytes):
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".backup"))
    path.write_bytes(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--version", default=None)
    parser.add_argument("--rooms", default="S301,S302,S303")
    args = parser.parse_args()

    env = deploy.read_env_file()
    url = os.environ.get("IPS_CLOUD_URL") or env.get("IPS_CLOUD_URL")
    key = os.environ.get("IPS_CLOUD_API_KEY") or env.get("IPS_CLOUD_API_KEY")
    if not url or not key:
        sys.exit("Falta la URL o la clave de la nube (cloud/.cloud.env o IPS_CLOUD_URL / IPS_CLOUD_API_KEY).")

    if args.list:
        status, body, _ = get(url, key, "/v1/backups/radio-map/versions")
        for v in json.loads(body)["versions"]:
            print(f"{v['last_modified']}  {v['bytes']:>7} B  {v['version_id']}{'  (actual)' if v['is_latest'] else ''}")
        return

    path = "/v1/backups/radio-map" + (f"?version={args.version}" if args.version else "")
    status, body, headers = get(url, key, path)
    if status != 200:
        sys.exit(f"No se pudo descargar el radio-mapa: HTTP {status} {body[:200]}")
    points = json.loads(body)
    save(ROOT / "data" / "radio_map_real.json", body)
    print(f"Radio-mapa: {len(points)} puntos (versión {headers.get('x-version-id')}) -> data/radio_map_real.json")

    status, body, headers = get(url, key, "/v1/backups/attendance-log")
    if status == 200:
        save(ROOT / "data" / "attendance_log.json", body)
        print(f"Asistencia de la laptop: {len(json.loads(body))} registros ({headers.get('x-last-modified')}) -> data/attendance_log.json")
    else:
        print("Sin respaldo de asistencia de la laptop todavía.")

    for room in [r.strip() for r in args.rooms.split(",") if r.strip()]:
        status, body, _ = get(url, key, f"/v1/attendance/{room}")
        if status == 200:
            data = json.loads(body)
            (ROOT / "data" / f"asistencia_nube_{room}.json").write_bytes(body)
            print(f"Asistencia calculada en la nube, {room}: {data['by_status']}")

    print("\nListo. Arranca el servidor con IPS_RADIO_MAP_PATH=data/radio_map_real.json (ver README).")


if __name__ == "__main__":
    main()

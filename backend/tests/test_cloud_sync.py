"""
Sincronización con la nube (backend/services/cloud_sync.py): outbox, latido y respaldos.

Sin red real: el transporte HTTP se sustituye por uno falso que puede "cortar internet".
"""
import json
import os
import tempfile
import unittest

from backend.config import CloudConfig
from backend.services.cloud_sync import CloudSync


class FakeCloud:
    """Transporte falso: registra las peticiones y responde según el estado de la 'red'."""

    def __init__(self):
        self.online = True
        self.scan_status = 202
        self.requests = []
        self.received_scans = []

    def __call__(self, method, url, body, headers, timeout):
        if not self.online:
            raise OSError("sin conexión")
        payload = json.loads(body.decode("utf-8")) if body else None
        self.requests.append((method, url, payload, headers))
        if url.endswith("/v1/scans"):
            if self.scan_status == 202:
                self.received_scans.extend(payload["scans"])
                return 202, json.dumps({"accepted": len(payload["scans"]), "rejected": []}).encode()
            return self.scan_status, b'{"error": "x"}'
        if url.endswith("/v1/heartbeat"):
            return 200, b'{"ok": true}'
        if "/v1/backups/" in url:
            return 200, json.dumps({"version_id": f"v{len(self.requests)}"}).encode()
        return 404, b"{}"

    def calls(self, suffix):
        return [r for r in self.requests if r[1].endswith(suffix)]


class Clock:
    def __init__(self, now=1_765_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class CloudSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.outbox = os.path.join(self.tmp.name, "outbox.sqlite3")
        self.radio_map = os.path.join(self.tmp.name, "radio_map.json")
        with open(self.radio_map, "w", encoding="utf-8") as f:
            json.dump([{"id": "RP_1"}], f)
        self.cloud = FakeCloud()
        self.clock = Clock()

    def make_sync(self, **overrides):
        cfg = CloudConfig(url="https://nube.example", api_key="k", station_id="laptop1",
                          outbox_file=self.outbox, **overrides)
        sync = CloudSync(cfg, radio_map_path=self.radio_map, transport=self.cloud, clock=self.clock)
        self.addCleanup(lambda: sync._outbox._conn.close() if sync._outbox else None)
        return sync

    def scan(self, i, student="EST_01"):
        return {"student_id": student, "room_id": "S303", "timestamp": 1_765_000_000.0 + i,
                "readings": {"aa:bb": -60.0}}

    def test_sin_url_no_hace_nada(self):
        sync = CloudSync(CloudConfig(url=None, outbox_file=self.outbox), transport=self.cloud)
        sync.enqueue_scan(self.scan(0))
        sync.start()
        sync.run_once()
        self.assertEqual(sync.status(), {"enabled": False})
        self.assertEqual(self.cloud.requests, [])
        self.assertFalse(os.path.exists(self.outbox))

    def test_envia_en_lotes_de_10_y_en_orden(self):
        sync = self.make_sync()
        for i in range(25):
            sync.enqueue_scan(self.scan(i))
        sync.run_once()
        batches = self.cloud.calls("/v1/scans")
        self.assertEqual([len(b[2]["scans"]) for b in batches], [10, 10, 5])
        self.assertEqual([s["timestamp"] for s in self.cloud.received_scans],
                         [self.scan(i)["timestamp"] for i in range(25)])
        self.assertEqual(sync.status()["outbox_pending"], 0)
        self.assertEqual(batches[0][3]["X-Api-Key"], "k")

    def test_scan_id_estable_para_deduplicar_en_la_nube(self):
        sync = self.make_sync()
        sync.enqueue_scan(self.scan(0))
        sync.run_once()
        sent = self.cloud.received_scans[0]
        self.assertEqual(sent["scan_id"], "laptop1-EST_01-1765000000000")
        self.assertEqual(sent["source"], "laptop:laptop1")

    def test_corte_de_internet_no_pierde_escaneos(self):
        sync = self.make_sync()
        self.cloud.online = False
        for i in range(30):
            sync.enqueue_scan(self.scan(i))
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 30)
        self.assertGreaterEqual(sync.stats["failed_attempts"], 1)

        # Vuelve internet, pero se respeta la espera antes de reintentar.
        self.cloud.online = True
        sync.run_once()
        self.assertEqual(self.cloud.received_scans, [])
        self.clock.now += 120
        sync.run_once()
        self.assertEqual(len(self.cloud.received_scans), 30)
        self.assertEqual(sync.status()["outbox_pending"], 0)

    def test_errores_5xx_y_429_se_reintentan(self):
        sync = self.make_sync()
        self.cloud.scan_status = 503
        sync.enqueue_scan(self.scan(0))
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 1)
        self.cloud.scan_status = 429
        self.clock.now += 120
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 1)
        self.cloud.scan_status = 202
        self.clock.now += 120
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 0)

    def test_lote_invalido_no_bloquea_el_outbox(self):
        sync = self.make_sync()
        self.cloud.scan_status = 400
        sync.enqueue_scan(self.scan(0))
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 0)
        self.assertEqual(sync.stats["rejected"], 1)

    def test_el_outbox_sobrevive_a_un_reinicio_de_la_laptop(self):
        sync = self.make_sync()
        self.cloud.online = False
        for i in range(7):
            sync.enqueue_scan(self.scan(i))
        sync.run_once()
        sync._outbox.close()
        sync._outbox = None

        restarted = self.make_sync()
        self.assertEqual(restarted.status()["outbox_pending"], 7)
        self.cloud.online = True
        restarted.run_once()
        self.assertEqual(len(self.cloud.received_scans), 7)

    def test_tope_del_outbox_descarta_los_mas_viejos(self):
        sync = self.make_sync(max_outbox_rows=5)
        self.cloud.online = False
        for i in range(8):
            sync.enqueue_scan(self.scan(i))
        sync.run_once()
        self.assertEqual(sync.status()["outbox_pending"], 5)
        self.assertEqual(sync.stats["dropped"], 3)
        self.cloud.online = True
        self.clock.now += 120
        sync.run_once()
        self.assertEqual([s["timestamp"] for s in self.cloud.received_scans],
                         [self.scan(i)["timestamp"] for i in range(3, 8)])

    def test_latido_periodico_y_aviso_de_apagado(self):
        sync = CloudSync(
            CloudConfig(url="https://nube.example", api_key="k", station_id="laptop1", outbox_file=self.outbox),
            transport=self.cloud, clock=self.clock, status_provider=lambda: {"calibrated_points": 13},
        )
        sync.run_once()
        sync.run_once()
        beats = self.cloud.calls("/v1/heartbeat")
        self.assertEqual(len(beats), 1)
        self.assertEqual(beats[0][2]["status"], "up")
        self.assertEqual(beats[0][2]["calibrated_points"], 13)

        self.clock.now += 31
        sync.run_once()
        self.assertEqual(len(self.cloud.calls("/v1/heartbeat")), 2)

        sync.stop()
        self.assertEqual(self.cloud.calls("/v1/heartbeat")[-1][2]["status"], "stopping")

    def test_respalda_el_radio_mapa_solo_si_cambio(self):
        sync = self.make_sync()
        sync.run_once()
        self.assertEqual(len(self.cloud.calls("/v1/backups/radio-map")), 1)

        self.clock.now += 60
        sync.run_once()
        self.assertEqual(len(self.cloud.calls("/v1/backups/radio-map")), 1)

        with open(self.radio_map, "w", encoding="utf-8") as f:
            json.dump([{"id": "RP_1"}, {"id": "RP_2"}], f)
        self.clock.now += 60
        sync.run_once()
        uploads = self.cloud.calls("/v1/backups/radio-map")
        self.assertEqual(len(uploads), 2)
        self.assertEqual(len(uploads[-1][2]), 2)

    def test_no_sube_un_radio_mapa_a_medio_escribir(self):
        with open(self.radio_map, "w", encoding="utf-8") as f:
            f.write('[{"id": "RP_')
        sync = self.make_sync()
        sync.run_once()
        self.assertEqual(self.cloud.calls("/v1/backups/radio-map"), [])


if __name__ == "__main__":
    unittest.main()

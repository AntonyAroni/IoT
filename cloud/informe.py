"""
Llena el informe LaTeX (docs/informe_nube) con los resultados reales de las pruebas en AWS.

    python cloud/informe.py                  cifras + gráficas de CloudWatch + zip para Overleaf
    python cloud/informe.py --sin-graficas   solo cifras y zip (no necesita AWS)

1. Lee el informe más reciente de cloud/reports/ que escribió `prove.py all`. Si a ese le falta una
   prueba (p. ej. la réplica se probó aparte), la toma del informe más cercano del MISMO despliegue.
2. Escribe docs/informe_nube/resultados.tex con todas las cifras que usa main.tex.
3. Descarga de CloudWatch las 6 gráficas de esa batería de pruebas (necesita el lab encendido).
4. Empaqueta docs/informe_nube_overleaf.zip para subirlo a Overleaf y lista las capturas que faltan.
"""
import argparse
import json
import re
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

CLOUD_DIR = Path(__file__).resolve().parent
ROOT = CLOUD_DIR.parent
REPORTS = CLOUD_DIR / "reports"
INFORME = ROOT / "docs" / "informe_nube"
FIGURAS = INFORME / "figuras"
ZIP = ROOT / "docs" / "informe_nube_overleaf.zip"
LIMA = timezone(timedelta(hours=-5))
TESTS = ["preflight", "scale", "outbox", "chaos", "poison", "backup", "heartbeat", "replica"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
         "octubre", "noviembre", "diciembre"]

# Imágenes que usa main.tex. Las de CloudWatch las genera este script; las demás son capturas a mano.
GRAFICAS = ["01_instancias_lambda", "02_escaneos_procesados", "03_latencia", "04_dlq_alarma",
            "05_laptop_caida_alarma", "06_errores_y_limitacion"]
CAPTURAS = {
    "07_sns_suscripcion_confirmada.png": "Página 'Subscription confirmed' tras pulsar el enlace del correo de AWS",
    "08_correo_dlq_alarma.png": "Correo 'ALARM: ips-cloud-escaneos-en-dlq'",
    "09_correo_dlq_ok.png": "Correo 'OK: ips-cloud-escaneos-en-dlq'",
    "10_correo_laptop_alarma.png": "Correo 'ALARM: ips-cloud-laptop-sin-latido'",
    "11_correo_laptop_ok.png": "Correo 'OK: ips-cloud-laptop-sin-latido'",
    "c01_lambda_monitor.png": "Lambda > ips-cloud-processor > Monitor (tras demo_salon.py salon)",
    "c02_sqs_monitoreo.png": "SQS > cola ScanQueue...fifo > Monitoring",
    "c03_dynamodb_salon.png": "DynamoDB > tabla AttendanceTable > Explore table items",
    "c04_dashboard.png": "CloudWatch > Dashboards > ips-cloud-tablero",
    "c05_dynamodb_replica.png": "DynamoDB > tabla AttendanceTable > Global tables",
    "c06_sqs_dlq_config.png": "SQS > cola ScanQueue...fifo > Dead-letter queue",
    "c07_dlq_mensaje.png": "SQS > cola ScanDLQ...fifo > Send and receive messages > Poll for messages (tras demo_salon.py veneno)",
    "c08_eventbridge_reglas.png": "EventBridge > Rules",
    "c09_alarmas.png": "CloudWatch > Alarms (tras demo_salon.py laptop-caida)",
    "c10_s3_versiones.png": "S3 > bucket databucket > backups/radio-map.json > Versions",
    "c11_dynamodb_pitr.png": "DynamoDB > tabla AttendanceTable > Backups",
    "c12_cloudformation_recursos.png": "CloudFormation > ips-cloud > Resources",
}


# ---------------------------------------------------------------------- lectura

def usable(res):
    return isinstance(res, dict) and res.get("passed") is not None and "error" not in res


def load_results():
    files = sorted(REPORTS.glob("prueba-*.json"))
    reports = [(f, json.loads(f.read_text(encoding="utf-8"))) for f in files]
    bases = [i for i, (_, r) in enumerate(reports) if usable(r.get("scale"))]
    if not bases:
        sys.exit("No hay ningún informe con la prueba de escalabilidad en cloud/reports/.\n"
                 "Ejecuta antes:  python cloud/prove.py all")
    b = bases[-1]
    base_file, base = reports[b]
    api = base.get("preflight", {}).get("api")
    merged, sources = {"meta": base.get("meta") or {}}, {}
    for name in TESTS:
        if usable(base.get(name)):
            merged[name], sources[name] = base[name], base_file.name
            continue
        # Solo informes del mismo despliegue (misma URL de API): nunca mezclar cuentas distintas.
        near = sorted((abs(i - b), i) for i, (_, r) in enumerate(reports)
                      if usable(r.get(name)) and r.get("preflight", {}).get("api") == api)
        if near:
            f, r = reports[near[0][1]]
            merged[name], sources[name] = r[name], f.name
        else:
            merged[name], sources[name] = base.get(name) or {}, None
    return merged, sources, base_file


# ---------------------------------------------------------------------- formato

def esc(text):
    return re.sub(r"([_%&#$])", r"\\\1", str(text))


def dec(x, n=1):
    return "--" if x is None else f"{float(x):.{n}f}".replace(".", ",")


def ent(x):
    return "--" if x is None else f"{int(round(float(x))):,}".replace(",", "\\,")


def estado(res):
    return {True: r"\pasa", False: r"\falla"}.get((res or {}).get("passed"), r"\omitida")


def presentes(res, students):
    return f"{(res.get('final_attendance') or {}).get('PRESENT_CONFIRMED', 0)}/{students}"


def fecha(meta, base_file):
    if meta.get("started_at"):
        day = datetime.fromisoformat(meta["started_at"]).astimezone(LIMA).date()
    else:
        day = datetime.strptime(base_file.stem.split("-")[1], "%Y%m%d").date()
    return f"{day.day} de {MESES[day.month - 1]} de {day.year}"


# ---------------------------------------------------------------------- cifras

def macros(r, base_file):
    m = {}
    pre, meta = r.get("preflight") or {}, r.get("meta") or {}
    m["fechaPruebas"] = fecha(meta, base_file)
    m["regionPruebas"] = esc(pre.get("region", "us-east-1"))
    m["limiteCuenta"] = ent(pre.get("account_lambda_concurrency_limit"))

    # Escalabilidad: primer y último nivel de carga.
    levels = (r.get("scale") or {}).get("levels") or [{}]
    lo, hi = levels[0], levels[-1]
    for tag, lv in (("A", lo), ("B", hi)):
        procs = lv.get("cw_processor_max_concurrency") or lv.get("lambda_instances_used")
        m[f"escAlumnos{tag}"] = ent(lv.get("students"))
        m[f"escEnviados{tag}"] = ent(lv.get("scans_sent"))
        m[f"escProcesados{tag}"] = ent(lv.get("processed_unique"))
        m[f"escPerdidos{tag}"] = ent(lv.get("lost"))
        m[f"escProcMax{tag}"] = ent(procs)
        m[f"escTasa{tag}"] = dec(lv.get("processing_rate_per_s"))
        m[f"escPcincuenta{tag}"] = dec(lv.get("e2e_latency_ms_p50"))
        m[f"escPnoventa{tag}"] = dec(lv.get("e2e_latency_ms_p95"))
        m[f"escApi{tag}"] = ent(lv.get("api_latency_ms_p95"))
        m[f"escReintentos{tag}"] = ent((lv.get("requests_retried") or 0) + (lv.get("cw_throttles") or 0))
        m[f"escPresentes{tag}"] = presentes(lv, lv.get("students", "--"))
    m["escIngMaxB"] = ent(hi.get("cw_ingest_max_concurrency"))
    ing = hi.get("cw_ingest_max_concurrency")
    m["capInstancias"] = (f"Instancias de Lambda en paralelo (CloudWatch). Con {m['escAlumnosB']} alumnos hubo hasta "
                          f"{m['escProcMaxB']} procesadores" + (f" y {ent(ing)} instancias de ingesta" if ing else "")
                          + "; al terminar la carga bajan solas. El pico siguiente es la prueba de caos.")
    factor = (hi.get("students") or 0) / max(1, lo.get("students") or 1)
    lost = sum(lv.get("lost") or 0 for lv in levels)
    limited = sum((lv.get("requests_retried") or 0) + (lv.get("cw_throttles") or 0) for lv in levels)
    texto = (f"Con {ent(factor)} veces más carga, AWS pasó solo de {m['escProcMaxA']} a {m['escProcMaxB']} "
             f"procesadores en paralelo, la latencia p95 de procesamiento pasó de {m['escPnoventaA']} a "
             f"{m['escPnoventaB']}\\,ms y ")
    texto += "no se perdió ningún escaneo." if lost == 0 else f"se perdieron {lost} escaneos."
    if limited == 0:
        texto += (f" El tope de {m['escTasaB']} escaneos/s lo puso el cliente de prueba (una sola PC), no AWS: "
                  "no hubo limitaciones ni reintentos.")
    else:
        texto += f" Hubo {limited} peticiones limitadas o reintentadas."
    m["escConclusion"] = texto
    m["resumenEscala"] = (f"{m['escEnviadosB']} escaneos " + ("sin pérdidas" if lost == 0 else f"con {lost} pérdidas")
                          + f"; AWS pasó solo de {m['escProcMaxA']} a {m['escProcMaxB']} procesadores en paralelo.")
    m["resEscala"] = estado(r.get("scale"))

    # Corte de internet (outbox).
    o = r.get("outbox") or {}
    students = o.get("students") or sum((o.get("final_attendance") or {}).values()) or "--"
    m["outAlumnos"] = ent(students) if students != "--" else "--"
    m["outEscaneos"] = ent(o.get("scans"))
    m["outPendientes"] = ent(o.get("pending_while_offline"))
    m["outPendientesReinicio"] = ent(o.get("pending_after_restart"))
    m["outProcesados"] = ent(o.get("processed_in_cloud"))
    m["outPerdidos"] = ent(o.get("lost"))
    m["outPresentes"] = presentes(o, students)
    if o.get("passed") and o.get("lost") == 0:
        m["resumenOutbox"] = (f"La laptop guardó {m['outPendientes']} escaneos en disco, sobrevivió a un reinicio "
                              "y los envió al volver la conexión.")
    else:
        m["resumenOutbox"] = f"{m['outProcesados']} de {m['outEscaneos']} escaneos llegaron a la nube tras el corte."
    m["resOutbox"] = estado(o)

    # Caos.
    c = r.get("chaos") or {}
    rate = c.get("chaos_rate") or 0
    m["caosTasa"] = ent(rate * 100)
    m["caosAlumnos"] = ent(c.get("students"))
    m["caosEnviados"] = ent(c.get("scans_sent"))
    m["caosProcesados"] = ent(c.get("processed_unique"))
    m["caosReintentados"] = ent(c.get("scans_after_retry"))
    m["caosIntentosMax"] = ent(c.get("max_receive_count"))
    m["caosPerdidos"] = ent(c.get("lost"))
    m["caosDlq"] = ent(c.get("dlq_new_messages"))
    m["caosPresentes"] = presentes(c, c.get("students", "--"))
    ref = r"(línea verde de la figura~\ref{fig:02_escaneos_procesados.png})"
    if c.get("scans_sent") and (c.get("scans_after_retry") or 0) / c["scans_sent"] > rate:
        m["caosNota"] = (f"Se reintentaron más del {m['caosTasa']}\\,\\% porque, para respetar el orden, cuando "
                         f"falla un escaneo también se devuelven los siguientes del mismo alumno {ref}.")
    else:
        m["caosNota"] = f"Los escaneos recuperados por reintento se ven en la gráfica de escaneos {ref}."
    m["resumenCaos"] = f"{m['caosReintentados']} escaneos recuperados por reintento automático; {m['caosPerdidos']} perdidos."
    m["resCaos"] = estado(c)

    # Mensaje envenenado.
    v = r.get("poison") or {}
    if v.get("healthy_status") == "PRESENT_CONFIRMED":
        m["venSanoTexto"] = (f"El alumno sano procesó sus {ent(v.get('healthy_processed'))} escaneos y terminó en "
                             r"\emph{Presente}: el error no lo bloqueó.")
    else:
        m["venSanoTexto"] = (f"El alumno sano procesó {ent(v.get('healthy_processed'))} escaneos "
                             f"(estado final: {esc(v.get('healthy_status'))}).")
    m["venAlarmaSeg"] = ent(v.get("dlq_alarm_after_s"))
    m["venDlqTexto"] = (f"Tras 5 intentos fallidos, el escaneo pasó a la DLQ (a los {ent(v.get('poison_in_dlq_after_s'))}\\,s "
                        f"del envío) y la alarma saltó a los {m['venAlarmaSeg']}\\,s, con su correo."
                        if v.get("dlq_alarm_fired") else "La alarma de la DLQ no saltó durante la prueba.")
    inspected = v.get("inspected_dlq_message") or {}
    ok_text = {True: f"; la alarma volvió a OK a los {ent(v.get('dlq_ok_after_s'))}\\,s del envío.",
               False: "; la alarma no volvió a OK durante la prueba.",
               None: "; después, la alarma volvió a OK."}[v.get("dlq_alarm_back_to_ok")]
    m["venOkTexto"] = (f"Se inspeccionó el mensaje ({esc(inspected.get('receive_count', '--'))} recepciones) y se borró "
                       f"de la DLQ{ok_text}" if inspected else "No se encontró el mensaje en la DLQ para inspeccionarlo.")
    m["resumenVeneno"] = ("Aislado en la DLQ sin bloquear a otros alumnos; saltó la alarma con su correo."
                          if v.get("passed") else "Ver el detalle en la sección de tolerancia a fallos.")
    m["resVeneno"] = estado(v)

    # Laptop caída. Los informes anteriores a la corrección de prove.py medían desde 20 s después
    # del último latido real; se suman esos 20 s para dar el tiempo verdadero.
    h = r.get("heartbeat") or {}
    fix = 0 if h.get("timing") == "desde_ultimo_latido" else 20
    det = h.get("detected_down_after_s")
    alarm = h.get("alarm_after_s")
    det = det + fix if det is not None else None
    alarm = alarm + fix if alarm is not None else None
    m["latDeteccion"] = ent(det)
    m["latAlarmaSeg"] = ent(alarm)
    m["latAlarmaMin"] = dec(alarm / 60) if alarm is not None else "--"
    m["latOkTexto"] = ("Tras un apagado ordenado, la alarma volvió a OK." if h.get("alarm_back_to_ok")
                       else "La alarma no volvió a OK durante la prueba.")
    m["resumenLatido"] = (f"Detectada a los $\\approx${m['latDeteccion']}\\,s; correo de alarma a los "
                          f"$\\approx${m['latAlarmaMin']}\\,min.")
    m["resLatido"] = estado(h)

    # Backups.
    k = r.get("backup") or {}
    m["bkAntes"] = ent(k.get("points_before"))
    m["bkAccidente"] = ent(k.get("points_after_accident"))
    m["bkDespues"] = ent(k.get("points_after_restore"))
    m["bkIdentico"] = "idéntico al original" if k.get("identical_to_original") else "distinto del original"
    m["bkSeg"] = dec(k.get("restore_seconds"))
    m["bkVersiones"] = ent(k.get("versions_kept"))
    pitr = k.get("pitr_status") == "ENABLED"
    m["bkPitr"] = "Activo: se puede volver a cualquier segundo" if pitr else esc(k.get("pitr_status", "--"))
    key = k.get("snapshot_key") or "--"
    m["bkSnapshot"] = esc(key.rsplit("/", 1)[0] + "/" if "/" in key else key)
    m["resumenBackup"] = (f"Restaurado {m['bkIdentico'].split()[0]} desde S3 en {m['bkSeg']}\\,s; PITR "
                          + ("activo" if pitr else "inactivo") + " en DynamoDB.")
    m["resBackup"] = estado(k)

    # Réplica en otra región.
    rep = r.get("replica") or {}
    region = m["regionPruebas"]
    if rep.get("passed"):
        m["repRegion"] = esc(rep.get("replica_region"))
        m["repSeg"] = dec(rep.get("replicated_after_s"))
        m["repTexto"] = (f"Un registro escrito en \\texttt{{{region}}} apareció en la réplica "
                         f"(\\texttt{{{m['repRegion']}}}) a los {m['repSeg']}\\,s.")
        m["repCorto"] = f"Réplica en {m['repSeg']}\\,s"
        m["resumenReplica"] = (f"Un registro escrito en \\texttt{{{region}}} apareció en "
                               f"\\texttt{{{m['repRegion']}}} a los {m['repSeg']}\\,s.")
    else:
        m["repRegion"] = esc(rep.get("replica_region") or "otra región")
        m["repSeg"] = "--"
        m["repTexto"] = "La prueba de la réplica no se ejecutó en esta cuenta."
        m["repCorto"] = "No ejecutada"
        m["resumenReplica"] = "No se ejecutó (réplica desactivada)."
    m["resReplica"] = estado(rep)
    return m


def write_tex(m, sources, base_file):
    lines = ["% Generado por cloud/informe.py a partir de cloud/reports/ -- no editar a mano.",
             f"% Informe base: {base_file.name}"]
    lines += [f"% {name}: {src or 'sin datos'}" for name, src in sources.items()]
    for name, value in m.items():
        assert re.fullmatch(r"[A-Za-z]+", name), name
        lines.append(f"\\newcommand{{\\{name}}}{{{value}}}")
    path = INFORME / "resultados.tex"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------- gráficas y zip

def graficas(meta):
    if not meta.get("started_at"):
        print("  Este informe no guarda la hora de las pruebas: usa  python cloud/evidence.py --start HH:MM --end HH:MM")
        return
    sys.path.insert(0, str(CLOUD_DIR))
    import evidence
    start = datetime.fromisoformat(meta["started_at"]).astimezone(LIMA) - timedelta(minutes=2)
    end = datetime.fromisoformat(meta["finished_at"]).astimezone(LIMA) + timedelta(minutes=2)
    print(f"  ventana {start:%d/%m %H:%M} - {end:%H:%M} (hora de Lima)")
    evidence.download(start, end, FIGURAS)


def empaquetar():
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(INFORME.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(INFORME).as_posix())
    return ZIP


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sin-graficas", action="store_true", help="no descarga las gráficas de CloudWatch")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    results, sources, base_file = load_results()
    print(f"1. Resultados de {base_file.name}")
    for name, src in sources.items():
        print(f"   {name:<10} {src or 'sin datos'}")
    print(f"2. Cifras escritas en {write_tex(macros(results, base_file), sources, base_file).relative_to(ROOT)}")
    if args.sin_graficas:
        print("3. Gráficas de CloudWatch: omitidas (--sin-graficas)")
    else:
        print("3. Gráficas de CloudWatch:")
        try:
            graficas(results["meta"])
        except Exception as error:  # credenciales caducadas, lab apagado, etc.
            print(f"  NO SE PUDIERON DESCARGAR ({type(error).__name__}: {error}).\n"
                  "  Las gráficas de figuras/ siguen siendo las de una ejecución anterior: renueva las\n"
                  "  credenciales del lab y vuelve a ejecutar  python cloud/informe.py")
    print(f"4. Zip para Overleaf: {empaquetar().relative_to(ROOT)}")
    missing_graphs = [g for g in GRAFICAS if not (FIGURAS / f"{g}.png").exists()]
    missing = {f: d for f, d in CAPTURAS.items() if not (FIGURAS / f).exists()}
    if missing_graphs:
        print(f"\nFaltan gráficas de CloudWatch: {', '.join(missing_graphs)}")
    if missing:
        print("\nCapturas que faltan (guárdalas en docs/informe_nube/figuras/ y vuelve a ejecutar este script):")
        for f, d in missing.items():
            print(f"  {f:<34} {d}")
    else:
        print("\nEstán todas las capturas.")


if __name__ == "__main__":
    main()

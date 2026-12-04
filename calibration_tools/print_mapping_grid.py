"""
Generador de la Cuadrícula de Mapeo a partir del Modelo del Edificio.

Emite la lista de puntos de referencia a levantar en campo —identificador y coordenadas— derivada
del modelo del edificio (por defecto, el pabellón real de la EPCC; `--modelo sintetico` para el
edificio modelo), que es la topología que usan el motor de navegación y el criterio de asistencia.

Existe porque transcribir las coordenadas a mano en la guía las desincronizó del código: la guía
situaba las aulas del piso 1 en x = 4, 10 y 16 mientras el modelo las tiene en x = 2, 10 y 18, y
llamaba "puerta" a y = 5.0, que en el modelo es el pasillo. Mapear con esas cifras deja cada
huella desplazada respecto al grafo, y el criterio de asistencia ("a 4 m o menos del centro del
aula") empieza a gastar parte de su margen en un error que no existe.

Uso:
    PYTHONPATH=. python calibration_tools/print_mapping_grid.py            # todos los pisos
    PYTHONPATH=. python calibration_tools/print_mapping_grid.py --floor 1  # solo el piso 1
    PYTHONPATH=. python calibration_tools/print_mapping_grid.py --csv      # para imprimir
"""
import argparse

from backend.config import config
from backend.domain.building_models import BUILDING_MODELS, create_building_graph
from backend.domain.mapping_grid import DEFAULT_MODEL, build_grid
from calibration_tools.console import enable_unicode_output


def main() -> None:
    parser = argparse.ArgumentParser(description="Cuadrícula de mapeo derivada del modelo del edificio")
    parser.add_argument("--floor", type=int, help="Piso concreto (1-4). Por defecto, todos.")
    parser.add_argument("--csv", action="store_true", help="Salida en CSV para imprimir")
    parser.add_argument("--modelo", choices=sorted(BUILDING_MODELS), default=DEFAULT_MODEL,
                        help="Modelo del edificio (por defecto, el pabellón real de la EPCC)")
    args = parser.parse_args()

    _, floors = create_building_graph(args.modelo)
    pisos = [args.floor] if args.floor else sorted(floors)

    if args.csv:
        print("piso,rp_id,x,y,descripcion")
        for piso in pisos:
            for rp_id, pos, desc in build_grid(piso, args.modelo):
                print(f"{piso},{rp_id},{pos.x},{pos.y},{desc}")
        return

    radio = config.attendance.classroom_radius_meters
    print("=" * 74)
    print(f" CUADRÍCULA DE MAPEO — modelo de edificio '{args.modelo}'")
    print("=" * 74)
    print(" Estas son las coordenadas que usan la navegación y el criterio de asistencia.")
    print(" Si el edificio real no encaja con ellas, ajusta PRIMERO el modelo del grafo:")
    print(" mapear contra coordenadas que el sistema no comparte invalida las huellas.")
    print()

    total = 0
    for piso in pisos:
        puntos = build_grid(piso, args.modelo)
        total += len(puntos)
        print(f"--- Piso {piso} ({len(puntos)} puntos) ---")
        print(f"{'ID del punto':<22} {'X (m)':>7} {'Y (m)':>7}   Descripción")
        for rp_id, pos, desc in puntos:
            print(f"{rp_id:<22} {pos.x:>7.2f} {pos.y:>7.2f}   {desc}")
        print()

    print("=" * 74)
    print(f" Total: {total} puntos de referencia")
    print(f" 15 muestras por punto. Radio de aula configurado: {radio} m desde el centro.")
    if args.modelo == "epcc":
        print(" Arranca el servidor con IPS_BUILDING_MODEL=epcc para que use estas coordenadas.")
    print(" Protocolo completo: docs/GUIA_DE_CAMPO.md (la app ofrece esta misma lista al calibrar)")
    print("=" * 74)


if __name__ == "__main__":
    enable_unicode_output()
    main()

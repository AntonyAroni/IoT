"""
Cuadrícula de Mapeo: los puntos de referencia a calibrar, derivados del modelo del edificio.

La usan el servidor, que la ofrece a la app para que el calibrador elija el punto de una lista en
vez de teclear ID y coordenadas, y `calibration_tools/print_mapping_grid.py`, que la imprime.
Teclearlos a mano produjo en campo puntos con el piso equivocado, la Y de la puerta en un punto
de pasadizo y IDs inexistentes.
"""
from typing import List, Tuple

from .building import Point2D
from .building_models import create_building_graph
from .graph import NodeType

# Separación entre puntos de referencia consecutivos en el pasillo, en metros.
HALLWAY_SPACING_M = 2.0

# La cuadrícula sirve para la campaña de campo, así que por defecto sale del edificio real.
DEFAULT_MODEL = "epcc"


def build_grid(floor_number: int, model: str = DEFAULT_MODEL) -> List[Tuple[str, Point2D, str]]:
    """Devuelve (id_del_punto, coordenada, descripción) para un piso."""
    graph, floors = create_building_graph(model)
    floor = floors[floor_number]
    puntos: List[Tuple[str, Point2D, str]] = []

    for room in floor.rooms:
        puntos.append((f"RP_{room.id}_Center", room.center, f"Centro del {room.name}"))
        if room.doors:
            for i, door in enumerate(room.doors, start=1):
                puntos.append((f"RP_{room.id}_Door_{i}", door, f"Puerta {i} del {room.name}"))
        else:
            puntos.append((f"RP_{room.id}_Door", room.entrance, f"Puerta del {room.name}"))

    # Puntos de pasillo entre el extremo oeste y el este, sobre el eje del corredor (la altura
    # del nodo de acceso a las aulas; el modelo real tiene además nodos de hall fuera de ese eje)
    corridor_y = graph.get_node(floor.rooms[0].access_node_id).position.y if floor.rooms else None
    hallway_nodes = [
        n for n in graph.nodes.values()
        if n.floor_number == floor_number and n.node_type == NodeType.HALLWAY
        and n.position.y == corridor_y
    ]
    if hallway_nodes:
        xs = [n.position.x for n in hallway_nodes]
        y = corridor_y
        x = min(xs)
        indice = 1
        while x <= max(xs) + 1e-6:
            puntos.append((
                f"RP_P{floor_number}_Hall_{indice}",
                Point2D(round(x, 2), y),
                f"Pasillo, x = {round(x, 2)} m"
            ))
            x += HALLWAY_SPACING_M
            indice += 1

    for stair in floor.staircases:
        if len(floor.staircases) == 1:
            puntos.append((f"RP_P{floor_number}_Stairs", stair.position, "Descanso de escalera"))
        else:
            nombre = graph.get_node(stair.id).label
            puntos.append((f"RP_{stair.id}", stair.position, f"Descanso de la {nombre.lower()}"))

    return puntos

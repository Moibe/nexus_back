"""Los conectores de cada organización y cómo les va, para la sección «Conectores» de Nexus Monitor (NEX-661, 2026-12-16).

Pide solo la llave de servicio, como `/monitor-busqueda`. Nunca trae la credencial, ni los parámetros de una llamada, ni la URL base completa. Ver
`servicios/conectores_uso.py`.
"""

from fastapi import APIRouter

from servicios import conectores_uso

router = APIRouter()


@router.get(
    "/",
    summary="Los conectores de cada organización, con sus llamadas y sus fallas en los últimos 7 y 30 días",
    description=(
        "`organizaciones`: las que tienen conectores o los usaron en los últimos 30 días; de cada conector, su nombre, a qué servidor le habla, cómo se "
        "autentica (solo el tipo), cuántas operaciones expone, `en7` y `en30` (`llamadas` y `fallidas`) y, de los 30 días, `porOrigen` (pruebas, procesos y "
        "Búsqueda), `fallas` por motivo y código, `msPromedio` y `ultimaEn`; `borrado` si ya no existe. `totales` y `cuentaDesde`: desde cuándo se cuentan "
        "las llamadas en este ambiente."
    ),
)
def panorama():
    return conectores_uso.panorama_monitor()

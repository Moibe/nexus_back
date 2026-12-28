"""Qué conectores tiene cada organización y cómo les va (NEX-661, 2026-12-16; migración `0037`, `nexus.connectorCalls`). Todo el SQL de esa tabla vive aquí:
`servicios/conectores.py` anota cada llamada y la sección «Conectores» de Nexus Monitor lee el resumen (`GET /monitor-conectores/`).

## Qué se cuenta

Una LLAMADA es un intento de hablar con la API de un conector, venga de «Probar», de un proceso o de la Búsqueda, y salga como salga. No lo es lo que se
quedó antes: falta un parámetro obligatorio, la operación no está expuesta o se llegó al tope por minuto. Con OAuth2, conseguir el token es parte de la
llamada: no suma otra, y si no se consigue, la llamada falló; si la API rechaza un token guardado y se repite con uno nuevo, sigue siendo una.

FALLÓ si la API no contestó 2xx. Un 404 también, aunque en algunas APIs quiera decir «ese RFC no existe»: por eso las fallas van separadas por su código.

## Qué no se guarda ni se enseña

Ni los parámetros (pueden ser el RFC o la CURP de una persona), ni la dirección completa, ni lo que contestó la API, ni la credencial. De la URL base solo
sale el servidor: hay APIs que llevan la credencial en la ruta.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable
from urllib.parse import urlsplit

from db import tablas
from servicios.tipos_documentales_comun import momento

logger = logging.getLogger(__name__)

ORIGENES = ("prueba", "proceso", "busqueda")
#: La migración que creó la bitácora: antes de ella no se contaba nada.
MIGRACION = 37


def _como_termino(resultado: dict | None) -> tuple[str, int | None, int | None]:
    """`(outcome, código, ms)` de lo que devolvió `conectores.ejecutar`; None es que la credencial guardada no se pudo descifrar. Una credencial con la
    fecha de vencimiento ya pasada (NEX-679: no se llama a la API) también es `sin_credencial`."""
    if resultado is None:
        return "sin_credencial", None, None
    if resultado["estatus"] is not None:
        return "ok" if resultado["ok"] else "error", resultado["estatus"], resultado["ms"]
    if (resultado.get("token") or {}).get("estado") == "fallo":
        return "sin_token", None, None
    return "sin_credencial" if resultado.get("credencialVencida") else "sin_respuesta", None, None


def anotar(fila: dict, operacion: str, origen: str, resultado: dict | None) -> None:
    """El renglón de una llamada. Nunca levanta: que no se pudiera anotar no echa a perder lo que contestó la API."""
    try:
        with tablas.transaccion() as cur:
            cur.execute(
                "INSERT INTO nexus.connectorCalls (tenant, connectorPublicId, connectorName, operation, origin, outcome, httpStatus, durationMs) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                fila["tenant"], fila["publicId"], fila["name"], operacion, origen, *_como_termino(resultado),
            )
    except Exception:  # noqa: BLE001
        logger.warning("Conectores: no se pudo anotar una llamada en la bitácora de uso.", exc_info=True)


# ── Nexus Monitor ───────────────────────────────────────────────────────────


def _servidor(url: str) -> str:
    partes = urlsplit(url)
    return (partes.hostname or "") + (f":{partes.port}" if partes.port else "")


def _vacio(identificador: str, nombre: str) -> dict:
    return {
        "id": identificador, "nombre": nombre, "borrado": False, "servidor": None, "autenticacion": None, "operaciones": None, "creadoEn": None,
        "en7": {"llamadas": 0, "fallidas": 0}, "en30": {"llamadas": 0, "fallidas": 0}, "porOrigen": {o: 0 for o in ORIGENES}, "fallas": [],
        "msPromedio": None, "ultimaEn": None,
    }


def panorama_monitor() -> dict:
    """Cada organización con conectores (o que los usó en los últimos 30 días), y de cada uno sus llamadas y fallas en 7 y 30 días. `porOrigen`, `fallas`,
    `msPromedio` y `ultimaEn` son de los 30. Uno ya borrado sale mientras tenga llamadas en ese plazo, con `borrado`."""
    with tablas.lectura() as cur:
        cur.execute("SELECT aplicadaEn FROM nexus.schemaMigrations WHERE version = ?", MIGRACION)
        desde = cur.fetchone()
        cur.execute(
            "SELECT c.tenant, t.name AS organizacion, c.publicId, c.name, c.baseUrl, c.authType, c.createdAt, "
            "(SELECT COUNT(*) FROM OPENJSON(c.operationsJson)) AS operaciones "
            "FROM nexus.connectors c JOIN nexus.tenants t ON t.guid = c.tenant"
        )
        conectores = tablas.filas(cur)
        cur.execute(
            "SELECT l.tenant, t.name AS organizacion, l.connectorPublicId, l.connectorName, l.origin, l.outcome, l.httpStatus, COUNT(*) AS en30, "
            "SUM(CASE WHEN l.createdAt >= DATEADD(day, -7, SYSUTCDATETIME()) THEN 1 ELSE 0 END) AS en7, "
            "SUM(CAST(l.durationMs AS bigint)) AS ms, MAX(l.createdAt) AS ultima "
            "FROM nexus.connectorCalls l JOIN nexus.tenants t ON t.guid = l.tenant WHERE l.createdAt >= DATEADD(day, -30, SYSUTCDATETIME()) "
            "GROUP BY l.tenant, t.name, l.connectorPublicId, l.connectorName, l.origin, l.outcome, l.httpStatus ORDER BY MAX(l.createdAt)"
        )
        llamadas = tablas.filas(cur)

    nombres: dict[str, str] = {}
    de_cada: dict[str, dict[str, dict]] = {}
    for f in conectores:
        nombres[f["tenant"]] = f["organizacion"]
        de_cada.setdefault(f["tenant"], {})[f["publicId"]] = {
            **_vacio(f["publicId"], f["name"]), "servidor": _servidor(f["baseUrl"]), "autenticacion": f["authType"], "operaciones": int(f["operaciones"]),
            "creadoEn": momento(f["createdAt"]),
        }
    tiempos: dict[str, list[int]] = {}
    fallas: dict[str, Counter] = {}
    for f in llamadas:  # de la más vieja a la más nueva: lo que se sobrescribe queda con lo último
        nombres[f["tenant"]] = f["organizacion"]
        suyos = de_cada.setdefault(f["tenant"], {})
        c = suyos.setdefault(f["connectorPublicId"], {**_vacio(f["connectorPublicId"], f["connectorName"]), "borrado": True})
        if c["borrado"]:
            c["nombre"] = f["connectorName"]
        c["ultimaEn"] = momento(f["ultima"])
        en7, en30 = int(f["en7"]), int(f["en30"])
        c["porOrigen"][f["origin"]] += en30
        for plazo, veces in (("en7", en7), ("en30", en30)):
            c[plazo]["llamadas"] += veces
            c[plazo]["fallidas"] += veces if f["outcome"] != "ok" else 0
        if f["outcome"] != "ok":
            fallas.setdefault(c["id"], Counter())[f["outcome"], f["httpStatus"]] += en30
        if f["ms"] is not None:  # solo las que contestó la API
            t = tiempos.setdefault(c["id"], [0, 0])
            t[0] += en30
            t[1] += int(f["ms"])

    organizaciones = []
    for guid, suyos in de_cada.items():
        for c in suyos.values():
            c["fallas"] = [{"motivo": m, "estatus": e, "veces": n} for (m, e), n in fallas.get(c["id"], Counter()).most_common()]
            veces, ms = tiempos.get(c["id"], (0, 0))
            c["msPromedio"] = round(ms / veces) if veces else None
        organizaciones.append({
            "guid": guid, "nombre": nombres[guid],
            "conectores": sorted(suyos.values(), key=lambda c: (-c["en30"]["llamadas"], c["nombre"].casefold())),
            **{plazo: _suma(suyos.values(), plazo) for plazo in ("en7", "en30")},
        })
    organizaciones.sort(key=lambda o: (-o["en30"]["llamadas"], (o["nombre"] or "").casefold()))
    return {
        "cuentaDesde": momento(desde[0]) if desde else None,
        "organizaciones": organizaciones,
        "totales": {
            "organizaciones": len(organizaciones),
            "conectores": len(conectores),
            **{plazo: _suma(organizaciones, plazo) for plazo in ("en7", "en30")},
        },
    }


def _suma(de: Iterable[dict], plazo: str) -> dict:
    de = list(de)
    return {k: sum(x[plazo][k] for x in de) for k in ("llamadas", "fallidas")}

"""Documento SIN TIPO: «Detectar campos» y «Aceptar como genérico» (HU 4 de HITL, NEX-621, entrega 3; migración 0032).

Cuando el clasificador no reconoce un documento como ninguno de los tipos activos de la organización, no hay extractor con qué leerlo. La historia
pide ver «los campos que el sistema detectó» y poder aceptarlos «como genérico». Decisión del 2026-12-14 (Moibe: «si, adelante»): los detecta Gemini,
SOLO cuando alguien pica «Detectar campos» (cuesta; nada corre solo), como pares «campo: valor» con su página. Aceptarlos deja el documento
«Revisado · Genérico»: sus valores se quedan tal como se detectaron, no se editan y no entran a los procesos (no tiene tipo con qué encontrarlo).

Lo genérico vale mientras el documento no tenga tipo: si después se reclasifica o se le elige uno, manda el tipo.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from config import GEMINI_MODELO, SQLSERVER_HOST
from servicios import gemini, legibilidad
from servicios.ubicar_campos import ErrorUbicar, _preguntar

logger = logging.getLogger(__name__)

#: Cuántos pares se guardan de una detección, y de qué largo.
MAX_CAMPOS = 40
MAX_NOMBRE = 80
MAX_VALOR = 300
MAX_TOKENS = 8192

MENSAJE_NO_DISPONIBLE = "Detectar campos no está disponible en este servidor."
MENSAJE_FALLO = "No se pudieron detectar campos en este documento."

_ESQUEMA = {
    "type": "OBJECT",
    "properties": {
        "campos": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"nombre": {"type": "STRING"}, "valor": {"type": "STRING"}, "pagina": {"type": "INTEGER"}},
                "required": ["nombre", "valor"],
            },
        }
    },
    "required": ["campos"],
}

PROMPT = (
    "Eres un capturista. Este documento no corresponde a ningún formato conocido. Lista los datos que trae como pares «campo: valor», en el orden "
    "en que aparecen: nombres de personas o empresas, fechas, folios, números de cuenta o de documento, montos, domicilios, RFC, CURP y cualquier otro "
    "dato que alguien capturaría. El nombre del campo, corto y en español, como lo diría una persona (por ejemplo «Nombre», «Fecha de emisión», "
    "«Folio»). El valor, tal como está escrito en el documento, sin inventar ni completar nada. «pagina» es la página donde está (la primera es 1). "
    f"No repitas el mismo dato. A lo más {MAX_CAMPOS} pares. Si no hay datos legibles, devuelve la lista vacía."
)


def _texto(valor: object, tope: int) -> str:
    return " ".join(str(valor or "").split())[:tope]


def limpiar(campos: object) -> list[dict[str, Any]]:
    """Los pares que se guardan: con nombre y valor, recortados, sin repetidos (mismo nombre y valor), a lo más `MAX_CAMPOS`."""
    salida: list[dict[str, Any]] = []
    vistos: set[tuple[str, str]] = set()
    for c in campos if isinstance(campos, list) else []:
        if not isinstance(c, dict):
            continue
        nombre, valor = _texto(c.get("nombre"), MAX_NOMBRE), _texto(c.get("valor"), MAX_VALOR)
        if not nombre or not valor or (nombre.lower(), valor) in vistos:
            continue
        vistos.add((nombre.lower(), valor))
        pagina = c.get("pagina")
        salida.append({"nombre": nombre, "valor": valor, "pagina": pagina if isinstance(pagina, int) and 1 <= pagina <= 9999 else None})
        if len(salida) >= MAX_CAMPOS:
            break
    return salida


async def detectar(contenido: bytes, mime: str) -> dict[str, Any]:
    """Le pregunta a Gemini qué pares «campo: valor» trae el documento. Devuelve `{campos, modelo}` o levanta `ErrorUbicar` con un mensaje que se
    puede mostrar. No guarda nada."""
    if mime not in gemini.MIME_PARA_GEMINI:
        raise ErrorUbicar("Ese formato no se puede leer para detectar campos.", 400)
    try:
        texto, _fin = await _preguntar(contenido, mime, PROMPT, _ESQUEMA, "Detectar campos", MENSAJE_FALLO, MENSAJE_NO_DISPONIBLE, MAX_TOKENS)
    except ErrorUbicar as exc:
        if exc.rechazado:
            # El archivo no se pudo abrir: no es una falla del servidor, y con un 502 la persona solo veía un mensaje genérico (NEX-664).
            raise ErrorUbicar(f"{legibilidad.por_que_no_abre(contenido, mime)}.", 422) from exc
        raise
    try:
        crudo = json.loads(texto)
    except ValueError as exc:
        logger.warning("Detectar campos: Gemini no devolvió JSON: %s", texto[:200])
        raise ErrorUbicar(MENSAJE_FALLO, 502) from exc
    return {"campos": limpiar((crudo or {}).get("campos") if isinstance(crudo, dict) else None), "modelo": GEMINI_MODELO}


# ── La base ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────────────


class SinDeteccion(LookupError):
    """«Aceptar como genérico» sin haber detectado campos antes."""


def _tablas():
    from db import tablas

    return tablas


def _documento(cur, tenant: str, documento_id: str) -> int:
    from servicios.datos_extraidos import DocumentoNoEncontrado

    cur.execute("SELECT documentId FROM nexus.documents WHERE publicId = ? AND tenant = ?", documento_id, tenant)
    fila = cur.fetchone()
    if fila is None:
        raise DocumentoNoEncontrado(documento_id)
    return fila[0]


def guardar(tenant: str, documento_id: str, campos: list[dict], modelo: str, por: str) -> dict[str, Any]:
    """Anota una detección (la última es la vigente). Devuelve lo que `genericos_de` diría del documento."""
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute(
            "INSERT INTO nexus.genericExtractions (documentId, fieldsJson, model, detectedBy) VALUES (?, ?, ?, ?)",
            documento, json.dumps(campos, ensure_ascii=False), modelo[:80], por,
        )
    return genericos_de(tenant, [documento_id]).get(documento_id) or {}


def aceptar(tenant: str, documento_id: str, por: str) -> dict[str, Any]:
    """«Aceptar como genérico»: la última detección queda aceptada (quién y cuándo). Levanta `SinDeteccion` si no hay ninguna. Aceptar otra vez
    no cambia nada."""
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute("SELECT TOP (1) genericId, acceptedAt FROM nexus.genericExtractions WITH (UPDLOCK) WHERE documentId = ? ORDER BY genericId DESC", documento)
        fila = cur.fetchone()
        if fila is None:
            raise SinDeteccion(documento_id)
        if fila[1] is None:
            cur.execute("UPDATE nexus.genericExtractions SET acceptedAt = sysutcdatetime(), acceptedBy = ? WHERE genericId = ?", por, fila[0])
    return genericos_de(tenant, [documento_id]).get(documento_id) or {}


def genericos_de(tenant: str, documento_ids: list[str]) -> dict[str, dict]:
    """La ÚLTIMA detección de cada documento: `{campos, modelo, detectadoEn, detectadoPor, aceptado, aceptadoEn, aceptadoPor, aceptadoPorNombre}`.
    Un documento sin detección no aparece. Sin base: `{}`."""
    ids = [d for d in documento_ids if isinstance(d, str) and d.startswith("documento-")]
    if not SQLSERVER_HOST or not ids:
        return {}
    tablas = _tablas()
    resultado: dict[str, dict] = {}
    with tablas.lectura() as cur:
        for i in range(0, len(ids), 500):
            lote = ids[i : i + 500]
            cur.execute(
                "SELECT d.publicId, g.fieldsJson, g.model, g.detectedAt, g.detectedBy, g.acceptedAt, g.acceptedBy, "
                "COALESCE(NULLIF(CONCAT_WS(N' ', NULLIF(u.firstName, N''), NULLIF(u.lastName, N''), NULLIF(u.secondLastName, N'')), N''), u.email) AS nombre "
                "FROM nexus.documents d "
                "CROSS APPLY (SELECT TOP (1) * FROM nexus.genericExtractions x WHERE x.documentId = d.documentId ORDER BY x.genericId DESC) g "
                "LEFT JOIN nexus.users u ON u.guid = g.acceptedBy "
                f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(lote))})",
                tenant, *lote,
            )
            for f in tablas.filas(cur):
                try:
                    campos = json.loads(f["fieldsJson"] or "[]")
                except ValueError:
                    campos = []
                resultado[f["publicId"]] = {
                    "campos": campos if isinstance(campos, list) else [],
                    "modelo": f["model"],
                    "detectadoEn": f["detectedAt"].isoformat() + "Z" if f["detectedAt"] else None,
                    "detectadoPor": f["detectedBy"],
                    "aceptado": f["acceptedAt"] is not None,
                    "aceptadoEn": f["acceptedAt"].isoformat() + "Z" if f["acceptedAt"] else None,
                    "aceptadoPor": f["acceptedBy"],
                    "aceptadoPorNombre": f["nombre"] if f["acceptedAt"] else None,
                }
    return resultado

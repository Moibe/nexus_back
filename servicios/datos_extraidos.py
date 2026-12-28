"""Lo que se sabe de cada documento: su CLASIFICACIÓN y sus DATOS EXTRAÍDOS (entity_fact), guardados en SQL (migración `0007`).

«Una cosa es el file y otra los datos que se extrajeron» (Moibe, 2026-10-29). El documento (`servicios/documentos.py`) son los bytes y de
dónde vinieron; aquí vive lo que Document AI dijo de él:

- **clasificación**: cada vez que el clasificador opina, una fila (categoría, el tipo documental que le corresponde, confianza);
- **corrida de extracción** (`extraction_run` del diccionario): cada extracción, con el tipo documental, la revisión de su configuración,
  el procesador y su versión, cómo terminó y sus dos confianzas resumen. También las que fallan: son historia;
- **datos** (`entity_fact`): un renglón por campo, por corrida, con valor crudo y normalizado, confianza 0-100 + la original + su método,
  y página. Lo obligatorio que no apareció (`_metadata.campos_ausentes`) también tiene renglón, con `nullReason = not_present`;
- **correcciones** (`field_correction`): una persona corrige un valor y queda como fila nueva; el dato original nunca se toca.

Todo es de solo agregar. Lo vigente de un documento lo da la vista `nexus.vEntityFactCurrent` (su última corrida que terminó, con la última
corrección de cada campo): es lo que leerá el motor de reglas. La única excepción es `normalizar_fechas_guardadas` (2026-11-30): el valor
NORMALIZADO de un campo es derivado de lo leído con las reglas y se puede volver a derivar cuando la regla cambia; lo leído (`valueRaw`) nunca se
toca, y cada cambio queda en la auditoría.

Quien escribe es el SERVIDOR, no el navegador: `/ia/clasificar` y `/ia/extraer` guardan lo que Google les contestó cuando la petición dice
de qué documento se trata. Así nadie puede guardar datos que Document AI no produjo.

Solo SQL (decisión del 2026-10-28): sin base, escribir levanta `SinBase` y leer devuelve «nada todavía».
"""

import functools
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from config import SQLSERVER_HOST
from servicios import indice_semantico, metadatos_archivo, transformaciones, validaciones
from servicios.bloques import es_campo
from servicios.tipos_documentales_comun import momento

logger = logging.getLogger(__name__)

#: Las llaves de la respuesta de una extracción que NO son campos.
_NO_SON_CAMPOS = frozenset({"confianza_promedio", "confianza_minima", "ocr", "_metadata"})
_RE_DOCUMENTO = re.compile(r"^documento-[0-9a-f]{32}$")
_RE_INDICE = re.compile(r"\[(\d+)\]")
#: Lo más que se anota que tardó una extracción (un día): `DATEADD` recibe un entero.
_MAX_TARDANZA_MS = 86_400_000
_MAX_DETALLE = 1000
#: El ancho de `documentReadFailures.reason` (0039).
_MAX_MOTIVO_LECTURA = 500
_MAX_MOTIVO = 500
_MAX_VALOR = 4000

#: El motor que produjo los datos, en `extractionRuns.engine`.
MOTOR_DOCUMENT_AI = "document_ai_extractor"


class SinBase(RuntimeError):
    """Los datos extraídos solo viven en SQL Server, y esta instancia no tiene base."""


class DocumentoNoEncontrado(LookupError):
    """No hay tal documento EN ESA organización."""


class TipoNoEncontrado(LookupError):
    """No hay tal tipo documental en esa organización, o su procesador no es el que se usó."""


class CampoNoEncontrado(LookupError):
    """El documento no tiene ese campo en su extracción vigente."""


class CorreccionInvalida(ValueError):
    """El valor corregido no se puede guardar."""


def _tablas():
    if not SQLSERVER_HOST:
        raise SinBase("Los datos extraídos necesitan la base de datos, y esta instancia no tiene.")
    from db import tablas

    return tablas


def _ahora() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _texto(valor: Any) -> str | None:
    """Un valor de Document AI como texto para la base: las cadenas tal cual, lo demás en JSON (números, booleanos)."""
    if valor is None:
        return None
    texto = valor if isinstance(valor, str) else json.dumps(valor, ensure_ascii=False)
    return texto[:_MAX_VALOR]


def _confianza(valor: Any) -> float | None:
    return round(float(valor), 2) if isinstance(valor, (int, float)) and 0 <= valor <= 100 else None


# ── De la respuesta de Document AI a renglones ──────────────────────────────────────────────────────────────────────────


def aplanar(resultado: dict[str, Any], bloques: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Los renglones de `entityFacts` de una extracción: uno por campo hoja, y uno por cada campo obligatorio ausente.

    La ruta conserva la jerarquía de la respuesta: `rfc`, `domicilio.calle`, `accionistas[2].nombre`, `telefonos[1]` (las filas cuentan desde
    1, como en `campos_ausentes`). `recordIndex` es el índice de la fila más cercana al campo; NULL si nada de su camino se repite.

    Con `bloques`, además anota ahí `ruta → bloque_indice` (la línea de la capa OCR de donde salió cada valor, 0022).
    """
    renglones: list[dict[str, Any]] = []

    def recorrer(nodo: Any, ruta: str, nombre: str, indice: int | None) -> None:
        if es_campo(nodo):
            normalizado = nodo.get("value_normalized")
            if normalizado is None:
                normalizado = nodo.get("value_raw")
            if normalizado is None:
                return
            renglones.append(
                {
                    "fieldPath": ruta,
                    "fieldName": nombre,
                    "recordIndex": indice,
                    "valueRaw": _texto(nodo.get("value_raw")),
                    "valueNormalized": _texto(normalizado),
                    "confidence": _confianza(nodo.get("confianza")),
                    "confidenceRaw": float(nodo["confianza_cruda"]) if isinstance(nodo.get("confianza_cruda"), (int, float)) else None,
                    "confidenceMethod": nodo.get("metodo_confianza") if nodo.get("metodo_confianza") in ("extractor_confidence", "logprob", "composite") else None,
                    "pageNumber": nodo["page_number"] if isinstance(nodo.get("page_number"), int) and nodo["page_number"] >= 1 else None,
                    "nullReason": None,
                }
            )
            if bloques is not None:
                bloques[ruta] = nodo.get("bloque_indice")
        elif isinstance(nodo, list):
            for i, elemento in enumerate(nodo, start=1):
                recorrer(elemento, f"{ruta}[{i}]", nombre, i)
        elif isinstance(nodo, dict):
            for llave, hijo in nodo.items():
                recorrer(hijo, f"{ruta}.{llave}" if ruta else llave, llave, indice)

    recorrer({k: v for k, v in resultado.items() if k not in _NO_SON_CAMPOS}, "", "", None)

    presentes = {r["fieldPath"] for r in renglones}
    for ruta in (resultado.get("_metadata") or {}).get("campos_ausentes") or []:
        if not isinstance(ruta, str) or not ruta or ruta in presentes:
            continue
        indices = _RE_INDICE.findall(ruta)
        renglones.append(
            {
                "fieldPath": ruta[:400],
                "fieldName": _RE_INDICE.sub("", ruta.rsplit(".", 1)[-1])[:200],
                "recordIndex": int(indices[-1]) if indices else None,
                "valueRaw": None,
                "valueNormalized": None,
                "confidence": None,
                "confidenceRaw": None,
                "confidenceMethod": None,
                "pageNumber": None,
                "nullReason": "not_present",
            }
        )
        presentes.add(ruta)
    return renglones


# ── Escribir ────────────────────────────────────────────────────────────────────────────────────────────────────────────


def _documento(cur, tenant: str, documento_id: object) -> int:
    if not isinstance(documento_id, str) or not _RE_DOCUMENTO.match(documento_id):
        raise DocumentoNoEncontrado(documento_id)
    cur.execute("SELECT documentId FROM nexus.documents WHERE publicId = ? AND tenant = ?", documento_id, tenant)
    fila = cur.fetchone()
    if fila is None:
        raise DocumentoNoEncontrado(documento_id)
    return fila[0]


def comprobar(tenant: str, documento_id: object, tipo_id: object, procesador_id: str) -> None:
    """Lo que `registrar_extraccion` va a exigir, comprobado ANTES de pagarle a Google: que el documento sea de la organización y que el tipo
    documental también, con ese procesador. Levanta lo mismo que ella."""
    tablas = _tablas()
    with tablas.lectura() as cur:
        _documento(cur, tenant, documento_id)
        cur.execute("SELECT processorId FROM nexus.documentTypes WHERE publicId = ? AND tenant = ?", tipo_id, tenant)
        fila = cur.fetchone()
    if fila is None or (fila[0] or "") != procesador_id:
        raise TipoNoEncontrado(tipo_id)


def registrar_clasificacion(tenant: str, documento_id: object, respuesta: dict[str, Any], procesador_id: str, por: str) -> dict[str, Any]:
    """Anota lo que dijo el clasificador. La categoría se traduce al tipo documental de la organización con la misma regla con que se
    armó el clasificador (`esquema.normalizar_nombre` del id); `otro`, o una categoría que ya no corresponde a ningún tipo, quedan sin tipo.

    Devuelve lo que quedó anotado: `{"tipoId", "tipoNombre", "confianza"}` (el tipo es `None` si no se reconoció ninguno). Con eso quien
    clasifica sabe qué tipo le quedó al documento (y se lo puede decir a quien subió el archivo) sin volver a leer la base."""
    from servicios.esquema import normalizar_nombre

    tablas = _tablas()
    categoria = respuesta.get("categoria") if isinstance(respuesta.get("categoria"), str) else None
    confianza = _confianza(respuesta.get("confianza"))
    # Por qué quedó sin tipo aunque el clasificador reconoció uno (0041, `servicios/comprobar_documento.py`): el texto lo escribimos nosotros.
    motivo = respuesta.get("motivo").strip()[:_MAX_MOTIVO_CLASIFICACION] if isinstance(respuesta.get("motivo"), str) and respuesta.get("motivo").strip() else None
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        tipo = None
        alternativas: list[dict[str, Any]] = []
        if categoria:
            cur.execute("SELECT documentTypeId, publicId, name FROM nexus.documentTypes WHERE tenant = ?", tenant)
            todos = cur.fetchall()
            tipo = next((f for f in todos if normalizar_nombre(f[1]) == categoria), None)
            # HU 4 de HITL (0031): los tipos cercanos, de la organización y distintos del ganador; `otro` y los que ya no existen no cuentan.
            for alt in respuesta.get("alternativas") or []:
                if len(alternativas) >= MAX_ALTERNATIVAS or not isinstance(alt, dict):
                    break
                cercano = next((f for f in todos if normalizar_nombre(f[1]) == alt.get("categoria")), None)
                if cercano and (tipo is None or cercano[0] != tipo[0]) and all(a["tipoId"] != cercano[1] for a in alternativas):
                    alternativas.append({"tipoId": cercano[1], "nombre": cercano[2], "confianza": _confianza(alt.get("confianza"))})
        cur.execute(
            "INSERT INTO nexus.documentClassifications (documentId, category, documentTypeId, confidence, processorId, classifiedBy, alternativesJson, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            documento, categoria[:120] if categoria else None, tipo[0] if tipo else None, confianza, procesador_id[:120], por,
            json.dumps(alternativas, ensure_ascii=False) if alternativas else None, motivo,
        )
    return {
        "tipoId": tipo[1] if tipo else None, "tipoNombre": tipo[2] if tipo else None, "confianza": confianza, "alternativas": alternativas, "motivo": motivo,
    }


def registrar_lectura_fallida(tenant: str, documento_id: object, motivo: str, por: str) -> None:
    """Anota que se intentó clasificar el documento y NO se pudo (NEX-664, 0039). `motivo` es el texto que ve la persona, nunca lo que contestó el
    proveedor. Con esto el documento dice «No se pudo leer» mientras no tenga ninguna clasificación ni extracción."""
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute(
            "INSERT INTO nexus.documentReadFailures (documentId, reason, failedBy) VALUES (?, ?, ?)", documento, motivo.strip()[:_MAX_MOTIVO_LECTURA], por
        )


#: Cuántos tipos cercanos se guardan de cada clasificación (HU 4 de HITL: «los tipos alternativos cercanos»).
MAX_ALTERNATIVAS = 2
#: El largo del motivo de una clasificación sin tipo (la columna `reason` de la 0041).
_MAX_MOTIVO_CLASIFICACION = 300
#: Debajo de esta confianza, una clasificación del modelo es DUDOSA (HU 4 de HITL): el mismo umbral por omisión de los campos.
UMBRAL_CLASIFICACION = 75.0


def clasificar_a_mano(tenant: str, documento_id: object, tipo_id: str, por: str, motivo: str | None = None) -> dict[str, Any]:
    """Una persona dice de qué tipo es el documento (HU 4 de HITL, 0031): confirma el que propuso el modelo o elige otro. Queda como una
    clasificación más, `source = 'persona'`, sin confianza: es la última palabra y la clasificación deja de ser dudosa. El tipo tiene que ser de la
    organización. Devuelve `{"tipoId", "tipoNombre"}`; levanta `TipoNoEncontrado` si no existe.

    `motivo` (NEX-676): lo que la comprobación del documento encontró en contra del tipo elegido (`comprobar_documento.motivo_a_mano`). No cambia lo que
    decidió la persona: lo lee quien revisa (`verificacion.tipoAMano`)."""
    from servicios.esquema import normalizar_nombre

    motivo = motivo.strip()[:_MAX_MOTIVO_CLASIFICACION] or None if isinstance(motivo, str) else None
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute("SELECT documentTypeId, publicId, name FROM nexus.documentTypes WHERE publicId = ? AND tenant = ?", tipo_id, tenant)
        tipo = cur.fetchone()
        if tipo is None:
            raise TipoNoEncontrado(tipo_id)
        cur.execute(
            "INSERT INTO nexus.documentClassifications (documentId, category, documentTypeId, confidence, processorId, classifiedBy, source, reason) "
            "VALUES (?, ?, ?, NULL, '', ?, 'persona', ?)",
            documento, normalizar_nombre(tipo[1])[:120], tipo[0], por, motivo,
        )
    return {"tipoId": tipo[1], "tipoNombre": tipo[2]}


def clasificaciones_de(tenant: str, documento_ids: list[str]) -> dict[str, dict]:
    """La ÚLTIMA clasificación de varios documentos (HU 4 de HITL, 0031): `{tipoId, tipoNombre, confianza, porPersona, alternativas, dudosa, motivo}`.
    `alternativas` con el nombre VIGENTE de cada tipo (los borrados se omiten). `dudosa`: es del modelo, reconoció un tipo y su confianza es menor a
    `UMBRAL_CLASIFICACION`. `motivo` (0041): por qué quedó sin tipo aunque el clasificador reconoció uno, o `None` (el de un tipo elegido a mano es otra
    cosa: va en `verificacion.tipoAMano`, NEX-676). Un documento sin clasificar no aparece. Sin base: `{}`."""
    ids = [d for d in documento_ids if isinstance(d, str) and _RE_DOCUMENTO.match(d)]
    if not SQLSERVER_HOST or not ids:
        return {}
    tablas = _tablas()
    resultado: dict[str, dict] = {}
    with tablas.lectura() as cur:
        cur.execute("SELECT publicId, name FROM nexus.documentTypes WHERE tenant = ?", tenant)
        nombres = {f[0]: f[1] for f in cur.fetchall()}
        for i in range(0, len(ids), 500):
            lote = ids[i : i + 500]
            cur.execute(
                "SELECT d.publicId, x.tipoId, x.confianza, x.origen, x.alternativas, x.por, x.motivo FROM nexus.documents d "
                "CROSS APPLY (SELECT TOP (1) t.publicId AS tipoId, c.confidence AS confianza, c.source AS origen, c.alternativesJson AS alternativas, "
                "c.classifiedBy AS por, c.reason AS motivo FROM nexus.documentClassifications c LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId "
                "WHERE c.documentId = d.documentId ORDER BY c.classificationId DESC) x "
                f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(lote))})",
                tenant, *lote,
            )
            for f in tablas.filas(cur):
                try:
                    crudas = json.loads(f["alternativas"]) if f["alternativas"] else []
                except ValueError:
                    crudas = []
                alternativas = [
                    {"id": a["tipoId"], "nombre": nombres[a["tipoId"]], "confianza": _numero(a.get("confianza"))}
                    for a in crudas
                    if isinstance(a, dict) and a.get("tipoId") in nombres
                ]
                confianza = _numero(f["confianza"])
                por_persona = f["origen"] == "persona"
                resultado[f["publicId"]] = {
                    "tipoId": f["tipoId"],
                    "tipoNombre": nombres.get(f["tipoId"]) if f["tipoId"] else None,
                    "confianza": confianza,
                    "porPersona": por_persona,
                    "alternativas": alternativas,
                    "dudosa": (not por_persona) and bool(f["tipoId"]) and confianza is not None and confianza < UMBRAL_CLASIFICACION,
                    "motivo": None if por_persona else f["motivo"] or None,
                }
    return resultado


def registrar_extraccion(
    tenant: str,
    documento_id: object,
    tipo_id: object,
    procesador_id: str,
    version: str,
    iniciada: datetime,
    por: str,
    resultado: dict[str, Any] | None = None,
    error: str | None = None,
    formato: dict[str, Any] | None = None,
) -> str:
    """Guarda UNA corrida con sus datos, todo o nada, y devuelve su id (`extraccion-…`). Con `error` y sin `resultado` es una corrida fallida.

    El tipo documental tiene que ser de la organización y su procesador el que se usó: así una corrida nunca queda atribuida a un tipo que
    no la produjo. `formato` (NEX-677): lo que dijo `verificar_formato.revisar` del archivo; se sella con la corrida."""
    tablas = _tablas()
    if not isinstance(tipo_id, str) or not tipo_id:
        raise TipoNoEncontrado(tipo_id)
    metadata = (resultado or {}).get("_metadata") or {}
    bloques: dict[str, Any] = {}
    if error is not None:
        estado, renglones = "error", []
    elif metadata.get("quality_alert"):
        estado, renglones = "no_reconocido", aplanar(resultado or {}, bloques)
    else:
        estado, renglones = "ok", aplanar(resultado or {}, bloques)
    paginas = metadata.get("paginas_totales")
    if not isinstance(paginas, int):
        # Un documento procesado entero no trae `paginas_totales`: las cuenta su capa de OCR.
        ocr = (resultado or {}).get("ocr")
        paginas = len(ocr["paginas"]) if isinstance(ocr, dict) and isinstance(ocr.get("paginas"), list) else None
    publico = f"extraccion-{uuid.uuid4().hex}"
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute(
            "SELECT documentTypeId, publicId, name, revision, processorId, dataJson FROM nexus.documentTypes WHERE publicId = ? AND tenant = ?", tipo_id, tenant
        )
        tipo = tablas.una(cur)
        if tipo is None or (tipo["processorId"] or "") != procesador_id:
            raise TipoNoEncontrado(tipo_id)
        if renglones:
            # La «Regla de normalización» de cada campo (2026-11-26), sobre la MISMA respuesta que se le devuelve a quien extrajo (la bandeja, los
            # webhooks): value_raw conserva lo leído y value_normalized queda transformado; luego se vuelve a aplanar. Antes de comparar con las
            # correcciones de la corrida anterior, para que NEX-614 compare valores ya transformados.
            try:
                campos_def = (json.loads(tipo["dataJson"] or "{}") or {}).get("campos") or []
            except ValueError:
                campos_def = []
            if isinstance(campos_def, list) and transformaciones.aplicar_a_resultado(resultado, [c for c in campos_def if isinstance(c, dict)]):
                renglones = aplanar(resultado or {}, bloques)
                metadata = {**metadata, "reglasDeNormalizacion": True}
        trasladar: list[dict[str, Any]] = []
        if estado != "error":
            # NEX-614: las correcciones a mano de la corrida vigente se trasladan a la nueva. Se leen ANTES de insertarla.
            trasladar, sin_trasladar = _que_trasladar(_correcciones_vigentes(tablas, cur, documento), renglones, tipo["documentTypeId"])
            if trasladar or sin_trasladar:
                metadata = {
                    **metadata,
                    "correcciones": {
                        "trasladadas": [{"ruta": p["fieldPath"], "deExtraccion": p["corridaId"]} for p in trasladar],
                        "sinTrasladar": sin_trasladar,
                    },
                }
        if estado != "error":
            # NEX-675: esta extracción ya se hizo con las reglas de «datos que no pueden ser»: se le aplican (a las de antes, no).
            metadata = {**metadata, _SELLO_DE_VALIDACIONES: VERSION_DE_VALIDACIONES}
            # NEX-676: se leyó con un tipo que el clasificador no había dicho (lo eligió una persona): alguien tiene que confirmar que sí es.
            a_mano = _eligieron_el_tipo(cur, documento, tipo["documentTypeId"])
            if a_mano is not None:
                metadata = {**metadata, _SELLO_DE_TIPO_A_MANO: a_mano}
            # NEX-677: si tiene la forma de los ejemplos del tipo, con el umbral de HOY: cambiarlo después no mueve lo ya leído.
            if formato is not None:
                metadata = {**metadata, _SELLO_DE_FORMATO: {**formato, "clasificacion": _ultima_clasificacion(cur, documento)}}
        # NEX-678: la hora la pone la BASE, como en todo lo que se compara con ella (la ejecución, la corrección, la clasificación, el descarte). Con la de
        # este servidor, si el reloj de la base va atrás (41 s en dev, el 2026-12-28), un veredicto emitido segundos después quedaba ANTES de la extracción que
        # usó y salía «Desactualizado». Aquí solo se mide cuánto tardó.
        tardo_ms = min(max(0, round((_ahora() - iniciada).total_seconds() * 1000)), _MAX_TARDANZA_MS)
        cur.execute(
            "INSERT INTO nexus.extractionRuns (publicId, documentId, documentTypeId, documentTypePublicId, documentTypeName, documentTypeRevision, engine, "
            "processorId, processorVersion, status, errorDetail, confidenceAverage, confidenceMinimum, pageCount, metadataJson, startedAt, finishedAt, createdBy) "
            "OUTPUT INSERTED.runId VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, DATEADD(millisecond, ?, SYSUTCDATETIME()), SYSUTCDATETIME(), ?)",
            publico, documento, tipo["documentTypeId"], tipo["publicId"], tipo["name"], tipo["revision"], MOTOR_DOCUMENT_AI,
            procesador_id[:120], (version or None) and version[:120], estado, error[:_MAX_DETALLE] if error is not None else None,
            _confianza((resultado or {}).get("confianza_promedio")), _confianza((resultado or {}).get("confianza_minima")),
            paginas if isinstance(paginas, int) and paginas > 0 else None,
            json.dumps(metadata, ensure_ascii=False, default=str) if metadata else None, -tardo_ms, por,
        )
        corrida = cur.fetchone()[0]
        # 0022: lo que se LEYÓ (la capa OCR), y de qué línea salió cada dato.
        ids_de_bloque = indice_semantico.guardar_capa_ocr(cur, corrida, (resultado or {}).get("ocr")) if estado != "error" else {}
        for r in renglones:
            indice = bloques.get(r["fieldPath"])
            r["ocrBlockId"] = ids_de_bloque.get(indice) if isinstance(indice, int) else None
        if renglones:
            columnas = list(renglones[0].keys())
            cur.fast_executemany = True
            cur.executemany(
                f"INSERT INTO nexus.entityFacts (runId, {', '.join(columnas)}) VALUES (?, {', '.join('?' * len(columnas))})",
                [(corrida, *[r[c] for c in columnas]) for r in renglones],
            )
        if trasladar:
            cur.execute("SELECT fieldPath, factId FROM nexus.entityFacts WHERE runId = ?", corrida)
            hechos = {ruta: fact for ruta, fact in cur.fetchall()}
            # La misma persona, la misma fecha y el mismo motivo: la corrección es la de antes, ahora sobre el dato nuevo.
            cur.executemany(
                "INSERT INTO nexus.fieldCorrections (factId, valueNormalized, reason, correctedAt, correctedBy) VALUES (?, ?, ?, ?, ?)",
                [(hechos[p["fieldPath"]], p["corregido"], p["reason"], p["correctedAt"], p["correctedBy"]) for p in trasladar],
            )
    if estado != "error":
        # 0022: el índice de la búsqueda en el texto se arma aparte (un trabajador); la extracción ya quedó guardada pase lo que pase.
        indice_semantico.programar_seguro(documento, tenant, corrida)
    return publico


def _correcciones_vigentes(tablas, cur, documento: int) -> list[dict[str, Any]]:
    """Los campos de la corrida vigente del documento que tienen corrección a mano, cada uno con la última."""
    cur.execute(
        "SELECT r.publicId AS corridaId, r.documentTypeId, f.fieldPath, f.valueNormalized AS extraido, c.valueNormalized AS corregido, c.reason, "
        "c.correctedAt, c.correctedBy "
        "FROM nexus.extractionRuns r JOIN nexus.entityFacts f ON f.runId = r.runId "
        "CROSS APPLY (SELECT TOP (1) fc.valueNormalized, fc.reason, fc.correctedAt, fc.correctedBy FROM nexus.fieldCorrections fc "
        "WHERE fc.factId = f.factId ORDER BY fc.correctionId DESC) c "
        "WHERE r.runId = (SELECT MAX(r2.runId) FROM nexus.extractionRuns r2 WHERE r2.documentId = ? AND r2.status <> 'error') "
        "ORDER BY f.factId",
        documento,
    )
    return tablas.filas(cur)


def _que_trasladar(previas: list[dict[str, Any]], renglones: list[dict[str, Any]], tipo_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Qué correcciones pasan a la corrida nueva y cuáles no (con su motivo). Una persona leyó el documento, que no cambió: su valor manda
    sobre lo que diga la extracción nueva. No se trasladan:

    - `otro_tipo`: la corrida nueva es de otro tipo documental; sus campos son otros aunque se llamen igual;
    - `campo_ausente`: la extracción nueva ya no trae ese campo;
    - `fila_distinta`: en lo que se repite (`socios[2].nombre`) las filas pueden cambiar de lugar entre extracciones (p. ej. al unir filas
      partidas); la corrección solo pasa si la fila nueva trae lo mismo que extrajo la vieja, o ya el valor corregido.
    """
    nuevos = {r["fieldPath"]: r["valueNormalized"] for r in renglones}
    trasladar: list[dict[str, Any]] = []
    sin_trasladar: list[dict[str, Any]] = []
    for p in previas:
        ruta = p["fieldPath"]
        if p["documentTypeId"] != tipo_id:
            motivo = "otro_tipo"
        elif ruta not in nuevos:
            motivo = "campo_ausente"
        elif _RE_INDICE.search(ruta) and nuevos[ruta] not in (p["extraido"], p["corregido"]):
            motivo = "fila_distinta"
        else:
            trasladar.append(p)
            continue
        sin_trasladar.append({"ruta": ruta, "valor": p["corregido"], "motivo": motivo, "deExtraccion": p["corridaId"], "corregidoPor": p["correctedBy"]})
    return trasladar, sin_trasladar


def _correcciones_de(metadata_json: str | None) -> dict[str, list]:
    """`correcciones` del metadataJson de una corrida (NEX-614), solo con lo esperado. Ilegible o ausente: listas vacías."""
    try:
        bruto = (json.loads(metadata_json) if metadata_json else {}).get("correcciones") or {}
    except (ValueError, AttributeError):
        bruto = {}
    trasladadas = [t for t in bruto.get("trasladadas") or [] if isinstance(t, dict) and isinstance(t.get("ruta"), str)]
    sin = [
        {k: s.get(k) for k in ("ruta", "valor", "motivo", "deExtraccion", "corregidoPor")}
        for s in bruto.get("sinTrasladar") or []
        if isinstance(s, dict) and isinstance(s.get("ruta"), str)
    ]
    return {"trasladadas": trasladadas, "sinTrasladar": sin}


def corregir(tenant: str, documento_id: object, ruta: object, valor: object, motivo: object, por: str) -> dict:
    """Corrige a mano el valor VIGENTE de un campo: una fila nueva en `fieldCorrections`; el dato extraído no se toca. Devuelve el campo
    como queda."""
    tablas = _tablas()
    if not isinstance(valor, str) or not valor.strip() or len(valor) > _MAX_VALOR:
        raise CorreccionInvalida("El valor corregido no es válido.")
    if motivo is not None and (not isinstance(motivo, str) or len(motivo) > _MAX_MOTIVO):
        raise CorreccionInvalida("El motivo de la corrección no es válido.")
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute("SELECT factId FROM nexus.vEntityFactCurrent WHERE documentId = ? AND fieldPath = ?", documento, ruta)
        fila = cur.fetchone()
        if fila is None:
            raise CampoNoEncontrado(ruta)
        cur.execute(
            "INSERT INTO nexus.fieldCorrections (factId, valueNormalized, reason, correctedBy) VALUES (?, ?, ?, ?)",
            fila[0], valor.strip(), (motivo or "").strip() or None, por,
        )
    # 0022 (HU-094 CA-3): el fragmento de campos de su página cambia; el trabajador lo rehace y borra el vector anterior.
    indice_semantico.programar_seguro(documento, tenant)
    campo = next((c for c in de_documento(tenant, documento_id)["campos"] if c["ruta"] == ruta), None)
    return campo or {}


#: Lo que YA es una fecha para las vistas (`valorFecha` de la 0015): eso no se revisa.
_YA_ES_FECHA = "[12][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]%"


def normalizar_fechas_guardadas() -> dict[str, int]:
    """Vuelve a derivar el valor normalizado de los campos de FECHA ya extraídos que no quedaron como fecha (2026-11-30, Moibe: «arregla lo de la
    vigencia de las INE para que sea fecha»). La regla de las fechas (`transformaciones.fecha_de_campo`) se aplica al extraer; esto la aplica a lo
    que se extrajo ANTES de que existiera: la vigencia de una INE guardada como «2025» o «2024-2034» pasa a «2025-12-31» / «2034-12-31».

    Es la ÚNICA escritura de este módulo que no agrega una fila: `valueNormalized` es un valor DERIVADO de lo leído con las reglas, y aquí se vuelve
    a derivar. Lo que se leyó (`valueRaw`) no cambia nunca (si venía vacío, recibe el valor de antes, para no perderlo), y cada documento tocado
    deja `EXTRACTION_RENORMALIZED` en la auditoría con el antes y el después de cada campo. Las correcciones a mano no se tocan.

    Qué revisa: la extracción VIGENTE de cada documento, los campos sueltos que su tipo documental declara como fecha y cuyo valor no es ya una fecha.
    Una extracción cuyo tipo se borró se revisa con el tipo de la misma organización que hoy se llama igual (la INE de antes con la INE de hoy); si
    no hay, se queda como está. Solo cambia lo que la regla entiende: lo demás se queda como vino. Es idempotente: lo convertido ya no se vuelve a
    revisar. Después, el índice de la búsqueda en documentos rehace el fragmento de datos de cada documento tocado.

    Devuelve `{"documentos", "valores"}`: cuántos documentos y cuántos valores cambió."""
    from servicios import auditoria

    tablas = _tablas()
    with tablas.lectura() as cur:
        cur.execute("SELECT documentTypeId, tenant, name, dataJson FROM nexus.documentTypes")
        tipos = cur.fetchall()
    por_documento: dict[int, dict[str, Any]] = {}
    for tipo_id, tenant, nombre, data_json in tipos:
        try:
            campos = [c for c in ((json.loads(data_json or "{}") or {}).get("campos") or []) if isinstance(c, dict)]
        except ValueError:
            continue
        de_fecha = transformaciones.campos_de_fecha(campos)
        if not de_fecha:
            continue
        llaves = sorted(de_fecha)
        with tablas.lectura() as cur:
            cur.execute(
                "SELECT f.factId, f.fieldPath, f.fieldName, f.valueNormalized, r.publicId, d.documentId, d.publicId "
                "FROM nexus.entityFacts f JOIN nexus.extractionRuns r ON r.runId = f.runId JOIN nexus.documents d ON d.documentId = r.documentId "
                "WHERE d.tenant = ? AND (r.documentTypeId = ? OR (r.documentTypeId IS NULL AND r.documentTypeName = ?)) "
                "AND r.runId = (SELECT MAX(r2.runId) FROM nexus.extractionRuns r2 WHERE r2.documentId = r.documentId AND r2.status <> 'error') "
                f"AND f.fieldName IN ({', '.join('?' * len(llaves))}) AND f.fieldPath NOT LIKE '%.%' "
                "AND f.valueNormalized IS NOT NULL AND f.valueNormalized NOT LIKE ?",
                tenant, tipo_id, nombre, *llaves, _YA_ES_FECHA,
            )
            candidatos = cur.fetchall()
        for hecho, ruta, llave, valor, corrida, documento, documento_publico in candidatos:
            campo = de_fecha.get(llave)
            if campo is None or not isinstance(valor, str):
                continue
            nuevo = transformaciones.aplicar(transformaciones.regla_efectiva(campo), valor, campo)
            if not isinstance(nuevo, str) or nuevo == valor or len(nuevo) > _MAX_VALOR:
                continue
            d = por_documento.setdefault(documento, {"tenant": tenant, "documento": documento_publico, "corrida": corrida, "cambios": []})
            d["cambios"].append({"hecho": hecho, "ruta": ruta, "antes": valor, "despues": nuevo})

    valores = 0
    documentos = 0
    for documento, d in por_documento.items():
        hechos: list[dict[str, str]] = []
        with tablas.transaccion() as cur:
            for c in d["cambios"]:
                # Solo si sigue como se leyó (nadie lo cambió entre tanto); `valueRaw` conserva lo leído y, si venía vacío, recibe el valor de antes.
                cur.execute(
                    "UPDATE nexus.entityFacts SET valueNormalized = ?, valueRaw = COALESCE(valueRaw, valueNormalized) WHERE factId = ? AND valueNormalized = ?",
                    c["despues"], c["hecho"], c["antes"],
                )
                if cur.rowcount == 1:
                    hechos.append({"ruta": c["ruta"], "antes": c["antes"], "despues": c["despues"]})
        if not hechos:
            continue
        documentos += 1
        valores += len(hechos)
        try:
            auditoria.registrar(auditoria.EXTRACTION_RENORMALIZED, tenant=d["tenant"], documento=d["documento"], corrida=d["corrida"], campos=hechos)
        except Exception as exc:  # noqa: BLE001 — el rastro no deshace lo ya corregido
            logger.warning("No se pudo anotar EXTRACTION_RENORMALIZED de %s: %s", d["documento"], exc)
        # El fragmento de datos del documento cambió («Vigencia: 2034-12-31»): el índice de la búsqueda lo rehace.
        indice_semantico.programar_seguro(documento, d["tenant"])
    return {"documentos": documentos, "valores": valores}


# ── Leer ────────────────────────────────────────────────────────────────────────────────────────────────────────────────


_RE_PRIMERA_LLAVE = re.compile(r"[\[.]")


def campos_del_tipo(data_json: str | None) -> list[dict]:
    """Los campos de un tipo documental, de su `dataJson` como está en la biblioteca. Sin tipo (se borró), o con algo que no se entiende, ninguno."""
    try:
        campos = (json.loads(data_json) if data_json else {}).get("campos") or []
    except (ValueError, AttributeError):
        return []
    return [c for c in campos if isinstance(c, dict)] if isinstance(campos, list) else []


@functools.lru_cache(maxsize=256)
def _plan_de_validacion(data_json: str | None) -> validaciones.Plan:
    """Qué hay que revisarle a los datos de un tipo documental (NEX-675). Con memoria: una lista de 500 documentos suele ser de un puñado de tipos."""
    return validaciones.plan_de(campos_del_tipo(data_json))


#: NEX-675: la versión de las reglas de `servicios/validaciones.py` con que se SELLA cada extracción (en su `metadataJson`). Las reglas solo se le
#: aplican a lo que se extrajo con ellas ya puestas: un documento leído antes no cambia de estado el día que esto se despliega (medido en dev el
#: 2026-12-23: de aplicarse a todo, 17 documentos de muestra pasaban solos a «En duda»). «Volver a procesar» un documento lo sella y lo trae.
#: Una regla nueva sube el número, y quien la agregue decide desde qué sello aplica.
VERSION_DE_VALIDACIONES = 1
_SELLO_DE_VALIDACIONES = "validaciones"


def _sello_de_validaciones(metadata_json: str | None) -> int:
    """La versión de reglas con que se hizo una corrida (su sello en `metadataJson`); 0 si es de antes de que existieran, o si no se entiende."""
    try:
        sello = (json.loads(metadata_json) if metadata_json else {}).get(_SELLO_DE_VALIDACIONES)
    except (ValueError, AttributeError):
        return 0
    return sello if isinstance(sello, int) and not isinstance(sello, bool) and sello > 0 else 0


def _alertas_de(metadata_json: str | None, tipo_json: str | None, hechos: list[dict]) -> dict[str, dict]:
    """Lo que los datos de un documento traen de imposible (`validaciones.revisar`), si su extracción está sellada; si es de antes, nada."""
    return validaciones.revisar(_plan_de_validacion(tipo_json), hechos) if _sello_de_validaciones(metadata_json) else {}


#: NEX-676: el sello (en `metadataJson`) de una extracción hecha con un tipo documental que el clasificador NO había dicho: lo eligió una persona. Vale la
#: `classificationId` de la última clasificación que había al extraer, así que lo de antes es cómo se llegó a ese tipo y lo de después, si alguien lo
#: confirmó. Como el de las validaciones, solo lo llevan las extracciones hechas desde que existe: lo de antes no cambia de estado solo.
_SELLO_DE_TIPO_A_MANO = "tipoAMano"


def _eligieron_el_tipo(cur, documento: int, tipo: int) -> int | None:
    """El sello que le toca a una extracción con ese tipo: la última clasificación del documento, si lo último que dijo el CLASIFICADOR no es ese tipo (dijo
    otro, dijo que ninguno, o nunca se pudo clasificar). `None` si sí lo dijo, aunque con poca confianza (eso ya es una «clasificación dudosa»), o si
    el documento no tiene ninguna clasificación (se extrajo por la API sin clasificar: no se sabe de dónde salió el tipo)."""
    cur.execute(
        "SELECT TOP (1) c.classificationId, (SELECT TOP (1) m.documentTypeId FROM nexus.documentClassifications m "
        "WHERE m.documentId = c.documentId AND m.source = 'modelo' ORDER BY m.classificationId DESC) "
        "FROM nexus.documentClassifications c WHERE c.documentId = ? ORDER BY c.classificationId DESC",
        documento,
    )
    fila = cur.fetchone()
    return int(fila[0]) if fila is not None and fila[1] != tipo else None


def _sello_de_tipo_a_mano(metadata_json: str | None) -> int | None:
    """El sello de `_eligieron_el_tipo` de una corrida, o `None` si no lo trae (o no se entiende)."""
    try:
        sello = (json.loads(metadata_json) if metadata_json else {}).get(_SELLO_DE_TIPO_A_MANO)
    except (ValueError, AttributeError):
        return None
    return sello if isinstance(sello, int) and not isinstance(sello, bool) and sello > 0 else None


#: NEX-677: el sello (en `metadataJson`) de cómo salió el FORMATO del documento contra los ejemplos de referencia de su tipo: lo que devuelve
#: `verificar_formato.revisar` más `clasificacion`, la última `classificationId` que había al leerlo: decir DESPUÉS que sí es de ese tipo lo confirma. Una
#: corrida de antes no lo trae, y el documento no dice nada de su formato.
_SELLO_DE_FORMATO = "formato"


def _ultima_clasificacion(cur, documento: int) -> int:
    cur.execute("SELECT MAX(classificationId) FROM nexus.documentClassifications WHERE documentId = ?", documento)
    return int(cur.fetchone()[0] or 0)


def _sello_de_formato(metadata_json: str | None) -> dict | None:
    """El sello del formato de una corrida, solo con lo esperado, o `None` si no lo trae (o no se entiende)."""
    from servicios.verificar_formato import ASPECTOS, DISTINTO, SIN_VERIFICAR, VERIFICADO as COINCIDE

    try:
        sello = (json.loads(metadata_json) if metadata_json else {}).get(_SELLO_DE_FORMATO)
    except (ValueError, AttributeError):
        return None
    if not isinstance(sello, dict) or sello.get("estado") not in (COINCIDE, DISTINTO, SIN_VERIFICAR):
        return None
    entero = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None  # noqa: E731
    distintos = sello.get("distintos")
    return {
        "estado": sello["estado"], "causa": sello.get("causa") if isinstance(sello.get("causa"), str) else None,
        "coincidencia": entero(sello.get("coincidencia")), "umbral": entero(sello.get("umbral")), "ejemplos": entero(sello.get("ejemplos")) or 0,
        "distintos": [a for a in distintos if a in ASPECTOS] if isinstance(distintos, list) else [],
        "_clasificacion": entero(sello.get("clasificacion")) or 0,
    }


def _formatos(tablas, cur, tenant: str, sellados: dict[str, dict]) -> dict[str, dict]:
    """NEX-677: cómo salió el formato de cada documento (`sellados`: id → `{formato, tipoId, corte}`) y, si no coincidió con los ejemplos de su tipo, si alguien ya
    dijo que sí es: confirmar el tipo después de leerlo (y de la última reapertura), con el mismo acto que confirma uno elegido a mano (NEX-676). `pendiente`: nadie
    todavía. Un formato que coincide, o que no se pudo comparar, no pide nada."""
    from servicios.esquema import normalizar_nombre
    from servicios.verificar_formato import DISTINTO

    distintos = sorted(d for d, s in sellados.items() if s["formato"]["estado"] == DISTINTO)
    dichos: dict[str, list[dict]] = {}
    if distintos:
        cur.execute(
            "SELECT d.publicId, c.classificationId, c.category, c.classifiedAt, c.classifiedBy, " + _nombre_sql("u") + " AS nombre "
            "FROM nexus.documentClassifications c JOIN nexus.documents d ON d.documentId = c.documentId LEFT JOIN nexus.users u ON u.guid = c.classifiedBy "
            f"WHERE d.tenant = ? AND c.source = 'persona' AND d.publicId IN ({', '.join('?' * len(distintos))}) ORDER BY c.classificationId DESC",
            tenant, *distintos,
        )
        for f in tablas.filas(cur):
            dichos.setdefault(f["publicId"], []).append(f)
    salida: dict[str, dict] = {}
    for doc, s in sellados.items():
        sello, categoria = s["formato"], normalizar_nombre(s["tipoId"])[:120]
        confirmacion = next(
            (f for f in dichos.get(doc, [])
             if f["category"] == categoria and f["classificationId"] > sello["_clasificacion"] and (s["corte"] is None or f["classifiedAt"] > s["corte"])),
            None,
        )
        salida[doc] = {
            **{k: v for k, v in sello.items() if not k.startswith("_")},
            "pendiente": sello["estado"] == DISTINTO and confirmacion is None,
            "confirmadoEn": momento(confirmacion["classifiedAt"]) if confirmacion else None,
            "confirmadoPor": confirmacion["classifiedBy"] if confirmacion else None,
            "confirmadoPorNombre": confirmacion["nombre"] if confirmacion else None,
            "_confirmadoEn": confirmacion["classifiedAt"] if confirmacion else None,
        }
    return salida


def _tipos_a_mano(tablas, cur, tenant: str, selladas: dict[str, dict]) -> dict[str, dict]:
    """NEX-676: de los documentos cuya extracción vigente lleva el sello (`selladas`: id del documento → `{sello, tipoId, por, en, corte}`), quién le puso
    ese tipo a mano, qué había dicho el clasificador y si alguien ya confirmó que sí es.

    Confirmar es decir otra vez que es de ESE tipo, DESPUÉS de haberlo leído con él (y de la última reapertura, `corte`): quien lo eligió no lo confirma
    con el mismo acto de elegirlo. Se compara por la categoría y no por la llave del tipo, que se vacía si el tipo se borra."""
    from servicios.esquema import CATEGORIA_OTRO, normalizar_nombre

    if not selladas:
        return {}
    ids = sorted(selladas)
    cur.execute(
        "SELECT d.publicId, c.classificationId, c.source, c.category, c.confidence, c.reason, c.classifiedAt, c.classifiedBy, t.name AS tipoNombre, "
        + _nombre_sql("u") + " AS nombre "
        "FROM nexus.documentClassifications c JOIN nexus.documents d ON d.documentId = c.documentId "
        "LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId LEFT JOIN nexus.users u ON u.guid = c.classifiedBy "
        f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(ids))}) ORDER BY c.classificationId DESC",
        tenant, *ids,
    )
    de_documento: dict[str, list[dict]] = {}
    for f in tablas.filas(cur):
        de_documento.setdefault(f["publicId"], []).append(f)
    salida: dict[str, dict] = {}
    for doc, s in selladas.items():
        filas, categoria = de_documento.get(doc, []), normalizar_nombre(s["tipoId"])[:120]
        suyas = [f for f in filas if f["source"] == "persona" and f["category"] == categoria]
        eleccion = next((f for f in suyas if f["classificationId"] <= s["sello"]), None)
        confirmacion = next((f for f in suyas if f["classificationId"] > s["sello"] and (s["corte"] is None or f["classifiedAt"] > s["corte"])), None)
        modelo = next((f for f in filas if f["source"] == "modelo" and f["classificationId"] <= s["sello"]), None)
        salida[doc] = {
            "pendiente": confirmacion is None,
            # Sin elección anotada, el tipo lo mandó quien pidió la extracción (`/ia/extraer` con otro tipo que el del clasificador).
            "elegidoEn": momento(eleccion["classifiedAt"] if eleccion else s["en"]),
            "elegidoPor": eleccion["classifiedBy"] if eleccion else s["por"],
            "elegidoPorNombre": eleccion["nombre"] if eleccion else None,
            # Lo que había dicho el clasificador: `None` si nunca se pudo clasificar; con `tipoNombre` nulo, que no era de ninguno de los tipos (o de uno
            # que ya se borró, `tipoBorrado`).
            "clasificador": modelo and {
                "tipoNombre": modelo["tipoNombre"], "confianza": _numero(modelo["confidence"]),
                "tipoBorrado": modelo["tipoNombre"] is None and modelo["category"] not in (None, CATEGORIA_OTRO),
            },
            # Por qué dudar, si algo lo dice: que la hoja no parece el documento (al elegirlo o, antes, al clasificarla).
            "motivo": (eleccion or {}).get("reason") or (modelo or {}).get("reason") or None,
            "confirmadoEn": momento(confirmacion["classifiedAt"]) if confirmacion else None,
            "confirmadoPor": confirmacion["classifiedBy"] if confirmacion else None,
            "confirmadoPorNombre": confirmacion["nombre"] if confirmacion else None,
            "_confirmadoEn": confirmacion["classifiedAt"] if confirmacion else None,
        }
    return salida


def umbrales_de(data_json: str | None) -> dict[str, float]:
    """El «Umbral de confianza» (paso 3) de cada campo de un tipo documental, por el nombre con que el extractor lo devuelve (`esquema.nombres_en_google`,
    el mismo cruce que usan las ejecuciones y las reglas de normalización). Un grupo da el suyo a sus subcampos (la ruta empieza con su nombre). Sin
    umbral, o uno que no es número, el campo no aparece."""
    from servicios.esquema import nombres_en_google

    campos = campos_del_tipo(data_json)
    nombres = nombres_en_google(campos)
    salida: dict[str, float] = {}
    for campo in campos:
        grupo, llave = nombres.get(campo.get("nombre", ""), (None, None))
        try:
            umbral = float(campo.get("umbralConfianza"))
        except (TypeError, ValueError):
            continue
        if llave and grupo is None and 0 <= umbral <= 100:
            salida[llave] = umbral
    return salida


def _numero(valor) -> float | None:
    return float(valor) if valor is not None else None


def _zona(c: dict) -> dict | None:
    """La caja de la línea de donde salió un dato: `{pagina, x, y, ancho, alto}` en fracciones de la página. Sin línea, o con una caja vacía, `None`."""
    if c.get("zonaPagina") is None or c.get("bboxW") is None or c.get("bboxH") is None:
        return None
    ancho, alto = float(c["bboxW"]), float(c["bboxH"])
    if ancho <= 0 or alto <= 0:
        return None
    return {"pagina": int(c["zonaPagina"]), "x": float(c["bboxX"]), "y": float(c["bboxY"]), "ancho": ancho, "alto": alto}


def de_documento(tenant: str, documento_id: object) -> dict:
    """Lo que se sabe hoy de un documento: su última clasificación, su última corrida (aunque haya fallado) y los campos VIGENTES.

    Sin base, o de un documento sin nada todavía, todo viene vacío. Un documento que no es de la organización: `DocumentoNoEncontrado`."""
    vacio = {"documento": None, "clasificacion": None, "extraccion": None, "campos": [], "correccionesSinTrasladar": [], "metadatosArchivo": None, "verificacion": None, "historialRevision": []}
    if not SQLSERVER_HOST:
        return vacio
    tablas = _tablas()
    with tablas.lectura() as cur:
        documento = _documento(cur, tenant, documento_id)
        # El archivo mismo (NEX-608, 2026-11-23): la búsqueda abre el documento en la página de donde salió el dato, y para eso necesita su ruta en el almacén.
        cur.execute("SELECT publicId, originalName, mime, relativePath, sizeBytes FROM nexus.documents WHERE documentId = ?", documento)
        archivo = tablas.una(cur)
        cur.execute(
            "SELECT TOP (1) c.category, c.confidence, c.classifiedAt, c.classifiedBy, t.publicId AS tipoId, t.name AS tipoNombre "
            "FROM nexus.documentClassifications c LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId "
            "WHERE c.documentId = ? ORDER BY c.classificationId DESC",
            documento,
        )
        clasificacion = tablas.una(cur)
        cur.execute(
            "SELECT TOP (1) r.publicId, r.documentTypePublicId, COALESCE(t.name, r.documentTypeName) AS tipoNombre, r.documentTypeRevision, r.processorId, "
            "r.processorVersion, r.status, r.errorDetail, r.confidenceAverage, r.confidenceMinimum, r.pageCount, r.metadataJson, r.startedAt, r.finishedAt, r.createdBy, "
            "(SELECT count(*) FROM nexus.extractionRuns x WHERE x.documentId = r.documentId) AS corridas "
            "FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId WHERE r.documentId = ? ORDER BY r.runId DESC",
            documento,
        )
        corrida = tablas.una(cur)
        cur.execute(
            "SELECT v.runId, r.publicId AS corridaId, v.fieldPath, v.fieldName, v.recordIndex, v.valueRaw, v.valueNormalized, v.valueExtracted, v.nullReason, "
            "v.confidence, v.pageNumber, v.isCorrected, v.correctedAt, v.correctedBy, r.finishedAt AS corridaTerminada, "
            # Quién corrigió, con su NOMBRE (la pantalla de corrección lo dice; el guid no le sirve a nadie), y el motivo de la última corrección (2026-11-26).
            "COALESCE(NULLIF(CONCAT_WS(N' ', NULLIF(u.firstName, N''), NULLIF(u.lastName, N''), NULLIF(u.secondLastName, N'')), N''), u.email) AS corregidoPorNombre, "
            "m.reason AS motivoCorreccion, "
            # HU 1 de HITL (NEX-618, 2026-12-11): la línea del documento de donde salió el dato (0022), para resaltarla en el original.
            "b.pageNumber AS zonaPagina, b.bboxX, b.bboxY, b.bboxW, b.bboxH, "
            # HU 3 de HITL (NEX-620, 0029): su último «Está bien», con quién.
            "k.confirmedAt, k.confirmedBy, " + _nombre_sql("uk") + " AS confirmadoPorNombre "
            "FROM nexus.vEntityFactCurrent v JOIN nexus.extractionRuns r ON r.runId = v.runId "
            "LEFT JOIN nexus.entityFacts f ON f.factId = v.factId LEFT JOIN nexus.ocrBlocks b ON b.ocrBlockId = f.ocrBlockId "
            "LEFT JOIN nexus.users u ON v.isCorrected = 1 AND u.guid = v.correctedBy "
            "OUTER APPLY (SELECT TOP (1) fc.reason FROM nexus.fieldCorrections fc WHERE v.isCorrected = 1 AND fc.factId = v.factId ORDER BY fc.correctionId DESC) m "
            "OUTER APPLY (SELECT TOP (1) kc.confirmedAt, kc.confirmedBy FROM nexus.fieldConfirmations kc WHERE kc.factId = v.factId ORDER BY kc.confirmationId DESC) k "
            "LEFT JOIN nexus.users uk ON uk.guid = k.confirmedBy "
            "WHERE v.documentId = ? ORDER BY v.factId",
            documento,
        )
        campos = tablas.filas(cur)
        # HU 3 de HITL: lo resuelto antes de la última reapertura de ESTA extracción ya no cuenta como revisado.
        corte = None
        if campos:
            cur.execute(
                "SELECT TOP (1) runId, verifiedAt FROM nexus.documentVerifications WHERE documentId = ? AND eventKind = '" + _REABRE + "' ORDER BY verificationId DESC",
                documento,
            )
            reapertura = cur.fetchone()
            corte = reapertura[1] if reapertura and reapertura[0] == campos[0]["runId"] else None
        verificacion = _leer_verificacion(tablas, cur, tenant, [archivo["publicId"]]).get(archivo["publicId"]) if archivo else None
        historial = _historial_revision(tablas, cur, documento)
        correcciones = {"trasladadas": [], "sinTrasladar": []}
        umbrales: dict[str, float] = {}
        alertas: dict[str, dict] = {}
        if campos:
            cur.execute(
                "SELECT r.metadataJson, t.dataJson FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId WHERE r.runId = ?",
                campos[0]["runId"],
            )
            meta_json, tipo_json = cur.fetchone()
            correcciones = _correcciones_de(meta_json)
            umbrales = umbrales_de(tipo_json)
            # NEX-675: lo que la extracción leyó pero no puede ser (un RFC imposible, una fecha que no existe, un total que no cuadra).
            alertas = _alertas_de(meta_json, tipo_json, campos)
    trasladadas = {t["ruta"]: t.get("deExtraccion") for t in correcciones["trasladadas"]}

    def revision_de(c: dict) -> dict | None:
        # HU 3 de HITL: cómo quedó revisado el campo después de la última reapertura (corregido o «Está bien»), o `None`.
        r = _resolucion(c, corte)
        if r is None:
            return None
        return {"como": r["como"], "en": momento(r["en"]), "porNombre": c["corregidoPorNombre"] if r["como"] == CORREGIDO else c["confirmadoPorNombre"]}

    def revision_y_alerta(c: dict) -> dict:
        # HU 3 de HITL (NEX-620): por qué pide revisión según lo que LEYÓ la extracción (`sin_valor`, `dato_invalido`, `confianza_baja` o null) y, si
        # ya se revisó después de la última reapertura, cómo (`corregido` o `esta_bien`), cuándo y quién. Pendiente = lo primero sin lo segundo.
        # NEX-675: `alerta` es lo que el dato tiene de imposible (`{regla, detalle}`): la del valor de HOY, se haya revisado o no (un «Está bien» no
        # lo vuelve posible; una corrección a un valor posible la quita); y, si el campo sigue pendiente por lo que se leyó, la de lo leído.
        suyas = alertas.get(c["fieldPath"]) or {}
        motivo = _motivo_de_revision(c, umbrales.get(_RE_PRIMERA_LLAVE.split(c["fieldPath"], 1)[0]), suyas)
        revision = revision_de(c)
        alerta = suyas.get("vigente") or (suyas.get("pide") if motivo == DATO_INVALIDO and revision is None else None)
        return {"pideRevision": motivo, "revision": revision, "alerta": alerta}

    def trasladada_de(c: dict) -> str | None:
        # Una corrección trasladada conserva su fecha, que es de antes de la corrida que la tiene; una que se hizo después ya es nueva.
        if not c["isCorrected"] or c["fieldPath"] not in trasladadas or not c["correctedAt"] or not c["corridaTerminada"]:
            return None
        return trasladadas[c["fieldPath"]] if c["correctedAt"] < c["corridaTerminada"] else None

    return {
        "documento": archivo
        and {"id": archivo["publicId"], "nombre": archivo["originalName"], "mime": archivo["mime"], "rutaRelativa": archivo["relativePath"], "tamanoBytes": archivo["sizeBytes"]},
        "clasificacion": clasificacion
        and {
            "categoria": clasificacion["category"],
            "tipoDocumental": clasificacion["tipoId"] and {"id": clasificacion["tipoId"], "nombre": clasificacion["tipoNombre"]},
            "confianza": _numero(clasificacion["confidence"]),
            "clasificadoEn": momento(clasificacion["classifiedAt"]),
            "clasificadoPor": clasificacion["classifiedBy"],
        },
        "extraccion": corrida
        and {
            "id": corrida["publicId"],
            "tipoDocumental": {"id": corrida["documentTypePublicId"], "nombre": corrida["tipoNombre"], "revision": corrida["documentTypeRevision"]},
            "procesador": {"id": corrida["processorId"], "version": corrida["processorVersion"]},
            "estado": corrida["status"],
            "error": corrida["errorDetail"],
            "confianzaPromedio": _numero(corrida["confidenceAverage"]),
            "confianzaMinima": _numero(corrida["confidenceMinimum"]),
            "paginas": corrida["pageCount"],
            "iniciadaEn": momento(corrida["startedAt"]),
            "terminadaEn": momento(corrida["finishedAt"]),
            "extraidoPor": corrida["createdBy"],
            "totalCorridas": corrida["corridas"],
        },
        # Los campos vigentes son los de la última corrida que TERMINÓ: si la última falló, `extraccion` la enseña y los campos son de antes.
        "campos": [
            {
                "ruta": c["fieldPath"],
                "nombre": c["fieldName"],
                "registro": c["recordIndex"],
                "valor": c["valueNormalized"],
                "valorCrudo": c["valueRaw"],
                "valorExtraido": c["valueExtracted"],
                "motivoSinValor": c["nullReason"],
                "confianza": _numero(c["confidence"]),
                "pagina": c["pageNumber"],
                "corregido": bool(c["isCorrected"]),
                "corregidoEn": momento(c["correctedAt"]) if c["correctedAt"] else None,
                "corregidoPor": c["correctedBy"],
                "corregidoPorNombre": c["corregidoPorNombre"] if c["isCorrected"] else None,
                "motivoCorreccion": c["motivoCorreccion"] if c["isCorrected"] else None,
                "correccionTrasladadaDe": trasladada_de(c),
                # El «Umbral de confianza» del campo en el tipo (paso 3): debajo de él, «Revisar campos» lo pide revisar (2026-11-26).
                "umbral": umbrales.get(_RE_PRIMERA_LLAVE.split(c["fieldPath"], 1)[0]),
                # De qué parte de la página salió (fracciones 0-1 desde la esquina superior izquierda), o `None` si la extracción no lo dijo.
                "zona": _zona(c),
                **revision_y_alerta(c),
                "corridaId": c["corridaId"],
            }
            for c in campos
        ],
        # NEX-614: lo que alguien corrigió a mano en la extracción anterior y NO pasó a la vigente, con su motivo. Para avisarlo.
        "correccionesSinTrasladar": correcciones["sinTrasladar"],
        # NEX-681: lo que el archivo dice de sí mismo, como quedó guardado con su última extracción (`None` si es de antes, si falló o si nunca se extrajo).
        "metadatosArchivo": metadatos_archivo.guardados(corrida["metadataJson"]) if corrida else None,
        # HU 3 de HITL: el estado del documento (el mismo de las listas; null sin datos) y lo que ha pasado con su revisión.
        "verificacion": verificacion,
        "historialRevision": historial,
    }


def tipos_de(tenant: str, documento_ids: list[str]) -> dict[str, dict]:
    """El tipo documental vigente de varios documentos a la vez: el de su última corrida que terminó y, si nunca se extrajo, el de su
    última clasificación. Para listados («Archivos procesados», el expediente). Sin base: `{}`."""
    ids = [d for d in documento_ids if isinstance(d, str) and _RE_DOCUMENTO.match(d)]
    if not SQLSERVER_HOST or not ids:
        return {}
    tablas = _tablas()
    resultado: dict[str, dict] = {}
    with tablas.lectura() as cur:
        for i in range(0, len(ids), 500):
            lote = ids[i : i + 500]
            cur.execute(
                "SELECT d.publicId, x.tipoId, x.tipoNombre, x.estado, x.confianza FROM nexus.documents d "
                "OUTER APPLY (SELECT TOP (1) r.documentTypePublicId AS tipoId, COALESCE(t.name, r.documentTypeName) AS tipoNombre, r.status AS estado, "
                "r.confidenceAverage AS confianza FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId "
                "WHERE r.documentId = d.documentId AND r.status <> 'error' ORDER BY r.runId DESC) x "
                f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(lote))})",
                tenant, *lote,
            )
            for f in tablas.filas(cur):
                if f["tipoId"]:
                    resultado[f["publicId"]] = {"id": f["tipoId"], "nombre": f["tipoNombre"], "origen": "extraccion", "estado": f["estado"], "confianza": _numero(f["confianza"])}
            faltan = [d for d in lote if d not in resultado]
            if faltan:
                cur.execute(
                    "SELECT d.publicId, x.tipoId, x.tipoNombre, x.confianza FROM nexus.documents d "
                    # La ÚLTIMA clasificación, aunque haya dicho `otro`: si la última opinión es «no es ninguno», no se presume uno viejo.
                    "CROSS APPLY (SELECT TOP (1) t.publicId AS tipoId, t.name AS tipoNombre, c.confidence AS confianza FROM nexus.documentClassifications c "
                    "LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId WHERE c.documentId = d.documentId ORDER BY c.classificationId DESC) x "
                    f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(faltan))})",
                    tenant, *faltan,
                )
                for f in tablas.filas(cur):
                    if f["tipoId"]:
                        resultado[f["publicId"]] = {"id": f["tipoId"], "nombre": f["tipoNombre"], "origen": "clasificacion", "estado": None, "confianza": _numero(f["confianza"])}
    return resultado


# ── Verificación de documentos (0027; Moibe, 2026-12-08) ─────────────────────────────────────────────────────────────────────────────────

#: El umbral de un campo que no trae el suyo: el mismo que usa la pantalla de corrección (`umbralDe` del front).
UMBRAL_POR_OMISION = 75.0

#: Lo que puede decir la columna «Verificación». `None` (no está aquí) = el documento no tiene datos extraídos todavía.
REQUIERE = "requiere_verificacion"
VERIFICADO = "verificado"
VERIFICADO_SIN_SOLICITUD = "verificado_sin_solicitud"
SIN_PENDIENTES = "sin_pendientes"
#: HU 1 de HITL (NEX-618, 2026-12-11): se intentó extraer y no quedó ningún dato (falló, no se reconoció o vino vacío). Sin intento alguno, sigue sin aparecer.
NO_SE_PUDO_LEER = "no_se_pudo_leer"


class SinExtraccion(LookupError):
    """El documento no tiene una extracción vigente: no hay nada que verificar."""


class CampoSinDuda(ValueError):
    """«Está bien» es para un campo que pide revisión, y éste no la pide (HU 3 de HITL)."""


class NoRevisado(ValueError):
    """Solo se reabre un documento «Revisado» (HU 3 de HITL)."""


#: Por qué un campo pide revisión (HU 2 y 3 de HITL), juzgando lo que LEYÓ la extracción. `dato_invalido` (NEX-675): trae un valor, quizá leído con
#: toda la confianza, que no puede ser (`servicios/validaciones.py`); pesa más que la confianza baja, porque dice qué está mal.
SIN_VALOR = "sin_valor"
DATO_INVALIDO = "dato_invalido"
CONFIANZA_BAJA = "confianza_baja"
#: Cómo quedó revisado un campo (HU 3 de HITL): corregido a mano o con «Está bien».
CORREGIDO = "corregido"
ESTA_BIEN = "esta_bien"
#: Lo que dice el historial cuando una persona decidió el tipo documental (NEX-676): eligió uno, o confirmó el que el documento ya tenía.
TIPO_ELEGIDO = "tipo_elegido"
TIPO_CONFIRMADO = "tipo_confirmado"
#: Los dos renglones de `documentVerifications` desde la 0029.
_VERIFICA = "verifica"
_REABRE = "reabre"


def _pide_revision(valor: Any, confianza: Any, umbral: float | None) -> bool:
    """¿Un campo pide revisión? Sin valor, o con confianza menor a su umbral (75 si no tiene). Igual que `revisionDeCampos` del front."""
    if valor is None or valor == "":
        return True
    return confianza is not None and float(confianza) < (umbral if umbral is not None else UMBRAL_POR_OMISION)


def _motivo_de_revision(c: dict, umbral: float | None, alertas: dict | None = None) -> str | None:
    """Por qué un campo pide revisión: `sin_valor`, `dato_invalido`, `confianza_baja` o `None`. Se juzga lo que LEYÓ la extracción (`valueExtracted`),
    no lo que se corrigió después: corregir es atender la petición, no borrarla (así lo cuenta `solicitados` desde la 0027).

    `alertas`: las del campo en `validaciones.revisar` (NEX-675). Su `pide` es la de lo leído; la del total, que es una cuenta entre campos, se hace con
    los valores de hoy (si se corrige el subtotal mal leído, el total deja de pedir revisión)."""
    extraido = c["valueExtracted"]
    if extraido is None or extraido == "":
        return SIN_VALOR
    if alertas and alertas.get("pide"):
        return DATO_INVALIDO
    return CONFIANZA_BAJA if _pide_revision(extraido, c["confidence"], umbral) else None


def _resolucion(c: dict, corte: datetime | None) -> dict | None:
    """Cómo quedó revisado un campo DESPUÉS del corte (la última reapertura de su extracción; sin reapertura, desde siempre): la más reciente entre
    su última corrección (`correctedAt`/`correctedBy`) y su último «Está bien» (`confirmedAt`/`confirmedBy`, HU 3 de HITL). `None` si nada lo
    revisó después del corte. Lo de antes de reabrir se queda en la base (y en el historial), pero ya no cuenta."""
    opciones = []
    if c["isCorrected"] and c["correctedAt"] and (corte is None or c["correctedAt"] > corte):
        opciones.append({"como": CORREGIDO, "en": c["correctedAt"], "por": c["correctedBy"]})
    if c.get("confirmedAt") and (corte is None or c["confirmedAt"] > corte):
        opciones.append({"como": ESTA_BIEN, "en": c["confirmedAt"], "por": c["confirmedBy"]})
    return max(opciones, key=lambda o: o["en"]) if opciones else None


def _nombre_sql(alias: str) -> str:
    return f"COALESCE(NULLIF(CONCAT_WS(N' ', NULLIF({alias}.firstName, N''), NULLIF({alias}.lastName, N''), NULLIF({alias}.secondLastName, N'')), N''), {alias}.email)"


def _leer_verificacion(tablas, cur, tenant: str, ids: list[str]) -> dict[str, dict]:
    """El estado de verificación de varios documentos (ids públicos ya validados), con el cursor abierto.

    HU 3 de HITL (NEX-620, 0029): un campo que pide revisión queda resuelto si se CORRIGIÓ o se le dijo «Está bien» después de la última reapertura
    de su extracción (`_resolucion`); resolverlos todos deja el documento «Revisado» (`porCorrecciones`, aunque alguno fuera «Está bien»). El último
    renglón `verifica` de la extracción vigente lo deja revisado; uno `reabre` posterior lo devuelve a lo que digan sus campos.

    NEX-676: el TIPO documental también puede pedir revisión, aparte de los campos: si se leyó con uno que el clasificador no había dicho, el documento está
    «En duda» hasta que alguien confirme que sí es (`tipoAMano`), aunque todos sus datos vengan bien. `pendientes` sigue siendo cuántos CAMPOS.

    NEX-677: y el FORMATO, si no coincide con los ejemplos de referencia del tipo (`formato`); se resuelve igual, confirmando que sí es de ese tipo."""
    if not ids:
        return {}
    marcas = ", ".join("?" * len(ids))
    cur.execute(
        "SELECT d.publicId, v.runId, v.fieldPath, v.valueNormalized, v.valueExtracted, v.confidence, v.isCorrected, v.correctedAt, v.correctedBy, "
        "k.confirmedAt, k.confirmedBy "
        "FROM nexus.vEntityFactCurrent v JOIN nexus.documents d ON d.documentId = v.documentId "
        "OUTER APPLY (SELECT TOP (1) fc.confirmedAt, fc.confirmedBy FROM nexus.fieldConfirmations fc WHERE fc.factId = v.factId ORDER BY fc.confirmationId DESC) k "
        f"WHERE d.tenant = ? AND d.publicId IN ({marcas})",
        tenant, *ids,
    )
    campos = tablas.filas(cur)
    if not campos:
        return _sin_leer(tablas, cur, tenant, ids)
    corridas = sorted({c["runId"] for c in campos})
    cur.execute(
        "SELECT r.runId, t.dataJson, r.metadataJson, r.documentTypePublicId, r.createdBy, r.finishedAt "
        "FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId "
        f"WHERE r.runId IN ({', '.join('?' * len(corridas))})",
        *corridas,
    )
    crudas = cur.fetchall()
    de_corrida = {fila[0]: (fila[1], fila[2]) for fila in crudas}
    # NEX-676: las que se leyeron con un tipo que el clasificador no había dicho.
    selladas = {fila[0]: {"sello": sello, "tipoId": fila[3], "por": fila[4], "en": fila[5]} for fila in crudas if (sello := _sello_de_tipo_a_mano(fila[2])) is not None}
    # NEX-677: las que se compararon con los ejemplos de su tipo (o dicen por qué no).
    con_formato = {fila[0]: {"formato": sello, "tipoId": fila[3]} for fila in crudas if (sello := _sello_de_formato(fila[2])) is not None}
    umbrales = {corrida: umbrales_de(tipo_json) for corrida, (tipo_json, _) in de_corrida.items()}
    # El último renglón de la línea de tiempo (verificar o reabrir) y, aparte, la última reapertura: tras reabrir y volver a verificar, lo abierto se
    # sigue contando desde la reapertura.
    cur.execute(
        "SELECT d.publicId, x.runId, x.requested, x.verifiedAt, x.verifiedBy, x.eventKind, x.nombre, "
        "y.runId AS reabreRun, y.verifiedAt AS reabiertoEn, y.verifiedBy AS reabiertoPor, y.nombre AS reabiertoPorNombre FROM nexus.documents d "
        "CROSS APPLY (SELECT TOP (1) dv.runId, dv.requested, dv.verifiedAt, dv.verifiedBy, dv.eventKind, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.documentVerifications dv LEFT JOIN nexus.users u ON u.guid = dv.verifiedBy WHERE dv.documentId = d.documentId ORDER BY dv.verificationId DESC) x "
        "OUTER APPLY (SELECT TOP (1) dr.runId, dr.verifiedAt, dr.verifiedBy, " + _nombre_sql("ur") + " AS nombre "
        "FROM nexus.documentVerifications dr LEFT JOIN nexus.users ur ON ur.guid = dr.verifiedBy "
        "WHERE dr.documentId = d.documentId AND dr.eventKind = '" + _REABRE + "' ORDER BY dr.verificationId DESC) y "
        f"WHERE d.tenant = ? AND d.publicId IN ({marcas})",
        tenant, *ids,
    )
    verificaciones = {f["publicId"]: f for f in tablas.filas(cur)}

    por_documento: dict[str, list[dict]] = {}
    for c in campos:
        por_documento.setdefault(c["publicId"], []).append(c)

    def reabierto_de(doc: str, corrida: int) -> dict | None:
        v = verificaciones.get(doc)
        return v if v and v["reabreRun"] == corrida else None

    a_mano = _tipos_a_mano(
        tablas, cur, tenant,
        {doc: {**selladas[s[0]["runId"]], "corte": (reabierto_de(doc, s[0]["runId"]) or {}).get("reabiertoEn")} for doc, s in por_documento.items() if s[0]["runId"] in selladas},
    )
    formatos = _formatos(
        tablas, cur, tenant,
        {doc: {**con_formato[s[0]["runId"]], "corte": (reabierto_de(doc, s[0]["runId"]) or {}).get("reabiertoEn")} for doc, s in por_documento.items() if s[0]["runId"] in con_formato},
    )
    resultado: dict[str, dict] = {}
    revisores: set[str] = set()
    for doc, suyos in por_documento.items():
        corrida = suyos[0]["runId"]
        u = umbrales.get(corrida, {})
        v = verificaciones.get(doc)
        reabierto = reabierto_de(doc, corrida)
        corte = reabierto["reabiertoEn"] if reabierto else None
        abiertos: list[tuple[dict, str]] = []
        resueltos: list[dict] = []
        # NEX-675: lo que este documento trae de imposible, con los campos de su tipo como están hoy (si su extracción ya es de las selladas).
        tipo_json, meta_json = de_corrida.get(corrida, (None, None))
        alertas = _alertas_de(meta_json, tipo_json, suyos)
        for c in suyos:
            motivo_c = _motivo_de_revision(c, u.get(_RE_PRIMERA_LLAVE.split(c["fieldPath"], 1)[0]), alertas.get(c["fieldPath"]))
            if motivo_c is None:
                continue
            resolucion = _resolucion(c, corte)
            if resolucion is None:
                abiertos.append((c, motivo_c))
            else:
                resueltos.append(resolucion)
        # Cuántos campos pidieron revisión en esta extracción: los que la siguen pidiendo y los que ya se resolvieron.
        solicitados = len(abiertos) + len(resueltos)
        # El MOTIVO de lo abierto (HU 2 de HITL, NEX-619): cuántos vinieron sin valor, cuántos con un dato que no puede ser (NEX-675) y cuántos con
        # confianza menor a su umbral.
        sin_valor = sum(1 for _, m in abiertos if m == SIN_VALOR)
        invalidos = sum(1 for _, m in abiertos if m == DATO_INVALIDO)
        motivo = {"sinValor": sin_valor, "datoInvalido": invalidos, "confianzaBaja": len(abiertos) - sin_valor - invalidos}
        # NEX-676: si el tipo lo eligió una persona, eso también pidió revisión; y confirmar que sí es, resuelve esa parte.
        tipo = a_mano.get(doc)
        if tipo is not None and not tipo["pendiente"]:
            resueltos.append({"en": tipo["_confirmadoEn"], "por": tipo["confirmadoPor"]})
        motivo["tipoAMano"] = tipo and {k: valor for k, valor in tipo.items() if not k.startswith("_")}
        # NEX-677: lo mismo si su formato no coincide con los ejemplos del tipo.
        formato = formatos.get(doc)
        if formato is not None and formato["_confirmadoEn"] is not None:
            resueltos.append({"en": formato["_confirmadoEn"], "por": formato["confirmadoPor"]})
        motivo["formato"] = formato and {k: valor for k, valor in formato.items() if not k.startswith("_")}
        # Lo que pidió revisión sin ser un campo: el tipo elegido a mano, o el formato que no coincide.
        otro_formato = formato is not None and (formato["pendiente"] or formato["_confirmadoEn"] is not None)
        # HU 3 de HITL: si se reabrió en esta extracción, cuándo y quién (la pantalla lo dice en «En duda»).
        reapertura = {
            "reabiertoEn": momento(reabierto["reabiertoEn"]) if reabierto else None,
            "reabiertoPor": reabierto["reabiertoPor"] if reabierto else None,
            "reabiertoPorNombre": reabierto["reabiertoPorNombre"] if reabierto else None,
        }
        if v and v["runId"] == corrida and v["eventKind"] == _VERIFICA:
            resultado[doc] = {"estado": VERIFICADO if v["requested"] or tipo is not None or otro_formato else VERIFICADO_SIN_SOLICITUD, "pendientes": len(abiertos),
                              "verificadoEn": momento(v["verifiedAt"]), "verificadoPor": v["verifiedBy"], "verificadoPorNombre": v["nombre"], "porCorrecciones": False,
                              "solicitados": solicitados, **motivo, **reapertura}
        elif abiertos or (tipo is not None and tipo["pendiente"]) or (formato is not None and formato["pendiente"]):
            resultado[doc] = {"estado": REQUIERE, "pendientes": len(abiertos), "verificadoEn": None, "verificadoPor": None, "verificadoPorNombre": None, "porCorrecciones": False,
                              "solicitados": solicitados, **motivo, **reapertura}
        elif resueltos:
            # Pedía revisión y alguien resolvió TODO lo que la pedía, corrigiendo, con «Está bien» o confirmando el tipo: también está revisado (HU 3:
            # «resolví todos los campos en duda → Revisado»). Quién y cuándo: lo último que se resolvió.
            ultimo = max(resueltos, key=lambda r: r["en"])
            revisores.add(ultimo["por"])
            resultado[doc] = {"estado": VERIFICADO, "pendientes": 0, "verificadoEn": momento(ultimo["en"]), "verificadoPor": ultimo["por"],
                              "verificadoPorNombre": None, "porCorrecciones": True, "solicitados": solicitados, **motivo, **reapertura}
        else:
            resultado[doc] = {"estado": SIN_PENDIENTES, "pendientes": 0, "verificadoEn": None, "verificadoPor": None, "verificadoPorNombre": None, "porCorrecciones": False,
                              "solicitados": 0, **motivo, **reapertura}
    if revisores:
        lista = sorted(revisores)
        cur.execute(f"SELECT u.guid, {_nombre_sql('u')} AS nombre FROM nexus.users u WHERE u.guid IN ({', '.join('?' * len(lista))})", *lista)
        nombres = {str(f[0]).lower(): f[1] for f in cur.fetchall()}
        for r in resultado.values():
            if r["porCorrecciones"]:
                r["verificadoPorNombre"] = nombres.get(str(r["verificadoPor"]).lower())
    faltan = [d for d in ids if d not in resultado]
    return resultado | _sin_leer(tablas, cur, tenant, faltan)


def _sin_leer(tablas, cur, tenant: str, ids: list[str]) -> dict[str, dict]:
    """De los documentos SIN datos vigentes, los que ya se intentaron procesar: «No se pudo leer», con el motivo que dejó el último intento. Primero los que
    tienen una extracción; de los demás, los que ni siquiera se pudieron clasificar (NEX-664, 0039). Una clasificación que sí terminó, aunque dijera
    «ninguno», quiere decir que el archivo se lee: la falla de antes o de después ya no cuenta."""
    if not ids:
        return {}
    cur.execute(
        "SELECT d.publicId, x.status, x.errorDetail FROM nexus.documents d "
        "CROSS APPLY (SELECT TOP (1) r.status, r.errorDetail FROM nexus.extractionRuns r WHERE r.documentId = d.documentId ORDER BY r.runId DESC) x "
        f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(ids))})",
        tenant, *ids,
    )
    resultado = {f["publicId"]: _no_leido(f["errorDetail"] if f["status"] == "error" else None, f["status"]) for f in tablas.filas(cur)}
    faltan = [d for d in ids if d not in resultado]
    if faltan:
        cur.execute(
            "SELECT d.publicId, x.reason FROM nexus.documents d "
            "CROSS APPLY (SELECT TOP (1) f.reason FROM nexus.documentReadFailures f WHERE f.documentId = d.documentId ORDER BY f.failureId DESC) x "
            f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(faltan))}) "
            "AND NOT EXISTS (SELECT 1 FROM nexus.documentClassifications c WHERE c.documentId = d.documentId)",
            tenant, *faltan,
        )
        resultado |= {f["publicId"]: _no_leido(f["reason"], None) for f in tablas.filas(cur)}
    return resultado


def _no_leido(motivo: str | None, extraccion: str | None) -> dict:
    """La `verificacion` de un documento que se intentó procesar y no dejó datos. `extraccion`: el estado de su corrida, o `None` si ni se clasificó."""
    return {"estado": NO_SE_PUDO_LEER, "pendientes": 0, "solicitados": 0, "sinValor": 0, "datoInvalido": 0, "confianzaBaja": 0, "verificadoEn": None, "verificadoPor": None,
            "verificadoPorNombre": None, "porCorrecciones": False, "reabiertoEn": None, "reabiertoPor": None, "reabiertoPorNombre": None,
            "tipoAMano": None, "formato": None, "motivo": motivo, "extraccion": extraccion}


def verificaciones_de(tenant: str, documento_ids: list[str]) -> dict[str, dict]:
    """Para la columna «Verificación» del expediente: por documento, `estado` (`requiere_verificacion`, `verificado`, `verificado_sin_solicitud`
    o `sin_pendientes`), cuántos campos siguen pidiendo revisión (`pendientes`), cuántos la pidieron en esta extracción (`solicitados`, abiertos
    o ya corregidos), el motivo de los que siguen pidiéndola (`sinValor`, `datoInvalido`, `confianzaBaja`; HU 2 de HITL) y, si está verificado, cuándo y quién (`verificadoEn`,
    `verificadoPor`, `verificadoPorNombre`; `porCorrecciones` si quedó verificado porque se corrigió todo lo que pedía revisión, sin «Marcar como
    verificado»). `tipoAMano` (NEX-676): `None`, o que se leyó con un tipo que el clasificador no había dicho: quién lo eligió y cuándo, qué había dicho el
    clasificador, el `motivo` para dudar si lo hay, y quién confirmó que sí es (`pendiente` mientras nadie). `formato` (NEX-677): cómo salió contra los ejemplos de
    referencia del tipo (`_formatos`), `None` si se leyó antes de que se comparara. Un documento sin datos extraídos no aparece.
    Sin base: `{}`."""
    ids = [d for d in documento_ids if isinstance(d, str) and _RE_DOCUMENTO.match(d)]
    if not SQLSERVER_HOST or not ids:
        return {}
    tablas = _tablas()
    resultado: dict[str, dict] = {}
    with tablas.lectura() as cur:
        for i in range(0, len(ids), 500):
            resultado |= _leer_verificacion(tablas, cur, tenant, ids[i : i + 500])
    return resultado


def verificar(tenant: str, documento_id: object, por: str) -> dict:
    """Da por verificado el documento en su extracción VIGENTE: un renglón nuevo en `documentVerifications` con si se pedía verificación y cuántos
    campos la pedían. También cuando lo que pedía revisión era su tipo, elegido a mano (NEX-676), o su formato (NEX-677); el renglón solo cuenta campos. Devuelve el estado como
    queda. Sin extracción vigente: `SinExtraccion`."""
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute("SELECT publicId FROM nexus.documents WHERE documentId = ?", documento)
        publico = cur.fetchone()[0]
        antes = _leer_verificacion(tablas, cur, tenant, [publico]).get(publico)
        if antes is None or antes["estado"] == NO_SE_PUDO_LEER:
            raise SinExtraccion(publico)
        cur.execute("SELECT TOP (1) runId FROM nexus.vEntityFactCurrent WHERE documentId = ?", documento)
        corrida = cur.fetchone()[0]
        # «Pedía verificación» si algún campo de esta extracción la pidió, aunque ya se haya corregido: corregir es atender la petición.
        solicitados = antes["solicitados"]
        cur.execute(
            "INSERT INTO nexus.documentVerifications (documentId, runId, requested, pendingFields, verifiedBy, eventKind) VALUES (?, ?, ?, ?, ?, ?)",
            documento, corrida, 1 if solicitados else 0, solicitados, por, _VERIFICA,
        )
        return _leer_verificacion(tablas, cur, tenant, [publico])[publico]


def confirmar(tenant: str, documento_id: object, ruta: object, por: str) -> dict:
    """«Está bien» (HU 3 de HITL, NEX-620, 0029): una persona dice que el valor VIGENTE de un campo que pide revisión es correcto, sin cambiarlo. Un
    renglón nuevo en `fieldConfirmations` con el valor que tenía; el dato no se toca y NO cuenta como corrección (HU 8). Un campo sin valor también
    se puede confirmar: el documento no lo trae. Devuelve el campo como queda.

    Errores: el documento no es de la organización (`DocumentoNoEncontrado`), el campo no está en la extracción vigente (`CampoNoEncontrado`) o no pide
    revisión (`CampoSinDuda`: lo que no está en duda no se confirma uno por uno; para eso está «Marcar como verificado»)."""
    tablas = _tablas()
    if not isinstance(ruta, str) or not ruta:
        raise CampoNoEncontrado(ruta)
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        # Todos los campos vigentes, no solo el que se confirma: la cuenta del total (NEX-675) se hace con los demás.
        cur.execute(
            "SELECT v.factId, v.runId, v.fieldPath, v.valueNormalized, v.valueExtracted, v.confidence FROM nexus.vEntityFactCurrent v WHERE v.documentId = ?",
            documento,
        )
        vigentes = tablas.filas(cur)
        fila = next((f for f in vigentes if f["fieldPath"] == ruta), None)
        if fila is None:
            raise CampoNoEncontrado(ruta)
        cur.execute(
            "SELECT t.dataJson, r.metadataJson FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId WHERE r.runId = ?",
            fila["runId"],
        )
        tipo_json, meta_json = cur.fetchone() or (None, None)
        umbral = umbrales_de(tipo_json).get(_RE_PRIMERA_LLAVE.split(ruta, 1)[0])
        if _motivo_de_revision(fila, umbral, _alertas_de(meta_json, tipo_json, vigentes).get(ruta)) is None:
            raise CampoSinDuda(ruta)
        cur.execute(
            "INSERT INTO nexus.fieldConfirmations (factId, valueConfirmed, confirmedBy) VALUES (?, ?, ?)",
            fila["factId"], fila["valueNormalized"], por,
        )
    campo = next((c for c in de_documento(tenant, documento_id)["campos"] if c["ruta"] == ruta), None)
    return campo or {}


def reabrir(tenant: str, documento_id: object, por: str) -> dict:
    """«Reabrir» (HU 3 de HITL, NEX-620, 0029): un documento «Revisado» vuelve a lo que digan sus campos —«En duda» si alguno pedía revisión, o si su tipo
    se eligió a mano o su formato no coincide (NEX-676 y 677: el «sí es» de antes también deja de contar)—. Un
    renglón `reabre` en `documentVerifications`, de quien reabre; nada se borra: la verificación, las correcciones y los «Está bien» de antes siguen
    en la base y en el historial, pero dejan de contar como revisados. Los valores corregidos se quedan (son datos). Devuelve el estado como queda.

    Errores: `DocumentoNoEncontrado`; `NoRevisado` si el documento no está «Revisado» (ni con «Marcar como verificado» ni con todos sus campos resueltos)."""
    tablas = _tablas()
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        cur.execute("SELECT publicId FROM nexus.documents WHERE documentId = ?", documento)
        publico = cur.fetchone()[0]
        antes = _leer_verificacion(tablas, cur, tenant, [publico]).get(publico)
        if antes is None or antes["estado"] not in (VERIFICADO, VERIFICADO_SIN_SOLICITUD):
            raise NoRevisado(publico)
        cur.execute("SELECT TOP (1) runId FROM nexus.vEntityFactCurrent WHERE documentId = ?", documento)
        corrida = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO nexus.documentVerifications (documentId, runId, requested, pendingFields, verifiedBy, eventKind) VALUES (?, ?, 0, 0, ?, ?)",
            documento, corrida, por, _REABRE,
        )
        return _leer_verificacion(tablas, cur, tenant, [publico])[publico]


def _historial_revision(tablas, cur, documento: int) -> list[dict]:
    """Lo que ha pasado con la revisión del documento, de lo más reciente a lo más viejo (HU 3 de HITL: «conserva el historial de lo anterior»), de
    todas sus extracciones: verificar, reabrir, cada corrección y cada «Está bien», con quién y cuándo. Una corrección que se conservó al volver a
    extraer (NEX-614) es la misma (misma fecha, persona y valor): sale una vez. Las 100 más recientes.

    NEX-676: también quién le puso el tipo documental a mano (`tipo_elegido`, con el `motivo` para dudar si lo hubo) y quién confirmó el que ya tenía
    (`tipo_confirmado`); `valor` es el nombre del tipo, `None` si ya se borró."""
    eventos: list[dict] = []
    cur.execute(
        "SELECT dv.eventKind, dv.requested, dv.pendingFields, dv.verifiedAt AS en, dv.verifiedBy AS por, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.documentVerifications dv LEFT JOIN nexus.users u ON u.guid = dv.verifiedBy WHERE dv.documentId = ?",
        documento,
    )
    for f in tablas.filas(cur):
        reabre = f["eventKind"] == _REABRE
        eventos.append({"accion": "reabierto" if reabre else "verificado", "en": f["en"], "porNombre": f["nombre"], "campo": None, "valor": None,
                        "motivo": None, "pedia": None if reabre else f["pendingFields"]})
    cur.execute(
        "SELECT f.fieldPath, fc.valueNormalized AS valor, fc.reason, fc.correctedAt AS en, fc.correctedBy AS por, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.fieldCorrections fc JOIN nexus.entityFacts f ON f.factId = fc.factId JOIN nexus.extractionRuns r ON r.runId = f.runId "
        "LEFT JOIN nexus.users u ON u.guid = fc.correctedBy WHERE r.documentId = ?",
        documento,
    )
    vistos: set[tuple] = set()
    for f in tablas.filas(cur):
        llave = (f["fieldPath"], f["valor"], f["en"], f["por"])
        if llave in vistos:
            continue
        vistos.add(llave)
        eventos.append({"accion": CORREGIDO, "en": f["en"], "porNombre": f["nombre"], "campo": f["fieldPath"], "valor": f["valor"], "motivo": f["reason"], "pedia": None})
    cur.execute(
        "SELECT f.fieldPath, fc.valueConfirmed AS valor, fc.confirmedAt AS en, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.fieldConfirmations fc JOIN nexus.entityFacts f ON f.factId = fc.factId JOIN nexus.extractionRuns r ON r.runId = f.runId "
        "LEFT JOIN nexus.users u ON u.guid = fc.confirmedBy WHERE r.documentId = ?",
        documento,
    )
    for f in tablas.filas(cur):
        eventos.append({"accion": ESTA_BIEN, "en": f["en"], "porNombre": f["nombre"], "campo": f["fieldPath"], "valor": f["valor"], "motivo": None, "pedia": None})
    eventos.extend(_tipos_dichos_a_mano(tablas, cur, documento))
    eventos.sort(key=lambda e: e["en"], reverse=True)
    return [{**e, "en": momento(e["en"])} for e in eventos[:100]]


def _tipos_dichos_a_mano(tablas, cur, documento: int) -> list[dict]:
    """Para el historial (NEX-676): cada vez que una persona dijo de qué tipo es el documento. Lo CONFIRMÓ si es el que el documento ya tenía en ese momento (el
    de su última extracción que terminó o, sin ella, el de su clasificación anterior: la misma regla de `tipos_de`); si no, lo ELIGIÓ."""
    from servicios.esquema import normalizar_nombre

    cur.execute(
        "SELECT c.source, c.category, c.reason, c.classifiedAt AS en, t.name AS tipoNombre, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.documentClassifications c LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId "
        "LEFT JOIN nexus.users u ON u.guid = c.classifiedBy WHERE c.documentId = ? ORDER BY c.classificationId",
        documento,
    )
    dichos = tablas.filas(cur)
    if not any(d["source"] == "persona" for d in dichos):
        return []
    cur.execute("SELECT documentTypePublicId, finishedAt FROM nexus.extractionRuns WHERE documentId = ? AND status <> 'error' ORDER BY runId", documento)
    lecturas = [(normalizar_nombre(f[0])[:120], f[1]) for f in cur.fetchall()]
    eventos = []
    for i, d in enumerate(dichos):
        if d["source"] != "persona":
            continue
        leido = next((categoria for categoria, en in reversed(lecturas) if en is not None and en <= d["en"]), None)
        tenia = leido or (dichos[i - 1]["category"] if i else None)
        eventos.append({"accion": TIPO_CONFIRMADO if d["category"] == tenia else TIPO_ELEGIDO, "en": d["en"], "porNombre": d["nombre"], "campo": None,
                        "valor": d["tipoNombre"], "motivo": d["reason"], "pedia": None})
    return eventos

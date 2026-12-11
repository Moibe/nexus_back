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

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from config import SQLSERVER_HOST
from servicios import indice_semantico, transformaciones
from servicios.bloques import es_campo
from servicios.tipos_documentales_comun import momento

logger = logging.getLogger(__name__)

#: Las llaves de la respuesta de una extracción que NO son campos.
_NO_SON_CAMPOS = frozenset({"confianza_promedio", "confianza_minima", "ocr", "_metadata"})
_RE_DOCUMENTO = re.compile(r"^documento-[0-9a-f]{32}$")
_RE_INDICE = re.compile(r"\[(\d+)\]")
_MAX_DETALLE = 1000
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
    with tablas.transaccion() as cur:
        documento = _documento(cur, tenant, documento_id)
        tipo = None
        if categoria:
            cur.execute("SELECT documentTypeId, publicId, name FROM nexus.documentTypes WHERE tenant = ?", tenant)
            tipo = next((f for f in cur.fetchall() if normalizar_nombre(f[1]) == categoria), None)
        cur.execute(
            "INSERT INTO nexus.documentClassifications (documentId, category, documentTypeId, confidence, processorId, classifiedBy) VALUES (?, ?, ?, ?, ?, ?)",
            documento, categoria[:120] if categoria else None, tipo[0] if tipo else None, confianza, procesador_id[:120], por,
        )
    return {"tipoId": tipo[1] if tipo else None, "tipoNombre": tipo[2] if tipo else None, "confianza": confianza}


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
) -> str:
    """Guarda UNA corrida con sus datos, todo o nada, y devuelve su id (`extraccion-…`). Con `error` y sin `resultado` es una corrida fallida.

    El tipo documental tiene que ser de la organización y su procesador el que se usó: así una corrida nunca queda atribuida a un tipo que
    no la produjo."""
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
        cur.execute(
            "INSERT INTO nexus.extractionRuns (publicId, documentId, documentTypeId, documentTypePublicId, documentTypeName, documentTypeRevision, engine, "
            "processorId, processorVersion, status, errorDetail, confidenceAverage, confidenceMinimum, pageCount, metadataJson, startedAt, finishedAt, createdBy) "
            "OUTPUT INSERTED.runId VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            publico, documento, tipo["documentTypeId"], tipo["publicId"], tipo["name"], tipo["revision"], MOTOR_DOCUMENT_AI,
            procesador_id[:120], (version or None) and version[:120], estado, error[:_MAX_DETALLE] if error is not None else None,
            _confianza((resultado or {}).get("confianza_promedio")), _confianza((resultado or {}).get("confianza_minima")),
            paginas if isinstance(paginas, int) and paginas > 0 else None,
            json.dumps(metadata, ensure_ascii=False, default=str) if metadata else None, iniciada, _ahora(), por,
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


def umbrales_de(data_json: str | None) -> dict[str, float]:
    """El «Umbral de confianza» (paso 3) de cada campo de un tipo documental, por el nombre con que el extractor lo devuelve (`esquema.nombres_en_google`,
    el mismo cruce que usan las ejecuciones y las reglas de normalización). Un grupo da el suyo a sus subcampos (la ruta empieza con su nombre). Sin
    umbral, o uno que no es número, el campo no aparece."""
    from servicios.esquema import nombres_en_google

    try:
        campos = (json.loads(data_json) if data_json else {}).get("campos") or []
    except (ValueError, AttributeError):
        return {}
    campos = [c for c in campos if isinstance(c, dict)] if isinstance(campos, list) else []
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
    vacio = {"documento": None, "clasificacion": None, "extraccion": None, "campos": [], "correccionesSinTrasladar": []}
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
            "r.processorVersion, r.status, r.errorDetail, r.confidenceAverage, r.confidenceMinimum, r.pageCount, r.startedAt, r.finishedAt, r.createdBy, "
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
            "b.pageNumber AS zonaPagina, b.bboxX, b.bboxY, b.bboxW, b.bboxH "
            "FROM nexus.vEntityFactCurrent v JOIN nexus.extractionRuns r ON r.runId = v.runId "
            "LEFT JOIN nexus.entityFacts f ON f.factId = v.factId LEFT JOIN nexus.ocrBlocks b ON b.ocrBlockId = f.ocrBlockId "
            "LEFT JOIN nexus.users u ON v.isCorrected = 1 AND u.guid = v.correctedBy "
            "OUTER APPLY (SELECT TOP (1) fc.reason FROM nexus.fieldCorrections fc WHERE v.isCorrected = 1 AND fc.factId = v.factId ORDER BY fc.correctionId DESC) m "
            "WHERE v.documentId = ? ORDER BY v.factId",
            documento,
        )
        campos = tablas.filas(cur)
        correcciones = {"trasladadas": [], "sinTrasladar": []}
        umbrales: dict[str, float] = {}
        if campos:
            cur.execute(
                "SELECT r.metadataJson, t.dataJson FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId WHERE r.runId = ?",
                campos[0]["runId"],
            )
            meta_json, tipo_json = cur.fetchone()
            correcciones = _correcciones_de(meta_json)
            umbrales = umbrales_de(tipo_json)
    trasladadas = {t["ruta"]: t.get("deExtraccion") for t in correcciones["trasladadas"]}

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
                "corridaId": c["corridaId"],
            }
            for c in campos
        ],
        # NEX-614: lo que alguien corrigió a mano en la extracción anterior y NO pasó a la vigente, con su motivo. Para avisarlo.
        "correccionesSinTrasladar": correcciones["sinTrasladar"],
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


def _pide_revision(valor: Any, confianza: Any, umbral: float | None) -> bool:
    """¿Un campo pide revisión? Sin valor, o con confianza menor a su umbral (75 si no tiene). Igual que `revisionDeCampos` del front."""
    if valor is None or valor == "":
        return True
    return confianza is not None and float(confianza) < (umbral if umbral is not None else UMBRAL_POR_OMISION)


def _nombre_sql(alias: str) -> str:
    return f"COALESCE(NULLIF(CONCAT_WS(N' ', NULLIF({alias}.firstName, N''), NULLIF({alias}.lastName, N''), NULLIF({alias}.secondLastName, N'')), N''), {alias}.email)"


def _leer_verificacion(tablas, cur, tenant: str, ids: list[str]) -> dict[str, dict]:
    """El estado de verificación de varios documentos (ids públicos ya validados), con el cursor abierto."""
    if not ids:
        return {}
    marcas = ", ".join("?" * len(ids))
    cur.execute(
        "SELECT d.publicId, v.runId, v.fieldPath, v.valueNormalized, v.valueExtracted, v.confidence, v.isCorrected, v.correctedAt, v.correctedBy "
        f"FROM nexus.vEntityFactCurrent v JOIN nexus.documents d ON d.documentId = v.documentId WHERE d.tenant = ? AND d.publicId IN ({marcas})",
        tenant, *ids,
    )
    campos = tablas.filas(cur)
    if not campos:
        return _sin_leer(tablas, cur, tenant, ids)
    corridas = sorted({c["runId"] for c in campos})
    cur.execute(
        "SELECT r.runId, t.dataJson FROM nexus.extractionRuns r LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId "
        f"WHERE r.runId IN ({', '.join('?' * len(corridas))})",
        *corridas,
    )
    umbrales = {fila[0]: umbrales_de(fila[1]) for fila in cur.fetchall()}
    cur.execute(
        "SELECT d.publicId, x.runId, x.requested, x.verifiedAt, x.verifiedBy, x.nombre FROM nexus.documents d "
        "CROSS APPLY (SELECT TOP (1) dv.runId, dv.requested, dv.verifiedAt, dv.verifiedBy, " + _nombre_sql("u") + " AS nombre "
        "FROM nexus.documentVerifications dv LEFT JOIN nexus.users u ON u.guid = dv.verifiedBy WHERE dv.documentId = d.documentId ORDER BY dv.verificationId DESC) x "
        f"WHERE d.tenant = ? AND d.publicId IN ({marcas})",
        tenant, *ids,
    )
    verificaciones = {f["publicId"]: f for f in tablas.filas(cur)}

    por_documento: dict[str, list[dict]] = {}
    for c in campos:
        por_documento.setdefault(c["publicId"], []).append(c)
    resultado: dict[str, dict] = {}
    correctores: set[str] = set()
    for doc, suyos in por_documento.items():
        corrida = suyos[0]["runId"]
        u = umbrales.get(corrida, {})
        umbral = lambda c: u.get(_RE_PRIMERA_LLAVE.split(c["fieldPath"], 1)[0])  # noqa: E731
        abiertos = [c for c in suyos if not c["isCorrected"] and _pide_revision(c["valueNormalized"], c["confidence"], umbral(c))]
        resueltos = [c for c in suyos if c["isCorrected"] and _pide_revision(c["valueExtracted"], c["confidence"], umbral(c))]
        v = verificaciones.get(doc)
        # Cuántos campos pidieron revisión en esta extracción: los que la siguen pidiendo y los que ya se corrigieron.
        solicitados = len(abiertos) + len(resueltos)
        # El MOTIVO de lo abierto (HU 2 de HITL, NEX-619): cuántos vinieron sin valor y cuántos con confianza menor a su umbral.
        sin_valor = sum(1 for c in abiertos if c["valueNormalized"] is None or c["valueNormalized"] == "")
        motivo = {"sinValor": sin_valor, "confianzaBaja": len(abiertos) - sin_valor}
        if v and v["runId"] == corrida:
            resultado[doc] = {"estado": VERIFICADO if v["requested"] else VERIFICADO_SIN_SOLICITUD, "pendientes": len(abiertos),
                              "verificadoEn": momento(v["verifiedAt"]), "verificadoPor": v["verifiedBy"], "verificadoPorNombre": v["nombre"], "porCorrecciones": False, "solicitados": solicitados, **motivo}
        elif abiertos:
            resultado[doc] = {"estado": REQUIERE, "pendientes": len(abiertos), "verificadoEn": None, "verificadoPor": None, "verificadoPorNombre": None, "porCorrecciones": False, "solicitados": solicitados, **motivo}
        elif resueltos:
            # Pedía revisión y alguien corrigió TODO lo que la pedía: también está verificado (HU 3: «resolví todos los campos en duda → Revisado»).
            ultimo = max(resueltos, key=lambda c: c["correctedAt"])
            correctores.add(ultimo["correctedBy"])
            resultado[doc] = {"estado": VERIFICADO, "pendientes": 0, "verificadoEn": momento(ultimo["correctedAt"]), "verificadoPor": ultimo["correctedBy"],
                              "verificadoPorNombre": None, "porCorrecciones": True, "solicitados": solicitados, **motivo}
        else:
            resultado[doc] = {"estado": SIN_PENDIENTES, "pendientes": 0, "verificadoEn": None, "verificadoPor": None, "verificadoPorNombre": None, "porCorrecciones": False, "solicitados": 0, **motivo}
    if correctores:
        lista = sorted(correctores)
        cur.execute(f"SELECT u.guid, {_nombre_sql('u')} AS nombre FROM nexus.users u WHERE u.guid IN ({', '.join('?' * len(lista))})", *lista)
        nombres = {str(f[0]).lower(): f[1] for f in cur.fetchall()}
        for r in resultado.values():
            if r["porCorrecciones"]:
                r["verificadoPorNombre"] = nombres.get(str(r["verificadoPor"]).lower())
    faltan = [d for d in ids if d not in resultado]
    return resultado | _sin_leer(tablas, cur, tenant, faltan)


def _sin_leer(tablas, cur, tenant: str, ids: list[str]) -> dict[str, dict]:
    """De los documentos SIN datos vigentes, los que ya se intentaron extraer: «No se pudo leer», con el motivo que dejó el último intento."""
    if not ids:
        return {}
    cur.execute(
        "SELECT d.publicId, x.status, x.errorDetail FROM nexus.documents d "
        "CROSS APPLY (SELECT TOP (1) r.status, r.errorDetail FROM nexus.extractionRuns r WHERE r.documentId = d.documentId ORDER BY r.runId DESC) x "
        f"WHERE d.tenant = ? AND d.publicId IN ({', '.join('?' * len(ids))})",
        tenant, *ids,
    )
    return {
        f["publicId"]: {"estado": NO_SE_PUDO_LEER, "pendientes": 0, "solicitados": 0, "sinValor": 0, "confianzaBaja": 0, "verificadoEn": None, "verificadoPor": None, "verificadoPorNombre": None,
                        "porCorrecciones": False, "motivo": f["errorDetail"] if f["status"] == "error" else None, "extraccion": f["status"]}
        for f in tablas.filas(cur)
    }


def verificaciones_de(tenant: str, documento_ids: list[str]) -> dict[str, dict]:
    """Para la columna «Verificación» del expediente: por documento, `estado` (`requiere_verificacion`, `verificado`, `verificado_sin_solicitud`
    o `sin_pendientes`), cuántos campos siguen pidiendo revisión (`pendientes`), cuántos la pidieron en esta extracción (`solicitados`, abiertos
    o ya corregidos), el motivo de los que siguen pidiéndola (`sinValor`, `confianzaBaja`; HU 2 de HITL) y, si está verificado, cuándo y quién (`verificadoEn`,
    `verificadoPor`, `verificadoPorNombre`; `porCorrecciones` si quedó verificado porque se corrigió todo lo que pedía revisión, sin «Marcar como
    verificado»). Un documento sin datos extraídos no aparece. Sin base: `{}`."""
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
    campos la pedían. Devuelve el estado como queda. Sin extracción vigente: `SinExtraccion`."""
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
            "INSERT INTO nexus.documentVerifications (documentId, runId, requested, pendingFields, verifiedBy) VALUES (?, ?, ?, ?, ?)",
            documento, corrida, 1 if solicitados else 0, solicitados, por,
        )
        return _leer_verificacion(tablas, cur, tenant, [publico])[publico]

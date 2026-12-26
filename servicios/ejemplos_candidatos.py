"""Ejemplos CANDIDATOS: aprender de las correcciones (HU 8 de HITL, NEX-625, migración `0035`; conserva el texto de HU-074, NEX-504).

Un documento que una persona ya revisó en su expediente —corrigió valores, les dijo «Está bien» o le cambió el tipo documental— es justo el
material que sirve de ejemplo para su tipo, y ya está en el sistema con sus valores validados: no hay por qué volver a cargarlo y etiquetarlo a
mano en Configuración. Aquí:

1. **Registrar** (`registrar`): desde el documento, quien organiza lo deja como ejemplo CANDIDATO de su tipo. Se guarda una FOTO: el archivo, la
   revisión del tipo y cada campo vigente con su valor validado, lo que la extracción había leído y cómo se revisó. Queda quién y cuándo.
2. **Nada cambia** mientras es candidato: ni la medición ni la extracción lo leen (HU-074 CA-3).
3. **Activar** (`activar`): quien administra el tipo lo convierte en un documento de ejemplo más, con el mismo mecanismo de los demás: el
   navegador lo agrega a `documentosEjemplo` del tipo (como al subir uno) y aquí sus valores quedan como las ETIQUETAS de ese ejemplo
   (`exampleLabels`, las mismas que usa la medición). O lo **descarta** (`descartar`).

## Qué es una corrección y qué no

Cada campo de la foto lleva `origen`, con las mismas palabras que las etiquetas de un ejemplo: `corregido` (una persona cambió el valor),
`confirmado` (el valor quedó como se leyó) o `ausente` (no tiene valor). Un «Está bien» NO es una corrección —el valor no cambió—: se anota
aparte (`revisado: "esta_bien"`) y cuenta en `confirmados`, no en `corregidos` (criterio 3 de la historia).

`reclasificado`: la última palabra sobre el tipo del documento la dijo una persona y es OTRO tipo que el que había dicho el clasificador (o el
clasificador no reconocía ninguno). Confirmar el tipo que el clasificador proponía tampoco es una corrección. El candidato es SIEMPRE del tipo
con el que están extraídos sus datos vigentes: el elegido, una vez que se volvió a leer con él (criterio 2).

## Cuándo NO se puede (HU-074 CA-5), con su motivo

`generico` (se aceptó como genérico), `sin_tipo` (el clasificador no reconoció tipo), `no_se_pudo_leer`, `sin_datos` (aún no se extrae),
`tipo_borrado`, `otro_tipo` (se le cambió el tipo y aún no se lee con el nuevo), `pendientes` (le quedan campos, o su tipo elegido a mano, por revisar), `formato` y
`sin_campos` (nada de lo extraído es hoy un campo del tipo). Y dos que no son bloqueos sino estados: `registrado` (ya es candidato) y
`ya_es_ejemplo` (ya se activó).
"""

import json
import logging
import uuid
from typing import Any

import pyodbc

from config import SQLSERVER_HOST
from db import tablas
from servicios import almacen, datos_extraidos
from servicios import ejemplos_etiquetados as etiquetado
from servicios import tipos_documentales as registro_tipos
from servicios.tipos_documentales_comun import momento

logger = logging.getLogger(__name__)

CANDIDATO, ACTIVADO, DESCARTADO = "candidato", "activado", "descartado"


class Bloqueado(Exception):
    """El documento no se puede registrar como ejemplo candidato. `codigo` dice la condición y `str(exc)` se puede mostrar."""

    def __init__(self, codigo: str, mensaje: str) -> None:
        super().__init__(mensaje)
        self.codigo = codigo


class NoEncontrado(LookupError):
    """El tipo o el candidato no existe en esa organización. `str(exc)` se puede mostrar."""


class Invalido(ValueError):
    """Lo que se pidió no se puede hacer así. `str(exc)` se puede mostrar."""


def _bloqueo(codigo: str, mensaje: str) -> dict[str, str]:
    return {"codigo": codigo, "mensaje": mensaje}


def _caja(zona: dict | None) -> tuple[int | None, list[int] | None]:
    """La zona de un dato (`{pagina, x, y, ancho, alto}` en fracciones) como la caja de una etiqueta: `[ymin, xmin, ymax, xmax]` de 0 a 1000."""
    if not zona:
        return None, None
    y, x = float(zona["y"]), float(zona["x"])
    caja = [round(max(0.0, min(1.0, v)) * 1000) for v in (y, x, y + float(zona["alto"]), x + float(zona["ancho"]))]
    if caja[2] <= caja[0] or caja[3] <= caja[1]:
        return None, None
    return int(zona["pagina"]), caja


def foto_de_campos(campos: list[dict[str, Any]], info: dict[str, dict]) -> list[dict[str, Any]]:
    """Los campos vigentes de un documento como la foto del candidato: `[{ruta, valor, pagina, caja, origen, extraido, revisado, pidio}]`.

    Solo entran los que HOY son un campo del tipo (`info`, de `ejemplos_etiquetados.definicion`) y que servirían de etiqueta tal cual
    (`validar_campos`): así activar el candidato no puede fallar por un valor que la etiqueta no admite."""
    foto: list[dict[str, Any]] = []
    vistas: set[str] = set()
    for c in campos:
        ruta = c.get("ruta")
        if not isinstance(ruta, str) or ruta in vistas or not etiquetado.vigente(ruta, info):
            continue
        valor = c.get("valor")
        valor = valor.strip() or None if isinstance(valor, str) else None
        pagina, caja = _caja(c.get("zona"))
        if pagina is None and isinstance(c.get("pagina"), int) and 1 <= c["pagina"] <= 10000:
            pagina = c["pagina"]
        origen = "corregido" if c.get("corregido") and valor is not None else ("ausente" if valor is None else "confirmado")
        etiqueta = {"ruta": ruta, "valor": valor, "pagina": pagina, "caja": caja, "origen": origen}
        try:
            limpia = etiquetado.validar_campos([etiqueta], info)[0]
        except etiquetado.Invalido:
            continue
        vistas.add(ruta)
        extraido = c.get("valorExtraido")
        revision = c.get("revision") or {}
        foto.append({
            **limpia,
            # Lo que había leído la extracción (para enseñar «leyó X → quedó Y») y cómo se revisó: corregido, «Está bien» o nadie lo tocó.
            "extraido": extraido.strip() or None if isinstance(extraido, str) else None,
            "revisado": revision.get("como") if revision.get("como") in (datos_extraidos.CORREGIDO, datos_extraidos.ESTA_BIEN) else None,
            "pidio": c.get("pideRevision"),
        })
    return foto


def contar(foto: list[dict[str, Any]]) -> dict[str, int]:
    """Cuántos campos trae la foto, cuántos se CORRIGIERON y cuántos solo se confirmaron con «Está bien» (que no son correcciones)."""
    return {
        "campos": len(foto),
        "corregidos": sum(1 for c in foto if c["origen"] == "corregido"),
        "confirmados": sum(1 for c in foto if c["origen"] != "corregido" and c.get("revisado") == datos_extraidos.ESTA_BIEN),
    }


def _reclasificacion(cur, documento: int) -> tuple[bool, str | None]:
    """`(reclasificado, tipo que decía el clasificador)`: la última clasificación es de una persona y eligió OTRO tipo que el último que dijo el
    clasificador (o el clasificador no reconocía ninguno). Si el clasificador nunca opinó (el documento se leyó eligiendo el tipo a mano), lo
    que había antes es el tipo con que ya estaba leído cuando la persona habló por primera vez."""
    cur.execute(
        "SELECT c.source, c.documentTypeId, t.name, c.classifiedAt FROM nexus.documentClassifications c "
        "LEFT JOIN nexus.documentTypes t ON t.documentTypeId = c.documentTypeId WHERE c.documentId = ? ORDER BY c.classificationId DESC",
        documento,
    )
    filas = cur.fetchall()
    if not filas or filas[0][0] != "persona" or filas[0][1] is None:
        return False, None
    del_modelo = next((f for f in filas[1:] if f[0] != "persona"), None)
    if del_modelo is not None:
        return (False, None) if del_modelo[1] == filas[0][1] else (True, del_modelo[2])
    cur.execute(
        "SELECT TOP (1) r.documentTypeId, COALESCE(t.name, r.documentTypeName) FROM nexus.extractionRuns r "
        "LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId "
        "WHERE r.documentId = ? AND r.status <> 'error' AND r.finishedAt < ? ORDER BY r.runId DESC",
        documento, filas[-1][3],
    )
    antes = cur.fetchone()
    if antes is not None and antes[0] == filas[0][1]:
        return False, None
    return True, (antes[1] if antes is not None else None)


_COLUMNAS = (
    "k.candidateId, k.publicId, k.documentTypeId, k.statusCode, k.exampleId, k.sha256, k.relativePath, k.mime, k.originalName, k.sizeBytes, "
    "k.documentTypeRevision, k.labelsJson, k.correctedCount, k.confirmedCount, k.reclassified, k.reclassifiedFrom, k.createdAt, k.createdBy, "
    "k.resolvedAt, k.resolvedBy"
)


def _evaluar(tenant: str, documento_id: object) -> dict[str, Any]:
    """Todo lo que hace falta para decidir si un documento puede ser ejemplo candidato, y la foto con que se registraría."""
    if not SQLSERVER_HOST:
        raise datos_extraidos.SinBase("Los ejemplos candidatos solo viven en SQL.")
    datos = datos_extraidos.de_documento(tenant, documento_id)
    archivo = datos["documento"]
    campos = datos["campos"]
    verificacion = datos["verificacion"] or {}
    resultado: dict[str, Any] = {
        "archivo": archivo, "documento": None, "tipo": None, "tipoLlave": None, "revision": None, "corrida": None, "foto": [],
        "resumen": {"campos": 0, "corregidos": 0, "confirmados": 0, "reclasificado": False, "antes": None}, "candidato": None, "viejo": None, "bloqueo": None,
    }
    with tablas.lectura() as cur:
        cur.execute("SELECT documentId, sha256, sizeBytes FROM nexus.documents WHERE publicId = ? AND tenant = ?", archivo["id"], tenant)
        doc = tablas.una(cur)
        resultado["documento"] = doc
        cur.execute("SELECT TOP (1) acceptedAt FROM nexus.genericExtractions WHERE documentId = ? ORDER BY genericId DESC", doc["documentId"])
        generico = cur.fetchone()
        reclasificado, antes = _reclasificacion(cur, doc["documentId"])
        resultado["resumen"] |= {"reclasificado": reclasificado, "antes": antes}
        if not campos:
            clasificacion = datos["clasificacion"]
            if generico is not None and generico[0] is not None:
                resultado["bloqueo"] = _bloqueo("generico", "Se aceptó como genérico: no es de ningún tipo documental.")
            elif not clasificacion or not clasificacion["tipoDocumental"]:
                resultado["bloqueo"] = _bloqueo("sin_tipo", "No tiene un tipo documental reconocido.")
            elif verificacion.get("estado") == datos_extraidos.NO_SE_PUDO_LEER:
                resultado["bloqueo"] = _bloqueo("no_se_pudo_leer", "No se pudo leer: no tiene datos que conservar.")
            else:
                resultado["bloqueo"] = _bloqueo("sin_datos", "Todavía no tiene datos extraídos.")
            return resultado
        # El tipo del candidato es el de la extracción VIGENTE: con ese se leyeron los valores que se van a conservar.
        cur.execute(
            "SELECT r.publicId, r.documentTypeId, t.publicId AS tipoId, t.name AS tipoNombre FROM nexus.extractionRuns r "
            "LEFT JOIN nexus.documentTypes t ON t.documentTypeId = r.documentTypeId AND t.tenant = ? WHERE r.publicId = ? AND r.documentId = ?",
            tenant, campos[0]["corridaId"], doc["documentId"],
        )
        corrida = tablas.una(cur)
        if not corrida or not corrida["tipoId"]:
            resultado["bloqueo"] = _bloqueo("tipo_borrado", "Su tipo documental ya no existe.")
            return resultado
        resultado |= {"corrida": corrida["publicId"], "tipoLlave": int(corrida["documentTypeId"]), "tipo": {"id": corrida["tipoId"], "nombre": corrida["tipoNombre"]}}
        cur.execute(
            f"SELECT {_COLUMNAS}, {datos_extraidos._nombre_sql('u')} AS registradoPorNombre FROM nexus.exampleCandidates k "
            "LEFT JOIN nexus.users u ON u.guid = k.createdBy "
            "WHERE k.documentTypeId = ? AND k.documentId = ? AND k.statusCode IN ('candidato', 'activado') ORDER BY k.candidateId DESC",
            corrida["documentTypeId"], doc["documentId"],
        )
        vivo = tablas.una(cur)
    tipo = registro_tipos.obtener(tenant, corrida["tipoId"])
    if not tipo:
        resultado["bloqueo"] = _bloqueo("tipo_borrado", "Su tipo documental ya no existe.")
        return resultado
    resultado["revision"] = int(tipo["revision"])
    _, info = etiquetado.definicion(tipo["datos"])
    foto = foto_de_campos(campos, info)
    resultado["foto"] = foto
    resultado["resumen"] |= contar(foto)
    nombre = corrida["tipoNombre"]
    if vivo is not None:
        if vivo["statusCode"] == ACTIVADO and vivo["exampleId"] not in set(etiquetado._ids_de_ejemplos(tipo["datos"])):
            # Se activó y después alguien quitó ese documento de ejemplo del tipo: ya no es ejemplo, se puede registrar otra vez.
            resultado["viejo"] = int(vivo["candidateId"])
        else:
            resultado["candidato"] = vivo
            resultado["bloqueo"] = (
                _bloqueo("registrado", f"Ya está registrado como ejemplo candidato de «{nombre}».") if vivo["statusCode"] == CANDIDATO
                else _bloqueo("ya_es_ejemplo", f"Ya es un documento de ejemplo de «{nombre}».")
            )
            return resultado
    clasificacion = datos["clasificacion"]
    elegido = (clasificacion or {}).get("tipoDocumental")
    if elegido and elegido["id"] != corrida["tipoId"]:
        resultado["bloqueo"] = _bloqueo("otro_tipo", f"Se le cambió el tipo documental a «{elegido['nombre']}» y todavía no se ha leído con ese tipo.")
    elif verificacion.get("estado") == datos_extraidos.REQUIERE:
        n = int(verificacion.get("pendientes") or 0)
        faltan = [f"tiene {n} {'campo' if n == 1 else 'campos'} por revisar"] if n else []
        if (verificacion.get("tipoAMano") or {}).get("pendiente"):
            # NEX-676: el tipo se eligió a mano y nadie ha confirmado que sí es: puede no ser un ejemplo de ese tipo.
            faltan.append(f"falta confirmar que es «{nombre}» (el tipo se eligió a mano)")
        elif (verificacion.get("formato") or {}).get("pendiente"):
            # NEX-677: no se parece a los ejemplos que el tipo ya tiene: antes de volverlo uno, alguien confirma que sí es.
            faltan.append(f"falta confirmar que es «{nombre}» (su formato no coincide con los ejemplos)")
        resultado["bloqueo"] = _bloqueo("pendientes", f"Todavía {' y '.join(faltan)}.")
    elif archivo["mime"] not in etiquetado.MIMES:
        resultado["bloqueo"] = _bloqueo("formato", "Su formato no sirve como documento de ejemplo.")
    elif not foto:
        resultado["bloqueo"] = _bloqueo("sin_campos", f"Ninguno de sus datos es hoy un campo de «{nombre}».")
    return resultado


def _publica_candidato(f: dict | None, tipo: dict | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {
        "id": f["publicId"],
        "estado": f["statusCode"],
        "tipoDocumental": tipo,
        "registradoEn": momento(f["createdAt"]),
        "registradoPor": f["createdBy"],
        "registradoPorNombre": f.get("registradoPorNombre"),
        "corregidos": int(f["correctedCount"]),
        "confirmados": int(f["confirmedCount"]),
        "reclasificado": bool(f["reclassified"]),
        "ejemplo": f["exampleId"],
    }


def _situacion(e: dict[str, Any]) -> dict[str, Any]:
    return {
        "puede": e["bloqueo"] is None,
        "bloqueo": e["bloqueo"],
        "tipoDocumental": e["tipo"],
        "resumen": e["resumen"],
        "candidato": _publica_candidato(e["candidato"], e["tipo"]),
    }


def situacion(tenant: str, documento_id: object) -> dict[str, Any]:
    """¿Este documento puede registrarse como ejemplo candidato? `{puede, bloqueo: {codigo, mensaje} | null, tipoDocumental, resumen: {campos,
    corregidos, confirmados, reclasificado, antes}, candidato}`. `candidato` es el que ya tiene con su tipo de hoy (esperando o activado).
    `DocumentoNoEncontrado` si no es de la organización; `SinBase` sin SQL."""
    return _situacion(_evaluar(tenant, documento_id))


def registrar(tenant: str, documento_id: object, por: str) -> dict[str, Any]:
    """Registra el documento como ejemplo candidato de su tipo. Devuelve la situación como queda. `Bloqueado` si no se puede (con el motivo)."""
    e = _evaluar(tenant, documento_id)
    if e["bloqueo"] is not None:
        raise Bloqueado(e["bloqueo"]["codigo"], e["bloqueo"]["mensaje"])
    archivo, doc, resumen = e["archivo"], e["documento"], e["resumen"]
    publico = "candidato-" + uuid.uuid4().hex
    try:
        with tablas.transaccion() as cur:
            if e["viejo"] is not None:
                cur.execute(
                    "UPDATE nexus.exampleCandidates SET statusCode = 'descartado', exampleId = NULL, resolvedAt = sysutcdatetime(), resolvedBy = ? "
                    "WHERE candidateId = ? AND statusCode = 'activado'",
                    por, e["viejo"],
                )
            cur.execute(
                "INSERT INTO nexus.exampleCandidates (publicId, tenant, documentTypeId, documentId, extractionPublicId, sha256, relativePath, mime, "
                "originalName, sizeBytes, documentTypeRevision, labelsJson, correctedCount, confirmedCount, reclassified, reclassifiedFrom, createdBy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                publico, tenant, e["tipoLlave"], doc["documentId"], e["corrida"], doc["sha256"], archivo["rutaRelativa"], archivo["mime"],
                archivo["nombre"][:400], int(doc["sizeBytes"]), e["revision"], json.dumps({"campos": e["foto"]}, ensure_ascii=False),
                resumen["corregidos"], resumen["confirmados"], 1 if resumen["reclasificado"] else 0, (resumen["antes"] or None) and resumen["antes"][:200], por,
            )
    except pyodbc.IntegrityError as exc:
        # Dos personas a la vez: el índice único de «un candidato vivo por documento y tipo» deja pasar a una.
        raise Bloqueado("registrado", f"Ya está registrado como ejemplo candidato de «{e['tipo']['nombre']}».") from exc
    return situacion(tenant, documento_id)


def _tipo(tenant: str, tipo_id: str) -> dict:
    tipo = registro_tipos.obtener(tenant, tipo_id) if isinstance(tipo_id, str) else None
    if not tipo:
        raise NoEncontrado("Ese tipo documental no existe.")
    return tipo


def de_tipo(tenant: str, tipo_id: str) -> dict[str, Any]:
    """Los candidatos que ESPERAN en un tipo documental, del más reciente al más viejo. Cada uno con su documento de origen (y el expediente donde
    está, si sigue en alguno), quién lo registró y cuándo, y sus campos con rótulo, valor validado, lo que se había leído y cómo se revisó.
    `vigente` dice si la ruta sigue siendo un campo del tipo de hoy (lo que ya no lo es no se vuelve etiqueta al activar)."""
    tipo = _tipo(tenant, tipo_id)
    _, info = etiquetado.definicion(tipo["datos"])
    if not SQLSERVER_HOST:
        return {"candidatos": []}
    with tablas.lectura() as cur:
        cur.execute(
            f"SELECT {_COLUMNAS}, d.publicId AS documentoId, {datos_extraidos._nombre_sql('u')} AS registradoPorNombre, x.expedienteId, x.expedienteNombre "
            "FROM nexus.exampleCandidates k JOIN nexus.documentTypes t ON t.documentTypeId = k.documentTypeId "
            "JOIN nexus.documents d ON d.documentId = k.documentId LEFT JOIN nexus.users u ON u.guid = k.createdBy "
            "OUTER APPLY (SELECT TOP (1) c.publicId AS expedienteId, c.name AS expedienteNombre FROM nexus.caseDocuments cd "
            "JOIN nexus.cases c ON c.caseId = cd.caseId WHERE cd.documentId = k.documentId ORDER BY cd.caseDocumentId DESC) x "
            "WHERE t.publicId = ? AND t.tenant = ? AND k.tenant = ? AND k.statusCode = 'candidato' ORDER BY k.candidateId DESC",
            tipo_id, tenant, tenant,
        )
        filas = tablas.filas(cur)
    candidatos = []
    for f in filas:
        campos = []
        for c in json.loads(f["labelsJson"]).get("campos", []):
            ruta = c.get("ruta", "")
            campos.append({**c, "etiqueta": etiquetado.etiqueta_de(ruta, info), "vigente": etiquetado.vigente(ruta, info)})
        candidatos.append({
            **_publica_candidato(f, {"id": tipo_id, "nombre": (tipo["datos"] or {}).get("nombre")}),
            "antes": f["reclassifiedFrom"],
            "revisionDelTipo": int(f["documentTypeRevision"]),
            "documento": {"id": f["documentoId"], "nombre": f["originalName"], "mime": f["mime"], "rutaRelativa": f["relativePath"],
                          "sha256": f["sha256"], "tamanoBytes": int(f["sizeBytes"])},
            "expediente": f["expedienteId"] and {"id": f["expedienteId"], "nombre": f["expedienteNombre"]},
            "campos": campos,
        })
    return {"candidatos": candidatos}


def pendientes(tenant: str) -> dict[str, int]:
    """Cuántos candidatos esperan en cada tipo documental de la organización: `{tipoId: n}` (solo los tipos con alguno). Sin base: `{}`."""
    if not SQLSERVER_HOST:
        return {}
    with tablas.lectura() as cur:
        cur.execute(
            "SELECT t.publicId, count(*) FROM nexus.exampleCandidates k JOIN nexus.documentTypes t ON t.documentTypeId = k.documentTypeId "
            "WHERE k.tenant = ? AND t.tenant = ? AND k.statusCode = 'candidato' GROUP BY t.publicId",
            tenant, tenant,
        )
        return {f[0]: int(f[1]) for f in cur.fetchall()}


def _candidato(cur, tenant: str, tipo_id: str, candidato_id: object) -> dict:
    if not isinstance(candidato_id, str) or not candidato_id.startswith("candidato-") or len(candidato_id) != 42:
        raise NoEncontrado("Ese ejemplo candidato no existe.")
    cur.execute(
        f"SELECT {_COLUMNAS}, d.publicId AS documentoId FROM nexus.exampleCandidates k WITH (UPDLOCK, HOLDLOCK) "
        "JOIN nexus.documentTypes t ON t.documentTypeId = k.documentTypeId JOIN nexus.documents d ON d.documentId = k.documentId "
        "WHERE k.publicId = ? AND k.tenant = ? AND t.publicId = ? AND t.tenant = ?",
        candidato_id, tenant, tipo_id, tenant,
    )
    f = tablas.una(cur)
    if not f:
        raise NoEncontrado("Ese ejemplo candidato no existe.")
    if f["statusCode"] != CANDIDATO:
        raise Invalido("Ese ejemplo candidato ya se activó." if f["statusCode"] == ACTIVADO else "Ese ejemplo candidato ya se descartó.")
    return f


def activar(tenant: str, tipo_id: str, candidato_id: str, ejemplo_id: str, por: str) -> dict[str, Any]:
    """Activa un candidato: sus valores quedan como las ETIQUETAS del documento de ejemplo `ejemplo_id`, que el navegador ya agregó al tipo
    con el mismo archivo. Solo entran los campos que siguen siendo del tipo de hoy. Devuelve `{id, estado, ejemplo, documentoId, etiquetas}`.

    `Invalido`: el documento de ejemplo no es el archivo del candidato, ya tiene etiquetas (ya era un ejemplo etiquetado), o ningún campo del
    candidato es hoy del tipo."""
    tipo = _tipo(tenant, tipo_id)
    datos = tipo["datos"]
    ej = etiquetado.ejemplo(tenant, datos, ejemplo_id)
    _, info = etiquetado.definicion(datos)
    if not almacen.existe(ej["ruta"]):
        raise etiquetado.NoEncontrado("El documento de ejemplo no se encontró en el almacén.")
    with tablas.transaccion() as cur:
        f = _candidato(cur, tenant, tipo_id, candidato_id)
        if ej["sha256"] != f["sha256"]:
            raise Invalido("Ese documento de ejemplo no es el archivo del candidato.")
        guardadas = [c for c in json.loads(f["labelsJson"]).get("campos", []) if etiquetado.vigente(c.get("ruta", ""), info)]
        if not guardadas:
            raise Invalido("Ninguno de los campos del candidato es hoy un campo de este tipo documental.")
        limpias = etiquetado.validar_campos([{k: c.get(k) for k in ("ruta", "valor", "pagina", "caja", "origen")} for c in guardadas], info)
        cur.execute(
            "SELECT 1 FROM nexus.exampleLabels WITH (UPDLOCK, HOLDLOCK) WHERE documentTypeId = ? AND exampleId = ?", f["documentTypeId"], ejemplo_id
        )
        if cur.fetchone() is not None:
            raise Invalido("Ese documento ya es un ejemplo etiquetado de este tipo documental: descarta el candidato.")
        cur.execute(
            "INSERT INTO nexus.exampleLabels (tenant, documentTypeId, exampleId, sha256, relativePath, mime, originalName, documentTypeRevision, "
            "labelsJson, createdBy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            tenant, f["documentTypeId"], ejemplo_id, ej["sha256"], ej["ruta"], ej["mime"], ej["nombre"] or f["originalName"], tipo["revision"],
            json.dumps({"campos": limpias}, ensure_ascii=False), por,
        )
        cur.execute(
            "UPDATE nexus.exampleCandidates SET statusCode = 'activado', exampleId = ?, resolvedAt = sysutcdatetime(), resolvedBy = ? WHERE candidateId = ?",
            ejemplo_id, por, f["candidateId"],
        )
    return {"id": candidato_id, "estado": ACTIVADO, "ejemplo": ejemplo_id, "documentoId": f["documentoId"], "etiquetas": len(limpias)}


def descartar(tenant: str, tipo_id: str, candidato_id: str, por: str) -> dict[str, Any]:
    """Descarta un candidato que espera: no se vuelve ejemplo. El documento se puede registrar otra vez más adelante."""
    _tipo(tenant, tipo_id)
    with tablas.transaccion() as cur:
        f = _candidato(cur, tenant, tipo_id, candidato_id)
        cur.execute(
            "UPDATE nexus.exampleCandidates SET statusCode = 'descartado', resolvedAt = sysutcdatetime(), resolvedBy = ? WHERE candidateId = ?",
            por, f["candidateId"],
        )
    return {"id": candidato_id, "estado": DESCARTADO, "documentoId": f["documentoId"]}

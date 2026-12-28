"""Documentos y expedientes guardados en SQL Server (migraciones `0003` y `0004`).

Es el segundo paso de la decisión del 2026-10-28 («todo lo nuevo directo a SQL; lo que ya está en JSON se migra cuando lo nuevo lo
toca»). Las dos entidades se mudaron juntas porque la pertenencia (`nexus.caseDocuments`) une expedientes con documentos.

**El expediente NO tiene tipo** (desde la `0004`, 2026-10-29): es un receptáculo de documentos. Los expedientes virtuales y sus tipos que
la `0004` le agregó se quitaron el 2026-11-05 (Moibe: «voy a quitar los expedientes virtuales»): sus tablas las borra la migración `0012`, y un
proceso corre sobre el expediente completo (`servicios/ejecuciones.py`).

**Tampoco vive en un grupo**: los grupos de expedientes (migración `0010`, 2026-11-03) se quitaron el 2026-11-06 (Moibe: «los expedientes no se
agruparán en Grupos y no se requiere el menú»). La migración `0013` borra `nexus.caseGroups` y `nexus.cases.caseGroupId`; este módulo ya no
los lee ni los escribe.

Es el almacenamiento de `documentos.py` y `expedientes.py` (hasta el 2026-11-11 tenían además un JSONL para donde no había base; ya no).
Ellos validan lo que llega (nombre limpio…) ANTES de llamar aquí; aquí solo se guarda y se lee.

## Qué gana al estar en la base

- Un documento no se mete dos veces al mismo expediente (`UQ_caseDocuments_case_document`).
- Todo «leer y luego escribir» va en una TRANSACCIÓN con el renglón bloqueado (`UPDLOCK, HOLDLOCK`), en lugar del candado de proceso
  del almacén, que dejaba de alcanzar con más de un worker de uvicorn.
- El total de documentos y el peso de un expediente siguen sin guardarse: se calculan en la consulta.
"""

import uuid
from datetime import timezone

from db import tablas
from servicios.tipos_documentales_comun import momento

# ── Documentos ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

COLUMNAS_DOC = "publicId, tenant, sha256, relativePath, sizeBytes, mime, originalName, channel, keyId, receivedAt"


def _recibido(valor) -> str:
    """La fecha con la misma forma que en el almacén: `2026-10-29T18:04:05+00:00`."""
    return valor.replace(tzinfo=timezone.utc).isoformat(timespec="seconds")


def a_documento(f: dict) -> dict:
    return {
        "id": f["publicId"],
        "tenant": f["tenant"],
        "sha256": f["sha256"],
        "rutaRelativa": f["relativePath"],
        "tamanoBytes": int(f["sizeBytes"]),
        "mime": f["mime"],
        "nombreOriginal": f["originalName"],
        "canal": f["channel"],
        "llaveId": f["keyId"],
        "recibidoEn": _recibido(f["receivedAt"]),
    }


def columnas_doc(alias: str) -> str:
    """Las columnas del documento con el alias de su tabla (`d.publicId, d.tenant…`), para las consultas que la juntan con otra."""
    return ", ".join(f"{alias}.{c.strip()}" for c in COLUMNAS_DOC.split(","))


def documentos_nacer(tenant: str, guardado: dict, mime: str, nombre_original: str, canal: str, llave_id: str | None) -> dict:
    fila = {
        "publicId": f"documento-{uuid.uuid4().hex}",
        "tenant": tenant,
        "sha256": guardado["hash"],
        "relativePath": guardado["rutaRelativa"],
        "sizeBytes": guardado["bytes"],
        "mime": mime,
        "originalName": nombre_original,
        "channel": canal,
        "keyId": llave_id,
    }
    with tablas.transaccion() as cur:
        # `receivedAt` lo pone la BASE (su valor por omisión), como la hora de la extracción (NEX-678): el informe enseña las dos, y con dos relojes la
        # extracción podía salir antes de que llegara el documento.
        cur.execute(f"INSERT INTO nexus.documents ({', '.join(fila)}) OUTPUT INSERTED.receivedAt VALUES ({', '.join('?' * len(fila))})", *fila.values())
        recibido = cur.fetchone()[0]
    return a_documento({**fila, "receivedAt": recibido})


def documentos_listar(tenant: str) -> list[dict]:
    with tablas.lectura() as cur:
        cur.execute(f"SELECT {COLUMNAS_DOC} FROM nexus.documents WHERE tenant = ? ORDER BY documentId", tenant)
        return [a_documento(f) for f in tablas.filas(cur)]


def documentos_obtener(tenant: str, documento_id: str) -> dict | None:
    with tablas.lectura() as cur:
        cur.execute(f"SELECT {COLUMNAS_DOC} FROM nexus.documents WHERE publicId = ? AND tenant = ?", documento_id, tenant)
        f = tablas.una(cur)
    return a_documento(f) if f else None


# ── Expedientes ────────────────────────────────────────────────────────────────────────────────────────────────────────────

# Cada expediente con cuántos documentos tiene y cuánto pesan: se calcula en la consulta, no se guarda.
_RESUMEN = (
    "SELECT c.caseId, c.publicId, c.name, c.createdBy, c.createdAt, count(d.documentId) AS total, coalesce(sum(d.sizeBytes), 0) AS peso "
    "FROM nexus.cases c LEFT JOIN nexus.caseDocuments cd ON cd.caseId = c.caseId LEFT JOIN nexus.documents d ON d.documentId = cd.documentId "
    "WHERE c.tenant = ? {filtro} GROUP BY c.caseId, c.publicId, c.name, c.createdBy, c.createdAt ORDER BY c.caseId"
)


def _a_resumen(f: dict) -> dict:
    return {
        "id": f["publicId"],
        "nombre": f["name"],
        "creadoPor": f["createdBy"],
        "creadoEn": momento(f["createdAt"]),
        "totalDocumentos": int(f["total"]),
        "tamanoBytes": int(f["peso"]),
    }


#: HU 7 de HITL (0034): las ejecuciones que dejan un expediente «Por decidir»: terminaron en una salida que pedía decisión humana, nadie ha decidido y
#: son la más reciente de su proceso en ese expediente (correrlo otra vez y que salga otra cosa lo saca de «Por decidir»). La verificación de UN documento
#: (historia B, 0042) va por su lado: cuenta la más reciente de ESE documento, sea cual sea su proceso (la de otro documento del mismo tipo no la tapa, y
#: tampoco una ejecución de las de siempre), y solo mientras el documento siga en el expediente.
_POR_DECIDIR = (
    "SELECT r.caseId, r.publicId, r.processName, r.outcomeText, r.verifiedDocumentId, vd.originalName AS verifiedDocumentName FROM nexus.processRuns r "
    "LEFT JOIN nexus.documents vd ON vd.tenant = r.tenant AND vd.publicId = r.verifiedDocumentId "
    "WHERE r.tenant = ? AND r.decisionRequired = 1 {filtro} "
    "AND NOT EXISTS (SELECT 1 FROM nexus.processRunDecisions x WHERE x.processRunId = r.processRunId) "
    "AND NOT EXISTS (SELECT 1 FROM nexus.processRuns n WHERE n.tenant = r.tenant AND n.caseId = r.caseId AND n.processRunId > r.processRunId "
    "AND ((r.verifiedDocumentId IS NULL AND n.verifiedDocumentId IS NULL AND n.processId = r.processId) OR n.verifiedDocumentId = r.verifiedDocumentId)) "
    "AND (r.verifiedDocumentId IS NULL OR EXISTS (SELECT 1 FROM nexus.caseDocuments cd JOIN nexus.cases c ON c.caseId = cd.caseId "
    "WHERE c.tenant = r.tenant AND c.publicId = r.caseId AND cd.documentId = vd.documentId)) "
    "ORDER BY r.processRunId DESC"
)


def _por_decidir(cur, tenant: str, expediente_id: str | None = None) -> dict[str, list[dict]]:
    """Por expediente (su id público), las ejecuciones que lo dejan «Por decidir»: `{ejecucionId, proceso, resultado, documento}`, la más reciente primero.
    `documento` (`{id, nombre}`) es el que se verificaba, si la ejecución es la verificación de un documento; `None` en las demás."""
    cur.execute(_POR_DECIDIR.format(filtro="AND r.caseId = ?" if expediente_id else ""), tenant, *([expediente_id] if expediente_id else []))
    fuera: dict[str, list[dict]] = {}
    for f in tablas.filas(cur):
        documento = {"id": f["verifiedDocumentId"], "nombre": f["verifiedDocumentName"]} if f["verifiedDocumentId"] else None
        fuera.setdefault(f["caseId"], []).append({"ejecucionId": f["publicId"], "proceso": f["processName"], "resultado": f["outcomeText"], "documento": documento})
    return fuera


def expediente_bloqueado(cur, tenant: str, expediente_id: str) -> dict | None:
    """La fila del expediente, bloqueada hasta el final de la transacción: nadie lo borra ni le mete o le saca un documento en medio."""
    cur.execute("SELECT caseId, name FROM nexus.cases WITH (UPDLOCK, HOLDLOCK) WHERE publicId = ? AND tenant = ?", expediente_id, tenant)
    return tablas.una(cur)


def expedientes_crear(tenant: str, nombre: str, por: str) -> dict:
    expediente_id = f"expediente-{uuid.uuid4().hex}"
    with tablas.transaccion() as cur:
        cur.execute(
            "INSERT INTO nexus.cases (publicId, tenant, name, createdBy) OUTPUT INSERTED.createdAt VALUES (?, ?, ?, ?)",
            expediente_id, tenant, nombre, por,
        )
        creado = tablas.una(cur)["createdAt"]
    return {"id": expediente_id, "nombre": nombre, "creadoPor": por, "creadoEn": momento(creado), "totalDocumentos": 0, "tamanoBytes": 0}


def expedientes_listar(tenant: str) -> list[dict]:
    with tablas.lectura() as cur:
        cur.execute(_RESUMEN.format(filtro=""), tenant)
        filas = tablas.filas(cur)
        por_decidir = _por_decidir(cur, tenant)
    return [{**_a_resumen(f), "porDecidir": len(por_decidir.get(f["publicId"], []))} for f in filas]


def expedientes_obtener(tenant: str, expediente_id: str) -> dict | None:
    """El expediente con sus documentos, en el orden en que se agregaron."""
    with tablas.lectura() as cur:
        cur.execute(_RESUMEN.format(filtro="AND c.publicId = ?"), tenant, expediente_id)
        f = tablas.una(cur)
        if f is None:
            return None
        cur.execute(
            f"SELECT {columnas_doc('d')} FROM nexus.caseDocuments cd "
            "JOIN nexus.documents d ON d.documentId = cd.documentId WHERE cd.caseId = ? ORDER BY cd.caseDocumentId",
            f["caseId"],
        )
        docs = [a_documento(x) for x in tablas.filas(cur)]
        por_decidir = _por_decidir(cur, tenant, expediente_id).get(expediente_id, [])
    return {**_a_resumen(f), "documentos": docs, "porDecidir": por_decidir}


def expedientes_agregar_documento(tenant: str, expediente_id: str, documento_id: str, por: str, maximo: int) -> bool:
    from servicios.expedientes import DocumentoNoEncontrado, ExpedienteInvalido, NoEncontrado

    with tablas.transaccion() as cur:
        e = expediente_bloqueado(cur, tenant, expediente_id)
        if e is None:
            raise NoEncontrado(expediente_id)
        cur.execute("SELECT documentId FROM nexus.documents WHERE publicId = ? AND tenant = ?", documento_id, tenant)
        d = tablas.una(cur)
        if d is None:
            raise DocumentoNoEncontrado(documento_id)
        cur.execute(
            "SELECT count(*) AS n, sum(CASE WHEN documentId = ? THEN 1 ELSE 0 END) AS ya FROM nexus.caseDocuments WHERE caseId = ?",
            d["documentId"], e["caseId"],
        )
        cuenta = tablas.una(cur)
        if cuenta["ya"]:
            return False
        if cuenta["n"] >= maximo:
            raise ExpedienteInvalido(f"El expediente ya tiene el máximo de documentos ({maximo}).")
        cur.execute("INSERT INTO nexus.caseDocuments (caseId, documentId, addedBy) VALUES (?, ?, ?)", e["caseId"], d["documentId"], por)
        # HU 4 de HITL (0030): si estaba descartado de este expediente, volver a entrar cierra el descarte (ya no está «Descartado»).
        cur.execute(
            "UPDATE nexus.caseDocumentDiscards SET restoredAt = sysutcdatetime(), restoredBy = ? WHERE caseId = ? AND documentId = ? AND restoredAt IS NULL",
            por, e["caseId"], d["documentId"],
        )
    return True


# ── Descartes (HU 4 de HITL, NEX-621, 0030) ───────────────────────────────────────────────────────────────────────────────────────────────

def expedientes_descartar(tenant: str, expediente_id: str, documento_ids: list[str], por: str, tipo: str, motivo: str | None, a_favor_de: str | None) -> int:
    """Saca del expediente los documentos de `documento_ids` y deja por cada uno su descarte (`tipo`, `motivo`, a favor de cuál), todo o nada. Devuelve
    cuántos salieron. `NoEncontrado` si el expediente no es de la organización; `DocumentoNoEncontrado` si alguno no está en él (o `a_favor_de` no es
    un documento de la organización)."""
    from servicios.expedientes import DocumentoNoEncontrado, NoEncontrado

    with tablas.transaccion() as cur:
        e = expediente_bloqueado(cur, tenant, expediente_id)
        if e is None:
            raise NoEncontrado(expediente_id)
        favor = None
        if a_favor_de is not None:
            cur.execute("SELECT documentId FROM nexus.documents WHERE publicId = ? AND tenant = ?", a_favor_de, tenant)
            f = tablas.una(cur)
            if f is None:
                raise DocumentoNoEncontrado(a_favor_de)
            favor = f["documentId"]
        for documento_id in documento_ids:
            cur.execute(
                "SELECT cd.caseDocumentId, cd.documentId, cd.addedAt, cd.addedBy FROM nexus.caseDocuments cd JOIN nexus.documents d ON d.documentId = cd.documentId "
                "WHERE cd.caseId = ? AND d.publicId = ?",
                e["caseId"], documento_id,
            )
            p = tablas.una(cur)
            if p is None:
                raise DocumentoNoEncontrado(documento_id)
            cur.execute(
                "INSERT INTO nexus.caseDocumentDiscards (caseId, documentId, discardKind, reason, inFavorOfDocumentId, discardedBy, originalAddedAt, originalAddedBy) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                e["caseId"], p["documentId"], tipo, motivo, favor, por, p["addedAt"], p["addedBy"],
            )
            cur.execute("DELETE FROM nexus.caseDocuments WHERE caseDocumentId = ?", p["caseDocumentId"])
    return len(documento_ids)


def expedientes_devolver(tenant: str, expediente_id: str, documento_id: str, por: str, maximo: int) -> None:
    """Vuelve a meter al expediente un documento descartado, con su `addedAt`/`addedBy` de antes, y cierra su descarte. `NoEncontrado` si el expediente
    no es de la organización; `DocumentoNoEncontrado` si ese documento no está descartado de él; `ExpedienteInvalido` si el expediente ya está lleno."""
    from servicios.expedientes import DocumentoNoEncontrado, ExpedienteInvalido, NoEncontrado

    with tablas.transaccion() as cur:
        e = expediente_bloqueado(cur, tenant, expediente_id)
        if e is None:
            raise NoEncontrado(expediente_id)
        cur.execute(
            "SELECT x.discardId, x.documentId, x.originalAddedAt, x.originalAddedBy FROM nexus.caseDocumentDiscards x "
            "JOIN nexus.documents d ON d.documentId = x.documentId WHERE x.caseId = ? AND d.publicId = ? AND x.restoredAt IS NULL",
            e["caseId"], documento_id,
        )
        x = tablas.una(cur)
        if x is None:
            raise DocumentoNoEncontrado(documento_id)
        cur.execute("SELECT count(*) AS n FROM nexus.caseDocuments WHERE caseId = ?", e["caseId"])
        if tablas.una(cur)["n"] >= maximo:
            raise ExpedienteInvalido(f"El expediente ya tiene el máximo de documentos ({maximo}).")
        cur.execute(
            "INSERT INTO nexus.caseDocuments (caseId, documentId, addedAt, addedBy) VALUES (?, ?, ?, ?)",
            e["caseId"], x["documentId"], x["originalAddedAt"], x["originalAddedBy"],
        )
        cur.execute("UPDATE nexus.caseDocumentDiscards SET restoredAt = sysutcdatetime(), restoredBy = ? WHERE discardId = ?", por, x["discardId"])


def expedientes_descartados(tenant: str, expediente_id: str) -> list[dict]:
    """Los documentos descartados de un expediente (descarte abierto), del más reciente al más viejo: el documento completo y su descarte."""
    nombre = (
        "COALESCE(NULLIF(CONCAT_WS(N' ', NULLIF(u.firstName, N''), NULLIF(u.lastName, N''), NULLIF(u.secondLastName, N'')), N''), u.email)"
    )
    with tablas.lectura() as cur:
        cur.execute(
            f"SELECT {columnas_doc('d')}, x.discardKind, x.reason, x.discardedAt, x.discardedBy, {nombre} AS porNombre, "
            "f.publicId AS favorId, f.originalName AS favorNombre "
            "FROM nexus.caseDocumentDiscards x JOIN nexus.cases c ON c.caseId = x.caseId JOIN nexus.documents d ON d.documentId = x.documentId "
            "LEFT JOIN nexus.documents f ON f.documentId = x.inFavorOfDocumentId LEFT JOIN nexus.users u ON u.guid = x.discardedBy "
            "WHERE c.tenant = ? AND c.publicId = ? AND x.restoredAt IS NULL ORDER BY x.discardId DESC",
            tenant, expediente_id,
        )
        return [
            {
                **a_documento(f),
                "descarte": {
                    "tipo": f["discardKind"],
                    "motivo": f["reason"],
                    "descartadoEn": momento(f["discardedAt"]),
                    "descartadoPor": f["discardedBy"],
                    "descartadoPorNombre": f["porNombre"],
                    "aFavorDe": {"id": f["favorId"], "nombre": f["favorNombre"]} if f["favorId"] else None,
                },
            }
            for f in tablas.filas(cur)
        ]


def expedientes_borrar(tenant: str, expediente_id: str) -> dict:
    """Borra el expediente; sus pertenencias se van con él (`FK_caseDocuments_case` es ON DELETE CASCADE) y los documentos se quedan."""
    from servicios.expedientes import NoEncontrado

    with tablas.transaccion() as cur:
        e = expediente_bloqueado(cur, tenant, expediente_id)
        if e is None:
            raise NoEncontrado(expediente_id)
        cur.execute("SELECT count(*) AS n FROM nexus.caseDocuments WHERE caseId = ?", e["caseId"])
        total = int(tablas.una(cur)["n"])
        cur.execute("DELETE FROM nexus.cases WHERE caseId = ?", e["caseId"])
    return {"nombre": e["name"], "totalDocumentos": total}


def expedientes_listar_documentos(tenant: str, sin_expediente: bool | None) -> list[dict]:
    with tablas.lectura() as cur:
        cur.execute(f"SELECT documentId, {COLUMNAS_DOC} FROM nexus.documents WHERE tenant = ? ORDER BY documentId", tenant)
        docs = tablas.filas(cur)
        cur.execute(
            "SELECT cd.documentId, c.publicId, c.name FROM nexus.caseDocuments cd JOIN nexus.cases c ON c.caseId = cd.caseId "
            "WHERE c.tenant = ? ORDER BY c.caseId",
            tenant,
        )
        en: dict[int, list[dict]] = {}
        for f in tablas.filas(cur):
            en.setdefault(f["documentId"], []).append({"id": f["publicId"], "nombre": f["name"]})
    resultado = [{**a_documento(d), "expedientes": en.get(d["documentId"], [])} for d in docs]
    if sin_expediente is True:
        resultado = [d for d in resultado if not d["expedientes"]]
    elif sin_expediente is False:
        resultado = [d for d in resultado if d["expedientes"]]
    return resultado

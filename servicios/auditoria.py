"""Bitácora de auditoría (`nexus.auditEvents`, migración `0006`).

Los criterios de aceptación de varias historias piden "registrar el evento X
en el audit trail" (`PASSWORD_RESET_REQUESTED`, `PASSWORD_RESET_COMPLETED`, y
los de HU01, HU06...). Esa tabla no existe todavía: está en el
diccionario de datos (`audit_event`, sección 6.1, de solo agregar), pero ni
existe en la base (verificado el 2026-10-12 contra el catálogo de IA_Nexus) ni
se le ha pedido a Charlie. Mientras tanto, los eventos caen
aquí, en un registro de solo agregar como los demás, con la misma forma que
tendrá el renglón de la tabla:

    registrar         ↔ security.uspWriteAuditEvent(@action, @userGuid, @dataJson)
    conteo_reciente   ↔ (consulta sobre esa misma tabla, por acción y ventana)

No sustituye al audit trail: es lo que hay para no dejar el criterio sin nada
y para tener los datos listos el día que la tabla exista.

**Ese día llegó el 2026-10-29 (migración `0006`):** los eventos van a
`nexus.auditEvents`, UNA tabla general (no una por entidad), con el evento
entero en `dataJson` tal como se escribía en el viejo `auditoria.jsonl`,
importado una vez (`servicios/importacion_json.py`). Desde el 2026-11-11 no hay
otro almacenamiento. Quien necesite LEER la bitácora usa `eventos()`.

## Dos usos

1. **Rastro**: quién pidió qué y cuándo. Nunca se guarda un token en claro ni
   una contraseña: a lo más el `guid` del token, que no sirve para nada solo.
2. **Freno al abuso**: `conteo_reciente` cuenta eventos en una ventana de
   tiempo. Lo usa la recuperación de contraseña para limitar cuántos correos se
   pueden provocar. Cuenta TODAS las solicitudes, existan o no las cuentas, y
   eso es a propósito: si solo contara las de cuentas reales, el límite sería
   un oráculo que delata cuáles existen.
"""

from datetime import datetime, timedelta, timezone

from servicios import registros_sql


PASSWORD_RESET_REQUESTED = "PASSWORD_RESET_REQUESTED"
PASSWORD_RESET_COMPLETED = "PASSWORD_RESET_COMPLETED"
# HU13 CA-4: alguien cambió SU contraseña desde una sesión abierta (con la actual). Lleva la persona, la sesión desde
# la que lo hizo y cuántas OTRAS sesiones se cerraron; nunca la contraseña ni su hash.
PASSWORD_CHANGED = "PASSWORD_CHANGED"
# HU04 CA-5: la persona puso su contraseña definitiva en el primer acceso (la temporal dejó de servir). Lleva la persona, la
# sesión desde la que lo hizo y cuántas sesiones se cerraron; nunca la contraseña ni su hash.
FIRST_LOGIN_PASSWORD_CHANGED = "FIRST_LOGIN_PASSWORD_CHANGED"
# HU12 CA-6: la persona guardó cambios en SU perfil. Lleva la persona, la sesión desde la que lo hizo y los NOMBRES de los
# campos que cambiaron (`campos`); nunca los valores, que son datos personales y ya viven en el registro de usuarios.
PROFILE_UPDATED = "PROFILE_UPDATED"
# HU11 CA-6: alguien con sesión de una organización intentó llegar a algo de OTRA (un tenant que no es el suyo, un archivo
# bajo el prefijo de otra, un webhook o una llave ajenos). Lleva quién (`usuarioGuid`), a qué organizaciones pertenece
# (`tenantsDelActor`), qué pidió (`tenantPedido`, `recurso`, `recursoId`), por qué camino lo detectó (`via`: `tenant`, `id` o
# `ruta`) y la sesión. Lo que se le contesta a quien lo intentó es siempre lo mismo que si no existiera.
CROSS_TENANT_ACCESS = "CROSS_TENANT_ACCESS"
# NEX-472: alguien con sesión de una organización, SIN el rol que pide la ruta, intentó administrar algo (una API Key, un webhook, un
# proceso, la biblioteca de tipos documentales). Lleva quién (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`), qué
# intentó (`recurso`) y con qué roles cuenta en ella (`roles`). La respuesta es un 403 `sin_permiso`.
ROLE_DENIED = "ROLE_DENIED"
# HU05 (cerrar sesión). Hasta el 2026-10-12 estos dos no tenían nombre propio:
# el cierre voluntario solo dejaba un `sesion_revocada` en `usuarios.jsonl` y el
# forzado un `cierre_forzado`. Los datos siempre se guardaron; faltaba el
# evento con el nombre que pide el criterio, que además es el que se mudará a la
# tabla de auditoría cuando exista.
LOGOUT = "LOGOUT"
FORCED_LOGOUT = "FORCED_LOGOUT"

# HU06 CA-1 y CA-7: el alta de un usuario (también la del administrador de una organización, HU02). Lleva el
# usuario creado, su rol, quién lo dio de alta y qué pasó con su correo de bienvenida; nunca la contraseña.
USER_CREATED = "USER_CREATED"
# HU06 CA-5/CA-6: a una cuenta que sigue en su primer acceso se le generó una contraseña temporal NUEVA (la
# anterior dejó de servir y las 48 horas empiezan otra vez). Quién la pidió y qué pasó con su correo; nunca la contraseña.
INVITATION_REISSUED = "INVITATION_REISSUED"
# Quien opera Nexus Monitor le RESTABLECIÓ la contraseña a una cuenta (la olvidó): se le puso una temporal y volvió a su primer acceso.
# Lleva a qué cuenta y quién; nunca la contraseña.
PASSWORD_RESET_BY_ADMIN = "PASSWORD_RESET_BY_ADMIN"
# Una cuenta se RETIRÓ (borrado lógico: `retirar_cuenta.py`). Lleva el correo, el motivo y quién lo hizo; nunca la contraseña.
USER_DELETED = "USER_DELETED"

# Alguien DESCARTÓ un documento de la bandeja de preparación: sale de la bandeja y el archivo se queda en el almacén. Lleva quién
# (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`), qué documento (`entradaId`, `nombreOriginal`, `sha256`,
# `canal`) y el motivo que escribió la persona (`detalle`, opcional).
DOCUMENT_DISCARDED = "DOCUMENT_DISCARDED"

# Tipos documentales de una organización (la biblioteca de Configuración). Crear, borrar y cambiar de estado dejan
# rastro; guardar a secas no. Llevan quién (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`), qué tipo (`tipoId`,
# `nombre`) y, según el caso, `estado` / `de` y `a`.
DOCUMENT_TYPE_CREATED = "DOCUMENT_TYPE_CREATED"
DOCUMENT_TYPE_DELETED = "DOCUMENT_TYPE_DELETED"
DOCUMENT_TYPE_STATE_CHANGED = "DOCUMENT_TYPE_STATE_CHANGED"
# NEX-677: la comparación del formato contra los ejemplos de referencia del tipo. Alguien cambió el UMBRAL de coincidencia (`de` y `a`, 1 a 100), o encendió o
# apagó «Ejemplo documental» (`de` y `a`, booleanos). Llevan además quién, de qué organización y qué tipo (`tipoId`, `nombre`), como los de arriba; los
# lee `GET /tipos-documentales/{id}/formato`.
DOCUMENT_TYPE_FORMAT_THRESHOLD_CHANGED = "DOCUMENT_TYPE_FORMAT_THRESHOLD_CHANGED"
DOCUMENT_TYPE_EXAMPLES_SWITCHED = "DOCUMENT_TYPE_EXAMPLES_SWITCHED"
# HISTÓRICA: ya NO SE ESCRIBE desde el 2026-11-06 (Moibe decidió quitar el paso «Calibrar» de los tipos documentales: un tipo activo con procesador extrae
# en cuanto está activo, y ya nadie marca un tipo como calibrado). Hasta ese día se anotaba al cambiar el `calibradoEn` de un tipo, y llevaba quién
# (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`), qué tipo (`tipoId`, `nombre`) y su `version`. Se conserva, y sigue en `ACCIONES`, porque la
# bitácora es de solo agregar: los renglones que ya están ahí se siguen leyendo y filtrando con este nombre (mismo criterio que las históricas de
# expedientes virtuales y grupos, más abajo). Nada del código la emite.
DOCUMENT_TYPE_CALIBRATED = "DOCUMENT_TYPE_CALIBRATED"

# Procesos de una organización (el motor de reglas, `servicios/procesos.py`). Crear y borrar dejan rastro; guardar a secas no.
# Llevan quién (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`) y qué proceso (`procesoId`, `nombre`).
PROCESS_CREATED = "PROCESS_CREATED"
PROCESS_DELETED = "PROCESS_DELETED"
# Se ejecutó un proceso sobre un expediente (`servicios/ejecuciones.py`, historial de «Ejecuciones»). Lleva quién, de qué organización, qué
# ejecución (`ejecucionId`), qué proceso (`procesoId`, `nombre`), sobre qué expediente (`expedienteId`) y cómo terminó (`caso`: `si`, `no`, `sin` o `alerta`,
# y la palabra `resultado`). Solo se anota cuando la ejecución quedó guardada en el historial. Hasta el 2026-11-05 llevaba además el expediente virtual
# (`expedienteVirtualId`); ya no hay expedientes virtuales y el campo no se escribe (los renglones viejos de la bitácora lo conservan).
PROCESS_RUN_RECORDED = "PROCESS_RUN_RECORDED"
# HU 7 de HITL (NEX-624): alguien decidió el resultado final de una ejecución (`ejecuciones.decidir`): la que terminó en una salida marcada «Requiere
# decisión humana» (`tipo: decision`) o una cuyo resultado se cuestionó (`tipo: cuestionamiento`). Lleva quién, qué ejecución (`ejecucionId`), de qué
# proceso (`procesoId`) y expediente (`expedienteId`), el resultado original (`casoOriginal`, `original`), el final (`caso`, `resultado`) y la justificación.
PROCESS_RUN_DECIDED = "PROCESS_RUN_DECIDED"

# Expedientes de una organización (`servicios/expedientes.py`: un conjunto de documentos). Crear uno, meterle un documento y sacárselo
# dejan rastro. Llevan quién (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`) y qué expediente (`expedienteId`, `nombre`);
# las dos últimas, además, qué documento (`documentoId`, `nombreOriginal`).
CASE_CREATED = "CASE_CREATED"
CASE_DOCUMENT_ADDED = "CASE_DOCUMENT_ADDED"
CASE_DOCUMENT_REMOVED = "CASE_DOCUMENT_REMOVED"
# HU 4 de HITL (NEX-621, 0030): sacar un documento es DESCARTARLO; `CASE_DOCUMENT_REMOVED` lleva además `descarte` (`manual`, `otro_elegido`,
# `reemplazado`), `motivo` y, si se eligió otro o se reemplazó, `aFavorDe`. Devolverlo al expediente deja `CASE_DOCUMENT_RESTORED`; volver a procesarlo
# desde el expediente, `CASE_DOCUMENT_REPROCESSED` (`clasificacion`, `extraccion`: cómo terminó cada paso).
CASE_DOCUMENT_RESTORED = "CASE_DOCUMENT_RESTORED"
CASE_DOCUMENT_REPROCESSED = "CASE_DOCUMENT_REPROCESSED"
# HU 4 de HITL, entrega 2 (0031): una persona decide el tipo de un documento del expediente. `DOCUMENT_TYPE_CONFIRMED` (confirmó el que tenía) o
# `DOCUMENT_RECLASSIFIED` (eligió otro y se volvió a extraer); ambos con `tipoAnterior` y `tipo`, y el segundo con `extraccion`.
DOCUMENT_TYPE_CONFIRMED = "DOCUMENT_TYPE_CONFIRMED"
DOCUMENT_RECLASSIFIED = "DOCUMENT_RECLASSIFIED"
# Entrega 3 (0032): a un documento sin tipo se le detectaron campos con Gemini (`campos`, `modelo`), se aceptó como genérico, o un PDF se separó por
# páginas en varios documentos (`partes`: cada documento nuevo con su rango).
DOCUMENT_FIELDS_DETECTED = "DOCUMENT_FIELDS_DETECTED"
DOCUMENT_ACCEPTED_AS_GENERIC = "DOCUMENT_ACCEPTED_AS_GENERIC"
CASE_DOCUMENT_SPLIT = "CASE_DOCUMENT_SPLIT"
# Borrar un expediente completo (2026-11-10): qué expediente (`expedienteId`, `nombre`) y cuántos documentos tenía (`documentos`). Sus documentos NO se
# borran (los que no estaban en otro expediente quedan sin expediente) y su historial de ejecuciones se conserva.
CASE_DELETED = "CASE_DELETED"
# ── HISTÓRICAS: ya NO SE ESCRIBEN (Moibe, 2026-11-05: se quitaron los expedientes virtuales y sus tipos; 2026-11-06: se quitaron los grupos) ───────
# Las constantes de los tipos de expediente (`CASE_TYPE_*`), de los expedientes virtuales (`VIRTUAL_CASE_*`) y de los grupos (`CASE_GROUP_*`) se
# conservan, y siguen en `ACCIONES`, porque la bitácora es de solo agregar: los renglones que ya están ahí se siguen leyendo y filtrando con estos
# nombres. Nada del código los emite.
#
# Un tipo de expediente VIRTUAL (antes `servicios/tipos_expediente.py`; hasta el 2026-10-29 era «tipo de expediente» y el nombre de las acciones
# se conservó): la clase de la que salían los expedientes virtuales. Llevaba quién (`usuarioGuid`, `sesionGuid`), de qué organización (`tenant`)
# y qué tipo (`tipoId`, `nombre`). Los `CASE_CREATED` anteriores a ese día llevan además `tipoId` y `tipoNombre`; los de después, no.
CASE_TYPE_CREATED = "CASE_TYPE_CREATED"
# Se cambió el esquema de un tipo de expediente (los tipos documentales que lo describen). Llevaba quién, de qué organización, qué tipo
# (`tipoId`, `nombre`) y el esquema `antes` y `despues` (listas de ids de tipos documentales). No se anota si la lista no cambió.
CASE_TYPE_SCHEMA_CHANGED = "CASE_TYPE_SCHEMA_CHANGED"
# Se le cambió el nombre a un tipo de expediente. Llevaba quién, de qué organización, qué tipo (`tipoId`) y el nombre `antes` y `despues`. No se
# anotaba si el nombre, ya limpio, era el mismo.
CASE_TYPE_RENAMED = "CASE_TYPE_RENAMED"
# Se borró un tipo de expediente (solo se podía si no tenía expedientes virtuales). Llevaba quién, de qué organización y qué tipo (`tipoId`, `nombre`).
CASE_TYPE_DELETED = "CASE_TYPE_DELETED"
# Expedientes virtuales (antes `servicios/expedientes_virtuales.py`): un grupito de documentos de un expediente. Llevaban quién, de qué organización,
# qué virtual (`expedienteVirtualId`, `nombre`) y de qué expediente (`expedienteId`). Crear llevaba además su tipo (`tipoId`, `tipoNombre`) y los
# ids de los documentos con que nació (`documentos`); meter y sacar, qué documento (`documentoId`, `nombreOriginal`). Meter a mano o por el
# clasificador (`origen: "clasificador"`) dejaba el mismo `VIRTUAL_CASE_DOCUMENT_ADDED`.
VIRTUAL_CASE_CREATED = "VIRTUAL_CASE_CREATED"
VIRTUAL_CASE_DOCUMENT_ADDED = "VIRTUAL_CASE_DOCUMENT_ADDED"
VIRTUAL_CASE_DOCUMENT_REMOVED = "VIRTUAL_CASE_DOCUMENT_REMOVED"
VIRTUAL_CASE_DELETED = "VIRTUAL_CASE_DELETED"
# Grupos de expedientes (antes `servicios/grupos.py`, migración `0010`, del 2026-11-03 al 2026-11-06): el nivel de arriba de los expedientes. Llevaban
# quién, de qué organización y qué grupo (`grupoId`, `nombre`). Renombrar llevaba además el nombre `antes` y `despues`. Asignar un expediente a un grupo
# (`CASE_GROUP_ASSIGNED`) llevaba el expediente (`expedienteId`, `nombre`) y el grupo en que estaba (`grupoAnteriorId`, `null` si no tenía). Los
# `CASE_CREATED` de esos días llevan además `grupoId` y `grupoNombre`; los de después, no.
CASE_GROUP_CREATED = "CASE_GROUP_CREATED"
CASE_GROUP_RENAMED = "CASE_GROUP_RENAMED"
CASE_GROUP_DELETED = "CASE_GROUP_DELETED"
CASE_GROUP_ASSIGNED = "CASE_GROUP_ASSIGNED"
# ── fin de las históricas ───────────────────────────────────────────────────────────────────────────────────────────────────────────────────
# Una persona corrigió a mano un dato extraído (`servicios/datos_extraidos.py`): qué documento (`documentoId`) y qué campo (`ruta`).
FIELD_CORRECTED = "FIELD_CORRECTED"
# Una persona dio por verificado un documento en su extracción vigente (0027; `datos_extraidos.verificar`): qué documento (`documentoId`), si la extracción
# pedía verificación (`solicitada`) y cuántos campos la pidieron (`campos`).
DOCUMENT_VERIFIED = "DOCUMENT_VERIFIED"
# HU 3 de HITL (NEX-620, 0029): una persona dijo «Está bien» a un campo que pedía revisión, sin cambiarlo: qué documento (`documentoId`) y qué campo (`ruta`).
FIELD_CONFIRMED = "FIELD_CONFIRMED"
# HU 3 de HITL: una persona reabrió un documento revisado: qué documento (`documentoId`), cómo quedó (`estado`) y cuántos campos volvieron a pedir revisión (`campos`).
DOCUMENT_REOPENED = "DOCUMENT_REOPENED"
# El SISTEMA volvió a derivar el valor normalizado de campos de fecha ya extraídos, al cambiar la regla (2026-11-30: la vigencia de la INE, «2025» →
# «2025-12-31»; `datos_extraidos.normalizar_fechas_guardadas`). Lleva el documento, su extracción y, por campo, el valor de antes y el de ahora. Lo
# que se LEYÓ (`valueRaw`) no cambia.
EXTRACTION_RENORMALIZED = "EXTRACTION_RENORMALIZED"
# Búsqueda (NEX-609): quien administra la organización aprobó una respuesta como ejemplo (`ejemploId`, `preguntaId`) o quitó un ejemplo (`ejemploId`).
SEARCH_EXAMPLE_APPROVED = "SEARCH_EXAMPLE_APPROVED"
SEARCH_EXAMPLE_REMOVED = "SEARCH_EXAMPLE_REMOVED"
# Épica 14 (búsqueda en el texto de los documentos, 0022). SEMANTIC_INDEXED: un documento quedó indexado (cuántos fragmentos, cuántos vectores
# nuevos y cuántos se reusaron); SEMANTIC_REINDEXED: lo mismo, reemplazando los fragmentos de OTRA extracción (lleva las dos); SEMANTIC_INDEX_ALERT:
# indexarlo falló tres veces seguidas y ya no se reintenta solo; SEMANTIC_SEARCH: alguien buscó (la consulta, los filtros y cuántos resultados).
SEMANTIC_INDEXED = "SEMANTIC_INDEXED"
SEMANTIC_REINDEXED = "SEMANTIC_REINDEXED"
SEMANTIC_INDEX_ALERT = "SEMANTIC_INDEX_ALERT"
SEMANTIC_SEARCH = "SEMANTIC_SEARCH"
# Conectores (0023, 2026-12-04): quien administra dio de alta, editó (qué campos; la credencial solo como «credencial», nunca su valor), borró o
# probó (qué operación, si respondió 2xx y con qué código) un conector a una API de terceros.
CONNECTOR_CREATED = "CONNECTOR_CREATED"
CONNECTOR_UPDATED = "CONNECTOR_UPDATED"
CONNECTOR_DELETED = "CONNECTOR_DELETED"
CONNECTOR_TESTED = "CONNECTOR_TESTED"

# HU 8 de HITL (NEX-625, 0035): un documento revisado se registró como ejemplo candidato de su tipo (`documentoId`, `tipoId`, `candidatoId`, cuántos
# valores se corrigieron y cuántos solo se confirmaron, y si se le había cambiado el tipo), y quien administra el tipo lo activó (`ejemploId`) o lo descartó.
EXAMPLE_CANDIDATE_REGISTERED = "EXAMPLE_CANDIDATE_REGISTERED"
EXAMPLE_CANDIDATE_ACTIVATED = "EXAMPLE_CANDIDATE_ACTIVATED"
EXAMPLE_CANDIDATE_DISCARDED = "EXAMPLE_CANDIDATE_DISCARDED"

ACCIONES = frozenset({EXAMPLE_CANDIDATE_REGISTERED, EXAMPLE_CANDIDATE_ACTIVATED, EXAMPLE_CANDIDATE_DISCARDED, CONNECTOR_CREATED, CONNECTOR_UPDATED, CONNECTOR_DELETED, CONNECTOR_TESTED, EXTRACTION_RENORMALIZED, SEMANTIC_INDEXED, SEMANTIC_REINDEXED, SEMANTIC_INDEX_ALERT, SEMANTIC_SEARCH, SEARCH_EXAMPLE_APPROVED, SEARCH_EXAMPLE_REMOVED, CASE_GROUP_CREATED, CASE_GROUP_RENAMED, CASE_GROUP_DELETED, CASE_GROUP_ASSIGNED, PROCESS_RUN_RECORDED, PROCESS_RUN_DECIDED, ROLE_DENIED, FIELD_CORRECTED, DOCUMENT_VERIFIED, FIELD_CONFIRMED, DOCUMENT_REOPENED,VIRTUAL_CASE_CREATED, VIRTUAL_CASE_DOCUMENT_ADDED, VIRTUAL_CASE_DOCUMENT_REMOVED, VIRTUAL_CASE_DELETED,CASE_TYPE_CREATED, CASE_TYPE_SCHEMA_CHANGED, CASE_TYPE_RENAMED, CASE_TYPE_DELETED, CASE_CREATED, CASE_DOCUMENT_ADDED, CASE_DOCUMENT_REMOVED, CASE_DOCUMENT_RESTORED, CASE_DOCUMENT_REPROCESSED, DOCUMENT_TYPE_CONFIRMED, DOCUMENT_RECLASSIFIED, DOCUMENT_FIELDS_DETECTED, DOCUMENT_ACCEPTED_AS_GENERIC, CASE_DOCUMENT_SPLIT, CASE_DELETED, PROCESS_CREATED, PROCESS_DELETED, DOCUMENT_TYPE_CREATED, DOCUMENT_TYPE_DELETED, DOCUMENT_TYPE_STATE_CHANGED, DOCUMENT_TYPE_FORMAT_THRESHOLD_CHANGED, DOCUMENT_TYPE_EXAMPLES_SWITCHED, DOCUMENT_TYPE_CALIBRATED, DOCUMENT_DISCARDED, PASSWORD_RESET_REQUESTED, PASSWORD_RESET_COMPLETED, PASSWORD_CHANGED, FIRST_LOGIN_PASSWORD_CHANGED, PROFILE_UPDATED, CROSS_TENANT_ACCESS, LOGOUT, FORCED_LOGOUT, USER_CREATED, INVITATION_REISSUED, PASSWORD_RESET_BY_ADMIN, USER_DELETED})


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def registrar(accion: str, usuario_guid: str | None = None, **datos) -> None:
    """Anota un evento. `datos` va tal cual al renglón: quien llama es
    responsable de no meter secretos."""
    if accion not in ACCIONES:
        raise ValueError(f"Acción de auditoría desconocida: {accion}")
    evento = {
        "evento": "auditoria",
        "accion": accion,
        "usuarioGuid": usuario_guid,
        "en": _ahora().isoformat(timespec="seconds"),
        **datos,
    }
    registros_sql.auditoria_registrar(evento)


def eventos(acciones: set[str] | frozenset[str] | None = None) -> list[dict]:
    """Los eventos de la bitácora en el orden en que se escribieron (con `acciones`, solo esos), de donde vivan."""
    return registros_sql.auditoria_eventos(frozenset(acciones) if acciones is not None else None)


def cuando(evento: dict) -> datetime | None:
    """La hora del evento, o `None` si no se puede leer."""
    try:
        return datetime.fromisoformat(evento.get("en", ""))
    except (TypeError, ValueError):
        return None


def recientes(accion: str, segundos: int = 3600) -> list[tuple[datetime, dict]]:
    """Los eventos de esa acción de los últimos `segundos`, con su hora.

    Se lee la bitácora UNA vez: quien necesita varios conteos (la recuperación
    de contraseña calcula cinco límites) los saca de esta lista en memoria en
    vez de consultarla cinco veces. La unidad es SEGUNDOS, la misma que
    usan las variables de configuración: mezclar minutos y segundos fue justo
    el error que el plan de esta pieza traía."""
    desde = _ahora() - timedelta(seconds=segundos)
    salida = []
    # La ventana ya la filtra la base (con un segundo de holgura: `en` se guarda al segundo); aquí se vuelve a mirar `en`.
    leidos = registros_sql.auditoria_eventos(frozenset({accion}), desde - timedelta(seconds=1))
    for e in leidos:
        if e.get("accion") != accion:
            continue
        hora = cuando(e)
        if hora is not None and hora >= desde:
            salida.append((hora, e))
    return salida


def conteo_reciente(accion: str, campo: str | None = None, valor: str | None = None, segundos: int = 3600) -> int:
    """Cuántos eventos de esa acción hubo en los últimos `segundos`. Con
    `campo` y `valor` cuenta solo los que lo traen igual (por ejemplo
    `campo="email"`); sin ellos, los de toda la plataforma."""
    return sum(1 for _, e in recientes(accion, segundos) if campo is None or e.get(campo) == valor)

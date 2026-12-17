"""Dominio: conectores — APIs de terceros dadas de alta con su especificación OpenAPI (2026-12-04; ver `servicios/conectores.py`).

Lo usa SOLO el front (Configuración › Conectores), con su llave de servicio y el JWT de la persona (HU11): el router va detrás de `exigir_llave`
en `app.py`. Todo es de quien administra la organización (`exigir_administrar`): Administrador, Supervisor y el administrador de plataforma en su
espacio. La excepción es `/consultar` (2026-12-04), que usa el motor de reglas al ejecutar un proceso: la puede quien organiza. Un conector de otra organización contesta igual que uno que no existe (404), y el intento queda anotado (CROSS_TENANT_ACCESS).

La credencial entra aquí y no vuelve a salir: ninguna respuesta la trae (solo `auth.configurada`) y no va a la bitácora ni a los logs.

Los handlers son `def`: SQL y las llamadas a terceros son síncronos y van al threadpool.
"""

import logging

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from servicios import aislamiento, auditoria
from servicios import conectores as servicio
from servicios.almacen import ErrorAlmacen

logger = logging.getLogger(__name__)

router = APIRouter()

_NO_EXISTE = "Ese conector no existe."


class Analisis(BaseModel):
    tenant: str
    spec: str | None = Field(None, description="La especificación (JSON o YAML), si se pega")
    url: str | None = Field(None, description="O la dirección de donde descargarla (https://…/openapi.json)")


class Credencial(BaseModel):
    tipo: str = Field("none", description="none, header, query, basic u oauth2 (client credentials)")
    nombre: str | None = Field(None, description="La cabecera, el parámetro o el usuario; en oauth2, el client id (que tampoco vuelve a salir)")
    secreto: str | None = Field(None, description="La credencial; al editar, vacía o ausente conserva la que había, salvo que `urlBase` cambie de servidor")
    urlToken: str | None = Field(None, description="Solo oauth2: a dónde se le pide el token (https://…/oauth/token)")
    permisos: str | None = Field(None, description="Solo oauth2: los permisos (scopes) que se piden, separados por espacios")


class Alta(BaseModel):
    tenant: str
    nombre: str
    descripcion: str | None = None
    urlBase: str | None = Field(None, description="Vacía: la que declara la especificación")
    spec: str
    operaciones: list[str] = Field(..., description="Los id de las operaciones GET que se exponen")
    auth: Credencial = Field(default_factory=Credencial)


class Edicion(BaseModel):
    tenant: str
    nombre: str | None = None
    descripcion: str | None = None
    urlBase: str | None = None
    spec: str | None = None
    operaciones: list[str] | None = None
    auth: Credencial | None = None


class Prueba(BaseModel):
    tenant: str
    operacion: str
    parametros: dict = Field(default_factory=dict)


class EnBusqueda(BaseModel):
    tenant: str
    operaciones: list[str] = Field(..., description="Los id de las operaciones que puede usar la Búsqueda; vacía, ninguna")


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, servicio.NoEncontrado):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    if isinstance(exc, servicio.Duplicado):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, servicio.Invalido):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if isinstance(exc, servicio.Rechazo):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, servicio.Limite):
        return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
    if isinstance(exc, servicio.SinCifrado):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    logger.exception("Conectores: error inesperado")
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Los conectores no están disponibles por el momento.")


def _no_existe(actor: aislamiento.Actor, tenant: str, identificador: str) -> HTTPException:
    try:
        if servicio.existe_en_otro_tenant(tenant, identificador):
            aislamiento.intento_cruzado(actor, "conector", identificador)
    except Exception:  # noqa: BLE001 — el rastro no decide la respuesta
        logger.warning("No se pudo revisar si el conector era de otra organización.", exc_info=True)
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)


def _anotar(accion: str, actor: aislamiento.Actor, tenant: str, **datos) -> None:
    try:
        auditoria.registrar(accion, usuario_guid=actor.guid, sesionGuid=actor.sesion, tenant=tenant, **datos)
    except (ErrorAlmacen, OSError, Exception):  # noqa: BLE001 — la bitácora no tumba la operación
        logger.warning("No se pudo anotar %s en la bitácora de auditoría.", accion, exc_info=True)


@router.get("/", summary="Listar los conectores de la organización")
def listar(tenant: str = Query(...), authorization: str | None = Header(default=None)):
    aislamiento.exigir_administrar(authorization, tenant, "conector")
    try:
        return {"conectores": servicio.listar(tenant), "cifradoDisponible": servicio.cifrado_disponible()}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/analizar", summary="Analizar una especificación OpenAPI sin guardar nada")
def analizar(datos: Analisis, authorization: str | None = Header(default=None)):
    """Devuelve las operaciones GET con sus parámetros y la URL base que declara. Con `url`, el servidor la descarga (detrás de la guarda contra
    SSRF) y además devuelve el texto en `spec`, para guardarlo con el conector."""
    aislamiento.exigir_administrar(authorization, datos.tenant, "conector")
    try:
        if (datos.url or "").strip():
            texto = servicio.descargar_spec(datos.tenant, datos.url)
            return {**servicio.analizar_spec(texto), "spec": texto}
        return servicio.analizar_spec(datos.spec or "")
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.get("/{identificador}", summary="Un conector, con su especificación")
def obtener(identificador: str, tenant: str = Query(...), authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, tenant, "conector")
    try:
        return servicio.obtener(tenant, identificador)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/", status_code=status.HTTP_201_CREATED, summary="Dar de alta un conector")
def crear(datos: Alta, response: Response, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, datos.tenant, "conector")
    try:
        conector = servicio.crear(datos.tenant, actor.guid, datos.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    _anotar(auditoria.CONNECTOR_CREATED, actor, datos.tenant, conector=conector["id"], nombre=conector["nombre"],
            operaciones=len(conector["operaciones"]), autenticacion=conector["auth"]["tipo"])
    response.headers["Cache-Control"] = "no-store"
    return conector


@router.put("/{identificador}", summary="Editar un conector (lo que no se manda se conserva)")
def editar(identificador: str, datos: Edicion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, datos.tenant, "conector")
    cambios = {k: v for k, v in datos.model_dump(exclude_unset=True).items() if k != "tenant"}
    try:
        conector, campos = servicio.actualizar(datos.tenant, actor.guid, identificador, cambios)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, datos.tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    if campos:
        _anotar(auditoria.CONNECTOR_UPDATED, actor, datos.tenant, conector=identificador, nombre=conector["nombre"], campos=campos)
    return conector


@router.delete("/{identificador}", summary="Borrar un conector")
def borrar(identificador: str, tenant: str = Query(...), authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, tenant, "conector")
    try:
        previo = servicio.borrar(tenant, identificador)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    _anotar(auditoria.CONNECTOR_DELETED, actor, tenant, conector=identificador, nombre=previo["nombre"])
    return previo


@router.get("/{identificador}/busqueda", summary="Qué operaciones del conector puede usar la Búsqueda, y qué datos trae cada una")
def panel_de_busqueda(identificador: str, tenant: str = Query(...), authorization: str | None = Header(default=None)):
    """`{operaciones: [{id, resumen, ruta, permitida, datos: [{campo, tipo}]}], topes: {porPregunta, porMinuto}}` (NEX-659). Una sin `datos` todavía no
    se puede elegir: ni la especificación dice qué trae ni se ha probado."""
    actor = aislamiento.exigir_administrar(authorization, tenant, "conector")
    try:
        return servicio.panel_de_busqueda(tenant, identificador)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.put("/{identificador}/busqueda", summary="Elegir qué operaciones del conector puede usar la Búsqueda")
def permitir_en_busqueda(identificador: str, datos: EnBusqueda, authorization: str | None = Header(default=None)):
    """Desde la siguiente pregunta, cualquiera que pregunte en la organización puede recibir lo que contesten esas operaciones, y la API recibe el dato
    del documento con que se le pregunte. Solo quien administra. Devuelve lo mismo que el GET."""
    actor = aislamiento.exigir_administrar(authorization, datos.tenant, "conector")
    try:
        panel, de = servicio.permitir_en_busqueda(datos.tenant, actor.guid, identificador, datos.operaciones)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, datos.tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    if de["cambio"]:
        _anotar(auditoria.CONNECTOR_UPDATED, actor, datos.tenant, conector=identificador, nombre=de["nombre"], campos=["busqueda"],
                busqueda=[o["id"] for o in panel["operaciones"] if o["permitida"]])
    return panel


@router.post("/{identificador}/consultar", summary="Consultar una operación del conector desde el motor de reglas")
def consultar(identificador: str, datos: Prueba, authorization: str | None = Header(default=None)):
    """Lo que usa «Consultar API» del motor de reglas: el lienzo, con sus valores de ejemplo, y cada ejecución, con los reales. Lo puede quien
    ORGANIZA (quien ejecuta procesos), no solo quien administra, y no anota la última prueba del conector. Devuelve lo de `probar` y además la
    respuesta interpretada (`json`). Contesta 200 aunque la API haya fallado: `ok`, `estatus` y `error` lo dicen."""
    actor = aislamiento.exigir_organizar(authorization, datos.tenant, "conector")
    try:
        return servicio.consultar(datos.tenant, identificador, datos.operacion, datos.parametros)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, datos.tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@router.post("/{identificador}/probar", summary="Llamar a una operación del conector y ver la respuesta")
def probar(identificador: str, datos: Prueba, authorization: str | None = Header(default=None)):
    """Hace el GET con los parámetros dados y la credencial guardada. Contesta 200 aunque la API haya fallado: `ok`, `estatus` y `error` lo
    dicen (solo es error de esta ruta lo que no deja llamar: el conector no existe, la operación no está expuesta, demasiadas llamadas)."""
    actor = aislamiento.exigir_administrar(authorization, datos.tenant, "conector")
    try:
        resultado, conector = servicio.probar(datos.tenant, identificador, datos.operacion, datos.parametros)
    except servicio.NoEncontrado as exc:
        raise _no_existe(actor, datos.tenant, identificador) from exc
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
    _anotar(auditoria.CONNECTOR_TESTED, actor, datos.tenant, conector=identificador, nombre=conector["nombre"], operacion=conector["operacion"],
            ok=resultado["ok"], estatus=resultado["estatus"])
    return resultado

"""Dominio: ejemplos CANDIDATOS — aprender de las correcciones (HU 8 de HITL, NEX-625, migración 0035; ver `servicios/ejemplos_candidatos.py`).

Dos familias de rutas, las dos detrás de la llave de servicio Y del JWT de la persona (HU11):

- `router_documentos` (bajo `/expedientes`): desde un documento ya revisado, saber si puede ser ejemplo candidato de su tipo y registrarlo.
  Saberlo, cualquiera que opere en la organización; registrarlo, quien organiza (`roles.PUEDEN_ORGANIZAR`: es quien corrige y verifica).
- `router` (bajo `/tipos-documentales`): los candidatos que esperan en un tipo, activarlos o descartarlos. Todo es de quien administra tipos
  documentales, igual que etiquetar un ejemplo.

## Qué se anota (auditoría)

`EXAMPLE_CANDIDATE_REGISTERED`, `EXAMPLE_CANDIDATE_ACTIVATED` y `EXAMPLE_CANDIDATE_DISCARDED`, con el documento, el tipo y el candidato.
"""

import logging

from fastapi import APIRouter, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from routers.errores import almacen_no_disponible
from servicios import aislamiento, auditoria, datos_extraidos
from servicios import ejemplos_candidatos as candidatos
from servicios import ejemplos_etiquetados as etiquetado
from servicios.almacen import ErrorAlmacen
from servicios.tipos_documentales_comun import NoEncontrado as TipoNoEncontrado

logger = logging.getLogger(__name__)

router = APIRouter()
router_documentos = APIRouter()

_DOCUMENTO_NO_EXISTE = "Ese documento no existe."


class Pedido(BaseModel):
    tenant: str = Field(..., description="La organización")


class Activacion(BaseModel):
    tenant: str = Field(..., description="La organización")
    ejemplo: str = Field(..., max_length=100, description="El id del documento de ejemplo del tipo (`documentosEjemplo[].id`) que ya tiene el archivo del candidato")


def _anotar(accion: str, actor: aislamiento.Actor, tenant: str, **datos) -> None:
    """El rastro nunca cambia la respuesta: si la bitácora falla, se avisa en el log y la operación sigue."""
    try:
        auditoria.registrar(accion, usuario_guid=actor.guid, sesionGuid=actor.sesion, tenant=tenant, **datos)
    except (ErrorAlmacen, OSError) as exc:
        logger.warning("No se pudo anotar %s en la bitácora de auditoría: %s", accion, exc)


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, datos_extraidos.SinBase):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    if isinstance(exc, datos_extraidos.DocumentoNoEncontrado):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE)
    if isinstance(exc, (candidatos.NoEncontrado, etiquetado.NoEncontrado, TipoNoEncontrado)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc) or "Ese tipo documental no existe.")
    if isinstance(exc, candidatos.Bloqueado):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail={"codigo": exc.codigo, "mensaje": str(exc)})
    if isinstance(exc, (candidatos.Invalido, etiquetado.Invalido)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, ErrorAlmacen):
        return almacen_no_disponible(exc)
    raise exc


_ERRORES = (
    datos_extraidos.SinBase, datos_extraidos.DocumentoNoEncontrado, candidatos.NoEncontrado, candidatos.Bloqueado, candidatos.Invalido,
    etiquetado.NoEncontrado, etiquetado.Invalido, TipoNoEncontrado, ErrorAlmacen,
)


# ── Desde el documento ──────────────────────────────────────────────────────────────────────────────


@router_documentos.get(
    "/documentos/{documento_id}/ejemplo-candidato",
    summary="¿Este documento puede ser ejemplo candidato de su tipo documental?",
    description=(
        "HU 8 de HITL (NEX-625, 0035). `puede`; si no, `bloqueo` con `codigo` y `mensaje`: `generico`, `sin_tipo`, `no_se_pudo_leer`, `sin_datos`, "
        "`tipo_borrado`, `otro_tipo` (se le cambió el tipo y aún no se lee con el nuevo), `pendientes` (le quedan campos por revisar), `formato`, "
        "`sin_campos`, o los dos que son un estado: `registrado` y `ya_es_ejemplo`. `tipoDocumental`: el de sus datos vigentes. `resumen`: cuántos "
        "campos se conservarían (`campos`), cuántos se CORRIGIERON (`corregidos`), cuántos solo se confirmaron con «Está bien» (`confirmados`: no "
        "son correcciones) y si una persona le cambió el tipo (`reclasificado`, `antes`). `candidato`: el que ya tiene, si tiene."
    ),
)
def situacion(documento_id: str, tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir(authorization, tenant, "documento")
    try:
        return candidatos.situacion(tenant, documento_id)
    except _ERRORES as exc:
        raise _error(exc) from exc


@router_documentos.post(
    "/documentos/{documento_id}/ejemplo-candidato",
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un documento revisado como ejemplo candidato",
    description=(
        "Deja el documento como ejemplo CANDIDATO del tipo documental de sus datos vigentes, con una foto de sus valores validados (corregidos o "
        "confirmados), quién y cuándo. No cambia nada de la extracción: espera a que quien administra el tipo lo active o lo descarte. Devuelve la "
        "situación como queda. 409 con `{codigo, mensaje}` si no se puede (las condiciones de `GET`). Pide el rol que organiza."
    ),
)
def registrar(documento_id: str, entrada: Pedido, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "documento")
    try:
        s = candidatos.registrar(entrada.tenant, documento_id, actor.guid)
    except _ERRORES as exc:
        raise _error(exc) from exc
    _anotar(
        auditoria.EXAMPLE_CANDIDATE_REGISTERED, actor, entrada.tenant, documentoId=documento_id, tipoId=s["tipoDocumental"]["id"],
        candidatoId=s["candidato"]["id"], corregidos=s["resumen"]["corregidos"], confirmados=s["resumen"]["confirmados"], reclasificado=s["resumen"]["reclasificado"],
    )
    return s


# ── Desde el tipo documental ─────────────────────────────────────────────────────────────────────────


@router.get(
    "/ejemplos-candidatos/pendientes",
    summary="Cuántos ejemplos candidatos esperan en cada tipo documental",
    description="`{pendientes: {tipoId: n}}`, solo los tipos con alguno. Pide el rol que administra tipos.",
)
def pendientes(tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir_administrar(authorization, tenant, "tipo_documental")
    return {"pendientes": candidatos.pendientes(tenant)}


@router.get(
    "/{tipo_id}/ejemplos-candidatos",
    summary="Los ejemplos candidatos que esperan en un tipo documental",
    description=(
        "Del más reciente al más viejo. Cada uno con su `documento` de origen (y el `expediente` donde está), quién lo registró y cuándo, cuántos "
        "valores se corrigieron y cuántos solo se confirmaron, si se le cambió el tipo (`reclasificado`, `antes`) y sus `campos`: `etiqueta`, `valor` "
        "(el validado), `extraido` (lo que se había leído), `origen` (`corregido`, `confirmado` o `ausente`), `revisado` (`corregido`, `esta_bien` o "
        "null) y `vigente` (sigue siendo un campo del tipo). Pide el rol que administra tipos."
    ),
)
def listar(tipo_id: str, tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir_administrar(authorization, tenant, "tipo_documental")
    try:
        return candidatos.de_tipo(tenant, tipo_id)
    except _ERRORES as exc:
        raise _error(exc) from exc


@router.post(
    "/{tipo_id}/ejemplos-candidatos/{candidato_id}/activacion",
    summary="Activar un ejemplo candidato",
    description=(
        "Los valores validados del candidato quedan como las etiquetas del documento de ejemplo `ejemplo`, que ya debe estar en el tipo con el mismo "
        "archivo (lo agrega la pantalla, igual que al subir un ejemplo). Desde entonces cuenta en la medición como cualquier ejemplo etiquetado. 409 "
        "si ese ejemplo no es el archivo del candidato, si ya tenía etiquetas o si el candidato ya se resolvió. Pide el rol que administra tipos."
    ),
)
def activar(tipo_id: str, candidato_id: str, entrada: Activacion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, entrada.tenant, "tipo_documental")
    try:
        r = candidatos.activar(entrada.tenant, tipo_id, candidato_id, entrada.ejemplo, actor.guid)
    except _ERRORES as exc:
        raise _error(exc) from exc
    _anotar(auditoria.EXAMPLE_CANDIDATE_ACTIVATED, actor, entrada.tenant, tipoId=tipo_id, candidatoId=candidato_id, ejemploId=entrada.ejemplo, documentoId=r["documentoId"])
    return r


@router.post(
    "/{tipo_id}/ejemplos-candidatos/{candidato_id}/descarte",
    summary="Descartar un ejemplo candidato",
    description="El candidato no se vuelve ejemplo. El documento se puede registrar otra vez más adelante. 409 si ya se resolvió. Pide el rol que administra tipos.",
)
def descartar(tipo_id: str, candidato_id: str, entrada: Pedido, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, entrada.tenant, "tipo_documental")
    try:
        r = candidatos.descartar(entrada.tenant, tipo_id, candidato_id, actor.guid)
    except _ERRORES as exc:
        raise _error(exc) from exc
    _anotar(auditoria.EXAMPLE_CANDIDATE_DISCARDED, actor, entrada.tenant, tipoId=tipo_id, candidatoId=candidato_id, documentoId=r["documentoId"])
    return r

"""Dominio: expedientes — conjuntos de documentos de una organización (ver `servicios/expedientes.py`).

Un expediente es un RECEPTÁCULO de documentos (desde el 2026-10-29 no tiene tipo): la carpeta de un cliente o de un caso. Tiene un nombre y
reúne documentos; un documento puede estar en ninguno (el «void»), en uno o en varios. Los documentos NACEN al entrar al sistema
(`servicios/documentos.py`), no aquí: este router solo los organiza.

**Sin grupos (Moibe, 2026-11-06: «en aras de la simplicidad por el momento también quitaremos grupos, léase que los expedientes no se agruparán en
Grupos y no se requiere el menú»).** Entre el 2026-11-03 y ese día cada expediente vivía en un GRUPO (`/grupos`: áreas, departamentos, trimestres…, que se
elegía al crearlo). Se quitaron: `POST /` pide solo `{tenant, nombre}` (si un cliente viejo todavía manda `grupoId`, se IGNORA en silencio: no falla ni se
guarda), el expediente ya no trae `grupo` en ninguna respuesta, y `/grupos…` y `PUT /{id}/grupo` ya no existen (404). Un expediente nuevo no depende de
nada más que de su nombre.

**Sin expedientes virtuales (Moibe, 2026-11-05: «voy a quitar los expedientes virtuales, ahora podremos meter el expediente completo a la ejecución de
un proceso»).** Entre el 2026-10-29 y ese día un expediente tenía dentro EXPEDIENTES VIRTUALES (`/expedientes/{id}/virtuales…`): grupitos de sus documentos,
instancias de un tipo de expediente virtual (`/tipos-expediente…`), que elegían qué documentos alimentaban a un proceso. Se quitaron las dos familias de
rutas y el clasificador dejó de meter documentos a ningún lado: un proceso corre sobre el expediente COMPLETO (`/ejecuciones`) y los tipos documentales que
dibuja en su lienzo declaran qué necesita. Un cliente que todavía llame a una de esas rutas recibe 404.

Todas las rutas van detrás de la llave de servicio y exigen TAMBIÉN el JWT de la persona (HU11): el tenant lo manda la petición y se
comprueba contra el registro, igual que en tipos documentales, procesos y bandeja.

## Quién puede qué

- **Leer** (listar, ver un expediente, listar documentos): cualquiera que opere en la organización.
- **Organizar** (crear o BORRAR un expediente, meter o sacar un documento, o SUBIRLE un archivo directo): `roles.PUEDEN_ORGANIZAR`
  (Administrador, Supervisor, Analista y Operador); Compliance, Auditor y Viewer reciben 403 `sin_permiso`. Es una propuesta de producto
  pendiente de confirmar con César.

## Qué se anota (auditoría)

`CASE_CREATED`, `CASE_DOCUMENT_ADDED` (también al subir un archivo directo a un expediente, con `subida: true`) `CASE_DOCUMENT_REMOVED` y `CASE_DELETED`
(borrar el expediente entero, con cuántos documentos tenía), con quién lo hizo. Meter un documento que ya estaba no repite el rastro. (Las acciones `VIRTUAL_CASE_*`, `CASE_TYPE_*` y `CASE_GROUP_*` de antes ya no se
escriben; las que quedaron en la bitácora se siguen leyendo, y los `CASE_CREATED` del 2026-11-03 al 2026-11-06 conservan su `grupoId` y `grupoNombre`.)

## El clasificador al subir

Subir un archivo a un expediente lo CLASIFICA en la misma llamada (`clasificacion` en la respuesta): se gasta lo que cuestan las dos primeras
páginas en Document AI, pero el archivo ya queda con su tipo documental (la clasificación se guarda y es lo que dice de qué tipo es cada documento: el
detalle del expediente lo muestra en `tipoDocumental`). Desde el 2026-11-05 clasificar ya NO mete el documento a ningún lado; lo mismo pasa con
`/ia/clasificar` con `documento`. Nada de eso puede tumbar la subida: sin clasificador, si Document AI falla o tarda, el archivo se sube igual, sin tipo,
y la respuesta dice qué pasó.

## La extracción al subir (Moibe, 2026-11-06)

Justo después de clasificar, si el clasificador reconoció un tipo, se EXTRAEN los datos del archivo (`extraccion` en la respuesta) con el procesador de ese
tipo y se guardan igual que desde `/ia/extraer` (`datos_extraidos.registrar_extraccion`): es lo que leen los procesos, que antes no encontraban nada en
los archivos subidos directo a un expediente (solo el pipeline de las bandejas extraía; Moibe: «cuando corremos los archivos en las bandejas sí se
extraen los datos, pero en expedientes no»). Las condiciones: el clasificador reconoció un tipo, y ese tipo está ACTIVO y tiene procesador; nada más. Desde
el 2026-11-06 el paso «Calibrar» de los tipos documentales ya no existe (Moibe decidió quitarlo), así que un tipo activo con procesador extrae en cuanto está
activo, y el `calibradoEn` que un tipo viejo todavía traiga en su caja se ignora. Cuesta una
llamada más a Document AI por archivo reconocido. Tampoco puede tumbar la subida: si no se puede, el archivo queda subido con su tipo y `extraccion.estado`
dice por qué (`sin_procesador`, `error`, `no_extraido`…). Los archivos subidos ANTES de este cambio no se extraen solos.

## Duplicados (Moibe, 2026-11-03; sobre el expediente entero desde el 2026-11-05)

Dos o más documentos del mismo tipo documental en un expediente son un DUPLICADO: no se sabe cuál es «el INE», así que un proceso que usa ese tipo no
corre sobre el expediente hasta que quede uno. `GET /{id}` los marca: cada documento trae `duplicado` y el expediente trae `duplicados` (por tipo, con
sus documentos). Es solo una marca informativa que se calcula al leer (`expedientes.duplicados`), no se guarda: sacar uno la quita sola.

## Lo que NO hace todavía

No renombra expedientes (borrarlos sí, desde el 2026-11-10: `DELETE /expedientes/{id}`) y no tiene estado ni folio. Se agregan cuando haga falta.

## Descartes (HU 4 de HITL, NEX-621, migración 0030)

Sacar un documento es DESCARTARLO: sale del expediente pero queda a la vista en `descartados`, con quién, cuándo, por qué y, si se eligió otro o se
reemplazó, a favor de cuál; «devolución» lo vuelve a meter. Con un tipo documental repetido, «eleccion» dice cuál se usa y descarta los demás. Un
documento que no se pudo leer se puede volver a procesar («reproceso», desde el archivo guardado) o reemplazar por otro archivo («reemplazo»).

## Clasificación dudosa (HU 4 de HITL, entrega 2, migración 0031)

Cada documento del detalle trae `clasificacion` (la última: tipo, confianza, `porPersona`, los tipos `alternativas` cercanos y `dudosa`, que es del
modelo con menos de 75 %). «tipo» la resuelve una persona: confirma el tipo que tiene o elige otro, y con otro se vuelve a extraer.

## Tipo elegido a mano (NEX-676)

Un documento que se leyó con un tipo que el clasificador NO había dicho no se da por válido solo: queda «En duda» (`verificacion.tipoAMano`, con quién lo
eligió, cuándo, qué había dicho el clasificador y, si la comprobación del documento encontró algo, el motivo) hasta que alguien confirme que sí es, con la
misma ruta «tipo», o marque el documento como verificado. Aplica a lo que se extrae desde entonces; lo de antes no cambia de estado.

## Formato contra los ejemplos del tipo (NEX-677)

Al leer un documento, su formato se compara con los ejemplos de referencia activos de su tipo (`servicios/verificar_formato.py`), a la vez que se extraen sus
datos. `verificacion.formato` lo dice: `verificado`, `distinto` (queda «En duda» hasta que alguien confirme que sí es de ese tipo, con la ruta «tipo», o lo marque
como verificado) o `sin_verificar`, con su causa (el tipo no tiene ejemplos activos, o no se pudo comparar).

## Documento sin tipo y archivo con varios documentos (HU 4 de HITL, entrega 3, migración 0032)

Un documento sin tipo trae `generico`: lo que «deteccion» le leyó con Gemini (pares campo: valor), y si alguien lo aceptó («generico»), quedó
«Revisado · Genérico» con esos valores, que ya no se editan ni entran a procesos. «separacion» parte un PDF por rangos de páginas en documentos nuevos
(se clasifican y se extraen) y descarta el original como `separado`.
"""

import asyncio
import io
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from config import SQLSERVER_HOST
from errores import SinClasificador
from routers.archivos import guardar_subida
from routers import ia as ia_router
from routers.bandeja import MIME_BANDEJA
from routers.errores import almacen_no_disponible
from servicios import aislamiento, almacen, auditoria, clasificadores, datos_extraidos, documentos, ejecuciones, expedientes, ia, tipos_documentales
from servicios import comprobar_documento, generico, metadatos_archivo, separar, verificar_formato
from servicios.almacen import ErrorAlmacen
from servicios.ubicar_campos import ErrorUbicar
from servicios.subidas import normalizar_tipo

logger = logging.getLogger(__name__)

router = APIRouter()

#: Cuánto se espera al clasificador al subir un archivo (segundos). Pasado ese tiempo el archivo ya está subido y se queda sin clasificar: subir
#: nunca se cuelga esperando a Google (el BFF espera 130 s y Document AI suele contestar en pocos segundos).
ESPERA_CLASIFICAR_AL_SUBIR = 60
# Y lo que se espera a que EXTRAIGA (2026-11-06). Clasificar + extraer tienen que caber en el tiempo de espera del puente del front (130 s).
ESPERA_EXTRAER_AL_SUBIR = 60

_NO_EXISTE = "Ese expediente no existe."
_DOCUMENTO_NO_EXISTE = "Ese documento no existe."
_DOCUMENTO_NO_ESTA = "Ese documento no está en el expediente."


class NuevoExpediente(BaseModel):
    # Solo estos dos campos. Un cliente viejo que todavía manda `grupoId` (los grupos se quitaron el 2026-11-06) no falla: pydantic ignora lo que el
    # modelo no declara, y así el front de antes sigue creando expedientes unos segundos entre el despliegue de este back y el del front nuevo.
    tenant: str = Field(..., description="La organización a la que pertenece el expediente")
    nombre: str = Field(..., description="Cómo se llama el expediente (hasta 200 caracteres)")


def _anotar(accion: str, actor: aislamiento.Actor, tenant: str, **datos) -> None:
    """El rastro nunca cambia la respuesta: si la bitácora falla, se avisa en el log y la operación sigue."""
    try:
        auditoria.registrar(accion, usuario_guid=actor.guid, sesionGuid=actor.sesion, tenant=tenant, **datos)
    except (ErrorAlmacen, OSError) as exc:
        logger.warning("No se pudo anotar %s en la bitácora de auditoría: %s", accion, exc)


def _tenant_invalido(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get(
    "/",
    tags=["Expedientes"],
    summary="Listar los expedientes de una organización",
    description=(
        "Todos los expedientes de la organización, en el orden de su creación, cada uno con cuántos documentos tiene "
        "(`totalDocumentos`) y cuánto pesan en total (`tamanoBytes`). Con `con_revision=true` (NEX-668) cada uno trae además `revision`, la misma que al "
        "abrirlo: `estado` (`listo`, `con_dudas`, o `null` si no tiene documentos o ninguno se ha procesado) y `porRevisar`, cuántos de sus documentos "
        "necesitan revisión."
    ),
)
def listar(
    tenant: str = Query(..., description="La organización"),
    con_revision: bool = Query(False, description="`true` = cada expediente con su `revision`. Lee el estado de todos sus documentos: pedirla solo si se enseña"),
    authorization: str | None = Header(default=None),
):
    aislamiento.exigir(authorization, tenant, "expediente")
    try:
        lista = expedientes.listar(tenant)
        return {"expedientes": _con_revision(tenant, lista) if con_revision else lista}
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc


def _con_revision(tenant: str, lista: list[dict]) -> list[dict]:
    """Los expedientes de la lista con su `revision` (NEX-668). Se calcula con las MISMAS funciones que el detalle, de todos los documentos de una vez, para
    que la lista y el expediente abierto nunca digan cosas distintas. Si la lectura falla, la lista se entrega igual, sin ella."""
    try:
        docs = _con_estado(tenant, _con_tipo(tenant, expedientes.listar_documentos(tenant, sin_expediente=False)))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer qué expedientes necesitan revisión")
        return lista
    admiten = _que_admiten_varios(tenant)
    suyos: dict[str, list[dict]] = {}
    for d in docs:
        for e in d["expedientes"]:
            suyos.setdefault(e["id"], []).append(d)
    return [{**e, "revision": expedientes.revision(_con_repetidos(suyos.get(e["id"], []), admiten)[0])} for e in lista]


@router.post(
    "/",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="Crear un expediente",
    description=(
        "Crea un expediente vacío con ese nombre. Dos expedientes pueden llamarse igual. No tiene tipo ni grupo (los grupos se quitaron el 2026-11-06: "
        "si el cuerpo trae `grupoId`, se ignora)."
    ),
)
def crear(entrada: NuevoExpediente, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    try:
        creado = expedientes.crear(entrada.tenant, entrada.nombre, actor.guid)
    except expedientes.ExpedienteInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    _anotar(auditoria.CASE_CREATED, actor, entrada.tenant, expedienteId=creado["id"], nombre=creado["nombre"])
    return creado


# Va ANTES de `/{expediente_id}`: si no, «documentos» se tomaría por el id de un expediente. Cuelga de /expedientes y no de /documentos
# porque ese prefijo ya es del grupo que habla con SQL Server (`routers/documentos.py`).
@router.get(
    "/documentos",
    tags=["Expedientes"],
    summary="Listar los documentos de una organización y en qué expedientes están",
    description=(
        "Los documentos de la organización, del más viejo al más nuevo, cada uno con los expedientes en que está (`id` y `nombre`). "
        "Con `sin_expediente=true`, solo los que no están en ninguno (el void); con `false`, solo los que están en al menos uno. "
        "Cada documento trae su `tipoDocumental` y su `verificacion`, la misma que al ver un expediente (`null` si nunca se ha intentado extraer), "
        "con `sinValor`, `datoInvalido` y `confianzaBaja`: de los campos que siguen pidiendo revisión, cuántos vinieron sin valor, cuántos con un dato que no "
        "puede ser (NEX-675: un RFC, CURP, folio fiscal, clave de elector o fecha imposibles, o un total que no cuadra) y cuántos con confianza menor a su umbral, "
        "y `tipoAMano` (NEX-676, como al ver un expediente). También su `clasificacion` y su `generico`, como al ver un expediente: con ellos se sabe que uno sin tipo "
        "documental, o de clasificación dudosa, está en duda. Aquí `generico` solo dice si se aceptó (`aceptado`)."
    ),
)
def listar_documentos(
    tenant: str = Query(..., description="La organización"),
    sin_expediente: bool | None = Query(None, description="`true` = solo el void; `false` = solo los que están en algún expediente"),
    authorization: str | None = Header(default=None),
):
    aislamiento.exigir(authorization, tenant, "expediente")
    try:
        docs = _con_tipo(tenant, expedientes.listar_documentos(tenant, sin_expediente))
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    # HU 2 de HITL (NEX-619, 2026-12-11): «Archivos procesados» filtra lo que requiere revisión y lo ordena por motivo. Desde el 2026-12-28 (QA) lo decide con lo
    # MISMO que el expediente: sin la clasificación, un documento sin tipo salía aquí sin estado ni motivo y en su expediente «En duda».
    return {"documentos": [_en_lista(d) for d in _con_estado(tenant, docs)]}


#: De cuántos documentos se dice el estado en una consulta.
MAX_ESTADOS = 100


@router.get(
    "/documentos/estados",
    tags=["Expedientes"],
    summary="En qué estado están unos documentos",
    description=(
        "De cada documento de `ids` (hasta 100), lo que dice en qué estado está: `tipoDocumental`, `verificacion`, `clasificacion` y `generico`, igual que en "
        "`GET /expedientes/documentos`. Con esto la pantalla de inicio dice lo mismo que «Archivos procesados» de lo que se acaba de procesar. Un documento que no "
        "existe o es de otra organización viene con todo en `null`, como uno que nunca se ha procesado."
    ),
)
def estados_de_documentos(
    tenant: str = Query(..., description="La organización"),
    ids: list[str] = Query(..., min_length=1, max_length=MAX_ESTADOS, description="Los documentos (`documento-…`), repitiendo el parámetro"),
    authorization: str | None = Header(default=None),
):
    aislamiento.exigir(authorization, tenant, "expediente")
    return {"documentos": [_en_lista(d) for d in _con_estado(tenant, _con_tipo(tenant, [{"id": i} for i in dict.fromkeys(ids)]))]}


def _en_lista(d: dict) -> dict:
    """Un documento de `_con_estado` para una lista de la organización, siempre con las mismas llaves. De lo detectado en uno sin tipo va solo si se aceptó: sus
    valores se piden al abrirlo."""
    return {**d, "verificacion": d.get("verificacion"), "generico": {"aceptado": d["generico"]["aceptado"]} if d.get("generico") else None}


def _que_admiten_varios(tenant: str) -> frozenset[str]:
    """Los tipos que admiten varios documentos por expediente (HU 4 de HITL). Si la lectura falla, ninguno: se marcan repetidos como antes."""
    try:
        return tipos_documentales.que_admiten_varios(tenant)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer los tipos documentales")
        return frozenset()


def _con_tipo(tenant: str, docs: list[dict]) -> list[dict]:
    """Cada documento con `tipoDocumental`: el de su última extracción o, si no se ha extraído, el de su última clasificación (`null` si no
    se sabe). Si la lectura falla, los documentos se entregan igual, sin él."""
    try:
        tipos = datos_extraidos.tipos_de(tenant, [d["id"] for d in docs])
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental de los documentos")
        tipos = {}
    return [{**d, "tipoDocumental": tipos.get(d["id"])} for d in docs]


class Correccion(BaseModel):
    tenant: str = Field(..., description="La organización")
    ruta: str = Field(..., description="El campo, como lo da `campos[].ruta` (`rfc`, `domicilio.calle`, `accionistas[2].nombre`)")
    valor: str = Field(..., description="El valor correcto")
    motivo: str | None = Field(None, description="Opcional. Por qué se corrige (hasta 500 caracteres)")


@router.get(
    "/documentos/{documento_id}/datos",
    tags=["Expedientes"],
    summary="Lo que se sabe de un documento: su clasificación y sus datos extraídos",
    description=(
        "`clasificacion`: lo último que dijo el clasificador (categoría, tipo documental, confianza). `extraccion`: la última corrida de "
        "extracción, aunque haya fallado (tipo documental y la revisión de su configuración, procesador y versión, estado, confianzas, "
        "cuántas corridas lleva). `campos`: los VIGENTES, uno por campo, de la última corrida que terminó; cada uno con `valor` (el "
        "normalizado o su última corrección), `valorCrudo`, `confianza` 0-100, `pagina`, y `motivoSinValor` cuando el campo se pedía y no "
        "apareció, y `correccionTrasladadaDe` cuando su corrección a mano se hizo en una extracción anterior y pasó a esta al reprocesar "
        "(NEX-614); un campo corregido trae además `corregidoPorNombre` (quién, con su nombre) y `motivoCorreccion`. `correccionesSinTrasladar`: las correcciones de la extracción anterior que NO pasaron a la vigente (`ruta`, `valor`, "
        "`motivo`: `campo_ausente`, `fila_distinta` u `otro_tipo`, `deExtraccion`, `corregidoPor`), para avisarlo. "
        "HU 3 de HITL (0029): cada campo trae `pideRevision` (`sin_valor`, `dato_invalido`, `confianza_baja` o null, según lo que LEYÓ la extracción) y `revision` "
        "(`como`: `corregido` o `esta_bien`, `en`, `porNombre`; null si nadie lo ha revisado desde la última reapertura): pendiente es lo primero sin "
        "lo segundo. `verificacion`: el estado del documento, el mismo de las listas. `historialRevision`: verificar, reabrir, correcciones, «Está "
        "bien» y quién eligió (`tipo_elegido`) o confirmó (`tipo_confirmado`) su tipo documental, de lo más reciente a lo más viejo (`accion`, `en`, "
        "`porNombre`, `campo`, `valor`, `motivo`, `pedia`). "
        "NEX-675: `alerta` (`{regla, detalle}` o null) dice qué tiene de imposible el dato, con una frase que cita el valor: aparte de la confianza con que se "
        "leyó, que puede ser del 100 %. `regla`: `rfc`, `curp`, `curp_digito`, `folio_fiscal`, `clave_elector`, `fecha` o `total`. Sigue ahí mientras el valor de hoy sea "
        "imposible, aunque alguien le haya dicho «Está bien»; corregirlo a un valor posible la quita. Qué regla le toca a cada campo lo dicen su nombre y su tipo de "
        "dato, o la `validacion` que se le ponga en el tipo documental (una regla, o `ninguna`). Solo se juzgan las extracciones hechas desde que existen estas "
        "reglas: un documento procesado antes no cambia de estado hasta que se vuelve a procesar. "
        "NEX-681: `metadatosArchivo` es lo que el archivo dice de sí mismo, `{creadoEn, modificadoEn, programa}`: cuándo se creó, cuándo se modificó (ISO 8601, con "
        "su desfase solo si el archivo lo trae) y con qué programa o equipo. Cada uno es `null` si el archivo no lo trae; los tres en `null`: no trae metadatos. El "
        "objeto entero es `null` si no se pudieron leer (dañado, con contraseña, o el almacén no contesta). Son informativos: no cambian el estado del documento. "
        "Salen de la última extracción o, si esa no los guardó (es anterior, falló, o el documento no es de ningún tipo), del archivo guardado, en el momento. "
        "Lo demás, todo `null`/vacío si el documento no se ha procesado desde que se guardan (migración 0007)."
    ),
)
async def datos_de_documento(documento_id: str, tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir(authorization, tenant, "documento")
    try:
        datos = await run_in_threadpool(datos_extraidos.de_documento, tenant, documento_id)
    except datos_extraidos.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    if datos["metadatosArchivo"] is None and datos["documento"]:
        # Leerlos no gasta nada (no va a Document AI), así que un documento de antes también los dice, sin volver a procesarlo.
        datos["metadatosArchivo"] = await metadatos_archivo.revisar_guardado(datos["documento"]["rutaRelativa"])
    return datos


@router.post(
    "/documentos/{documento_id}/datos/correcciones",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="Corregir a mano un dato extraído",
    description=(
        "Corrige el valor VIGENTE de un campo del documento. El dato extraído no se toca: la corrección queda aparte, con quién y cuándo, y "
        "desde ese momento es el valor vigente. Devuelve el campo como queda. Solo vive en SQL: sin base responde 503."
    ),
)
def corregir_dato(documento_id: str, entrada: Correccion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "documento")
    try:
        campo = datos_extraidos.corregir(entrada.tenant, documento_id, entrada.ruta, entrada.valor, entrada.motivo, actor.guid)
    except datos_extraidos.SinBase as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except datos_extraidos.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    except datos_extraidos.CampoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese documento no tiene ese campo en su extracción vigente.") from exc
    except datos_extraidos.CorreccionInvalida as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _anotar(auditoria.FIELD_CORRECTED, actor, entrada.tenant, documentoId=documento_id, ruta=entrada.ruta)
    return campo


class Verificacion(BaseModel):
    tenant: str = Field(..., description="La organización")


class Confirmacion(BaseModel):
    tenant: str = Field(..., description="La organización")
    ruta: str = Field(..., description="El campo, como lo da `campos[].ruta`")


@router.post(
    "/documentos/{documento_id}/datos/verificacion",
    tags=["Expedientes"],
    summary="Dar por verificado un documento",
    description=(
        "Da por verificados los datos de la extracción VIGENTE del documento, se hayan corregido campos o no (0027). Queda quién y cuándo, si la extracción "
        "pedía verificación (algún campo sin valor o con confianza menor a su umbral, 75 si no tiene, corregido o no; o su tipo documental, si se eligió a mano: "
        "NEX-676) y cuántos campos la pidieron. Si el "
        "documento se vuelve a extraer, lo nuevo ya no está verificado. Devuelve el estado como queda (`estado`: `verificado` o `verificado_sin_solicitud`, "
        "`pendientes`, `solicitados`, `verificadoEn`, `verificadoPor`, `verificadoPorNombre`). Sin datos extraídos: 409. Solo vive en SQL: sin base responde 503."
    ),
)
def verificar_documento(documento_id: str, entrada: Verificacion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "documento")
    try:
        estado = datos_extraidos.verificar(entrada.tenant, documento_id, actor.guid)
    except datos_extraidos.SinBase as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except datos_extraidos.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    except datos_extraidos.SinExtraccion as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ese documento todavía no tiene datos extraídos: no hay nada que verificar.") from exc
    _anotar(auditoria.DOCUMENT_VERIFIED, actor, entrada.tenant, documentoId=documento_id, solicitada=estado["estado"] == datos_extraidos.VERIFICADO, campos=estado["solicitados"])
    return estado


@router.post(
    "/documentos/{documento_id}/datos/confirmaciones",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="«Está bien»: dar por bueno un campo que pide revisión",
    description=(
        "HU 3 de HITL (NEX-620, 0029). Una persona dice que el valor vigente de un campo que pide revisión (sin valor, o con confianza menor a su "
        "umbral) es correcto, sin cambiarlo: queda quién, cuándo y el valor que tenía, y el campo deja de pedir revisión. NO es una corrección: el "
        "valor no cambia. Cuando ya no queda ningún campo por revisar, el documento queda «Revisado». Devuelve el campo como queda. Un campo que no "
        "pide revisión: 409. Solo vive en SQL: sin base responde 503."
    ),
)
def confirmar_dato(documento_id: str, entrada: Confirmacion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "documento")
    try:
        campo = datos_extraidos.confirmar(entrada.tenant, documento_id, entrada.ruta, actor.guid)
    except datos_extraidos.SinBase as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except datos_extraidos.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    except datos_extraidos.CampoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese documento no tiene ese campo en su extracción vigente.") from exc
    except datos_extraidos.CampoSinDuda as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ese campo no pide revisión: no hace falta decir que está bien.") from exc
    _anotar(auditoria.FIELD_CONFIRMED, actor, entrada.tenant, documentoId=documento_id, ruta=entrada.ruta)
    return campo


@router.post(
    "/documentos/{documento_id}/datos/reapertura",
    tags=["Expedientes"],
    summary="Reabrir un documento revisado",
    description=(
        "HU 3 de HITL (NEX-620, 0029). Un documento «Revisado» vuelve a lo que digan sus campos: «En duda» (`requiere_verificacion`) si alguno pedía "
        "revisión (o si su tipo documental se eligió a mano: NEX-676), o «Procesado» si nada. Nada se borra: la verificación, las correcciones y los «Está bien» de antes se quedan en el historial, "
        "pero dejan de contar; los valores corregidos se conservan. Queda quién y cuándo. Devuelve el estado como queda, con `reabiertoEn` y "
        "`reabiertoPorNombre`. Un documento que no está «Revisado»: 409. Solo vive en SQL: sin base responde 503."
    ),
)
def reabrir_documento(documento_id: str, entrada: Verificacion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "documento")
    try:
        estado = datos_extraidos.reabrir(entrada.tenant, documento_id, actor.guid)
    except datos_extraidos.SinBase as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except datos_extraidos.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    except datos_extraidos.NoRevisado as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Ese documento no está revisado: no hay nada que reabrir.") from exc
    _anotar(auditoria.DOCUMENT_REOPENED, actor, entrada.tenant, documentoId=documento_id, estado=estado["estado"], campos=estado["pendientes"])
    return estado


@router.post(
    "/documentos",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="Registrar el documento de una carga manual",
    description=(
        "Lo que la persona carga a mano en el Pipeline del front también es un documento de su organización, igual que lo que un "
        "cliente manda por la API: guarda los bytes en el almacén y anota el documento con `canal: MANUAL`, que es lo que lo hace "
        "aparecer en «Archivos procesados». Mismo formato que acepta la bandeja (PDF, JPEG, PNG y TIFF) y mismos límites de tamaño. "
        "Subir dos veces el mismo archivo crea DOS documentos que comparten los bytes, como por la API."
    ),
)
def registrar_documento_manual(
    archivo: UploadFile = File(...),
    tenant: str = Form(..., description="La organización de quien carga"),
    sha256: str | None = Form(None, description="Opcional. El SHA-256 del archivo, para verificar la transferencia.", examples=[""]),
    authorization: str | None = Header(default=None),
):
    # Quien carga a mano es una persona de la organización, no un cliente con API Key: se le exige la sesión, igual que a `/archivos`.
    aislamiento.exigir(authorization, tenant, "documento")
    mime = normalizar_tipo(archivo.content_type)
    if mime not in MIME_BANDEJA:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Formato no admitido. Se aceptan PDF, JPEG, PNG y TIFF.",
        )
    guardado = guardar_subida(archivo, tenant, sha256)
    try:
        return documentos.nacer(tenant, guardado, mime, archivo.filename or "", "MANUAL", None)
    except ErrorAlmacen as exc:
        # Los bytes ya quedaron en el almacén; sin registro son un objeto suelto, barato y deduplicado: reintentar lo registra.
        raise almacen_no_disponible(exc) from exc


@router.get(
    "/{expediente_id}",
    tags=["Expedientes"],
    summary="Ver un expediente con sus documentos",
    description=(
        "El expediente y sus documentos completos, en el orden en que se agregaron. Cada documento trae su `tipoDocumental` (el de su última extracción "
        "o, si no se ha extraído, el de su última clasificación; `null` si no se sabe) y `duplicado`: hay OTRO documento del mismo tipo en ESTE expediente. "
        "El expediente trae `duplicados`: los tipos que tienen dos o más documentos, con cuáles son (`[{tipoId, tipoNombre, documentos: [{id, nombre}]}]`). "
        "Son marcas informativas que se calculan al leer: no se guardan y sacar un documento las quita. Cada documento trae también `verificacion` (0027): "
        "`estado` (`requiere_verificacion`, `verificado`, `verificado_sin_solicitud`, `sin_pendientes` o `no_se_pudo_leer`: se intentó extraer y no quedó ningún "
        "dato; trae `extraccion`, el estado de ese intento, y `motivo` si falló), `pendientes`, `solicitados`, `sinValor`, `datoInvalido` y `confianzaBaja` (el motivo de "
        "los pendientes), `verificadoEn`, "
        "`verificadoPor`, `verificadoPorNombre` y `porCorrecciones`; `null` si nunca se ha intentado extraer. `verificacion.tipoAMano` (NEX-676): `null`, o que se "
        "leyó con un tipo documental que el clasificador no había dicho, lo que también pide revisión aunque no quede ningún campo pendiente: `pendiente` (nadie "
        "ha confirmado que sí es), `elegidoEn`, `elegidoPor`, `elegidoPorNombre`, `clasificador` (`{tipoNombre, confianza, tipoBorrado}`: lo que había dicho, con "
        "`tipoNombre` nulo si no lo reconoció; `null` si nunca se pudo clasificar), `motivo` (por qué dudar, si la comprobación del documento encontró algo) y "
        "`confirmadoEn`, `confirmadoPor`, `confirmadoPorNombre`. `verificacion.formato` (NEX-677): `null` si se leyó antes de que existiera, o cómo salió contra los "
        "ejemplos de referencia del tipo: `estado` (`verificado`, `distinto`: también pide revisión, o `sin_verificar`), `causa` si no se verificó (`sin_ejemplos`, "
        "`ejemplos_apagados`, `no_comparable`, `no_disponible`), `coincidencia` y `umbral` (0-100, el que había al leerlo), `ejemplos`, `distintos` (en qué: `encabezado`, "
        "`distribucion`, `rotulos`, `graficos`, `diseno`), `pendiente` y `confirmadoEn`, `confirmadoPor`, `confirmadoPorNombre`. Un tipo documental que admite varios "
        "documentos por expediente (`admiteVarios`) no se marca repetido. HU 4 de HITL (0030): `descartados` son los documentos que salieron del "
        "expediente y siguen a la vista, cada uno con su `descarte` (`tipo`: `manual`, `otro_elegido` o `reemplazado`; `motivo`, `descartadoEn`, "
        "`descartadoPor`, `descartadoPorNombre` y `aFavorDe` `{id, nombre}`), del más reciente al más viejo. `revision` (NEX-668): el `estado` del "
        "expediente (`listo`, `con_dudas` o `null`) y `porRevisar`, cuántos documentos necesitan revisión. Un documento que ni siquiera se pudo clasificar "
        "(el archivo no abre, el servicio no contestó) también es `no_se_pudo_leer`, con su `motivo` y `extraccion` en `null` (NEX-664). "
        "Historia B (NEX-678): cada documento trae `verificacionAlCargar`: `null` si su tipo documental no tiene una verificación al cargar y nunca se verificó; "
        "si no, `{procesoId, ultima}`, con el proceso con que su tipo se verifica hoy (`null` si ya no tiene) y su verificación más reciente "
        "(`{ejecucionId, proceso, caso, texto, ejecutadaEn, causa, decision, porDecidir, desactualizada}`; `caso`: `si` cumple, `alerta` cumple con alerta, "
        "`no` no cumple, `sin` faltan datos, con su `causa`; `desactualizada`: lo que el documento cambió después de verificarse, `null` si nada), `null` si "
        "todavía no se verifica."
    ),
)
def ver(expediente_id: str, tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir(authorization, tenant, "expediente")
    try:
        detalle = expedientes.obtener(tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    docs = _con_estado(tenant, _con_tipo(tenant, detalle.get("documentos") or []))
    # Duplicados (Moibe, 2026-11-03, sobre el expediente entero desde el 2026-11-05): dos documentos del mismo tipo y no se sabe cuál es «el INE».
    # Cada documento dice si es uno de ellos y el expediente dice cuáles tipos tiene repetidos. Se calcula al leer: no se guarda nada. Un tipo que
    # admite varios documentos por expediente (HU 4 de HITL) no cuenta.
    docs, repetidos = _con_repetidos(docs, _que_admiten_varios(tenant))
    docs = _con_verificacion_al_cargar(tenant, expediente_id, docs)
    # Los descartados (HU 4 de HITL, 0030): ya no están en el expediente, pero se enseñan aparte, con quién, cuándo y por qué, y se pueden devolver.
    try:
        fuera = expedientes.descartados(tenant, expediente_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudieron leer los descartados del expediente")
        fuera = []
    return {**detalle, "documentos": docs, "duplicados": repetidos, "descartados": fuera, "revision": expedientes.revision(docs)}


def _con_verificacion_al_cargar(tenant: str, expediente_id: str, docs: list[dict]) -> list[dict]:
    """Historia B (NEX-678): cada documento de UN expediente con `verificacionAlCargar`. `null` si su tipo documental no tiene una verificación al cargar
    y el documento nunca se verificó; si no, `{procesoId, ultima}`: `procesoId` es el proceso con que su tipo se verifica HOY (`null` si ya no tiene) y
    `ultima` es su verificación más reciente (`ejecuciones.verificaciones_de`: con qué caso terminó, la causa si faltaron datos, cuándo), `null` si
    todavía no se verifica. Si la lectura falla, los documentos se entregan igual y SIN esa llave."""
    try:
        configuradas = tipos_documentales.verificaciones_al_cargar(tenant)
        ultimas = ejecuciones.verificaciones_de(tenant, expediente_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la verificación al cargar de los documentos")
        return docs
    if not configuradas and not ultimas:
        return [{**d, "verificacionAlCargar": None} for d in docs]
    salida = []
    for d in docs:
        proceso = configuradas.get((d.get("tipoDocumental") or {}).get("id"))
        ultima = ultimas.get(d["id"])
        salida.append({**d, "verificacionAlCargar": {"procesoId": proceso, "ultima": ultima} if proceso or ultima else None})
    return salida


async def _verificacion_al_cargar(tenant: str, clasificacion: dict | None, extraccion: dict | None) -> dict | None:
    """Historia B (NEX-678): si el documento que acaba de extraerse es de un tipo documental con «verificación al cargar», con qué proceso se verifica
    (`{procesoId}`); si no, `None`. Es solo el AVISO: el back no corre reglas (ver `servicios/ejecuciones.py`), así que quien llamó, el servidor del
    front, ejecuta ese proceso sobre el documento (`GET /ejecuciones/preparar?documento=…`) y guarda lo que salió, sin que la persona haga nada. Solo
    cuando la extracción dejó algo que verificar (`extraido` o `no_reconocido`): si falló, se verifica cuando se vuelva a procesar. Nunca levanta."""
    if not extraccion or extraccion.get("estado") not in ("extraido", "no_reconocido"):
        return None
    tipo_id = ((clasificacion or {}).get("tipo") or {}).get("id")
    if not tipo_id:
        return None
    try:
        proceso = tipos_documentales.verificacion_al_cargar(await run_in_threadpool(tipos_documentales.obtener, tenant, tipo_id))
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la verificación al cargar del tipo documental %s", tipo_id)
        return None
    return {"procesoId": proceso} if proceso else None


def _verificacion_al_agregar(tenant: str, documento_id: str) -> dict | None:
    """Historia B (NEX-678): lo mismo cuando el documento ya venía procesado y entra al expediente desde «Archivos procesados». Aquí no hay una extracción
    recién hecha que mirar, así que se mira lo guardado: su tipo documental y que su último intento no haya fallado (como al subirlo, uno que se extrajo sin
    reconocer sus campos sí se verifica). Nunca levanta."""
    try:
        tipo_id = ((_con_tipo(tenant, [{"id": documento_id}])[0]).get("tipoDocumental") or {}).get("id")
        proceso = tipos_documentales.verificacion_al_cargar(tipos_documentales.obtener(tenant, tipo_id)) if tipo_id else None
        if not proceso:
            return None
        leido = datos_extraidos.verificaciones_de(tenant, [documento_id]).get(documento_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la verificación al cargar del documento %s", documento_id)
        return None
    if leido is None or (leido["estado"] == datos_extraidos.NO_SE_PUDO_LEER and leido["extraccion"] not in ("ok", "no_reconocido")):
        return None
    return {"procesoId": proceso}


def _con_repetidos(docs: list[dict], admiten_varios: frozenset[str]) -> tuple[list[dict], list[dict]]:
    """Los documentos de UN expediente con `duplicado` (hay otro del mismo tipo), y los tipos repetidos."""
    repetidos = expedientes.duplicados(docs, admiten_varios)
    marcados = {d["id"] for grupo in repetidos for d in grupo["documentos"]}
    return [{**d, "duplicado": d["id"] in marcados} for d in docs], repetidos


def _con_estado(tenant: str, docs: list[dict]) -> list[dict]:
    """Cada documento (que ya trae su `tipoDocumental`) con `verificacion` (0027), `clasificacion` (0031) y `generico` (0032): lo que dice en qué estado
    está. Si la lectura de la verificación falla, los documentos se entregan igual y SIN esa llave: `null` quiere decir «nunca se intentó»."""
    try:
        verificacion = datos_extraidos.verificaciones_de(tenant, [d["id"] for d in docs])
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la verificación de los documentos")
        verificacion = None
    clasificaciones = _clasificaciones(tenant, docs)
    genericos = _genericos(tenant, docs)
    return [
        {
            **d,
            **({} if verificacion is None else {"verificacion": _verificacion_generica(genericos.get(d["id"])) or verificacion.get(d["id"])}),
            "clasificacion": clasificaciones.get(d["id"]),
            "generico": genericos.get(d["id"]),
        }
        for d in docs
    ]


def _genericos(tenant: str, docs: list[dict]) -> dict[str, dict]:
    """Lo detectado de los documentos SIN tipo (entrega 3, 0032): con tipo, lo genérico ya no aplica. Si la lectura falla, ninguno."""
    sin_tipo = [d["id"] for d in docs if not d.get("tipoDocumental")]
    if not sin_tipo:
        return {}
    try:
        return generico.genericos_de(tenant, sin_tipo)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer lo detectado de los documentos sin tipo")
        return {}


def _verificacion_generica(g: dict | None) -> dict | None:
    """Un documento aceptado como genérico está «Revisado» (`verificado`, con `generico`), con quién y cuándo lo aceptó."""
    if not g or not g.get("aceptado"):
        return None
    return {
        "estado": datos_extraidos.VERIFICADO_SIN_SOLICITUD, "pendientes": 0, "solicitados": 0, "sinValor": 0, "datoInvalido": 0, "confianzaBaja": 0,
        "verificadoEn": g["aceptadoEn"], "verificadoPor": g["aceptadoPor"], "verificadoPorNombre": g["aceptadoPorNombre"], "porCorrecciones": False,
        "tipoAMano": None, "formato": None, "generico": True,
    }


def _clasificaciones(tenant: str, docs: list[dict]) -> dict[str, dict]:
    """La última clasificación de cada documento (HU 4 de HITL, 0031), para la clasificación DUDOSA. Solo es dudosa si el tipo que propuso el modelo
    es el que el documento tiene hoy (una extracción posterior con otro tipo ya decidió). Si la lectura falla, ninguna: nada queda en duda por eso."""
    try:
        leidas = datos_extraidos.clasificaciones_de(tenant, [d["id"] for d in docs])
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la clasificación de los documentos")
        return {}
    tipos = {d["id"]: (d.get("tipoDocumental") or {}).get("id") for d in docs}
    return {i: {**c, "dudosa": c["dudosa"] and c["tipoId"] == tipos.get(i)} for i, c in leidas.items()}


@router.put(
    "/{expediente_id}/documentos/{documento_id}",
    tags=["Expedientes"],
    summary="Meter un documento a un expediente",
    description=(
        "Idempotente: si el documento ya estaba, responde `agregado: false` y no hace nada. Un documento puede estar en varios "
        "expedientes a la vez. Devuelve `{agregado, expediente, verificacionAlCargar}`. `verificacionAlCargar` (historia B, NEX-678), como al subirlo: "
        "`{procesoId}` si el documento entró ahora, ya tenía algo extraído y su tipo documental se verifica con ese proceso; si no, `null`."
    ),
)
def agregar_documento(
    expediente_id: str,
    documento_id: str,
    tenant: str = Query(..., description="La organización"),
    authorization: str | None = Header(default=None),
):
    actor = aislamiento.exigir_organizar(authorization, tenant, "expediente")
    try:
        agregado = expedientes.agregar_documento(tenant, expediente_id, documento_id, actor.guid)
        detalle = expedientes.obtener(tenant, expediente_id)
        documento = documentos.obtener(tenant, documento_id)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except expedientes.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_EXISTE) from exc
    except expedientes.ExpedienteInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if agregado and detalle and documento:
        _anotar(
            auditoria.CASE_DOCUMENT_ADDED,
            actor,
            tenant,
            expedienteId=expediente_id,
            nombre=detalle["nombre"],
            documentoId=documento_id,
            nombreOriginal=documento["nombreOriginal"],
        )
    return {"agregado": agregado, "expediente": detalle, "verificacionAlCargar": _verificacion_al_agregar(tenant, documento_id) if agregado else None}


def _recibir_en_expediente(actor: aislamiento.Actor, tenant: str, expediente_id: str, archivo: UploadFile, sha256: str | None, mime: str) -> dict:
    """La parte de subir un archivo a un expediente que ESCRIBE: guarda los bytes, hace nacer el documento y lo mete al expediente, con todo
    comprobado antes de guardar nada. Es síncrona (disco y SQL) y la ruta la manda a un hilo; devuelve el documento que nació."""
    # El expediente se comprueba ANTES de guardar los bytes: uno que no existe, o que ya está lleno, no puede dejar un documento suelto.
    try:
        detalle = expedientes.obtener(tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    if len(detalle["documentos"]) >= expedientes.MAX_DOCUMENTOS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"El expediente ya tiene el máximo de documentos ({expedientes.MAX_DOCUMENTOS}).")
    guardado = guardar_subida(archivo, tenant, sha256)
    try:
        documento = documentos.nacer(tenant, guardado, mime, archivo.filename or "", "MANUAL", None)
        expedientes.agregar_documento(tenant, expediente_id, documento["id"], actor.guid)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except expedientes.ExpedienteInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ErrorAlmacen as exc:
        # Los bytes ya quedaron en el almacén; sin registro son un objeto suelto, barato y deduplicado: reintentar lo registra.
        raise almacen_no_disponible(exc) from exc
    _anotar(
        auditoria.CASE_DOCUMENT_ADDED,
        actor,
        tenant,
        expedienteId=expediente_id,
        nombre=detalle["nombre"],
        documentoId=documento["id"],
        nombreOriginal=documento["nombreOriginal"],
        subida=True,
    )
    return documento


def _releer(archivo: UploadFile) -> bytes:
    """Los bytes del archivo que se acaba de guardar (la subida los leyó una vez; el clasificador los necesita otra)."""
    archivo.file.seek(0)
    return archivo.file.read()


async def _clasificar_al_subir(actor: aislamiento.Actor, tenant: str, documento: dict, contenido: bytes) -> dict:
    """Clasifica el archivo recién subido y anota lo que dijo el clasificador: esa clasificación es lo que dice de qué tipo es el documento. Devuelve
    `clasificacion`; NUNCA levanta: el archivo ya está subido y esto es una consecuencia, así que cualquier falla (sin clasificador, Document AI caído
    o lento, la base) solo deja el documento sin tipo y se dice en `estado`: `clasificado`, `sin_tipo` (el clasificador dijo que no es ninguno de los
    tipos o, si trae `motivo`, la comprobación del documento le quitó el que había reconocido), `sin_clasificador` (la organización todavía no tiene
    ningún tipo documental activo) o `no_clasificado` (se intentó y no se pudo, o esta instalación no tiene base; si se intentó trae `motivo`, que además
    queda guardado: NEX-664, 0039). Desde el 2026-11-05 no mete el documento a ningún lado (ya no hay expedientes virtuales)."""
    def resultado(estado: str, tipo: dict | None = None, confianza: float | None = None) -> dict:
        return {"estado": estado, "tipo": tipo, "confianza": confianza}

    async def no_clasificado(motivo: str) -> dict:
        # El intento queda anotado con su motivo (NEX-664, 0039): el documento dice «No se pudo leer» y cuenta entre los que necesitan revisión.
        try:
            await run_in_threadpool(datos_extraidos.registrar_lectura_fallida, tenant, documento["id"], motivo, actor.guid)
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo anotar que el documento %s no se pudo leer", documento["id"])
        return {**resultado("no_clasificado"), "motivo": motivo}

    # Sin base no hay dónde anotar la clasificación: no se gasta en preguntarle a Google.
    if not SQLSERVER_HOST:
        return resultado("no_clasificado")
    try:
        respuesta = await asyncio.wait_for(ia.clasificar_documento(contenido, documento["mime"], tenant), timeout=ESPERA_CLASIFICAR_AL_SUBIR)
    except SinClasificador:
        return resultado("sin_clasificador")
    except asyncio.TimeoutError:
        logger.warning("El clasificador tardó más de %s s con el documento %s: queda subido y sin tipo", ESPERA_CLASIFICAR_AL_SUBIR, documento["id"])
        return await no_clasificado(ia_router.MENSAJE_LECTURA_LENTA)
    except Exception as exc:  # noqa: BLE001
        logger.exception("No se pudo clasificar al subir el documento %s", documento["id"])
        return await no_clasificado(ia_router.motivo_de_lectura(exc, contenido, documento["mime"]))
    # ¿Es el documento, una hoja que solo transcribe sus datos (2026-12-21) o algo que dice ser una muestra o una prueba (2026-12-27)? Nunca levanta: si no
    # se puede saber, queda lo que dijo el clasificador.
    respuesta = await comprobar_documento.revisar(respuesta, contenido, documento["mime"], tenant)
    try:
        anotado = await run_in_threadpool(
            datos_extraidos.registrar_clasificacion, tenant, documento["id"], respuesta, clasificadores.id_de(tenant) or "", actor.guid
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la clasificación del documento %s", documento["id"])
        return await no_clasificado("El documento se leyó, pero no se pudo guardar el resultado. Vuelve a procesarlo")
    if not anotado["tipoId"]:
        sin_tipo = resultado("sin_tipo", confianza=anotado["confianza"])
        return {**sin_tipo, "motivo": anotado["motivo"]} if anotado.get("motivo") else sin_tipo
    return resultado("clasificado", {"id": anotado["tipoId"], "nombre": anotado["tipoNombre"]}, anotado["confianza"])


async def _extraer_al_subir(actor: aislamiento.Actor, tenant: str, documento: dict, contenido: bytes, clasificacion: dict) -> dict:
    """Extrae los datos del archivo recién subido, DESPUÉS de clasificarlo (Moibe, 2026-11-06: «cuando corremos los archivos en las bandejas sí se
    extraen los datos, pero en expedientes no»). Es la MISMA extracción del pipeline (`ia.extraer_con_procesador`) y se hace si el clasificador reconoció un
    tipo y ese tipo está ACTIVO y tiene su procesador: nada más. Desde el 2026-11-06 no existe el paso «Calibrar» de los tipos documentales (antes se exigía
    además `calibradoEn`, la marca que ponía), así que un tipo activo con procesador extrae en cuanto está activo, y el `calibradoEn` que un tipo viejo
    todavía traiga en su caja no se mira. La corrida y sus datos se guardan igual que desde `/ia/extraer` (`registrar_extraccion`), y es lo que luego
    leen los procesos.
    Devuelve `extraccion`; NUNCA levanta: el archivo ya está subido y esto es una consecuencia, así que cualquier falla solo deja el documento sin datos
    y se dice en `estado`: `extraido`, `no_reconocido` (Document AI no reconoció los campos: la corrida se guarda con esa marca), `sin_tipo` (no se
    clasificó, así que no hay con qué extraer), `tipo_no_activo` (se clasificó, pero ese tipo está desactivado o en edición), `sin_procesador` (el tipo está activo pero sin procesador: lo que falta es
    trabajo de configuración, no reintentar), `error` (Document AI falló) o `no_extraido` (tardó demasiado o no se pudo guardar). En los dos últimos queda anotada la corrida
    fallida, con su motivo: así el documento dice «No se pudo leer» y cuenta entre los que necesitan revisión (NEX-665).
    A la vez que se extrae, su formato se compara con los ejemplos de referencia del tipo (NEX-677): si se comparó, `formato` trae cómo salió."""
    def resultado(estado: str, **mas) -> dict:
        return {"estado": estado, **mas}

    if clasificacion.get("estado") != "clasificado" or not (clasificacion.get("tipo") or {}).get("id"):
        return resultado("sin_tipo")
    tipo_id = clasificacion["tipo"]["id"]
    try:
        tipo = await run_in_threadpool(tipos_documentales.obtener, tenant, tipo_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental %s para extraer al subir", tipo_id)
        return resultado("no_extraido")
    datos = (tipo or {}).get("datos") or {}
    if not tipo:
        return resultado("sin_tipo")
    if datos.get("estado") != "activo":
        # El clasificador todavía reconoce el tipo, pero está desactivado o en edición (2026-11-10, Moibe: que el aviso lo diga).
        return resultado("tipo_no_activo")
    procesador = str(datos.get("procesadorId") or "").strip()
    if not procesador:
        return resultado("sin_procesador")
    version = str(datos.get("procesadorVersion") or "").strip()

    iniciada = datetime.now(timezone.utc).replace(tzinfo=None)

    async def anotar_fallida(motivo: str) -> None:
        # Sin la corrida fallida el documento se vería igual que uno que nunca se intentó extraer: ni «No se pudo leer» ni por revisar (NEX-665).
        try:
            await run_in_threadpool(
                datos_extraidos.registrar_extraccion, tenant, documento["id"], tipo_id, procesador, version, iniciada, actor.guid, None, motivo
            )
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo anotar la extracción fallida del documento %s", documento["id"])

    # Al mismo tiempo que la extracción, para no sumarle espera. Nunca levanta; si la extracción falla, ya no hace falta.
    comparacion = asyncio.create_task(verificar_formato.revisar(tenant, datos, contenido, documento["mime"]))
    try:
        extraido = await asyncio.wait_for(ia.extraer_con_procesador(procesador, contenido, documento["mime"], version), timeout=ESPERA_EXTRAER_AL_SUBIR)
    except asyncio.TimeoutError:
        comparacion.cancel()
        logger.warning("La extracción tardó más de %s s con el documento %s: queda subido y sin datos", ESPERA_EXTRAER_AL_SUBIR, documento["id"])
        await anotar_fallida(ia_router.MENSAJE_LECTURA_LENTA)
        return resultado("no_extraido")
    except Exception as exc:  # noqa: BLE001
        comparacion.cancel()
        logger.exception("Falló la extracción al subir el documento %s", documento["id"])
        await anotar_fallida(ia_router.motivo_de_lectura(exc, contenido, documento["mime"], "Falló la extracción."))
        return resultado("error")
    formato = await comparacion
    # NEX-681: lo que el archivo dice de sí mismo se guarda con la corrida. Es un dato más: nada lo juzga.
    extraido.setdefault("_metadata", {})[metadatos_archivo.LLAVE] = await metadatos_archivo.revisar(contenido)
    try:
        corrida = await run_in_threadpool(
            datos_extraidos.registrar_extraccion, tenant, documento["id"], tipo_id, procesador, version, iniciada, actor.guid, extraido, None, formato
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la extracción del documento %s", documento["id"])
        await anotar_fallida("El documento se leyó, pero no se pudieron guardar sus datos. Vuelve a procesarlo")
        return resultado("no_extraido")
    reconocido = not ((extraido or {}).get("_metadata") or {}).get("quality_alert")
    return resultado("extraido" if reconocido else "no_reconocido", extraccionId=corrida, **({"formato": formato} if formato else {}))


@router.post(
    "/{expediente_id}/documentos",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="Subir un archivo directamente a un expediente",
    description=(
        "Lo que la persona sube desde la pantalla de un expediente: guarda los bytes en el almacén, anota el documento con `canal: MANUAL` "
        "(como una carga manual: aparece en «Archivos procesados») y lo mete a ESTE expediente, todo en una llamada. Todo se comprueba "
        "ANTES de guardar nada: el rol (solo quien organiza: Administrador, Supervisor, Analista y Operador), el formato (PDF, JPEG, PNG y "
        "TIFF, con los mismos límites de tamaño que la bandeja) y el expediente (404 si no es de la organización, 400 si ya tiene el "
        "máximo de documentos), así que un rechazo no deja un documento suelto. Subir dos veces el mismo archivo crea DOS documentos que "
        "comparten los bytes, como por la API. "
        "Además lo CLASIFICA (lo que cuestan sus dos primeras páginas en Document AI): `clasificacion` dice el `estado` (`clasificado`, "
        "`sin_tipo`, `sin_clasificador` o `no_clasificado`), el `tipo` y la `confianza` (0-100) si lo reconoció: esa clasificación se guarda y es lo "
        "que dice de qué tipo es el documento. Clasificar nunca tumba la subida: si no se puede, el archivo queda subido y sin tipo documental. "
        "Si el clasificador reconoció un tipo activo y con procesador, EXTRAE sus datos con ese procesador, igual que el pipeline de las "
        "bandejas (lo que luego leen los procesos): `extraccion.estado` es `extraido`, `no_reconocido`, `sin_tipo`, `tipo_no_activo`, `sin_procesador`, "
        "`error` o `no_extraido` (y `extraccionId` si se guardó la corrida). Tampoco tumba la subida. A la vez compara su formato con los ejemplos de referencia del "
        "tipo (NEX-677): `extraccion.formato` dice cómo salió (ver `verificacion.formato` al ver un expediente). "
        "Devuelve `{agregado, documento, clasificacion, extraccion, verificacionAlCargar}`. `verificacionAlCargar` (historia B, NEX-678) es `{procesoId}` "
        "cuando el tipo documental del documento tiene una verificación al cargar y la extracción dejó datos: quien llama ejecuta ese proceso sobre el "
        "documento (`GET /ejecuciones/preparar?documento=…`) y guarda el veredicto; `null` si no hay nada que verificar."
    ),
)
async def subir_documento(
    expediente_id: str,
    archivo: UploadFile = File(...),
    tenant: str = Form(..., description="La organización"),
    sha256: str | None = Form(None, description="Opcional. El SHA-256 del archivo, para verificar la transferencia.", examples=[""]),
    authorization: str | None = Header(default=None),
):
    actor = aislamiento.exigir_organizar(authorization, tenant, "expediente")
    mime = normalizar_tipo(archivo.content_type)
    if mime not in MIME_BANDEJA:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Formato no admitido. Se aceptan PDF, JPEG, PNG y TIFF.")
    documento = await run_in_threadpool(_recibir_en_expediente, actor, tenant, expediente_id, archivo, sha256, mime)
    contenido = await run_in_threadpool(_releer, archivo)
    clasificacion = await _clasificar_al_subir(actor, tenant, documento, contenido)
    extraccion = await _extraer_al_subir(actor, tenant, documento, contenido, clasificacion)
    return {
        "agregado": True, "documento": documento, "clasificacion": clasificacion, "extraccion": extraccion,
        "verificacionAlCargar": await _verificacion_al_cargar(tenant, clasificacion, extraccion),
    }


@router.delete(
    "/{expediente_id}",
    tags=["Expedientes"],
    summary="Borrar un expediente completo",
    description=(
        "Borra el expediente (Moibe, 2026-11-10). Sus documentos NO se borran: igual que al sacarlos uno por uno, los que no estaban en otro expediente "
        "quedan sin expediente. El historial de ejecuciones que se corrieron sobre él se conserva. No se puede deshacer."
    ),
)
def borrar(expediente_id: str, tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, tenant, "expediente")
    try:
        borrado = expedientes.borrar(tenant, expediente_id, actor.guid)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    _anotar(auditoria.CASE_DELETED, actor, tenant, expedienteId=expediente_id, nombre=borrado["nombre"], documentos=borrado["totalDocumentos"])
    return {"borrado": True}


@router.delete(
    "/{expediente_id}/documentos/{documento_id}",
    tags=["Expedientes"],
    summary="Sacar (descartar) un documento de un expediente",
    description=(
        "El documento NO se borra: si era su único expediente, vuelve al void. Desde la HU 4 de HITL (0030) sacarlo es DESCARTARLO a mano, sin motivo: "
        "queda en `descartados` del expediente, con quién y cuándo, y se puede devolver (`POST …/devolucion`). Para dar un motivo, `POST …/descarte`."
    ),
)
def quitar_documento(
    expediente_id: str,
    documento_id: str,
    tenant: str = Query(..., description="La organización"),
    authorization: str | None = Header(default=None),
):
    actor = aislamiento.exigir_organizar(authorization, tenant, "expediente")
    try:
        antes = expedientes.obtener(tenant, expediente_id)
        documento = documentos.obtener(tenant, documento_id)
        expedientes.quitar_documento(tenant, expediente_id, documento_id, actor.guid)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except expedientes.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if antes and documento:
        _anotar(
            auditoria.CASE_DOCUMENT_REMOVED,
            actor,
            tenant,
            expedienteId=expediente_id,
            nombre=antes["nombre"],
            documentoId=documento_id,
            nombreOriginal=documento["nombreOriginal"],
            descarte=expedientes.DESCARTE_MANUAL,
        )
    return {"quitado": True}


# ── HU 4 de HITL (NEX-621, 0030): descartar, devolver, elegir entre un tipo repetido, volver a procesar y reemplazar ─────────────────────────────────


class Descarte(BaseModel):
    tenant: str = Field(..., description="La organización")
    motivo: str | None = Field(None, description="Opcional. Por qué se descarta (hasta 500 caracteres)")


class SoloTenant(BaseModel):
    tenant: str = Field(..., description="La organización")


class Eleccion(BaseModel):
    tenant: str = Field(..., description="La organización")
    documento: str = Field(..., description="El documento que SE USA (`documento-…`); los demás de su mismo tipo se descartan")


def _descartar(actor: aislamiento.Actor, tenant: str, expediente_id: str, ids: list[str], tipo: str, motivo: str | None = None, a_favor_de: str | None = None) -> dict:
    """Descarta `ids` del expediente (todo o nada) y deja `CASE_DOCUMENT_REMOVED` por cada uno, con el descarte. Devuelve el expediente de antes."""
    try:
        antes = expedientes.obtener(tenant, expediente_id)
        if antes is None:
            raise expedientes.NoEncontrado(expediente_id)
        nombres = {d["id"]: d.get("nombreOriginal") for d in antes["documentos"]}
        expedientes.descartar(tenant, expediente_id, ids, actor.guid, tipo, motivo, a_favor_de)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except expedientes.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA) from exc
    except expedientes.ExpedienteInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    for documento_id in ids:
        _anotar(
            auditoria.CASE_DOCUMENT_REMOVED,
            actor,
            tenant,
            expedienteId=expediente_id,
            nombre=antes["nombre"],
            documentoId=documento_id,
            nombreOriginal=nombres.get(documento_id),
            descarte=tipo,
            **({"motivo": motivo.strip()} if isinstance(motivo, str) and motivo.strip() else {}),
            **({"aFavorDe": a_favor_de} if a_favor_de else {}),
        )
    return antes


@router.post(
    "/{expediente_id}/documentos/{documento_id}/descarte",
    tags=["Expedientes"],
    summary="Descartar un documento del expediente",
    description=(
        "HU 4 de HITL (NEX-621): el documento sale del expediente y queda «Descartado» (en `descartados` del detalle), con quién, cuándo y el `motivo` "
        "si se da. Deja de contar para el estado del expediente, los procesos y el tipo documental repetido. El archivo no se borra y se puede devolver. "
        "Solo quien organiza. 404 si el expediente no es de la organización o el documento no está en él."
    ),
)
def descartar_documento(expediente_id: str, documento_id: str, entrada: Descarte, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    _descartar(actor, entrada.tenant, expediente_id, [documento_id], expedientes.DESCARTE_MANUAL, entrada.motivo)
    return {"descartado": True}


@router.post(
    "/{expediente_id}/documentos/{documento_id}/devolucion",
    tags=["Expedientes"],
    summary="Devolver al expediente un documento descartado",
    description=(
        "HU 4 de HITL: el documento vuelve a contar en el expediente, con la fecha y la persona de entrada que tenía; su descarte queda cerrado con quién "
        "y cuándo lo devolvió. 404 si no está descartado de ese expediente; 400 si el expediente ya tiene el máximo de documentos."
    ),
)
def devolver_documento(expediente_id: str, documento_id: str, entrada: SoloTenant, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    try:
        expedientes.devolver(entrada.tenant, expediente_id, documento_id, actor.guid)
        detalle = expedientes.obtener(entrada.tenant, expediente_id)
        documento = documentos.obtener(entrada.tenant, documento_id)
    except expedientes.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except expedientes.DocumentoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese documento no está descartado de este expediente.") from exc
    except expedientes.ExpedienteInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    _anotar(
        auditoria.CASE_DOCUMENT_RESTORED,
        actor,
        entrada.tenant,
        expedienteId=expediente_id,
        nombre=(detalle or {}).get("nombre"),
        documentoId=documento_id,
        nombreOriginal=(documento or {}).get("nombreOriginal"),
    )
    return {"devuelto": True}


@router.post(
    "/{expediente_id}/tipos-repetidos/eleccion",
    tags=["Expedientes"],
    summary="Elegir cuál documento de un tipo repetido se usa",
    description=(
        "HU 4 de HITL: con dos o más documentos del mismo tipo documental (y el tipo no admite varios), `documento` es el que se usa y los demás de su "
        "tipo quedan descartados con `tipo: otro_elegido` y `aFavorDe` ese documento, con quién y cuándo. Devuelve `{usado, descartados, tipo}`. 404 si "
        "el expediente no existe o el documento no está en él; 409 `sin_repetidos` si ese documento no tiene otro de su mismo tipo en el expediente."
    ),
)
def elegir_entre_repetidos(expediente_id: str, entrada: Eleccion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    try:
        detalle = expedientes.obtener(entrada.tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    if not any(d["id"] == entrada.documento for d in detalle["documentos"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA)
    repetidos = expedientes.duplicados(_con_tipo(entrada.tenant, detalle["documentos"]), _que_admiten_varios(entrada.tenant))
    grupo = next((g for g in repetidos if any(d["id"] == entrada.documento for d in g["documentos"])), None)
    if grupo is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "sin_repetidos", "mensaje": "Ese documento ya no tiene otro de su mismo tipo en el expediente: no hay nada que elegir."},
        )
    otros = [d["id"] for d in grupo["documentos"] if d["id"] != entrada.documento]
    _descartar(actor, entrada.tenant, expediente_id, otros, expedientes.DESCARTE_OTRO_ELEGIDO, None, entrada.documento)
    return {"usado": entrada.documento, "descartados": otros, "tipo": {"id": grupo["tipoId"], "nombre": grupo["tipoNombre"]}}


@router.post(
    "/{expediente_id}/documentos/{documento_id}/reproceso",
    tags=["Expedientes"],
    summary="Volver a procesar un documento del expediente",
    description=(
        "HU 4 de HITL: vuelve a procesar el archivo GUARDADO del documento, igual que al subirlo. Si el documento ya tiene tipo documental (el de su "
        "última extracción o, si no, el de su última clasificación) solo vuelve a EXTRAER con ese tipo; si no lo tiene, primero lo CLASIFICA. Cuesta lo "
        "mismo que subirlo (Document AI). Devuelve `{clasificacion, extraccion, verificacionAlCargar}` con la misma forma que la subida; `clasificacion.reclasificado` dice si se "
        "volvió a clasificar. Nunca falla por Document AI: cómo terminó cada paso lo dicen sus `estado`. 404 si el documento no está en el expediente."
    ),
)
async def reprocesar_documento(expediente_id: str, documento_id: str, entrada: SoloTenant, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    tenant = entrada.tenant
    try:
        detalle = await run_in_threadpool(expedientes.obtener, tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    documento = next((d for d in detalle["documentos"] if d["id"] == documento_id), None)
    if documento is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA)
    try:
        contenido = await run_in_threadpool(almacen.leer, documento["rutaRelativa"])
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    try:
        vigente = (await run_in_threadpool(datos_extraidos.tipos_de, tenant, [documento_id])).get(documento_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental del documento %s", documento_id)
        vigente = None
    if vigente and vigente.get("id"):
        clasificacion = {"estado": "clasificado", "tipo": {"id": vigente["id"], "nombre": vigente.get("nombre")}, "confianza": None, "reclasificado": False}
    else:
        clasificacion = {**await _clasificar_al_subir(actor, tenant, documento, contenido), "reclasificado": True}
    extraccion = await _extraer_al_subir(actor, tenant, documento, contenido, clasificacion)
    _anotar(
        auditoria.CASE_DOCUMENT_REPROCESSED,
        actor,
        tenant,
        expedienteId=expediente_id,
        nombre=detalle["nombre"],
        documentoId=documento_id,
        nombreOriginal=documento.get("nombreOriginal"),
        clasificacion=clasificacion["estado"],
        extraccion=extraccion["estado"],
    )
    return {"clasificacion": clasificacion, "extraccion": extraccion, "verificacionAlCargar": await _verificacion_al_cargar(tenant, clasificacion, extraccion)}


async def _del_expediente(tenant: str, expediente_id: str, documento_id: str) -> tuple[dict, dict]:
    """El expediente y uno de sus documentos, o la `HTTPException` que toca (404 si no está)."""
    try:
        detalle = await run_in_threadpool(expedientes.obtener, tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    documento = next((d for d in detalle["documentos"] if d["id"] == documento_id), None)
    if documento is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA)
    return detalle, documento


async def _sin_tipo(tenant: str, documento_id: str) -> None:
    """Lo genérico es para un documento SIN tipo: con uno, 409 `ya_tiene_tipo`."""
    try:
        vigente = (await run_in_threadpool(datos_extraidos.tipos_de, tenant, [documento_id])).get(documento_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental del documento %s", documento_id)
        vigente = None
    if vigente and vigente.get("id"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "ya_tiene_tipo", "mensaje": f"Este documento ya es «{vigente.get('nombre') or 'de un tipo'}»: sus datos se leen con ese tipo."},
        )


@router.post(
    "/{expediente_id}/documentos/{documento_id}/deteccion",
    tags=["Expedientes"],
    summary="Detectar los campos de un documento sin tipo",
    description=(
        "HU 4 de HITL (0032): a un documento que no es de ningún tipo activo, Gemini le lee los pares «campo: valor» (nombre, valor, página). Se guarda "
        "como la detección vigente y NO cambia el estado del documento: para eso está «generico». Cuesta (Gemini); solo corre con esta llamada. "
        "Devuelve `{generico}`. 409 `ya_tiene_tipo` si el documento tiene tipo; 422 si el archivo no se puede abrir, con el motivo (NEX-664); "
        "503/502/429 si Gemini no está disponible, falla o está saturado."
    ),
)
async def detectar_campos(expediente_id: str, documento_id: str, entrada: SoloTenant, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    tenant = entrada.tenant
    detalle, documento = await _del_expediente(tenant, expediente_id, documento_id)
    await _sin_tipo(tenant, documento_id)
    try:
        contenido = await run_in_threadpool(almacen.leer, documento["rutaRelativa"])
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    try:
        leido = await generico.detectar(contenido, documento["mime"])
    except ErrorUbicar as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    guardado = await run_in_threadpool(generico.guardar, tenant, documento_id, leido["campos"], leido["modelo"], actor.guid)
    _anotar(
        auditoria.DOCUMENT_FIELDS_DETECTED, actor, tenant, expedienteId=expediente_id, nombre=detalle["nombre"], documentoId=documento_id,
        nombreOriginal=documento.get("nombreOriginal"), campos=len(leido["campos"]), modelo=leido["modelo"],
    )
    return {"generico": guardado}


@router.post(
    "/{expediente_id}/documentos/{documento_id}/generico",
    tags=["Expedientes"],
    summary="Aceptar lo detectado como genérico",
    description=(
        "HU 4 de HITL (0032): la última detección queda aceptada y el documento, «Revisado · Genérico»: sus valores se quedan tal como se detectaron, no "
        "se editan y no entran a los procesos. Aceptar otra vez no cambia nada. Devuelve `{generico}`. 409 `sin_deteccion` si nunca se detectaron "
        "campos; 409 `ya_tiene_tipo` si el documento tiene tipo."
    ),
)
async def aceptar_generico(expediente_id: str, documento_id: str, entrada: SoloTenant, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    tenant = entrada.tenant
    detalle, documento = await _del_expediente(tenant, expediente_id, documento_id)
    await _sin_tipo(tenant, documento_id)
    try:
        aceptado = await run_in_threadpool(generico.aceptar, tenant, documento_id, actor.guid)
    except generico.SinDeteccion as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail={"codigo": "sin_deteccion", "mensaje": "Primero detecta los campos del documento."}
        ) from exc
    _anotar(
        auditoria.DOCUMENT_ACCEPTED_AS_GENERIC, actor, tenant, expedienteId=expediente_id, nombre=detalle["nombre"], documentoId=documento_id,
        nombreOriginal=documento.get("nombreOriginal"), campos=len(aceptado.get("campos") or []),
    )
    return {"generico": aceptado}


class Separacion(BaseModel):
    tenant: str = Field(..., description="La organización")
    paginas: str = Field(..., max_length=500, description="Las páginas de cada documento, en orden y sin encimarse: «1-2, 3-5, 6»")


@router.post(
    "/{expediente_id}/documentos/{documento_id}/separacion",
    tags=["Expedientes"],
    summary="Separar un PDF por páginas en varios documentos",
    description=(
        "HU 4 de HITL (0032): parte el PDF del documento en uno por rango de `paginas` («1-2, 3-5»). Cada parte nace como un documento nuevo del "
        "expediente, conserva las fechas y el programa del original (NEX-681), se clasifica y se extrae como al subirla (cuesta lo mismo que subir cada "
        "una); el original sale del expediente como `separado`, a "
        "favor de la primera parte, y se puede devolver. Devuelve `{partes: [{documento, paginas, clasificacion, extraccion, verificacionAlCargar}], separado}`. 400 si no es "
        "un PDF de dos o más páginas o los rangos no sirven (el mensaje dice por qué); 503 si el servidor no puede partir PDF."
    ),
)
async def separar_documento(expediente_id: str, documento_id: str, entrada: Separacion, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    tenant = entrada.tenant
    detalle, documento = await _del_expediente(tenant, expediente_id, documento_id)
    if documento.get("mime") != "application/pdf":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Solo un PDF se puede separar por páginas.")
    try:
        contenido = await run_in_threadpool(almacen.leer, documento["rutaRelativa"])
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    try:
        total = await run_in_threadpool(separar.paginas_de, contenido)
        if total < 2:
            raise separar.SepararInvalido("El documento tiene una sola página: no hay qué separar.")
        rangos = separar.leer_rangos(entrada.paginas, total)
        if len(detalle["documentos"]) + len(rangos) > expedientes.MAX_DOCUMENTOS:
            raise separar.SepararInvalido(f"No caben {len(rangos)} documentos más: el expediente admite hasta {expedientes.MAX_DOCUMENTOS}.")
        pedazos = await run_in_threadpool(separar.partir, contenido, rangos)
    except separar.SepararNoDisponible as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except separar.SepararInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    nombre = documento.get("nombreOriginal") or "documento.pdf"
    partes = []
    for (desde, hasta), bytes_parte in zip(rangos, pedazos):
        subida = UploadFile(
            file=io.BytesIO(bytes_parte), filename=separar.nombre_de_parte(nombre, desde, hasta), headers=Headers({"content-type": "application/pdf"})
        )
        nuevo = await run_in_threadpool(_recibir_en_expediente, actor, tenant, expediente_id, subida, None, "application/pdf")
        partes.append({"documento": nuevo, "paginas": [desde, hasta], "contenido": bytes_parte})
    await run_in_threadpool(
        _descartar, actor, tenant, expediente_id, [documento_id], expedientes.DESCARTE_SEPARADO, f"Se separó en {len(partes)} documentos", partes[0]["documento"]["id"]
    )
    for parte in partes:
        contenido_parte = parte.pop("contenido")
        parte["clasificacion"] = await _clasificar_al_subir(actor, tenant, parte["documento"], contenido_parte)
        parte["extraccion"] = await _extraer_al_subir(actor, tenant, parte["documento"], contenido_parte, parte["clasificacion"])
        parte["verificacionAlCargar"] = await _verificacion_al_cargar(tenant, parte["clasificacion"], parte["extraccion"])
    _anotar(
        auditoria.CASE_DOCUMENT_SPLIT, actor, tenant, expedienteId=expediente_id, nombre=detalle["nombre"], documentoId=documento_id,
        nombreOriginal=nombre, partes=[{"documentoId": p["documento"]["id"], "paginas": p["paginas"]} for p in partes],
    )
    return {"partes": partes, "separado": documento_id}


class EleccionDeTipo(BaseModel):
    tenant: str = Field(..., description="La organización")
    tipo: str = Field(..., description="El tipo documental (`tipo-…`): el que ya tiene el documento para confirmarlo, u otro para cambiarlo")


@router.post(
    "/{expediente_id}/documentos/{documento_id}/tipo",
    tags=["Expedientes"],
    summary="Confirmar el tipo documental de un documento, o elegir otro",
    description=(
        "HU 4 de HITL (0031): una persona decide de qué tipo es el documento. Si `tipo` es el que ya tiene, lo CONFIRMA (queda anotado quién y cuándo, y "
        "la clasificación deja de ser dudosa; no se gasta nada). Si es otro, lo anota y vuelve a EXTRAER el archivo guardado con ese tipo, igual que al "
        "subirlo (cuesta lo mismo, Document AI). Devuelve `{confirmado, tipo, extraccion, verificacionAlCargar, tipoPorRevisar}` (`extraccion` es `null` al confirmar). 404 si el documento no "
        "está en el expediente o el tipo no es de la organización; 409 `tipo_no_activo` si se elige otro tipo que no está activo con su procesador. "
        "NEX-676: elegir a mano no se salta las validaciones. Antes de leerlo se comprueba si el archivo parece ese documento (la misma comprobación que al "
        "clasificar; no cambia lo que eligió la persona, queda como motivo) y, si el tipo elegido no es el que había dicho el clasificador, el documento queda "
        "«En duda» (`tipoPorRevisar: true`; ver `verificacion.tipoAMano`) hasta que alguien confirme que sí es, con esta misma ruta. Confirmar también resuelve un "
        "formato que no coincide con los ejemplos del tipo (NEX-677, `verificacion.formato`)."
    ),
)
async def elegir_tipo(expediente_id: str, documento_id: str, entrada: EleccionDeTipo, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "expediente")
    tenant = entrada.tenant
    try:
        detalle = await run_in_threadpool(expedientes.obtener, tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if detalle is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    documento = next((d for d in detalle["documentos"] if d["id"] == documento_id), None)
    if documento is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA)
    try:
        vigente = (await run_in_threadpool(datos_extraidos.tipos_de, tenant, [documento_id])).get(documento_id) or {}
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental del documento %s", documento_id)
        vigente = {}
    confirmar = vigente.get("id") == entrada.tipo
    contenido, motivo = b"", None
    if not confirmar:
        tipo = await run_in_threadpool(tipos_documentales.obtener, tenant, entrada.tipo)
        datos_tipo = (tipo or {}).get("datos") or {}
        if tipo is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese tipo documental no existe en tu organización.")
        if datos_tipo.get("estado") != "activo" or not str(datos_tipo.get("procesadorId") or "").strip():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"codigo": "tipo_no_activo", "mensaje": "Ese tipo documental no está activo: actívalo en Configuración para poder usarlo."},
            )
        try:
            contenido = await run_in_threadpool(almacen.leer, documento["rutaRelativa"])
        except ErrorAlmacen as exc:
            raise almacen_no_disponible(exc) from exc
        motivo = await _motivo_de_la_eleccion(tenant, documento, entrada.tipo, datos_tipo, contenido)
    try:
        anotado = await run_in_threadpool(datos_extraidos.clasificar_a_mano, tenant, documento_id, entrada.tipo, actor.guid, motivo)
    except datos_extraidos.TipoNoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese tipo documental no existe en tu organización.") from exc
    extraccion = None
    por_verificar = None
    if not confirmar:
        clasificacion = {"estado": "clasificado", "tipo": {"id": anotado["tipoId"], "nombre": anotado["tipoNombre"]}, "confianza": None}
        extraccion = await _extraer_al_subir(actor, tenant, documento, contenido, clasificacion)
        por_verificar = await _verificacion_al_cargar(tenant, clasificacion, extraccion)
    _anotar(
        auditoria.DOCUMENT_TYPE_CONFIRMED if confirmar else auditoria.DOCUMENT_RECLASSIFIED,
        actor,
        tenant,
        expedienteId=expediente_id,
        nombre=detalle["nombre"],
        documentoId=documento_id,
        nombreOriginal=documento.get("nombreOriginal"),
        tipoAnterior=vigente.get("id"),
        tipo=anotado["tipoId"],
        **({"extraccion": extraccion["estado"]} if extraccion else {}),
        **({"motivo": motivo} if motivo else {}),
    )
    return {
        "confirmado": confirmar, "tipo": {"id": anotado["tipoId"], "nombre": anotado["tipoNombre"]}, "extraccion": extraccion,
        "verificacionAlCargar": por_verificar, "tipoPorRevisar": await run_in_threadpool(_tipo_por_revisar, tenant, documento_id),
    }


async def _motivo_de_la_eleccion(tenant: str, documento: dict, tipo_id: str, datos_tipo: dict, contenido: bytes) -> str | None:
    """NEX-676: elegir el tipo a mano no se salta la comprobación que corre al clasificar («¿es el documento, o una hoja con sus datos?»). No cambia lo que
    eligió la persona: se anota con su elección, como motivo para quien revise. Si la clasificación ya la había hecho con ese mismo tipo, no se repite (su
    motivo se lee de ahí). Nunca levanta."""
    try:
        previa = (await run_in_threadpool(datos_extraidos.clasificaciones_de, tenant, [documento["id"]])).get(documento["id"]) or {}
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer la clasificación del documento %s", documento["id"])
        previa = {}
    if previa.get("motivo") and (previa.get("alternativas") or [{}])[0].get("id") == tipo_id:
        return None
    return await comprobar_documento.motivo_a_mano(contenido, documento["mime"], str(datos_tipo.get("nombre") or ""), str(datos_tipo.get("descripcion") or ""))


def _tipo_por_revisar(tenant: str, documento_id: str) -> bool:
    """NEX-676: ¿el documento queda por revisar porque su tipo se eligió a mano? Para que la pantalla lo diga en cuanto se elige. Nunca levanta."""
    try:
        verificacion = datos_extraidos.verificaciones_de(tenant, [documento_id]).get(documento_id) or {}
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer si el tipo del documento %s queda por revisar", documento_id)
        return False
    return verificacion.get("estado") == datos_extraidos.REQUIERE and bool((verificacion.get("tipoAMano") or {}).get("pendiente"))


@router.post(
    "/{expediente_id}/documentos/{documento_id}/reemplazo",
    status_code=status.HTTP_201_CREATED,
    tags=["Expedientes"],
    summary="Reemplazar el archivo de un documento del expediente",
    description=(
        "HU 4 de HITL: sube `archivo` a este expediente (igual que `POST /{id}/documentos`: se clasifica y se extrae) y DESCARTA el documento "
        "`documento_id` con `tipo: reemplazado` y `aFavorDe` el nuevo. El documento de antes no se borra: queda en `descartados` y se puede devolver. "
        "Todo se comprueba antes de guardar: el rol, el formato y que `documento_id` esté en el expediente (404 si no). "
        "Devuelve `{documento, reemplazado, clasificacion, extraccion, verificacionAlCargar}`."
    ),
)
async def reemplazar_documento(
    expediente_id: str,
    documento_id: str,
    archivo: UploadFile = File(...),
    tenant: str = Form(..., description="La organización"),
    sha256: str | None = Form(None, description="Opcional. El SHA-256 del archivo, para verificar la transferencia.", examples=[""]),
    authorization: str | None = Header(default=None),
):
    actor = aislamiento.exigir_organizar(authorization, tenant, "expediente")
    mime = normalizar_tipo(archivo.content_type)
    if mime not in MIME_BANDEJA:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Formato no admitido. Se aceptan PDF, JPEG, PNG y TIFF.")
    try:
        antes = await run_in_threadpool(expedientes.obtener, tenant, expediente_id)
    except ValueError as exc:
        raise _tenant_invalido(exc) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    if antes is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE)
    if not any(d["id"] == documento_id for d in antes["documentos"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_DOCUMENTO_NO_ESTA)
    nuevo = await run_in_threadpool(_recibir_en_expediente, actor, tenant, expediente_id, archivo, sha256, mime)
    await run_in_threadpool(_descartar, actor, tenant, expediente_id, [documento_id], expedientes.DESCARTE_REEMPLAZADO, None, nuevo["id"])
    contenido = await run_in_threadpool(_releer, archivo)
    clasificacion = await _clasificar_al_subir(actor, tenant, nuevo, contenido)
    extraccion = await _extraer_al_subir(actor, tenant, nuevo, contenido, clasificacion)
    return {
        "documento": nuevo, "reemplazado": documento_id, "clasificacion": clasificacion, "extraccion": extraccion,
        "verificacionAlCargar": await _verificacion_al_cargar(tenant, clasificacion, extraccion),
    }

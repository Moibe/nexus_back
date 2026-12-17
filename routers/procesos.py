"""Dominio: procesos — el motor de reglas de cada organización (ver `servicios/procesos.py`).

Un proceso es un conjunto de reglas que corre sobre un EXPEDIENTE, cualquiera de la organización (Moibe, 2026-11-05: se quitó la liga con un tipo de
expediente virtual, `datos.tipoExpedienteVirtualId`; si un cliente viejo todavía la manda se IGNORA, no se guarda ni falla, y nunca se devuelve): se arma
en el lienzo del front con los tipos documentales de la organización como entradas —lo que se dibuja ahí declara qué documentos necesita el proceso del
expediente— y operadores (igual, distinto, contiene, mayor, menor, numeros_tolerancia, fechas (antiguedad, dias_entre, fechas_tolerancia), cuentas (sumar, restar, multiplicar,
dividir, porcentaje), listas (y fila_coincide, que busca una fila de un grupo), existe, tiene_valor, clabe, y, o, no, implica) como reglas. Aquí solo se GUARDA ese dibujo:
correrlo sobre un expediente con datos reales es de `/ejecuciones`. Desde la `0005`, donde hay base, se guardan en `nexus.processes`.

Todas las rutas van detrás de la llave de servicio y exigen TAMBIÉN el JWT de la persona (HU11): el tenant lo manda la petición y se
comprueba contra el registro, igual que en tipos documentales, llaves, webhooks y bandeja.

## Qué se anota (auditoría)

Crear y borrar un proceso dejan su rastro en la bitácora, con quién lo hizo. Guardar a secas (mover un nodo, escribir un valor de
ejemplo) no: son muchos guardados y no cambian lo que el proceso ES.

## Lo que NO hace todavía

- **Solo los roles que administran** (`roles.PUEDEN_ADMINISTRAR`: Administrador y Supervisor, más el administrador de plataforma) leen y
  escriben procesos; cualquier otro rol de la organización recibe 403 `sin_permiso` (NEX-472, 2026-10-22).
- **No interpreta las reglas** ni las corre: las guarda tal cual, comprobando solo que el dibujo esté entero. La excepción es «Alguna fila coincide», que
  se guarda solo si está bien conectada (NEX-663).

## Su documentación

`/docs-interno` (la de este servicio, no la de los clientes: guardar procesos no es parte de la API pública) dice qué lleva un proceso, con un ejemplo que
se puede mandar tal cual: `_GUARDAR` y `_EJEMPLO`, aquí abajo. Ahí está que los valores fijos van como texto (NEX-641).
"""

import logging

from fastapi import APIRouter, Header, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from routers.errores import almacen_no_disponible
from servicios import aislamiento, auditoria, parecido, procesos as registro_procesos
from servicios.almacen import ErrorAlmacen

logger = logging.getLogger(__name__)

router = APIRouter()

_NO_EXISTE = "Ese proceso no existe."


class ParDeTextos(BaseModel):
    a: str = Field(..., min_length=1, max_length=parecido.MAX_TEXTO)
    b: str = Field(..., min_length=1, max_length=parecido.MAX_TEXTO)


class PedidoParecido(BaseModel):
    tenant: str = Field(..., description="La organización")
    pares: list[ParDeTextos] = Field(..., min_length=1, max_length=parecido.MAX_PARES)


@router.post(
    "/parecido",
    tags=["Procesos"],
    summary="Qué tanto se parecen dos textos, según IA (operador «Parecido a»)",
    description=(
        "Para cada par `{a, b}` devuelve `{porcentaje, razon}`: qué tan probable es que los dos textos sean EL MISMO valor (0 a 100), según Gemini, "
        "contando abreviaturas («S.A. de C.V.» = «Sociedad Anónima de Capital Variable»), puntuación y errores de captura. Mayúsculas, acentos y espacios "
        "de más no cuentan: se quitan ANTES de preguntar, y si con eso los textos quedan iguales la respuesta es 100 sin preguntarle a la IA. Si «pasa» "
        "lo decide el operador con su mínimo, no esta ruta. Hasta 20 pares por petición, cada uno en su propia pregunta; el mismo par da la misma "
        "respuesta mientras el servidor no se reinicie. Pide el rol que organiza (quien arma procesos y quien los ejecuta)."
    ),
)
async def medir_parecido(entrada: PedidoParecido, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_organizar(authorization, entrada.tenant, "proceso")
    pares = [(p.a.strip(), p.b.strip()) for p in entrada.pares]
    if any(not a or not b for a, b in pares):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cada par necesita los dos textos.")
    try:
        parecido.frenar(actor.guid, len(pares))
        resultados = await parecido.medir(pares)
    except parecido.ErrorParecido as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"resultados": resultados, "modelo": parecido.GEMINI_MODELO}


_GUARDAR = """
Con `revision: 0` crea el proceso; con otra, lo actualiza SI esa sigue siendo la revisión vigente. Si alguien lo guardó antes, responde 409 con
`revisionActual`: hay que volver a leerlo y no se pisa nada. El nombre es único en la organización (sin distinguir mayúsculas ni espacios de más): otro
proceso con ese nombre responde 409 `ya_existe`. Devuelve el proceso con su revisión nueva. Lo que no se puede guardar responde 400 con el motivo en
`detail`, y no se guarda nada.

### Los valores fijos van como texto

Un valor fijo es un nodo `constante`. En su `data` lleva `familia`, que dice de qué clase es, y `valor`, que **va siempre como texto**, entre comillas,
aunque sea un número, una fecha o un sí/no:

| Clase | `familia` | `valor` |
|---|---|---|
| Texto | `"texto"` | `"Vigente"` |
| Número | `"numero"` | `"150000"` o `"0.5"` |
| Fecha | `"fecha"` | `"2026-01-31"` |
| Sí / no | `"booleano"` | `"true"` o `"false"` (también `"sí"` y `"no"`) |

Un sí/no o un número de JSON, sin comillas (`true`, `150000`), también se acepta: se guarda como su texto. Una lista, un objeto o `null` responden 400.
Caben hasta 500 caracteres.

### Cómo se conecta «Alguna fila coincide»

El operador `fila_coincide` busca una fila de un grupo que se repite. Cada cable llega a una de sus entradas (`targetHandle`):

| Entrada | Qué recibe |
|---|---|
| `"a"` · Filas | Un grupo que se repite, entero: `sourceHandle` es el nombre del grupo. |
| `"b"` · Valor | Un solo valor: un campo que no se repite, un valor fijo, el dato de una consulta o el número de otra regla. |
| `"c"` · Y también (opcional) | Otro valor, con las mismas condiciones, que deba estar en la misma fila. |

En su `data`, `columnaB` y `columnaC` dicen con qué columna del grupo se compara cada valor, por el nombre del subcampo. Otra cosa conectada, o una columna
que el grupo no tiene, responde 400. Lo que falte (un cable, o una columna sin elegir) sí se guarda, y la regla queda incompleta.
"""

#: El ejemplo de la documentación, que se puede mandar tal cual (cambiando `tenant` y `tipoId`): una regla que compara un campo de sí/no con un valor fijo.
_EJEMPLO = {
    "tenant": "mi-organizacion",
    "revision": 0,
    "datos": {
        "nombre": "Revisión de la firma",
        "descripcion": "Se aprueba si el documento viene firmado.",
        "nodos": [
            {"id": "tipo-1", "type": "tipo-documental", "position": {"x": 0, "y": 0}, "data": {"tipoId": "tipo-0123456789abcdef0123456789abcdef"}},
            {"id": "constante-1", "type": "constante", "position": {"x": 0, "y": 240}, "data": {"familia": "booleano", "valor": "true"}},
            {"id": "operador-1", "type": "operador", "position": {"x": 360, "y": 80}, "data": {"operador": "igual", "a": "", "b": ""}},
            {"id": "resultado-final", "type": "resultado-final", "position": {"x": 720, "y": 80}, "data": {"si": "Aprobado", "no": "Rechazado", "sin": "Faltan datos"}},
        ],
        "aristas": [
            {"id": "cable-1", "source": "tipo-1", "sourceHandle": "Viene firmado", "target": "operador-1", "targetHandle": "a"},
            {"id": "cable-2", "source": "constante-1", "sourceHandle": "valor", "target": "operador-1", "targetHandle": "b"},
            {"id": "cable-3", "source": "operador-1", "sourceHandle": "resultado", "target": "resultado-final", "targetHandle": "a"},
        ],
    },
}


class Guardado(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [_EJEMPLO]})

    tenant: str = Field(..., description="La organización a la que pertenece el proceso")
    revision: int = Field(..., ge=0, description="La revisión sobre la que se editó; 0 si el proceso es nuevo")
    datos: dict = Field(
        ..., description="El proceso completo: nombre, descripción, nodos y cables, tal como los maneja el lienzo. Los valores fijos van como texto"
    )


def _anotar(accion: str, actor: aislamiento.Actor, tenant: str, proceso_id: str, **datos) -> None:
    """El rastro nunca cambia la respuesta: si la bitácora falla, se avisa en el log y la operación sigue."""
    try:
        auditoria.registrar(accion, usuario_guid=actor.guid, sesionGuid=actor.sesion, tenant=tenant, procesoId=proceso_id, **datos)
    except (ErrorAlmacen, OSError) as exc:
        logger.warning("No se pudo anotar %s en la bitácora de auditoría: %s", accion, exc)


@router.get(
    "/",
    tags=["Procesos"],
    summary="Listar los procesos de una organización",
    description="Todos los procesos de la organización, en el orden de su creación.",
)
def listar(tenant: str = Query(..., description="La organización"), authorization: str | None = Header(default=None)):
    aislamiento.exigir_administrar(authorization, tenant, "proceso")
    try:
        return {"procesos": registro_procesos.listar(tenant)}
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc


@router.put(
    "/{proceso_id}",
    tags=["Procesos"],
    summary="Crear o guardar un proceso",
    description=_GUARDAR,
)
def guardar(proceso_id: str, entrada: Guardado, authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, entrada.tenant, "proceso")
    try:
        proceso, previo = registro_procesos.guardar(entrada.tenant, proceso_id, entrada.datos, entrada.revision, actor.guid)
    except registro_procesos.ProcesoInvalido as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except registro_procesos.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except registro_procesos.NombreRepetido as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"codigo": "ya_existe", "mensaje": "Ya hay un proceso con ese nombre en tu organización."},
        ) from exc
    except registro_procesos.Conflicto as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "codigo": "conflicto",
                "mensaje": "Otra persona guardó este proceso antes que tú.",
                "revisionActual": exc.revision_actual,
            },
        ) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc

    if previo is None:
        _anotar(auditoria.PROCESS_CREATED, actor, entrada.tenant, proceso_id, nombre=proceso["datos"]["nombre"])
    return proceso


@router.delete(
    "/{proceso_id}",
    tags=["Procesos"],
    summary="Borrar un proceso",
    description="Lo quita de la organización.",
)
def borrar(proceso_id: str, tenant: str = Query(...), authorization: str | None = Header(default=None)):
    actor = aislamiento.exigir_administrar(authorization, tenant, "proceso")
    try:
        quitado = registro_procesos.eliminar(tenant, proceso_id, actor.guid)
    except registro_procesos.NoEncontrado as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NO_EXISTE) from exc
    except ErrorAlmacen as exc:
        raise almacen_no_disponible(exc) from exc
    _anotar(auditoria.PROCESS_DELETED, actor, tenant, proceso_id, nombre=quitado["datos"]["nombre"])
    return {"eliminado": True}

"""Registro de los TIPOS DOCUMENTALES de cada organización.

## Qué es un tipo

El back lo trata casi como una caja: `datos` es el objeto que el front ya manejaba (campos, pasos, historial, recortes…) y
se guarda tal cual. Solo se EXIGE y se lee lo que el back necesita para algo:

- `nombre` y `descripcion` — son las categorías del clasificador (la descripción es prompt real para el modelo);
- `instrucciones` — opcionales (hasta `MAX_INSTRUCCIONES` caracteres): viajan al extractor como su `documentPrompt`, ver `esquema.esquema_desde_campos`;
- `estado` — `borrador`, `activo` o `archivado`: solo los `activo` entran al clasificador;
- `procesadorId` — para saber qué procesadores de Google tienen dueño (`servicios/procesadores_huerfanos.py`).

Lo que el servidor pone y el cliente no puede escribir: `revision`, `creadoPor`, `creadoEn`, `modificadoPor`, `modificadoEn`
y `tenant`. Se guardan junto al tipo, nunca dentro de `datos`.

## Revisión (dos personas editando lo mismo)

Cada tipo lleva un número de `revision`. Para guardar hay que decir sobre cuál se editó: si en el ínterin otra persona lo
guardó, es un 409 con la revisión vigente, y NO se pisa nada en silencio. `0` significa «es nuevo».

## Nombre único (2026-11-04)

El nombre de un tipo es único en su organización, sin distinguir mayúsculas ni espacios de más (`NombreRepetido`, que el router
contesta con 409 `ya_existe`). Antes no había regla y se colaron duplicados: dos tipos con el mismo nombre son dos categorías
iguales para el clasificador y no se distinguen en ningún lado donde se listan por nombre. Los ARCHIVADOS no ocupan nombre (se
puede reusar), y solo se revisa cuando un tipo entra a un nombre —crearse, renombrarse, desarchivarse—: los duplicados de antes de
la regla se siguen pudiendo guardar sin tocar su nombre (activar, editar la descripción…), y se resuelven renombrando uno. Detalle en
`tipos_documentales_comun.exigir_nombre_libre`.

## Un tipo activo no se edita (2026-12-08, NEX-640 «BS-15»)

Guardar un tipo que está `activo` y dejarlo `activo` con otra DEFINICIÓN (nombre, descripción, campos, procesador o
versión) se rechaza con `TipoActivo` (el router contesta 409 `tipo_activo`), igual que la pantalla, que no deja «Editar» un tipo activo.
Para cambiarlo se guarda en `borrador` (desactivarlo o crear versión nueva), se edita y se vuelve a activar con `/procesadores/activar`.
Lo demás de un tipo activo se sigue guardando: ejemplos, recortes, «ejemplo documental», el umbral de formato y el cambio de estado. Detalle y razones en
`tipos_documentales_comun.exigir_definicion_intacta`.

## Ids

Los inventa el cliente (`tipo-` + 32 hexadecimales de un UUID) y el servidor exige que no se repitan EN NINGUNA organización:
el id nombra cada categoría del clasificador y cada procesador en Google (y el registro lo busca sin mirar el tenant), así que dos
tipos con el mismo id, de organizaciones distintas, serían el mismo. Un id que ya existe en OTRA organización se contesta igual
que uno repetido en la propia, sin nombrar de quién es.

## Dónde se guarda

En la tabla `nexus.documentTypes` (migración `0002`, `servicios/tipos_documentales_sql.py`): la primera entidad del producto en SQL, el
piloto de la decisión del 2026-10-21 («Nexus sin stored procedures»). Este módulo es la puerta a la que llaman los routers. Hasta el
2026-11-11 existía además un almacenamiento en JSONL para donde no había base (`tipos_documentales_archivo.py`); ya no existe.
"""

from servicios import tipos_documentales_sql

# Los errores del dominio viven en el módulo común, pero se re-exportan aquí porque es a esta puerta a la que llaman los
# routers (`except registro_tipos.Conflicto`), y quien llama no tiene por qué saber dónde se guarda.
from servicios.tipos_documentales_comun import (  # noqa: F401
    ESTADOS,
    TOPE_BYTES,
    UMBRAL_FORMATO,
    Conflicto,
    NoEncontrado,
    NombreRepetido,
    TipoActivo,
    TipoInvalido,
    texto_de_tipo_activo,
    umbral_de_formato,
)


def _almacenamiento():
    """El módulo que guarda."""
    return tipos_documentales_sql


def listar(tenant: str) -> list[dict]:
    """Los tipos de UNA organización, en el orden que ella les dio (los nuevos al final, en el de su creación)."""
    return _almacenamiento().listar(tenant)


def obtener(tenant: str, tipo_id: str) -> dict | None:
    return _almacenamiento().obtener(tenant, tipo_id)


def admite_varios(tipo: dict | None) -> bool:
    """¿El tipo ADMITE VARIOS documentos en un mismo expediente? (HU 4 de HITL, NEX-621: el interruptor «Admite varios por expediente» de la tarjeta del
    tipo, `admiteVarios` en sus datos; apagado si no lo trae.) Un tipo así nunca se marca «Tipo documental repetido», y un proceso que lo usa toma el
    documento que entró al expediente más recientemente. No es parte de la DEFINICIÓN del tipo: se puede cambiar con el tipo activo."""
    return isinstance(tipo, dict) and (tipo.get("datos") or {}).get("admiteVarios") is True


def que_admiten_varios(tenant: str) -> frozenset[str]:
    """Los ids de los tipos de la organización que admiten varios documentos por expediente."""
    return frozenset(t["id"] for t in listar(tenant) if admite_varios(t))


def verificacion_al_cargar(tipo: dict | None) -> str | None:
    """El proceso con que se VERIFICA un documento de este tipo en cuanto termina de extraerse al subirlo a un expediente (historia B, NEX-678:
    «recibir un veredicto al cargar un documento, para no ejecutar pasos por separado»), o `None` si el tipo no tiene. Va en sus datos como
    `verificacionAlCargar: {procesoId}` y, como `admiteVarios`, no es parte de la DEFINICIÓN del tipo: se pone y se quita con el tipo activo. El proceso
    es uno del motor de reglas de la organización, y es él quien consulta la API externa («Consultar API») y da el veredicto."""
    dicho = (tipo.get("datos") or {}).get("verificacionAlCargar") if isinstance(tipo, dict) else None
    proceso = dicho.get("procesoId") if isinstance(dicho, dict) else None
    return proceso if isinstance(proceso, str) and proceso.strip() else None


def verificaciones_al_cargar(tenant: str) -> dict[str, str]:
    """`{tipoId: procesoId}` de los tipos de la organización que tienen verificación al cargar."""
    return {t["id"]: proceso for t in listar(tenant) if (proceso := verificacion_al_cargar(t))}


def guardar(tenant: str, tipo_id: str, datos: object, revision: int, por: str) -> tuple[dict, dict | None]:
    """Crea (`revision == 0`) o actualiza (`revision` = la que se editó) un tipo.

    Devuelve `(el tipo como quedó, el tipo ANTERIOR o None)`; el anterior es para que quien llama anote el cambio de estado.
    Levanta `TipoInvalido`, `NoEncontrado` (actualizar uno que no es de esta organización), `Conflicto`, `NombreRepetido` (otro
    tipo de la organización ya se llama así; ver «Nombre único» arriba) o `TipoActivo` (ver «Un tipo activo no se edita» arriba).
    """
    return _almacenamiento().guardar(tenant, tipo_id, datos, revision, por)


def eliminar(tenant: str, tipo_id: str, por: str) -> dict:
    """Quita un tipo de la organización. Devuelve el que se quitó. `NoEncontrado` si no es de ella."""
    return _almacenamiento().eliminar(tenant, tipo_id, por)


def ordenar(tenant: str, ids: list[str], por: str) -> None:
    """Fija el orden de la biblioteca de una organización. Solo cuentan los ids que son SUYOS: el resto se ignora."""
    return _almacenamiento().ordenar(tenant, ids, por)


def tipos_activos(tenant: str) -> list[dict]:
    """Los tipos ACTIVOS de UNA organización, con lo que su clasificador necesita de cada uno. El orden es el de creación.

    Desde el 2026-10-26 cada organización tiene su clasificador (`servicios/clasificadores.py`), así que arma sus categorías solo con
    los suyos: antes eran los de todas, y un documento de una podía caer en un tipo de otra.
    """
    return _almacenamiento().tipos_activos(tenant)


def procesadores_con_dueno() -> dict[str, dict]:
    """`{procesadorId: {tenant, tipo, version}}` de cada procesador que algún tipo conoce, vigente o de su historial.

    Es lo que usa la limpieza de procesadores huérfanos: lo que NO está aquí no tiene dueño en ninguna organización.
    """
    return _almacenamiento().procesadores_con_dueno()

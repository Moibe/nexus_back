"""Almacén de documentos: dónde viven los BYTES de un archivo subido.

**Nadie lo usa todavía, a propósito** (2026-09-08). Se construyó por
adelantado, a pedido explícito, para que el día que exista la tabla `file` en
SQL Server los bytes y su registro puedan nacer juntos sin tener que diseñar
esto con prisa. Mientras tanto no está cableado a ningún endpoint y el
comportamiento de Nexus es exactamente el mismo que antes: un documento sigue
viviendo solo en la memoria del navegador y se pierde al refrescar.

## Qué guarda y qué NO

Guarda bytes y devuelve una RUTA RELATIVA. Los metadatos —nombre original,
MIME, tenant, expediente, quién lo subió— son de la base, no de aquí. Este
módulo no sabe qué es un documento; sabe escribir y leer contenido sin
corromperlo.

## Direccionado por contenido, dentro de cada tenant

La ruta es `{tenant}/{aa}/{bb}/{sha256}` — sin extensión, porque el MIME vive
en la base y dos archivos con los mismos bytes no son dos cosas distintas por
llamarse `.jpg` y `.jpeg`.

  - **Por hash**: subir dos veces la misma INE ocupa un solo objeto, y el hash
    ya lo calcula el front para detectar duplicados en la Bandeja, así que no
    hay trabajo nuevo. Además el nombre es verificable: si el contenido se
    corrompe, deja de coincidir con su propio nombre.
  - **Los dos niveles `aa`/`bb`** (primeros 4 hex del hash) evitan un
    directorio con cien mil entradas. Sobre NFS/CIFS eso degrada de verdad, y
    un `ls` de diagnóstico se vuelve imposible.
  - **Dentro del tenant y no global**: la deduplicación global filtraría
    información entre clientes (el tenant B "hereda" un objeto que solo el A
    subió, y quien mire el almacén sabe que existe), y volvería imposible
    borrar o poner cuota por tenant. Se prefiere gastar disco.

## Qué es un tenant aquí (decidido el 2026-09-24)

**Un tenant por CLIENTE**, y **CSI es superadmin, no un cliente más**. De ahí
salen dos consecuencias que conviene tener presentes antes de tocar este
módulo:

1. **El prefijo separa clientes, y esa separación es el límite de privacidad.**
   La deduplicación por prefijo deja de ser un detalle de eficiencia y pasa a
   ser la garantía de que los documentos de un cliente no se mezclan con los de
   otro. Cambiar la granularidad después NO es un refactor: es mover archivos.

2. **Superadmin NO es un prefijo con permisos especiales.** Este módulo no sabe
   de roles: valida un identificador y escribe. Que CSI pueda mirar lo de todos
   se resuelve ARRIBA —llamando con el prefijo que toque— y nunca aquí. No
   agregar un tenant "csi" que signifique "todos": sería exactamente la fuga
   que la separación por prefijo existe para evitar.

**El material de configuración es aparte.** Los documentos de ejemplo del
asistente no son de ningún cliente: son de CSI configurando un tipo documental,
y su procesador vive en el GCP de CSI. Van bajo un prefijo de operador
(`csi`), separado de los prefijos de cliente. Es la razón por la que el front
puede empezar a subir ejemplos sin que exista todavía un solo tenant en la
base.

**El prefijo NO tiene que ser el identificador del tenant.** La base guarda la
ruta RELATIVA, así que basta una columna de mapeo: hoy puede ser un slug que
asigna la aplicación y mañana el GUID que devuelva `uspCreateTenant`, sin mover
un byte. Lo que sí es irreversible es la GRANULARIDAD, y esa ya quedó decidida
arriba.

## Lo que este módulo NO resuelve, y hay que saberlo antes de usarlo

`borrar` quita el objeto sin preguntar a nadie. Con deduplicación eso es
peligroso: si dos filas de `file` apuntan al mismo hash —el mismo documento
subido a dos expedientes— borrar por una de ellas deja a la otra apuntando a
un archivo que ya no está. El conteo de referencias vive en la base, así que
el borrado real tiene que decidirse allá y llamar aquí solo cuando ya no
quede ninguna referencia. Está documentado en la propia función.

## Es SÍNCRONO

Escribir en un NAS puede tardar. Estas funciones bloquean, así que el endpoint
que las use debe ser un `def` normal y no `async def` — FastAPI lo corre en su
threadpool y no congela el event loop. Es la misma convención que ya sigue
`pyodbc` en este proyecto, por el mismo motivo.
"""

import hashlib
import logging
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

from config import ALMACEN_RUTA

logger = logging.getLogger(__name__)

# Un hash SHA-256 en hexadecimal y nada más. Se valida ANTES de construir una
# ruta con él: es la única defensa contra que algo como "../../etc/passwd"
# llegue desde afuera y se convierta en una escritura fuera del almacén.
_RE_HASH = re.compile(r"^[0-9a-f]{64}$")

# El identificador de tenant que se acepta como segmento de ruta. La base usa
# un GUID; se permite algo más ancho por si cambia, pero nunca separadores ni
# puntos, por el mismo motivo que el hash.
_RE_TENANT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ErrorAlmacen(RuntimeError):
    """Algo salió mal al escribir o leer del almacén.

    Se distingue de un error de validación (esos son `ValueError`) porque
    significan cosas distintas para quien llama: un `ValueError` es un bug o
    entrada mala y no se arregla reintentando; un `ErrorAlmacen` suele ser el
    NAS caído o sin permiso, y ahí reintentar sí tiene sentido.
    """


def esta_configurado() -> bool:
    """Si hay una ruta de almacén definida.

    Existe para que quien llame pueda degradar con elegancia en vez de
    tronar: hoy `ALMACEN_RUTA` viene vacía en todos lados, y eso es un estado
    válido, no un error.
    """
    return bool(ALMACEN_RUTA)


def _raiz() -> Path:
    if not ALMACEN_RUTA:
        raise ErrorAlmacen(
            "El almacén de documentos no está configurado: falta ALMACEN_RUTA en el .env."
        )
    return Path(ALMACEN_RUTA)


# El nombre del archivo que marca "esta carpeta ES el almacén".
#
# POR QUÉ HACE FALTA, desde que el destino es un recurso de red (2026-09-24, el
# NAS //172.10.30.58/Nexus). Si el montaje se cae —un reinicio, un parpadeo de
# red— el punto de montaje sigue existiendo como carpeta VACÍA del disco local.
# Sin esta comprobación, `guardar()` haría `mkdir(parents=True)`, recrearía el
# árbol ahí abajo y escribiría feliz en el disco equivocado. Cuando el NAS
# vuelve, esos archivos quedan TAPADOS por el montaje: el catálogo apunta a
# rutas que ya dan 404 y nadie se enteró en el momento.
#
# El centinela vive DENTRO del recurso compartido, así que solo se ve cuando el
# montaje está de verdad arriba. Se crea una vez al dar de alta el almacén.
CENTINELA = ".nexus-almacen"


def raiz_montada() -> bool:
    """Si la raíz del almacén es la de verdad y no un punto de montaje caído."""
    if not ALMACEN_RUTA:
        return False
    try:
        return (Path(ALMACEN_RUTA) / CENTINELA).exists()
    except OSError:
        # Un montaje colgado puede hacer que hasta el `stat` falle.
        return False


def _exigir_raiz_montada() -> None:
    if not raiz_montada():
        raise ErrorAlmacen(
            f"El almacén no está disponible: no se encuentra '{CENTINELA}' en "
            f"{ALMACEN_RUTA or '(sin configurar)'}. Si es un recurso de red, "
            "probablemente el montaje se cayó. NO se escribe nada para no dejar "
            "archivos en el disco local: revisa el montaje, y si es la primera "
            f"vez, crea el centinela con `touch {ALMACEN_RUTA}/{CENTINELA}`."
        )


def _validar_hash(hash_hex: str) -> str:
    limpio = (hash_hex or "").strip().lower()
    if not _RE_HASH.match(limpio):
        raise ValueError(f"Hash SHA-256 inválido: {hash_hex!r}")
    return limpio


def _validar_tenant(tenant: str) -> str:
    limpio = (tenant or "").strip()
    if not _RE_TENANT.match(limpio):
        raise ValueError(f"Identificador de tenant inválido: {tenant!r}")
    return limpio


def ruta_relativa(tenant: str, hash_hex: str) -> str:
    """La ruta con la que la base debe guardar el objeto.

    RELATIVA a propósito: el día que el NAS cambie de punto de montaje —o que
    esto se mude a un bucket— la columna de la base sigue siendo válida y solo
    cambia `ALMACEN_RUTA`. Guardar la ruta absoluta obligaría a una migración
    de datos por un cambio de infraestructura.
    """
    t = _validar_tenant(tenant)
    h = _validar_hash(hash_hex)
    return f"{t}/{h[0:2]}/{h[2:4]}/{h}"


# La ÚNICA forma de ruta que existe para un objeto: `{tenant}/{aa}/{bb}/{sha256}`,
# con `aa` y `bb` iguales a los cuatro primeros caracteres del hash.
_RE_RELATIVA = re.compile(r"^([A-Za-z0-9_-]{1,64})/([0-9a-f]{2})/([0-9a-f]{2})/([0-9a-f]{64})$")


def _ruta_absoluta(relativa: str) -> Path:
    # Solo rutas de OBJETO. Sin esto, `leer` servía cualquier archivo dentro de
    # la raíz — y ahí viven también los registros internos (`.registro/`, con
    # los hashes de las llaves de todos los clientes y la bandeja de cada uno)
    # y el centinela: `GET /archivos/.registro/llaves.jsonl` los devolvía, y el
    # BFF del front lo dejaba pedir desde cualquier navegador. Lo encontró la
    # revisión del 2026-09-30. Exigir la forma exacta cierra todo lo que no sea
    # un objeto, sin tener que enumerar qué más vive ahí.
    forma = _RE_RELATIVA.match(relativa or "")
    if not forma or forma.group(2) + forma.group(3) != forma.group(4)[:4]:
        raise ValueError(f"La ruta {relativa!r} no es la de un objeto del almacén.")
    destino = (_raiz() / relativa).resolve()
    raiz = _raiz().resolve()
    # Cinturón sobre los tirantes: aunque `ruta_relativa` ya valide sus partes,
    # `leer`/`borrar` reciben la ruta desde la BASE, y una fila corrupta o
    # manipulada no debe poder salir del almacén.
    if raiz != destino and raiz not in destino.parents:
        raise ValueError(f"La ruta {relativa!r} apunta fuera del almacén.")
    return destino


def guardar(tenant: str, contenido: bytes, hash_esperado: str | None = None) -> dict:
    """Guarda los bytes y devuelve dónde quedaron.

    `hash_esperado` es opcional y sirve para VERIFICAR, no para confiar: el
    hash con el que se nombra el objeto siempre se recalcula aquí sobre los
    bytes que de verdad llegaron. Si el front manda el suyo y no coinciden, el
    archivo se corrompió en el camino y es mejor saberlo ahora que descubrirlo
    meses después con un documento ilegible.

    Es idempotente: si el objeto ya existe con ese contenido, no se reescribe
    y `yaExistia` sale en True. Volver a subir el mismo documento no gasta
    disco ni arriesga un archivo a medio escribir.

    La escritura es ATÓMICA: primero a un temporal en el MISMO directorio y
    después `os.replace`, que es atómico dentro del mismo sistema de archivos
    (en POSIX por definición; en Windows vía MoveFileEx con REPLACE_EXISTING).
    Sin eso, un corte de red del NAS a media escritura dejaría un objeto
    truncado con nombre de objeto completo — es decir, basura que se ve válida.
    Con esto, o está entero o no está.

    Dos subidas simultáneas del MISMO archivo no se estorban: cada una escribe
    su propio temporal y la segunda reemplaza a la primera con bytes idénticos.
    Nadie ve nunca un objeto a medias, y no hace falta un lock — que sobre NFS
    sería justo la parte que no se puede confiar.
    """
    if not contenido:
        raise ValueError("No hay contenido que guardar: el archivo llegó vacío.")

    hash_real = hashlib.sha256(contenido).hexdigest()
    if hash_esperado is not None and _validar_hash(hash_esperado) != hash_real:
        raise ValueError(
            "El contenido no coincide con su hash: llegó "
            f"{_validar_hash(hash_esperado)} y los bytes dan {hash_real}."
        )

    _exigir_raiz_montada()

    relativa = ruta_relativa(tenant, hash_real)
    destino = _ruta_absoluta(relativa)
    temporal: Path | None = None

    if destino.exists():
        return {
            "rutaRelativa": relativa,
            "hash": hash_real,
            "bytes": len(contenido),
            "yaExistia": True,
        }

    try:
        destino.parent.mkdir(parents=True, exist_ok=True)
        # `delete=False` + `os.replace` en vez de escribir directo al destino:
        # ver el docstring. El temporal va en el MISMO directorio porque
        # `os.replace` solo es atómico dentro del mismo sistema de archivos, y
        # /tmp casi nunca lo es cuando el destino es un montaje de red.
        with tempfile.NamedTemporaryFile(
            dir=destino.parent, prefix=".tmp-", suffix=".parcial", delete=False
        ) as tmp:
            temporal = Path(tmp.name)
            tmp.write(contenido)
            tmp.flush()
            # Sin esto los bytes pueden estar solo en el caché del sistema: un
            # corte de energía justo después del replace dejaría un archivo
            # vacío con nombre bueno.
            os.fsync(tmp.fileno())
        os.replace(temporal, destino)
    except OSError as exc:
        # Limpiar el temporal si quedó a medias; si esa limpieza también falla
        # no se propaga, porque el error que importa es el de arriba.
        try:
            if temporal is not None:
                temporal.unlink(missing_ok=True)
        except OSError:
            pass
        logger.exception("No se pudo guardar el documento en %s", relativa)
        raise ErrorAlmacen(f"No se pudo guardar el documento: {exc}") from exc

    return {
        "rutaRelativa": relativa,
        "hash": hash_real,
        "bytes": len(contenido),
        "yaExistia": False,
    }


def leer(relativa: str) -> bytes:
    """Devuelve los bytes de un objeto por su ruta relativa.

    No verifica el hash al leer: hacerlo costaría recorrer el archivo entero
    en cada lectura, y el nombre del objeto ya ES su hash, así que quien
    necesite comprobar integridad puede hacerlo sin ayuda de esta función.
    """
    # También al LEER: sin esto, con el montaje caído toda lectura diría "no
    # está en el almacén", que suena a dato perdido cuando el dato está bien y
    # lo que falla es la red.
    _exigir_raiz_montada()

    ruta = _ruta_absoluta(relativa)
    try:
        return ruta.read_bytes()
    except FileNotFoundError as exc:
        raise ErrorAlmacen(f"El documento {relativa} no está en el almacén.") from exc
    except OSError as exc:
        logger.exception("No se pudo leer el documento %s", relativa)
        raise ErrorAlmacen(f"No se pudo leer el documento: {exc}") from exc


@contextmanager
def abrir(relativa: str) -> Iterator[BinaryIO]:
    """El objeto abierto para leer solo un pedazo (sus cabeceras, por ejemplo) sin traerlo entero por la red. Falla igual que `leer`."""
    _exigir_raiz_montada()

    ruta = _ruta_absoluta(relativa)
    try:
        archivo = ruta.open("rb")
    except FileNotFoundError as exc:
        raise ErrorAlmacen(f"El documento {relativa} no está en el almacén.") from exc
    except OSError as exc:
        logger.exception("No se pudo abrir el documento %s", relativa)
        raise ErrorAlmacen(f"No se pudo abrir el documento: {exc}") from exc
    with archivo:
        yield archivo


def existe(relativa: str) -> bool:
    """Si el objeto está. Útil para detectar filas de la base que apuntan a un
    archivo que ya no existe, sin traerse su contenido a memoria.

    "No lo puedo ver" NO es "no está". Con el montaje caído, o si el NAS no
    contesta el `stat`, levanta `ErrorAlmacen` en vez de responder False. Justo
    por el uso de arriba: una limpieza de filas huérfanas que corriera durante
    un parpadeo de red daría por perdido el almacén COMPLETO.
    """
    _exigir_raiz_montada()

    try:
        return _ruta_absoluta(relativa).is_file()
    except OSError as exc:
        logger.exception("No se pudo consultar el documento %s", relativa)
        raise ErrorAlmacen(f"No se pudo consultar el documento: {exc}") from exc


def borrar(relativa: str) -> bool:
    """Borra el objeto. Devuelve False si ya no estaba.

    **OJO con la deduplicación.** Los objetos se direccionan por contenido, así
    que dos filas de `file` —el mismo documento subido a dos expedientes—
    apuntan al MISMO archivo. Borrar aquí por una de ellas deja a la otra
    colgando. Quien llame tiene que haber comprobado en la base que no queda
    ninguna referencia; este módulo no tiene forma de saberlo.

    No borra los directorios que queden vacíos, a propósito: dos borrados
    simultáneos podrían competir por el mismo directorio padre y hacer fallar
    al otro. Un directorio vacío no molesta a nadie.
    """
    try:
        _ruta_absoluta(relativa).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        logger.exception("No se pudo borrar el documento %s", relativa)
        raise ErrorAlmacen(f"No se pudo borrar el documento: {exc}") from exc

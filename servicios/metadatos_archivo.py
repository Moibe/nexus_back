"""Los METADATOS que el archivo trae escritos: cuándo se creó, cuándo se modificó y con qué programa o equipo (NEX-681, 2026-12-26; sin migración).

Decisión de Moibe (2026-12-26): «yo no quiero que los metadatos sirvan para marcar, solo quiero que se extraigan y que también sean parte de los datos
extraídos». La historia pedía dejar «En duda» lo modificado después de creado. Se midió con 48 PDF que nadie alteró (los que traen los programas instalados
en una computadora) y esa regla marcaba 29: firmar, unir o volver a guardar un archivo también cambia la fecha. Así que aquí solo se LEE: nada de esto cambia
el estado de un documento, su confianza ni lo que pide revisión.

Desde el 2026-12-29 (NEX-694) quien arma un proceso puede usarlos en sus reglas: por `SALIDAS` salen del nodo de un tipo documental, como si fueran campos, y
`ejecuciones.preparar` los entrega. Qué alertar lo decide quien arma la regla; sin una que los use, siguen sin cambiar nada.

Qué se lee, y de dónde:

- **PDF**: su diccionario `Info` (`CreationDate`, `ModDate`, `Creator`, `Producer`) y, lo que ahí falte, su paquete XMP;
- **JPG, PNG y TIFF**: EXIF (`DateTimeOriginal`, `DateTime`, `Software`, `Model`), XMP y, en PNG, sus propios renglones (`tIME`, `Software`, `Creation Time`).

Lo que NO se lee, a propósito: el autor, el título y la ubicación de una foto. Pueden ser datos personales y nadie los pidió.

Las fechas salen en ISO 8601 y dicen lo que dice el archivo: con su desfase si lo trae (`2026-01-10T09:30:00-06:00`), y sin él si no (una cámara guarda la hora
local a secas; ponerle una zona sería inventarla). Lo que no se entiende, o es la fecha «cero» de un reloj sin poner (1970, 1980…), se queda en `null`.

Un archivo SIN metadatos es de lo más normal: WhatsApp y las capturas de pantalla no los traen. Tampoco son prueba de nada: se borran y se escriben a mano.

Es una lectura de cabeceras, no del contenido: no se decodifica la imagen ni se abren las páginas, y se puede hacer sobre un archivo abierto sin traerlo entero.
Por eso las imágenes se leen aquí mismo, sin agregarle al servidor una librería de imágenes para cinco etiquetas; el PDF, con `pypdf`, que ya se usa.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import io
import json
import logging
import re
import struct
import zlib
from datetime import datetime
from typing import Any, BinaryIO, Callable

logger = logging.getLogger(__name__)

#: Cuánto se espera a leerlos cuando algo más depende de la respuesta. Tardan milésimas; el tope es para un archivo roto o hecho a propósito para tardar.
ESPERA_S = 5.0
_MAX_PROGRAMA = 200
_MAX_XMP = 1024 * 1024
_MAX_ETIQUETA = 1024
#: Antes de esto no hay archivos de estos formatos: es un reloj sin poner (1601, 1904, 1970 y 1980 son el «cero» de Windows, Mac, Unix y DOS).
_PRIMER_ANIO = 1985

LLAVES = ("creadoEn", "modificadoEn", "programa")
#: Dónde van en la respuesta de una extracción (`_metadata.archivo`), que se guarda tal cual con la corrida (`extractionRuns.metadataJson`).
LLAVE = "archivo"
#: NEX-694 (2026-12-29): los puntos por los que salen del nodo de un tipo documental en el motor de reglas, y cómo se dicen. Espejo de `METADATOS_DEL_ARCHIVO`
#: (reglas.ts). Con arroba, como el del documento entero: ningún campo se llama así. Cada quien decide en su regla qué alertar; sin regla no cambian nada.
SALIDAS = {
    f"@{LLAVE}.creadoEn": "la fecha de creación del archivo",
    f"@{LLAVE}.modificadoEn": "la fecha de modificación del archivo",
    f"@{LLAVE}.programa": "el programa o equipo del archivo",
}


# ── Las tres cosas, como se publican ────────────────────────────────────────

_RE_FECHA = re.compile(
    r"^\s*(?:D:)?\s*(\d{4})[-:/]?(\d{2})[-:/]?(\d{2})"
    r"(?:[T\s]*(\d{2}):?(\d{2})(?::?(\d{2}))?(?:[.,]\d+)?\s*(?:(Z)|([+-])(\d{2})[':]?(\d{2})?)?)?"
)


def fecha(texto: Any, desfase: Any = None) -> str | None:
    """Una fecha de metadatos en ISO 8601, o `None` si no se entiende. Sirve para las de PDF (`D:20260110093000-06'00'`), EXIF (`2026:01:10 09:30:00`) y XMP
    (`2026-01-10T09:30:00-06:00`). `desfase`: el de EXIF, que viene en otra etiqueta. Solo el día (`2026-01-10`) si no trae hora."""
    m = _RE_FECHA.match(_texto(texto))
    if m is None:
        return None
    anio, mes, dia, hora, minuto, segundo, utc, signo, dh, dm = m.groups()
    try:
        # El segundo 60 es uno intercalar, que `datetime` no conoce.
        momento = datetime(int(anio), int(mes), int(dia), int(hora or 0), int(minuto or 0), min(int(segundo or 0), 59))
    except ValueError:
        return None
    if momento.year < _PRIMER_ANIO:
        return None
    if hora is None:
        return momento.strftime("%Y-%m-%d")
    if utc:
        zona = "+00:00"
    elif signo:
        zona = _zona(f"{signo}{dh}:{dm or '00'}")
    else:
        zona = _zona(_texto(desfase))
    return momento.strftime("%Y-%m-%dT%H:%M:%S") + zona


def _zona(texto: str) -> str:
    """`-06:00` si es un desfase que existe (de −12:00 a +14:00); si no, nada: vale más la hora sola que una zona inventada."""
    m = re.match(r"^\s*([+-])(\d{2}):?(\d{2})\s*$", texto)
    if m is None:
        return "+00:00" if texto.strip() == "Z" else ""
    minutos = (int(m[2]) * 60 + int(m[3])) * (-1 if m[1] == "-" else 1)
    return f"{m[1]}{m[2]}:{m[3]}" if int(m[3]) < 60 and -720 <= minutos <= 840 else ""


def _texto(valor: Any) -> str:
    """El texto de una etiqueta, en un renglón: sin caracteres de control y sin espacios de más."""
    if isinstance(valor, (bytes, bytearray)):
        crudo = bytes(valor).split(b"\0", 1)[0]
        try:
            valor = crudo.decode("utf-8")
        except UnicodeDecodeError:
            valor = crudo.decode("latin-1")
    return re.sub(r"[\s\x00-\x1f\x7f-\x9f\u200b\ufeff]+", " ", str(valor or "")).strip()


#: «Imprimir como PDF» deja en `Creator` la presentación completa del navegador; se dice cuál es y qué versión. El orden importa: Edge y Opera también dicen Chrome.
_NAVEGADORES = (("Edg", "Microsoft Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("Chrome", "Google Chrome"), ("Version", "Safari"))


def _nombre(texto: str) -> str:
    if texto.startswith("Mozilla/"):
        for clave, nombre in _NAVEGADORES:
            if m := re.search(rf"{clave}\w*/(\d+)", texto):
                return f"{nombre} {m[1]}"
    # Canva pone ahí el identificador de la cuenta y el del diseño («Canva doc=DAG… user=UAF…»): eso no es el programa.
    return re.sub(r"\s+(?:doc|user|brand|template)=\S*", "", texto)


def programa(*partes: Any) -> str | None:
    """Con qué se hizo, en un renglón: «Microsoft Word 2019», «Adobe Illustrator 27.0 · Adobe PDF library 17.00», «iPhone 14 Pro · 17.5.1». Lo repetido se dice una vez."""
    nombres: list[str] = []
    for parte in partes:
        nombre = _nombre(_texto(parte))
        if not nombre or any(nombre.lower() in otro.lower() for otro in nombres):
            continue
        nombres = [otro for otro in nombres if otro.lower() not in nombre.lower()] + [nombre]
    junto = " · ".join(nombres)
    return (junto if len(junto) <= _MAX_PROGRAMA else junto[: _MAX_PROGRAMA - 1].rstrip() + "…") or None


# ── XMP: el mismo paquete en los cuatro formatos ────────────────────────────


def _de_xmp(paquete: bytes) -> dict[str, str]:
    """Las tres propiedades de un paquete XMP, estén como atributo o como elemento. Se buscan como texto y no con un lector de XML: el archivo lo mandó
    cualquiera, y un XML hecho a propósito puede crecer sin fin al abrirse."""
    if not paquete:
        return {}
    codificacion = "utf-16" if paquete[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    texto = paquete[:_MAX_XMP].decode(codificacion, "replace")
    hallado = {}
    for clave, propiedad in (("creado", "(?:xmp|xap):CreateDate"), ("modificado", "(?:xmp|xap):ModifyDate"), ("programa", "(?:xmp|xap):CreatorTool"), ("productor", "pdf:Producer")):
        m = re.search(rf"""\b{propiedad}\s*=\s*(["'])(?P<a>[^<>]*?)\1|<{propiedad}(?:\s[^<>]*)?>(?P<b>[^<]*)<""", texto)
        if m:
            valor = m["a"] if m["a"] is not None else m["b"]
            for entidad, letra in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
                valor = valor.replace(entidad, letra)
            hallado[clave] = valor
    return hallado


# ── PDF ─────────────────────────────────────────────────────────────────────


def info_de_pdf(lector) -> dict[str, str]:
    """El `Info` de un PDF ya abierto con `pypdf`, solo con lo que aquí se lee (`/CreationDate`, `/ModDate`, `/Creator`, `/Producer`) y completado con su XMP.
    Lo usa también `separar`, para que cada parte conserve lo de su original: por eso todo queda como se escribe en un `Info`."""
    info: dict[str, str] = {}
    try:
        propio = lector.metadata or {}
        for llave in ("/CreationDate", "/ModDate", "/Creator", "/Producer"):
            if llave in propio and (valor := _texto(propio[llave])):
                info[llave] = valor
    except Exception:  # noqa: BLE001 — un `Info` roto no quita que el XMP sirva
        logger.debug("El Info del PDF no se pudo leer", exc_info=True)
    try:
        paquete = lector.trailer["/Root"].get("/Metadata")
        xmp = _de_xmp(paquete.get_object().get_data()) if paquete is not None else {}
    except Exception:  # noqa: BLE001
        logger.debug("El XMP del PDF no se pudo leer", exc_info=True)
        xmp = {}
    for llave, clave in (("/CreationDate", "creado"), ("/ModDate", "modificado"), ("/Creator", "programa"), ("/Producer", "productor")):
        # Una fecha que no se entiende vale lo mismo que ninguna: la del XMP la suple.
        es_fecha = llave.endswith("Date")
        if llave not in info or (es_fecha and fecha(info[llave]) is None):
            info.pop(llave, None)
            if valor := _fecha_de_info(xmp.get(clave)) if es_fecha else _texto(xmp.get(clave)):
                info[llave] = valor
    return info


def _fecha_de_info(texto: Any) -> str:
    """Una fecha de XMP como se escribe en el `Info`: `2026-01-10T09:30:00-06:00` → `D:20260110093000-06'00'`. Vacío si no se entiende."""
    iso = fecha(texto)
    if iso is None:
        return ""
    return "D:" + re.sub(r"\D", "", iso[:19]) + (f"{iso[19:22]}'{iso[23:]}'" if len(iso) > 19 else "")


def _de_pdf(f: BinaryIO) -> dict[str, str | None] | None:
    import pypdf  # como en `separar`: si faltara, solo se pierde esto

    f.seek(0)
    lector = pypdf.PdfReader(f)
    if lector.is_encrypted and not lector.decrypt(""):
        return None  # pide contraseña: lo que traiga no se puede saber
    info = info_de_pdf(lector)
    return {
        "creadoEn": fecha(info.get("/CreationDate")),
        "modificadoEn": fecha(info.get("/ModDate")),
        "programa": programa(info.get("/Creator"), info.get("/Producer")),
    }


# ── Imágenes ────────────────────────────────────────────────────────────────

_EQUIPO, _SOFTWARE, _MODIFICADA, _XMP, _EXIF = 0x0110, 0x0131, 0x0132, 0x02BC, 0x8769
_TOMADA, _DIGITALIZADA, _DESFASE_MODIFICADA, _DESFASE_TOMADA, _DESFASE_DIGITALIZADA = 0x9003, 0x9004, 0x9010, 0x9011, 0x9012
_SE_LEEN = frozenset({_EQUIPO, _SOFTWARE, _MODIFICADA, _XMP, _TOMADA, _DIGITALIZADA, _DESFASE_MODIFICADA, _DESFASE_TOMADA, _DESFASE_DIGITALIZADA})
#: Cuántos bytes ocupa un valor de cada tipo de TIFF.
_ANCHO = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def _etiquetas(f: BinaryIO) -> dict[int, bytes]:
    """Las etiquetas que interesan de una estructura TIFF que empieza en el byte 0 de `f`: un archivo TIFF entero, o el bloque EXIF de un JPG o un PNG."""
    f.seek(0)
    cabecera = f.read(8)
    orden = {b"II*\0": "<", b"MM\0*": ">"}.get(cabecera[:4])
    if orden is None or len(cabecera) < 8:
        return {}
    halladas: dict[int, bytes] = {}
    # El directorio principal y, colgado de él, el de EXIF. Ninguno más: lo que hubiera después son miniaturas u otras páginas.
    directorio: int | None = struct.unpack(orden + "I", cabecera[4:])[0]
    for _ in range(2):
        if not directorio:
            break
        f.seek(directorio)
        cuantas = f.read(2)
        if len(cuantas) < 2:
            break
        entradas = f.read(12 * min(struct.unpack(orden + "H", cuantas)[0], 1000))
        directorio = None
        for i in range(0, len(entradas) - 11, 12):
            etiqueta, tipo, cuantos = struct.unpack(orden + "HHI", entradas[i : i + 8])
            if etiqueta == _EXIF:
                directorio = struct.unpack(orden + "I", entradas[i + 8 : i + 12])[0]
            elif etiqueta in _SE_LEEN and etiqueta not in halladas:
                ocupa = _ANCHO.get(tipo, 1) * cuantos
                if ocupa <= 4:
                    halladas[etiqueta] = entradas[i + 8 : i + 8 + ocupa]
                else:
                    f.seek(struct.unpack(orden + "I", entradas[i + 8 : i + 12])[0])
                    halladas[etiqueta] = f.read(min(ocupa, _MAX_XMP if etiqueta == _XMP else _MAX_ETIQUETA))
    return halladas


def _de_imagen(exif: dict[int, bytes], xmp: dict[str, str], software: Any = None, creada: Any = None, modificada: str | None = None) -> dict[str, str | None]:
    return {
        "creadoEn": fecha(exif.get(_TOMADA), exif.get(_DESFASE_TOMADA))
        or fecha(exif.get(_DIGITALIZADA), exif.get(_DESFASE_DIGITALIZADA))
        or fecha(xmp.get("creado"))
        or fecha(creada),
        "modificadoEn": fecha(exif.get(_MODIFICADA), exif.get(_DESFASE_MODIFICADA)) or fecha(xmp.get("modificado")) or modificada,
        # El modelo del equipo va antes porque un teléfono pone en `Software` solo su versión («17.5.1»), que sola no dice nada.
        "programa": programa(exif.get(_EQUIPO), _texto(exif.get(_SOFTWARE)) or _texto(software) or xmp.get("programa")),
    }


def _de_tiff(f: BinaryIO) -> dict[str, str | None]:
    exif = _etiquetas(f)
    return _de_imagen(exif, _de_xmp(exif.get(_XMP, b"")))


def _de_jpeg(f: BinaryIO) -> dict[str, str | None]:
    f.seek(2)
    exif: dict[int, bytes] = {}
    xmp: dict[str, str] = {}
    while (marca := f.read(1)) == b"\xff":
        while marca == b"\xff":
            marca = f.read(1)
        if not marca or marca in b"\xd9\xda":  # se acabó, o empieza la imagen: ya no hay más cabeceras
            break
        if marca == b"\x01" or 0xD0 <= marca[0] <= 0xD8:  # estas no traen nada detrás
            continue
        largo = f.read(2)
        if len(largo) < 2 or (ocupa := struct.unpack(">H", largo)[0] - 2) < 0:
            break
        if marca != b"\xe1":
            f.seek(ocupa, io.SEEK_CUR)
            continue
        segmento = f.read(ocupa)
        if segmento.startswith(b"Exif\0") and not exif:
            exif = _etiquetas(io.BytesIO(segmento[6:]))
        elif segmento.startswith(b"http://ns.adobe.com/xap/1.0/\0") and not xmp:
            xmp = _de_xmp(segmento[29:])
    return _de_imagen(exif, xmp)


def _de_png(f: BinaryIO) -> dict[str, str | None]:
    f.seek(8)
    exif: dict[int, bytes] = {}
    textos: dict[bytes, bytes] = {}
    modificada = None
    while len(cabecera := f.read(8)) == 8:
        ocupa, clase = struct.unpack(">I4s", cabecera)
        if clase == b"IEND":
            break
        if clase not in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME") or ocupa > _MAX_XMP:
            f.seek(ocupa + 4, io.SEEK_CUR)
            continue
        datos = f.read(ocupa)
        f.seek(4, io.SEEK_CUR)
        if clase == b"eXIf":
            exif = exif or _etiquetas(io.BytesIO(datos.removeprefix(b"Exif\0\0")))
        elif clase == b"tIME":
            if len(datos) == 7:  # por norma, en hora universal
                modificada = fecha("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}Z".format(*struct.unpack(">HBBBBB", datos)))
        else:
            clave, _, valor = datos.partition(b"\0")
            textos.setdefault(clave, _texto_de_png(clase, valor))
    exif = exif or _etiquetas(io.BytesIO(_perfil_de_png(textos.get(b"Raw profile type exif", b"")).removeprefix(b"Exif\0\0")))
    return _de_imagen(exif, _de_xmp(textos.get(b"XML:com.adobe.xmp", b"")), textos.get(b"Software"), textos.get(b"Creation Time"), modificada)


def _texto_de_png(clase: bytes, valor: bytes) -> bytes:
    """Lo que dice un renglón de texto de un PNG, ya descomprimido (con tope: comprimido puede ocupar mil veces menos de lo que mide)."""
    comprimido = clase == b"zTXt"
    if clase == b"iTXt":
        comprimido = valor[:1] == b"\x01"
        valor = valor[2:].split(b"\0", 2)[-1]
    elif comprimido:
        valor = valor[1:]
    try:
        return zlib.decompressobj().decompress(valor, _MAX_XMP) if comprimido else valor
    except zlib.error:
        return b""


def _perfil_de_png(texto: bytes) -> bytes:
    """El EXIF como lo guardan GIMP e ImageMagick en un PNG: un renglón de texto con su nombre, cuántos bytes son y los bytes en hexadecimal."""
    renglones = texto.split(b"\n", 3)
    try:
        return bytes.fromhex(renglones[3].decode("ascii")) if len(renglones) == 4 else b""
    except ValueError:
        return b""


# ── Lo que usan los demás ───────────────────────────────────────────────────


def leer(archivo: bytes | BinaryIO) -> dict[str, str | None] | None:
    """`{creadoEn, modificadoEn, programa}` de un PDF, JPG, PNG o TIFF, cada uno `null` si el archivo no lo trae (los tres en `null`: no trae metadatos).

    `None` si no se pudo leer: está dañado, pide contraseña o es de otro formato. No es lo mismo que no traerlos. Nunca levanta. Qué formato es lo dice el
    archivo mismo, no su nombre ni el tipo con que se subió."""
    f = io.BytesIO(archivo) if isinstance(archivo, (bytes, bytearray)) else archivo
    try:
        f.seek(0)
        cabeza = f.read(1024)
        if cabeza.startswith(b"\xff\xd8\xff"):
            return _de_jpeg(f)
        if cabeza.startswith(b"\x89PNG\r\n\x1a\n"):
            return _de_png(f)
        if cabeza.startswith((b"II*\0", b"MM\0*")):
            return _de_tiff(f)
        if b"%PDF-" in cabeza:
            return _de_pdf(f)
    except Exception as exc:  # noqa: BLE001 — un archivo dañado no detiene nada
        logger.info("No se pudieron leer los metadatos de un archivo (%s)", type(exc).__name__)
    return None


async def revisar(contenido: bytes) -> dict[str, str | None] | None:
    """`leer`, sin detener al servidor y con tope de espera. Nunca levanta: son un dato más, y el documento se procesa igual sin ellos."""
    return await _con_tope(leer, contenido)


async def revisar_guardado(relativa: str) -> dict[str, str | None] | None:
    """Los de un archivo que ya está en el almacén, igual que `revisar`. `None` también si el almacén no contesta."""
    return await _con_tope(_leer_guardado, relativa)


_HILOS = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="metadatos")


def revisar_guardado_y_esperar(relativa: str) -> dict[str, str | None] | None:
    """`revisar_guardado` para quien no es asíncrono (`ejecuciones.preparar`), con el mismo tope."""
    try:
        return _HILOS.submit(_leer_guardado, relativa).result(ESPERA_S)
    except concurrent.futures.TimeoutError:
        logger.warning("Leer los metadatos de un archivo tardó más de %s s: se sigue sin ellos", ESPERA_S)
        return None


def _leer_guardado(relativa: str) -> dict[str, str | None] | None:
    from servicios import almacen

    try:
        with almacen.abrir(relativa) as f:
            return leer(f)
    except (almacen.ErrorAlmacen, ValueError) as exc:
        logger.warning("No se pudo abrir %s para leer sus metadatos: %s", relativa, exc)
        return None


async def _con_tope(como: Callable[[Any], dict[str, str | None] | None], que: Any) -> dict[str, str | None] | None:
    try:
        return await asyncio.wait_for(asyncio.to_thread(como, que), ESPERA_S)
    except asyncio.TimeoutError:
        logger.warning("Leer los metadatos de un archivo tardó más de %s s: se sigue sin ellos", ESPERA_S)
        return None


def guardados(metadata_json: str | None) -> dict[str, str | None] | None:
    """Los que se guardaron con una extracción (su `metadataJson`), solo con lo esperado. `None` si es de antes de que se leyeran, o si no se pudieron leer."""
    try:
        valor = (json.loads(metadata_json) if metadata_json else {}).get(LLAVE)
    except (ValueError, AttributeError):
        return None
    if not isinstance(valor, dict):
        return None
    return {llave: valor[llave] if isinstance(valor.get(llave), str) and valor[llave] else None for llave in LLAVES}

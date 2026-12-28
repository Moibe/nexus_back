"""«Separar por páginas»: un PDF que trae VARIOS documentos se parte en uno por rango de páginas (HU 4 de HITL, NEX-621, entrega 3; 0032).

Decisión del 2026-12-14 (Moibe: «si, adelante»): la separación la indica una persona con los rangos («1-2, 3-5»); el sistema no intenta adivinar
dónde empieza cada documento. Cada parte nace como un documento nuevo (se clasifica y se extrae como si se hubiera subido) y el original sale del
expediente como `separado`. Solo PDF de dos o más páginas.

`pypdf` se importa al usarse: si el servidor no lo tiene instalado, separar dice que no está disponible y lo demás sigue funcionando.
"""

from __future__ import annotations

import io
import re

#: Cuántas partes se aceptan de un archivo.
MAX_PARTES = 20


class SepararInvalido(ValueError):
    """Los rangos no sirven (fuera del documento, encimados, vacíos…). El mensaje se puede mostrar."""


class SepararNoDisponible(RuntimeError):
    """El servidor no tiene con qué partir PDF (`pypdf`)."""


def _pypdf():
    try:
        import pypdf
    except ImportError as exc:  # pragma: no cover — depende de la instalación
        raise SepararNoDisponible("Separar por páginas no está disponible en este servidor.") from exc
    return pypdf


def paginas_de(contenido: bytes) -> int:
    """Cuántas páginas tiene el PDF. Levanta `SepararInvalido` si no se puede leer como PDF."""
    pypdf = _pypdf()
    try:
        return len(pypdf.PdfReader(io.BytesIO(contenido)).pages)
    except SepararNoDisponible:
        raise
    except Exception as exc:  # noqa: BLE001 — un PDF dañado o cifrado
        raise SepararInvalido("No se pudo leer el PDF para separarlo.") from exc


_RANGO = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+)\s*)?$")


def leer_rangos(texto: str, total: int) -> list[tuple[int, int]]:
    """«1-2, 3-5, 6» → `[(1, 2), (3, 5), (6, 6)]`. Cada rango dentro del documento, en orden y sin encimarse; al menos dos partes, o una que no
    sea el documento entero (separar en una sola parte igual al original no separa nada). Levanta `SepararInvalido` con el motivo."""
    if not isinstance(texto, str) or not texto.strip():
        raise SepararInvalido("Escribe las páginas de cada documento, por ejemplo «1-2, 3-5».")
    partes: list[tuple[int, int]] = []
    for pedazo in texto.replace(";", ",").split(","):
        if not pedazo.strip():
            continue
        m = _RANGO.match(pedazo)
        if not m:
            raise SepararInvalido(f"«{pedazo.strip()}» no es un rango de páginas: escríbelo como «3-5» o «6».")
        desde = int(m.group(1))
        hasta = int(m.group(2) or desde)
        if desde < 1 or hasta > total or desde > hasta:
            raise SepararInvalido(f"«{pedazo.strip()}» está fuera del documento: tiene {total} páginas.")
        if partes and desde <= partes[-1][1]:
            raise SepararInvalido("Los rangos van en orden y sin encimarse (por ejemplo «1-2, 3-5»).")
        partes.append((desde, hasta))
    if not partes:
        raise SepararInvalido("Escribe las páginas de cada documento, por ejemplo «1-2, 3-5».")
    if len(partes) > MAX_PARTES:
        raise SepararInvalido(f"A lo más {MAX_PARTES} partes por archivo.")
    if len(partes) == 1 and partes[0] == (1, total):
        raise SepararInvalido("Ese rango es el documento entero: indica al menos dos partes.")
    return partes


def partir(contenido: bytes, partes: list[tuple[int, int]]) -> list[bytes]:
    """Un PDF por rango, con esas páginas tal cual (sin volver a rasterizar). Cada parte conserva cuándo y con qué se hizo su ORIGINAL (NEX-681): es el mismo
    documento, y sin esto diría «pypdf», sin fechas."""
    from servicios.metadatos_archivo import info_de_pdf

    pypdf = _pypdf()
    lector = pypdf.PdfReader(io.BytesIO(contenido))
    # El `/Producer` vacío quita el que `pypdf` pone solo cuando el original no dice con qué se hizo.
    info = {"/Producer": "", **info_de_pdf(lector)}
    salida: list[bytes] = []
    for desde, hasta in partes:
        escritor = pypdf.PdfWriter()
        for i in range(desde - 1, hasta):
            escritor.add_page(lector.pages[i])
        escritor.add_metadata(info)
        buf = io.BytesIO()
        escritor.write(buf)
        salida.append(buf.getvalue())
    return salida


def nombre_de_parte(original: str, desde: int, hasta: int) -> str:
    """«acta.pdf», 3, 5 → «acta (págs. 3-5).pdf»; una sola página, «acta (pág. 6).pdf»."""
    base = original[:-4] if original.lower().endswith(".pdf") else original
    paginas = f"pág. {desde}" if desde == hasta else f"págs. {desde}-{hasta}"
    return f"{base} ({paginas}).pdf"

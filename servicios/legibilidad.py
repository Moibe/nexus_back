"""Por qué no se pudo abrir un archivo, dicho para quien lo subió (NEX-664, 2026-12-16).

Cuando Google dice que un documento no abre da tres posibilidades a la vez («puede estar dañado, incompleto o protegido con contraseña»), y lo que la
persona tiene que hacer es distinto en cada una. Aquí se mira el archivo para decir cuál es. SOLO se llama DESPUÉS de que el proveedor lo rechazó: no decide
si un archivo se procesa (pypdf abre cosas que Google no, y al revés), solo explica.
"""

from __future__ import annotations

import io
import logging

logger = logging.getLogger(__name__)

MENSAJE_CONTRASENA = "El PDF está protegido con contraseña: quítasela y vuelve a subirlo"
MENSAJE_PDF_DANADO = "El PDF está dañado o incompleto y no se puede abrir"
MENSAJE_IMAGEN_DANADA = "La imagen está dañada o incompleta y no se puede abrir"
#: El de siempre (`routers/ia.py`), para cuando mirándolo no se distingue.
MENSAJE_SIN_DISTINGUIR = "El archivo no se pudo abrir: puede estar dañado, incompleto o protegido con contraseña"


def por_que_no_abre(contenido: bytes, mime: str) -> str:
    """El motivo en una frase, sin punto final. Nunca levanta."""
    if (mime or "").startswith("image/"):
        return MENSAJE_IMAGEN_DANADA
    if mime != "application/pdf":
        return MENSAJE_SIN_DISTINGUIR
    try:
        import pypdf
    except ImportError:  # pragma: no cover — depende de la instalación
        return MENSAJE_SIN_DISTINGUIR
    # pypdf avisa por su log de cada cosa rara que encuentra en un PDF dañado: aquí ya se sabe que lo está.
    ruidoso = logging.getLogger("pypdf")
    antes = ruidoso.level
    ruidoso.setLevel(logging.CRITICAL)
    try:
        lector = pypdf.PdfReader(io.BytesIO(contenido))
        if lector.is_encrypted and not lector.decrypt(""):
            return MENSAJE_CONTRASENA
        return MENSAJE_SIN_DISTINGUIR if len(lector.pages) else MENSAJE_PDF_DANADO
    except Exception as exc:  # noqa: BLE001 — cualquier cosa que truene al abrirlo es que está dañado
        logger.info("pypdf tampoco abre el archivo: %s", type(exc).__name__)
        return MENSAJE_PDF_DANADO
    finally:
        ruidoso.setLevel(antes)

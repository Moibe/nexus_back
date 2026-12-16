"""Configuración de logging.

Mismo patrón que el proyecto hermano `document_ai`: INFO/DEBUG a stdout y
WARNING/ERROR/CRITICAL a stderr, para aprovechar que pm2 ya separa esos streams
en `<app>-out.log` y `<app>-error.log`.

Sin esto, bajo pm2 los `logger.info` no se emiten en absoluto y los
`logger.error/exception` salen por el handler de último recurso de Python, sin
timestamp ni nombre de módulo — o sea, imposible correlacionar nada durante un
incidente.
"""

import logging
import sys
from contextvars import ContextVar

#: La llamada saliente en curso lleva datos de una organización en su dirección: un RFC en la ruta, la credencial de un conector en la consulta. Con
#: esto encendido `httpx` no la escribe en el log (ver `FiltroDeDirecciones`); quien la enciende anota lo suyo, sin esos datos.
llamada_reservada: ContextVar[bool] = ContextVar("llamada_reservada", default=False)


class FiltroNivelMaximo(logging.Filter):
    """Deja pasar únicamente registros con severidad MENOR al nivel indicado."""

    def __init__(self, nivel_maximo):
        super().__init__()
        self.nivel_maximo = nivel_maximo

    def filter(self, record):
        return record.levelno < self.nivel_maximo


class FiltroDeDirecciones(logging.Filter):
    """Lo que `httpx` escribe de cada llamada saliente, sin lo que no debe quedar en un archivo.

    `httpx` anota en INFO el método y la dirección COMPLETA de cada petición («HTTP Request: GET https://…?api_key=…»), y el logger raíz está en INFO:
    la credencial de un conector que viaja «como un parámetro en la dirección» quedaba en claro en `<app>-out.log` (visto el 2026-12-16, al hacer
    NEX-660). Aquí se quita la consulta (`?…`) de todas, y las reservadas (`llamada_reservada`) no se escriben: en ellas también la ruta puede traer un
    dato de una persona. Las demás (Document AI, Gemini, avisos) se siguen viendo con su host, su ruta y su código, que es lo que sirve para diagnosticar.
    """

    def filter(self, record):
        if llamada_reservada.get():
            return False
        if isinstance(record.args, tuple) and len(record.args) > 1:
            direccion = str(record.args[1])
            if "?" in direccion:
                record.args = (record.args[0], direccion.split("?", 1)[0] + "?…", *record.args[2:])
        return True


def configurar_logging(nivel=logging.INFO):
    """Configura el logger raíz. Se llama UNA vez, al inicio de `app.py`, antes
    de importar los routers (para que cualquier log de import ya salga con
    formato)."""
    formato = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handler_stdout = logging.StreamHandler(sys.stdout)
    handler_stdout.setLevel(nivel)
    handler_stdout.setFormatter(formato)
    handler_stdout.addFilter(FiltroNivelMaximo(logging.WARNING))

    handler_stderr = logging.StreamHandler(sys.stderr)
    handler_stderr.setLevel(logging.WARNING)
    handler_stderr.setFormatter(formato)

    root = logging.getLogger()
    root.setLevel(nivel)
    root.handlers = [handler_stdout, handler_stderr]

    cliente_http = logging.getLogger("httpx")
    if not any(isinstance(f, FiltroDeDirecciones) for f in cliente_http.filters):
        cliente_http.addFilter(FiltroDeDirecciones())

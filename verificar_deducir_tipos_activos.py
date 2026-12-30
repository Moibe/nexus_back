"""Verificación de `deducir_tipos_activos.py`: cambiar cómo se piden los campos de los tipos que ya están activos, y solo de esos.
Sin red ni base: el registro de tipos y Google son de mentiras, y Google anota lo que le mandan.

Correr con:  python verificar_deducir_tipos_activos.py
Mismo espíritu que los otros verificar_*.py: casos concretos, salida legible, exit code 1 si algo no cuadra.
"""

import asyncio
import contextlib
import copy
import io

import deducir_tipos_activos as guion
from servicios import procesadores, tipos_documentales
from servicios.almacen import ErrorAlmacen
from servicios.esquema import esquema_desde_campos

fallas = 0


def ok(texto: str) -> None:
    print(f"  OK  {texto}")


def mal(texto: str) -> None:
    global fallas
    fallas += 1
    print(f"  NO  {texto}")


def caso(titulo: str) -> None:
    print(f"\n{titulo}")


def es(que: str, real: object, esperado: object) -> None:
    if real == esperado:
        ok(que)
    else:
        mal(f"{que}: quedó {real!r}, se esperaba {esperado!r}")


CAMPOS = [
    {"nombre": "Nombre", "tipoDato": "texto", "descripcion": "Como está impreso."},
    {"nombre": "Socios", "tipoDato": "grupo", "cardinalidad": "multiple", "subcampos": [{"nombre": "Nombre"}, {"nombre": "Tipo", "tipoDato": "lista", "valoresLista": ["A"]}]},
]
VIEJO = esquema_desde_campos("Acta", "Un acta.", CAMPOS)
NUEVO = esquema_desde_campos("Acta", "Un acta.", CAMPOS, deduciendo=True)

TIPOS = {
    "org-1": [
        {"id": "a", "datos": {"nombre": "Acta", "estado": "activo", "version": 3, "procesadorId": "p-acta", "historialVersiones": [{"version": 2, "procesadorId": "p-acta-v2"}]}},
        {"id": "b", "datos": {"nombre": "Factura", "estado": "activo", "version": 1, "procesadorId": "p-factura"}},
        {"id": "c", "datos": {"nombre": "En edición", "estado": "borrador", "version": 1, "procesadorId": "p-borrador"}},
        {"id": "d", "datos": {"nombre": "Sin extractor", "estado": "activo"}},
    ],
    "org-2": [{"id": "e", "datos": {"nombre": "De otra organización", "estado": "activo", "version": 1, "procesadorId": "p-ajeno"}}],
}

google: dict[str, dict] = {}
pedidos: list[tuple[str, str]] = []
caidos: set[str] = set()


def empieza() -> None:
    google.clear()
    google.update({p: copy.deepcopy(VIEJO) for p in ("p-acta", "p-acta-v2", "p-factura", "p-borrador", "p-ajeno")})
    pedidos.clear()
    caidos.clear()
    procesadores._CACHE_ESTRUCTURA.clear()


async def pedir(cliente, metodo, api, ruta, **kw):
    procesador = ruta.split("/processors/")[1].split("/")[0]
    pedidos.append((metodo, procesador))
    assert api == "v1beta3" and ruta.endswith("/dataset/datasetSchema"), ruta
    if procesador in caidos:
        raise procesadores.DocumentAIError("Document AI respondió 503", status_code=503)
    if metodo == "PATCH":
        assert kw["json"]["name"] == ruta
        google[procesador] = copy.deepcopy(kw["json"]["documentSchema"])
    return {"name": ruta, "documentSchema": copy.deepcopy(google[procesador])}


def listar(tenant: str) -> list[dict]:
    if tenant == "sin-base":
        raise ErrorAlmacen("La base no contesta")
    return copy.deepcopy(TIPOS.get(tenant, []))


procesadores._pedir = pedir  # type: ignore[assignment]
tipos_documentales.listar = listar  # type: ignore[assignment]


def corre(*argumentos: str) -> tuple[int, str]:
    salida = io.StringIO()
    with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(salida):
        codigo = asyncio.run(guion.main(list(argumentos)))
    return codigo, salida.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
caso("[1] Sin --confirmar solo dice qué cambiaría")
empieza()
codigo, dice = corre("org-1")
es("lee los dos activos con extractor, y no escribe nada", (codigo, pedidos), (0, [("GET", "p-acta"), ("GET", "p-factura")]))
es("los esquemas quedan como estaban", all(e == VIEJO for e in google.values()), True)
es("dice cuántos campos de cada uno", (dice.count("3 campos"), "Se cambiarían 2 de 3." in dice, "Con --confirmar" in dice), (2, True, True))

caso("[2] Con --confirmar cambia los activos de ESA organización, y nada más")
empieza()
procesadores._CACHE_ESTRUCTURA["p-acta"] = (0.0, {})
codigo, dice = corre("org-1", "--confirmar")
es("quedan como si se activaran hoy: solo cambia el método", (codigo, google["p-acta"] == NUEVO, google["p-factura"] == NUEVO), (0, True, True))
es("la versión anterior, el que está en edición y el de otra organización no se tocan", [google[p] == VIEJO for p in ("p-acta-v2", "p-borrador", "p-ajeno")], [True, True, True])
es("lo dice", ("Se cambiaron 2 de 3." in dice, "sin extractor" in dice, "Con --confirmar" in dice), (True, True, False))
es("y se olvida la estructura que se tenía en memoria", "p-acta" in procesadores._CACHE_ESTRUCTURA, False)

caso("[3] Volverlo a correr no hace nada")
pedidos.clear()
codigo, dice = corre("org-1", "--confirmar")
es("no escribe: ya estaban", (codigo, [m for m, _ in pedidos], dice.count("ya estaba")), (0, ["GET", "GET"], 2))

caso("[4] --regresar los deja como estaban")
codigo, _ = corre("org-1", "--regresar")
es("sin --confirmar, no", (codigo, google["p-acta"] == NUEVO), (0, True))
codigo, _ = corre("org-1", "--regresar", "--confirmar")
es("con --confirmar, sí", (codigo, google["p-acta"] == VIEJO, google["p-factura"] == VIEJO), (0, True, True))

caso("[5] Si Google falla con uno, sigue con los demás y lo dice")
empieza()
caidos.add("p-acta")
codigo, dice = corre("org-1", "--confirmar")
es("termina en 1, con el otro cambiado", (codigo, google["p-acta"] == VIEJO, google["p-factura"] == NUEVO, "Fallaron 1." in dice), (1, True, True, True))
caidos.clear()
codigo, dice = corre("org-1", "--confirmar")
es("al repetirlo cambia el que faltaba", (codigo, google["p-acta"] == NUEVO, "Se cambiaron 1 de 3." in dice), (0, True, True))

caso("[6] Con --tipo, solo esos")
empieza()
codigo, dice = corre("org-1", "--tipo", " factura ", "--confirmar")
es("cambia el que se nombró, sin fijarse en mayúsculas ni espacios, y no los demás", (codigo, google["p-factura"] == NUEVO, google["p-acta"] == VIEJO, "Se cambiaron 1 de 1." in dice), (0, True, True, True))
codigo, dice = corre("org-1", "--tipo", "Factura", "--tipo", "Acta", "--confirmar")
es("se puede repetir", (codigo, google["p-acta"] == NUEVO, "Se cambiaron 1 de 2." in dice), (0, True, True))
empieza()
codigo, dice = corre("org-1", "--tipo", "Acta", "--tipo", "Facturas", "--tipo", "En edición", "--confirmar")
es("con un nombre que no es de un tipo activo no cambia ninguno, y dice cuál", (codigo, pedidos, "se llame así: Facturas, En edición. No se cambió nada." in dice), (1, [], True))

caso("[7] Una organización sin tipos activos (o un guid mal escrito), y la base sin contestar")
pedidos.clear()
codigo, dice = corre("no-existe", "--confirmar")
es("lo dice, termina en 1 y no llama a Google", (codigo, "¿está bien escrito su guid?" in dice, pedidos), (1, True, []))
codigo, dice = corre("sin-base")
es("sin base: lo dice y termina en 1", (codigo, "No se pudieron leer" in dice), (1, True))
try:
    with contextlib.redirect_stderr(io.StringIO()):
        asyncio.run(guion.main([]))
    mal("sin organización corrió")
except SystemExit as exc:
    es("sin decir de cuál organización, no corre", exc.code, 2)

print()
print("=== FALLÓ ===" if fallas else "=== CAMBIO DE TIPOS ACTIVOS VERIFICADO ===")
raise SystemExit(1 if fallas else 0)

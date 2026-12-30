"""Verificación de `extraer_con_procesador` vs `extraer_ine`.
Sin red: se sustituye `_procesar` por una respuesta de Document AI de mentiras.

Correr con:  python verificar_extraccion_generica.py
Mismo espíritu que los otros verificar_*.py: casos concretos, salida legible,
exit code 1 si algo no cuadra.

Lo que cuida: que sacar el cuerpo genérico de `extraer_ine` (2026-09-07, para
que un tipo documental dado de alta desde el wizard se extraiga con SU PROPIO
procesador) no le haya cambiado NADA a la extracción de INE, y que el camino
genérico no arrastre las limpiezas que solo tienen sentido en una credencial.
"""

import asyncio
import json
import logging

from servicios import ia

fallas = 0


def ok(texto: str) -> None:
    print(f"  OK  {texto}")


def mal(texto: str) -> None:
    global fallas
    fallas += 1
    print(f"  NO  {texto}")


def caso(titulo: str) -> None:
    print(f"\n{titulo}")


def entidad(tipo: str, texto: str, confianza: float = 0.9) -> dict:
    return {"type": tipo, "mentionText": texto, "confidence": confianza}


# Una respuesta con los dos casos que INE limpia: el estado con punto final y
# el `fecha_registro` compuesto ("2024 00").
RESPUESTA = {
    "document": {
        "text": "",
        "pages": [],
        "entities": [
            entidad("curp", "BEEM900101HDFXXX01"),
            entidad("fecha_registro", "2024 00"),
            {
                "type": "domicilio",
                "mentionText": "",
                "confidence": 0.9,
                "properties": [entidad("estado", "SON."), entidad("localidad", "HUATABAMPO,")],
            },
        ],
    }
}

llamadas: list[tuple] = []


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    llamadas.append((procesador_id, version))
    return RESPUESTA


ia._procesar = _procesar_falso  # type: ignore[assignment]


_ESTRUCTURA_REAL = ia._estructura_de  # la de verdad, para el caso [17]


async def _sin_estructura(procesador_id):
    return None


# Sin esto `extraer_con_procesador` iría a Google a leer el esquema del procesador: este verificador es OFFLINE. Con `None` se
# aplana por lo que llegó, que es lo que hacían los casos de abajo antes de que existiera la estructura.
ia._estructura_de = _sin_estructura  # type: ignore[assignment]


# ── INE: las limpiezas siguen aplicándose ────────────────────────────────────
caso("[1] extraer_ine sigue quitando el punto final del estado")
ine = asyncio.run(ia.extraer_ine(b"x", "image/jpeg"))
estado = ine.get("domicilio", {}).get("estado", {})
if estado.get("value_normalized") == "SON" and estado.get("value_raw") == "SON.":
    ok("value_normalized='SON' y value_raw='SON.' (el crudo conserva el punto)")
else:
    mal(f"quedó: {estado}")

caso("[2] extraer_ine sigue partiendo fecha_registro en año + numero_emision")
registro = ine.get("fecha_registro", {})
if registro.get("value_normalized") == "2024" and registro.get("numero_emision") == "00":
    ok("value_normalized='2024', numero_emision='00'")
else:
    mal(f"quedó: {registro}")

caso("[3] extraer_ine arma la respuesta completa (ocr, las dos confianzas, _metadata)")
for llave in ("ocr", "confianza_promedio", "confianza_minima", "_metadata"):
    if llave in ine:
        ok(f"'{llave}' presente")
    else:
        mal(f"falta '{llave}'")

# ── Genérico: los MISMOS campos, SIN las limpiezas de INE ────────────────────
caso("[4] extraer_con_procesador NO aplica las limpiezas de INE")
gen = asyncio.run(ia.extraer_con_procesador("proc-xyz", b"x", "image/jpeg", "v1"))
estado_gen = gen.get("domicilio", {}).get("estado", {})
registro_gen = gen.get("fecha_registro", {})
if estado_gen.get("value_normalized") == "SON.":
    ok("el estado conserva el punto: no es una credencial, no hay por qué tocarlo")
else:
    mal(f"quedó: {estado_gen}")
if "numero_emision" not in registro_gen:
    ok("fecha_registro NO se parte")
else:
    mal(f"quedó: {registro_gen}")

caso("[5] extraer_con_procesador usa el procesador y la versión que se le pasan")
if llamadas[-1] == ("proc-xyz", "v1"):
    ok(f"llamó a {llamadas[-1]}")
else:
    mal(f"llamó a {llamadas[-1]}")

caso("[6] La FORMA de la respuesta genérica es la misma que la de INE")
for llave in ("ocr", "confianza_promedio", "confianza_minima", "_metadata"):
    if llave in gen:
        ok(f"'{llave}' presente")
    else:
        mal(f"falta '{llave}'")
if gen["_metadata"].get("engine_version") == "v1":
    ok("_metadata.engine_version refleja la versión pedida")
else:
    mal(f"engine_version quedó: {gen['_metadata'].get('engine_version')}")

# ── Documento que Document AI no reconoce ────────────────────────────────────
caso("[7] Sin entities, el genérico marca quality_alert igual que INE")


async def _sin_entities(procesador_id, contenido, mime_type, version="", opciones=None):
    return {"document": {"text": "", "pages": []}}


ia._procesar = _sin_entities  # type: ignore[assignment]
vacio = asyncio.run(ia.extraer_con_procesador("proc-xyz", b"x", "image/jpeg"))
if (
    vacio["_metadata"]["quality_alert"] is True
    and vacio["confianza_minima"] is None
    and vacio["confianza_promedio"] is None
):
    ok("quality_alert=True y las dos confianzas en None, sin excepción")
else:
    mal(f"quedó: {vacio}")

# ── El promedio, que es el número que ve el usuario ──────────────────────────
caso("[8] confianza_promedio es el PROMEDIO, y confianza_minima el mínimo")

# Se arma a mano en vez de depender del stub: así el caso dice qué números
# entran y cuál tiene que salir, y no hay que leer otro archivo para saberlo.
# Incluye un campo SIN confianza (None) y uno anidado, que son los dos casos
# que rompieron esto antes.
def _c(v):
    return {"value_raw": "x", "value_normalized": "x", "confianza": v,
            "confianza_cruda": None, "metodo_confianza": "extractor_confidence",
            "page_number": 1, "bloque_indice": None, "posicion": None}


muestra = {
    "nombre": _c(100.0),
    "apellido_paterno": _c(99.94),
    "apellido_materno": _c(78.2),
    "sin_dato": _c(None),          # Document AI omitió `confidence`: se ignora
    "domicilio": {"estado": _c(60.26)},   # anidado: SÍ cuenta
}
esperado = round((100.0 + 99.94 + 78.2 + 60.26) / 4, 2)
promedio = ia._confianza_promedio(muestra)
minimo = ia._confianza_minima(muestra)
if promedio == esperado:
    ok(f"promedio = {promedio} (los 4 con dato; el None no cuenta)")
else:
    mal(f"promedio quedó {promedio}, se esperaba {esperado}")
if minimo == 60.26:
    ok("mínimo = 60.26, el peor campo, y sale del anidado")
else:
    mal(f"mínimo quedó {minimo}")
if promedio is not None and minimo is not None and promedio > minimo:
    ok("el promedio es MAYOR que el mínimo: son números distintos de verdad")
else:
    mal("el promedio y el mínimo salieron iguales; el cambio no sirve de nada")
if ia._confianza_promedio({}) is None and ia._confianza_minima({}) is None:
    ok("sin campos, las dos devuelven None en vez de tronar")
else:
    mal("sin campos no devolvieron None")

# Redondeo a 2: tres tercios de 100 dan 33.333... y no se publican 15 decimales.
if ia._confianza_promedio({"a": _c(0.0), "b": _c(0.0), "c": _c(100.0)}) == 33.33:
    ok("redondea a 2 decimales (33.33), la misma precisión que la entrada")
else:
    mal(f"redondeo quedó: {ia._confianza_promedio({'a': _c(0.0), 'b': _c(0.0), 'c': _c(100.0)})}")

# ── Lo que se REPITE: campos múltiples y grupos (2026-10-16) ─────────────────
# Respuestas de Document AI armadas a mano con la forma que se MIDIÓ contra la API real (un acta de 10 páginas): el padre de un
# grupo viene sin texto ni página, sus hijas con su tipo a secas y en orden alfabético, y las instancias en orden del documento.
def hija(tipo: str, texto: str, confianza: float = 0.9, pagina: int = 0) -> dict:
    e = entidad(tipo, texto, confianza)
    if pagina:
        e["pageAnchor"] = {"pageRefs": [{"page": pagina}]}
    return e


def fila(tipo: str, *hijas: dict) -> dict:
    return {"type": tipo, "mentionText": "", "confidence": 1.0, "properties": list(hijas)}


ESTRUCTURA = {
    "denominacion": {"obligatorio": True, "multiple": False},
    "capital": {"obligatorio": True, "multiple": False},
    "socios_nombre": {"obligatorio": False, "multiple": True},
    "fecha": {"obligatorio": False, "multiple": False},
    "domicilio": {"obligatorio": False, "multiple": False, "hijos": {"calle": {"obligatorio": True, "multiple": False}, "ciudad": {"obligatorio": False, "multiple": False}}},
    "accionistas": {
        "obligatorio": True,
        "multiple": True,
        "hijos": {
            "nombre": {"obligatorio": True, "multiple": False},
            "acciones": {"obligatorio": True, "multiple": False},
            "monto": {"obligatorio": False, "multiple": False},
        },
    },
}


def con_respuesta(entidades: list[dict], estructura=None):
    async def _p(procesador_id, contenido, mime_type, version="", opciones=None):
        return {"document": {"text": "", "pages": [], "entities": entidades}}

    async def _e(procesador_id):
        return estructura

    ia._procesar = _p  # type: ignore[assignment]
    ia._estructura_de = _e  # type: ignore[assignment]
    return asyncio.run(ia.extraer_con_procesador("proc", b"x", "application/pdf", "v1"))


caso("[9] Un campo MÚLTIPLE sale siempre como lista, en el orden del documento (antes sobrevivía solo el último)")
r = con_respuesta(
    [entidad("socios_nombre", "JUAN"), entidad("socios_nombre", "MARÍA"), entidad("socios_nombre", "CARLOS"), entidad("denominacion", "ACME"), entidad("capital", "$1")],
    ESTRUCTURA,
)
nombres = [c["value_normalized"] for c in r["socios_nombre"]] if isinstance(r.get("socios_nombre"), list) else r.get("socios_nombre")
if nombres == ["JUAN", "MARÍA", "CARLOS"]:
    ok("tres socios, tres elementos, en orden")
else:
    mal(f"quedó: {nombres}")
r = con_respuesta([entidad("socios_nombre", "JUAN"), entidad("denominacion", "ACME"), entidad("capital", "$1")], ESTRUCTURA)
if isinstance(r["socios_nombre"], list) and len(r["socios_nombre"]) == 1:
    ok("con UNA sola aparición sigue siendo lista de uno: quien lo consume no tiene que adivinar la forma")
else:
    mal(f"quedó: {r['socios_nombre']}")
if isinstance(r["denominacion"], dict) and "value_normalized" in r["denominacion"]:
    ok("un campo único sigue siendo un campo, no una lista")
else:
    mal(f"denominacion quedó: {r['denominacion']}")

caso("[10] Un grupo repetible sale como lista de FILAS, con las columnas en el orden del esquema")
r = con_respuesta(
    [
        fila("accionistas", hija("acciones", "35"), hija("monto", "$466,666.7"), hija("nombre", "JUAN")),
        fila("accionistas", hija("acciones", "15"), hija("monto", "$200,000.00"), hija("nombre", "MARÍA")),
        entidad("denominacion", "ACME"),
        entidad("capital", "$1"),
    ],
    ESTRUCTURA,
)
filas = r.get("accionistas")
if isinstance(filas, list) and len(filas) == 2:
    ok("dos instancias, dos filas")
else:
    mal(f"quedó: {filas}")
if filas and list(filas[0]) == ["nombre", "acciones", "monto"]:
    ok("columnas en el orden del esquema (nombre, acciones, monto), no en el alfabético de Google")
else:
    mal(f"columnas: {list(filas[0]) if filas else None}")
if filas and [f["nombre"]["value_normalized"] for f in filas] == ["JUAN", "MARÍA"] and filas[1]["acciones"]["value_normalized"] == "15":
    ok("cada fila conserva SUS datos juntos (María con sus 15, no con las de otro)")
else:
    mal(f"filas: {filas}")

caso("[11] Un grupo ÚNICO (domicilio) sigue siendo un diccionario — INE no cambia")
r = con_respuesta(
    [fila("domicilio", hija("ciudad", "Monterrey"), hija("calle", "Reforma 1")), entidad("denominacion", "ACME"), entidad("capital", "$1")],
    ESTRUCTURA,
)
dom = r.get("domicilio")
if isinstance(dom, dict) and set(dom) == {"calle", "ciudad"}:
    ok("diccionario de subcampos, no lista")
else:
    mal(f"quedó: {dom}")
if isinstance(dom, dict) and list(dom) == ["ciudad", "calle"]:
    ok("y sus subcampos quedan en el orden en que llegaron (solo las filas de un grupo repetible se reordenan)")
else:
    mal(f"orden: {list(dom) if isinstance(dom, dict) else dom}")

caso("[12] Un campo ÚNICO que llegó dos veces se queda con la de MAYOR confianza (antes, la última)")
r = con_respuesta([entidad("fecha", "18 sep", 0.97), entidad("fecha", "19 sep", 0.55), entidad("denominacion", "A"), entidad("capital", "$1")], ESTRUCTURA)
if r["fecha"]["value_raw"] == "18 sep":
    ok("gana la de 0.97 aunque no sea la última")
else:
    mal(f"quedó: {r['fecha']}")

caso("[13] Los campos OBLIGATORIOS que faltaron se listan en `_metadata.campos_ausentes`")
r = con_respuesta([entidad("denominacion", "ACME"), fila("accionistas", hija("nombre", "JUAN"), hija("acciones", "35"))], ESTRUCTURA)
ausentes = r["_metadata"].get("campos_ausentes")
if ausentes == ["capital"]:
    ok("falta `capital` (obligatorio); `fecha` y `monto` son opcionales y no cuentan")
else:
    mal(f"campos_ausentes: {ausentes}")
r = con_respuesta([entidad("denominacion", "ACME"), entidad("capital", "$1")], ESTRUCTURA)
if r["_metadata"]["campos_ausentes"] == ["accionistas"]:
    ok("un GRUPO obligatorio sin ninguna fila se señala por su nombre")
else:
    mal(f"campos_ausentes: {r['_metadata']['campos_ausentes']}")
r = con_respuesta(
    [
        entidad("denominacion", "ACME"),
        entidad("capital", "$1"),
        fila("accionistas", hija("acciones", "75")),
        fila("accionistas", hija("nombre", "JUAN"), hija("acciones", "35")),
        fila("accionistas", hija("nombre", "MARÍA")),
    ],
    ESTRUCTURA,
)
if r["_metadata"]["campos_ausentes"] == ["accionistas[1].nombre", "accionistas[3].acciones"]:
    ok("una FILA sin un subcampo obligatorio se señala con su posición (la espuria que el modelo saca de otra parte del documento)")
else:
    mal(f"campos_ausentes: {r['_metadata']['campos_ausentes']}")
r = con_respuesta([entidad("denominacion", "ACME"), entidad("capital", "$1"), fila("accionistas", hija("nombre", "J"), hija("acciones", "1"))], ESTRUCTURA)
if r["_metadata"]["campos_ausentes"] == []:
    ok("si no faltó nada, la lista va vacía (no ausente: significa «se revisó y no faltó nada»)")
else:
    mal(f"campos_ausentes: {r['_metadata']['campos_ausentes']}")

caso("[14] Sin poder leer el esquema, se aplana por lo que llegó y NO se inventan ausentes")
r = con_respuesta([entidad("socios_nombre", "JUAN"), entidad("socios_nombre", "MARÍA"), entidad("otro", "x")], None)
if isinstance(r["socios_nombre"], list) and len(r["socios_nombre"]) == 2 and "value_normalized" in r["otro"]:
    ok("lo que se repite es lista y lo que llegó una vez, un campo")
else:
    mal(f"quedó: {r}")
if "campos_ausentes" not in r["_metadata"]:
    ok("`campos_ausentes` no aparece: una lista vacía mentiría diciendo que no faltó nada")
else:
    mal(f"campos_ausentes: {r['_metadata']['campos_ausentes']}")

caso("[15] La confianza promedio cuenta cada campo de cada fila y cada elemento de las listas")
r = con_respuesta(
    [
        entidad("denominacion", "ACME", 1.0),
        entidad("capital", "$1", 1.0),
        entidad("socios_nombre", "A", 0.8),
        entidad("socios_nombre", "B", 0.6),
        fila("accionistas", hija("nombre", "J", 0.7), hija("acciones", "1", 0.9)),
    ],
    ESTRUCTURA,
)
esperado = round((100 + 100 + 80 + 60 + 70 + 90) / 6, 2)
if r["confianza_promedio"] == esperado and r["confianza_minima"] == 60.0:
    ok(f"promedio {esperado} sobre los 6 datos y mínimo 60.0 (el padre del grupo, con su 100, no cuenta)")
else:
    mal(f"promedio {r['confianza_promedio']}, mínimo {r['confianza_minima']}; se esperaba {esperado} y 60.0")

caso("[16] Un grupo sin ninguna hija no se vuelve un «campo» vacío")
r = con_respuesta([entidad("denominacion", "ACME"), entidad("capital", "$1"), {"type": "accionistas", "mentionText": "", "confidence": 1.0}], ESTRUCTURA)
if "accionistas" not in r:
    ok("se omite, y como el grupo es obligatorio queda como ausente")
else:
    mal(f"quedó: {r.get('accionistas')}")
if r["_metadata"]["campos_ausentes"] == ["accionistas"]:
    ok("campos_ausentes: ['accionistas']")
else:
    mal(f"campos_ausentes: {r['_metadata']['campos_ausentes']}")

caso("[17] Si NO se puede leer el esquema del procesador, la extracción sigue (solo pierde la precisión)")
from servicios import procesadores  # noqa: E402


async def _google_caido(procesador_id):
    raise RuntimeError("Document AI respondió 503 al leer el esquema")


ia._estructura_de = _ESTRUCTURA_REAL  # type: ignore[assignment]
original_lectura = procesadores.estructura_del_procesador
procesadores.estructura_del_procesador = _google_caido  # type: ignore[assignment]
try:
    async def _p(procesador_id, contenido, mime_type, version="", opciones=None):
        return {"document": {"text": "", "pages": [], "entities": [entidad("denominacion", "ACME")]}}
    ia._procesar = _p  # type: ignore[assignment]
    r = asyncio.run(ia.extraer_con_procesador("proc", b"x", "application/pdf", "v1"))
    if r["denominacion"]["value_raw"] == "ACME" and "campos_ausentes" not in r["_metadata"]:
        ok("devolvió los campos y sin `campos_ausentes`; no se convirtió en un 502 por un dato accesorio")
    else:
        mal(f"quedó: {r}")
finally:
    procesadores.estructura_del_procesador = original_lectura  # type: ignore[assignment]

caso("[18] NEX-594: qué tan bien se leyó cada página (`_metadata.lectura`)")
from servicios.ocr import BAJA_CONFIANZA, SIN_TEXTO, lectura_por_pagina  # noqa: E402


def _capa(*paginas):
    """`paginas` = [(número, [(texto, confianza 0-100 o None), …]), …]"""
    return {
        "paginas": [{"page_number": n} for n, _ in paginas],
        "bloques": [{"page_number": n, "texto": t, "confianza": c} for n, lineas in paginas for t, c in lineas],
    }


limpia = [("PASAPORTE MEXICANO", 97.0), ("NOMBRE ANA LOPEZ RUIZ", 96.5)]
le = lectura_por_pagina(_capa((1, limpia)))
if le == {"paginas": 1, "poco_legibles": []}:
    ok("una página bien leída (97 %) no se marca")
else:
    mal(f"limpia: {le}")
le = lectura_por_pagina(_capa((1, limpia), (2, [("TEXTO BORROSO DE LA PAGINA DOS", 67.0), ("MAS TEXTO BORROSO", 70.0)]), (3, [("2", 99.0)])))
marcadas = {p["pagina"]: p for p in le["poco_legibles"]}
if (
    le["paginas"] == 3
    and set(marcadas) == {2, 3}
    and marcadas[2]["motivo"] == BAJA_CONFIANZA
    and marcadas[2]["confianza_promedio"] == 68.5
    and marcadas[3]["motivo"] == SIN_TEXTO
    and marcadas[3]["caracteres"] == 1
):
    ok("la página 2 (68.5 % de confianza) por baja confianza y la 3 (un carácter) por casi no tener texto; la 1 no")
else:
    mal(f"tres páginas: {le}")
le = lectura_por_pagina(_capa((1, [("UN RENGLON SUFICIENTE SIN CONFIANZA", None)]), (2, [])))
marcadas = {p["pagina"]: p["motivo"] for p in le["poco_legibles"]}
if marcadas == {2: SIN_TEXTO}:
    ok("sin confianzas una página con texto no se marca; una página sin renglones es «sin texto»")
else:
    mal(f"sin confianzas: {le}")
le = lectura_por_pagina(_capa((1, [("EXACTAMENTE OCHENTA", 80.0), ("OTRA LINEA AL OCHENTA", 80.0)])))
if le["poco_legibles"] == []:
    ok("80 % justo no se marca (el corte es «debajo de 80»)")
else:
    mal(f"80 justo: {le}")


async def _con_paginas(procesador_id, contenido, mime_type, version="", opciones=None):
    texto = "ACME SOCIEDAD ANONIMA DE CAPITAL VARIABLE"
    return {
        "document": {
            "text": texto,
            "pages": [
                {"pageNumber": 1, "lines": [{"layout": {"textAnchor": {"textSegments": [{"startIndex": 0, "endIndex": len(texto)}]}, "confidence": 0.6,
                                                        "boundingPoly": {"normalizedVertices": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 0.1}, {"x": 0, "y": 0.1}]}}}]},
            ],
            "entities": [entidad("denominacion", "ACME")],
        }
    }


ia._procesar = _con_paginas  # type: ignore[assignment]
ia._estructura_de = _sin_estructura  # type: ignore[assignment]
r = asyncio.run(ia.extraer_con_procesador("proc", b"x", "application/pdf", "v1"))
lectura = r["_metadata"].get("lectura")
if lectura and lectura["paginas"] == 1 and [p["motivo"] for p in lectura["poco_legibles"]] == [BAJA_CONFIANZA]:
    ok("la extracción publica `_metadata.lectura` con la página leída al 60 %")
else:
    mal(f"_metadata: {r['_metadata']}")

caso("[19] Lo que Google entendió sin decir de dónde lo leyó (DERIVE) sale como cualquier otro campo; lo que no está en el documento pide revisión")
RENGLONES = ["ACME SOCIEDAD ANONIMA", "Capital: CUARENTA acciones"]


def _layout(ini: int, fin: int, y: float) -> dict:
    return {"textAnchor": {"textSegments": [{"startIndex": ini, "endIndex": fin}]}, "confidence": 0.98, "boundingPoly": {"normalizedVertices": [{"x": 0.1, "y": y}, {"x": 0.5, "y": y}, {"x": 0.5, "y": y + 0.02}, {"x": 0.1, "y": y + 0.02}]}}


async def _deducido(procesador_id, contenido, mime_type, version="", opciones=None):
    texto = "\n".join(RENGLONES) + "\n"
    corte = len(RENGLONES[0]) + 1
    entidades = [
        entidad("denominacion", "ACME SOCIEDAD ANONIMA,", 0.99),
        entidad("capital", "40", 0.98),
        entidad("fecha", "1 de enero de 2020", 1.0),
        entidad("tipo", "Sociedad mercantil", 0.9),
        entidad("sin_confianza", "algo que no está escrito", 0.9),
    ]
    del entidades[-1]["confidence"]
    pagina = {"pageNumber": 1, "layout": {"textAnchor": {"textSegments": [{"endIndex": len(texto)}]}}, "lines": [{"layout": _layout(0, corte, 0.1)}, {"layout": _layout(corte, len(texto), 0.2)}]}
    return {"document": {"text": texto, "pages": [pagina], "entities": [{**e, "pageAnchor": {"pageRefs": [{}]}} for e in entidades]}}


async def _con_lista(procesador_id):
    return {n: {"obligatorio": False, "multiple": False, **({"lista": True} if n == "tipo" else {})} for n in ("denominacion", "capital", "fecha", "tipo", "sin_confianza")}


anotado: list[str] = []
libreta = logging.Handler()
libreta.emit = lambda registro: anotado.append(registro.getMessage())  # type: ignore[method-assign]
ia.logger.addHandler(libreta)
ia.logger.setLevel(logging.INFO)
ia._procesar = _deducido  # type: ignore[assignment]
ia._estructura_de = _con_lista  # type: ignore[assignment]
crudos: list[dict] = []
r = asyncio.run(ia.extraer_con_procesador("proc", b"x", "application/pdf", "v1", documentos_crudos=crudos))
ia.logger.removeHandler(libreta)
d = r["denominacion"]
if (d["value_raw"], d["confianza"], d["metodo_confianza"], d["page_number"], d["bloque_indice"]) == ("ACME SOCIEDAD ANONIMA", 99.0, "extractor_confidence", 1, 0) and d["posicion"]:
    ok("el que está: sin la coma que arrastraba, con su confianza, su página, su renglón y su recuadro")
else:
    mal(f"denominacion: {d}")
if (r["capital"]["value_raw"], r["capital"]["bloque_indice"], r["capital"]["confianza"]) == ("40", 1, 98.0):
    ok("«40» donde dice CUARENTA, en su renglón")
else:
    mal(f"capital: {r['capital']}")
f = r["fecha"]
if (f["value_raw"], f["confianza"], f["confianza_cruda"], f["metodo_confianza"], f["bloque_indice"], f["posicion"]) == ("1 de enero de 2020", 40.0, 1.0, "composite", None, None):
    ok("el que no está: 40 de confianza —menos que el umbral más bajo que se puede poner—, y la de Google queda en la cruda")
else:
    mal(f"fecha: {f}")
if (r["sin_confianza"]["confianza"], r["sin_confianza"]["confianza_cruda"]) == (40.0, None):
    ok("sin confianza de Google también queda en 40")
else:
    mal(f"sin_confianza: {r['sin_confianza']}")
if (r["tipo"]["confianza"], r["tipo"]["metodo_confianza"]) == (90.0, "extractor_confidence"):
    ok("el que sale de una lista cerrada no baja por no estar impreso")
else:
    mal(f"tipo: {r['tipo']}")
if "enDuda" not in json.dumps(crudos) and crudos[0]["entities"][0]["textAnchor"]["textSegments"]:
    ok("el documento que se guarda como base de una etiqueta ya trae los lugares, y no nuestra marca")
else:
    mal(f"crudo: {crudos[0]['entities'][:3]}")
if anotado and not any(v in " ".join(anotado) for v in ("ACME", "enero", "escrito")):
    ok("al log van las cuentas, ningún valor del documento")
else:
    mal(f"log: {anotado}")

print()
print("=== FALLÓ ===" if fallas else "=== EXTRACCIÓN GENÉRICA VERIFICADA ===")
raise SystemExit(1 if fallas else 0)

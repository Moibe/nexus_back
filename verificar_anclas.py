"""Verificación de `servicios.anclas`: devolverle su lugar en el documento a lo que Document AI entrega sin decir de dónde lo leyó.
Sin red ni base: hojas armadas a mano, con el lugar de cada palabra, y las entidades como llegan con `method: DERIVE`.

Correr con:  python verificar_anclas.py
Mismo espíritu que los otros verificar_*.py: casos concretos, salida legible, exit code 1 si algo no cuadra.

Los casos salen de documentos de verdad: las actas constitutivas y los formularios de seguros con que se midió `DERIVE` (2026-12-29).
"""

import copy
import textwrap
import time

from servicios.anclas import EN_DUDA, anclar, en_letra, limpiar_valor, menciones, pagina_de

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


# ── Un documento de mentiras ──────────────────────────────────────────────────

ANCHO, ALTO = 0.01, 0.012  # lo que ocupa una letra en la hoja


def documento(*hojas: list, entidades: list[dict]) -> dict:
    """Cada hoja es una lista de renglones, en el orden en que los trae el texto: `"texto"` (en x = 0.1, uno debajo del otro) o `(x, y, "texto")`
    cuando importa dónde está (una tabla que el lector del texto leyó por columnas)."""
    texto, paginas = "", []
    for hoja in hojas:
        inicio, palabras = len(texto), []
        for n, renglon in enumerate(hoja):
            x, y, linea = renglon if isinstance(renglon, tuple) else (0.1, 0.05 + 0.02 * n, renglon)
            for palabra in linea.split(" "):
                ini = len(texto)
                texto += f"{palabra} "
                esquinas = [{"x": x, "y": y}, {"x": x + ANCHO * len(palabra), "y": y}, {"x": x + ANCHO * len(palabra), "y": y + ALTO}, {"x": x, "y": y + ALTO}]
                layout = {"textAnchor": {"textSegments": [{"startIndex": str(ini), "endIndex": str(len(texto))}]}, "boundingPoly": {"normalizedVertices": esquinas}}
                palabras.append({"layout": layout})
                x += ANCHO * (len(palabra) + 1)
            texto = texto[:-1] + "\n"
        paginas.append({"layout": {"textAnchor": {"textSegments": [{"startIndex": str(inicio), "endIndex": str(len(texto))}]}}, "tokens": palabras})
    return {"text": texto, "pages": paginas, "entities": entidades}


def dato(tipo: str, valor: str, hoja: int = 1, **mas) -> dict:
    """Como llega un campo con `DERIVE`: el valor, la confianza y la página (Google la omite cuando es la primera), sin `textAnchor`."""
    return {"type": tipo, "mentionText": valor, "confidence": 0.99, "pageAnchor": {"pageRefs": [{"page": str(hoja - 1)} if hoja > 1 else {}]}, **mas}


def casilla(tipo: str, marcada: bool, x: float, y: float, hoja: int = 1) -> dict:
    """Una casilla, con el cuadrito que el modelo estima en ese punto de la hoja."""
    d = dato(tipo, "☑" if marcada else "☐", hoja, normalizedValue={"booleanValue": marcada})
    d["pageAnchor"]["pageRefs"][0]["boundingPoly"] = {"normalizedVertices": [{"x": x - 0.01, "y": y - 0.01}, {"x": x + 0.01, "y": y + 0.01}]}
    return d


def fila(tipo: str, *hijas: dict) -> dict:
    return {"type": tipo, "mentionText": "", "confidence": 1.0, "properties": list(hijas)}


def tramos(e: dict) -> list[tuple[int, int]]:
    return [(int(s["startIndex"]), int(s["endIndex"])) for s in (e.get("textAnchor") or {}).get("textSegments") or []]


def impreso(doc: dict, e: dict) -> list[str]:
    """Lo que dice el documento en cada pedazo del lugar que se le puso. (El de una casilla llega con el espacio que sigue, como toda palabra.)"""
    return [doc["text"][ini:fin].strip() for ini, fin in tramos(e)]


def esquinas(e: dict) -> tuple | None:
    """`(izquierda, arriba, derecha, abajo)` de su recuadro, a milésimas."""
    v = (((e.get("pageAnchor") or {}).get("pageRefs") or [{}])[0].get("boundingPoly") or {}).get("normalizedVertices")
    return tuple(round(f(p[eje] for p in v), 3) for f, eje in ((min, "x"), (min, "y"), (max, "x"), (max, "y"))) if v else None


def suelto(hojas: list[list], *datos: dict, de_lista: tuple = ()) -> tuple[dict, dict]:
    doc = documento(*hojas, entidades=list(datos))
    return doc, anclar(doc, de_lista)


# ─────────────────────────────────────────────────────────────────────────────
caso("[1] Un valor que está tal cual: se le pone su tramo del texto y el recuadro de sus palabras")
doc, cuenta = suelto([["ACTA CONSTITUTIVA", "Denominación: Constructora Río Claro", "Notaría 14"]], dato("denominacion_social", "CONSTRUCTORA RIO CLARO,"))
e = doc["entities"][0]
es("el tramo dice lo impreso, aunque cambien mayúsculas y acentos", impreso(doc, e), ["Constructora Río Claro"])
es("el valor es el del modelo, sin la coma que arrastraba", e["mentionText"], "CONSTRUCTORA RIO CLARO")
es("el recuadro envuelve las tres palabras, y nada más", esquinas(e), (0.24, 0.07, 0.46, 0.082))
es("`content` trae el texto, como lo manda Google", e["textAnchor"]["content"], "Constructora Río Claro")
es("la página sigue siendo la primera", pagina_de(e), 0)
es("cuenta uno ubicado y nada en duda", (cuenta, EN_DUDA in e), ({"ubicadas": 1, "parecidas": 0, "sin_ubicar": 0, "de_filas": 0}, False))

caso("[2] Partido en dos renglones, con algo de la otra columna en medio: lo que Google descartaba con EXTRACT")
doc, _ = suelto(
    [["Régimen: General de Ley Personas", "C.V.", "Morales", "Domicilio: Av. Universidad", "número 1234"]],
    dato("regimen", "General de Ley Personas Morales"),
    dato("domicilio", "Av. Universidad número 1234"),
)
es("los dos pedazos del régimen, sin lo que quedó en medio", impreso(doc, doc["entities"][0]), ["General de Ley Personas", "Morales"])
es("el que solo cambia de renglón es un pedazo", impreso(doc, doc["entities"][1]), ["Av. Universidad\nnúmero 1234"])
es("el recuadro abarca los dos renglones", esquinas(doc["entities"][0]), (0.1, 0.05, 0.42, 0.102))
es("ninguno queda en duda", [EN_DUDA in x for x in doc["entities"]], [False, False])

caso("[3] Una palabra cortada con guion al final del renglón, y una fecha cortada igual")
doc, _ = suelto([["Objeto: la consti-", "tución de garantías", "Vigencia 2002-12-", "04"]], dato("objeto", "la constitución de garantías"), dato("vigencia", "2002-12- 04"))
es("«consti-⏎tución» es «constitución», y así se entrega", (impreso(doc, doc["entities"][0]), doc["entities"][0]["mentionText"]), (["la consti-\ntución de garantías"], "la constitución de garantías"))
es("«2002-12-⏎04»", impreso(doc, doc["entities"][1]), ["2002-12-\n04"])

caso("[4] Un valor que empieza en una hoja y termina en la siguiente, con el pie en medio")
doc, _ = suelto(
    [["Representante: María Guadalupe", "Página 1 de 2"], ["Contrato de fianza", "Hernández Soto, mayor de edad"]],
    dato("representante", "María Guadalupe Hernández Soto"),
)
e = doc["entities"][0]
es("sus dos pedazos, uno en cada hoja", impreso(doc, e), ["María Guadalupe", "Hernández Soto"])
es("el recuadro, en la hoja donde empieza", (pagina_de(e), esquinas(e)), (0, (0.25, 0.05, 0.4, 0.062)))

caso("[5] La página que dijo Google no era: se busca en todo el documento, y se queda con la hoja donde está")
doc, _ = suelto([["Portada"], ["Folio mercantil N-2024071234"]], dato("folio", "N-2024071234", hoja=1))
es("lo encuentra en la 2 y ahí le pone su recuadro", (pagina_de(doc["entities"][0]), impreso(doc, doc["entities"][0])), (1, ["N-2024071234"]))

caso("[6] Números y fechas que el documento escribe de otra manera")
OTRA_MANERA = [
    ("se suscriben CUARENTA acciones", "numero_total_acciones", "40", "CUARENTA", "40"),
    ("se suscriben doscientas acciones", "acciones", "200", "doscientas", "200"),
    ("treinta y cinco acciones", "acciones", "35", "treinta y cinco", "35"),
    ("un capital de $1,235.50 M.N.", "capital", "1235.5", "$1,235.50", "$1,235.50"),
    ("un capital de $50,000.00 M.N.", "capital", "50000", "$50,000.00", "$50,000.00"),
    ("la escritura 0181 de la notaría", "escritura", "181", "0181", "0181"),
    ("a los dieciocho días del mes de septiembre de dos mil veinticuatro", "fecha", "18 de septiembre de 2024", "dieciocho días del mes de septiembre de dos mil veinticuatro", "18 de septiembre de 2024"),
    ("el primero de enero de 2025", "fecha", "1 de enero de 2025", "primero de enero de 2025", "1 de enero de 2025"),
    ("Emitida el 18/09/2024", "fecha", "18 de septiembre de 2024", "18/09/2024", "18/09/2024"),
    ("Emitida el 2024-09-18", "fecha", "18/09/2024", "2024-09-18", "2024-09-18"),
]
for linea, campo, valor, donde, queda in OTRA_MANERA:
    doc, cuenta = suelto([[linea]], dato(campo, valor))
    e = doc["entities"][0]
    es(f"{valor!r} en «{linea}»", (impreso(doc, e), e["mentionText"], EN_DUDA in e, cuenta["ubicadas"]), ([donde], queda, False, 1))
doc, _ = suelto([["Emitida a los dos días de mayo de 2020"]], dato("fecha", "2 de mayo", normalizedValue={"dateValue": {"day": 2, "month": 5, "year": 2020}}))
es("la fecha se toma de lo que interpretó Google, aunque el texto venga incompleto", impreso(doc, doc["entities"][0]), ["dos días de mayo de 2020"])
doc, _ = suelto([["Vence a las 12:00 horas del dos de mayo de 2020"]], dato("fecha", "02/05/2020 12:00", normalizedValue={"datetimeValue": {"day": 2, "month": 5, "year": 2020, "hours": 12}}))
es("también si la entregó con hora", impreso(doc, doc["entities"][0]), ["dos de mayo de 2020"])
es("con letra: 75, 1,000, 2,024 y 1,200,000", [en_letra(n) for n in (75, 1000, 2024, 1_200_000)], ["setenta y cinco", "mil", "dos mil veinticuatro", "un millon doscientos mil"])

caso("[7] Un número no está dentro de otro: se queda en duda en vez de señalar lo que no es")
for linea, valor in (("Total 1,235", "235"), ("Total 35.50", "35"), ("Total 1,235.50", "1235"), ("Serie A35B", "35"), ("cuarenta y cinco acciones", "40"), ("ciento cuarenta acciones", "40"), ("treinta y una acciones", "30")):
    doc, _ = suelto([[linea]], dato("total", valor))
    e = doc["entities"][0]
    es(f"{valor!r} no está en «{linea}»", (tramos(e), e["mentionText"], e.get(EN_DUDA)), ([], valor, True))

caso("[8] Un nombre con sus palabras en otro orden, y dos personas que no se mezclan")
doc, _ = suelto([["Nombre", "PÉREZ", "GÓMEZ", "JUAN", "Domicilio"]], dato("nombre", "Juan Pérez Gómez"))
es("la credencial lo trae al revés", (impreso(doc, doc["entities"][0]), EN_DUDA in doc["entities"][0]), (["PÉREZ", "GÓMEZ", "JUAN"], False))
doc, _ = suelto([["Apellido paterno PÉREZ Apellido materno GÓMEZ Nombre(s) JUAN"]], dato("nombre", "Juan Pérez Gómez"))
es("con los rótulos en medio", impreso(doc, doc["entities"][0]), ["PÉREZ", "GÓMEZ", "JUAN"])
doc, _ = suelto([["Asegurados: Juan López, María Pérez"]], dato("nombre", "Juan Pérez"))
es("«Juan López, María Pérez» no dice «Juan Pérez»: en duda y sin lugar", (tramos(doc["entities"][0]), doc["entities"][0].get(EN_DUDA)), ([], True))

caso("[9] Parecido: se entrega como está impreso, y si cambia una letra o una cifra queda en duda")
doc, cuenta = suelto([["CURP PEGJ800101HDFRMN09", "Constructora Río Claro, S.A de C.V"]], dato("curp", "PEGJ800101HDFRMNO9"), dato("razon_social", "Constructora Río Claro, S.A. de C.V."))
curp, razon = doc["entities"]
es("la CURP leída con una letra distinta: lo impreso, en duda", (curp["mentionText"], curp.get(EN_DUDA)), ("PEGJ800101HDFRMN09", True))
es("si solo cambian los puntos: lo impreso, sin duda", (razon["mentionText"], EN_DUDA in razon), ("Constructora Río Claro, S.A de C.V", False))
es("los dos cuentan como parecidos", cuenta["parecidas"], 2)
doc, _ = suelto([["CURP PEGJ800101HDFRMN0912"]], dato("curp", "PEGJ800101HDFRMNO9"))
es("se completa hasta donde termina lo impreso, no queda un pedazo", (doc["entities"][0]["mentionText"], doc["entities"][0].get(EN_DUDA)), ("PEGJ800101HDFRMN0912", True))
largo = "La Aseguradora pagará la suma asegurada a los Beneficiarios designados cuando ocurra el fallecimiento del Asegurado durante la vigencia de la póliza, conforme a las condiciones generales."
renglones = textwrap.wrap(largo, 60)
otra = largo.replace("ocurra", "ocurriera")
doc, _ = suelto([renglones], dato("clausula", otra))
es("un texto largo se reconoce por su principio y su final", (doc["entities"][0]["mentionText"], doc["entities"][0].get(EN_DUDA)), (largo, True))
pie = "Página 3 de 8 Condiciones generales"
doc, _ = suelto([[renglones[0], pie, *renglones[1:]]], dato("clausula", otra))
es("aunque a la mitad traiga el pie de una página", doc["entities"][0]["mentionText"], " ".join([renglones[0], pie, *renglones[1:]]))

caso("[10] Lo que no está en el documento se entrega igual, en duda, sin tramo y sin el cuadrito que inventó el modelo")
inventado = dato("beneficiario", "Pedro Ramírez Luna")
inventado["pageAnchor"]["pageRefs"][0]["boundingPoly"] = {"normalizedVertices": [{"x": 0.4, "y": 0.4}, {"x": 0.42, "y": 0.42}]}
doc, cuenta = suelto([["Asegurada: Ana Soto Díaz"]], inventado)
e = doc["entities"][0]
es("el valor se queda, en duda", (e["mentionText"], e.get(EN_DUDA), cuenta["sin_ubicar"]), ("Pedro Ramírez Luna", True, 1))
es("sin tramo ni recuadro, con su página", (tramos(e), esquinas(e), pagina_de(e)), ([], None, 0))
doc, _ = suelto([["Total 36"]], dato("acciones", "35"))
es("un valor corto no se busca por parecido: «36» no es «35»", (doc["entities"][0]["mentionText"], tramos(doc["entities"][0]), doc["entities"][0].get(EN_DUDA)), ("35", [], True))

caso("[11] El mismo valor en varios lugares: le toca el que habla de su campo, y dos campos no se llevan el mismo")
doc, _ = suelto(
    [["Asegurado", "Nombre: ANA SOTO DÍAZ", "Fecha de nacimiento: 01/02/1980", "Contratante", "Nombre: ANA SOTO DÍAZ", "Vigencia desde: 01/02/1980"]],
    dato("nombre_contratante", "ANA SOTO DÍAZ"),
    dato("nombre_asegurado", "ANA SOTO DÍAZ"),
    dato("vigencia_desde", "01/02/1980"),
    dato("fecha_nacimiento", "01/02/1980"),
)
renglon_de = lambda e: round((esquinas(e)[1] - 0.05) / 0.02)  # noqa: E731
es("cada quien en su renglón", [renglon_de(e) for e in doc["entities"]], [4, 1, 5, 2])
doc, _ = suelto([["Domicilio en Querétaro, Querétaro, código 76000"]], dato("ciudad_domicilio", "Querétaro"), dato("estado_domicilio", "Querétaro"))
es("«Querétaro, Querétaro»: la ciudad y luego el estado", [tramos(e)[0][0] for e in doc["entities"]], [13, 24])
doc, _ = suelto([["Folio 77 de la notaría", "Hoja 77"]], dato("folio", "77"), dato("hoja", "77"), dato("otro", "77"))
es("si hay más campos que lugares, el que sobra repite uno", ([renglon_de(e) for e in doc["entities"]][:2], bool(tramos(doc["entities"][2]))), ([0, 1], True))

caso("[12] Los datos de una tabla: cada quien el de su renglón, aunque el texto la traiga por columnas")
PERSONAS = [("Juan Pérez", "35", "Monterrey"), ("María González", "15", "Monterrey"), ("Carlos Ramírez", "25", "Monterrey"), ("Teresa Luna", "25", "Saltillo")]
columnas = [(0.1 + 0.3 * c, 0.1 + 0.02 * r, PERSONAS[r][c]) for c in range(3) for r in range(len(PERSONAS))]
filas = [fila("socio", dato("acciones", a), dato("ciudad", c), dato("nombre", n)) for n, a, c in PERSONAS]
doc, cuenta = suelto([columnas], *filas)
es("la altura de los tres datos de cada socio es la de su renglón", [[esquinas(h)[1] for h in f["properties"]] for f in doc["entities"]], [[round(0.1 + 0.02 * r, 3)] * 3 for r in range(4)])
es("los cuenta como datos de fila", cuenta["de_filas"], 12)
renglones = ["ACCIONISTAS"] + [f"{n}, {a} acciones, vecino de {c}" for n, a, c in PERSONAS]
doc, _ = suelto([renglones], *copy.deepcopy([fila("socio", dato("acciones", a), dato("ciudad", c), dato("nombre", n)) for n, a, c in PERSONAS]))
es("y en un párrafo, cada uno en el suyo", [{renglon_de(h) for h in f["properties"]} for f in doc["entities"]], [{1}, {2}, {3}, {4}])
partidas = [("1", "Servicio", "$100.00", "$0.00"), ("1", "Servicio", "$100.00", "$0.00"), ("2", "Licencia", "$100.00", "$0.00")]
tabla = [(0.1 + 0.2 * c, 0.1 + 0.02 * r, partidas[r][c]) for r in range(3) for c in range(4)]
doc, _ = suelto([tabla], *[fila("partida", *[dato(n, v) for n, v in zip(("cantidad", "concepto", "importe", "descuento"), p)]) for p in partidas])
es("dos partidas idénticas no se llevan la misma", [{esquinas(h)[1] for h in f["properties"]} for f in doc["entities"]], [{0.1}, {0.12}, {0.14}])

doc, _ = suelto([tabla], *[fila("partida", *[dato(n, v) for n, v in zip(("cantidad", "concepto", "importe", "descuento"), p) if not (k == 1 and n == "importe")]) for k, p in enumerate(partidas)])
es("si a un renglón le falta un dato, los de abajo no se recorren", [{esquinas(h)[1] for h in f["properties"]} for f in doc["entities"]], [{0.1}, {0.12}, {0.14}])

caso("[13] Una fila con datos en dos hojas son dos pedazos, cada uno en su hoja")
doc, _ = suelto(
    [["Socios", "Carlos Ramírez, 25 acciones"], ["nacido en Monterrey", "Juan Pérez, de Monterrey, 25 acciones"]],
    fila("socio", dato("acciones", "25"), dato("ciudad", "Monterrey", hoja=2), dato("nombre", "Carlos Ramírez")),
    fila("socio", dato("acciones", "25", hoja=2), dato("ciudad", "Monterrey", hoja=2), dato("nombre", "Juan Pérez", hoja=2)),
)
es("Carlos: 25 en la primera y Monterrey en el primer renglón de la segunda", [(pagina_de(h), renglon_de(h)) for h in doc["entities"][0]["properties"]], [(0, 1), (1, 0), (0, 1)])
es("Juan: todo en su renglón de la segunda", [(pagina_de(h), renglon_de(h)) for h in doc["entities"][1]["properties"]], [(1, 1)] * 3)

doc, _ = suelto(
    [["Socios", "Carlos Ramírez, 25 acciones"], ["Notaría 5 de Monterrey", "casado, vecino de Monterrey", "Juan Pérez, casado, vecino de Monterrey"]],
    fila("socio", dato("acciones", "25"), dato("ciudad", "Monterrey", hoja=2), dato("estado_civil", "casado", hoja=2), dato("nombre", "Carlos Ramírez")),
    fila("socio", dato("ciudad", "Monterrey", hoja=2), dato("estado_civil", "casado", hoja=2), dato("nombre", "Juan Pérez", hoja=2)),
)
es("lo de Carlos en la segunda está junto, no en el encabezado", [(pagina_de(h), renglon_de(h)) for h in doc["entities"][0]["properties"]], [(0, 1), (1, 1), (1, 1), (0, 1)])

caso("[14] Las casillas: la marca más cercana de su mismo estado, y ninguna dos veces")
marcas = [(0.1, 0.1, "Diabetes ☑ Sí ☐ No"), (0.1, 0.14, "Asma ☐ Sí ☑ No")]
doc, cuenta = suelto([marcas], casilla("diabetes", True, 0.222, 0.108), casilla("asma", False, 0.158, 0.147), casilla("fumador", True, 0.7, 0.9))
diabetes, asma, fumador = doc["entities"]
es("la de Diabetes es su «☑», aunque el «☐» del No quede más cerca, y la de Asma su «☐»", (impreso(doc, diabetes), esquinas(diabetes)[:2], impreso(doc, asma), esquinas(asma)[:2]), (["☑"], (0.19, 0.1), ["☐"], (0.15, 0.14)))
es("sin ninguna marca cerca: sin tramo ni recuadro, pero no en duda", (tramos(fumador), esquinas(fumador), EN_DUDA in fumador), ([], None, False))
es("cuentan como ubicadas las dos", cuenta["ubicadas"], 2)
doc, _ = suelto([[(0.1, 0.1, "☑ Sí")]], casilla("a", True, 0.106, 0.106), casilla("b", True, 0.12, 0.106))
es("una sola marca para dos casillas: la más cercana se la queda", [bool(tramos(e)) for e in doc["entities"]], [True, False])
doc, _ = suelto([[(0.1, 0.1, "Acepta ☑")]], fila("firmas", casilla("acepta", True, 0.176, 0.106), dato("nombre", "Acepta")))
es("también dentro de una fila", impreso(doc, doc["entities"][0]["properties"][0]), ["☑"])

caso("[15] Un valor escogido de una lista cerrada puede no estar impreso: no queda en duda")
hoja = ["TELMEX", "Recibo del servicio telefónico", "Persona Moral"]
doc, cuenta = suelto([hoja], dato("tipo_comprobante", "Telefonía"), dato("tipo_persona", "Persona Moral"), fila("dom", dato("tipo", "Oficina"), dato("empresa", "TELMEX")), de_lista=("tipo_comprobante", "tipo_persona", "dom.tipo"))
comprobante, persona, dom = doc["entities"]
es("«Telefonía» se entrega sin lugar y sin duda", (comprobante["mentionText"], tramos(comprobante), EN_DUDA in comprobante), ("Telefonía", [], False))
es("«Persona Moral» sí está, y se le pone su lugar", impreso(doc, persona), ["Persona Moral"])
es("dentro de una fila es igual", (EN_DUDA in dom["properties"][0], impreso(doc, dom["properties"][1])), (False, ["TELMEX"]))
es("y no cuenta como que no aparece", cuenta["sin_ubicar"], 0)
doc, _ = suelto([hoja], dato("tipo_comprobante", "Telefonía"))
es("en un campo que no es de lista sí quedaría en duda", doc["entities"][0].get(EN_DUDA), True)

caso("[16] El modelo devolvió el rótulo del campo en vez de lo que dice")
doc, _ = suelto([["Cláusula 8 Exclusiones", "La Aseguradora no pagará…", "Firma del", "beneficiario"]], dato("clausula_8_exclusiones", "Cláusula 8 Exclusiones"), dato("firma_del_beneficiario", "Firma del beneficiario"), dato("clausula", "Cláusula 8 Exclusiones"))
es("queda en duda, aunque esté impreso", [e.get(EN_DUDA, False) for e in doc["entities"]], [True, True, False])
es("y conserva su lugar", impreso(doc, doc["entities"][0]), ["Cláusula 8 Exclusiones"])

caso("[17] A lo que Google ya le puso su lugar (EXTRACT) no se le cambia nada")
puesto = dato("nombre", "Ana Soto,", textAnchor={"textSegments": [{"startIndex": "5", "endIndex": "14"}], "content": "Ana Soto,"})
puesta = fila("socio", copy.deepcopy(puesto))
marcada = casilla("acepta", True, 0.5, 0.5)
marcada["textAnchor"] = {"textSegments": [{"startIndex": "15", "endIndex": "16"}]}
vacio = {"type": "rfc", "mentionText": "", "confidence": 0.2}
antes = [copy.deepcopy(x) for x in (puesto, puesta, marcada, vacio)]
doc, cuenta = suelto([["Soy, Ana Soto, ☑"]], puesto, puesta, marcada, vacio)
es("idénticos", doc["entities"], antes)
es("nada que contar, y ninguna fila llegó sin lugar", cuenta, {"ubicadas": 0, "parecidas": 0, "sin_ubicar": 0, "de_filas": 0})

caso("[18] Sin texto, sin páginas o sin datos: no truena y no pone nada en duda")
doc = {"text": "", "pages": [], "entities": [dato("nombre", "Ana Soto")]}
es("sin texto no hay contra qué comparar", (anclar(doc)["sin_ubicar"], EN_DUDA in doc["entities"][0]), (0, False))
doc = {"text": "Ana Soto\n", "entities": [dato("nombre", "Ana Soto")]}
es("sin páginas, el tramo sí se encuentra", (anclar(doc)["ubicadas"], impreso(doc, doc["entities"][0])), (1, ["Ana Soto"]))
es("un documento vacío", anclar({}), {"ubicadas": 0, "parecidas": 0, "sin_ubicar": 0, "de_filas": 0})
sin_palabras = documento(["Ana Soto"], entidades=[dato("nombre", "Ana Soto")])
sin_palabras["pages"][0]["lines"] = sin_palabras["pages"][0].pop("tokens")
anclar(sin_palabras)
es("si la hoja no trae palabras, el recuadro sale de sus líneas", esquinas(sin_palabras["entities"][0]), (0.1, 0.05, 0.18, 0.062))

caso("[19] La puntuación que arrastra el valor")
LIMPIOS = {
    "1234,": "1234",
    "Nuevo León.": "Nuevo León",
    "casada;": "casada",
    "Constructora Río Claro, S.A. de C.V.": "Constructora Río Claro, S.A. de C.V.",
    "Monterrey, N.L.": "Monterrey, N.L.",
    "Av.": "Av.",
    "Juan P.": "Juan P.",
    "Y así sucesivamente...": "Y así sucesivamente...",
    "La Aseguradora no pagará la suma cuando el fallecimiento ocurra en la guerra.": "La Aseguradora no pagará la suma cuando el fallecimiento ocurra en la guerra.",
    " Calle  Cinco \n": "Calle  Cinco",
    ",": ",",
}
for sucio, limpio in LIMPIOS.items():
    es(f"{sucio[:40]!r}", limpiar_valor(sucio), limpio)

caso("[20] Todas las veces que se menciona un nombre en el documento")
doc = documento(["Compareció Ma. del Carmen López", "y la señora MA DEL CARMEN LOPEZ"], ["Mariana del Carmen López"], entidades=[])
es("sin fijarse en puntos, mayúsculas ni acentos, y completo", [doc["text"][a:b] for a, b in menciones(doc, ["madelcarmenlopez"])], ["Ma. del Carmen López", "MA DEL CARMEN LOPEZ"])

caso("[21] Una hoja muy cargada no se queda pensando")
empieza = time.perf_counter()
doc, _ = suelto([["de la que de los la de"] * 450], *[dato(f"campo_{k}", f"{'de ' * 6}{'la ' * 6}{k}") for k in range(30)], *[dato(f"otro_{k}", f"de la que {k} los de la sol que") for k in range(30)])
clausula = " ".join(f"palabra{k * k}" for k in range(300))
doc, _ = suelto([[clausula[k : k + 90] for k in range(0, len(clausula), 90)]], dato("clausula", clausula.replace("palabra22500", "palabra2250O")))
muchas = [(0.1 + 0.2 * c, 0.01 * r, v) for r in range(80) for c, v in enumerate(("1", "Servicio", "$100.00", "$0.00"))]
doc, _ = suelto([muchas], *[fila("partida", *[dato(n, v) for n, v in zip(("cantidad", "concepto", "importe", "descuento"), ("1", "Servicio", "$100.00", "$0.00"))]) for _ in range(80)])
tardo = time.perf_counter() - empieza
if tardo < 8:  # normal: menos de un segundo; sin los topes no terminaría
    ok("60 valores imposibles entre palabras repetidas, una cláusula de 3,000 letras con una distinta, y una tabla de 80 partidas iguales")
else:
    mal(f"tardó {tardo:.0f} s")
es("y las 80 partidas quedan cada una en su renglón", [{esquinas(h)[1] for h in f["properties"]} for f in doc["entities"]], [{round(0.01 * r, 3)} for r in range(80)])

print()
print("=== FALLÓ ===" if fallas else "=== LUGARES VERIFICADOS ===")
raise SystemExit(1 if fallas else 0)

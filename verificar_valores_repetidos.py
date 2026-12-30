"""Verificación de `servicios.valores_repetidos` (NEX-690): en un campo de lista, un mismo valor sale una sola vez, y nada más se pierde.
Sin red ni base: valores armados a mano y respuestas de Document AI de mentiras para el camino completo (un documento corto y uno por bloques).

Correr con:  python verificar_valores_repetidos.py

El caso que lo originó (2026-12-29): un poder que dice «PODER GENERAL PARA ACTOS DE DOMINIO» en la página 1 y otra vez en la 2 salía con dos poderes.
"""

import asyncio
import copy

from errores import ErrorDocumentAI
from servicios import ia
from servicios.esquema import esquema_desde_campos, estructura_desde_esquema
from servicios.valores_repetidos import quitar_repetidos

fallas = 0


def rev(texto: str, bien: bool, extra: object = "") -> None:
    global fallas
    fallas += not bien
    print(f"  {'OK ' if bien else 'NO '} {texto}" + ("" if bien else f" → {extra!r}"))


def caso(titulo: str) -> None:
    print(f"\n{titulo}")


def c(valor: str, confianza: float | None = 99.0, pagina: int = 1) -> dict:
    return {"value_raw": valor, "value_normalized": valor, "confianza": confianza, "metodo_confianza": "extractor_confidence", "page_number": pagina, "bloque_indice": None, "posicion": None}


def campo(nombre: str, tipo: str = "texto", cardinalidad: str = "multiple", **mas: object) -> dict:
    return {"nombre": nombre, "tipoDato": tipo, "cardinalidad": cardinalidad, "obligatorio": True, "descripcion": "", **mas}


CAMPOS = [
    campo("Tipos de poder"),
    campo("Fechas", "fecha"),
    campo("Clase", "lista", valoresLista=["General", "Especial"]),
    campo("Pagos", "moneda"),
    campo("Cantidades", "numero"),
    campo("Casillas", "booleano"),
    campo("Notario", cardinalidad="unico"),
    campo("Apoderados", "grupo", subcampos=[{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "Desde", "tipoDato": "fecha"}]),
    campo("Socios", "grupo", subcampos=[{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "Acciones", "tipoDato": "numero"}]),
]
E = estructura_desde_esquema(esquema_desde_campos("Poder", "Un poder", CAMPOS))


def valores(datos: dict, nombre: str) -> list:
    return [x["value_normalized"] for x in datos[nombre]]


def lista(*v: dict) -> dict:
    return quitar_repetidos({"tipos_de_poder": list(v)}, E)


DOM = "PODER GENERAL PARA ACTOS DE DOMINIO"

caso("[1] El mismo valor en dos páginas sale una vez, con su lectura más segura")
r = lista(c(DOM, 98.05, 2), c(DOM, 99.39, 1))
rev("un solo poder", valores(r, "tipos_de_poder") == [DOM], r)
rev("con la página y la confianza de la más segura", (r["tipos_de_poder"][0]["page_number"], r["tipos_de_poder"][0]["confianza"]) == (1, 99.39), r)
r = lista(c(DOM, 99.0, 1), c(DOM, 99.0, 2))
rev("a igual confianza, la primera", r["tipos_de_poder"][0]["page_number"] == 1, r)
r = lista(c(DOM, None, 1), c(DOM, 60.0, 2))
rev("una sin confianza no le gana a una que la tiene", r["tipos_de_poder"][0]["confianza"] == 60.0, r)

caso("[2] «El mismo» no mira acentos, mayúsculas, espacios ni la puntuación de las orillas")
r = lista(c("Poder para actos de administración"), c("PODER PARA ACTOS DE  ADMINISTRACION,"), c("poder para\nactos de administración."))
rev("tres formas de escribirlo, un valor", len(r["tipos_de_poder"]) == 1, valores(r, "tipos_de_poder"))
r = quitar_repetidos({"fechas": [c("2024-03-15"), c("15 de marzo de 2024"), c("15/03/2024"), c("2024-03-16")]}, E)
rev("dos fechas son la misma si son el mismo día", valores(r, "fechas") == ["2024-03-15", "2024-03-16"], valores(r, "fechas"))
rev("en una lista cerrada, igual", valores(quitar_repetidos({"clase": [c("General"), c("Especial"), c("general")]}, E), "clase") == ["General", "Especial"])

caso("[3] Los valores distintos se conservan todos, en su orden")
TODOS = ["Poder general para actos de administración", "Poder para actos de administración en materia laboral", "pleitos y cobranzas", "Poder general para pleitos y cobranzas", "actos de dominio"]
rev("cinco parecidos, cinco", valores(lista(*[c(t) for t in TODOS]), "tipos_de_poder") == TODOS)
r = lista(c("A"), c("B"), c("A", 100.0), c("C"), c("B"))
rev("al quitar los repetidos, el orden es el de la primera aparición", valores(r, "tipos_de_poder") == ["A", "B", "C"], valores(r, "tipos_de_poder"))
rev("lo que no tiene letras ni números no se compara", len(lista(c("—"), c("***"))["tipos_de_poder"]) == 2)

caso("[4] Lo que no se toca")
for nombre, v in (("pagos", "500.00"), ("cantidades", "3"), ("casillas", "true")):
    rev(f"{nombre}: dos iguales son dos", len(quitar_repetidos({nombre: [c(v), c(v)]}, E)[nombre]) == 2)
fila = {"nombre": c("Ana"), "acciones": c("10")}
rev("dos filas iguales de una tabla con cantidades son dos filas", len(quitar_repetidos({"socios": [fila, copy.deepcopy(fila)]}, E)["socios"]) == 2)
rev("un campo de un solo valor queda igual", quitar_repetidos({"notario": c("X")}, E) == {"notario": c("X")})
dos = {"tipos_de_poder": [c("A"), c("A")], "otro": 1}
rev("sin el esquema del tipo no se quita nada", quitar_repetidos(dos, None) == dos)
antes = copy.deepcopy(dos)
quitar_repetidos(dos, E)
rev("no modifica lo que recibe", dos == antes)
rev("sin datos, sin error", quitar_repetidos({}, E) == {})

caso("[4b] Las filas de una tabla de puro texto y fechas")


def filas(*f: dict) -> list[dict]:
    return quitar_repetidos({"apoderados": list(f)}, E)["apoderados"]


ana, beto = {"nombre": c("Ana Ruiz", 80.0, 1)}, {"nombre": c("Beto Ruiz")}
r = filas(ana, beto, {"nombre": c("ANA RUIZ.", 95.0, 2)})
rev("la misma fila dos veces es una, con su lectura más segura y en su lugar", [(f["nombre"]["value_normalized"], f["nombre"]["page_number"]) for f in r] == [("ANA RUIZ.", 2), ("Beto Ruiz", 1)], r)
rev("si a una le falta una columna, son dos", len(filas(ana, {**ana, "desde": c("2024-03-15")})) == 2)
rev("si difieren en una columna, son dos", len(filas({**ana, "desde": c("2024-03-15")}, {**ana, "desde": c("2025-03-15")})) == 2)
rev("si no difieren en ninguna, una", len(filas({**ana, "desde": c("2024-03-15")}, {"desde": c("15/03/2024"), **ana})) == 1)
rev("una columna que no se puede comparar deja las dos", len(filas({"nombre": c("—")}, {"nombre": c("—")})) == 2)

caso("[5] El camino completo: lo que responde la API")
ESQ = esquema_desde_campos("Poder", "Un poder", CAMPOS)


def documento(entidades: list[tuple[str, str, float, int]], paginas: int) -> dict:
    texto = "".join(f"{v}\n" for _, v, _, _ in entidades)
    return {
        "text": texto,
        "pages": [{"pageNumber": i + 1} for i in range(paginas)],
        "entities": [{"type": t, "mentionText": v, "confidence": k, "pageAnchor": {"pageRefs": [{"page": str(p - 1)}]}} for t, v, k, p in entidades],
    }


async def corto(*a: object, **k: object) -> dict:
    return {"document": documento([("tipos_de_poder", DOM, 0.9939, 2), ("tipos_de_poder", DOM, 0.9805, 1), ("tipos_de_poder", "Pleitos y cobranzas", 0.9, 2), ("pagos", "500", 0.9, 1), ("pagos", "500", 0.9, 2)], 2)}


ia._procesar = corto
r = asyncio.run(ia.extraer_con_procesador("p", b"", "application/pdf", esquema=ESQ))
rev("un documento corto: dos poderes distintos, cada uno una vez", valores(r, "tipos_de_poder") == [DOM, "Pleitos y cobranzas"], valores(r, "tipos_de_poder"))
rev("y los dos pagos iguales siguen siendo dos", len(r["pagos"]) == 2)
rev("la confianza del documento cuenta el poder una sola vez", abs(r["confianza_promedio"] - round((99.39 + 90 * 3) / 4, 2)) < 0.02, r["confianza_promedio"])


async def largo(procesador: str, contenido: bytes, mime: str, version: str = "", opciones: dict | None = None, api: str = "v1") -> dict:
    paginas = ((opciones or {}).get("processOptions") or {}).get("individualPageSelector", {}).get("pages")
    if not paginas:
        raise ErrorDocumentAI("muchas páginas", status_code=400, motivo="limite_paginas", paginas=20, limite=15)
    d = documento([("tipos_de_poder", DOM, 0.9 + paginas[0] / 1000, 2)], len(paginas))
    return {"document": {**d, "pages": [{"pageNumber": n} for n in paginas]}}


ia._procesar = largo
r = asyncio.run(ia.extraer_con_procesador("p", b"", "application/pdf", esquema=ESQ))
rev("un documento largo, con el poder en páginas de dos bloques: una vez", valores(r, "tipos_de_poder") == [DOM] and len(r["_metadata"]["bloques"]) > 1, (valores(r, "tipos_de_poder"), r["_metadata"].get("bloques")))

print("\n" + ("=== FALLÓ ===" if fallas else "=== VALORES REPETIDOS VERIFICADOS ==="))
raise SystemExit(1 if fallas else 0)

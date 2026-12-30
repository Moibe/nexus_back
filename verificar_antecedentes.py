"""Verificación de `servicios.antecedentes` (NEX-690): el antecedente de una escritura no es la propia escritura, y ningún antecedente de verdad se pierde.
Sin red ni base: valores armados a mano y una respuesta de Document AI de mentiras para el camino completo.

Correr con:  python verificar_antecedentes.py

El caso que lo originó (retest del 2026-12-30): un poder que cierra con «…se refiere a la Escritura Pública número 450, cuatrocientos cincuenta, de fecha 15
quince de marzo de 2024…, relativa a la compulsa y el cotejo de los documentos con los que se acredita la existencia… de la sociedad». Con la descripción
«Antecedentes de la escritura constitutiva de la sociedad: número de escritura, fecha y notaría en que se constituyó.» el campo traía 450, tres de tres.
"""

import asyncio
import copy

from servicios import ia
from servicios.antecedentes import quitar_el_propio
from servicios.esquema import esquema_desde_campos

fallas = 0
CAMPO = "antecedentes_escritura_constitutiva"
DE_QA = "450, cuatrocientos cincuenta, de fecha 15 quince de marzo de 2024, dos mil veinticuatro"


def rev(texto: str, bien: bool, extra: object = "") -> None:
    global fallas
    fallas += not bien
    print(f"  {'OK ' if bien else 'NO '} {texto}" + ("" if bien else f" → {extra!r}"))


def caso(titulo: str) -> None:
    print(f"\n{titulo}")


def c(valor: str, confianza: float | None = 99.0, pagina: int = 1) -> dict:
    return {"value_raw": valor, "value_normalized": valor, "confianza": confianza, "metodo_confianza": "extractor_confidence", "page_number": pagina, "bloque_indice": None, "posicion": None}


def capa(*renglones: str, pagina: int = 1) -> dict:
    return {"bloques": [{"page_number": pagina, "texto": r + "\n"} for r in renglones]}


ROTULO = capa("NOTARÍA PÚBLICA NO. 14", "ESCRITURA PÚBLICA NÚMERO 450", "(CUATROCIENTOS CINCUENTA)", "LIBRO 4 CUARTO")


def queda(valor: str, hoja: dict = ROTULO, nombre: str = CAMPO, **otros: dict) -> bool:
    """¿El antecedente sigue ahí?"""
    datos = {"numero_notaria": c("14"), nombre: c(valor), **otros}
    copia = copy.deepcopy(datos)
    salida, n = quitar_el_propio(datos, hoja)
    assert datos == copia, "modificó lo que recibió"
    assert {k: v for k, v in salida.items() if k != nombre} == {k: v for k, v in datos.items() if k != nombre}, "tocó otro campo"
    assert n == (nombre not in salida)
    return nombre in salida


caso("[1] El número del propio instrumento, según su rótulo")
for v in (DE_QA, "450", "No. 450", "número 450", "Escritura pública número 450", "ESCRITURA NO. 450 de fecha 15 de marzo de 2024", "cuatrocientos cincuenta", "Cuatrocientos  Cincuenta."):
    rev(f"«{v[:60]}» se quita", not queda(v))

caso("[2] Un antecedente de verdad se conserva")
for v in (
    "1,234", "escritura pública número 1,234, de fecha 3 de mayo de 2010, ante el notario 450", "Escritura 1234 otorgada en la notaría 450", "4500", "45", "14,450",
    "Escritura 1,234; con testimonio 450 de este protocolo", "15 de marzo de 2010, ante el notario 450", "Constituida ante el licenciado Pérez, notario 450", "folio mercantil 450",
    "cuatrocientos cincuenta y uno", "mil cuatrocientos cincuenta", "",
):  # fmt: skip
    rev(f"«{v[:70]}» se queda", queda(v))

caso("[3] Sin rótulo, manda el campo del número del instrumento")
SIN = capa("PODER GENERAL", "En la ciudad de Actopan")
for n in ("numero_escritura", "numero_acta", "instrumento_numero", "no_escritura", "numero_de_instrumento_notarial"):
    rev(f"con `{n}` = 450 se quita", not queda(DE_QA, SIN, **{n: c("450")}))
rev("«8,215» y «8215» son el mismo número", not queda("8215", SIN, numero_escritura=c("8,215")))
rev("sin rótulo ni ese campo, no se quita nada", queda(DE_QA, SIN))
for n in ("numero_escritura_constitutiva", "numero_notaria", "numero_libro_escritura", "escritura", "numero_acta_anterior", "escritura_poder_numero"):
    rev(f"`{n}` no dice cuál es el propio", queda("450", SIN, **{n: c("450")}))
rev("dos campos que dicen números distintos: no se sabe", queda("450", SIN, numero_escritura=c("450"), numero_acta=c("99")))
rev("el rótulo gana a un campo mal leído (el número del antecedente en `numero_escritura`)", queda("1,234", ROTULO, numero_escritura=c("1,234")))

caso("[4] El rótulo tiene que ser un renglón que no diga nada más, y de la primera hoja")
for r in ("ESCRITURA NÚMERO 450", "--- INSTRUMENTO NO. 450 ---", "Acta notarial núm. 450", "PÓLIZA NÚMERO: 450"):
    rev(f"«{r}» lo es", not queda("450", capa(r)))
for r in ("escritura pública número 450 de fecha 3 de mayo de 2010, en la que se constituyó", "NOTARÍA PÚBLICA NÚMERO 450", "ESCRITURA NÚMERO", "ESCRITURA NÚMERO 450/2024"):
    rev(f"«{r[:60]}» no", queda("450", capa(r)))
rev("en la segunda hoja no cuenta", queda("450", {"bloques": capa("PODER")["bloques"] + capa("ESCRITURA NÚMERO 450", pagina=2)["bloques"]}))
rev("la primera hoja puede no ser la 1 (un bloque de un documento largo)", not queda("450", capa("ESCRITURA NÚMERO 450", pagina=16)))
rev("sin texto leído, no truena", queda("450", {}) and queda("450", {"bloques": []}))

caso("[5] Solo los campos de antecedentes")
for n in ("escritura_antecedente", "antecedentes", "antecedente_1"):
    rev(f"`{n}` lo es", not queda("450", nombre=n))
for n in ("numero_escritura", "escritura_constitutiva", "numero_acta", "precedentes"):
    rev(f"`{n}` no se toca", queda("450", nombre=n))

caso("[6] Listas, tablas y grupos")
s, n = quitar_el_propio({"antecedentes": [c("1,234"), c("450"), c("escritura 88")]}, ROTULO)
rev("de una lista se quita solo el propio", [x["value_normalized"] for x in s["antecedentes"]] == ["1,234", "escritura 88"] and n == 1, s)
s, n = quitar_el_propio({"antecedentes": [c("450")]}, ROTULO)
rev("si era el único, el campo se va (como cualquiera que no se encontró)", s == {} and n == 1, s)
s, n = quitar_el_propio({"antecedentes": [{"numero": c("1,234"), "notaria": c("450")}, {"numero": c("450"), "fecha": c("15 de marzo de 2024")}]}, ROTULO)
rev("de una tabla se quita la fila completa, y manda la columna del número", len(s["antecedentes"]) == 1 and s["antecedentes"][0]["numero"]["value_normalized"] == "1,234" and n == 1, s)
s, n = quitar_el_propio({"antecedente": {"numero_escritura": c("450"), "fecha": c("15 de marzo de 2024")}}, ROTULO)
rev("un grupo de una sola vez, igual", s == {} and n == 1, s)
s, n = quitar_el_propio({"sociedades": [{"nombre": c("A"), "antecedentes": c("450")}, {"nombre": c("B"), "antecedentes": c("77")}]}, ROTULO)
rev("una columna de antecedentes dentro de otra tabla: solo se vacía la columna", "antecedentes" not in s["sociedades"][0] and "antecedentes" in s["sociedades"][1] and n == 1, s)
s, n = quitar_el_propio({"sociedad": {"antecedentes": c("450")}, "otra": {"nombre": c("A"), "antecedentes": c("450")}}, ROTULO)
rev("dentro de un grupo de una sola vez también, y si no queda nada el grupo se va", s == {"otra": {"nombre": c("A")}} and n == 2, s)

caso("[7] El camino completo: un documento con el rótulo y el cierre del caso real")
TEXTO = "ESCRITURA PÚBLICA NÚMERO 450\nPODER GENERAL\nel cual se refiere a la Escritura Pública número 450, cuatrocientos cincuenta, de fecha 15 quince de marzo de 2024\n"


def documento(antecedente: str) -> dict:
    lineas, i = [], 0
    for k, r in enumerate(TEXTO.splitlines(keepends=True)):
        y = 0.1 * (k + 1)
        lineas.append({"layout": {"textAnchor": {"textSegments": [{"startIndex": i, "endIndex": i + len(r)}]}, "confidence": 0.99, "boundingPoly": {"normalizedVertices": [{"x": 0.1, "y": y}, {"x": 0.9, "y": y}, {"x": 0.9, "y": y + 0.05}, {"x": 0.1, "y": y + 0.05}]}}})
        i += len(r)
    return {"text": TEXTO, "pages": [{"pageNumber": 1, "dimension": {"width": 600, "height": 800, "unit": "pixels"}, "lines": lineas}],
            "entities": [{"type": "numero_escritura", "mentionText": "450", "confidence": 0.99, "id": "1"}, {"type": CAMPO, "mentionText": antecedente, "confidence": 0.3240601, "id": "2"}]}  # fmt: skip


def extraer(antecedente: str, obligatorio: bool) -> dict:
    campos = [{"nombre": n, "tipoDato": "texto", "cardinalidad": "unico", "obligatorio": o, "descripcion": ""} for n, o in (("Numero escritura", True), ("Antecedentes escritura constitutiva", obligatorio))]

    async def finge(*_a: object, **_k: object) -> dict:
        return {"document": documento(antecedente)}

    de_verdad, ia._procesar = ia._procesar, finge  # type: ignore[assignment]
    try:
        return asyncio.run(ia.extraer_con_procesador("x", b"", "application/pdf", "", esquema=esquema_desde_campos("Poder", "Un poder", campos, deduciendo=True)))
    finally:
        ia._procesar = de_verdad


r = extraer(DE_QA, False)
rev("el antecedente queda vacío y el número de la escritura, igual", CAMPO not in r and r["numero_escritura"]["value_normalized"] == "450", r.get(CAMPO))
rev("opcional: no falta nada, y su confianza baja ya no arrastra la del documento", r["_metadata"]["campos_ausentes"] == [] and r["confianza_minima"] > 90, (r["_metadata"], r["confianza_minima"]))
rev("obligatorio: se dice que falta", extraer(DE_QA, True)["_metadata"]["campos_ausentes"] == [CAMPO])
rev("un antecedente de verdad pasa entero", extraer("1,234", False)[CAMPO]["value_normalized"] == "1,234")

print("\nTodo bien." if not fallas else f"\n{fallas} falla(s).")
raise SystemExit(bool(fallas))

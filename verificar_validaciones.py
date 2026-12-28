"""Los datos que no pueden ser (`servicios/validaciones.py`, NEX-675, 2026-12-23). Pura: sin base, sin red.

    .venv/Scripts/python verificar_validaciones.py

El caso de QA: una hoja con rótulos de factura y datos de relleno se leyó al 100 % con folio fiscal de puros ceros, RFC `XXX000000XX0`, fechas
`00/00/0000` y un total que no era la suma de sus partes. La prueba de punta a punta (que el campo pida revisión, que el documento quede «En duda»,
«Está bien», corregir, reabrir) está en `verificar_datos_invalidos.py`.
"""

import sys

from servicios import transformaciones as T
from servicios import validaciones as V

sys.stdout.reconfigure(encoding="utf-8")
fallas = 0


def rev(que: str, ok: bool, extra: object = "") -> None:
    global fallas
    fallas += not ok
    print(f"  {'OK   ' if ok else 'FALLA'} {que}{'' if ok else f'  -> {extra!r}'}")


def pasan(regla: str, valores: list[str]) -> None:
    for v in valores:
        a = V.alerta_de_valor(regla, v)
        rev(f"{regla}: «{chr(32).join(v.split())}» pasa", a is None, a)


def alertan(regla: str, casos: dict[str, str]) -> None:
    """Cada valor da una alerta que lo CITA y que dice lo que se espera (`casos`: valor → un pedazo de la frase)."""
    for v, pedazo in casos.items():
        a = V.alerta_de_valor(regla, v)
        rev(f"{regla}: «{v}» alerta ({pedazo})", isinstance(a, str) and pedazo in a and " ".join(v.split())[:20] in a, a)


print("rfc")
pasan(V.RFC, ["GODE561231GR8", "ABC010101AB1", "abc-010101-ab1", "ABC 010101 AB1", "ÑAÑ991231AB1", "A&B000229AB1"])
pasan(V.RFC, ["XAXX010101000", "XEXX010101000"])  # los genéricos del SAT: público en general y extranjeros
alertan(V.RFC, {
    "XXX000000XX0": "una fecha que no existe (000000)",  # el del reporte
    "ABC010230AB1": "una fecha que no existe (010230)",
    "ABC991301AB1": "una fecha que no existe (991301)",
    "1234": "no tiene la forma de un RFC",
    "ABCDE010101AB1": "no tiene la forma de un RFC",
    "AB010101AB1": "no tiene la forma de un RFC",
    "JUAN PEREZ LOPEZ": "no tiene la forma de un RFC",
})

print("\ncurp")
pasan(V.CURP, ["HEGG560427MVZRRL04", "hegg560427mvzrrl04", "HEGG 560427 MVZRRL04"])
# Sin pedirlo, el dígito verificador NO se exige: una CURP con buena forma, fecha y estado pasa aunque el dígito no le corresponda (así son casi todas
# las de los documentos de muestra, que son inventadas).
pasan(V.CURP, ["HEGG560427MVZRRL05", "PEPJ800101HDFRRN09"])
# Una nacida en 2004: el carácter 17 es letra y el siglo es el 2000 (el 29 de febrero de 2004 existe; el de 1904, también, pero no es el caso).
curp_2004 = "LOGA040229MDFPRNA"
curp_2004 += str(V.digito_de_curp(curp_2004))
pasan(V.CURP, [curp_2004])
curp_1900 = "LOGA000229MDFPRN0"  # carácter 17 dígito: nació en 1900, que NO fue bisiesto
alertan(V.CURP, {
    "XXXX000000XXXXXX00": "una fecha de nacimiento que no existe (000000)",  # el de la INE del otro reporte (NEX-676)
    curp_1900 + str(V.digito_de_curp(curp_1900)): "una fecha de nacimiento que no existe (000229)",
    "HEGG560427MXXRRL04": "una clave de estado que no existe (XX)",
    "HEGG560427MVZRRI04": "no tiene la forma de una CURP",  # la I no es consonante
    "HEGG560427MVZRRL0": "no tiene la forma de una CURP",
    "GODE561231GR8": "no tiene la forma de una CURP",
})
rev("un carácter mal leído que rompe la forma (una O por un 0 en la fecha) alerta", V.alerta_de_valor(V.CURP, "HEGG56O427MVZRRL04") is not None)

print("\ncurp con dígito verificador (solo si se le pone al campo)")
rev("el dígito verificador del ejemplo de siempre (HEGG560427MVZRRL04) es 4", V.digito_de_curp("HEGG560427MVZRRL0") == 4)
pasan(V.CURP_DIGITO, ["HEGG560427MVZRRL04", "hegg560427mvzrrl04", "HEGG 560427 MVZRRL04", curp_2004])
alertan(V.CURP_DIGITO, {
    "HEGG560427MVZRRL05": "no corresponde con el resto",
    "PEPJ800101HDFRRN09": "no corresponde con el resto",
    # …y todo lo que ya alertaba sin el dígito, con su misma frase.
    "XXXX000000XXXXXX00": "una fecha de nacimiento que no existe (000000)",
    "HEGG560427MXXRRL04": "una clave de estado que no existe (XX)",
    "HEGG560427MVZRRL0": "no tiene la forma de una CURP",
})
rev("un carácter mal leído que CONSERVA la forma (una letra por otra) solo lo atrapa el dígito",
    V.alerta_de_valor(V.CURP_DIGITO, "HEGG560427MVZRRM04") is not None and V.alerta_de_valor(V.CURP, "HEGG560427MVZRRM04") is None)

print("\nfolio fiscal")
pasan(V.FOLIO_FISCAL, ["A1B2C3D4-E5F6-4789-8ABC-DEF012345678", "a1b2c3d4-e5f6-4789-8abc-def012345678", "a1b2c3d4e5f647898abcdef012345678", "A1B2C3D4-E5F6-4789-\n8ABC-DEF012345678"])
alertan(V.FOLIO_FISCAL, {
    "00000000-0000-0000-0000-000000000000": "son puros ceros",  # el del reporte
    "FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF": "un solo carácter repetido",
    "A1B2C3D4-E5F6-4789-8ABC-DEF01234567": "no tiene la forma de un folio fiscal",
    "G1B2C3D4-E5F6-4789-8ABC-DEF012345678": "no tiene la forma de un folio fiscal",
    "FOLIO 123": "no tiene la forma de un folio fiscal",
})

print("\nclave de elector")
pasan(V.CLAVE_ELECTOR, ["GMVLMR80070501M100", "gmvlmr80070501m100", "GMVLMR 800705 01 M 100", "GMVLMR00022909H300"])
alertan(V.CLAVE_ELECTOR, {
    "XXXXXX00000000X000": "una fecha de nacimiento que no existe (000000)",  # el de la INE del otro reporte (NEX-676)
    "GMVLMR80073201M100": "una fecha de nacimiento que no existe (800732)",
    "GMVLMR80070501Z100": "no tiene la forma de una clave de elector",
    "ABC": "no tiene la forma de una clave de elector",
})

print("\nfecha")
pasan(V.FECHA, ["15/03/2026", "2026-03-15", "2026-03-15T10:00:00", "15 de marzo de 2026", "15-MAR-2026", "29/02/2024", "29/04/2023 12:00 h (UTC-06:00)"])
# Lo que no tiene forma de fecha no es una fecha imposible: no se juzga.
pasan(V.FECHA, ["2025", "2024-2034", "N/A", "VIGENTE", "marzo de 2026", "del 1 al 15 de marzo"])
# Ni la que existe leída con el mes antes que el día (un documento de fuera): viene en otro orden, pero imposible no es.
pasan(V.FECHA, ["12/25/2026", "02/29/2024", "2026-25-12"])
alertan(V.FECHA, {
    "00/00/0000": "no existe en el calendario",  # la del reporte
    "0000-00-00": "no existe en el calendario",
    "00/00/0000 00:00:00": "no existe en el calendario",
    "31/02/2026": "no existe en el calendario",
    "29/02/2026": "no existe en el calendario",
    "02/29/2026": "no existe en el calendario",  # ni con el mes primero: el 2026 no es bisiesto
    "13/13/2026": "no existe en el calendario",
    "99/99/9999": "no existe en el calendario",
    "31 de febrero de 2026": "no existe en el calendario",
    "2026-02-30T10:00:00": "no existe en el calendario",
    "01/01/0001": "un año que no es creíble (1)",
    "9999-12-31": "un año que no es creíble (9999)",
})
rev("`partes_de_fecha` distingue lo que no es fecha (None) de la que no existe (sus partes)", T.partes_de_fecha("N/A") is None and T.partes_de_fecha("00/00/0000") == (0, 0, 0)
    and T.partes_de_fecha("31/02/2026") == (31, 2, 2026) and T.partes_de_fecha("15/03/26") == (15, 3, 2026))
rev("…y `fecha_iso` sigue dando lo de siempre", T.fecha_iso("15/03/2026") == "2026-03-15" and T.fecha_iso("31/02/2026") is None and T.fecha_iso("N/A") is None
    and T.fecha_iso("15 de marzo de 2026") == "2026-03-15" and T.fecha_iso("20260315") == "2026-03-15")

print("\nun campo vacío, o sin regla, no alerta")
rev("vacío, None o espacios", all(V.alerta_de_valor(r, v) is None for r in V.REGLAS_DE_CAMPO for v in (None, "", "   ")))
rev("sin regla, o con una que no existe", V.alerta_de_valor(None, "XXX000000XX0") is None and V.alerta_de_valor("otra", "XXX000000XX0") is None)
rev("una alerta larga cita el valor recortado", "…" in (V.alerta_de_valor(V.RFC, "X" * 200) or "") and len(V.alerta_de_valor(V.RFC, "X" * 200) or "") < 200)

print("\na qué campo le toca cuál")
for nombre, tipo, esperada in [
    ("RFC", "texto", V.RFC), ("Emisor RFC", "texto", V.RFC), ("RFC del receptor", "texto", V.RFC), ("R.F.C.", "texto", V.RFC),
    ("CURP", "texto", V.CURP), ("Curp del titular", "texto", V.CURP),
    ("Folio fiscal", "texto", V.FOLIO_FISCAL), ("Folio Fiscal (UUID)", "texto", V.FOLIO_FISCAL), ("UUID", "texto", V.FOLIO_FISCAL),
    ("Clave de elector", "texto", V.CLAVE_ELECTOR), ("Clave Elector", "texto", V.CLAVE_ELECTOR),
    ("Fecha emisión", "texto", V.FECHA), ("Fecha de nacimiento", "fecha", V.FECHA), ("Emisión", "fecha", V.FECHA), ("Fecha de alta del RFC", "texto", V.FECHA),
    # Lo que NO: un folio a secas, una clave a secas, el nombre o el régimen de un RFC, uno ambiguo, una vigencia de texto, un grupo.
    ("Folio", "texto", None), ("Número factura", "texto", None), ("Clave", "texto", None), ("Nombre del RFC", "texto", None), ("Emisor regimen fiscal", "texto", None),
    ("Régimen RFC", "texto", None), ("RFC o CURP", "texto", None), ("Vigencia", "texto", None), ("Fecha", "numero", None), ("Fecha", "booleano", None),
    ("RFC", "grupo", None),
]:
    r = V.regla_de_campo({"nombre": nombre, "tipoDato": tipo})
    rev(f"«{nombre}» ({tipo}) → {esperada}", r == esperada, r)
rev("`validacion: ninguna` la apaga", V.regla_de_campo({"nombre": "Emisor RFC", "tipoDato": "texto", "validacion": "ninguna"}) is None)
rev("`validacion: rfc` la pone aunque el nombre no lo diga", V.regla_de_campo({"nombre": "Identificador", "tipoDato": "texto", "validacion": "rfc"}) == V.RFC)
rev("una `validacion` que no existe es como no traerla", V.regla_de_campo({"nombre": "CURP", "tipoDato": "texto", "validacion": "magia"}) == V.CURP)
rev("`validacion: curp_digito` se elige: por el nombre nunca toca", V.regla_de_campo({"nombre": "CURP", "tipoDato": "texto", "validacion": "curp_digito"}) == V.CURP_DIGITO
    and all(V.regla_de_campo({"nombre": n, "tipoDato": "texto"}) == V.CURP for n in ("CURP", "Curp del titular", "CURP con dígito verificador")))
rev("un campo sin nombre no truena", V.regla_de_campo({"tipoDato": "texto"}) is None and V.regla_de_campo({"nombre": None}) is None)

print("\nel plan de un tipo")
FACTURA = [
    {"nombre": "Número factura", "tipoDato": "texto"},
    {"nombre": "Folio fiscal", "tipoDato": "texto"},
    {"nombre": "Fecha emisión", "tipoDato": "texto"},
    {"nombre": "Fecha certificacion", "tipoDato": "texto"},
    {"nombre": "Emisor nombre", "tipoDato": "texto"},
    {"nombre": "Emisor RFC", "tipoDato": "texto"},
    {"nombre": "Emisor regimen fiscal", "tipoDato": "texto"},
    {"nombre": "Receptor RFC", "tipoDato": "texto"},
    {"nombre": "Conceptos", "tipoDato": "grupo", "cardinalidad": "multiple", "subcampos": [{"nombre": "Descripción", "tipoDato": "texto"}, {"nombre": "Importe", "tipoDato": "moneda"}]},
    {"nombre": "Subtotal", "tipoDato": "moneda"},
    {"nombre": "Descuento total", "tipoDato": "moneda"},
    {"nombre": "Impuestos trasladados", "tipoDato": "numero"},
    {"nombre": "Impuestos retenidos", "tipoDato": "numero"},
    {"nombre": "Total", "tipoDato": "moneda"},
]
plan = V.plan_de(FACTURA)
rev("la factura de «Organización DEV»: folio, dos fechas y dos RFC", plan.por_llave == {"folio_fiscal": V.FOLIO_FISCAL, "fecha_emision": V.FECHA, "fecha_certificacion": V.FECHA,
                                                                                       "emisor_rfc": V.RFC, "receptor_rfc": V.RFC}, plan.por_llave)
rev("…y la cuenta del total con sus cuatro partes", plan.cuenta is not None and plan.cuenta[V.TOTAL] == [("total", "Total")] and plan.cuenta[V.SUBTOTAL] == [("subtotal", "Subtotal")]
    and plan.cuenta[V.DESCUENTO] == [("descuento_total", "Descuento total")] and plan.cuenta[V.TRASLADADO] == [("impuestos_trasladados", "Impuestos trasladados")]
    and plan.cuenta[V.RETENIDO] == [("impuestos_retenidos", "Impuestos retenidos")], plan.cuenta)
rev("la regla de una ruta: suelta, repetida, de un grupo", plan.regla_de("emisor_rfc") == V.RFC and plan.regla_de("emisor_rfc[2]") == V.RFC and plan.regla_de("conceptos[1].importe") is None
    and plan.regla_de("no_existe") is None)
ACTA = [{"nombre": "Socios", "tipoDato": "grupo", "cardinalidad": "multiple", "subcampos": [{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "RFC", "tipoDato": "texto"},
                                                                                           {"nombre": "CURP", "tipoDato": "texto"}]},
        {"nombre": "Fecha de constitución", "tipoDato": "fecha"}]
plan_acta = V.plan_de(ACTA)
rev("los subcampos de un grupo también: «Socios.RFC», «Socios.CURP»", plan_acta.por_subcampo == {("socios", "rfc"): V.RFC, ("socios", "curp"): V.CURP}
    and plan_acta.regla_de("socios[3].rfc") == V.RFC and plan_acta.regla_de("socios[3].nombre") is None and plan_acta.regla_de("socios.curp") == V.CURP, plan_acta.por_subcampo)
rev("sin total, sin subtotal o sin impuestos no hay cuenta", plan_acta.cuenta is None
    and V.plan_de([{"nombre": "Total", "tipoDato": "moneda"}, {"nombre": "Subtotal", "tipoDato": "moneda"}]).cuenta is None
    and V.plan_de([{"nombre": "Total", "tipoDato": "moneda"}, {"nombre": "IVA", "tipoDato": "moneda"}]).cuenta is None)
rev("con dos totales no se sabe cuál: sin cuenta", V.plan_de([{"nombre": "Total"}, {"nombre": "Total a pagar"}, {"nombre": "Subtotal"}, {"nombre": "IVA"}]).cuenta is None)
rev("«Total» con `validacion: ninguna`: sin cuenta", V.plan_de([{"nombre": "Total", "validacion": "ninguna"}, {"nombre": "Subtotal"}, {"nombre": "IVA"}]).cuenta is None)
otros = V.plan_de([{"nombre": "Importe total"}, {"nombre": "Sub total"}, {"nombre": "IVA"}, {"nombre": "IEPS"}, {"nombre": "IVA retenido"}, {"nombre": "ISR retenido"},
                   {"nombre": "Descuentos"}, {"nombre": "Total con letra"}, {"nombre": "Total de conceptos"}, {"nombre": "Impuestos"}])
rev("otros nombres: «Importe total», «Sub total», IVA + IEPS + «Impuestos», retenciones; «Total con letra» y «Total de conceptos» no son el total",
    otros.cuenta is not None and otros.cuenta[V.TOTAL] == [("importe_total", "Importe total")] and otros.cuenta[V.SUBTOTAL] == [("sub_total", "Sub total")]
    and [l for l, _ in otros.cuenta[V.TRASLADADO]] == ["iva", "ieps", "impuestos"] and [l for l, _ in otros.cuenta[V.RETENIDO]] == ["iva_retenido", "isr_retenido"]
    and [l for l, _ in otros.cuenta[V.DESCUENTO]] == ["descuentos"], otros.cuenta)
rev("campos que no son diccionarios no truenan", V.plan_de([None, "x", 3, {"nombre": "RFC"}]).por_llave == {"rfc": V.RFC})  # type: ignore[list-item]

print("\nel total contra sus partes")
C = plan.cuenta


def total(**valores: str | None) -> str | None:
    return V.alerta_de_total(C, valores)


rev("cuadra: 1,000 + 160 = 1,160", total(subtotal="$1,000.00", impuestos_trasladados="160.00", total="$1,160.00") is None)
a = total(subtotal="$1,000.00", impuestos_trasladados="160.00", total="$9,999.00")
rev("el del reporte no cuadra, y dice la cuenta", a == "El total no cuadra con sus partes: subtotal 1,000.00 + impuestos trasladados 160.00 = 1,160.00, y el documento dice 9,999.00.", a)
rev("con descuento y retenciones: 1,000 - 100 + 144 - 90 = 954", total(subtotal="1000", descuento_total="100", impuestos_trasladados="144", impuestos_retenidos="90", total="954.00") is None)
rev("un subtotal que ya trae el descuento aplicado también cuadra: 900 + 144 = 1,044", total(subtotal="900", descuento_total="100", impuestos_trasladados="144", total="1044") is None)
rev("los centavos de redondeo se perdonan (hasta 1.00)", total(subtotal="1000.00", impuestos_trasladados="160.00", total="1160.99") is None
    and total(subtotal="1000.00", impuestos_trasladados="160.00", total="1161.01") is not None)
rev("tasa cero o exento sin impuestos impresos: el total es el subtotal", total(subtotal="500.00", total="500.00") is None)
a = total(subtotal="1000.00", total="1160.00")
rev("si al total le sobra y el impuesto vino vacío, lo dice", a is not None and a.endswith("Sin valor (se tomó como cero): Impuestos trasladados."), a)
a = total(subtotal="1000.00", impuestos_trasladados="160.00", total="1000.00")
rev("si le falta y el descuento o la retención vinieron vacíos, los dice", a is not None and a.endswith("Sin valor (se tomó como cero): Descuento total, Impuestos retenidos."), a)
a = total(subtotal="1000.00", descuento_total="50.00", impuestos_trasladados="152.00", impuestos_retenidos="10.00", total="5000.00")
rev("la frase trae cada parte que cuenta, con su signo", a is not None and "subtotal 1,000.00 - descuentos 50.00 + impuestos trasladados 152.00 - impuestos retenidos 10.00 = 1,092.00" in a, a)
rev("sin total o sin subtotal no hay cuenta", total(subtotal="1000", impuestos_trasladados="160") is None and total(total="1160", impuestos_trasladados="160") is None)
rev("con una parte que no es número («EXENTO») no hay cuenta", total(subtotal="1000", impuestos_trasladados="EXENTO", total="9999") is None)
rev("con un total que no es número no hay cuenta", total(subtotal="1000", impuestos_trasladados="160", total="NUEVE MIL") is None)
rev("montos con símbolo, comas y código de moneda", total(subtotal="$ 12,345.60 MXN", impuestos_trasladados="1,975.30", total="MX$14,320.90") is None)
rev("sin cuenta (el tipo no la permite) no hay alerta", V.alerta_de_total(None, {"total": "1"}) is None)
# El informe en PDF se escribe con una fuente que solo trae WinAnsi: una frase con otro carácter saldría con un hueco.
frases = [a] + [V.alerta_de_valor(r, v) or "" for r, v in ((V.RFC, "XXX000000XX0"), (V.CURP, "XXXX000000XXXXXX00"), (V.CURP_DIGITO, "HEGG560427MVZRRL05"), (V.FOLIO_FISCAL, "0" * 32),
                                                        (V.CLAVE_ELECTOR, "XXXXXX00000000X000"), (V.FECHA, "00/00/0000"), (V.FECHA, "9999-12-31"), (V.RFC, "X" * 200))]
rev("todas las frases se pueden imprimir en el informe (cp1252)", all(f and f.encode("cp1252", "ignore").decode("cp1252") == f for f in frases),
    [f for f in frases if not f or f.encode("cp1252", "ignore").decode("cp1252") != f])

print("\ntodo junto: `revisar`")


def h(ruta: str, leido: str | None, hoy: str | None = None, corregido: bool = False) -> dict:
    return {"fieldPath": ruta, "valueExtracted": leido, "valueNormalized": hoy if corregido else leido}


falsa = [
    h("numero_factura", "A-000"), h("folio_fiscal", "00000000-0000-0000-0000-000000000000"), h("fecha_emision", "00/00/0000"), h("fecha_certificacion", "00/00/0000"),
    h("emisor_nombre", "EMPRESA FICTICIA SA DE CV"), h("emisor_rfc", "XXX000000XX0"), h("receptor_rfc", "XAXX010101000"), h("subtotal", "$1,000.00"),
    h("impuestos_trasladados", "160.00"), h("total", "$9,999.00"), h("descuento_total", None), h("impuestos_retenidos", None), h("conceptos[1].importe", "1,000.00"),
]
r = V.revisar(FACTURA, falsa)
rev("la factura del reporte: folio, las dos fechas, el RFC del emisor y el total; nada más", sorted(r) == ["emisor_rfc", "fecha_certificacion", "fecha_emision", "folio_fiscal", "total"], sorted(r))
rev("cada una con su regla y su frase, igual en `pide` que en `vigente`", all(x["pide"] == x["vigente"] and x["pide"]["regla"] and x["pide"]["detalle"] for x in r.values())
    and {k: x["pide"]["regla"] for k, x in r.items()} == {"emisor_rfc": "rfc", "fecha_certificacion": "fecha", "fecha_emision": "fecha", "folio_fiscal": "folio_fiscal", "total": "total"}, r)
rev("con el plan ya armado da lo mismo", V.revisar(plan, falsa) == r)
buena = [
    h("folio_fiscal", "A1B2C3D4-E5F6-4789-8ABC-DEF012345678"), h("fecha_emision", "15/03/2026"), h("emisor_rfc", "ABC010101AB1"), h("receptor_rfc", "XAXX010101000"),
    h("subtotal", "1000.00"), h("impuestos_trasladados", "160.00"), h("total", "1160.00"),
]
rev("una factura con datos posibles y que cuadra: ninguna alerta", V.revisar(FACTURA, buena) == {}, V.revisar(FACTURA, buena))
corregida = [h("emisor_rfc", "XXX000000XX0", "ABC010101AB1", True), h("fecha_emision", "15/03/2026", "31/02/2026", True), h("subtotal", "1000.00", "9839.00", True),
             h("impuestos_trasladados", "160.00"), h("total", "9999.00")]
r = V.revisar(FACTURA, corregida)
rev("un RFC imposible que alguien corrigió: `pide` (lo leído) sí, `vigente` (lo de hoy) ya no", r["emisor_rfc"]["pide"] is not None and r["emisor_rfc"]["vigente"] is None, r.get("emisor_rfc"))
rev("una fecha buena que alguien corrigió a una imposible: `pide` no, `vigente` sí (y cita la de hoy)", r["fecha_emision"]["pide"] is None
    and "31/02/2026" in r["fecha_emision"]["vigente"]["detalle"], r.get("fecha_emision"))
rev("el total se juzga con los valores de HOY: corregido el subtotal, cuadra y ya no alerta", "total" not in r, r.get("total"))
r = V.revisar(ACTA, [h("socios[1].rfc", "ABC010101AB1"), h("socios[2].rfc", "XXX000000XX0"), h("socios[2].curp", "XXXX000000XXXXXX00"), h("socios[2].nombre", "XXX"),
                     h("fecha_de_constitucion", "0000-00-00")])
rev("en un grupo: la fila 2 con su RFC y su CURP, y la fecha suelta", sorted(r) == ["fecha_de_constitucion", "socios[2].curp", "socios[2].rfc"], sorted(r))
rev("hechos raros no truenan", V.revisar(FACTURA, [{}, {"fieldPath": None}, {"fieldPath": "emisor_rfc"}, {"fieldPath": "total", "valueNormalized": 5}]) == {})
rev("un tipo sin campos no revisa nada", V.revisar([], falsa) == {})

print(f"\n{'TODO EN VERDE' if not fallas else f'{fallas} FALLA(S)'}")
sys.exit(1 if fallas else 0)

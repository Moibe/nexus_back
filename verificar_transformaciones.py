"""La «Regla de normalización» de cada campo (`servicios/transformaciones.py`, 2026-11-26). Pura: sin base, sin red.

    .venv/Scripts/python verificar_transformaciones.py
"""

import sys

from servicios import transformaciones as T
from servicios.datos_extraidos import aplanar

sys.stdout.reconfigure(encoding="utf-8")
fallas = 0


def rev(que: str, ok: bool, extra: object = "") -> None:
    global fallas
    fallas += not ok
    print(f"  {'OK   ' if ok else 'FALLA'} {que}{'' if ok else f'  -> {extra!r}'}")


def igual(regla: str, casos: dict[str, str | None], campo: dict | None = None) -> None:
    for entrada, esperado in casos.items():
        salida = T.aplicar(regla, entrada, campo)
        rev(f"{regla}: «{entrada}» → «{esperado}»", salida == esperado, salida)


print("fecha_iso")
igual("fecha_iso", {
    "15/03/2026": "2026-03-15",
    "5/3/2026": "2026-03-05",
    "15-03-26": "2026-03-15",
    "01.12.1985": "1985-12-01",
    "15/03/85": "1985-03-15",
    "2026-03-15": "2026-03-15",
    "2026/3/5": "2026-03-05",
    "20260315": "2026-03-15",
    "15 de marzo de 2026": "2026-03-15",
    "15 DE MARZO DEL 2026": "2026-03-15",
    "15-MAR-2026": "2026-03-15",
    "15 mar. 2026": "2026-03-15",
    "1 de septiembre de 2025": "2025-09-01",
    "1 sept 2025": "2025-09-01",
    "21 Ago 2024": "2024-08-21",
    "marzo 15, 2026": "2026-03-15",
    "2026-03-15T10:30:00Z": "2026-03-15",
    "15/03/2026 10:30 hrs": "2026-03-15",
    # INC-01 (reporte de Alexis, 2026-12-07): así trae la Carátula de Vida su inicio y fin de vigencia.
    "29/04/2023 12:00 h (UTC-06:00)": "2023-04-29",
    "29/04/2076 12:00 h (UTC-06:00)": "2076-04-29",
    "2026-03-15T10:30:00-06:00": "2026-03-15",
    "2026-03-15T10:30:00.123+00:00": "2026-03-15",
    "15/03/2026 3:15 p.m.": "2026-03-15",
    "15/03/2026 12:00 UTC-6": "2026-03-15",
    "15/03/2026 12:00 (GMT -06:00)": "2026-03-15",
    "15/03/2026 12:00 UTC": "2026-03-15",
    "15 de marzo de 2026 10:30 h": "2026-03-15",
    "29/04/2023 hora del centro": "29/04/2023 hora del centro",
    "31/02/2026": "31/02/2026",
    "sin fecha": "sin fecha",
    "15 de marzzo de 2026": "15 de marzzo de 2026",
    "13/2026": "13/2026",
})

print("quitar_moneda")
igual("quitar_moneda", {
    "$1,234.50": "1234.50",
    "$ 1,234.50 MXN": "1234.50",
    "MXN 25,000": "25000",
    "1.234,50 €": "1234.50",
    "US$ 99.99": "99.99",
    "$1,000,000.00 M.N.": "1000000.00",
    "(1,000.00)": "-1000.00",
    "-$500": "-500",
    "500 pesos": "500",
    "1500": "1500",
    "$0.00": "0.00",
    "Cinco mil pesos": "Cinco mil",
})

print("mayúsculas / minúsculas / trim")
igual("mayusculas", {"Juan Pérez": "JUAN PÉREZ", "ñandú": "ÑANDÚ"})
igual("cambiar_caja", {"Juan Pérez": "JUAN PÉREZ"})
igual("minusculas", {"JUAN@CORREO.COM": "juan@correo.com", "ÁNGEL": "ángel"})
igual("trim_espacios", {"  JUAN   PÉREZ \n LÓPEZ  ": "JUAN PÉREZ LÓPEZ", "uno\tdos": "uno dos", "   ": "   "})

print("valor_canonico")
lista = {"valoresLista": ["Masculino", "Femenino", "No binario"]}
igual("valor_canonico", {
    "masculino": "Masculino",
    "MASC": "Masculino",
    "M.": "Masculino",
    "f": "Femenino",
    "  femenino ": "Femenino",
    "no-binario": "No binario",
    "N": "No binario",
    "X": "X",
    "": "",
}, lista)
igual("valor_canonico", {"Masc": "Masc"}, {"valoresLista": []})
igual("valor_canonico", {"Ca": "Ca"}, {"valoresLista": ["Casado", "Católico"]})  # ambiguo: se queda
igual("valor_canonico", {"cas": "Casado"}, {"valoresLista": ["Casado", "Católico"]})

print("sin regla, regla desconocida, sin valor")
rev("sin regla: igual", T.aplicar("", "  X ") == "  X ")
rev("regla que no existe: igual", T.aplicar("inventada", "x") == "x")
rev("None se queda None", T.aplicar("fecha_iso", None) is None)

print("a los renglones de una extracción")
resultado = {
    "fecha_de_nacimiento": {"value_raw": "15/03/1985", "value_normalized": "15/03/1985", "confianza": 95.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "monto": {"value_raw": "$1,500.00 MXN", "value_normalized": None, "confianza": 90.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "sexo": {"value_raw": "M", "value_normalized": "M", "confianza": 99.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "telefonos": [
        {"value_raw": " 55 1234  5678 ", "value_normalized": " 55 1234  5678 ", "confianza": 90.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
        {"value_raw": "55 8765 4321", "value_normalized": "55 8765 4321", "confianza": 90.0, "metodo_confianza": "extractor_confidence", "page_number": 2},
    ],
    "socios": [{"nombre": {"value_raw": "ana", "value_normalized": "ana", "confianza": 90.0, "metodo_confianza": "extractor_confidence", "page_number": 3}}],
    "nombre": {"value_raw": "Juan", "value_normalized": "Juan", "confianza": 99.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "_metadata": {"campos_ausentes": ["vigencia"]},
}
campos = [
    {"nombre": "Fecha de nacimiento", "tipoDato": "fecha", "reglaTransformacion": "fecha_iso"},
    {"nombre": "Monto", "tipoDato": "moneda", "reglaTransformacion": "quitar_moneda"},
    {"nombre": "Sexo", "tipoDato": "lista", "reglaTransformacion": "valor_canonico", "valoresLista": ["Masculino", "Femenino"]},
    {"nombre": "Teléfonos", "tipoDato": "texto", "cardinalidad": "multiple", "reglaTransformacion": "trim_espacios"},
    {"nombre": "Socios", "tipoDato": "grupo", "reglaTransformacion": "mayusculas", "subcampos": [{"nombre": "Nombre", "tipoDato": "texto"}]},
    {"nombre": "Nombre", "tipoDato": "texto", "reglaTransformacion": ""},
    {"nombre": "Vigencia", "tipoDato": "fecha", "reglaTransformacion": "fecha_iso"},
]
import copy
original = copy.deepcopy(resultado)
n = T.aplicar_a_resultado(resultado, campos)
renglones = aplanar(resultado)
por = {r["fieldPath"]: r for r in renglones}
rev("cambiaron 4 valores (fecha, monto, sexo, el primer teléfono)", n == 4, n)
rev("fecha: normalizada a ISO y lo leído en valueRaw", por["fecha_de_nacimiento"]["valueNormalized"] == "1985-03-15" and por["fecha_de_nacimiento"]["valueRaw"] == "15/03/1985", por["fecha_de_nacimiento"])
rev("monto sin value_normalized: se transforma lo crudo y valueRaw lo conserva", por["monto"]["valueNormalized"] == "1500.00" and por["monto"]["valueRaw"] == "$1,500.00 MXN", por["monto"])
rev("lista: «M» → «Masculino»", por["sexo"]["valueNormalized"] == "Masculino" and por["sexo"]["valueRaw"] == "M")
rev("un campo que se repite: cada valor con su regla", por["telefonos[1]"]["valueNormalized"] == "55 1234 5678" and por["telefonos[2]"]["valueNormalized"] == "55 8765 4321")
rev("el subcampo de un grupo no tiene regla (aunque el grupo traiga una)", por["socios[1].nombre"]["valueNormalized"] == "ana")
rev("sin regla: igual", por["nombre"]["valueNormalized"] == "Juan")
rev("un ausente sigue ausente", por["vigencia"]["valueNormalized"] is None and por["vigencia"]["nullReason"] == "not_present")
rev("la respuesta (lo que ve la bandeja) queda transformada y su value_raw intacto", resultado["fecha_de_nacimiento"]["value_normalized"] == "1985-03-15" and resultado["fecha_de_nacimiento"]["value_raw"] == "15/03/1985" and resultado["monto"]["value_raw"] == "$1,500.00 MXN")
otra = copy.deepcopy(original)
rev("sin campos con regla: 0 y nada cambia", T.aplicar_a_resultado(otra, [{"nombre": "Nombre", "tipoDato": "texto"}]) == 0 and otra == original)
rev("respuesta que no es diccionario: 0", T.aplicar_a_resultado(None, campos) == 0)
dos = {"ano": {"value_raw": "a", "value_normalized": "a", "metodo_confianza": "extractor_confidence"}, "ano_2": {"value_raw": "b", "value_normalized": "b", "metodo_confianza": "extractor_confidence"}}
n2 = T.aplicar_a_resultado(dos, [{"nombre": "Año", "tipoDato": "texto", "reglaTransformacion": ""}, {"nombre": "ano", "tipoDato": "texto", "reglaTransformacion": "mayusculas"}])
rev("dos campos con el mismo nombre normalizado («Año» y «ano») van con su sufijo, como en el esquema", n2 == 1 and dos["ano"]["value_normalized"] == "a" and dos["ano_2"]["value_normalized"] == "B", dos)

print("un campo de tipo FECHA se guarda como fecha, y la vigencia que solo trae años es el 31 de diciembre (2026-11-30)")
for entrada, esperado in {
    "2025": "2025-12-31",
    "2024-2034": "2034-12-31",
    "2024 - 2034": "2034-12-31",
    "2024 – 2034": "2034-12-31",
    "2024/2034": "2034-12-31",
    "2024 a 2034": "2034-12-31",
    "2024 al 2034": "2034-12-31",
    "2024 hasta 2034": "2034-12-31",
    " 2030 ": "2030-12-31",
    "2034-2024": None,
    "1850": None,
    "25": None,
    "2025-06": None,
    "PERMANENTE": None,
    "20242034": None,
}.items():
    rev(f"fin_de_vigencia: «{entrada}» → «{esperado}»", T.fin_de_vigencia(entrada) == esperado, T.fin_de_vigencia(entrada))
for nombre, esperado in {
    "Vigencia": True, "VIGENCIA": True, "Vigencia de la credencial": True, "Fecha de vencimiento": True, "Vence": True, "Expiración": True,
    "Fecha expiracion": True, "Fecha caducidad": True, "Válido hasta": True, "Validez": True,
    "Fecha expedición": False, "Emisión": False, "Año de registro": False, "Fecha de nacimiento": False, "Fecha de validación": False, "Convenio": False,
}.items():
    rev(f"es_de_vigencia: «{nombre}» → {esperado}", T.es_de_vigencia({"nombre": nombre}) is esperado)
rev("es_de_vigencia: sin nombre o sin campo, no", T.es_de_vigencia({}) is False and T.es_de_vigencia(None) is False)

VIG = {"nombre": "Vigencia", "tipoDato": "fecha", "reglaTransformacion": ""}
NAC = {"nombre": "Fecha de nacimiento", "tipoDato": "fecha", "reglaTransformacion": ""}
rev("sin regla, a un campo de tipo fecha le toca fecha_iso", T.regla_efectiva(VIG) == "fecha_iso" and T.regla_efectiva(NAC) == "fecha_iso")
rev("…y a uno de texto, número o grupo, ninguna", all(T.regla_efectiva({"nombre": "Vigencia", "tipoDato": t, "reglaTransformacion": ""}) is None for t in ("texto", "numero", "lista", "grupo")))
rev("…y la regla que se le puso manda", T.regla_efectiva({"nombre": "X", "tipoDato": "fecha", "reglaTransformacion": "mayusculas"}) == "mayusculas")
for entrada, esperado in {"2025": "2025-12-31", "2024-2034": "2034-12-31", "15/03/2030": "2030-03-15", "26-jul-2028": "2028-07-26", "2030-03-15": "2030-03-15",
                          "2030-03-15T10:00:00Z": "2030-03-15T10:00:00Z", "PERMANENTE": "PERMANENTE"}.items():
    salida = T.aplicar(T.regla_efectiva(VIG), entrada, VIG)
    rev(f"Vigencia (fecha, sin regla): «{entrada}» → «{esperado}»", salida == esperado, salida)
for entrada, esperado in {"1963": "1963", "2024-2034": "2024-2034", "28/07/1963": "1963-07-28", "1963-07-28": "1963-07-28"}.items():
    salida = T.aplicar(T.regla_efectiva(NAC), entrada, NAC)
    rev(f"Fecha de nacimiento (fecha, sin regla): «{entrada}» → «{esperado}» (un año suelto no se inventa)", salida == esperado, salida)
VIG_ISO = {"nombre": "Vigencia", "tipoDato": "fecha", "reglaTransformacion": "fecha_iso"}
rev("con la regla fecha_iso puesta, la vigencia también: «2025» → «2025-12-31»", T.aplicar("fecha_iso", "2025", VIG_ISO) == "2025-12-31")
rev("…y la regla puesta sigue quitando la hora, como antes", T.aplicar("fecha_iso", "2030-03-15T10:00:00Z", VIG_ISO) == "2030-03-15")
rev("fecha_iso en un campo de TEXTO no convierte un año (como antes)", T.aplicar("fecha_iso", "2025", {"nombre": "Vigencia", "tipoDato": "texto", "reglaTransformacion": "fecha_iso"}) == "2025")
rev("fecha_iso sin campo (como se usaba): un año se queda", T.aplicar("fecha_iso", "2025") == "2025")
ine = {
    "vigencia": {"value_raw": "2024-2034", "value_normalized": "2024-2034", "confianza": 97.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "fecha_de_nacimiento": {"value_raw": "13/10/2006", "value_normalized": "2006-10-13", "confianza": 97.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "ano_de_registro": {"value_raw": "2024", "value_normalized": "2024", "confianza": 97.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
    "emision": {"value_raw": "2024", "value_normalized": "2024", "confianza": 97.0, "metodo_confianza": "extractor_confidence", "page_number": 1},
}
campos_ine = [VIG, NAC, {"nombre": "Año de registro", "tipoDato": "texto", "reglaTransformacion": ""}, {"nombre": "Emisión", "tipoDato": "fecha", "reglaTransformacion": ""}]
n3 = T.aplicar_a_resultado(ine, campos_ine)
rev("una INE: solo cambia la vigencia (la fecha ya ISO, el año de registro de texto y la emisión de un año se quedan)",
    n3 == 1 and ine["vigencia"]["value_normalized"] == "2034-12-31" and ine["vigencia"]["value_raw"] == "2024-2034"
    and ine["fecha_de_nacimiento"]["value_normalized"] == "2006-10-13" and ine["ano_de_registro"]["value_normalized"] == "2024" and ine["emision"]["value_normalized"] == "2024", ine)
rev("campos_de_fecha: los sueltos de tipo fecha, por su llave", sorted(T.campos_de_fecha(campos_ine)) == ["emision", "fecha_de_nacimiento", "vigencia"], sorted(T.campos_de_fecha(campos_ine)))
rev("…sin los de un grupo ni los que traen otra regla",
    T.campos_de_fecha([{"nombre": "Socios", "tipoDato": "grupo", "subcampos": [{"nombre": "Vigencia", "tipoDato": "fecha"}]}, {"nombre": "Vence", "tipoDato": "fecha", "reglaTransformacion": "mayusculas"}]) == {})

print("\nTODO BIEN" if not fallas else f"\n{fallas} FALLA(S)")
sys.exit(1 if fallas else 0)

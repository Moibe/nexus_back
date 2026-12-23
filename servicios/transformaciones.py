"""La «Regla de normalización» de cada campo de un tipo documental (paso 3 del asistente), aplicada DESPUÉS de extraer (2026-11-26, Moibe: «sigamos con
que sirvan los de transformación»). Hasta hoy se guardaba en el tipo y nadie la aplicaba.

No se le puede pedir a Document AI: medido el 2026-10-30, una instrucción que pide reescribir el valor hace que el campo DESAPAREZCA de la respuesta (el
extractor devuelve texto anclado en lo impreso). Por eso se aplica aquí, al guardar la corrida: `valueRaw` conserva lo que leyó el extractor y
`valueNormalized` guarda el valor ya transformado, que es el que usan la pantalla, las ejecuciones de procesos y la búsqueda.

Regla de oro: si la regla no puede con un valor (una fecha que no se entiende, un monto que no es número), el valor se queda COMO VINO. Transformar nunca
pierde un dato.

Reglas (las llaves son las que guarda el front en `reglaTransformacion`):
  · fecha_iso       «15/03/2026», «15 de marzo de 2026», «15-MAR-2026», «2026/03/15» → «2026-03-15». Día antes que mes (como en México); año de dos
                    dígitos: hasta 30 → 20xx, si no 19xx.
  · quitar_moneda   «$ 1,234.50 MXN» → «1234.50»; también «1.234,50 €» → «1234.50» y «(1,000.00)» → «-1000.00». Si no queda un número, solo se quitan
                    los símbolos y códigos.
  · mayusculas      «Juan Pérez» → «JUAN PÉREZ». (`cambiar_caja`, la llave de antes, significa esto mismo.)
  · minusculas      «JUAN@CORREO.COM» → «juan@correo.com».
  · trim_espacios   quita espacios al principio y al final y deja uno solo donde había varios (también saltos de línea y tabuladores).
  · valor_canonico  lleva una variante a uno de los «valores de la lista» del campo: «masc», «M.» → «Masculino». Compara sin acentos, mayúsculas ni
                    puntuación; acepta el valor exacto o una abreviatura que solo empiece UNO de los valores. Sin lista, o si no hay a cuál, se queda igual.

UN CAMPO DE TIPO FECHA SE GUARDA COMO FECHA (2026-11-30, Moibe: «arregla lo de la vigencia de las INE para que sea fecha»). Declarar un campo como
«fecha» ya es pedir una fecha, así que no hace falta ponerle regla: se comporta como si tuviera `fecha_iso`. Y si el campo es de VIGENCIA (su nombre
habla de vigencia, vencimiento, expiración o caducidad) y lo impreso es solo un año o un rango de años —la INE dice «2025» o «2024-2034»—, se guarda el
31 de diciembre del último año: una credencial vale hasta el último día del año de su vigencia. Sin eso «2025» quedaba como número y «2024-2034» como
texto, la búsqueda y las reglas de fecha no los veían, y «¿qué INE ya vencieron?» respondía cero. Un año suelto en una fecha que NO es de vigencia
(una emisión, un registro) se queda como vino: ahí no se sabe qué día sería, y no se inventa.

Este módulo es PURO (no toca red ni base): se prueba con `verificar_transformaciones.py`.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from typing import Any

REGLAS = ("fecha_iso", "quitar_moneda", "cambiar_caja", "mayusculas", "minusculas", "trim_espacios", "valor_canonico")

_MESES = {
    "ene": 1, "enero": 1, "jan": 1, "january": 1,
    "feb": 2, "febrero": 2, "february": 2,
    "mar": 3, "marzo": 3, "march": 3,
    "abr": 4, "abril": 4, "apr": 4, "april": 4,
    "may": 5, "mayo": 5,
    "jun": 6, "junio": 6, "june": 6,
    "jul": 7, "julio": 7, "july": 7,
    "ago": 8, "agosto": 8, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "septiembre": 9, "setiembre": 9, "september": 9,
    "oct": 10, "octubre": 10, "october": 10,
    "nov": 11, "noviembre": 11, "november": 11,
    "dic": 12, "diciembre": 12, "dec": 12, "december": 12,
}


def _sin_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def _anio(texto: str) -> int:
    n = int(texto)
    if len(texto) <= 2:
        return 2000 + n if n <= 30 else 1900 + n
    return n


def _fecha(dia: int, mes: int, anio: int) -> str | None:
    try:
        return date(anio, mes, dia).isoformat()
    except ValueError:
        return None


#: La hora al final de una fecha (ya en minúsculas y sin acentos): «t12:00», « 12:00:05.123», « 12:00 h», « 3:15 p.m.», « 12:00 hrs», y su zona si la
#: trae: «z», «-06:00», «+0530», « (utc-06:00)», « utc-6», « gmt+1», « (gmt -06:00)».
_HORA_AL_FINAL = re.compile(
    r"[t\s]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?"
    r"(?:\s*(?:[ap]\.?\s?m\.?|hrs?\.?|h\.?))?"
    r"(?:\s*(?:z|\(?\s*(?:utc|gmt)?\s*[+-]\d{1,2}(?::?\d{2})?\s*\)?|\(?\s*(?:utc|gmt)\s*\)?))?$"
)


def partes_de_fecha(valor: str) -> tuple[int, int, int] | None:
    """`(día, mes, año)` de lo que tiene FORMA de fecha, exista o no en el calendario: «00/00/0000» da `(0, 0, 0)` y «31/02/2026», `(31, 2, 2026)`.
    `None` si no se entiende como fecha. Es la gramática de `fecha_iso`, separada para poder distinguir «no es una fecha» de «es una fecha que no
    existe» (`servicios/validaciones.py`, NEX-675)."""
    t = _sin_acentos(valor.strip().lower())
    # Una hora al final no estorba: se queda el día como lo dice el documento. También con su zona (INC-01, reporte de Alexis del 7-dic sobre staging: la
    # Carátula de Vida trae «29/04/2023 12:00 h (UTC-06:00)» y no se entendía: el campo quedaba como texto y «Entre» lo daba fuera de rango).
    t = re.sub(_HORA_AL_FINAL, "", t).strip()
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t):
        return int(m[3]), int(m[2]), int(m[1])
    if m := re.fullmatch(r"(\d{1,2})[-/.\s](\d{1,2})[-/.\s](\d{2}|\d{4})", t):
        return int(m[1]), int(m[2]), _anio(m[3])
    if m := re.fullmatch(r"(\d{8})", t):  # AAAAMMDD
        return int(t[6:8]), int(t[4:6]), int(t[0:4])
    # «15 de marzo de 2026», «15-MAR-2026», «15 mar. 2026», «marzo 15, 2026»
    if m := re.fullmatch(r"(\d{1,2})(?:\s*de)?[\s\-/.]*([a-z]+)\.?(?:\s*de(?:l)?)?[\s\-/.,]*(\d{2}|\d{4})", t):
        mes = _MESES.get(m[2])
        return (int(m[1]), mes, _anio(m[3])) if mes else None
    if m := re.fullmatch(r"([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", t):
        mes = _MESES.get(m[1])
        return (int(m[2]), mes, int(m[3])) if mes else None
    return None


def fecha_iso(valor: str) -> str | None:
    """La fecha en AAAA-MM-DD, o `None` si no se entiende (o si tiene forma de fecha pero no existe)."""
    partes = partes_de_fecha(valor)
    return _fecha(*partes) if partes else None


TIPO_FECHA = "fecha"
_ISO = re.compile(r"[12]\d{3}-[01]\d-[0-3]\d")
_ANIO_4 = r"(?:19|20|21)\d{2}"
# De qué habla el NOMBRE de un campo de vigencia, sin acentos y en minúsculas: «Vigencia», «Fecha de vencimiento», «Vence», «Expiración»,
# «Fecha expiracion», «Caducidad», «Válido hasta», «Validez». «Expedición» y «Emisión» no entran: son cuándo se dio, no hasta cuándo vale.
_DE_VIGENCIA = re.compile(r"vigen|venc|expir|caduc|valid[oa]s?\s+hasta|validez")


def fin_de_vigencia(valor: str) -> str | None:
    """El último día de una vigencia que solo trae años: «2025» → «2025-12-31»; «2024-2034», «2024 – 2034», «2024/2034», «2024 a 2034» →
    «2034-12-31» (el del ÚLTIMO año). `None` si no es eso (o si el rango va al revés)."""
    t = valor.strip()
    if m := re.fullmatch(rf"({_ANIO_4})", t):
        return f"{m[1]}-12-31"
    if m := re.fullmatch(rf"({_ANIO_4})\s*(?:[-–—/]|al?|hasta)\s*({_ANIO_4})", t, re.IGNORECASE):
        return f"{m[2]}-12-31" if int(m[2]) >= int(m[1]) else None
    return None


def es_de_vigencia(campo: dict[str, Any] | None) -> bool:
    """Si el campo habla de hasta cuándo vale el documento, por su nombre."""
    nombre = (campo or {}).get("nombre")
    return isinstance(nombre, str) and bool(_DE_VIGENCIA.search(_sin_acentos(nombre).lower()))


def fecha_de_campo(valor: str, campo: dict[str, Any] | None) -> str:
    """Lo que se guarda en un campo declarado como FECHA: la fecha en AAAA-MM-DD si se entiende; en un campo de vigencia, el fin del año cuando
    solo trae años; si no, el valor como vino."""
    return fecha_iso(valor) or (fin_de_vigencia(valor) if es_de_vigencia(campo) else None) or valor


def regla_efectiva(campo: dict[str, Any]) -> str | None:
    """La regla que le toca a un campo: la que se le puso; y sin regla, `fecha_iso` si el campo es de tipo fecha. `None` si no le toca ninguna."""
    regla = campo.get("reglaTransformacion")
    if regla in REGLAS:
        return regla
    return "fecha_iso" if campo.get("tipoDato") == TIPO_FECHA else None


_SIMBOLOS = re.compile(r"(?i)us\$|mx\$|\$|€|£|¥|\b(?:mxn|mxp|usd|eur|m\.?\s?n\.?|pesos?|d[oó]lares?|euros?)(?=\W|$)\.?")


def quitar_moneda(valor: str) -> str:
    """El monto sin símbolo ni código de moneda; si queda un número, como número plano con punto decimal."""
    t = _SIMBOLOS.sub("", valor).strip()
    negativo = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    if t.startswith("-"):
        negativo, t = True, t[1:].strip()
    t = t.replace(" ", "")
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?|\d+(\.\d+)?", t):
        numero = t.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?|\d+,\d+", t):
        numero = t.replace(".", "").replace(",", ".")
    else:
        limpio = re.sub(r"\s+", " ", _SIMBOLOS.sub("", valor)).strip()
        return limpio or valor
    return f"-{numero}" if negativo and float(numero) != 0 else numero


def trim_espacios(valor: str) -> str:
    return re.sub(r"\s+", " ", valor).strip()


def _clave(texto: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", _sin_acentos(texto).upper())


def valor_canonico(valor: str, lista: list[str]) -> str | None:
    """Uno de los valores de `lista` al que `valor` se refiere, o `None` si no hay uno solo."""
    opciones = [v for v in lista if isinstance(v, str) and v.strip()]
    clave = _clave(valor)
    if not clave or not opciones:
        return None
    exactas = [v for v in opciones if _clave(v) == clave]
    if len(exactas) == 1:
        return exactas[0].strip()
    prefijos = [v for v in opciones if _clave(v).startswith(clave)]
    return prefijos[0].strip() if len(prefijos) == 1 else None


def aplicar(regla: str | None, valor: str | None, campo: dict[str, Any] | None = None) -> str | None:
    """`valor` con la regla aplicada; si no hay regla, no hay valor o la regla no puede con él, `valor` tal cual."""
    if not regla or not isinstance(valor, str) or not valor:
        return valor
    if regla == "fecha_iso":
        if (campo or {}).get("tipoDato") != TIPO_FECHA:
            return fecha_iso(valor) or valor
        # Un campo declarado como fecha (ver el encabezado). Sin regla propia, lo que ya empieza con una fecha ISO (aunque traiga hora) no se toca:
        # así lo mandó el extractor y así se ha guardado siempre.
        if (campo or {}).get("reglaTransformacion") != "fecha_iso" and _ISO.match(valor.strip()):
            return valor
        return fecha_de_campo(valor, campo)
    if regla == "quitar_moneda":
        return quitar_moneda(valor)
    if regla in ("mayusculas", "cambiar_caja"):
        return valor.upper()
    if regla == "minusculas":
        return valor.lower()
    if regla == "trim_espacios":
        return trim_espacios(valor) or valor
    if regla == "valor_canonico":
        return valor_canonico(valor, (campo or {}).get("valoresLista") or []) or valor
    return valor


def _reglas_por_llave(campos: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Los campos SUELTOS a los que les toca una regla (`regla_efectiva`: la suya o, sin regla, la de las fechas), por el nombre con que el
    extractor los devuelve (`esquema.nombres_en_google`, la misma regla con que se armó su esquema). Los grupos y sus subcampos no tienen regla."""
    from servicios.esquema import TIPO_GRUPO, nombres_en_google

    nombres = nombres_en_google(campos)
    por_llave: dict[str, dict[str, Any]] = {}
    for campo in campos:
        if campo.get("tipoDato") == TIPO_GRUPO or regla_efectiva(campo) is None:
            continue
        grupo, llave = nombres.get(campo.get("nombre", ""), (None, None))
        if llave and grupo is None:
            por_llave[llave] = campo
    return por_llave


def campos_de_fecha(campos: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Los campos sueltos de tipo FECHA a los que les toca la regla de las fechas, por su llave en lo extraído. Es lo que revisa
    `datos_extraidos.normalizar_fechas_guardadas` en lo que se extrajo antes de que existiera esta regla."""
    return {llave: campo for llave, campo in _reglas_por_llave(campos).items() if campo.get("tipoDato") == TIPO_FECHA and regla_efectiva(campo) == "fecha_iso"}


def aplicar_a_resultado(resultado: dict[str, Any] | None, campos: list[dict[str, Any]]) -> int:
    """Aplica, EN SU LUGAR, la regla de cada campo del tipo a la respuesta del extractor (`ia.extraer_con_procesador`): el `value_normalized` de cada
    campo (o de cada valor, si el campo se repite) queda transformado y `value_raw` conserva lo que se leyó; si el extractor no mandó `value_raw`, se
    guarda ahí lo de antes, para no perderlo. Así la base (`aplanar`), la bandeja y los webhooks ven lo mismo. Devuelve cuántos valores cambiaron."""
    from servicios.bloques import es_campo

    if not isinstance(resultado, dict):
        return 0
    por_llave = _reglas_por_llave(campos)
    cambiados = 0

    def transformar(nodo: Any, campo: dict[str, Any]) -> None:
        nonlocal cambiados
        if not es_campo(nodo):
            return
        valor = nodo.get("value_normalized")
        if valor is None:
            valor = nodo.get("value_raw")
        if not isinstance(valor, str):
            return
        nuevo = aplicar(regla_efectiva(campo), valor, campo)
        if nuevo != valor:
            if nodo.get("value_raw") is None:
                nodo["value_raw"] = valor
            nodo["value_normalized"] = nuevo
            cambiados += 1

    for llave, campo in por_llave.items():
        nodo = resultado.get(llave)
        for elemento in nodo if isinstance(nodo, list) else [nodo]:
            transformar(elemento, campo)
    return cambiados

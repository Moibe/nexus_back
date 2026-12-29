"""Devolverle su lugar en el documento a lo que Document AI entrega sin decir de dónde lo leyó (2026-12-29).

Por qué existe. Los campos de un tipo documental se piden con `method: DERIVE` (ver `esquema.METODO_DEDUCIR`): Google entrega lo que el modelo
ENTENDIÓ, no solo lo que pudo ubicar letra por letra, y así ya no se pierden los valores partidos en dos renglones. A cambio cada dato llega incompleto:

  - trae la PÁGINA (medido: 105 de 105 correctas), pero no el tramo del texto (`textAnchor`). A veces trae un cuadrito de 2 % por lado, que es una
    estimación del modelo: en un texto casi nunca cae sobre el valor (2 de 6) y no se usa; en una casilla sí cae junto a la marca (36 de 37);
  - el valor a veces arrastra la coma o el punto que lo seguía en la frase («1234,»).

Aquí se arreglan las dos cosas con lo que ya viene en la MISMA respuesta —el texto de la página y la posición de cada palabra—: se limpia el valor,
se busca en el texto y se le ponen a la entidad el `textAnchor` y el `pageAnchor` que habría traído. Lo que sigue (`servicios.ia`, la unión de
bloques, la línea de OCR de cada dato, los recuadros de las etiquetas) trabaja igual que siempre, sin enterarse. Solo se tocan los datos que llegan sin
tramo: a los demás Google ya les puso su lugar.

De paso devuelve la garantía que `EXTRACT` daba sola: que lo entregado ESTÁ en el documento.

CÓMO SE BUSCA un valor, en este orden:

  1. Tal cual, sin fijarse en mayúsculas, acentos, espacios ni renglones.
  2. Un número o una fecha, escritos de otra manera: «40» donde dice «CUARENTA acciones», «18 de septiembre de 2024» donde dice «dieciocho días del
     mes de septiembre de dos mil veinticuatro». En las actas eso es lo normal. Si el documento lo trae con cifras se entrega como está impreso.
  3. A pedazos: el valor sigue en el renglón de abajo y el texto de la página trae en medio algo de la otra columna («General de Ley Personas ⏎ C.V.
     ⏎ Morales»), o el pie de una página. Es justo lo que Google descarta con `EXTRACT`.
  4. Con las mismas palabras en otro orden: «Juan Pérez Gómez» donde una identificación dice «PÉREZ ⏎ GÓMEZ ⏎ JUAN».
  5. Parecido: se entrega como está impreso, no como lo dijo el modelo, que es lo que hacía Google. Si lo que cambia es una letra o una cifra (y no
     un punto o una coma), además queda en duda: el lector del texto y el modelo leyeron cosas distintas, y eso lo decide una persona.
  6. Si no aparece ni parecido, se entrega lo que dijo el modelo, en duda.

CUÁL DE SUS APARICIONES ES, cuando está varias veces en la hoja:

  - un campo suelto, la que tiene más cerca las palabras de su nombre; y dos campos con el mismo valor no se llevan la misma («Querétaro, Querétaro»
    es la ciudad y luego el estado);
  - un dato de una fila, la que está con los demás de su fila, medido en la hoja y no en el texto;
  - una casilla no se busca por su texto, porque todas dicen «☑»: le toca la marca más cercana a donde la estimó el modelo.

EN DUDA es la marca `EN_DUDA`: `servicios.ia` manda esos campos a revisión en vez de darlos por buenos. También la lleva un valor que es el nombre de su
propio campo («Firma del beneficiario» en `firma_del_beneficiario`): el modelo devolvió el rótulo y no lo que dice. No la lleva el de una lista cerrada,
que puede no estar impreso con esas palabras.

Módulo puro: ni red ni base de datos (`verificar_anclas.py`).
"""

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Callable, Container, Iterator
from functools import lru_cache
from itertools import islice, pairwise
from statistics import median
from typing import Any, NamedTuple

#: La marca de una entidad cuyo valor no está en el documento, o no como lo leyó el modelo.
EN_DUDA = "enDuda"

Entidad = dict[str, Any]
#: Dónde aparece un valor: sus tramos `(principio, fin)` en el texto del documento. Casi siempre es uno.
Aparicion = tuple[tuple[int, int], ...]
#: Un rectángulo de la hoja: izquierda, arriba, derecha y abajo, de 0 a 1.
Esquinas = tuple[float, float, float, float]
#: Una palabra de la hoja: dónde empieza y dónde termina en el texto del documento, y su rectángulo.
Palabra = tuple[int, int, Esquinas]

#: Un valor de menos letras que esto solo se busca exacto: «35» se parece a demasiadas cosas.
MIN_PARA_PARECIDO = 6
#: Cuántas letras pueden no coincidir, por cada una del valor: una en una CURP de 18 mal leída por el OCR, no media palabra.
TOLERANCIA = 0.15
#: Un valor más largo se compara por su principio y su final (una cláusula entera tiene cientos de letras).
LARGO_DE_PUNTA = 60
#: En cuántos pedazos puede estar partido un valor, y cuántas letras (sin espacios) puede haber entre uno y otro: unos renglones de la otra
#: columna, o el pie de una página y el encabezado de la siguiente.
MAX_PEDAZOS, HUECO = 4, 200
#: Con cuántas palabras se busca un valor en otro orden: más es un texto, y ahí el orden lo es todo.
MAX_REVUELTAS = 8
#: En cuántos lugares de la página se compara un valor que no aparece tal cual.
MAX_LUGARES = 40
#: Cuántos lugares se prueban, en total, para armar un valor a pedazos. Uno normal gasta decenas; el tope es para una página donde las mismas
#: palabras se repiten sin parar, que sin él no terminaría nunca.
MAX_INTENTOS = 3000
#: Un valor de más palabras que esto es un texto (una cláusula): se busca entero o por sus puntas.
PALABRAS_DE_UN_TEXTO = 60
#: Una frase de más palabras que esto conserva su punto final: es suyo, no del renglón donde estaba escrita.
PALABRAS_DE_UNA_FRASE = 12

_FIN_SOBRANTE = ",;:"
#: El punto final es del valor: iniciales («C.V.», «N.L.», «Juan P.») y las abreviaturas de siempre.
_ABREVIATURA = re.compile(
    r"(?:^|[\s(])(?:(?:[^\W\d_]{1,2}\.)*[^\W\d_]|av|lic|ing|arq|prof|dr|dra|sr|sra|srta|no|núm|num|col|cp|cd|edo|mpio|del|deleg|fracc|blvd|calz|prol|"
    r"priv|esq|int|ext|depto|dpto|mza|mz|lt|km|kg|tel|art|frac|cía|cia|ltda|hnos|jr|etc|ene|feb|abr|jun|jul|ago|sep|sept|oct|nov|dic)\.$",
    re.IGNORECASE,
)
_GUIONES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_COMILLAS = {ord("‘"): "'", ord("’"): "'", ord("´"): "'", ord("`"): "'", ord("“"): '"', ord("”"): '"', ord("«"): '"', ord("»"): '"'}
_IGUALES = {**_GUIONES, **_COMILLAS}
#: Palabras del nombre de un campo que no dicen cuál de dos apariciones es la suya.
_VACIAS = frozenset({"de", "del", "la", "el", "los", "las", "y", "o", "en", "por", "para", "con", "a", "al", "que", "un", "una"})
#: Los rótulos que parten un nombre en una identificación o un formulario.
_ROTULOS = frozenset({"nombre", "nombres", "s", "apellido", "apellidos", "paterno", "materno", "primer", "primero", "segundo", "y"})
#: Las que dicen poco: casi todo campo es el «nombre», el «número» o la «fecha» de algo. Lo que distingue es ese algo.
_COMUNES = frozenset({"nombre", "numero", "fecha", "clave", "tipo", "total", "valor", "dato", "datos"})
#: Cuánto texto se mira antes del valor (donde va su rótulo, o la frase que lo presenta) y después (un rótulo escrito debajo).
ANTES, DESPUES = 220, 60
#: Un dato a más letras que `JUNTOS` del resto de su fila ya no está «con ella»; `LEJOS` es no saber dónde está el resto. Un renglón de separación en
#: la hoja vale por estas letras.
JUNTOS, LEJOS, LETRAS_POR_RENGLON = 200, 1_000_000, 60
#: Dos apariciones con menos diferencia de puntos que esto empatan.
EMPATE = 0.15
#: Con qué signos escribe una casilla el lector del texto, marcada y sin marcar.
_MARCADA, _VACIA = frozenset("☑☒✓✔✗✘"), frozenset("☐□")
#: A qué distancia de donde la estimó el modelo (fracción de la hoja) puede estar la marca de una casilla.
CERCA_DE_LA_MARCA = 0.04
#: De un dato de una fila que se repite mucho («Monterrey», «0.00»), cuántas apariciones se comparan: las más cercanas a su fila.
MAX_CERCANAS = 8


def limpiar_valor(valor: str) -> str:
    """El valor sin la puntuación que lo seguía en la frase: «1234,» → «1234», «Nuevo León.» → «Nuevo León».

    El punto se queda cuando es del valor: el de una abreviatura («S.A. de C.V.», «Lic.») y el de una frase completa (una cláusula)."""
    limpio = " ".join(valor.split()) if "\n" not in valor else valor.strip()
    while limpio and limpio[-1] in _FIN_SOBRANTE:
        limpio = limpio[:-1].rstrip()
    if limpio.endswith(".") and not limpio.endswith("..") and len(limpio.split()) <= PALABRAS_DE_UNA_FRASE and not _ABREVIATURA.search(limpio):
        limpio = limpio[:-1].rstrip()
    return limpio or valor.strip()


def _plano(texto: str, desde: int = 0) -> tuple[str, list[int]]:
    """El texto sin acentos, en minúsculas y sin espacios, y la posición del original de la que salió cada letra. El guion que parte una palabra
    al final del renglón («consti-⏎tución») tampoco cuenta; en el valor, ese renglón llega como un espacio («2002-12- 04»)."""
    letras: list[str] = []
    de_donde: list[int] = []
    for i, c in enumerate(texto):
        if c.isspace():
            continue
        if c in "-\u00ad¬" and texto[i + 1 : i + 2].isspace():
            continue
        for d in unicodedata.normalize("NFKD", c.translate(_IGUALES)):
            if unicodedata.category(d) != "Mn" and not d.isspace():
                letras.append(d.lower()[:1])
                de_donde.append(desde + i)
    return "".join(letras), de_donde


def _sin_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")


def _pegados(texto: str, k: int) -> bool:
    """¿Las letras antes y después de `k` son de la misma palabra o del mismo número? El punto y la coma de un número cuentan como suyos."""
    if not 0 < k < len(texto):
        return False
    a, b = texto[k - 1], texto[k]
    if a.isalnum() and b.isalnum():
        return True
    if a in ".," and b.isdigit():
        return texto[k - 2 : k - 1].isdigit()
    return a.isdigit() and b in ".," and texto[k + 1 : k + 2].isdigit()


def _entero(texto: str, ini: int, fin: int) -> bool:
    """¿El tramo empieza y termina donde empieza y termina una palabra o un número? «35» no está en «1,235» ni en «35.50»."""
    return not _pegados(texto, ini) and not _pegados(texto, fin)


def _lugares(texto: str, plano: str, de_donde: list[int], buscado: str, desde: int = 0, hasta: int | None = None) -> Iterator[tuple[int, int, int]]:
    """Cada vez que `buscado` aparece completo entre `desde` y `hasta` del texto plano: `(dónde del plano, principio, fin)`."""
    k = plano.find(buscado, desde, hasta) if buscado else -1
    while k >= 0:
        ini, fin = de_donde[k], de_donde[k + len(buscado) - 1] + 1
        if _entero(texto, ini, fin):
            yield k, ini, fin
        k = plano.find(buscado, k + 1, hasta)


def _exactos(texto: str, plano: str, de_donde: list[int], buscado: str) -> list[Aparicion]:
    return [((ini, fin),) for _, ini, fin in _lugares(texto, plano, de_donde, buscado)]


# ── Escrito de otra manera: números y fechas ─────────────────────────────────

_HASTA_29 = (
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte "
    "veintiuno veintidos veintitres veinticuatro veinticinco veintiseis veintisiete veintiocho veintinueve"
).split()
_DECENAS = {30: "treinta", 40: "cuarenta", 50: "cincuenta", 60: "sesenta", 70: "setenta", 80: "ochenta", 90: "noventa"}
_CENTENAS = ("", "ciento", "doscientos", "trescientos", "cuatrocientos", "quinientos", "seiscientos", "setecientos", "ochocientos", "novecientos")
_MESES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
_NUMERALES = frozenset([*_HASTA_29, *_DECENAS.values(), *_CENTENAS[1:], "cien", "mil", "millon", "millones", "un", "una", "veintiun", "veintiuna"])
_RE_NUMERO = re.compile(r"^\$?\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(?:%|(?:mxn|usd|m\.?n\.?|pesos))?$", re.IGNORECASE)


def en_letra(n: int) -> str:
    """El número con letra, sin acentos y en minúsculas: 75 → «setenta y cinco», 2024 → «dos mil veinticuatro»."""
    if n < 30:
        return _HASTA_29[n]
    if n < 100:
        return _DECENAS[n // 10 * 10] + (f" y {_HASTA_29[n % 10]}" if n % 10 else "")
    if n < 1000:
        return "cien" if n == 100 else _CENTENAS[n // 100] + (f" {en_letra(n % 100)}" if n % 100 else "")
    if n < 1_000_000:
        return ("mil" if n < 2000 else f"{en_letra(n // 1000)} mil") + (f" {en_letra(n % 1000)}" if n % 1000 else "")
    return ("un millon" if n < 2_000_000 else f"{en_letra(n // 1_000_000)} millones") + (f" {en_letra(n % 1_000_000)}" if n % 1_000_000 else "")


def _patron_en_letra(n: int) -> str:
    """Para buscarlo en un texto plano: junto, y con sus otras terminaciones («doscientas», «veintiún», «treinta y una»)."""
    junto = "".join(en_letra(n).split())
    junto = re.sub(r"uno$", "un[oa]?", junto).replace("unomil", "un[oa]?mil").replace("cientos", "cient[oa]s").replace("quinientos", "quinient[oa]s")
    return f"(?:un)?{junto}" if 1000 <= n < 2000 else junto


def _suelto_en_letra(texto: str, ini: int, fin: int) -> bool:
    """¿El número con letra está completo? «cuarenta» no es 40 en «cuarenta y cinco» ni en «ciento cuarenta»."""
    previas = re.findall(r"[^\W\d_]+", _sin_acentos(m.group(1))) if (m := re.search(r"((?:[^\W\d_]+\s+){1,2})$", texto[max(0, ini - 40) : ini])) else []
    siguientes = re.findall(r"[^\W\d_]+", _sin_acentos(m.group(1))) if (m := re.match(r"((?:\s+[^\W\d_]+){1,2})", texto[fin : fin + 40])) else []
    if previas and (previas[-1] in _NUMERALES or (previas[-1] == "y" and len(previas) > 1 and previas[-2] in _NUMERALES)):
        return False
    return not (siguientes and (siguientes[0] in _NUMERALES or (siguientes[0] == "y" and len(siguientes) > 1 and siguientes[1] in _NUMERALES)))


def fecha_de_google(entidad: Entidad) -> tuple[int, int, int] | None:
    """`(día, mes, año)` de la fecha que interpretó Google, si está completa. La que trae hora («29/04/2023 12:00 h») la entrega aparte, en
    `datetimeValue`: es el mismo día."""
    interpretado = entidad.get("normalizedValue") or {}
    d = interpretado.get("dateValue") or interpretado.get("datetimeValue") or {}
    return (int(d["day"]), int(d["month"]), int(d["year"])) if d.get("year") and d.get("month") and d.get("day") else None


def _fecha(entidad: Entidad, valor: str) -> tuple[int, int, int] | None:
    """`(día, mes, año)` si el valor es una fecha completa: la que interpretó Google o, en un campo de texto, la que se lee en él."""
    if dada := fecha_de_google(entidad):
        return dada
    v = _sin_acentos(valor)
    if m := re.fullmatch(r"(\d{1,2})\s*(?:de\s+)?([a-z]{3,10})\.?\s*(?:del?\s+)?(\d{4})", v):
        mes = next((i for i, nombre in enumerate(_MESES, start=1) if nombre.startswith(m.group(2)) or (m.group(2) == "setiembre" and i == 9)), None)
        return (int(m.group(1)), mes, int(m.group(3))) if mes else None
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", v):
        return int(m.group(3)), int(m.group(2)), int(m.group(1))
    if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", v):
        return int(m.group(1)), int(m.group(2)), int(m.group(3))
    return None


def _de_otra_manera(texto: str, plano: str, de_donde: list[int], entidad: Entidad, valor: str) -> list[Aparicion]:
    """Las apariciones de un número o una fecha que el documento escribe distinto. Vacío si el valor no es ninguna de las dos cosas."""

    def busca(patron: str, vale: Callable[[str, int, int], bool] = _entero) -> list[Aparicion]:
        tramos = [(de_donde[m.start()], de_donde[m.end() - 1] + 1) for m in re.finditer(patron, plano)]
        return [(t,) for t in tramos if _entero(texto, *t) and vale(texto, *t)]

    fecha = _fecha(entidad, valor)
    if fecha and 1 <= fecha[0] <= 31 and 1 <= fecha[1] <= 12:
        d, m, a = fecha
        dia = rf"(?:0?{d}|{_patron_en_letra(d)}{'|primero|1[oº]' if d == 1 else ''})"
        mes = rf"(?:{_MESES[m - 1]}|{_MESES[m - 1][:3]}\.?{'|setiembre' if m == 9 else ''})"
        anio = rf"(?:{a}|{_patron_en_letra(a)})"
        for patron in (
            rf"{dia}(?:dias?)?(?:delmesde|del?|[-/.,])?{mes}(?:delanode|delano|del?|[-/.,])*{anio}",
            rf"0?{d}[-/.]?0?{m}[-/.]?(?:{a}|{a % 100:02d})",
            rf"{a}[-/.]?0?{m}[-/.]?0?{d}",
        ):
            if tramos := busca(patron):
                return tramos
        return []
    numero = _RE_NUMERO.match(valor)
    if not numero:
        return []
    digitos, decimales = numero.group(1).replace(",", ""), numero.group(2) or ""
    if len(digitos) > 1 and digitos.startswith("0"):
        return []  # un folio o un código, no una cantidad: «0181» solo vale tal cual
    n, redondo = int(digitos), not decimales.strip(".0")
    colas = [decimales, *(["", ".00", ".0"] if redondo else [decimales.rstrip("0"), f"{decimales.rstrip('0')}0"])]
    for cola in dict.fromkeys(colas):
        for forma in (f"{n:,}{cola}", f"{n}{cola}"):
            if tramos := busca(rf"\$?{re.escape(forma)}"):
                return tramos
    if not decimales and (tramos := busca(rf"0+{n}")):
        return tramos  # «0181» en un campo de número llega como 181
    # «uno» no se busca con letra: «un» y «una» están en todas partes.
    return busca(_patron_en_letra(n), _suelto_en_letra) if redondo and 2 <= n < 1_000_000_000 else []


def _con_cifras(impreso: str) -> bool:
    """¿Ese número o esa fecha está escrito con cifras y no con letra? El mes con su nombre no cuenta: «18 de septiembre de 2024» va con cifras."""
    palabras = re.findall(r"[^\W\d_]+", _sin_acentos(impreso))
    return any(c.isdigit() for c in impreso) and all(p in ("de", "del", "dia", "dias", "mes", "ano", "setiembre") or any(m.startswith(p) and len(p) > 2 for m in _MESES) for p in palabras)


# ── A pedazos y en otro orden ─────────────────────────────────────────────────


def _corte(texto: str, fin: int, ini: int) -> bool:
    """¿Un valor pudo partirse ahí? Donde termina un pedazo se acaba el renglón, o donde empieza el otro empieza uno. Sin eso, «Juan López, María
    Pérez» diría que ahí está «Juan Pérez»."""
    return texto[fin:].lstrip(" \t,;.")[:1] in ("", "\n") or texto[:ini].rstrip(" \t")[-1:] in ("", "\n")


def _a_pedazos(texto: str, plano: str, de_donde: list[int], valor: str) -> list[Aparicion]:
    """El valor partido en pocos pedazos, todos impresos, en orden y cerca uno del otro. Cada pedazo es lo más largo que se pueda."""
    palabras = [p for v in valor.split() if (p := _plano(f"{v} ")[0])]
    if not 2 <= len(palabras) <= PALABRAS_DE_UN_TEXTO:
        return []
    intentos = 0

    def sigue(k: int, desde: int, fin_previo: int, quedan: int) -> Aparicion | None:
        nonlocal intentos
        for hasta in range(len(palabras), k, -1):
            pedazo = "".join(palabras[k:hasta])
            for donde, ini, fin in _lugares(texto, plano, de_donde, pedazo, desde, desde + HUECO + len(pedazo)):
                intentos += 1
                if intentos > MAX_INTENTOS:
                    return None
                if not _corte(texto, fin_previo, ini):
                    continue
                if hasta == len(palabras):
                    return ((ini, fin),)
                if quedan > 1 and (resto := sigue(hasta, donde + len(pedazo), fin, quedan - 1)):
                    return ((ini, fin), *resto)
        return None

    for hasta in range(len(palabras) - 1, 0, -1):
        pedazo = "".join(palabras[:hasta])
        hallados = [
            ((ini, fin), *resto)
            for donde, ini, fin in islice(_lugares(texto, plano, de_donde, pedazo), MAX_LUGARES)
            if (resto := sigue(hasta, donde + len(pedazo), fin, MAX_PEDAZOS - 1))
        ]
        if hallados:
            return hallados
    return []


def _en_otro_orden(texto: str, plano: str, de_donde: list[int], valor: str) -> list[Aparicion]:
    """Las palabras del valor en otro orden, una detrás de otra: entre ellas solo cabe un rótulo de los que parten un nombre. Con cualquier otra
    palabra en medio podrían ser de dos personas."""
    palabras = [p for p, _ in map(_plano, valor.split()) if p]
    if not 2 <= len(palabras) <= MAX_REVUELTAS or any(c.isdigit() for p in palabras for c in p):
        return []
    faltan = Counter(palabras)
    vistas = sorted((donde, ini, fin, p) for p in faltan for donde, ini, fin in _lugares(texto, plano, de_donde, p))
    hallados: list[Aparicion] = []
    for i in range(len(vistas) - len(palabras) + 1):
        grupo = vistas[i : i + len(palabras)]
        juntas = all(_ROTULOS.issuperset(re.findall(r"\w+", _sin_acentos(texto[a[2] : b[1]]))) for a, b in pairwise(grupo))
        if juntas and Counter(g[3] for g in grupo) == faltan:
            hallados.append(tuple((ini, fin) for _, ini, fin, _ in grupo))
    return hallados


# ── Lo que solo se parece ─────────────────────────────────────────────────────


def _parecido(plano: str, buscado: str) -> tuple[int, int, int] | None:
    """El pedazo de `plano` que más se parece a `buscado`: `(cuántas letras cambian, principio, fin)`. Es la distancia de edición de siempre, con
    el principio y el final libres (el valor puede estar en cualquier parte del texto)."""
    if not plano or not buscado:
        return None
    previa: list[tuple[int, int]] = [(0, j) for j in range(len(plano) + 1)]
    for i, b in enumerate(buscado, start=1):
        actual = [(i, 0)]
        for j, p in enumerate(plano, start=1):
            diagonal, arriba, izquierda = previa[j - 1], previa[j], actual[j - 1]
            mejor = (diagonal[0] + (p != b), diagonal[1])
            if arriba[0] + 1 < mejor[0]:
                mejor = (arriba[0] + 1, arriba[1])
            if izquierda[0] + 1 < mejor[0]:
                mejor = (izquierda[0] + 1, izquierda[1])
            actual.append(mejor)
        previa = actual
    fin = min(range(len(previa)), key=lambda j: previa[j][0])
    cambios, ini = previa[fin]
    return (cambios, ini, fin) if fin > ini else None


def _punta(plano: str, pedazo: str, desde: int = 0) -> tuple[int, int] | None:
    """Dónde está `pedazo` en `plano`, si se parece lo bastante. Con `t` letras distintas como mucho, de `t + 1` trozos del valor al menos uno
    está intacto: se comparan solo los lugares donde aparece alguno, y no la página entera (una página densa tardaba medio segundo por valor)."""
    t = max(1, int(len(pedazo) * TOLERANCIA))
    trozo = len(pedazo) // (t + 1)
    lugares: list[int] = []
    for k in range(t + 1):
        semilla, donde = pedazo[k * trozo : (k + 1) * trozo], desde - 1
        while (donde := plano.find(semilla, donde + 1)) >= 0 and len(lugares) < MAX_LUGARES:
            lugares.append(donde - k * trozo)
    mejor: tuple[int, int, int] | None = None
    visto = -1
    for lugar in sorted(set(lugares)):
        ini, fin = max(desde, lugar - t), min(len(plano), lugar + len(pedazo) + t)
        if ini <= visto:
            continue  # ya se miró desde aquí con la semilla anterior
        r = _parecido(plano[ini:fin], pedazo)
        if r and r[0] <= t and (mejor is None or r[0] < mejor[0]):
            mejor, visto = (r[0], ini + r[1], ini + r[2]), ini
    return (mejor[1], mejor[2]) if mejor else None


def _aproximado(texto: str, plano: str, de_donde: list[int], buscado: str) -> list[Aparicion]:
    """El tramo más parecido, si se parece lo bastante. Un valor largo se busca por sus dos puntas."""
    if len(buscado) < MIN_PARA_PARECIDO:
        return []
    if len(buscado) <= 2 * LARGO_DE_PUNTA:
        p = _punta(plano, buscado)
        a, b = p if p else (0, 0)
    else:
        principio = _punta(plano, buscado[:LARGO_DE_PUNTA])
        final = _punta(plano, buscado[-LARGO_DE_PUNTA:], principio[0]) if principio else None
        a, b = (principio[0], final[1]) if principio and final else (0, 0)
    if b <= a:
        return []
    ini, fin = de_donde[a], de_donde[b - 1] + 1
    # Se entrega lo impreso: el tramo se completa hasta donde empieza y termina la palabra o el número, o quedaría un pedazo.
    while _pegados(texto, ini):
        ini -= 1
    while _pegados(texto, fin):
        fin += 1
    # Y tiene que medir más o menos lo mismo: si no, se completó con una palabra ajena, o las dos puntas eran de dos textos distintos.
    return [((ini, fin),)] if abs(len(_plano(texto[ini:fin])[0]) - len(buscado)) <= max(1, 2 * TOLERANCIA * len(buscado)) else []


def _solo_letras(texto: str) -> str:
    return "".join(c for c in _plano(texto)[0] if c.isalnum())


def _mismas_letras(a: str, b: str) -> bool:
    """¿Lo único que cambia son los signos? «S.A de C.V.» y «S.A. de C.V.» son el mismo valor."""
    return _solo_letras(a) == _solo_letras(b)


# ── Lo que trae cada dato y cada hoja ─────────────────────────────────────────


def _segmentos(layout: dict[str, Any]) -> list[tuple[int, int]]:
    return [(int(s.get("startIndex", 0)), int(s.get("endIndex", 0))) for s in (layout.get("textAnchor") or {}).get("textSegments") or []]


def pagina_de(entidad: Entidad) -> int:
    """El índice de su página dentro de `document.pages` (Google omite `page` cuando es la primera)."""
    refs = (entidad.get("pageAnchor") or {}).get("pageRefs") or []
    return int(refs[0].get("page", 0) or 0) if refs else 0


def _es_casilla(e: Entidad) -> bool:
    return "booleanValue" in (e.get("normalizedValue") or {})


def _sin_lugar(e: Entidad) -> bool:
    """¿Es un dato con texto que llegó sin decir de dónde se leyó? Una casilla no se busca por su texto."""
    valor = e.get("mentionText")
    return isinstance(valor, str) and bool(valor.strip()) and not _segmentos(e) and not _es_casilla(e)


def _es_su_rotulo(e: Entidad) -> bool:
    """¿El valor es el nombre de su propio campo? «Cláusula 8 exclusiones» en `clausula_8_exclusiones`, «Firma del beneficiario» en
    `firma_del_beneficiario`: el modelo devolvió el título en vez de lo que dice, y con 100 de confianza."""
    return _solo_letras(e["mentionText"]) == _solo_letras(e.get("type", ""))


def _sin_recuadro(e: Entidad) -> None:
    """Le quita el cuadrito estimado, que señalaría otra cosa. La página sí se queda."""
    for r in (e.get("pageAnchor") or {}).get("pageRefs") or []:
        r.pop("boundingPoly", None)


def _esquinas(vertices: list[dict[str, float]]) -> Esquinas:
    xs, ys = [float(v.get("x", 0.0)) for v in vertices], [float(v.get("y", 0.0)) for v in vertices]
    return min(xs), min(ys), max(xs), max(ys)


def _en_la_hoja(n: int, esquinas: Esquinas) -> dict[str, Any]:
    """El `pageAnchor` de un rectángulo en la página `n`, como lo escribe Google."""
    x0, y0, x1, y1 = esquinas
    vertices = [{"x": x0, "y": y0}, {"x": x1, "y": y0}, {"x": x1, "y": y1}, {"x": x0, "y": y1}]
    return {"pageRefs": [{**({"page": str(n)} if n else {}), "boundingPoly": {"normalizedVertices": vertices}}]}


def _palabras(pagina: dict[str, Any]) -> list[Palabra]:
    """Las palabras de la página en el orden del texto, cada una con su lugar en la hoja (o las líneas, si la página no trae palabras)."""
    for granularidad in ("tokens", "lines"):
        palabras = sorted(
            (ini, fin, _esquinas(vertices))
            for nodo in pagina.get(granularidad) or []
            if (vertices := ((nodo.get("layout") or {}).get("boundingPoly") or {}).get("normalizedVertices"))
            for ini, fin in _segmentos(nodo["layout"])
        )
        if palabras:
            return palabras
    return []


def _recuadro(palabras: list[Palabra], aparicion: Aparicion) -> Esquinas | None:
    """El rectángulo que envuelve las palabras de esa aparición. Nada, si ninguna es de esta página."""
    cajas: list[Esquinas] = []
    for ini, fin in aparicion:
        # Desde la palabra donde empieza (la última que no empieza después) hasta la que ya empieza donde el valor terminó.
        desde, hasta = max(0, bisect_left(palabras, (ini + 1,)) - 1), bisect_left(palabras, (fin,))
        cajas.extend(caja for _, termina, caja in palabras[desde:hasta] if termina > ini)
    if not cajas:
        return None
    izquierdas, arribas, derechas, abajos = zip(*cajas)
    return min(izquierdas), min(arribas), max(derechas), max(abajos)


def menciones(documento: dict[str, Any], textos: list[str]) -> list[tuple[int, int]]:
    """Dónde está escrito alguno de esos textos en todo el documento: `(principio, fin)`, sin fijarse en mayúsculas, acentos, signos ni renglones."""
    texto = documento.get("text") or ""
    plano, de_donde = _plano(texto)
    # Sin signos: «Ma. del Carmen» y «MA DEL CARMEN» son la misma persona.
    letras = [k for k, c in enumerate(plano) if c.isalnum()]
    solo_letras, origen = "".join(plano[k] for k in letras), [de_donde[k] for k in letras]
    return [(ini, fin) for buscado in textos for _, ini, fin in _lugares(texto, solo_letras, origen, buscado)]


# ── Cuál de las apariciones es la suya ────────────────────────────────────────


@lru_cache(maxsize=2048)
def _raices(nombre: str) -> tuple[tuple[str, float], ...]:
    """Las palabras del nombre de un campo, por su raíz («apoder» sirve para apoderado y apoderada), y cuánto dice cada una."""
    palabras = [p for p in re.split(r"[^a-z0-9]+", _sin_acentos(nombre)) if p and p not in _VACIAS]
    return tuple((p[:6], 0.4 if p in _COMUNES else 1.0) for p in dict.fromkeys(palabras))


def _repartir(pedidos: list[tuple[int, list[tuple[Aparicion, float]]]], usadas: set[Aparicion]) -> dict[int, Aparicion]:
    """De cada pedido `(cuál es, [(aparición, puntos)])` de un MISMO valor, la aparición que le toca. Escoge primero el campo que más perdería si le
    ganan la suya; en un empate, los campos en su orden y las apariciones en el de lectura («Querétaro, Querétaro» es la ciudad y luego el estado).
    Una aparición ya dada (`usadas`, que se va llenando) no se repite mientras al campo le quede una libre."""
    dado: dict[int, Aparicion] = {}
    faltan = {k: apariciones for k, apariciones in pedidos if apariciones}
    while faltan:
        opciones: dict[int, tuple[float, Aparicion]] = {}
        for k, apariciones in faltan.items():
            quedan = [(t, p) for t, p in apariciones if t not in usadas] or apariciones
            puntos = sorted((p for _, p in quedan), reverse=True)
            ventaja = puntos[0] - puntos[1] if len(puntos) > 1 else 99.0
            opciones[k] = ventaja, min(t for t, p in quedan if p >= puntos[0] - EMPATE)
        tope = max(v for v, _ in opciones.values()) - EMPATE
        k = min(k for k, (v, _) in opciones.items() if v >= tope)
        dado[k] = opciones[k][1]
        usadas.add(dado[k])
        del faltan[k]
    return dado


def _por_valor(datos: list[Entidad]) -> list[list[int]]:
    """Los que dicen lo mismo, juntos: solo ellos se disputan una aparición."""
    iguales: dict[str, list[int]] = {}
    for k, e in enumerate(datos):
        iguales.setdefault(_plano(e["mentionText"])[0], []).append(k)
    return list(iguales.values())


class _Regla:
    """Mide qué tan lejos está un dato de otro, en letras. Los que están a la misma altura de la hoja están juntos aunque el texto los traiga
    separados (una tabla leída por columnas), y los del renglón de arriba no, aunque en el texto queden pegados."""

    def __init__(self, paginas: list[list[Palabra]]) -> None:
        self._inicios: list[int] = []
        self._renglones: list[float] = []
        alturas: list[tuple[int, float]] = []
        for n, palabras in enumerate(paginas):
            alto = median(y1 - y0 for _, _, (_, y0, _, y1) in palabras) if palabras else 0
            if alto > 0:
                alturas.extend((ini, n * 1000 + (y0 + y1) / 2 / alto) for ini, _, (_, y0, _, y1) in palabras)
        for ini, renglon in sorted(alturas):
            self._inicios.append(ini)
            self._renglones.append(renglon)

    def entre(self, a: int, b: int) -> float:
        """La distancia entre dos letras del documento."""
        letras = abs(a - b)
        i, j = bisect_right(self._inicios, a) - 1, bisect_right(self._inicios, b) - 1
        if min(i, j) < 0:
            return letras
        return LETRAS_POR_RENGLON * abs(self._renglones[i] - self._renglones[j]) + min(LETRAS_POR_RENGLON / 2, letras / 10)

    def hasta(self, zona: list[int], a: Aparicion) -> float:
        """La distancia de esa aparición al más cercano de esos lugares."""
        return min((self.entre(d, a[0][0]) for d in zona), default=LEJOS)

    def zona(self, columnas: list[list[Aparicion]]) -> list[int]:
        """Dónde está una fila: donde están sus datos que solo aparecen una vez. Si todos se repiten, donde quedan más juntos (y entre dos filas
        iguales, la primera que siga libre)."""
        if (unicos := _unicos(columnas)) or not columnas:
            return unicos
        centro = min(columnas, key=len)[:MAX_LUGARES]
        return [min((a[0][0] for a in centro), key=lambda d: round(sum(min(self.entre(d, a[0][0]) for a in otra) for otra in columnas), 1))]


def _unicos(columnas: list[list[Aparicion]]) -> list[int]:
    """Los lugares de los datos de una fila que solo aparecen una vez."""
    return [c[0][0][0] for c in columnas if len(c) == 1]


# ── El documento que se completa ──────────────────────────────────────────────


class _Hallado(NamedTuple):
    """Dónde aparece un valor, si se entrega como está impreso, y entre qué letras del documento se buscó."""

    apariciones: list[Aparicion]
    impreso: bool
    inicio: int
    fin: int


class _Lectura:
    """Un documento que devolvió Google, mientras se les pone su lugar a sus datos."""

    def __init__(self, documento: dict[str, Any], de_lista: Container[str]) -> None:
        self.texto: str = documento.get("text") or ""
        self.entidades: list[Entidad] = documento.get("entities") or []
        self.paginas: list[dict[str, Any]] = documento.get("pages") or []
        self.palabras = [_palabras(p) for p in self.paginas]
        self.de_lista = de_lista
        self.cuenta = {"ubicadas": 0, "parecidas": 0, "sin_ubicar": 0, "de_filas": 0}
        self._planos: dict[int, tuple[int, int, str, list[int]]] = {}
        self._buscados: dict[tuple, tuple[list[Aparicion], bool]] = {}
        self._alrededor: dict[tuple[int, int, int, int], tuple[str, str]] = {}

    def plano(self, n: int) -> tuple[int, int, str, list[int]]:
        """`(dónde empieza, dónde termina, su texto plano, de dónde salió cada letra)` de la página `n`; con -1, del documento entero."""
        if n not in self._planos:
            tramos = _segmentos(self.paginas[n].get("layout") or {}) if 0 <= n < len(self.paginas) else []
            ini, fin = (min(a for a, _ in tramos), max(b for _, b in tramos)) if tramos else (0, len(self.texto))
            self._planos[n] = (ini, fin, *_plano(self.texto[ini:fin], ini))
        return self._planos[n]

    def buscar(self, n: int, e: Entidad) -> tuple[list[Aparicion], bool]:
        """Dónde está el valor de ese dato en la página `n`, y si se entrega como está impreso. Lo mismo no se busca dos veces: en una tabla los
        valores se repiten («0.00», «Monterrey»)."""
        texto, valor = self.texto, e["mentionText"]
        llave = (n, valor, _fecha(e, valor))
        if llave not in self._buscados:
            _, _, plano, de_donde = self.plano(n)
            if hallados := _exactos(texto, plano, de_donde, _plano(valor)[0]):
                self._buscados[llave] = hallados, False
            elif hallados := _de_otra_manera(texto, plano, de_donde, e, valor):
                self._buscados[llave] = hallados, _con_cifras(texto[hallados[0][0][0] : hallados[0][0][1]])
            else:
                self._buscados[llave] = _a_pedazos(texto, plano, de_donde, valor) or _en_otro_orden(texto, plano, de_donde, valor), False
        return self._buscados[llave]

    def ubicar(self, e: Entidad, campo: str) -> _Hallado:
        """Limpia el valor y dice dónde aparece. Lo que no aparece, o aparece distinto, queda marcado en duda."""
        e["mentionText"] = limpiar_valor(e["mentionText"])
        n = pagina_de(e)
        inicio, fin, plano, de_donde = self.plano(n)
        if campo in self.de_lista:
            hallados = _exactos(self.texto, plano, de_donde, _plano(e["mentionText"])[0])
            self.cuenta["ubicadas"] += bool(hallados)
            if not hallados:
                _sin_recuadro(e)
            return _Hallado(hallados, False, inicio, fin)
        if _es_su_rotulo(e):
            e[EN_DUDA] = True
        # Primero en su página; si el valor cruza a la siguiente (o la página no era esa), en todo el documento, lo más cerca de ella.
        hallados, impreso = self.buscar(n, e)
        if not hallados and len(self.paginas) > 1:
            hallados, impreso = self.buscar(-1, e)
            if hallados:
                hallados = [min(hallados, key=lambda a: max(inicio - a[-1][1], a[0][0] - fin, 0))]
                inicio, fin = self.plano(-1)[:2]
        como = "ubicadas"
        if not hallados:
            hallados, impreso, como = _aproximado(self.texto, plano, de_donde, _plano(e["mentionText"])[0]), True, "parecidas"
            if not hallados:
                _sin_recuadro(e)
                como = "sin_ubicar"
            if not hallados or not _mismas_letras(e["mentionText"], self.texto[hallados[0][0][0] : hallados[0][0][1]]):
                e[EN_DUDA] = True
        self.cuenta[como] += 1
        return _Hallado(hallados, impreso, inicio, fin)

    def poner(self, e: Entidad, aparicion: Aparicion, impreso: bool) -> None:
        """Le pone al dato su tramo y su recuadro."""
        contenido = " ".join(self.texto[ini:fin] for ini, fin in aparicion)
        e["textAnchor"] = {"textSegments": [{"startIndex": str(ini), "endIndex": str(fin)} for ini, fin in aparicion], "content": contenido}
        if impreso:
            e["mentionText"] = limpiar_valor(" ".join(contenido.split()))
        # Casi siempre está en la página que dijo Google: se empieza por ella.
        for p in sorted(range(len(self.paginas)), key=lambda p, n=pagina_de(e): p != n):
            if esquinas := _recuadro(self.palabras[p], aparicion):
                e["pageAnchor"] = _en_la_hoja(p, esquinas)
                break

    def cercania(self, a: Aparicion, campo: str, h: _Hallado) -> float:
        """Qué tanto se habla de ese campo alrededor de esa aparición: cuántas palabras de su nombre hay cerca y, entre dos iguales, cuál más cerca."""
        empieza, termina = a[0][0], a[-1][1]
        zona = max(h.inicio, empieza - ANTES), empieza, termina, min(h.fin, termina + DESPUES)
        if zona not in self._alrededor:
            self._alrededor[zona] = _sin_acentos(self.texto[slice(*zona[:2])]), _sin_acentos(self.texto[slice(*zona[2:])])
        previo, siguiente = self._alrededor[zona]
        puntos = 0.0
        for raiz, peso in _raices(campo):
            donde = max((m.start() for m in re.finditer(rf"\b{re.escape(raiz)}", previo)), default=-1)
            if donde >= 0:
                puntos += peso * (1.0 - 0.5 * (len(previo) - donde) / ANTES)
            elif re.search(rf"\b{re.escape(raiz)}", siguiente):
                puntos += peso * 0.25
        return puntos

    def casillas(self) -> None:
        """Una casilla no se busca por su texto: todas dicen «☑». Pero en ellas el cuadrito que estima el modelo sí es bueno: a menos de 0.02 de la hoja
        está la marca de verdad (medido: 36 de 37). Se le pone el lugar de esa marca; si ya es de otra casilla, o no hay ninguna, se queda sin
        lugar."""
        casillas = [e for entidad in self.entidades for e in (entidad.get("properties") or [entidad]) if _es_casilla(e) and not _segmentos(e)]
        pares = []
        for k, e in enumerate(casillas):
            n, vertices = pagina_de(e), (((e.get("pageAnchor") or {}).get("pageRefs") or [{}])[0].get("boundingPoly") or {}).get("normalizedVertices")
            if not vertices or n >= len(self.paginas):
                continue
            x0, y0, x1, y1 = _esquinas(vertices)
            signos = _MARCADA if e["normalizedValue"]["booleanValue"] else _VACIA
            for ini, fin, esquinas in self.palabras[n]:
                if signos & set(self.texto[ini:fin]):
                    lejos = abs(esquinas[0] + esquinas[2] - x0 - x1) / 2 + abs(esquinas[1] + esquinas[3] - y0 - y1) / 2
                    if lejos <= CERCA_DE_LA_MARCA:
                        pares.append((round(lejos, 4), k, (ini, fin), n, esquinas))
        lugar: dict[int, tuple[tuple[int, int], int, Esquinas]] = {}
        dadas: set[tuple[int, int]] = set()
        for _, k, tramo, n, esquinas in sorted(pares):
            if k not in lugar and tramo not in dadas:
                lugar[k] = tramo, n, esquinas
                dadas.add(tramo)
        for k, e in enumerate(casillas):
            if k in lugar:
                (ini, fin), n, esquinas = lugar[k]
                e["textAnchor"] = {"textSegments": [{"startIndex": str(ini), "endIndex": str(fin)}], "content": self.texto[ini:fin]}
                e["pageAnchor"] = _en_la_hoja(n, esquinas)
            else:
                _sin_recuadro(e)
        self.cuenta["ubicadas"] += len(lugar)

    def sueltos(self) -> set[Aparicion]:
        """Los campos que no son de un grupo. Devuelve las apariciones que se llevaron."""
        datos = [e for e in self.entidades if not e.get("properties") and _sin_lugar(e)]
        donde = [self.ubicar(e, e.get("type", "")) for e in datos]
        usadas: set[Aparicion] = set()
        for iguales in _por_valor(datos):
            pedidos = []
            for k in iguales:
                h = donde[k]
                pedidos.append((k, [(a, self.cercania(a, datos[k].get("type", ""), h) if len(h.apariciones) > 1 else 9.0) for a in h.apariciones]))
            for k, aparicion in _repartir(pedidos, usadas).items():
                self.poner(datos[k], aparicion, donde[k].impreso)
        return usadas

    def filas(self, filas: list[Entidad], regla: _Regla, de_sueltos: set[Aparicion]) -> None:
        """Los datos de las filas de un grupo. Los de una fila están juntos: de uno que se repite en la hoja («Monterrey», en cada socio; «0.00», en
        cada partida) le toca el que está con los demás de su fila, y no el que ya se llevó la fila de arriba. Una fila con datos en dos hojas son dos
        pedazos, cada uno en su lugar."""
        por_hoja: dict[tuple[int, int], list[Entidad]] = {}
        for f, fila in enumerate(filas):
            for h in fila["properties"]:
                if _sin_lugar(h):
                    por_hoja.setdefault((f, pagina_de(h)), []).append(h)
        pedazos = list(por_hoja.values())
        self.cuenta["de_filas"] += sum(map(len, pedazos))
        donde = [[self.ubicar(h, f"{filas[0].get('type', '')}.{h.get('type', '')}") for h in datos] for datos in pedazos]
        valores = [[_plano(h["mentionText"])[0] for h in datos] for datos in pedazos]
        usadas: set[Aparicion] = set()

        def libres(f: int) -> list[list[Aparicion]]:
            """Por cada dato del pedazo, las apariciones que no son de otra fila ni de un campo suelto (o todas, si no queda ninguna)."""
            return [[a for a in h.apariciones if a not in usadas and a not in de_sueltos] or h.apariciones for h in donde[f] if h.apariciones]

        zonas = [_unicos(libres(f)) for f in range(len(pedazos))]
        for f, datos in enumerate(pedazos):
            zonas[f] = zonas[f] or regla.zona(libres(f))
            ocupado: list[tuple[int, int]] = []
            # Primero los que solo pueden estar en un lugar: los demás se acomodan alrededor.
            for iguales in sorted(_por_valor(datos), key=lambda ks: len(donde[f][ks[0]].apariciones)):
                # Las filas vecinas que traen ese mismo valor son las que se lo pueden disputar.
                vecinas = [g for g in range(max(0, f - 2), min(len(pedazos), f + 3)) if g != f and valores[f][iguales[0]] in valores[g]]
                ajenas = [d for g in vecinas for d in zonas[g]]
                pedidos = []
                for k in iguales:
                    puntos = []
                    for _, d, a in sorted((a in usadas, regla.hasta(zonas[f], a), a) for a in donde[f][k].apariciones)[:MAX_CERCANAS]:
                        de_la_fila = 3.0 * (d <= regla.hasta(ajenas, a)) + 2.0 * max(0.0, 1 - d / JUNTOS)
                        dentro_de_otro = any(ini < b and desde < fin for ini, fin in a for desde, b in ocupado)
                        puntos.append((a, self.cercania(a, datos[k].get("type", ""), donde[f][k]) + de_la_fila - dentro_de_otro))
                    pedidos.append((k, puntos))
                for k, aparicion in _repartir(pedidos, usadas).items():
                    self.poner(datos[k], aparicion, donde[f][k].impreso)
                    ocupado.extend(aparicion)


def anclar(documento: dict[str, Any], de_lista: Container[str] = ()) -> dict[str, int]:
    """Completa, EN el documento que devolvió Google, los datos que llegaron sin su lugar: los campos sueltos, las casillas y los datos de cada fila.
    Devuelve cuántos se ubicaron (`ubicadas`), cuántos solo por parecido (`parecidas`), cuántos no aparecen (`sin_ubicar`) y cuántos eran de una fila
    (`de_filas`).

    `de_lista` son los campos cuyo valor sale de una lista cerrada (`tipo_comprobante`, `domicilio.tipo`): el modelo escoge uno («Telefonía») y puede
    no estar impreso con esas palabras. Si está, se le pone su lugar; si no, no queda en duda."""
    lectura = _Lectura(documento, de_lista)
    if not lectura.texto.strip():
        return lectura.cuenta  # sin texto no hay contra qué comparar: no se pone nada en duda
    lectura.casillas()
    usadas = lectura.sueltos()
    grupos: dict[str, list[Entidad]] = {}
    for e in lectura.entidades:
        if e.get("properties"):
            grupos.setdefault(e.get("type", ""), []).append(e)
    regla = _Regla(lectura.palabras if grupos else [])
    for filas in grupos.values():
        lectura.filas(filas, regla, usadas)
    return lectura.cuenta

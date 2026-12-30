"""El ANTECEDENTE de una escritura no es la propia escritura (NEX-690).

Por qué existe. A un campo de antecedentes («Antecedentes escritura constitutiva») le toca el número de OTRO instrumento. Si el documento no lo trae, el
extractor a veces entrega el del propio documento: un poder que cierra diciendo «el cual se refiere a la Escritura Pública número 450 …, relativa a la
compulsa y el cotejo de los documentos con los que se acredita la existencia … de la sociedad» salía con 450 de antecedente. Que pase o no depende de la
descripción que se le haya puesto al campo, así que aquí se revisa después de leer, sin depender de ella: si lo que cita es el número del propio
instrumento, el campo queda vacío.

Cómo se sabe cuál es el número del propio instrumento, en este orden:
  1. el rótulo de la primera hoja, si es un renglón que no dice nada más: «ESCRITURA PÚBLICA NÚMERO 450»;
  2. si no hay rótulo así, el campo del tipo que lo pide (`numero_escritura`, `numero_acta`, `instrumento_numero`…).
Sin ninguno de los dos no se quita nada.

Qué se revisa: los campos (sueltos, de lista, y las tablas o grupos) cuyo NOMBRE dice «antecedente» o «antecedentes».

Qué NO se quita: un antecedente que cite algún otro instrumento, aunque también mencione el propio; ni uno donde el número coincide pero es de otra cosa
(la notaría, el día, el libro).

Módulo PURO: se prueba con `verificar_antecedentes.py`.
"""

from __future__ import annotations

import re
from typing import Any

from servicios.anclas import _MESES, en_letra
from servicios.bloques import es_campo, texto_plano

#: Las palabras con que se nombra un instrumento, sin acentos y en minúsculas.
_INSTRUMENTO = r"(?:escritura|instrumento|acta|testimonio|poliza)"
_NUMERO = r"(\d{1,3}(?:[,. ]\d{3})+|\d+)(?![\d/])"
_SENAL = r"(?:numero|num\.?|nro\.?|no\.?|n[°ºo]\.?|#)"

#: Un renglón que solo dice qué instrumento es: «ESCRITURA PÚBLICA NÚMERO 450», «--- INSTRUMENTO NO. 12,345 ---».
_ROTULO = re.compile(rf"^[\W_]*{_INSTRUMENTO}(?:\s+(?:publica|publico|notarial))*\s*{_SENAL}?\s*:?\s*{_NUMERO}[\W_]*$")
#: Cómo cita un texto a un instrumento: la palabra y su número, casi juntos («escritura pública número 1,234», «instrumento 45,678»).
_CITA = re.compile(rf"\b{_INSTRUMENTO}\b(?:\s+(?:publica|publico|notarial|constitutiva|constitutivo))*\s*{_SENAL}?\s*:?\s*{_NUMERO}")
#: Un valor que EMPIEZA con el número («450, cuatrocientos cincuenta, de fecha…»; «No. 450»).
_AL_PRINCIPIO = re.compile(rf"^\W*{_SENAL}?\s*:?\s*{_NUMERO}(.*)$", re.DOTALL)
#: Lo que sigue a un número que es de una fecha: «15 de marzo de 2024», «15 (quince) días del mes», «15-03-2024».
_SIGUE_FECHA = re.compile(rf"^\s*(?:[-/.]\s*\d|(?:\(?\w+\)?\s+)?(?:dias?\b|de\s+(?:{'|'.join(_MESES)})\b))")

_DE_ANTECEDENTE = frozenset({"antecedente", "antecedentes"})
_DE_INSTRUMENTO = frozenset({"escritura", "instrumento", "acta", "testimonio", "poliza"})
_DE_NUMERO = frozenset({"numero", "num", "nro", "no"})
#: Con alguna de estas, el número es de otra cosa o de otro instrumento.
_DE_OTRA_COSA = _DE_ANTECEDENTE | {
    "constitutiva", "constitutivo", "constitucion", "anterior", "previa", "previo", "original", "origen", "poder", "registro", "inscripcion", "folio", "libro", "volumen", "tomo",
    "notaria", "notario", "paginas", "hojas", "fojas", "anexos", "acciones",
}  # fmt: skip


def _palabras(nombre: str) -> set[str]:
    return set(re.split(r"[_\-\s]+", nombre.lower()))


def _entero(texto: str) -> int:
    return int(re.sub(r"\D", "", texto))


def _de_rotulo(primera_hoja: list[str]) -> int | None:
    for renglon in primera_hoja:
        if m := _ROTULO.match(texto_plano({"value_normalized": renglon})):
            return _entero(m.group(1))
    return None


def _de_campo(datos: dict[str, Any]) -> int | None:
    """El número del instrumento según el campo del tipo que lo pide. Si dos campos dicen números distintos, no se sabe."""
    numeros: set[int] = set()
    for nombre, valor in datos.items():
        palabras = _palabras(nombre)
        if es_campo(valor) and palabras & _DE_INSTRUMENTO and palabras & _DE_NUMERO and not palabras & _DE_OTRA_COSA:
            if m := _AL_PRINCIPIO.match(texto_plano(valor)) or _CITA.search(texto_plano(valor)):
                numeros.add(_entero(m.group(1)))
    return numeros.pop() if len(numeros) == 1 else None


def _es_el_propio(campo: dict[str, Any], propio: int) -> bool:
    """¿Lo que dice este valor es el número del propio instrumento, y ningún otro?"""
    texto = texto_plano(campo)
    if citados := [_entero(m.group(1)) for m in _CITA.finditer(texto)]:
        return set(citados) == {propio}
    if (m := _AL_PRINCIPIO.match(texto)) and not _SIGUE_FECHA.match(m.group(2)):
        return _entero(m.group(1)) == propio
    return re.sub(r"^\W*(?:numero\s+)?|\W+$", "", texto) == en_letra(propio)


def _fila_es_la_propia(fila: dict[str, Any], propio: int) -> bool:
    """En una tabla de antecedentes manda la columna del número: «Número», «Número de escritura»."""
    for nombre, valor in fila.items():
        palabras = _palabras(nombre)
        if es_campo(valor) and palabras & (_DE_NUMERO | _DE_INSTRUMENTO) and not palabras & (_DE_OTRA_COSA - _DE_ANTECEDENTE - {"constitutiva", "constitutivo"}):
            return _es_el_propio(valor, propio)
    return False


def _limpiar(datos: dict[str, Any], propio: int) -> tuple[dict[str, Any], int]:
    salida: dict[str, Any] = {}
    quitados = 0
    for nombre, valor in datos.items():
        if _palabras(nombre) & _DE_ANTECEDENTE:
            elementos = valor if isinstance(valor, list) else [valor]
            quedan = [e for e in elementos if not (isinstance(e, dict) and (_es_el_propio(e, propio) if es_campo(e) else _fila_es_la_propia(e, propio)))]
            quitados += len(elementos) - len(quedan)
            if quedan:
                salida[nombre] = quedan if isinstance(valor, list) else valor
        elif isinstance(valor, list) and any(isinstance(e, dict) and not es_campo(e) for e in valor):
            filas = [_limpiar(e, propio) if isinstance(e, dict) and not es_campo(e) else (e, 0) for e in valor]
            quitados += sum(n for _, n in filas)
            salida[nombre] = [f for f, _ in filas if f]
        elif isinstance(valor, dict) and not es_campo(valor):
            grupo, n = _limpiar(valor, propio)
            quitados += n
            if grupo or not valor:
                salida[nombre] = grupo
        else:
            salida[nombre] = valor
    return salida, quitados


def quitar_el_propio(datos: dict[str, Any], capa_ocr: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """`datos` sin los antecedentes que en realidad son el propio instrumento, y cuántos eran. No modifica lo que recibe."""
    bloques = capa_ocr.get("bloques") or []
    primera = min((b["page_number"] for b in bloques), default=1)
    propio = _de_rotulo([b.get("texto") or "" for b in bloques if b["page_number"] == primera])
    if propio is None:
        propio = _de_campo(datos)
    return _limpiar(datos, propio) if propio is not None else (datos, 0)

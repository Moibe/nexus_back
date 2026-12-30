"""En un campo de LISTA, un mismo valor aparece una sola vez (NEX-690).

Por qué existe. El extractor entrega cada APARICIÓN de un dato: un poder que dice «Poder general para actos de dominio» en la carátula y otra vez en las
cláusulas salía con dos poderes, y era uno. Aquí se deja una vez cada valor, en el lugar de su primera aparición y con la lectura más segura (su página,
su recuadro y su confianza).

Qué es «el mismo valor»: sin mirar acentos, mayúsculas, espacios ni la puntuación de las orillas; y dos fechas, si son el mismo día. Lo que difiera en
algo más se conserva: «Poder para actos de administración» y «Poder para actos de administración en materia laboral» son dos.

Qué NO se toca:
  · las listas de cantidades, importes y casillas: dos pagos de 500 son dos pagos, y quitar uno perdería un dato;
  · las filas de una tabla que tiene alguna cantidad, importe o casilla, por lo mismo. En una tabla de puro texto y fechas (los apoderados, las
    facultades) dos filas IDÉNTICAS, con las mismas columnas y los mismos valores, son una; si a una le falta una columna o difiere en algo, son dos;
  · nada, si no se pudo leer el esquema del tipo: sin él no se sabe qué es cada campo.

Módulo PURO: se prueba con `verificar_valores_repetidos.py`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from servicios.bloques import es_campo, texto_plano
from servicios.transformaciones import fecha_iso

_ORILLAS = re.compile(r"^[\W_]+|[\W_]+$")


def _clave(campo: dict[str, Any]) -> str:
    """Con qué se compara un valor. Vacía si no tiene letras ni números: esos no se comparan."""
    texto = texto_plano(campo)
    return fecha_iso(texto) or _ORILLAS.sub("", texto)


def _clave_de_fila(fila: Any) -> Any:
    """Con qué se compara una fila de una tabla: sus columnas y el valor de cada una. `None` si alguna no se puede comparar."""
    if not isinstance(fila, dict) or not fila:
        return None
    claves = {columna: _clave(v) if es_campo(v) else "" for columna, v in fila.items()}
    return frozenset(claves.items()) if all(claves.values()) else None


def _confianza(elemento: dict[str, Any]) -> float:
    """La de un campo; la de una fila, el promedio de sus columnas."""
    if not es_campo(elemento):
        return sum(_confianza(v) for v in elemento.values()) / len(elemento)
    c = elemento.get("confianza")
    return float(c) if isinstance(c, (int, float)) else -1.0


def _sin_repetir(elementos: list[Any], clave_de: Callable[[Any], Any]) -> list[Any]:
    salida: list[Any] = []
    donde: dict[Any, int] = {}
    for elemento in elementos:
        clave = clave_de(elemento)
        if clave and clave in donde:
            i = donde[clave]
            if _confianza(elemento) > _confianza(salida[i]):
                salida[i] = elemento
            continue
        if clave:
            donde[clave] = len(salida)
        salida.append(elemento)
    return salida


def quitar_repetidos(datos: dict[str, Any], estructura: dict[str, dict] | None) -> dict[str, Any]:
    """`datos` con cada valor una sola vez en sus campos de lista. `estructura` es la de `esquema.estructura_desde_esquema`. No modifica lo que recibe."""
    salida = dict(datos)
    for nombre, definicion in (estructura or {}).items():
        valor = salida.get(nombre)
        hijos = definicion.get("hijos")
        if hijos:
            if isinstance(valor, list):
                filas = [quitar_repetidos(fila, hijos) if isinstance(fila, dict) else fila for fila in valor]
                salida[nombre] = _sin_repetir(filas, _clave_de_fila) if definicion.get("sin_cantidades") else filas
            elif isinstance(valor, dict):
                salida[nombre] = quitar_repetidos(valor, hijos)
        elif isinstance(valor, list) and definicion.get("multiple") and not definicion.get("cantidad"):
            salida[nombre] = _sin_repetir(valor, lambda c: _clave(c) if es_campo(c) else "")
    return salida

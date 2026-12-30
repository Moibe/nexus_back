"""En un campo de LISTA, un mismo valor aparece una sola vez (NEX-690).

Por qué existe. El extractor entrega cada APARICIÓN de un dato: un poder que dice «Poder general para actos de dominio» en la carátula y otra vez en las
cláusulas salía con dos poderes, y era uno. Aquí se deja una vez cada valor, en el lugar de su primera aparición y con la lectura más segura (su página,
su recuadro y su confianza).

Qué es «el mismo valor»: sin mirar acentos, mayúsculas, espacios ni la puntuación de las orillas; y dos fechas, si son el mismo día. Lo que difiera en
algo más se conserva: «Poder para actos de administración» y «Poder para actos de administración en materia laboral» son dos.

Qué NO se toca:
  · las listas de cantidades, importes y casillas: dos pagos de 500 son dos pagos, y quitar uno perdería un dato;
  · las filas de un grupo (una tabla): dos filas iguales son dos filas;
  · nada, si no se pudo leer el esquema del tipo: sin él no se sabe qué es cada campo.

Módulo PURO: se prueba con `verificar_valores_repetidos.py`.
"""

from __future__ import annotations

import re
from typing import Any

from servicios.bloques import es_campo, texto_plano
from servicios.transformaciones import fecha_iso

_ORILLAS = re.compile(r"^[\W_]+|[\W_]+$")


def _clave(campo: dict[str, Any]) -> str:
    """Con qué se compara un valor. Vacía si no tiene letras ni números: esos no se comparan."""
    texto = texto_plano(campo)
    return fecha_iso(texto) or _ORILLAS.sub("", texto)


def _confianza(campo: dict[str, Any]) -> float:
    c = campo.get("confianza")
    return float(c) if isinstance(c, (int, float)) else -1.0


def _sin_repetir(campos: list[Any]) -> list[Any]:
    salida: list[Any] = []
    donde: dict[str, int] = {}
    for campo in campos:
        clave = _clave(campo) if es_campo(campo) else ""
        if clave and clave in donde:
            i = donde[clave]
            if _confianza(campo) > _confianza(salida[i]):
                salida[i] = campo
            continue
        if clave:
            donde[clave] = len(salida)
        salida.append(campo)
    return salida


def quitar_repetidos(datos: dict[str, Any], estructura: dict[str, dict] | None) -> dict[str, Any]:
    """`datos` con cada valor una sola vez en sus campos de lista. `estructura` es la de `esquema.estructura_desde_esquema`. No modifica lo que recibe."""
    salida = dict(datos)
    for nombre, definicion in (estructura or {}).items():
        valor = salida.get(nombre)
        hijos = definicion.get("hijos")
        if hijos:
            if isinstance(valor, list):
                salida[nombre] = [quitar_repetidos(fila, hijos) if isinstance(fila, dict) else fila for fila in valor]
            elif isinstance(valor, dict):
                salida[nombre] = quitar_repetidos(valor, hijos)
        elif isinstance(valor, list) and definicion.get("multiple") and not definicion.get("cantidad"):
            salida[nombre] = _sin_repetir(valor)
    return salida

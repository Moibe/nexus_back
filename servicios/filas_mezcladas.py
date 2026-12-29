"""Filas mezcladas al pasar de página: devolverle a cada persona los datos que Document AI le puso a otra (2026-12-29).

Por qué existe. Con `method: DERIVE` (ver `esquema.METODO_DEDUCIR`) el modelo lee hoja por hoja, y después Google pega la PRIMERA fila de una hoja
con la ÚLTIMA de la anterior cuando no se contradicen. Si una fila se cortó en el borde, está bien. Pero si eran de dos personas, las mezcla, con 100
de confianza. Medido en dos actas:

  - la hoja 1 termina con los generales de Teresa, y la 2 empieza con «Ramiro suscribe 100 acciones; Teresa suscribe 20»: a Teresa le puso las 100
    acciones de Ramiro, y las 20 de ella quedaron en una fila sin nombre;
  - la hoja 8 termina con «3. Carlos, 25 acciones» y a media descripción de María («casada, ocupación ⏎»), y la 9 empieza con «Ingeniera mecánica,
    domicilio…»: la ocupación y el domicilio de María quedaron en la fila de Carlos.

Un dato que falta se nota y se captura; uno cambiado de persona, no. En el texto sí consta de quién es cada dato: de la ÚLTIMA PERSONA NOMBRADA
antes de él.

LA REGLA. Solo se revisan los datos que Google juntó sin que constara de quién son: los que están en otra hoja que el nombre de su fila, y los de una
fila sin nombre. Para esos se busca, hacia atrás en el texto, el último nombre de los que hay en el grupo:

  1. si es el de su propia fila, está bien pegado: no se toca;
  2. si es el de otra, se mudan a la fila de esa persona. Un valor leído con muy poca confianza (la palabra «ocupación» en vez de la ocupación, que
     es lo que quedó de este lado del corte) le deja su lugar al bueno;
  3. si esa persona ya tiene otro valor para ese dato, o los datos apuntan a personas distintas, o no hay ningún nombre cerca, no se decide: se
     quedan donde estaban y se marcan EN DUDA para que los vea alguien. Una fila sin nombre se queda como llegó: sin nombre ya se nota.

Un grupo donde nada identifica al registro (las partidas de una factura) no se toca: ahí la fila que se junta en el borde es la que se cortó.

Corre después de `anclas.anclar`, que les pone su lugar en el texto a los datos, y antes de `filas_partidas`, que une las filas que traen el mismo
nombre. Quien la llama (`ia._anclar`) lo hace solo si las filas llegaron sin ese lugar, que es como las entrega `DERIVE`: las de un tipo que se
sigue pidiendo con `EXTRACT` se quedan como venían.

Módulo puro: ni red ni base de datos (`verificar_filas_mezcladas.py`).
"""

import re
from bisect import bisect_left
from typing import Any

from servicios import anclas
from servicios.filas_partidas import comparable, identifica

#: Cuántas letras puede haber entre el nombre de una persona y un dato suyo: lo que ocupan sus generales completos (origen, nacimiento, estado
#: civil, ocupación, domicilio, RFC, CURP, identificación). Más lejos, el nombre ya no dice nada.
ALCANCE = 800
#: Un valor leído con menos confianza que esto no contradice a otro: le deja su lugar.
POCA_CONFIANZA = 0.5
#: Un nombre con menos letras que esto está en cualquier parte del texto.
MIN_DE_UN_NOMBRE = 5
#: Un nombre repartido en columnas («Juan», «Pérez», «Gómez») se busca junto, en los dos órdenes en que se imprime.
_APELLIDOS = ("apellido", "apellidos", "paterno", "materno")

Entidad = dict[str, Any]


def _palabras(campo: str) -> list[str]:
    return re.split(r"[^a-z0-9]+", campo.lower())


def _texto(hija: Entidad) -> str:
    return comparable({"value_raw": hija.get("mentionText")})


def _persona(fila: Entidad) -> tuple[str, ...]:
    """Por quién se reconoce la fila: su nombre (o razón social), como se puede encontrar escrito; o su RFC o su CURP si no trae nombre. Vacío si
    la fila no dice de quién es."""
    dicen = [h for h in fila["properties"] if identifica(h.get("type", "")) and _texto(h)]
    nombres = [h for h in dicen if not {"rfc", "curp"} & set(_palabras(h["type"]))]
    if not nombres:
        return (_texto(dicen[0]),) if dicen else ()
    apellidos = [h for h in fila["properties"] if set(_APELLIDOS) & set(_palabras(h.get("type", ""))) and h not in nombres and _texto(h)]
    # Paterno antes que materno: Google los entrega en orden alfabético.
    apellidos.sort(key=lambda h: "materno" in _palabras(h["type"]))
    nombre, resto = _texto(nombres[0]), "".join(_texto(h) for h in apellidos)
    return (nombre + resto, resto + nombre) if resto else (nombre,)


def _principio(hija: Entidad) -> int | None:
    """En qué letra del documento empieza el dato, si se le encontró su lugar."""
    segmentos = (hija.get("textAnchor") or {}).get("textSegments") or []
    return int(segmentos[0].get("startIndex", 0)) if segmentos else None


def _confianza(hija: Entidad) -> float:
    """La del extractor, de 0 a 1. Un valor en duda (no está en el documento, o es el nombre de su propio campo) no vale nada."""
    c = hija.get("confidence")
    return float(c) if isinstance(c, (int, float)) and not hija.get(anclas.EN_DUDA) else 0.0


def _caben(fila: Entidad, datos: list[Entidad], sin_nombre: bool) -> bool:
    """¿Caben esos datos en la fila? No, si ya tiene un valor distinto para alguno y los dos se leyeron bien. Si vienen de una fila sin nombre, tampoco
    si ya tiene el mismo: puede ser otra persona, de la que no se leyó el nombre, con las mismas acciones."""
    tiene = {h["type"]: h for h in fila["properties"]}
    return all(
        d["type"] not in tiene
        or min(_confianza(tiene[d["type"]]), _confianza(d)) < POCA_CONFIANZA
        or (not sin_nombre and _texto(tiene[d["type"]]) == _texto(d))
        for d in datos
    )


def _mudar(datos: list[Entidad], de: Entidad, a: Entidad) -> None:
    """Pasa esos datos de una fila a otra. De uno que ya estaba en la de destino se queda el leído con más confianza."""
    ids = {id(d) for d in datos}
    de["properties"] = [h for h in de["properties"] if id(h) not in ids]
    for d in datos:
        previo = next((h for h in a["properties"] if h["type"] == d["type"]), None)
        if previo is None:
            a["properties"].append(d)
        elif _confianza(d) > _confianza(previo):
            a["properties"][a["properties"].index(previo)] = d


def _reacomodar_grupo(filas: list[Entidad], documento: dict[str, Any]) -> dict[str, int]:
    cuenta = {"movidos": 0, "en_duda": 0}
    personas = [_persona(f) for f in filas]
    menciones = {(ini, fin, p[0]) for p in personas if p for ini, fin in anclas.menciones(documento, [f for f in p if len(f) >= MIN_DE_UN_NOMBRE])}
    # Los demás nombres del documento (el notario, el comisario) también cuentan: lo que se dice después de ellos no es de alguien del grupo.
    otros = [_texto(e) for e in documento["entities"] if not e.get("properties") and identifica(e.get("type", ""))]
    lugares = {(ini, fin) for ini, fin, _ in menciones}
    menciones |= {(ini, fin, "") for ini, fin in anclas.menciones(documento, [o for o in otros if len(o) >= MIN_DE_UN_NOMBRE]) if (ini, fin) not in lugares}
    menciones = sorted(menciones)
    principios = [ini for ini, _, _ in menciones]
    nombrados = {quien for _, _, quien in menciones}
    # Si a alguien no se le encontró escrito en el texto, sus datos parecerían del nombre de antes: no se muda nada.
    confiable = all(not p or p[0] in nombrados for p in personas)

    def dueno(dato: Entidad) -> str | None:
        """La última persona del grupo nombrada antes de ese dato."""
        ini = _principio(dato)
        k = bisect_left(principios, ini) - 1 if ini is not None else -1
        return menciones[k][2] if k >= 0 and ini - menciones[k][1] <= ALCANCE else None

    def sin_dueno(i: int) -> list[list[Entidad]]:
        """Los datos de esa fila que Google juntó sin que conste que son suyos: los de cada hoja donde no está su nombre."""
        por_hoja: dict[int, list[Entidad]] = {}
        for h in filas[i]["properties"]:
            por_hoja.setdefault(anclas.pagina_de(h), []).append(h)
        return [datos for datos in por_hoja.values() if not any(identifica(h["type"]) for h in datos)]

    # Mudar unos puede hacerles lugar a otros (a Teresa le caben sus 20 acciones cuando se van las 100 de Ramiro): se repite mientras algo se mueva.
    se_movio = True
    while se_movio:
        se_movio = False
        dudosos: list[Entidad] = []
        for i in range(len(filas)):
            for datos in sin_dueno(i):
                duenos = {dueno(d) for d in datos if _principio(d) is not None}
                quien = duenos.pop() if len(duenos) == 1 and confiable else None
                if quien and personas[i] and quien == personas[i][0]:
                    continue
                destino = next((f for p, f in zip(personas, filas) if quien and p and p[0] == quien and _caben(f, datos, not personas[i])), None)
                if destino:
                    _mudar(datos, filas[i], destino)
                    cuenta["movidos"] += len(datos)
                    se_movio = True
                elif personas[i]:
                    dudosos.extend(datos)
    for d in dudosos:
        d[anclas.EN_DUDA] = True
    cuenta["en_duda"] = len(dudosos)
    return cuenta


def reacomodar(documento: dict[str, Any]) -> dict[str, int]:
    """Devuelve a su persona, EN el documento, los datos que quedaron en la fila de otra. Dice cuántos se mudaron (`movidos`) y cuántos se marcaron
    por no poder decidir (`en_duda`)."""
    cuenta = {"movidos": 0, "en_duda": 0}
    grupos: dict[str, list[Entidad]] = {}
    for e in documento.get("entities") or []:
        if e.get("properties"):
            grupos.setdefault(e.get("type", ""), []).append(e)
    for filas in grupos.values():
        # Con una sola fila no hay con quién confundirse, y sin nombres no hay de quién decir que es cada dato.
        if len(filas) < 2 or not any(identifica(h.get("type", "")) for f in filas for h in f["properties"]):
            continue
        for k, n in _reacomodar_grupo(filas, documento).items():
            cuenta[k] += n
    if cuenta["movidos"]:
        documento["entities"][:] = [e for e in documento["entities"] if "properties" not in e or e["properties"]]
    return cuenta

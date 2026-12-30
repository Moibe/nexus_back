"""Registro de los PROCESOS de cada organización (el motor de reglas) — registro PROVISIONAL.

## Qué es un proceso

Un proceso es un conjunto de reglas y corre sobre un EXPEDIENTE (un conjunto de documentos). Se arma en un lienzo: los tipos
documentales de la organización son sus entradas (nodos de tipo `tipo-documental`: lo que se dibuja ahí es la declaración de qué documentos
necesita el proceso del expediente), las reglas son operadores (nodos de tipo
`operador`: igual (con su casilla `ignorarEscritura`, NEX-579, que solo se guarda si está activada), distinto, contiene, parecido (con su `minimo`, en %), mayor, mayor_igual, menor, menor_igual, entre (el único con TRES entradas:
valor, desde y hasta; su tercera muestra va en `c`); numeros_tolerancia (NEX-648, 2026-12-10), que pasa si el valor (`a`) se aleja de la referencia (`b`),
como máximo, su `tolerancia` en porcentaje de la referencia (de 0 a 100 con dos decimales; 0 si no trae: el mismo número); antiguedad (una fecha contra hoy, con su `maximo` y su `unidad`: dias, meses o anios); dias_entre (NEX-645, 2026-12-10), que
entrega los días que hay de una fecha (`a`, «Desde») a otra (`b`, «Hasta»): un número, para compararlo después; fechas_tolerancia (NEX-646, 2026-12-10), que pasa si
dos fechas (`a` y `b`) coinciden o se llevan, como máximo, los días de su `tolerancia` (0 si no trae: el mismo día); sumar, restar, multiplicar, dividir y
porcentaje (NEX-647, 2026-12-10), las CUENTAS: operan dos números (`a` y `b`; en porcentaje, `a` es el porcentaje y `b` el valor del que se saca) y entregan
un número, para compararlo después o encadenarlo a otra cuenta; cantidad, suma, alguno, todos y unicos, que trabajan con LISTAS; fila_coincide (NEX-651,
2026-12-10), que recibe las FILAS de un grupo que se repite (`a`) y pasa si alguna trae el valor de `b` en su columna `columnaB` y, si tiene cable en
`c` (opcional), también ese valor en su columna `columnaC`, en la misma fila (con la casilla `ignorarEscritura`, como «igual»); existe, que
pregunta si el expediente trae un documento; tiene_valor (NEX-643, 2026-12-08), que pasa si el dato que le llega viene lleno; clabe (NEX-649, 2026-12-10), que pasa si
el texto que le llega (`a`) es una CLABE de 18 dígitos con su dígito verificador correcto (no guarda nada propio); y, o, no, implica),
un `constante` es un valor fijo que se escribe en el lienzo (por ejemplo el «2» de «más de 2 socios») y los cables llevan un campo,
el documento entero (el punto `@documento` de un tipo, solo para `existe`), un valor fijo o el resultado de una regla a la entrada
de un operador. Para «existe», la muestra `a` es el ejemplo elegido (`si` o `no`).

Desde el 2026-11-03 el lienzo tiene dos nodos FINALES, los que dicen qué entrega el proceso al terminar (Moibe: un valor final «es aquel que ya
no se compara más y que pertenecerá a un listado de valores finales de la corrida»): `valor-final` (un dato que entra a esa lista con su
`nombre`; recibe un campo, una lista, un valor fijo, un número calculado o el pasa / no pasa de una regla) y `resultado-final` (la palabra con
la que termina el proceso: recibe una regla y guarda tres textos libres, `si`, `no` y `sin`, para cuando la regla pasa, no pasa o no se puede
evaluar por falta de datos; «Aprobado», «Certificado»…). Desde el 2026-12-10 (NEX-650 «BS-25») puede traer una cuarta, `alerta`, para cuando la
regla pasa pero la que llega a su segunda entrada («Alerta», el punto `alerta`) no; solo la traen los que la usan. Un proceso tiene a lo más UN `resultado-final`. Ninguno de los dos entrega nada a otro
nodo: solo reciben cable. Desde el 2026-12-14 (HU 7 de HITL, NEX-624) el Resultado puede marcar salidas que «Requieren decisión humana»: `decidir`, la
lista de casos marcados (`si`, `no`, `sin`, `alerta`). Una ejecución que termina en una de ellas deja el expediente «Por decidir» (ver
`servicios/ejecuciones.py`). Solo la traen los que marcan algo: un Resultado sin marcas se guarda igual que antes.

Guardado, un proceso es su `nombre`, su `descripcion` y el dibujo: `nodos` y `aristas`. Es lo mismo que maneja el lienzo del
front, así que el back lo trata como una caja y NO interpreta las reglas: no sabe qué es «igual» ni qué campo es de qué tipo
(eso vive en el front, en `reglas.ts`, hasta que haya un motor que corra los procesos de verdad). Lo que SÍ comprueba es que el
dibujo esté entero: ids de nodos únicos, cables que unen nodos que existen, números donde van números, y un tope de tamaño. Con una
excepción desde el 2026-12-17 (NEX-663): «Alguna fila coincide» se guarda solo si está bien conectada y sus columnas son del grupo que
recibe, como exige el lienzo (ver el bloque «“Alguna fila coincide” bien conectada»).

Lo demás que mande el cliente dentro de `datos` (la vista del lienzo, y desde el 2026-10-29 `activo`, que la lista de procesos del front usa
para marcar un proceso activo o inactivo; ausente = activo) se conserva tal cual: el back no lo interpreta. El front DEPENDE de eso, y
`verificar_procesos.py` lo vigila.

## Lo que pone el servidor y el cliente no puede escribir

`revision`, `creadoPor`, `creadoEn`, `modificadoPor`, `modificadoEn` y `tenant`. Se guardan junto al proceso, nunca dentro de `datos`.

## Revisión (dos personas editando lo mismo)

Igual que en `servicios/tipos_documentales.py`: cada proceso lleva un número de `revision`; para guardar hay que decir sobre cuál se
editó, y si en el ínterin otra persona lo guardó es un 409 con la revisión vigente: NO se pisa nada en silencio. `0` = «es nuevo».

## Ids

Los inventa el cliente (`proceso-` + 32 hexadecimales) y el servidor exige que no se repitan en NINGUNA organización: un id que ya
existe en OTRA se contesta igual que uno repetido en la propia, sin nombrar de quién es.

## Sobre qué expedientes corre: sobre cualquiera (Moibe, 2026-11-05)

Entre el 2026-10-29 y el 2026-11-05 un proceso se LIGABA a un tipo de expediente virtual (`datos.tipoExpedienteVirtualId`) y corría sobre los
expedientes virtuales de ese tipo. Moibe quitó los expedientes virtuales («ahora podremos meter el expediente completo a la ejecución de un
proceso»): un proceso ya no se limita a nada y corre sobre CUALQUIER expediente de su organización, tomando
del expediente completo los documentos de los tipos documentales que dibuja en su lienzo (`servicios/ejecuciones.py`).

Por eso `datos.tipoExpedienteVirtualId` ya no existe: si un cliente viejo todavía lo manda, el servidor lo IGNORA (no lo guarda ni falla) y las
lecturas jamás lo traen, ni de los procesos que lo traían guardado en el almacén. La columna `processes.virtualCaseTypePublicId` de la `0005` la
borra la migración `0012`; este módulo ya no la lee ni la escribe.

## Cómo se guarda

En `nexus.processes` (migración `0005`, `servicios/procesos_sql.py`). Este módulo valida; aquel guarda. Hasta el 2026-11-11, donde no
había base, iban a un JSONL de solo agregar; ese camino ya no existe.
"""

import json
import logging
import math
import re

from servicios import metadatos_archivo, procesos_sql, tipos_documentales
from servicios.tipos_documentales_comun import campos_como_los_lee_la_pantalla

logger = logging.getLogger(__name__)

_RE_ID = re.compile(r"^proceso-[a-z0-9-]{6,58}$")

#: Los tipos de nodo que existen en el lienzo.
TIPOS_DE_NODO = ("tipo-documental", "operador", "constante", "valor-final", "resultado-final", "consulta")

#: De qué clase es el valor de un nodo `constante`: las cuatro familias que el lienzo sabe comparar.
FAMILIAS = ("texto", "numero", "fecha", "booleano")

#: Las tres palabras con las que puede terminar un proceso (nodo `resultado-final`): cuando la condición que le llega se cumple (`si`), no se
#: cumple (`no`) o no se puede evaluar por falta de datos (`sin`). Son texto libre de la organización («Aprobado», «Certificado»…).
CASOS_DEL_RESULTADO = ("si", "no", "sin")
#: Desde el 2026-12-10 (NEX-650 «BS-25») un cuarto caso, OPCIONAL: `alerta`, cuando la condición se cumple pero la regla que llega a la entrada
#: «Alerta» del Resultado no se cumple (o le faltan datos). Su palabra solo la traen los procesos que la usan.
CASO_ALERTA = "alerta"
#: HU 7 de HITL (NEX-624): los casos que una salida marcada «Requiere decisión humana» puede ser (`decidir` del nodo Resultado).
CASOS_DECIDIBLES = (*CASOS_DEL_RESULTADO, CASO_ALERTA)

#: Topes. Un proceso normal tiene unas decenas de nodos; esto es para que un cliente descontrolado no llene el disco.
MAX_NODOS = 300
#: El nombre con el que un `valor-final` entra a la lista de valores finales de una corrida, y cada una de las tres palabras del resultado.
MAX_NOMBRE_FINAL = 80
#: El nombre propio de una regla (NEX-613, 2026-11-26): opcional; sin él, la regla se llama por su operador y su número («Igual a #2»).
MAX_NOMBRE_REGLA = 80
MAX_TEXTO_RESULTADO = 60
MAX_ARISTAS = 600
MAX_TEXTO = 500
#: El valor de ejemplo de una LISTA son varios renglones (uno por elemento), así que cabe mucho más que un valor suelto.
MAX_MUESTRA = 5000
TOPE_BYTES = 1_000_000
#: El parecido mínimo (en %) de «Parecido a» cuando el nodo no trae otro. El mismo valor por defecto que pone el lienzo.
MINIMO_PARECIDO = 90
#: Los operadores con una TERCERA entrada, cuya muestra va en `c` (2026-11-10: «Entre» = valor, desde y hasta). Solo ellos la guardan; los demás
#: siguen guardándose con `a` y `b`, como el lienzo (`usaTerceraEntrada` en reglas.ts del front).
OPERADORES_CON_TERCERA_ENTRADA = frozenset({"entre", "fila_coincide"})
#: Los operadores con la casilla «Ignorar mayúsculas, acentos, guiones y espacios» (`ignorarEscritura`): «Igual a» (NEX-579) y «Alguna fila coincide»
#: (NEX-651), que compara cada valor con su columna como lo haría «Igual a».
OPERADORES_CON_IGNORAR_ESCRITURA = frozenset({"igual", "fila_coincide"})
#: «Alguna fila coincide» (NEX-651 «BS-26», 2026-12-10): el nombre de la columna del grupo con que se compara cada valor (`columnaB` para «Valor»,
#: `columnaC` para «Y también»). Es el nombre del subcampo como está en la biblioteca; se guarda solo si se eligió.
MAX_COLUMNA = 200
#: Sus entradas (el `targetHandle` de un cable) y cómo se llaman en el lienzo (NEX-663).
ENTRADAS_DE_FILA_COINCIDE = {"a": "Filas", "b": "Valor", "c": "Y también"}
#: Los operadores que entregan un pasa / no pasa, que no le sirve a una entrada que pide un valor; los demás (Cantidad, Suma, las cuentas…) entregan un
#: número. El catálogo es del front (`OPERADORES` en reglas.ts): uno que falte aquí se deja pasar.
OPERADORES_DE_VEREDICTO = frozenset(
    "igual distinto contiene parecido mayor mayor_igual menor menor_igual entre numeros_tolerancia antiguedad fechas_tolerancia "
    "alguno fila_coincide todos unicos existe tiene_valor clabe y o no implica".split()
)
#: Los puntos por los que sale algo de un nodo (el `sourceHandle` de un cable): el valor de un valor fijo o de una consulta, lo que da una regla y el
#: documento entero de un tipo. De un tipo documental sale además cada campo, por su nombre, y los metadatos del archivo (`metadatos_archivo.SALIDAS`).
SALIDA_VALOR = "valor"
SALIDA_RESULTADO = "resultado"
SALIDA_DOCUMENTO = "@documento"
#: «Antigüedad contra hoy» (2026-11-10): pasa si la fecha tiene como máximo `maximo` días, meses o años (`unidad`) contados hasta hoy. Sin ellos, 3
#: meses, como el lienzo (`MAXIMO_ANTIGUEDAD` y `UNIDAD_ANTIGUEDAD` en reglas.ts). La fecha de «hoy» con que se prueba en el lienzo NO se guarda: una
#: ejecución usa la del día en que corre.
MAXIMO_ANTIGUEDAD = 3
TOPE_MAXIMO_ANTIGUEDAD = 9999
UNIDAD_ANTIGUEDAD = "meses"
UNIDADES_DE_TIEMPO = ("dias", "meses", "anios")
#: «Fechas con tolerancia» (NEX-646 «BS-21», 2026-12-10): pasa si las dos fechas coinciden o se llevan, como máximo, `tolerancia` días, sin importar
#: cuál va primero. Sin ella, 0 (el mismo día, lo más estricto), como el lienzo (`TOLERANCIA_FECHAS` y `TOPE_TOLERANCIA_FECHAS` en reglas.ts).
TOLERANCIA_FECHAS = 0
TOPE_TOLERANCIA_FECHAS = 9999
#: «Números con tolerancia» (NEX-648 «BS-23», 2026-12-10): pasa si el valor se aleja de la referencia, como máximo, `tolerancia` % de la referencia (con
#: 5, de 95 a 105 contra 100). Un porcentaje de 0 a 100 con dos decimales como mucho; sin él, 0 (el mismo número), como el lienzo (`TOLERANCIA_NUMEROS`
#: y `TOPE_TOLERANCIA_NUMEROS` en reglas.ts).
TOLERANCIA_NUMEROS = 0
TOPE_TOLERANCIA_NUMEROS = 100

#: Lo que NO se acepta dentro de `datos`: lo pone el servidor.
_RESERVADAS = frozenset({"revision", "creadoPor", "creadoEn", "modificadoPor", "modificadoEn", "tenant", "meta"})

#: Lo que un cliente viejo todavía puede mandar dentro de `datos` y el servidor DESCARTA sin fallar: ni se guarda ni se devuelve. Hoy, la liga con un tipo
#: de expediente virtual (Moibe, 2026-11-05: se quitaron los expedientes virtuales; un proceso ya no se limita a ningún tipo).
_DESCARTADAS = frozenset({"tipoExpedienteVirtualId"})

#: «Consultar API» (2026-12-04, Moibe: «haz que el motor de reglas pueda consultar un conector»): un nodo que llama a una operación de un conector de la
#: organización con los valores que le llegan por sus entradas (una por parámetro, `p:<nombre>`) y entrega UN dato de la respuesta (`campo`: una ruta
#: con puntos, `$estatus` = el código HTTP), de la clase `familia`, para compararlo como un campo. Del conector y la operación se guarda una FOTO
#: (nombres y parámetros) para que el lienzo se lea aunque el conector cambie o se borre. Topes:
_RE_CONECTOR = re.compile(r"^conector-[0-9a-f]{32}$")
MAX_PARAMETROS_CONSULTA = 50
MAX_CAMPO_CONSULTA = 300


class ProcesoInvalido(ValueError):
    """Lo que llegó no es un proceso guardable."""


class NoEncontrado(LookupError):
    """No hay tal proceso EN ESA organización (o no existe: no se distingue)."""


class NombreRepetido(Exception):
    """Ya hay OTRO proceso con ese nombre en la organización (sin distinguir mayúsculas ni espacios de más)."""


def clave_de_nombre(nombre: str) -> str:
    """Con qué se compara un nombre para saber si choca con otro: sin espacios de más y sin distinguir mayúsculas."""
    return " ".join(str(nombre).split()).casefold()


def exigir_nombre_libre(nombre: str, otros: list[str]) -> None:
    """`NombreRepetido` si alguno de los nombres de `otros` (los demás procesos de la organización) es ése."""
    clave = clave_de_nombre(nombre)
    if any(clave_de_nombre(o) == clave for o in otros):
        raise NombreRepetido()


class Conflicto(Exception):
    """Alguien lo guardó antes: `revision_actual` es la vigente, o `None` si el id ya es de otro."""

    def __init__(self, revision_actual: int | None):
        super().__init__("conflicto de revisión")
        self.revision_actual = revision_actual


def _texto(valor: object, que: str, maximo: int = MAX_TEXTO, obligatorio: bool = True) -> str:
    if not isinstance(valor, str) or (obligatorio and not valor.strip()) or len(valor) > maximo:
        raise ProcesoInvalido(f"{que} no es válido.")
    return valor


def _numero(valor: object, que: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor) or abs(valor) > 1_000_000:
        raise ProcesoInvalido(f"{que} no es válido.")
    return valor


def _valor_fijo(valor: object) -> str:
    """El valor de un valor fijo se guarda como texto, como lo escribe el lienzo («true», «150000», «2026-01-31»). NEX-641 «BS-16» (reporte de
    Alexis, 2026-12-07): por API llegaba `true` sin comillas y respondía «Un valor fijo no es válido». Un sí/no o un número de JSON se guarda como su
    texto («true» / «false», «150000», «0.5»); cualquier otra cosa se rechaza diciendo el formato."""
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, (int, float)) and math.isfinite(valor):
        return str(int(valor)) if float(valor).is_integer() and abs(valor) < 1e15 else repr(float(valor))
    if not isinstance(valor, str):
        raise ProcesoInvalido('El valor de un valor fijo va como texto (por ejemplo "true", "150000" o "2026-01-31").')
    if len(valor) > MAX_TEXTO:
        raise ProcesoInvalido(f"El valor de un valor fijo no puede pasar de {MAX_TEXTO} caracteres.")
    return valor


def _nodo(n: object) -> dict:
    if not isinstance(n, dict):
        raise ProcesoInvalido("Un nodo del proceso no es válido.")
    nodo_id = _texto(n.get("id"), "El identificador de un nodo", 100)
    if n.get("type") not in TIPOS_DE_NODO:
        raise ProcesoInvalido("Un nodo del proceso es de un tipo que no existe.")
    posicion = n.get("position")
    if not isinstance(posicion, dict):
        raise ProcesoInvalido("A un nodo del proceso le falta su posición.")
    datos = n.get("data")
    if not isinstance(datos, dict):
        raise ProcesoInvalido("A un nodo del proceso le faltan sus datos.")
    limpio_datos: dict = {}
    if n["type"] == "tipo-documental":
        limpio_datos["tipoId"] = _texto(datos.get("tipoId"), "El tipo documental de un nodo", 100)
        # La versión del tipo con la que se armó (o se confirmó por última vez) el proceso. Opcional: los procesos de antes no la traen.
        version = datos.get("version")
        if version is not None:
            if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= 100_000:
                raise ProcesoInvalido("La versión de un tipo documental no es válida.")
            limpio_datos["version"] = version
    elif n["type"] == "constante":
        if datos.get("familia") not in FAMILIAS:
            raise ProcesoInvalido("La clase de un valor fijo no es válida.")
        limpio_datos["familia"] = datos["familia"]
        limpio_datos["valor"] = _valor_fijo(datos.get("valor", ""))
    elif n["type"] == "valor-final":
        # Lo que el proceso entrega al terminar, con el nombre que lleva en la lista de la corrida (vacío = el que el lienzo le da por su número) y,
        # como un operador, el valor de EJEMPLO con que se probó mientras el lienzo no corre sobre un expediente de verdad.
        limpio_datos["nombre"] = _texto(datos.get("nombre", ""), "El nombre de un valor final", MAX_NOMBRE_FINAL, obligatorio=False)
        limpio_datos["a"] = _texto(datos.get("a", ""), "Un valor de ejemplo", MAX_MUESTRA, obligatorio=False)
    elif n["type"] == "consulta":
        limpio_datos.update(_datos_de_consulta(datos))
    elif n["type"] == "resultado-final":
        for caso in CASOS_DEL_RESULTADO:
            limpio_datos[caso] = _texto(datos.get(caso), "Una palabra del resultado", MAX_TEXTO_RESULTADO)
        # NEX-650 «BS-25»: la palabra de «alerta» (la condición se cumple, pero la regla conectada a la entrada «Alerta» no). Es opcional y se guarda
        # SOLO si viene, como la manda el lienzo (cuando esa entrada tiene cable o la palabra no es la de siempre): un Resultado de antes se guarda igual.
        if "alerta" in datos:
            limpio_datos["alerta"] = _texto(datos.get("alerta"), "Una palabra del resultado", MAX_TEXTO_RESULTADO)
        # HU 7 de HITL (NEX-624): las salidas marcadas «Requiere decisión humana». Se guarda SOLO si marca alguna, en el orden de los casos y sin repetir.
        if "decidir" in datos and datos.get("decidir") is not None:
            marcadas = datos.get("decidir")
            if not isinstance(marcadas, list) or not all(isinstance(c, str) and c in CASOS_DECIDIBLES for c in marcadas):
                raise ProcesoInvalido("Las salidas que requieren decisión humana no son válidas.")
            if marcadas:
                limpio_datos["decidir"] = [c for c in CASOS_DECIDIBLES if c in marcadas]
    else:
        limpio_datos["operador"] = _texto(datos.get("operador"), "El operador de un nodo", 40)
        # NEX-613: el nombre de negocio de la regla («Vigencia de la INE»). Se guarda SOLO si tiene algo (sin espacios de más), para que una regla
        # sin nombre —y un proceso de antes— se guarde exactamente igual que antes.
        nombre_regla = " ".join(_texto(datos.get("nombre", ""), "El nombre de una regla", MAX_NOMBRE_REGLA, obligatorio=False).split())
        if nombre_regla:
            limpio_datos["nombre"] = nombre_regla
        # Los valores de ejemplo con los que se probó la regla: texto libre, pueden estar vacíos. De una lista, varios renglones.
        limpio_datos["a"] = _texto(datos.get("a", ""), "Un valor de ejemplo", MAX_MUESTRA, obligatorio=False)
        limpio_datos["b"] = _texto(datos.get("b", ""), "Un valor de ejemplo", MAX_MUESTRA, obligatorio=False)
        if limpio_datos["operador"] in OPERADORES_CON_TERCERA_ENTRADA:
            limpio_datos["c"] = _texto(datos.get("c", ""), "Un valor de ejemplo", MAX_MUESTRA, obligatorio=False)
        if limpio_datos["operador"] in OPERADORES_CON_IGNORAR_ESCRITURA:
            # «Igual a» (NEX-579, 2026-11-20) y «Alguna fila coincide» (NEX-651): la casilla «Ignorar mayúsculas, acentos, guiones y espacios». Sí o no;
            # se guarda SOLO activada, como la manda el lienzo (`serializarDibujo`), para que un «Igual a» de antes se guarde exactamente igual que antes.
            ignorar = datos.get("ignorarEscritura", False)
            if not isinstance(ignorar, bool):
                cual = "Igual a" if limpio_datos["operador"] == "igual" else "Alguna fila coincide"
                raise ProcesoInvalido(f"La casilla «Ignorar mayúsculas, acentos, guiones y espacios» de «{cual}» debe ser sí o no.")
            if ignorar:
                limpio_datos["ignorarEscritura"] = True
        if limpio_datos["operador"] == "fila_coincide":
            # «Alguna fila coincide» (NEX-651): con qué columna del grupo se compara cada valor. Sin elegir, no se guarda (la regla queda incompleta).
            for llave in ("columnaB", "columnaC"):
                # Tal cual (sin juntar espacios): es el nombre del subcampo y el lienzo lo busca exacto entre las columnas del grupo.
                columna = _texto(datos.get(llave, ""), "El nombre de la columna de «Alguna fila coincide»", MAX_COLUMNA, obligatorio=False)
                if columna.strip():
                    limpio_datos[llave] = columna
        if limpio_datos["operador"] == "parecido":
            # «Parecido a» (2026-11-10): el porcentaje mínimo de parecido para que pase. Sin él, el de siempre.
            minimo = datos.get("minimo", MINIMO_PARECIDO)
            if isinstance(minimo, bool) or not isinstance(minimo, int) or not 1 <= minimo <= 100:
                raise ProcesoInvalido("El parecido mínimo de «Parecido a» debe ser un número entero de 1 a 100.")
            limpio_datos["minimo"] = minimo
        if limpio_datos["operador"] == "antiguedad":
            maximo = datos.get("maximo", MAXIMO_ANTIGUEDAD)
            if isinstance(maximo, bool) or not isinstance(maximo, int) or not 1 <= maximo <= TOPE_MAXIMO_ANTIGUEDAD:
                raise ProcesoInvalido(f"El máximo de «Antigüedad contra hoy» debe ser un número entero de 1 a {TOPE_MAXIMO_ANTIGUEDAD}.")
            unidad = datos.get("unidad", UNIDAD_ANTIGUEDAD)
            if unidad not in UNIDADES_DE_TIEMPO:
                raise ProcesoInvalido("La unidad de «Antigüedad contra hoy» debe ser días, meses o años.")
            limpio_datos["maximo"] = maximo
            limpio_datos["unidad"] = unidad
        if limpio_datos["operador"] == "fechas_tolerancia":
            # «Fechas con tolerancia» (NEX-646): los días que pueden llevarse las dos fechas. Es parte de la regla, así que se guarda siempre (0 si no
            # trae); sin esto el servidor la descartaría, como hace con lo demás que no conoce, y la regla volvería a exigir el mismo día al reabrirla.
            tolerancia = datos.get("tolerancia", TOLERANCIA_FECHAS)
            if isinstance(tolerancia, bool) or not isinstance(tolerancia, int) or not 0 <= tolerancia <= TOPE_TOLERANCIA_FECHAS:
                raise ProcesoInvalido(f"La tolerancia de «Fechas con tolerancia» debe ser un número entero de 0 a {TOPE_TOLERANCIA_FECHAS} días.")
            limpio_datos["tolerancia"] = tolerancia
        if limpio_datos["operador"] == "numeros_tolerancia":
            # «Números con tolerancia» (NEX-648): el porcentaje de la referencia que puede alejarse el valor. Como en las fechas, se guarda siempre (0 si no
            # trae). Admite dos decimales (2.5 %); se guarda redondeado a ellos y sin «.0» de más (5, no 5.0), que es como lo escribe el lienzo.
            tolerancia = datos.get("tolerancia", TOLERANCIA_NUMEROS)
            if (
                isinstance(tolerancia, bool)
                or not isinstance(tolerancia, (int, float))
                or not math.isfinite(tolerancia)
                or not 0 <= tolerancia <= TOPE_TOLERANCIA_NUMEROS
                or abs(tolerancia * 100 - round(tolerancia * 100)) >= 1e-6
            ):
                raise ProcesoInvalido(
                    f"La tolerancia de «Números con tolerancia» debe ser un porcentaje de 0 a {TOPE_TOLERANCIA_NUMEROS}, con dos decimales como mucho."
                )
            centesimas = round(tolerancia * 100)
            limpio_datos["tolerancia"] = centesimas // 100 if centesimas % 100 == 0 else centesimas / 100
    return {
        "id": nodo_id,
        "type": n["type"],
        "position": {"x": _numero(posicion.get("x"), "La posición de un nodo"), "y": _numero(posicion.get("y"), "La posición de un nodo")},
        "data": limpio_datos,
    }


def _datos_de_consulta(datos: dict) -> dict:
    """Lo que se guarda de un nodo «Consultar API». Un nodo recién puesto todavía no tiene conector ni operación (texto vacío): se guarda igual."""
    conector_id = _texto(datos.get("conectorId", ""), "El conector de una consulta", 41, obligatorio=False)
    if conector_id and not _RE_CONECTOR.match(conector_id):
        raise ProcesoInvalido("El conector de una consulta no es válido.")
    parametros_crudos = datos.get("parametros", [])
    if not isinstance(parametros_crudos, list) or len(parametros_crudos) > MAX_PARAMETROS_CONSULTA:
        raise ProcesoInvalido("Los parámetros de una consulta no son válidos.")
    parametros = []
    for p in parametros_crudos:
        if not isinstance(p, dict) or not isinstance(p.get("requerido"), bool):
            raise ProcesoInvalido("Un parámetro de una consulta no es válido.")
        parametro = {"nombre": _texto(p.get("nombre"), "El nombre de un parámetro de una consulta", 200), "requerido": p["requerido"]}
        # NEX-680: un parámetro que pide un ARCHIVO (el de una operación POST) lo dice: a su entrada se conecta el documento entero de un tipo
        # documental, no un campo. Solo se guarda cuando lo es, así los procesos que ya existen quedan con la misma forma.
        if p.get("archivo") is True:
            parametro["archivo"] = True
        parametros.append(parametro)
    if datos.get("familia", "texto") not in FAMILIAS:
        raise ProcesoInvalido("La clase del dato de una consulta no es válida.")
    limpio = {
        "conectorId": conector_id,
        "conector": _texto(datos.get("conector", ""), "El nombre del conector de una consulta", 200, obligatorio=False),
        "operacionId": _texto(datos.get("operacionId", ""), "La operación de una consulta", 64, obligatorio=False),
        "operacion": _texto(datos.get("operacion", ""), "El nombre de la operación de una consulta", 300, obligatorio=False),
        "parametros": parametros,
        "campo": _texto(datos.get("campo", ""), "El dato de la respuesta de una consulta", MAX_CAMPO_CONSULTA, obligatorio=False),
        "familia": datos.get("familia", "texto"),
    }
    # Los valores de EJEMPLO de los parámetros que llegan de un campo (como `a` y `b` de un operador), uno por parámetro.
    for p in parametros:
        clave = f"p:{p['nombre']}"
        if clave in datos:
            limpio[clave] = _texto(datos[clave], "Un valor de ejemplo", MAX_MUESTRA, obligatorio=False)
    return limpio


def _arista(a: object) -> dict:
    if not isinstance(a, dict):
        raise ProcesoInvalido("Un cable del proceso no es válido.")
    asa = {}
    for lado in ("sourceHandle", "targetHandle"):
        valor = a.get(lado)
        asa[lado] = None if valor is None else _texto(valor, "El punto de un cable", 200, obligatorio=False)
    limpia = {
        "id": _texto(a.get("id"), "El identificador de un cable", 300),
        "source": _texto(a.get("source"), "El origen de un cable", 100),
        "target": _texto(a.get("target"), "El destino de un cable", 100),
        **asa,
    }
    return limpia


# ── «Alguna fila coincide» bien conectada (NEX-663, 2026-12-17) ──────────────────────────────────────────────────────────────────────────────
#
# El back guarda el dibujo sin interpretar las reglas: quien no deja conectar lo que no va es el lienzo (`motivoDeRechazo` en reglas.ts). Esta regla es la
# excepción. Por API se podía guardar con un grupo en «Valor», un campo suelto en «Filas» o una columna que el grupo no tiene (QA, 2026-12-15), y con el
# grupo en «Valor» la ejecución corría y respondía «No pasa» aunque el valor estuviera en las filas. Aquí se exige lo mismo que el lienzo, con dos cuidados:
#
#   · Lo que FALTA no es un error: sin cable o sin columna elegida se guarda, como siempre (Moibe, 2026-11-20: guardar aunque esté incompleto).
#   · Lo que ya estaba guardado así no impide guardar. Si un campo cambió en la biblioteca DESPUÉS de armar el proceso, el lienzo lo señala y se arregla
#     cuando se quiera; mientras, mover un nodo o desactivar el proceso desde la lista (que guarda el dibujo entero) tiene que seguir funcionando.


def _es_fila_coincide(nodo: dict) -> bool:
    return nodo["type"] == "operador" and nodo["data"].get("operador") == "fila_coincide"


def _nombre_de_regla(nodo: dict) -> str:
    """Como la llama el lienzo: su nombre propio o, sin él, «Alguna fila coincide #2»."""
    if nodo["data"].get("nombre"):
        return nodo["data"]["nombre"]
    numero = re.match(r"^operador-(\d+)$", nodo["id"])
    return f"Alguna fila coincide #{numero[1]}" if numero else "Alguna fila coincide"


def _lo_que_da_un_campo(campos: list[dict], punto: str) -> tuple[str, str, list[str]]:
    """Lo que sale por el punto `punto` de un tipo documental: su forma, cómo se dice y, si son las filas de un grupo, sus columnas. Espejo de `salidaDeCampo`
    (reglas.ts): el nombre se compara completo, sin partirlo por el punto, porque un campo puede llamarse «no. de folio»."""
    if punto == SALIDA_DOCUMENTO:
        return "documento", "un documento entero", []
    if punto in metadatos_archivo.SALIDAS:  # NEX-694: lo que el archivo dice de sí mismo entra a una regla como un valor suelto
        return "valor", metadatos_archivo.SALIDAS[punto], []
    for campo in campos:
        se_repite = campo["cardinalidad"] == "multiple"
        dato = campo
        if campo["tipoDato"] == "grupo":
            if campo["nombre"] == punto:
                if not se_repite:
                    return "grupo", f"«{punto}», un grupo que no se repite", []
                return "filas", f"el grupo «{punto}»", [s["nombre"] for s in campo["subcampos"] if s["tipoDato"]]
            dato = next((s for s in campo["subcampos"] if f"{campo['nombre']}.{s['nombre']}" == punto), None)
        elif campo["nombre"] != punto:
            dato = None
        if dato is None:
            continue
        if not dato["tipoDato"]:
            return "otro", f"«{punto}», un tipo de dato que todavía no se puede usar en una regla", []
        return ("lista", f"«{punto}», que trae varios valores", []) if se_repite else ("valor", f"«{punto}», que trae un solo valor", [])
    return "otro", f"«{punto}», un campo que su tipo documental no tiene", []


def _lo_que_llega(cable: dict, nodos: dict[str, dict], biblioteca: dict[str, list[dict]]) -> tuple[str | None, str, list[str]]:
    """Lo que trae un cable, como `_lo_que_da_un_campo`. Espejo de `fuenteDeConexion` (reglas.ts). Con un tipo documental que ya no está en la biblioteca no
    se puede saber (forma `None`): eso ya deja al proceso inactivo (`motivos_de_inactividad`) y no impide guardarlo."""
    origen, punto = nodos[cable["source"]], cable["sourceHandle"] or ""
    if origen["type"] == "tipo-documental":
        campos = biblioteca.get(origen["data"]["tipoId"])
        return (None, "", []) if campos is None else _lo_que_da_un_campo(campos, punto)
    if origen["type"] == "operador":
        suyo = SALIDA_RESULTADO
        forma, dice = ("veredicto", "el pasa / no pasa de una regla") if origen["data"].get("operador") in OPERADORES_DE_VEREDICTO else ("valor", "el número de otra regla")
    elif origen["type"] in ("constante", "consulta"):
        suyo, forma = SALIDA_VALOR, "valor"
        dice = "un valor fijo" if origen["type"] == "constante" else "el dato de una consulta"
    else:
        return "otro", "un nodo que no entrega nada", []
    return (forma, dice, []) if punto == suyo else ("otro", f"un punto que no existe («{punto}»; el de ese nodo es «{suyo}»)", [])


def _defectos_de_fila_coincide(proceso: dict, biblioteca: dict[str, list[dict]]) -> dict[tuple, str]:
    """Lo mal conectado en los «Alguna fila coincide» de un proceso, como `{qué: mensaje}`. El «qué» no lleva el id del cable (el lienzo los renumera en
    cada guardado): por él se reconoce lo que ya estaba guardado así."""
    nodos = {n["id"]: n for n in proceso["nodos"]}
    defectos: dict[tuple, str] = {}
    for nodo in proceso["nodos"]:
        if not _es_fila_coincide(nodo):
            continue
        regla = _nombre_de_regla(nodo)
        origenes: dict[str, tuple] = {}
        columnas: list[str] | None = None
        for cable in proceso["aristas"]:
            if cable["target"] != nodo["id"]:
                continue
            entrada, origen = cable["targetHandle"], (cable["source"], cable["sourceHandle"])
            que = (nodo["id"], entrada, *origen)
            rotulo = ENTRADAS_DE_FILA_COINCIDE.get(entrada)
            if rotulo is None:
                defectos[que] = f"«{regla}» no tiene una entrada «{entrada or ''}»: las suyas son «a» (Filas), «b» (Valor) y «c» (Y también)."
                continue
            if entrada in origenes:
                defectos[que] = f"«{rotulo}» de «{regla}» tiene más de un cable y recibe uno solo."
                continue
            origenes[entrada] = origen
            forma, dice, suyas = _lo_que_llega(cable, nodos, biblioteca)
            if entrada == "a":
                if forma == "filas":
                    columnas = suyas
                elif forma is not None:
                    defectos[que] = f"«{rotulo}» de «{regla}» recibe un grupo que se repite, entero, y tiene conectado {dice}."
            elif forma not in ("valor", None):
                donde = "El grupo va en «Filas»; aquí conecta" if forma == "filas" else "Conecta"
                defectos[que] = (
                    f"«{rotulo}» de «{regla}» recibe un solo valor y tiene conectado {dice}. {donde} un campo que no se repita, un valor fijo o el dato de una consulta."
                )
        if "b" in origenes and origenes["b"] == origenes.get("c"):
            defectos.setdefault((nodo["id"], "c", *origenes["c"]), f"«Valor» e «Y también» de «{regla}» tienen conectado lo mismo: no habría nada más que comparar.")
        if columnas is None:
            continue  # sin un grupo en «Filas» no hay con qué comparar las columnas elegidas
        for llave, rotulo in (("columnaB", "Valor"), ("columnaC", "Y también")):
            columna = nodo["data"].get(llave)
            if columna and columna not in columnas:
                defectos[(nodo["id"], llave, columna, *origenes["a"])] = (
                    f"«{columna}» no es una columna del grupo «{origenes['a'][1]}». Para «{rotulo}» de «{regla}» elige una de las suyas: "
                    + ", ".join(f"«{c}»" for c in columnas[:20])
                    + ("…" if len(columnas) > 20 else ".")
                )
    return defectos


def _exigir_fila_coincide_bien_conectada(tenant: str, proceso_id: str, limpio: dict) -> None:
    """`ProcesoInvalido` si este guardado trae un «Alguna fila coincide» mal conectado, o con una columna que su grupo no tiene, que no estuviera ya guardado."""
    reglas = {n["id"] for n in limpio["nodos"] if _es_fila_coincide(n)}
    origenes = {a["source"] for a in limpio["aristas"] if a["target"] in reglas}
    if not origenes:
        return
    usados = {n["data"]["tipoId"] for n in limpio["nodos"] if n["type"] == "tipo-documental" and n["id"] in origenes}
    tipos = [t for t in (tipos_documentales.obtener(tenant, tipo_id) for tipo_id in usados) if t]
    biblioteca = {t["id"]: campos_como_los_lee_la_pantalla(t["datos"].get("campos")) for t in tipos}
    defectos = _defectos_de_fila_coincide(limpio, biblioteca)
    if not defectos:
        return
    previo = procesos_sql.obtener(tenant, proceso_id)
    de_antes = _defectos_de_fila_coincide(previo["datos"], biblioteca) if previo else {}
    for que, mensaje in defectos.items():
        if que not in de_antes:
            raise ProcesoInvalido(mensaje)


def _validar(proceso_id: str, datos: object) -> dict:
    if not isinstance(proceso_id, str) or not _RE_ID.match(proceso_id):
        raise ProcesoInvalido("El identificador del proceso no es válido.")
    if not isinstance(datos, dict):
        raise ProcesoInvalido("Faltan los datos del proceso.")
    nombre = _texto(datos.get("nombre"), "El nombre del proceso", 200)
    descripcion = _texto(datos.get("descripcion", ""), "La descripción del proceso", 2000, obligatorio=False)
    nodos_crudos, aristas_crudas = datos.get("nodos"), datos.get("aristas")
    if not isinstance(nodos_crudos, list) or not isinstance(aristas_crudas, list):
        raise ProcesoInvalido("El proceso necesita sus nodos y sus cables (aunque estén vacíos).")
    if len(nodos_crudos) > MAX_NODOS or len(aristas_crudas) > MAX_ARISTAS:
        raise ProcesoInvalido("El proceso es demasiado grande para guardarse.")
    nodos = [_nodo(n) for n in nodos_crudos]
    ids_nodos = [n["id"] for n in nodos]
    if len(set(ids_nodos)) != len(ids_nodos):
        raise ProcesoInvalido("Hay dos nodos con el mismo identificador.")
    if sum(1 for n in nodos if n["type"] == "resultado-final") > 1:
        # El resultado es UNA palabra por corrida: dos nodos no sabrían cuál decide.
        raise ProcesoInvalido("Un proceso solo puede tener un resultado.")
    # NEX-613: dentro de un proceso, dos reglas no pueden llamarse igual (sin distinguir mayúsculas ni espacios de más). El lienzo lo avisa antes de
    # guardar; esto es la segunda barrera.
    nombres_reglas = [clave_de_nombre(n["data"]["nombre"]) for n in nodos if n["data"].get("nombre") and n["type"] not in ("valor-final", "resultado-final", "constante", "tipo-documental")]
    if len(set(nombres_reglas)) != len(nombres_reglas):
        raise ProcesoInvalido("Dos reglas del proceso se llaman igual: cada regla debe tener un nombre distinto.")
    aristas = [_arista(a) for a in aristas_crudas]
    ids_aristas = [a["id"] for a in aristas]
    if len(set(ids_aristas)) != len(ids_aristas):
        raise ProcesoInvalido("Hay dos cables con el mismo identificador.")
    existentes = set(ids_nodos)
    if any(a["source"] not in existentes or a["target"] not in existentes for a in aristas):
        raise ProcesoInvalido("Un cable une un nodo que no existe.")
    limpio = {k: v for k, v in datos.items() if k not in _RESERVADAS and k not in _DESCARTADAS and k not in ("id", "nodos", "aristas", "nombre", "descripcion")}
    limpio.update({"nombre": nombre, "descripcion": descripcion, "nodos": nodos, "aristas": aristas})
    if len(json.dumps(limpio, ensure_ascii=False).encode("utf-8")) > TOPE_BYTES:
        raise ProcesoInvalido("El proceso es demasiado grande para guardarse.")
    return limpio


def _sin_id(p: dict) -> dict:
    """Lo que devuelve SQL, con el `id` también dentro de `datos`. Y sin lo que se descarta (`_DESCARTADAS`): una fila con
    `tipoExpedienteVirtualId` dentro de su JSON (solo posible por SQL directo: desde la 0005 la liga iba en su propia columna, y la 0012 la borró) no se
    devuelve; el contrato es que ese campo nunca sale."""
    datos = {k: v for k, v in p["datos"].items() if k not in _DESCARTADAS}
    return {**p, "datos": {**datos, "id": p["id"]}}


def listar(tenant: str) -> list[dict]:
    """Los procesos de UNA organización, en el orden de su creación."""
    return [_sin_id(p) for p in procesos_sql.listar(tenant)]


def obtener(tenant: str, proceso_id: str) -> dict | None:
    p = procesos_sql.obtener(tenant, proceso_id)
    return _sin_id(p) if p else None


def resultado_conectado(datos: dict) -> bool:
    """¿El proceso tiene su nodo de Resultado con una regla conectada? Es lo que lo hace EJECUTABLE: desde el 2026-11-03 el Resultado es obligatorio
    para guardar desde el lienzo (Moibe), pero el back no lo exige (los de antes no lo traen, y activar o desactivar guarda el proceso entero), y
    uno sin regla en su Resultado no tiene con qué contestar. Es solo mirar el dibujo: el back sigue sin interpretar las reglas."""
    nodos = datos.get("nodos") or []
    tipos = {n.get("id"): n.get("type") for n in nodos if isinstance(n, dict)}
    resultados = {i for i, t in tipos.items() if t == "resultado-final"}
    return any(
        isinstance(a, dict) and a.get("target") in resultados and a.get("targetHandle") == "a" and tipos.get(a.get("source")) == "operador"
        for a in datos.get("aristas") or []
    )


def motivos_de_inactividad(datos: dict, tipos: list[dict] | None) -> list[str]:
    """Por qué un proceso NO puede estar activo (2026-11-20, Moibe: «cuando no se pueda ejecutar entonces pasa a Inactivo»). Espejo EXACTO de
    `motivosDeInactividad` en `reglas.ts` del front, en el mismo orden:

    - `documento`: no tiene ningún tipo documental (sus entradas);
    - `inactivos`: usa tipos documentales que existen pero no están activos (borrador o archivado);
    - `borrados`: usa tipos documentales que ya no existen;
    - `resultado`: no tiene el nodo de Resultado;
    - `resultado_sin_regla`: lo tiene, pero ninguna regla llega a él.

    `tipos` es la biblioteca de la organización (`tipos_documentales.listar`); con `None` no se juzgan `inactivos` ni `borrados`. Sin motivos, el proceso está
    activo si su `activo` guardado no dice `False`. Sigue siendo solo mirar el dibujo: no se interpretan las reglas."""
    nodos = [n for n in (datos.get("nodos") or []) if isinstance(n, dict)]
    de_tipo = [n for n in nodos if n.get("type") == "tipo-documental"]
    motivos: list[str] = []
    if not de_tipo:
        motivos.append("documento")
    if tipos is not None:
        estados = {t.get("id"): (t.get("datos") or {}).get("estado") for t in tipos}
        ids = [(n.get("data") or {}).get("tipoId") for n in de_tipo]
        if any(i in estados and estados[i] != "activo" for i in ids):
            motivos.append("inactivos")
        if any(i not in estados for i in ids):
            motivos.append("borrados")
    if not any(n.get("type") == "resultado-final" for n in nodos):
        motivos.append("resultado")
    elif not resultado_conectado(datos):
        motivos.append("resultado_sin_regla")
    return motivos


def guardar(tenant: str, proceso_id: str, datos: object, revision: int, por: str) -> tuple[dict, dict | None]:
    """Crea (`revision == 0`) o actualiza (`revision` = la que se editó) un proceso.

    Devuelve `(el proceso como quedó, el ANTERIOR o None)`. Levanta `ProcesoInvalido`, `NoEncontrado` (actualizar uno que no es de
    esta organización) o `Conflicto`.
    """
    limpio = _validar(proceso_id, datos)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise ProcesoInvalido("La revisión no es válida.")
    _exigir_fila_coincide_bien_conectada(tenant, proceso_id, limpio)
    nuevo, actual = procesos_sql.guardar(tenant, proceso_id, limpio, revision, por)
    return _sin_id(nuevo), _sin_id(actual) if actual else None


def eliminar(tenant: str, proceso_id: str, por: str) -> dict:
    """Quita un proceso de la organización. Devuelve el que se quitó. `NoEncontrado` si no es de ella."""
    return _sin_id(procesos_sql.eliminar(tenant, proceso_id))

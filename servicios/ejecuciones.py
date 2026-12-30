"""Ejecuciones: correr un proceso del motor de reglas sobre un EXPEDIENTE, y su historial (migración `0009`; la `0011` quitó el expediente virtual).

## Sobre qué se corre (Moibe, 2026-11-05)

Una ejecución junta UN expediente con UN proceso. Hasta el 2026-11-05 se corría sobre un EXPEDIENTE VIRTUAL (un subconjunto de los documentos de un
expediente, instancia de un tipo al que el proceso estaba ligado). Moibe quitó los expedientes virtuales («ahora podremos meter el expediente completo a
la ejecución de un proceso»): el proceso corre sobre cualquier expediente de su organización y toma del expediente
COMPLETO los documentos de los tipos documentales que dibuja en su lienzo; esos nodos son la declaración de las entradas del proceso. Ya no hay «este
proceso no corre aquí»: el motivo de rechazo `no_corre_aqui` desapareció.

## Quién hace qué (2026-11-03)

El back NO interpreta las reglas, y esto no lo cambia. Qué significa «igual» (texto sin mayúsculas, números con símbolo de moneda, fechas escritas de
tres maneras…), cómo se combinan las reglas y qué palabra sale del Resultado vive en UN solo lugar, `reglas.ts` del front, que es lo que el lienzo
ya usa para probar con valores de ejemplo. Una ejecución corre ESA misma lógica en el servidor del front (el BFF), con los datos reales; así no hay
dos implementaciones que puedan discrepar. Si algún día se necesita correr procesos desde aquí (una API, algo automático), se porta con esa suite como
oráculo. Este módulo hace las tres cosas que sí son del back:

1. `preparar`: arma, en UNA lectura, todo lo que una ejecución necesita: el proceso, los tipos documentales que usa y, por cada uno, el documento del
   expediente que lo cubre con sus valores VIGENTES (los de su última extracción, con las correcciones a mano), o la lista de duplicados.
2. `procesos_ofrecidos`: los procesos que la pantalla de «Ejecuciones» ofrece para elegir (con cuáles se pueden ejecutar de verdad).
3. `registrar`, `listar`, `opciones_de_filtro` y `obtener`: el historial. Es una FOTO y es inmutable: no hay forma de editarlo ni de borrarlo.

## Filtros del historial (Moibe, 2026-11-03: «agrega dichos filtros»)

`listar` filtra por fecha, proceso, estado y persona (y, desde antes, por expediente). Los filtros se combinan con Y; dentro de uno de lista (proceso,
persona, caso) basta con que la ejecución cumpla UNO. `desde` incluye el instante y `hasta` NO lo incluye: quien arma el rango (la pantalla) piensa en
días de SU hora local, del inicio del primer día al inicio del día siguiente al último, y así no importa a cuántas horas de UTC esté. El «estado» es el
caso con el que terminó (`si`, `no`, `sin` o, desde la 0028, `alerta`): las palabras del Resultado las escribe cada organización, el caso es lo que no cambia. Qué se puede elegir
lo dice `opciones_de_filtro`, y sale de lo que ESTÁ en el historial y no del catálogo vivo: un proceso borrado, o alguien que ya no está, siguen en la foto
y se pueden filtrar. El filtro por expediente virtual se quitó con los virtuales (2026-11-05).

## Las ejecuciones de antes del 2026-11-05

Las que se corrieron sobre un expediente virtual CONSERVAN su virtual (la `0011` solo dejó nulas las columnas, no reescribió nada): se leen con
`virtual: {id, nombre, tipoNombre}`. Las nuevas traen `virtual: null`. El historial es una foto, así que el virtual de una vieja se lee aunque ya no exista
(sus tablas las borra la `0012`).

## Duplicados (Moibe, 2026-11-03; se mantiene sobre el expediente entero, 2026-11-05)

Si el expediente trae DOS O MÁS documentos de un tipo que el proceso usa, no se sabe cuál es «el INE»: la regla NO corre, se avisa que hay un
duplicado y los documentos quedan marcados en el expediente (`expedientes.duplicados`). `preparar` los entrega en `duplicados` y no da valores de ese
tipo; quien ejecuta no debe seguir. Un tipo que el proceso NO usa puede estar duplicado sin que estorbe.

## Qué se exige para ejecutar

El proceso tiene que ser de la organización, estar activo y traer su Resultado con una regla conectada (`procesos.resultado_conectado`). Cada falta se
dice con su propio código (`NoSePuedeEjecutar.codigo`: `proceso_inactivo`, `sin_resultado`, `resultado_sin_regla` y, desde el 2026-11-20, `sin_tipos` y `tipos_no_activos`) para que la pantalla explique qué hacer.

## Los nombres de los campos

Lo extraído se guarda con los nombres de Google (`ano_de_registro`, `socios[2].nombre`); el lienzo conoce los de la biblioteca («Año de registro»,
`socios.nombre`). `esquema.nombres_en_google` los une con la misma regla con que se armó el esquema. `preparar` entrega los valores por el nombre de la
biblioteca, que es el que usa el motor.

## Con dudas pendientes y desactualizadas (HU 6 de HITL, NEX-623, migración 0033)

Una ejecución guarda cuántos documentos del expediente pedían revisión al correrse (`processRuns.unreviewedCount`, de `detalle.sinRevisar`, que arma
el BFF con la misma regla que cuenta «Con dudas · N») y qué documentos USÓ (`processRunDocuments`, de su evidencia). Al leerla, `sinRevisar` dice
cuántos eran (`null` en las de antes de la 0033) y `desactualizada` dice si alguno de los documentos que usó se corrigió, se volvió a procesar o a
clasificar, o salió del expediente DESPUÉS de correrse: `{documentos: [{id, nombre, cambio, en}]}`, el cambio más reciente de cada uno. Se calcula
al leer; la foto no cambia. Un «Está bien» no la desactualiza: no cambia ningún valor.

## Decidir sobre el resultado (HU 7 de HITL, NEX-624, migración 0034)

El nodo Resultado puede marcar salidas que «Requieren decisión humana» (`decidir`, la lista de casos marcados; ver `servicios/procesos.py`). Una
ejecución que termina en una de ellas guarda `processRuns.decisionRequired` (con el dibujo que tenía el proceso al correrse) y, mientras nadie decida,
está «Por decidir»: `porDecidir` en el resumen, y el expediente la cuenta si es la más reciente de ese proceso en él (`expedientes_sql`). `decidir` guarda
UNA decisión por ejecución (`processRunDecisions`): el resultado final, elegido entre las salidas del propio proceso (las de su foto, `definitionJson`),
que no puede ser una marcada ni la original, con su justificación, quién y cuándo. Si la ejecución no pedía decisión es un «cuestionamiento» y queda
registrado igual. La foto no cambia: `resultado` sigue siendo el original y `decision` dice el final. Decidir es de `roles.PUEDEN_DECIDIR`.

## Verificar un documento al cargarlo (historia B, NEX-678, migración 0042)

Un tipo documental puede tener una «verificación al cargar»: un proceso del motor de reglas (`datos.verificacionAlCargar.procesoId` del tipo,
`tipos_documentales.verificacion_al_cargar`) que corre SOLO cuando un documento de ese tipo termina de extraerse al entrar a un expediente. Es una
ejecución como cualquier otra (la corre el servidor del front, con `reglas.ts`), con dos diferencias: `preparar` recibe el documento y usa ESE para su
tipo documental (otros del mismo tipo no lo vuelven «repetido»), y `registrar` guarda cuál verificó (`processRuns.verifiedDocumentId`). Con eso
`verificaciones_de` le dice al expediente el veredicto de cada documento, y el historial la muestra con su `documento`. Los veredictos son los cuatro
casos de siempre: `si` (cumple), `alerta` (cumple con alerta), `no` (no cumple) y `sin` (faltan datos: también cuando la API que consulta el proceso no
respondió, tardó de más o su credencial venció; la corrida deja la causa en `detalle.verificacion.causa`). Reintentar es volver a ejecutar: queda otra
ejecución y la más reciente es la que cuenta.

## Los metadatos del archivo en una regla (NEX-694)

Un proceso puede usar lo que el archivo dice de sí mismo (cuándo se creó, cuándo se modificó y con qué programa): son puntos más del nodo de su tipo
documental (`metadatos_archivo.SALIDAS`). `preparar` los entrega en `metadatos` del documento que usa, solo si el proceso los tiene conectados: los que se
guardaron con su extracción o, si es de antes de que se leyeran, leyéndolos del archivo en el momento. `null` es «no se pudieron leer», que no es lo mismo
que no traerlos (las tres llaves en `null`). Con ellos decide la regla del proceso; aquí no se juzga nada.

Solo SQL (decisión del 2026-10-28): sin base, escribir y leer levantan `SinBase`.
"""

import json
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any

from config import SQLSERVER_HOST
from servicios import datos_extraidos, esquema, expedientes, metadatos_archivo, procesos, tipos_documentales
from servicios.tipos_documentales_comun import momento

#: Cómo puede terminar una ejecución. `alerta` (NEX-650 «BS-25», migración 0028): la condición del Resultado se cumplió pero la regla de su entrada
#: «Alerta» no; es una ejecución completa, como `si` y `no`.
CASOS = ("si", "no", "sin", "alerta")
#: La palabra de `alerta` cuando el proceso no guardó otra (`TEXTOS_DEL_RESULTADO.alerta` en `reglas.ts` del front).
PALABRA_ALERTA_POR_OMISION = "Alerta"


def _tiene_entrada_alerta(datos: dict, resultado_id: Any) -> bool:
    """¿Le llega un cable al punto «alerta» del Resultado? Sin él, un proceso no puede terminar con alerta (NEX-650)."""
    return any(
        isinstance(a, dict) and a.get("target") == resultado_id and a.get("targetHandle") == "alerta" for a in datos.get("aristas") or []
    )
FORMAS_FINAL = ("valor", "lista", "veredicto")
FAMILIAS = ("texto", "numero", "fecha", "booleano")
ESTADOS_FINAL = ("listo", "sin_valores", "sin_conexion")

MAX_FINALES = 300
MAX_ELEMENTOS = 1000
MAX_VALOR = 8000
MAX_NOMBRE = 200
MAX_ORIGEN = 400
MAX_TEXTO_RESULTADO = 60
#: Lo que cabe en la foto de cómo salió cada regla (`detalle`): una corrida normal es de unos cuantos KB.
MAX_DETALLE_BYTES = 400_000
#: Cuántas ejecuciones entrega una lectura del historial, y el tope de lo que se puede pedir.
LIMITE_POR_OMISION = 50
LIMITE_MAXIMO = 200
#: Cuántos valores acepta cada filtro de lista (proceso, persona, caso): un tope contra peticiones absurdas (SQL Server admite 2100 parámetros por consulta).
MAX_FILTROS = 50
#: Cuántos documentos usados (y sin revisar) se anotan por ejecución: uno por tipo documental del proceso, muy por debajo de esto.
MAX_USADOS = 500
#: Lo que cabe en la justificación de una decisión (HU 7 de HITL).
MAX_JUSTIFICACION = 1000


class SinBase(RuntimeError):
    """Las ejecuciones solo viven en SQL Server, y esta instancia no tiene base."""


class NoEncontrado(LookupError):
    """No hay tal expediente, proceso o ejecución EN ESA organización. `que` dice cuál (`expediente`, `proceso`, `ejecucion`)."""

    def __init__(self, que: str):
        super().__init__(que)
        self.que = que


class NoSePuedeEjecutar(ValueError):
    """El proceso no se puede correr. `codigo` dice por qué y el texto se le puede mostrar a la persona."""

    def __init__(self, codigo: str, mensaje: str):
        super().__init__(mensaje)
        self.codigo = codigo


class EjecucionInvalida(ValueError):
    """Lo que llegó para guardar no es una ejecución guardable."""


class YaDecidida(Exception):
    """La ejecución ya tiene una decisión: es historial y no se cambia."""


class DecisionInvalida(ValueError):
    """Lo que llegó no es una decisión que se pueda guardar (un resultado que no es del proceso, el mismo que ya tenía, sin justificación…)."""


class Conflicto(Exception):
    """El proceso cambió mientras se ejecutaba: lo que se corrió ya no es lo que hay. `revision_actual` es la vigente."""

    def __init__(self, revision_actual: int):
        super().__init__("conflicto de revisión")
        self.revision_actual = revision_actual


def _tablas():
    if not SQLSERVER_HOST:
        raise SinBase("Las ejecuciones necesitan la base de datos, y esta instancia no tiene.")
    from db import tablas

    return tablas


# ── Preparar ─────────────────────────────────────────────────────────────────────────────────────────────────────────────


def _nodos(datos: dict, tipo: str) -> list[dict]:
    return [n for n in datos.get("nodos") or [] if isinstance(n, dict) and n.get("type") == tipo]


def _valores_de(campos: list[dict], hechos: list[dict]) -> dict[str, dict]:
    """Los valores VIGENTES de un documento, por el punto con que el motor nombra cada campo de su tipo documental.

    `campos` son los campos del tipo (como están en la biblioteca) y `hechos` los `campos` de `datos_extraidos.de_documento` (`ruta`, `registro`,
    `valor`, `confianza`, `pagina`). Cada punto trae `forma` (`valor`: uno solo; `lista`: varios, en el orden del documento; `filas`: las filas de
    un grupo que se repite, con sus números en `valores` y, desde NEX-651, lo que trae cada una por columna en `filas`), sus `valores` como texto, la
    `confianza` más baja y la `pagina` de la primera.
    Un campo que el documento no trae queda con `valores` vacío: la regla que lo use dirá «sin valores».

    HU 5 de HITL (NEX-622): un punto lleva además `enDuda: True` si alguno de sus campos (con valor o sin él) sigue pidiendo revisión: la extracción lo
    leyó sin valor, con un dato que no puede ser (NEX-675) o con poca confianza (`pideRevision`) y nadie lo ha revisado desde entonces (`revision`). Así
    la ejecución puede decir por qué faltó."""
    nombres = esquema.nombres_en_google(campos)
    por_ruta = {h["ruta"]: h for h in hechos}

    def pendiente(h: dict | None) -> bool:
        return h is not None and bool(h.get("pideRevision")) and not h.get("revision")

    def resumir(forma: str, usados: list[dict], valores: list[str], revisar: list[dict | None] | None = None) -> dict:
        confianzas = [h["confianza"] for h in usados if h.get("confianza") is not None]
        paginas = [h["pagina"] for h in usados if h.get("pagina") is not None]
        salida = {"forma": forma, "valores": valores, "confianza": min(confianzas) if confianzas else None, "pagina": paginas[0] if paginas else None}
        if any(pendiente(h) for h in (revisar if revisar is not None else usados)):
            salida["enDuda"] = True
        return salida

    def con_valor(h: dict | None) -> bool:
        return h is not None and h.get("valor") is not None

    salida: dict[str, dict] = {}
    for campo in campos:
        punto = campo.get("nombre", "")
        if punto not in nombres:
            continue
        grupo = nombres[punto][1]
        multiple = campo.get("cardinalidad") == "multiple"
        if campo.get("tipoDato") == "grupo":
            subs = [(f"{punto}.{s.get('nombre', '')}", s) for s in campo.get("subcampos", [])]
            subs = [(clave, s) for clave, s in subs if clave in nombres]
            if multiple:
                # Una fila existe si Document AI devolvió ALGO de ella (aunque algún subcampo haya quedado ausente).
                filas = sorted({h["registro"] for h in hechos if h.get("registro") and h["ruta"].startswith(f"{grupo}[")})
                salida[punto] = resumir("filas", [], [str(i) for i in filas], [h for h in hechos if h["ruta"].startswith(f"{grupo}[")])
                # NEX-651 «BS-26»: lo que trae CADA fila, por el nombre de su columna (el del subcampo en la biblioteca; `None` si esa fila no lo
                # trae). Lo usa «Alguna fila coincide», que compara valores en la MISMA fila: las listas de las columnas no sirven para eso porque se
                # saltan lo que falta y pierden de qué fila es cada valor.
                salida[punto]["filas"] = [
                    {
                        s.get("nombre", ""): (por_ruta[ruta]["valor"] if con_valor(por_ruta.get(ruta := f"{grupo}[{i}].{nombres[clave][1]}")) else None)
                        for clave, s in subs
                    }
                    for i in filas
                ]
                for clave, _ in subs:
                    hijo = nombres[clave][1]
                    usados = [por_ruta[f"{grupo}[{i}].{hijo}"] for i in filas if con_valor(por_ruta.get(f"{grupo}[{i}].{hijo}"))]
                    salida[clave] = resumir("lista", usados, [h["valor"] for h in usados], [por_ruta.get(f"{grupo}[{i}].{hijo}") for i in filas])
            else:
                for clave, _ in subs:
                    h = por_ruta.get(f"{grupo}.{nombres[clave][1]}")
                    salida[clave] = resumir("valor", [h] if con_valor(h) else [], [h["valor"]] if con_valor(h) else [], [h])
        elif multiple:
            usados = sorted(
                (h for r, h in por_ruta.items() if con_valor(h) and r.startswith(f"{grupo}[") and r.endswith("]") and r[len(grupo) + 1 : -1].isdigit()),
                key=lambda h: h.get("registro") or 0,
            )
            todos = [h for r, h in por_ruta.items() if r.startswith(f"{grupo}[") and r.endswith("]") and r[len(grupo) + 1 : -1].isdigit()]
            salida[punto] = resumir("lista", usados, [h["valor"] for h in usados], todos)
        else:
            h = por_ruta.get(grupo)
            salida[punto] = resumir("valor", [h] if con_valor(h) else [], [h["valor"]] if con_valor(h) else [], [h])
    return salida


def _usan_metadatos(datos: dict) -> set[str]:
    """Los tipos documentales del proceso que tienen conectado algún metadato del archivo (NEX-694)."""
    de_nodo = {n.get("id"): (n.get("data") or {}).get("tipoId") for n in _nodos(datos, "tipo-documental")}
    return {de_nodo[a.get("source")] for a in datos.get("aristas") or [] if isinstance(a, dict) and a.get("sourceHandle") in metadatos_archivo.SALIDAS and a.get("source") in de_nodo}


def _metadatos_de(leido: dict) -> dict | None:
    """Los metadatos del archivo de un documento ya leído (`datos_extraidos.de_documento`); de uno procesado antes de que se guardaran, del archivo mismo."""
    if leido.get("metadatosArchivo") is not None or not leido.get("documento"):
        return leido.get("metadatosArchivo")
    return metadatos_archivo.revisar_guardado_y_esperar(leido["documento"]["rutaRelativa"])


def preparar(tenant: str, expediente_id: object, proceso_id: object, documento_id: object = None) -> dict:
    """Todo lo que una ejecución necesita (ver el docstring del módulo): `expediente`, `proceso` (con su dibujo completo y su revisión), `tipos` (los tipos
    documentales que usa, con sus campos), `documentos` (por cada tipo: los documentos del EXPEDIENTE que lo cubren y, si es uno solo, sus valores) y
    `duplicados` (los tipos que usa el proceso y que el expediente trae repetidos). Un tipo que admite varios documentos por expediente (HU 4 de HITL)
    nunca es duplicado: se usa el que entró más recientemente, va primero en `encontrados` y su id va en `usado`. El documento que se usa trae además
    su `estado` (HU 5 de HITL: el de la verificación, `None` si nunca se extrajo) y sus valores, `enDuda` en los puntos que siguen pidiendo revisión. Si el
    proceso usa los metadatos del archivo (NEX-694), ese tipo lleva además `metadatos`: `{creadoEn, modificadoEn, programa}`, o `None` si no se pudieron leer.

    Con `documento_id` (historia B, NEX-678) lo que se prepara es la VERIFICACIÓN de ese documento del expediente: de su tipo documental se usa ESE
    documento (aunque el expediente traiga otros del mismo tipo: no cuentan como repetidos) y la respuesta lo dice en `documento` (`{id, nombre, tipoId}`).
    Si además no viene `proceso_id`, el proceso es el que su tipo documental tiene como verificación al cargar (`tipos_documentales.verificacion_al_cargar`).

    Levanta `NoEncontrado` (el expediente o el proceso no son de la organización, o el documento no está en el expediente) o `NoSePuedeEjecutar`
    (inactivo, sin Resultado o con el Resultado sin regla; de una verificación, además: `sin_verificacion`, `verificacion_sin_proceso` y
    `documento_fuera`). Con duplicados NO levanta nada: los entrega, y quien ejecuta decide no seguir (la pantalla los enseña)."""
    _tablas()
    expediente = expedientes.obtener(tenant, expediente_id)
    if expediente is None:
        raise NoEncontrado("expediente")
    # Los documentos de TODO el expediente con su tipo documental vigente (el de su última extracción o, si no, el de su última clasificación).
    documentos = expediente["documentos"]
    tipos_de_doc = datos_extraidos.tipos_de(tenant, [d["id"] for d in documentos])
    verificado: dict | None = None
    de_su_tipo = False
    if documento_id is not None:
        elegido = next((d for d in documentos if d["id"] == documento_id), None)
        if elegido is None:
            raise NoEncontrado("documento")
        tipo_del_documento = (tipos_de_doc.get(elegido["id"]) or {}).get("id")
        verificado = {"id": elegido["id"], "nombre": elegido.get("nombreOriginal"), "tipoId": tipo_del_documento}
        if proceso_id is None:
            de_su_tipo = True
            proceso_id = tipos_documentales.verificacion_al_cargar(tipos_documentales.obtener(tenant, tipo_del_documento)) if tipo_del_documento else None
            if proceso_id is None:
                raise NoSePuedeEjecutar(
                    "sin_verificacion",
                    "El tipo documental de ese documento no tiene una verificación al cargar." if tipo_del_documento
                    else "Ese documento todavía no tiene tipo documental: no hay con qué verificarlo.",
                )
    proceso = procesos.obtener(tenant, proceso_id) if isinstance(proceso_id, str) else None
    if proceso is None:
        if de_su_tipo:
            raise NoSePuedeEjecutar(
                "verificacion_sin_proceso", "El proceso con que se verifica ese tipo documental ya no existe: elige otro en la biblioteca de tipos documentales."
            )
        raise NoEncontrado("proceso")
    datos = proceso["datos"]
    if datos.get("activo") is False:
        raise NoSePuedeEjecutar("proceso_inactivo", "Ese proceso está desactivado: actívalo desde la lista de procesos para ejecutarlo.")
    if not _nodos(datos, "resultado-final"):
        raise NoSePuedeEjecutar("sin_resultado", "Ese proceso no tiene su nodo de Resultado: ábrelo en el motor de reglas y agrégalo para poder ejecutarlo.")
    if not procesos.resultado_conectado(datos):
        raise NoSePuedeEjecutar("resultado_sin_regla", "El Resultado de ese proceso no tiene ninguna regla conectada: ábrelo en el motor de reglas y conéctalo.")
    # 2026-11-20 (Moibe: «cuando no se pueda ejecutar entonces pasa a Inactivo»): uno sin tipos documentales, o con tipos que ya no están activos o se
    # borraron, está INACTIVO aunque su `activo` guardado diga otra cosa (`procesos.motivos_de_inactividad`, el espejo de la regla del front).
    motivos = procesos.motivos_de_inactividad(datos, tipos_documentales.listar(tenant))
    if "documento" in motivos:
        raise NoSePuedeEjecutar("sin_tipos", "Ese proceso no tiene tipos documentales: ábrelo en el motor de reglas y agrégale al menos uno.")
    if "inactivos" in motivos or "borrados" in motivos:
        raise NoSePuedeEjecutar(
            "tipos_no_activos", "Ese proceso usa tipos documentales que ya no están activos o se borraron: ábrelo en el motor de reglas y cámbialos."
        )

    con_tipo = [{**d, "tipoDocumental": tipos_de_doc.get(d["id"])} for d in documentos]

    tipos_ids: list[str] = []
    for n in _nodos(datos, "tipo-documental"):
        tipo_id = (n.get("data") or {}).get("tipoId")
        if isinstance(tipo_id, str) and tipo_id not in tipos_ids:
            tipos_ids.append(tipo_id)
    if verificado is not None and verificado["tipoId"] not in tipos_ids:
        raise NoSePuedeEjecutar("documento_fuera", "Ese proceso no usa el tipo documental de este documento: no lo puede verificar.")

    con_metadatos = _usan_metadatos(datos)
    tipos: list[dict] = []
    por_tipo: list[dict] = []
    duplicados: list[dict] = []
    for tipo_id in tipos_ids:
        tipo = tipos_documentales.obtener(tenant, tipo_id)
        if tipo is None:
            continue  # un tipo que ya no existe: sus campos quedan «sin conexión» en el dibujo
        nombre = tipo["datos"].get("nombre") or tipo_id
        campos = tipo["datos"].get("campos") or []
        tipos.append({"id": tipo_id, "nombre": nombre, "campos": campos})
        encontrados = [
            {"id": d["id"], "nombre": d.get("nombreOriginal"), "origenTipo": d["tipoDocumental"].get("origen")}
            for d in con_tipo
            if (d["tipoDocumental"] or {}).get("id") == tipo_id
        ]
        if verificado is not None and verificado["tipoId"] == tipo_id:
            # NEX-678: lo que se verifica es ESE documento; los demás de su tipo no entran, así que tampoco lo vuelven «repetido».
            encontrados = [e for e in encontrados if e["id"] == verificado["id"]]
        valores = None
        metadatos: dict = {}
        varios = len(encontrados) >= 2 and tipos_documentales.admite_varios(tipo)
        if varios:
            # HU 4 de HITL (NEX-621): un tipo que ADMITE VARIOS documentos por expediente no es «repetido»: el proceso toma el que entró al expediente
            # más recientemente (el expediente los da en el orden en que entraron) y lo pone PRIMERO, que es el que la ejecución anota como evidencia.
            encontrados = [encontrados[-1], *encontrados[:-1]]
        if len(encontrados) == 1 or varios:
            leido = datos_extraidos.de_documento(tenant, encontrados[0]["id"])
            valores = _valores_de(campos, leido["campos"])
            # HU 5 de HITL (NEX-622): el estado del documento que se usa (`requiere_verificacion`, `no_se_pudo_leer`…; `None` si nunca se extrajo), para
            # que la ejecución diga por qué le faltó un dato: no se pudo leer, todavía no se lee, está en duda o el documento no lo trae.
            encontrados[0] = {**encontrados[0], "estado": (leido.get("verificacion") or {}).get("estado")}
            if tipo_id in con_metadatos:
                metadatos = {"metadatos": _metadatos_de(leido)}
        elif len(encontrados) >= 2:
            duplicados.append({"tipoId": tipo_id, "tipoNombre": nombre, "documentos": [{"id": e["id"], "nombre": e["nombre"]} for e in encontrados]})
        por_tipo.append(
            {"tipoId": tipo_id, "tipoNombre": nombre, "encontrados": encontrados, "valores": valores, **metadatos, **({"usado": encontrados[0]["id"]} if varios else {})}
        )

    return {
        "expediente": {"id": expediente["id"], "nombre": expediente["nombre"]},
        "proceso": {"id": proceso["id"], "revision": proceso["revision"], "nombre": datos["nombre"], "datos": datos},
        "tipos": tipos,
        "documentos": por_tipo,
        "duplicados": duplicados,
        **({"documento": verificado} if verificado is not None else {}),
    }


def procesos_ofrecidos(tenant: str) -> list[dict]:
    """Los procesos de la organización que la pantalla de «Ejecuciones» ofrece para elegir: `{id, nombre, activo, ejecutable}`, TODOS (activos e inactivos: la
    pantalla filtra `activo`), en el orden de su creación. `ejecutable` dice si el proceso se puede correr (tiene su Resultado con una regla conectada,
    `procesos.resultado_conectado`); uno que no lo es se ofrece igual y la pantalla explica por qué no se ejecuta. Antes eran «los procesos que le aplican»
    a un expediente virtual (2026-11-03); ahora un proceso corre sobre cualquier expediente (Moibe, 2026-11-05). Sin base: vacío."""
    if not SQLSERVER_HOST:
        return []
    # Desde el 2026-11-20 `activo` es el EFECTIVO: el guardado Y sin motivos de inactividad (Moibe: «cuando no se pueda ejecutar entonces pasa a Inactivo»);
    # `motivos` dice cuáles (los códigos de `procesos.motivos_de_inactividad`).
    tipos = tipos_documentales.listar(tenant)
    salida = []
    for p in procesos.listar(tenant):
        motivos = procesos.motivos_de_inactividad(p["datos"], tipos)
        salida.append(
            {
                "id": p["id"],
                "nombre": p["datos"]["nombre"],
                "activo": p["datos"].get("activo") is not False and not motivos,
                "ejecutable": procesos.resultado_conectado(p["datos"]),
                "motivos": motivos,
            }
        )
    return salida


# ── Registrar ────────────────────────────────────────────────────────────────────────────────────────────────────────────


def _texto(valor: Any, que: str, maximo: int, obligatorio: bool = True) -> str | None:
    if valor is None and not obligatorio:
        return None
    if not isinstance(valor, str) or (obligatorio and not valor.strip()) or len(valor) > maximo:
        raise EjecucionInvalida(f"{que} no es válido.")
    return valor


def _final(f: Any, posicion: int, ids_validos: set[str], vistos: set[str]) -> dict:
    """Un valor final de la corrida, validado y listo para su renglón."""
    if not isinstance(f, dict):
        raise EjecucionInvalida("Un valor final no es válido.")
    nodo = _texto(f.get("nodoId"), "El nodo de un valor final", 100)
    if nodo not in ids_validos or nodo in vistos:
        raise EjecucionInvalida("Un valor final no es de este proceso, o viene repetido.")
    vistos.add(nodo)
    nombre = _texto(f.get("nombre"), "El nombre de un valor final", MAX_NOMBRE)
    forma, familia, estado = f.get("forma"), f.get("familia"), f.get("estado")
    if forma not in FORMAS_FINAL or estado not in ESTADOS_FINAL or (familia is not None and familia not in FAMILIAS):
        raise EjecucionInvalida("Un valor final no es válido.")
    valor = _texto(f.get("valor"), "El valor de un valor final", MAX_VALOR, obligatorio=False)
    lista = f.get("lista")
    if lista is not None:
        if forma != "lista" or not isinstance(lista, list) or len(lista) > MAX_ELEMENTOS or any(not isinstance(e, str) or len(e) > MAX_VALOR for e in lista):
            raise EjecucionInvalida("La lista de un valor final no es válida.")
    if forma == "lista" and estado == "listo" and lista is None:
        raise EjecucionInvalida("Una lista final con valor trae sus elementos.")
    if (estado == "listo") != (valor is not None):
        raise EjecucionInvalida("Un valor final tiene valor si y solo si está listo.")
    if estado != "listo" and lista is not None:
        raise EjecucionInvalida("Un valor final sin valor no trae lista.")
    return {
        "position": posicion,
        "nodeId": nodo,
        "name": nombre.strip(),
        "kind": forma,
        "family": familia,
        "status": estado,
        "valueText": valor,
        "valueJson": json.dumps(lista, ensure_ascii=False) if lista is not None else None,
        "origin": _texto(f.get("origen"), "El origen de un valor final", MAX_ORIGEN, obligatorio=False),
    }


def registrar(tenant: str, por: str, entrada: Any) -> dict:
    """Guarda UNA ejecución en el historial, todo o nada, y la devuelve como se ve al abrirla.

    `entrada`: `{expedienteId, procesoId, procesoRevision, resultado: {caso, texto}, valoresFinales: [...], detalle: {...}}`, lo que sacó la lógica del
    lienzo corrida con datos reales. Los NOMBRES (del expediente y del proceso) y el dibujo del proceso los toma el servidor de la base, no de la
    petición: lo que se guarda es lo que había, no lo que alguien dice que había. Una ejecución nueva NO guarda virtual: las tres columnas de virtual
    (`processRuns.virtualCase*`) quedan nulas, y una petición que todavía mande `virtualId` no lo usa.

    Se niega (400) lo que no cuadra con el proceso: una palabra del Resultado que no es la que el proceso tiene para ese caso, o un valor final que no
    es de él. Y si el proceso cambió desde que se preparó la ejecución (`procesoRevision` ya no es la vigente), `Conflicto`: lo que se corrió ya no es
    lo que hay y hay que volver a ejecutar.

    `documentoId` (historia B, NEX-678; opcional): la ejecución es la VERIFICACIÓN de ese documento del expediente (la que corre sola al cargarlo, o al
    reintentarla). Se guarda en `processRuns.verifiedDocumentId` (0042) y con eso el expediente sabe el veredicto de cada documento
    (`verificaciones_de`). Tiene que ser un documento de ESE expediente."""
    if not isinstance(entrada, dict):
        raise EjecucionInvalida("La ejecución no es válida.")
    tablas = _tablas()
    expediente = expedientes.obtener(tenant, entrada.get("expedienteId"))
    if expediente is None:
        raise NoEncontrado("expediente")
    verificado = entrada.get("documentoId")
    if verificado is not None and (not isinstance(verificado, str) or not any(d["id"] == verificado for d in expediente["documentos"])):
        raise EjecucionInvalida("El documento que se verifica no está en ese expediente.")
    proceso_id = entrada.get("procesoId")
    proceso = procesos.obtener(tenant, proceso_id) if isinstance(proceso_id, str) else None
    if proceso is None:
        raise NoEncontrado("proceso")
    revision = entrada.get("procesoRevision")
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise EjecucionInvalida("La revisión del proceso no es válida.")
    if revision != proceso["revision"]:
        raise Conflicto(proceso["revision"])
    datos = proceso["datos"]

    resultado = entrada.get("resultado")
    if not isinstance(resultado, dict) or resultado.get("caso") not in CASOS:
        raise EjecucionInvalida("El resultado no es válido.")
    caso = resultado["caso"]
    texto = _texto(resultado.get("texto"), "La palabra del resultado", MAX_TEXTO_RESULTADO).strip()
    nodos_resultado = _nodos(datos, "resultado-final")
    palabra = (nodos_resultado[0].get("data") or {}).get(caso) if len(nodos_resultado) == 1 else None
    if caso == "alerta" and palabra is None and len(nodos_resultado) == 1 and _tiene_entrada_alerta(datos, nodos_resultado[0].get("id")):
        # NEX-650: un Resultado con cable a «Alerta» pero sin su palabra guardada (llegó así por la API; el lienzo siempre la guarda) dice la de siempre.
        palabra = PALABRA_ALERTA_POR_OMISION
    if palabra is None or palabra.strip() != texto:
        raise EjecucionInvalida("La palabra del resultado no es la que el proceso tiene para ese caso.")
    # HU 7 de HITL (0034): ¿terminó en una salida que el proceso marcó «Requiere decisión humana»?
    requiere_decision = caso in _marcadas(datos)

    ids_finales = {n["id"] for n in _nodos(datos, "valor-final")}
    crudos = entrada.get("valoresFinales")
    if not isinstance(crudos, list) or len(crudos) > MAX_FINALES:
        raise EjecucionInvalida("Los valores finales no son válidos.")
    vistos: set[str] = set()
    finales = [_final(f, i, ids_finales, vistos) for i, f in enumerate(crudos, start=1)]

    detalle = entrada.get("detalle")
    if not isinstance(detalle, dict):
        raise EjecucionInvalida("El detalle de la ejecución no es válido.")
    sin_revisar = _sin_revisar(detalle.get("sinRevisar"))
    usados = sorted({e["documentoId"] for e in detalle.get("evidencia") or [] if isinstance(e, dict) and isinstance(e.get("documentoId"), str)})[:MAX_USADOS]
    detalle_json = json.dumps(detalle, ensure_ascii=False)
    if len(detalle_json.encode("utf-8")) > MAX_DETALLE_BYTES:
        raise EjecucionInvalida("El detalle de la ejecución es demasiado grande.")
    definicion_json = json.dumps(datos, ensure_ascii=False)

    publico = f"ejecucion-{uuid.uuid4().hex}"
    with tablas.transaccion() as cur:
        # Las columnas de virtual (`virtualCaseId`, `virtualCaseName`, `virtualCaseTypeName`) NO se nombran: quedan en NULL, que es lo que la `0011` permite
        # y lo que exige `CK_processRuns_virtual` para una corrida sin virtual.
        cur.execute(
            "INSERT INTO nexus.processRuns (publicId, tenant, caseId, caseName, processId, processName, "
            "processRevision, outcomeCase, outcomeText, status, detailJson, definitionJson, executedBy, unreviewedCount, decisionRequired, verifiedDocumentId) "
            "OUTPUT INSERTED.processRunId VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            publico, tenant, expediente["id"], expediente["nombre"],
            proceso["id"], datos["nombre"], proceso["revision"], caso, texto, "incompleta" if caso == "sin" else "completa", detalle_json, definicion_json, por,
            sin_revisar, 1 if requiere_decision else 0, verificado,
        )
        corrida = cur.fetchone()[0]
        # HU 6 de HITL (0033): los documentos que usó, para saber después si alguno cambió. Solo los de su organización.
        if usados:
            cur.execute(
                "INSERT INTO nexus.processRunDocuments (processRunId, documentId) "
                f"SELECT DISTINCT ?, documentId FROM nexus.documents WHERE tenant = ? AND publicId IN ({', '.join('?' * len(usados))})",
                corrida, tenant, *usados,
            )
        for f in finales:
            cur.execute(
                "INSERT INTO nexus.processRunFinalValues (processRunId, position, nodeId, name, kind, family, status, valueText, valueJson, origin) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                corrida, f["position"], f["nodeId"], f["name"], f["kind"], f["family"], f["status"], f["valueText"], f["valueJson"], f["origin"],
            )
    return obtener(tenant, publico) or {}


# ── Leer ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────

_COLUMNAS = (
    "r.processRunId, r.publicId, r.caseId, r.caseName, r.virtualCaseId, r.virtualCaseName, r.virtualCaseTypeName, r.processId, r.processName, "
    "r.processRevision, r.outcomeCase, r.outcomeText, r.status, r.executedAt, r.executedBy, r.unreviewedCount, r.decisionRequired, "
    "dd.kind AS decisionKind, dd.finalCase, dd.finalText, dd.justification, dd.decidedBy, dd.decidedAt, "
    "r.verifiedDocumentId, vd.originalName AS verifiedDocumentName"
)
#: La ejecución con su decisión, si la tiene (HU 7 de HITL, 0034: a lo más una), y con el nombre del documento que verificó, si es una verificación
#: (NEX-678, 0042: `verifiedDocumentId` guarda el id público del documento, sin llave foránea, como el resto de la foto).
_DESDE = (
    "nexus.processRuns r LEFT JOIN nexus.processRunDecisions dd ON dd.processRunId = r.processRunId "
    "LEFT JOIN nexus.documents vd ON vd.tenant = r.tenant AND vd.publicId = r.verifiedDocumentId"
)
_RESUMEN = f"SELECT {_COLUMNAS} FROM {_DESDE}"


def _quien(guid: str, cache: dict[str, dict]) -> dict:
    """Quién la ejecutó: su id y, si todavía se puede leer, su nombre (el historial guarda el id; los nombres cambian)."""
    if guid not in cache:
        nombre = None
        try:
            from servicios import usuarios

            u = usuarios.por_guid(guid)
            nombre = (" ".join(x for x in (u.get("nombre"), u.get("apellidos")) if x).strip()) or u.get("email") or None
        except Exception:  # noqa: BLE001 — el nombre es un adorno: sin él, la ejecución se muestra igual
            nombre = None
        cache[guid] = {"id": guid, "nombre": nombre}
    return cache[guid]


def _sin_revisar(valor: Any) -> int | None:
    """Cuántos documentos pedían revisión al ejecutarse, de `detalle.sinRevisar` (una lista de `{id, nombre}`). Sin ella, `None`: no se sabe."""
    if not isinstance(valor, list) or len(valor) > MAX_USADOS or not all(isinstance(x, dict) and isinstance(x.get("id"), str) for x in valor):
        return None
    return len({x["id"] for x in valor})


#: El orden en que se dice un cambio cuando dos pasaron en el mismo instante (volver a procesar clasifica y extrae casi a la vez).
_CAMBIOS = ("descartado", "corregido", "procesado", "clasificado")


def _desactualizadas(cur, filas: list[dict]) -> dict[int, dict]:
    """HU 6 de HITL: de cada ejecución, los documentos que usó y que cambiaron DESPUÉS de correrse, con su cambio más reciente: `corregido` (alguien
    corrigió un campo), `procesado` (se volvió a extraer), `clasificado` (se volvió a clasificar) o `descartado` (salió de ESE expediente y no ha
    vuelto). Las que no tienen nada no aparecen.

    Que una persona CONFIRME el tipo que el documento ya tenía no es un cambio (NEX-676), como no lo es un «Está bien»: la ejecución usó ese mismo tipo y esos
    mismos datos."""
    ids = [int(f["processRunId"]) for f in filas]
    if not ids:
        return {}
    cur.execute(
        "SELECT u.processRunId, d.publicId, d.originalName, ev.cambio, ev.en "
        "FROM nexus.processRunDocuments u JOIN nexus.processRuns r ON r.processRunId = u.processRunId "
        "JOIN nexus.documents d ON d.documentId = u.documentId "
        "CROSS APPLY ("
        "  SELECT 'descartado' AS cambio, x.discardedAt AS en FROM nexus.caseDocumentDiscards x JOIN nexus.cases c ON c.caseId = x.caseId "
        "    WHERE x.documentId = u.documentId AND c.publicId = r.caseId AND c.tenant = r.tenant AND x.discardedAt > r.executedAt AND x.restoredAt IS NULL "
        "  UNION ALL SELECT 'corregido', fc.correctedAt FROM nexus.fieldCorrections fc JOIN nexus.entityFacts f ON f.factId = fc.factId "
        "    JOIN nexus.extractionRuns er ON er.runId = f.runId WHERE er.documentId = u.documentId AND fc.correctedAt > r.executedAt "
        "  UNION ALL SELECT 'procesado', er.finishedAt FROM nexus.extractionRuns er "
        "    WHERE er.documentId = u.documentId AND er.status IN ('ok', 'no_reconocido') AND er.finishedAt > r.executedAt "
        "  UNION ALL SELECT 'clasificado', cl.classifiedAt FROM nexus.documentClassifications cl WHERE cl.documentId = u.documentId AND cl.classifiedAt > r.executedAt "
        # Una persona que repite el tipo de la clasificación anterior solo lo está confirmando.
        "    AND NOT EXISTS (SELECT 1 FROM nexus.documentClassifications pr WHERE cl.source = 'persona' AND pr.category = cl.category AND pr.classificationId = "
        "      (SELECT MAX(q.classificationId) FROM nexus.documentClassifications q WHERE q.documentId = cl.documentId AND q.classificationId < cl.classificationId))"
        f") ev WHERE u.processRunId IN ({', '.join('?' * len(ids))})",
        *ids,
    )
    por_corrida: dict[int, dict[str, dict]] = {}
    for corrida, doc_id, nombre, cambio, en in cur.fetchall():
        docs = por_corrida.setdefault(int(corrida), {})
        antes = docs.get(doc_id)
        if antes is None or en > antes["_en"] or (en == antes["_en"] and _CAMBIOS.index(cambio) < _CAMBIOS.index(antes["cambio"])):
            docs[doc_id] = {"id": doc_id, "nombre": nombre, "cambio": cambio, "_en": en}
    return {
        corrida: {"documentos": [{"id": x["id"], "nombre": x["nombre"], "cambio": x["cambio"], "en": momento(x["_en"])} for x in sorted(docs.values(), key=lambda x: x["_en"], reverse=True)]}
        for corrida, docs in por_corrida.items()
    }


def _resumen(f: dict, cache: dict[str, dict], desactualizadas: dict[int, dict] | None = None) -> dict:
    return {
        "id": f["publicId"],
        "ejecutadaEn": momento(f["executedAt"]),
        "ejecutadaPor": _quien(f["executedBy"], cache),
        "expediente": {"id": f["caseId"], "nombre": f["caseName"]},
        # Solo las de antes del 2026-11-05 traen virtual (la foto de aquel momento); las nuevas, `null`.
        "virtual": {"id": f["virtualCaseId"], "nombre": f["virtualCaseName"], "tipoNombre": f["virtualCaseTypeName"]} if f["virtualCaseId"] is not None else None,
        "proceso": {"id": f["processId"], "nombre": f["processName"], "revision": int(f["processRevision"])},
        "resultado": {"caso": f["outcomeCase"], "texto": f["outcomeText"]},
        "estado": f["status"],
        # HU 6 de HITL (0033): cuántos documentos pedían revisión al correrla (`null`: de antes, no se sabe) y si ya no refleja el expediente.
        "sinRevisar": int(f["unreviewedCount"]) if f.get("unreviewedCount") is not None else None,
        "desactualizada": (desactualizadas or {}).get(int(f["processRunId"])),
        # HU 7 de HITL (0034): si terminó en una salida que pedía decisión, la decisión (o el cuestionamiento) que se tomó, y si sigue por decidir.
        "requiereDecision": bool(f.get("decisionRequired")),
        "decision": _decision(f, cache),
        "porDecidir": bool(f.get("decisionRequired")) and f.get("decisionKind") is None,
        # NEX-678 (0042): el documento que verificó, si es la verificación de uno (la que corre al cargarlo); `null` en las demás.
        "documento": {"id": f["verifiedDocumentId"], "nombre": f.get("verifiedDocumentName")} if f.get("verifiedDocumentId") else None,
    }


def _decision(f: dict, cache: dict[str, dict]) -> dict | None:
    """La decisión de una ejecución, como se lee: el tipo, el resultado original (el de la foto) y el final, la justificación, quién y cuándo."""
    if f.get("decisionKind") is None:
        return None
    return {
        "tipo": f["decisionKind"],
        "original": {"caso": f["outcomeCase"], "texto": f["outcomeText"]},
        "final": {"caso": f["finalCase"], "texto": f["finalText"]},
        "justificacion": f["justification"],
        "por": _quien(f["decidedBy"], cache),
        "en": momento(f["decidedAt"]),
    }


def _marcadas(datos: dict) -> list[str]:
    """Las salidas del Resultado marcadas «Requiere decisión humana» (`decidir`), de un dibujo de proceso. Sin Resultado o sin marcas, ninguna."""
    nodos = _nodos(datos, "resultado-final")
    if len(nodos) != 1:
        return []
    marcadas = (nodos[0].get("data") or {}).get("decidir")
    return [c for c in CASOS if isinstance(marcadas, list) and c in marcadas]


def salidas(datos: dict) -> list[dict]:
    """Las salidas que tenía el proceso (de su foto): cada caso con su palabra y si pedía decisión humana. `alerta` solo si el proceso la usaba
    (su palabra guardada o el cable a la entrada «Alerta»)."""
    nodos = _nodos(datos, "resultado-final")
    if len(nodos) != 1:
        return []
    data = nodos[0].get("data") or {}
    marcadas = _marcadas(datos)
    fuera: list[dict] = []
    for caso in ("si", "alerta", "no", "sin"):
        palabra = data.get(caso)
        if caso == "alerta" and palabra is None and _tiene_entrada_alerta(datos, nodos[0].get("id")):
            palabra = PALABRA_ALERTA_POR_OMISION
        if isinstance(palabra, str) and palabra.strip():
            fuera.append({"caso": caso, "texto": palabra.strip(), "requiereDecision": caso in marcadas})
    return fuera


def _valores(nombre: str, valor: object, largo: int = 63) -> list[str]:
    """Un filtro de lista como lista de textos, sin repetidos ni vacíos: `None` son ninguno y un texto suelto es uno solo. Más del tope, se rechaza."""
    if valor is None:
        return []
    crudo = [valor] if isinstance(valor, str) else list(valor)  # type: ignore[call-overload]
    limpios = list(dict.fromkeys(v[:largo] for v in crudo if isinstance(v, str) and v))
    if len(limpios) > MAX_FILTROS:
        raise ValueError(f"El filtro «{nombre}» admite hasta {MAX_FILTROS} valores.")
    return limpios


def _instante(valor: datetime | None) -> datetime | None:
    """Un instante de la petición como lo guarda la base (`executedAt`): hora UTC y sin zona. Uno que llega sin zona se toma por UTC."""
    if valor is None:
        return None
    return valor.astimezone(timezone.utc).replace(tzinfo=None) if valor.tzinfo else valor


def listar(
    tenant: str,
    expediente: str | None = None,
    proceso: str | list[str] | None = None,
    limite: int = LIMITE_POR_OMISION,
    antes: str | None = None,
    *,
    persona: list[str] | None = None,
    caso: list[str] | None = None,
    desde: datetime | None = None,
    hasta: datetime | None = None,
) -> dict:
    """El historial de la organización, de la más reciente a la más antigua. Filtros opcionales, que se combinan con Y: `expediente` (un id),
    `proceso` y `persona` (uno o varios ids: basta con que sea de UNO), `caso` (`si`, `no`, `sin` o `alerta`, uno o varios: cómo terminó) y el rango de fechas, `desde`
    (incluido) y `hasta` (NO incluido; sin zona se toma por UTC). `limite` (1 a 200) es cuántas entrega; `antes` es el id de la última que ya se vio, para
    pedir las siguientes. Devuelve `{ejecuciones, total, hayMas}`: `total` cuenta todas las que cumplen los filtros. Sin base: vacío. Un filtro que no
    vale (un caso que no existe, más de `MAX_FILTROS` valores) es `ValueError`."""
    procesos = _valores("proceso", proceso)
    personas = _valores("persona", persona, 254)
    casos = _valores("caso", caso)
    for un_caso in casos:
        if un_caso not in CASOS:
            raise ValueError("El caso de una ejecución es «si», «no», «sin» o «alerta».")
    if not SQLSERVER_HOST:
        return {"ejecuciones": [], "total": 0, "hayMas": False}
    tablas = _tablas()
    limite = max(1, min(int(limite), LIMITE_MAXIMO))
    condiciones, parametros = ["r.tenant = ?"], [tenant]
    if expediente:
        condiciones.append("r.caseId = ?")
        parametros.append(expediente[:63])
    for columna, valores in (("r.processId", procesos), ("r.executedBy", personas), ("r.outcomeCase", casos)):
        if valores:
            condiciones.append(f"{columna} IN ({', '.join('?' * len(valores))})")
            parametros.extend(valores)
    for operador, instante in ((">=", _instante(desde)), ("<", _instante(hasta))):
        if instante is not None:
            condiciones.append(f"r.executedAt {operador} ?")
            parametros.append(instante)
    donde = " AND ".join(condiciones)
    with tablas.lectura() as cur:
        cur.execute(f"SELECT count(*) FROM nexus.processRuns r WHERE {donde}", *parametros)
        total = int(cur.fetchone()[0])
        extra, extra_parametros = "", []
        if antes:
            extra, extra_parametros = " AND r.processRunId < (SELECT processRunId FROM nexus.processRuns WHERE publicId = ? AND tenant = ?)", [antes[:63], tenant]
        cur.execute(f"{_RESUMEN} WHERE {donde}{extra} ORDER BY r.processRunId DESC OFFSET 0 ROWS FETCH NEXT ? ROWS ONLY", *parametros, *extra_parametros, limite + 1)
        filas = tablas.filas(cur)
        desactualizadas = _desactualizadas(cur, filas[:limite])
    cache: dict[str, dict] = {}
    return {"ejecuciones": [_resumen(f, cache, desactualizadas) for f in filas[:limite]], "total": total, "hayMas": len(filas) > limite}


def _sin_acentos(texto: str) -> str:
    """Para ordenar nombres como se leen: sin mayúsculas ni acentos (Álvaro entre Alberto y Beatriz, no después de Zoé)."""
    return "".join(c for c in unicodedata.normalize("NFKD", texto.casefold()) if not unicodedata.combining(c))


def opciones_de_filtro(tenant: str) -> dict:
    """Lo que se puede elegir para filtrar el historial: `procesos` (id y nombre) y `personas` (id y nombre, `None` si ya no se puede leer), cada lista por
    orden de nombre. Salen de lo que ESTÁ en el historial y no del catálogo vivo (un proceso borrado, o alguien que ya no está, siguen en la foto). Cada
    proceso lleva el nombre de su ejecución más reciente, que es el que tiene ahora si se renombró. Sin base: vacío."""
    if not SQLSERVER_HOST:
        return {"procesos": [], "personas": []}
    tablas = _tablas()
    with tablas.lectura() as cur:
        cur.execute(
            "SELECT r.processId, r.processName FROM nexus.processRuns r "
            "JOIN (SELECT processId, MAX(processRunId) AS ultima FROM nexus.processRuns WHERE tenant = ? GROUP BY processId) u ON u.ultima = r.processRunId",
            tenant,
        )
        procesos = [{"id": f["processId"], "nombre": f["processName"]} for f in tablas.filas(cur)]
        cur.execute("SELECT DISTINCT executedBy FROM nexus.processRuns WHERE tenant = ?", tenant)
        guids = [f["executedBy"] for f in tablas.filas(cur)]
    cache: dict[str, dict] = {}
    personas = [_quien(g, cache) for g in guids]
    procesos.sort(key=lambda p: (_sin_acentos(p["nombre"]), p["id"]))
    personas.sort(key=lambda p: (p["nombre"] is None, _sin_acentos(p["nombre"] or ""), p["id"]))
    return {"procesos": procesos, "personas": personas}


def verificaciones_de(tenant: str, expediente_id: object) -> dict[str, dict]:
    """Historia B (NEX-678): la verificación MÁS RECIENTE de cada documento de un expediente, por el id del documento. Una verificación es una ejecución
    que se guardó con su `documentoId` (la que corre sola al cargar un documento cuyo tipo documental la tiene configurada, o su reintento).

    Cada una: `{ejecucionId, proceso: {id, nombre}, caso, texto, ejecutadaEn, causa, decision, porDecidir, desactualizada}`. `caso` es con el que terminó
    (`si`, `alerta`, `no` o `sin`) y `texto` la palabra del proceso; `causa` es lo que la corrida dejó dicho de por qué no pudo decidir
    (`detalle.verificacion.causa`: «La API no respondió…», «Credencial vencida…»), `None` si decidió; `decision` es el resultado final que alguien le dio
    después (`{caso, texto}`), si lo hay; `desactualizada`, los documentos que usó y que cambiaron desde entonces (como en el historial: un dato que se
    corrigió, otra extracción, otro tipo), `None` si ninguno: el veredicto ya no es de lo que el documento dice hoy. Sin base, o si el expediente no tiene
    ninguna: vacío. La ejecución completa (qué se consultó, qué respondió, qué regla se aplicó) se abre con `obtener(ejecucionId)`."""
    if not SQLSERVER_HOST or not isinstance(expediente_id, str):
        return {}
    tablas = _tablas()
    with tablas.lectura() as cur:
        cur.execute(
            "SELECT r.processRunId, r.publicId, r.processId, r.processName, r.outcomeCase, r.outcomeText, r.executedAt, r.decisionRequired, r.verifiedDocumentId, "
            "JSON_VALUE(r.detailJson, '$.verificacion.causa') AS causa, dd.kind AS decisionKind, dd.finalCase, dd.finalText "
            "FROM nexus.processRuns r "
            "JOIN (SELECT MAX(processRunId) AS ultima FROM nexus.processRuns "
            "      WHERE tenant = ? AND caseId = ? AND verifiedDocumentId IS NOT NULL GROUP BY verifiedDocumentId) u ON u.ultima = r.processRunId "
            "LEFT JOIN nexus.processRunDecisions dd ON dd.processRunId = r.processRunId",
            tenant, expediente_id[:63],
        )
        filas = tablas.filas(cur)
        desactualizadas = _desactualizadas(cur, filas)
    return {
        f["verifiedDocumentId"]: {
            "ejecucionId": f["publicId"],
            "proceso": {"id": f["processId"], "nombre": f["processName"]},
            "caso": f["outcomeCase"],
            "texto": f["outcomeText"],
            "ejecutadaEn": momento(f["executedAt"]),
            "causa": f["causa"],
            "decision": {"caso": f["finalCase"], "texto": f["finalText"]} if f["decisionKind"] is not None else None,
            "porDecidir": bool(f["decisionRequired"]) and f["decisionKind"] is None,
            "desactualizada": desactualizadas.get(int(f["processRunId"])),
        }
        for f in filas
    }


def obtener(tenant: str, ejecucion_id: object) -> dict | None:
    """Una ejecución completa: su resumen, la lista de valores finales (en el orden del proceso), la foto de cómo salió cada regla (`detalle`) y el
    proceso tal como estaba (`definicion`). `None` si no es de esa organización (o no existe: no se distingue)."""
    if not SQLSERVER_HOST or not isinstance(ejecucion_id, str):
        return None
    tablas = _tablas()
    with tablas.lectura() as cur:
        cur.execute(
            f"SELECT {_COLUMNAS}, r.detailJson, r.definitionJson FROM {_DESDE} WHERE r.tenant = ? AND r.publicId = ?", tenant, ejecucion_id[:63]
        )
        f = tablas.una(cur)
        if f is None:
            return None
        cur.execute(
            "SELECT position, nodeId, name, kind, family, status, valueText, valueJson, origin FROM nexus.processRunFinalValues "
            "WHERE processRunId = ? ORDER BY position",
            f["processRunId"],
        )
        finales = tablas.filas(cur)
        desactualizadas = _desactualizadas(cur, [f])
    return {
        **_resumen(f, {}, desactualizadas),
        "valoresFinales": [
            {
                "nodoId": v["nodeId"],
                "nombre": v["name"],
                "forma": v["kind"],
                "familia": v["family"],
                "estado": v["status"],
                "valor": v["valueText"],
                "lista": json.loads(v["valueJson"]) if v["valueJson"] else None,
                "origen": v["origin"],
            }
            for v in finales
        ],
        "detalle": json.loads(f["detailJson"]),
        "definicion": (definicion := json.loads(f["definitionJson"])),
        # HU 7 de HITL: las salidas del proceso tal como estaba, para elegir el resultado final.
        "salidas": salidas(definicion) if isinstance(definicion, dict) else [],
    }


def decidir(tenant: str, por: str, ejecucion_id: object, caso: object, justificacion: object) -> dict:
    """HU 7 de HITL (0034): guarda el resultado final de una ejecución y la devuelve como se ve al abrirla. `caso` es una de las salidas del proceso
    (de su foto), que no puede ser una marcada «Requiere decisión humana» ni la misma con que terminó; `justificacion` es obligatoria. Si la ejecución
    pedía decisión queda como `decision`; si no, como `cuestionamiento`. `NoEncontrado("ejecucion")` si no es de la organización; `YaDecidida` si ya
    tiene una; `DecisionInvalida` si el caso o la justificación no sirven."""
    if not isinstance(ejecucion_id, str):
        raise NoEncontrado("ejecucion")
    if not isinstance(justificacion, str) or not " ".join(justificacion.split()):
        raise DecisionInvalida("Escribe por qué eliges ese resultado.")
    limpia = justificacion.strip()
    if len(limpia) > MAX_JUSTIFICACION:
        raise DecisionInvalida(f"La justificación admite hasta {MAX_JUSTIFICACION} caracteres.")
    tablas = _tablas()
    with tablas.transaccion() as cur:
        cur.execute(
            "SELECT r.processRunId, r.outcomeCase, r.decisionRequired, r.definitionJson FROM nexus.processRuns r WITH (UPDLOCK, HOLDLOCK) "
            "WHERE r.tenant = ? AND r.publicId = ?",
            tenant, ejecucion_id[:63],
        )
        f = tablas.una(cur)
        if f is None:
            raise NoEncontrado("ejecucion")
        cur.execute("SELECT 1 FROM nexus.processRunDecisions WHERE processRunId = ?", f["processRunId"])
        if cur.fetchone() is not None:
            raise YaDecidida()
        try:
            definicion = json.loads(f["definitionJson"])
        except (TypeError, ValueError):
            definicion = None
        opciones = {s["caso"]: s for s in (salidas(definicion) if isinstance(definicion, dict) else [])}
        elegida = opciones.get(caso) if isinstance(caso, str) else None
        if elegida is None:
            raise DecisionInvalida("Ese resultado no es una de las salidas del proceso.")
        if elegida["requiereDecision"]:
            raise DecisionInvalida("Ese resultado también requiere decisión: elige uno que la resuelva.")
        if caso == f["outcomeCase"]:
            raise DecisionInvalida("Ese ya es el resultado de la ejecución: elige otro.")
        cur.execute(
            "INSERT INTO nexus.processRunDecisions (processRunId, kind, finalCase, finalText, justification, decidedBy) VALUES (?, ?, ?, ?, ?, ?)",
            f["processRunId"], "decision" if f["decisionRequired"] else "cuestionamiento", caso, elegida["texto"], limpia, por,
        )
    return obtener(tenant, ejecucion_id) or {}

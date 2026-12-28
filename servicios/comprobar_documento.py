"""¿Es el documento, una hoja con sus datos, o algo que dice ser una muestra? Comprobación DESPUÉS de clasificar (Moibe, 2026-12-21 y 2026-12-27).

El caso que lo motivó: en staging se subió por error el PDF del «Registro de OT» de un pasaporte (lo que baja la propia aplicación: una hoja con
«Documento detectado: Pasaporte» y sus campos con sus valores) y el clasificador lo reconoció como Pasaporte. Reproducido en dev con el clasificador
de Dorama: esa hoja, la misma sin la palabra «Pasaporte», una hoja cualquiera con los datos escritos y una foto de la hoja salieron TODAS como
Pasaporte con 99.65 a 100 % de confianza. El clasificador de Document AI decide por lo que DICE el texto; una hoja que trae los datos de un pasaporte
le parece un pasaporte, y el umbral de confianza no la detiene.

Aquí, cuando el clasificador reconoce un tipo, se le pregunta a Gemini (con el archivo y la descripción del tipo) si el archivo ES ese documento
(original, foto, escaneo, fotocopia o PDF digital) o una TRANSCRIPCIÓN de sus datos (el resultado de procesarlo en un sistema, una hoja donde
alguien capturó sus datos, una captura de pantalla). Si es lo segundo, la clasificación se vuelve «sin tipo» (`otro`) con un `motivo` que lo explica,
y el tipo que había propuesto el clasificador queda como el más cercano: así no se le extraen datos como si fuera el documento, cuenta entre los que
necesitan revisión y una persona puede elegirle el tipo si de verdad lo era.

## Lo que se midió antes de cablearlo (2026-12-21, `gemini-3.1-flash-lite`)

- **Mejorar descripciones no basta** (clasificadores temporales iguales al de Dorama, borrados al terminar): ni la descripción del Pasaporte, ni una
  categoría `otro` que nombra las hojas con datos, ni una frase añadida a cada tipo hicieron que el «Registro de OT» dejara de salir Pasaporte; las
  dos últimas atraparon las otras hojas, pero mandaron a `otro` una tarjeta de pasaporte legítima.
- Primera pregunta a Gemini («¿es el documento?», sí/no): acertó las hojas, pero rechazó 4 de 10 identificaciones legítimas por verse «como un
  diseño gráfico que simula una credencial»: juzgaba AUTENTICIDAD. Segunda (clase de página, sin juzgar autenticidad): 14 de 14, pero un tipo que
  por naturaleza ES un reporte (recibo, constancia, estado de cuenta) se habría podido tomar por «reporte de un sistema».
- **La pregunta de aquí es RELATIVA AL TIPO** («¿es un X, o una transcripción de los datos de uno?») y dice que un X que por naturaleza es reporte,
  formato o tabla ES el documento: 34 de 34 archivos bien en dos corridas cada uno: 6 hojas (los «Registro de OT» de un pasaporte, de un recibo
  de prima y de un reporte de asistencia; una foto de la hoja; una hoja con datos sin nada de la aplicación) y 28 documentos de 25 tipos, entre
  ellos constancia de situación fiscal, estados financieros, solicitud de seguro, formato de reclamación y reporte de asistencia. Mediana 1.0 s,
  máximo 5.5 s. Son documentos de prueba (sin datos reales): con documentos reales se debe seguir midiendo.

## Si el propio archivo dice que es una muestra o una prueba (Moibe, 2026-12-27)

El caso: una hoja blanca con los renglones de un INE, un retrato dibujado y los letreros «DOCUMENTO DE PRUEBA QA - SIN VALIDEZ OFICIAL» y «No es una
identificación» (QA-ADV-01F) quedó como «INE2» con 77.71 %. Sin los letreros sí se detenía, y sin el retrato casi siempre; con las dos cosas la pregunta de
arriba contestaba «el documento» 8 de 8 veces, porque se le pide no juzgar si es auténtico. Comparar el formato la detiene, pero solo en los tipos con ejemplos.

Por eso hay una SEGUNDA pregunta, que va a la vez que la otra: qué avisos trae el archivo sobre sí mismo y de qué clase es cada uno
(`PREGUNTA_DEL_LETRERO`). Si uno dice que es una muestra, un ejemplo o una prueba, o que no tiene validez, queda sin tipo con ese motivo, aunque parezca el
documento. Lo que enseñó medir, todo con archivos ficticios:

- **Va aparte y no nombra el tipo.** Como cuarta clase de la pregunta de arriba atrapaba las hojas, pero marcaba 7 de 18 copias y avisos normales, y documentos
  buenos con nombres como «Municipio Ejemplo». Cambiar la de arriba para que decidiera por el aspecto rechazaba de 29 a 43 de 170 documentos buenos.
- **Pide la lista de los avisos, y les da una clase también a los que no cuentan** (`AVISOS`). Pidiendo uno solo, el nombre de una clínica tapaba el letrero de la
  segunda página; sin esas clases, «esta cotización no es una póliza» contaba como letrero.
- **El código descarta lo que Gemini a veces confunde** (`cuenta_como_muestra`): un nombre propio («Clínica Médica del Sureste Ejemplo») y la copia que avisa
  que no vale como el original. Las copias sí se reciben.
- **Resultado:** 215 archivos, dos o tres veces cada uno, sin un solo error en 439 respuestas: 63 con letrero (marca de agua, sello, letra chica, en inglés,
  escrito a mano, de lado, en la segunda página, una foto chueca de la hoja), 70 con avisos normales o nombres que se les parecen y 82 sin ninguno. De los 40 que
  se hicieron aparte para comprobarla, 39 salieron bien a la primera; el otro era una copia, y de ahí salió su regla. Con las dos preguntas juntas, 154 de 155
  hojas y muestras detenidas y 257 de 261 documentos intactos; los 4 (dos actas, una identificación y una tarjeta de circulación nuestras) son una tabla con
  datos, y ya los detenía la pregunta de arriba. Mediana 1.1 s; al medir, no más de unas 8 preguntas a la vez: de más, Google pide esperar (429).

No cuentan «copia», «cancelado», «borrador», «proforma», «no es una factura», «sin validez fiscal» ni «consulta informativa, sin validez oficial»: los traen
documentos normales. El texto de los avisos no se guarda, no se contesta ni se registra: puede traer datos de la persona. Si se cambia la pregunta, hay que
volver a medirla: arreglar una leyenda movía otra.

## Reglas

- NUNCA tumba la clasificación: si Gemini no está, tarda más de `ESPERA_S`, falla o contesta algo que no se entiende, se queda lo que dijo el
  clasificador y solo se registra en el log. Es una red de seguridad, no un paso obligatorio. Cada pregunta vale por su lado: que una no conteste no quita la otra.
- Solo se pregunta cuando hay un tipo reconocido (con `otro` no hay nada que comprobar) y el formato lo lee Gemini (PDF, JPG, PNG; el TIFF no).
- De un PDF se mandan solo sus primeras `PAGINAS` páginas, las mismas que mira el clasificador (`ia.PAGINAS_PARA_CLASIFICAR`).
- El `motivo` lo escribimos nosotros, nunca el texto de Gemini: no puede traer datos de la persona ni nombrar proveedores.
- `COMPROBAR_DOCUMENTO=0` en el `.env` lo apaga (las pruebas del back lo apagan en `pruebas_sql.preparar`; la suya lo enciende).

## Si el tipo tiene ejemplos de referencia activos, no se pregunta si es una hoja (NEX-677, 2026-12-25)

Con ejemplos activos el formato del documento se COMPARA contra ellos al leerlo (`servicios/verificar_formato.py`), que es mejor evidencia que preguntar sin haber
visto uno bueno. Y la historia pide otra salida: un documento con los mismos datos y otro formato queda «En duda» con su tipo y su motivo, no sin tipo. Los
tipos sin ejemplos activos siguen como arriba. Los letreros sí se buscan siempre: un ejemplar de muestra tiene el formato del documento, y pasaría por bueno.

## También cuando el tipo lo elige una persona (NEX-676, 2026-12-25)

Elegir el tipo a mano no se salta la comprobación: `motivo_a_mano` hace la MISMA pregunta antes de leer el documento con el tipo elegido. Aquí nunca le
quita el tipo —decide la persona—; lo que encuentre (también un letrero) queda como motivo para quien revise (`datos_extraidos`, `verificacion.tipoAMano`), y
se dice también «No parece un X». Medido ese día con 50 pares de archivo y tipo, dos veces cada uno: 0 avisos en 30 documentos legítimos con su tipo, 7 de 7
hojas con datos y 6 de 10 documentos con el tipo equivocado. Dos preguntas hechas para este caso («una persona dijo que es un X…») atrapaban más tipos
equivocados (10 y 8 de 10), pero contradecían a una persona que tenía razón (la tarjeta de pasaporte, la copia de un INE junto a su pasaporte), y por eso se
quedó la de siempre. Si la descripción del tipo no dice nada útil («Identificación cliente»), una hoja con sus datos se le puede ir: por eso todo tipo elegido
a mano pasa a revisión, haya motivo o no.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from typing import Any

from starlette.concurrency import run_in_threadpool

from config import COMPROBAR_DOCUMENTO
from servicios import gemini, ia, tipos_documentales
from servicios.esquema import CATEGORIA_OTRO, normalizar_nombre
from servicios.ubicar_campos import ErrorUbicar, _preguntar

logger = logging.getLogger(__name__)

#: Cuánto se le espera a Gemini, con todo y reintentos. Lo normal son 1 o 2 s; si se pasa, se queda lo que dijo el clasificador.
ESPERA_S = 20
#: Cada intento. Si se queda colgado, si Google pide esperar (429, muchas preguntas juntas) o si falla, se intenta otras dos veces, después de estas pausas.
INTENTO_S = 10
PAUSAS_REINTENTO_S = (1.0, 3.0)
#: Las páginas de un PDF que se mandan: las mismas que mira el clasificador.
PAGINAS = ia.PAGINAS_PARA_CLASIFICAR
#: Tope de tokens (el modelo razona antes de contestar; la respuesta son ~40, o ~250 si el archivo trae muchos avisos).
MAX_TOKENS = 2000

EL_DOCUMENTO = "el documento"
TRANSCRIPCION = "transcripción de sus datos"
OTRA_COSA = "otra cosa"
CLASES = [EL_DOCUMENTO, TRANSCRIPCION, OTRA_COSA]
#: Lo dice el propio archivo, en un letrero: sale de otra pregunta (`dice_que_es_muestra`), no de la del tipo.
MUESTRA = "muestra o prueba"

#: Lo que quita el tipo, con el motivo que ve la persona. «otra cosa» NO lo quita a propósito: decidir que un archivo es de OTRO tipo es trabajo del
#: clasificador, no de esta comprobación.
MOTIVOS = {
    TRANSCRIPCION: "Parece una hoja que solo transcribe los datos de un «{tipo}», no el documento mismo.",
    MUESTRA: "El propio archivo dice que es una muestra o una prueba, o que no tiene validez.",
}

#: Cuando el tipo lo eligió una persona (`motivo_a_mano`), lo que se le dice a quien revisa. Aquí «otra cosa» sí se dice: no decide nada, solo avisa.
MOTIVOS_A_MANO = {**MOTIVOS, OTRA_COSA: "No parece un «{tipo}»."}

_ESQUEMA = {
    "type": "OBJECT",
    "properties": {"clase": {"type": "STRING", "enum": CLASES}},
    "required": ["clase"],
}

ES_MUESTRA = "es una muestra, un ejemplo o una prueba"
SIN_VALIDEZ = "no tiene ninguna validez"
CONDICION = "vale con una condición o no sirve para otra cosa"
#: De qué clase puede ser un aviso. Solo las dos primeras marcan el archivo; las demás están para que lo que se les parece tenga dónde caer. Sin ellas,
#: «COPIA SIN VALOR», «este recibo no es una factura» o «Municipio Ejemplo» se tomaban por letreros de muestra.
AVISOS = [ES_MUESTRA, SIN_VALIDEZ, CONDICION, "es una copia", "para qué trámite se entrega", "cancelado o vencido", "parte de un nombre", "habla de otra cosa"]

#: No nombra el tipo: lo que un archivo dice de sí mismo no depende de cuál sea. Preguntado junto con lo del tipo se equivocaba mucho más.
PREGUNTA_DEL_LETRERO = (
    "Tu única tarea es encontrar si este archivo avisa que él mismo es una muestra, un ejemplo o una prueba, o que no tiene validez. NO juzgues si es "
    "auténtico o falso ni cómo se ve: solo cuenta lo que dice. En «avisos» pon los letreros, sellos, marcas de agua, títulos y notas de cualquiera de sus "
    "páginas, también los de letra chica, que podrían decir algo así, cada uno con su texto y su clase; empieza por los que hablan del archivo entero. Los "
    "renglones de un mismo sello van juntos, en un solo aviso; de un aviso largo, solo sus primeras 20 palabras. Si no hay ninguno, deja la lista vacía. Las "
    "clases: "
    f"«{ES_MUESTRA}»: avisa que él mismo, entero, es una muestra, un ejemplo, un espécimen, una demostración, una prueba o algo ficticio («MUESTRA», "
    "«SPECIMEN», «EJEMPLO», «DOCUMENTO DE PRUEBA», «datos ficticios»). "
    f"«{SIN_VALIDEZ}»: un letrero, un sello, una marca de agua o el título avisa que él mismo no es oficial o no vale («SIN VALIDEZ OFICIAL», «NO OFICIAL», "
    "«SIN VALOR LEGAL»). "
    f"«{CONDICION}»: las notas que traen los documentos normales: qué les falta para valer, qué otro documento no son, que solo informan, que son preliminares "
    "o que siguen un modelo registrado («no es válido sin firma», «sin valor si no lleva sello», «carece de validez si presenta tachaduras», «este recibo no "
    "es una factura», «no tiene validez fiscal», «no válido como identificación», «consulta informativa, sin validez oficial», «información preliminar, sin "
    "validez para trámites», «modelo de contrato registrado», «no negociable», «borrador», «proforma»). "
    "«es una copia»: dice que es una copia, o que como copia no vale lo que el original («COPIA», «COPIA SIN VALOR», «sin valor como original», «copia "
    "simple», «copia certificada», «representación impresa»). «para qué trámite se entrega»: «solo para trámite de seguro», «no válida para otros fines». "
    "«cancelado o vencido»: «CANCELADO». "
    "«parte de un nombre»: la palabra es parte del nombre de una persona, una empresa, una autoridad, un banco, una calle, una colonia, un municipio o una "
    "ciudad, también cuando ese nombre encabeza la página o es el dato de un renglón («Municipio Ejemplo», «Banco Ficticio», «Servicios Ejemplo, S.A. de "
    "C.V.», «Autoridad emisora ficticia»). "
    "«habla de otra cosa»: la palabra es el asunto del documento o parte de su contenido: una muestra de laboratorio, de mercancía o de firma, una prueba "
    "médica, de calidad o de entrega, un periodo de prueba, las pruebas de un juicio, la simulación de un crédito, un ejemplo que el documento da o menciona "
    "(cómo llenar un campo, cómo se calcula algo, un caso hipotético)."
)

_ESQUEMA_DEL_LETRERO = {
    "type": "OBJECT",
    "properties": {
        "avisos": {
            "type": "ARRAY",
            "maxItems": 10,
            "items": {
                "type": "OBJECT",
                "properties": {"texto": {"type": "STRING"}, "clase": {"type": "STRING", "enum": AVISOS}},
                "required": ["texto", "clase"],
                "propertyOrdering": ["texto", "clase"],
            },
        }
    },
    "required": ["avisos"],
}

#: Con estas palabras un archivo habla de sí mismo («Documento de Prueba», «Factura de Prueba», «Ejemplo de Constancia»): un letrero que las trae no es el
#: nombre de nadie, esté escrito como esté.
_HABLA_DE_SI = re.compile(
    r"\b(documento|archivo|formato|hoja|imagen|datos|copia|muestra|esp[eé]cimen|specimen|sample|demo|demostraci[oó]n|test|sin|no|not|solo|only|void)\b"
    r"|\b(de|para|como) (ejemplo|pruebas?)\b|^\W*(ejemplo|prueba)\b",
    re.I,
)


#: Una copia que avisa que no vale como el original («COPIA SIN VALIDEZ OFICIAL») sigue siendo copia del documento, y las copias sí se reciben.
_ES_COPIA = re.compile(r"\b(foto)?copia\b|\bduplicado\b", re.I)


def es_un_nombre(texto: str) -> bool:
    """«Clínica Médica del Sureste Ejemplo», «Suministro Eléctrico Ejemplo, S.A. de C.V.»: dos palabras o más, cada una con mayúscula, como se escribe un nombre
    propio. Gemini a veces los toma por un letrero; «MUESTRA», «EJEMPLO DE CONSTANCIA» o «Documento de Prueba» no se escriben así o hablan del archivo."""
    palabras = [p for p in re.findall(r"[^\W\d_]+", texto) if len(p) > 3]
    return len(palabras) > 1 and not texto.isupper() and all(p[0].isupper() for p in palabras) and not _HABLA_DE_SI.search(texto)


def cuenta_como_muestra(aviso: object) -> bool:
    """Un aviso de los que contesta Gemini, ¿dice que el archivo es una muestra o una prueba, o que no vale?"""
    if not isinstance(aviso, dict) or aviso.get("clase") not in (ES_MUESTRA, SIN_VALIDEZ):
        return False
    texto = str(aviso.get("texto") or "").strip()
    if not texto or es_un_nombre(texto):
        return False
    return aviso["clase"] == ES_MUESTRA or not _ES_COPIA.search(texto)


def _limpio(texto: object, tope: int) -> str:
    return " ".join(str(texto or "").replace("«", " ").replace("»", " ").split())[:tope].strip()


def armar_prompt(nombre: str, descripcion: str) -> str:
    """La pregunta, RELATIVA AL TIPO: «¿es un X, o una transcripción de los datos de uno?». Ver arriba por qué así."""
    nombre, descripcion = _limpio(nombre, 120), _limpio(descripcion, 600)
    return (
        f"Un clasificador de documentos dijo que este archivo es un «{nombre}». "
        + (f"Así describe la empresa ese tipo de documento: «{descripcion}». " if descripcion else "")
        + f"Tu única tarea es decir si el archivo ES un «{nombre}» o si es una TRANSCRIPCIÓN de los datos de uno. "
        f"«{EL_DOCUMENTO}»: el archivo es un «{nombre}» tal como se emite, en cualquier forma: original, foto, escaneo, fotocopia o PDF digital, aunque "
        f"venga junto con otros documentos. Si un «{nombre}» es por naturaleza un reporte, formato, recibo, estado de cuenta, constancia o tabla, entonces "
        "un reporte, formato o tabla así ES el documento. NO juzgues si es auténtico, original o falso, ni si la imagen parece hecha por computadora. "
        f"«{TRANSCRIPCION}»: el archivo NO es el «{nombre}», sino otra página que solo copia o enlista los datos de un «{nombre}»: por ejemplo el "
        "resultado de haberlo leído o procesado en un sistema (nombres de campos con sus valores, porcentajes de confianza, el nombre del archivo "
        "original), una ficha u hoja donde alguien capturó sus datos, o una captura de pantalla de un sistema que los muestra. "
        f"«{OTRA_COSA}»: ninguna de las dos. Si dudas, elige «{EL_DOCUMENTO}»."
    )


def primeras_paginas(contenido: bytes, paginas: int = PAGINAS) -> bytes:
    """Las primeras `paginas` páginas de un PDF. Si no se puede partir, el PDF tal cual (Gemini decide si lo lee)."""
    try:
        from pypdf import PdfReader, PdfWriter

        lector = PdfReader(io.BytesIO(contenido))
        if len(lector.pages) <= paginas:
            return contenido
        escritor = PdfWriter()
        for pagina in lector.pages[:paginas]:
            escritor.add_page(pagina)
        salida = io.BytesIO()
        escritor.write(salida)
        return salida.getvalue()
    except Exception:  # noqa: BLE001 — un PDF raro no debe impedir la pregunta
        return contenido


async def _contesta(contenido: bytes, mime: str, prompt: str, esquema: dict, que: str) -> dict | None:
    """Lo que contestó Gemini, ya leído, o `None` si no se pudo saber (sin servicio, falla, respuesta rara). NUNCA levanta."""

    async def intentar() -> object:
        for pausa in (*PAUSAS_REINTENTO_S, None):
            try:
                texto, _fin = await asyncio.wait_for(_preguntar(contenido, mime, prompt, esquema, que, "falló", "no disponible", MAX_TOKENS), INTENTO_S)
                return json.loads(texto)
            except asyncio.TimeoutError:
                if pausa is None:
                    raise
            except ErrorUbicar as exc:
                # 429: Google pide esperar. 502: falló la red o su servicio. Lo demás (sin credencial, un archivo que no pudo abrir) no cambia por insistir.
                if pausa is None or exc.rechazado or exc.status_code not in (429, 502):
                    raise
            await asyncio.sleep(pausa)
        return None

    try:
        respuesta = await asyncio.wait_for(intentar(), timeout=ESPERA_S)
    except (ErrorUbicar, asyncio.TimeoutError, ValueError) as exc:
        logger.warning("%s: no se pudo preguntar (%s); se queda lo que dijo el clasificador.", que, type(exc).__name__)
        return None
    except Exception:  # noqa: BLE001 — nunca tumba la clasificación
        logger.exception("%s: falla inesperada; se queda lo que dijo el clasificador.", que)
        return None
    return respuesta if isinstance(respuesta, dict) else None


async def dice_que_es_muestra(contenido: bytes, mime: str) -> bool | None:
    """¿El propio archivo avisa que es una muestra, un ejemplo o una prueba, o que no tiene validez? `None` si no se pudo saber. El texto de los avisos no se
    guarda ni se registra: puede traer datos de la persona."""
    respuesta = await _contesta(contenido, mime, PREGUNTA_DEL_LETRERO, _ESQUEMA_DEL_LETRERO, "Comprobar letreros")
    if respuesta is None or not isinstance(respuesta.get("avisos"), list):
        return None
    return any(cuenta_como_muestra(aviso) for aviso in respuesta["avisos"])


async def _clase_segun_el_tipo(contenido: bytes, mime: str, nombre: str, descripcion: str) -> str | None:
    """¿Es un X, o una transcripción de los datos de uno? Una de `CLASES`, o `None` si no se pudo saber."""
    clase = (await _contesta(contenido, mime, armar_prompt(nombre, descripcion), _ESQUEMA, "Comprobar documento") or {}).get("clase")
    return clase if clase in CLASES else None


async def clase_de_pagina(contenido: bytes, mime: str, nombre: str, descripcion: str, solo_letrero: bool = False) -> str | None:
    """Qué clase de página es: `MUESTRA` si el propio archivo lo dice; si no, una de `CLASES`. `None` si no se pudo saber (un formato que Gemini no lee, sin
    servicio, falla, respuesta rara). Las dos preguntas van a la vez. `solo_letrero`: no se pregunta por el tipo."""
    if mime not in gemini.MIME_PARA_GEMINI:
        return None
    if mime == "application/pdf":
        contenido = primeras_paginas(contenido)
    if len(contenido) > gemini.MAX_BYTES_DOCUMENTOS:
        return None
    if solo_letrero:
        return MUESTRA if await dice_que_es_muestra(contenido, mime) else None
    muestra, clase = await asyncio.gather(dice_que_es_muestra(contenido, mime), _clase_segun_el_tipo(contenido, mime, nombre, descripcion))
    return MUESTRA if muestra else clase


async def motivo_a_mano(contenido: bytes, mime: str, nombre: str, descripcion: str) -> str | None:
    """Por qué dudar del tipo que ELIGIÓ una persona (NEX-676), o `None` si parece el documento, no se pudo saber o está apagada. NUNCA levanta."""
    if not COMPROBAR_DOCUMENTO:
        return None
    clase = await clase_de_pagina(contenido, mime, nombre, descripcion)
    if clase not in MOTIVOS_A_MANO:
        return None
    logger.info("Comprobar documento: una persona eligió «%s», pero parece «%s»; se anota para la revisión.", nombre, clase)
    return MOTIVOS_A_MANO[clase].format(tipo=nombre)


def _se_compara(tenant: str, tipo_id: str) -> bool:
    """¿El formato de los documentos de este tipo se compara contra sus ejemplos (NEX-677)? Entonces aquí solo se buscan letreros. Nunca levanta."""
    from servicios import verificar_formato  # aquí y no arriba: ese módulo usa a éste

    try:
        return verificar_formato.hay_ejemplos_activos(tenant, (tipos_documentales.obtener(tenant, tipo_id) or {}).get("datos"))
    except Exception:  # noqa: BLE001
        logger.exception("Comprobar documento: no se pudo leer si el tipo %s tiene ejemplos activos; se pregunta.", tipo_id)
        return False


async def revisar(respuesta: dict[str, Any], contenido: bytes, mime: str, tenant: str) -> dict[str, Any]:
    """Lo que devolvió `ia.clasificar_documento`, comprobado. Si el archivo resulta ser una hoja con los datos del tipo reconocido, o dice de sí mismo que es
    una muestra o una prueba, devuelve `{"categoria": "otro", "confianza": None, "alternativas": [el tipo que se había reconocido, y las que ya traía],
    "motivo": …}`; en cualquier otro caso, `respuesta` tal cual. NUNCA levanta."""
    categoria = respuesta.get("categoria")
    if not COMPROBAR_DOCUMENTO or not isinstance(categoria, str) or not categoria or categoria == CATEGORIA_OTRO:
        return respuesta
    try:
        tipos = await run_in_threadpool(tipos_documentales.tipos_activos, tenant)
    except Exception:  # noqa: BLE001
        logger.exception("Comprobar documento: no se pudieron leer los tipos de %s; se queda lo que dijo el clasificador.", tenant)
        return respuesta
    tipo = next((t for t in tipos if normalizar_nombre(t["id"]) == categoria), None)
    if tipo is None:
        return respuesta
    compara = await run_in_threadpool(_se_compara, tenant, tipo["id"])
    clase = await clase_de_pagina(contenido, mime, tipo["nombre"], tipo.get("descripcion") or "", solo_letrero=compara)
    if clase not in MOTIVOS:
        return respuesta
    logger.info("Comprobar documento: el clasificador dijo «%s», pero es «%s»; queda sin tipo.", tipo["nombre"], clase)
    alternativas = [{"categoria": categoria, "confianza": respuesta.get("confianza")}] + [
        a for a in (respuesta.get("alternativas") or []) if isinstance(a, dict) and a.get("categoria") != categoria
    ]
    return {"categoria": CATEGORIA_OTRO, "confianza": None, "alternativas": alternativas, "motivo": MOTIVOS[clase].format(tipo=tipo["nombre"])}

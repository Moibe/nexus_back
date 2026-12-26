"""¿Es el documento, o una hoja con sus datos? Comprobación DESPUÉS de clasificar (Moibe, 2026-12-21).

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

## Reglas

- NUNCA tumba la clasificación: si Gemini no está, tarda más de `ESPERA_S`, falla o contesta algo que no se entiende, se queda lo que dijo el
  clasificador y solo se registra en el log. Es una red de seguridad, no un paso obligatorio.
- Solo se pregunta cuando hay un tipo reconocido (con `otro` no hay nada que comprobar) y el formato lo lee Gemini (PDF, JPG, PNG; el TIFF no).
- De un PDF se mandan solo sus primeras `PAGINAS` páginas, las mismas que mira el clasificador (`ia.PAGINAS_PARA_CLASIFICAR`).
- El `motivo` lo escribimos nosotros, nunca el texto de Gemini: no puede traer datos de la persona ni nombrar proveedores.
- `COMPROBAR_DOCUMENTO=0` en el `.env` lo apaga (las pruebas del back lo apagan en `pruebas_sql.preparar`; la suya lo enciende).

## Si el tipo tiene ejemplos de referencia activos, no se pregunta (NEX-677, 2026-12-25)

Con ejemplos activos el formato del documento se COMPARA contra ellos al leerlo (`servicios/verificar_formato.py`), que es mejor evidencia que preguntar sin haber
visto uno bueno. Y la historia pide otra salida: un documento con los mismos datos y otro formato queda «En duda» con su tipo y su motivo, no sin tipo. Los
tipos sin ejemplos activos siguen como arriba.

## También cuando el tipo lo elige una persona (NEX-676, 2026-12-25)

Elegir el tipo a mano no se salta la comprobación: `motivo_a_mano` hace la MISMA pregunta antes de leer el documento con el tipo elegido. Aquí nunca le
quita el tipo —decide la persona—; lo que encuentre queda como motivo para quien revise (`datos_extraidos`, `verificacion.tipoAMano`), y se dice también «No
parece un X». Medido ese día con 50 pares de archivo y tipo, dos veces cada uno: 0 avisos en 30 documentos legítimos con su tipo, 7 de 7 hojas con datos y 6 de
10 documentos con el tipo equivocado. Dos preguntas hechas para este caso («una persona dijo que es un X…») atrapaban más tipos equivocados (10 y 8 de
10), pero contradecían a una persona que tenía razón (la tarjeta de pasaporte, la copia de un INE junto a su pasaporte), y por eso se quedó la de siempre. Si
la descripción del tipo no dice nada útil («Identificación cliente»), una hoja con sus datos se le puede ir: por eso todo tipo elegido a mano pasa a
revisión, haya motivo o no.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from typing import Any

from starlette.concurrency import run_in_threadpool

from config import COMPROBAR_DOCUMENTO
from servicios import gemini, ia, tipos_documentales
from servicios.esquema import CATEGORIA_OTRO, normalizar_nombre
from servicios.ubicar_campos import ErrorUbicar, _preguntar

logger = logging.getLogger(__name__)

#: Cuánto se le espera a Gemini. Lo normal son 2 a 4 s; si se pasa, se queda lo que dijo el clasificador.
ESPERA_S = 20
#: Las páginas de un PDF que se mandan: las mismas que mira el clasificador.
PAGINAS = ia.PAGINAS_PARA_CLASIFICAR
#: Tope de tokens (el modelo razona antes de contestar; la respuesta son ~40).
MAX_TOKENS = 2000

EL_DOCUMENTO = "el documento"
TRANSCRIPCION = "transcripción de sus datos"
OTRA_COSA = "otra cosa"
CLASES = [EL_DOCUMENTO, TRANSCRIPCION, OTRA_COSA]

#: La única clase que quita el tipo, con el motivo que ve la persona. «otra cosa» NO lo quita a propósito: decidir que un archivo es de OTRO tipo es
#: trabajo del clasificador, no de esta comprobación.
MOTIVOS = {TRANSCRIPCION: "Parece una hoja que solo transcribe los datos de un «{tipo}», no el documento mismo."}

#: Cuando el tipo lo eligió una persona (`motivo_a_mano`), lo que se le dice a quien revisa. Aquí «otra cosa» sí se dice: no decide nada, solo avisa.
MOTIVOS_A_MANO = {**MOTIVOS, OTRA_COSA: "No parece un «{tipo}»."}

_ESQUEMA = {
    "type": "OBJECT",
    "properties": {"clase": {"type": "STRING", "enum": CLASES}},
    "required": ["clase"],
}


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


async def clase_de_pagina(contenido: bytes, mime: str, nombre: str, descripcion: str) -> str | None:
    """Qué clase de página es, según Gemini, o `None` si no se pudo saber (formato que no lee, sin servicio, falla, respuesta rara)."""
    if mime not in gemini.MIME_PARA_GEMINI:
        return None
    if mime == "application/pdf":
        contenido = primeras_paginas(contenido)
    if len(contenido) > gemini.MAX_BYTES_DOCUMENTOS:
        return None
    try:
        texto, _fin = await asyncio.wait_for(
            _preguntar(contenido, mime, armar_prompt(nombre, descripcion), _ESQUEMA, "Comprobar documento", "falló", "no disponible", MAX_TOKENS),
            timeout=ESPERA_S,
        )
        clase = json.loads(texto).get("clase")
    except (ErrorUbicar, asyncio.TimeoutError, ValueError, AttributeError) as exc:
        logger.warning("Comprobar documento: no se pudo preguntar (%s); se queda lo que dijo el clasificador.", type(exc).__name__)
        return None
    except Exception:  # noqa: BLE001 — nunca tumba la clasificación
        logger.exception("Comprobar documento: falla inesperada; se queda lo que dijo el clasificador.")
        return None
    return clase if clase in CLASES else None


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
    """¿El formato de los documentos de este tipo se compara contra sus ejemplos (NEX-677)? Entonces no hace falta preguntar aquí. Nunca levanta."""
    from servicios import verificar_formato  # aquí y no arriba: ese módulo usa a éste

    try:
        return verificar_formato.hay_ejemplos_activos(tenant, (tipos_documentales.obtener(tenant, tipo_id) or {}).get("datos"))
    except Exception:  # noqa: BLE001
        logger.exception("Comprobar documento: no se pudo leer si el tipo %s tiene ejemplos activos; se pregunta.", tipo_id)
        return False


async def revisar(respuesta: dict[str, Any], contenido: bytes, mime: str, tenant: str) -> dict[str, Any]:
    """Lo que devolvió `ia.clasificar_documento`, comprobado. Si el archivo resulta ser una hoja con los datos del tipo reconocido, devuelve
    `{"categoria": "otro", "confianza": None, "alternativas": [el tipo que se había reconocido, y las que ya traía], "motivo": …}`; en cualquier
    otro caso, `respuesta` tal cual. NUNCA levanta."""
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
    if await run_in_threadpool(_se_compara, tenant, tipo["id"]):
        return respuesta
    clase = await clase_de_pagina(contenido, mime, tipo["nombre"], tipo.get("descripcion") or "")
    if clase not in MOTIVOS:
        return respuesta
    logger.info("Comprobar documento: el clasificador dijo «%s», pero es «%s»; queda sin tipo.", tipo["nombre"], clase)
    alternativas = [{"categoria": categoria, "confianza": respuesta.get("confianza")}] + [
        a for a in (respuesta.get("alternativas") or []) if isinstance(a, dict) and a.get("categoria") != categoria
    ]
    return {"categoria": CATEGORIA_OTRO, "confianza": None, "alternativas": alternativas, "motivo": MOTIVOS[clase].format(tipo=tipo["nombre"])}

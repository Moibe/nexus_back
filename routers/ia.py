"""Dominio: IA (Google Document AI).

Capa HTTP de los endpoints que llaman a los procesadores de Document AI. Se
agrupan bajo el tag "IA" en Swagger para distinguirlos de un vistazo de los que
pegan a SQL Server.

Este archivo no sabe de Document AI: la autenticación, las URLs de procesador y
el parseo de la respuesta viven en `servicios.ia`.
"""

import asyncio
import logging
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile, status
from starlette.concurrency import run_in_threadpool

from config import MAX_SUBIDA_BYTES, MAX_SUBIDA_MB
from errores import ErrorDocumentAI, SinClasificador
from servicios import (
    aislamiento, clasificadores, comprobar_documento, datos_extraidos, ia, legibilidad, metadatos_archivo, tipos_documentales, verificar_formato,
)
from servicios.tipos_documentales import procesadores_con_dueno
from servicios.subidas import MIME_SOPORTADOS, SubidaInvalida, normalizar_tipo, revisar_tamano, revisar_tipo

logger = logging.getLogger(__name__)

router = APIRouter()

# Qué ve el usuario por cada causa, y con qué status. El texto se escribe AQUÍ
# y no en el servicio a propósito: el servicio sabe qué falló, el router sabe a
# quién se lo está contando. Mismo criterio que `_mensaje_para` en
# routers/procesadores.py.
#
# Los mensajes son cortos porque el front los pinta dentro del renglón del
# documento en el Pipeline, no en un panel aparte.
#
# El status NO es 502 para todos: un PDF corrupto o demasiado largo es un
# problema del documento que mandó el cliente (4xx), no una falla de la
# pasarela; mezclarlos hacía que cualquier monitoreo por status code contara
# archivos malos del usuario como caídas de Document AI.
_POR_MOTIVO: dict[str, tuple[int, str]] = {
    # Sin números solo cuando Google no los dijo; con ellos, `_fallar` escribe «El documento tiene 25 páginas y el máximo que
    # se procesa es 20».
    "limite_paginas": (
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        "El documento excede el máximo de páginas que se puede procesar.",
    ),
    "archivo_ilegible": (
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        "El archivo no se pudo abrir: puede estar dañado, incompleto o protegido con contraseña.",
    ),
    "cuota": (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Se alcanzó el límite de páginas por minuto. Espera un momento y vuelve a intentar.",
    ),
    "servicio": (
        status.HTTP_502_BAD_GATEWAY,
        "El procesamiento de documentos no está disponible en este momento. Intenta de nuevo en unos minutos.",
    ),
}


async def _leer_subida(archivo: UploadFile) -> bytes:
    """Valida formato y tamaño de una subida, y devuelve sus bytes.

    Sacado aparte el 2026-09-07, cuando `/ia/extraer` se sumó a `/ia/ine` con
    exactamente los mismos guardias: duplicarlos era garantía de que un día
    divergieran y un endpoint aceptara lo que el otro rechaza.
    """
    # La política —qué formatos y qué tope— vive en `servicios/subidas.py`
    # desde el 2026-09-24, para que `/archivos/` exija exactamente lo mismo.
    # Aquí solo se traduce a HTTP.
    try:
        revisar_tipo(archivo.content_type)
    except SubidaInvalida as invalida:
        raise HTTPException(status_code=invalida.http_status, detail=invalida.mensaje)

    # Respaldo del tope global de app.py, que mide `Content-Length`: una subida
    # con `Transfer-Encoding: chunked` no manda ese header y se le cuela.
    #
    # Va ANTES del read() a propósito: el parser multipart ya dejó
    # `archivo.size` poblado sin que haya que leer nada, así que se evita subir
    # el archivo entero a RAM para luego inflarlo ~1.33x al pasarlo a base64 en
    # servicios.ia.
    #
    # Lo que esto NO evita: Starlette ya escribió el cuerpo completo en un
    # temporal en disco antes de que este handler corra su primera línea.
    # Taparlo exigiría contar bytes en el middleware conforme llegan.
    try:
        revisar_tamano(archivo.size)
    except SubidaInvalida as invalida:
        raise HTTPException(status_code=invalida.http_status, detail=invalida.mensaje)

    contenido = await archivo.read()
    if not contenido:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="El archivo llegó vacío."
        )

    # Segundo cinturón: `archivo.size` viene en None si el UploadFile no lo
    # construyó el parser multipart (por ejemplo un test que lo instancia a
    # mano), y ahí este `len` es el único guardia. Redundante en el camino
    # HTTP real.
    if len(contenido) > MAX_SUBIDA_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"La imagen excede el límite de {MAX_SUBIDA_MB:g} MB.",
        )

    return contenido


def _fallar(exc: Exception, generico: str) -> HTTPException:
    """Traduce lo que sea que haya tronado al par (status, mensaje) que ve el
    usuario. `generico` es el texto de cada endpoint para lo no clasificado —
    lo único que existía antes de este mapeo."""
    if isinstance(exc, ErrorDocumentAI):
        codigo, mensaje = _POR_MOTIVO.get(
            exc.motivo, (status.HTTP_502_BAD_GATEWAY, generico)
        )
        if exc.motivo == "limite_paginas" and exc.paginas and exc.limite:
            # Decir los números convierte «es muy largo» en algo que se puede arreglar: se sabe cuánto sobra.
            mensaje = f"El documento tiene {exc.paginas} páginas y el máximo que se procesa es {exc.limite}."
        return HTTPException(status_code=codigo, detail=mensaje)
    if isinstance(exc, httpx.TimeoutException):
        # No llegó a haber respuesta: del otro lado el trabajo pudo terminar
        # bien. Se dice así en vez de "falló", que sería afirmar de más.
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Biblioratum tardó demasiado en responder. El documento puede ser muy grande.",
        )
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=generico)


def mensaje_de_fallo(exc: Exception, generico: str) -> str:
    """El texto para la persona de lo que tronó (el de `_fallar`), para quien lo GUARDA en vez de lanzarlo: jamás el texto crudo de la excepción, que trae
    el nombre del proveedor y lo que contestó."""
    return str(_fallar(exc, generico).detail)

#: Lo que se guarda cuando la espera se acabó antes que la lectura.
MENSAJE_LECTURA_LENTA = "El documento tardó demasiado en leerse. Vuelve a procesarlo"


def motivo_de_lectura(exc: Exception, contenido: bytes, mime: str, generico: str = "El documento no se pudo leer. Vuelve a procesarlo.") -> str:
    """Por qué no se pudo LEER un documento, al clasificarlo o al extraerlo, para guardarlo y enseñarlo («No se pudo leer», NEX-664). Como
    `mensaje_de_fallo`, pero si el archivo no abre se mira por qué: dañado y con contraseña se arreglan distinto."""
    if isinstance(exc, TimeoutError):
        return MENSAJE_LECTURA_LENTA
    if isinstance(exc, ErrorDocumentAI) and exc.motivo == "archivo_ilegible":
        return legibilidad.por_que_no_abre(contenido, mime)
    return mensaje_de_fallo(exc, generico)


# `MIME_SOPORTADOS` se importa de `servicios.subidas` (ver el import de arriba):
# la misma lista la exige `/archivos/`, y tenerla en dos lados garantizaba que un
# día divergieran.


@router.post(
    "/ine",
    tags=["IA"],
    summary="Extraer datos de INE",
    description=(
        "Recibe una credencial INE (imagen o PDF) y devuelve los campos extraídos "
        "por Document AI, con el domicilio anidado y las fechas en formato ISO. "
        "Cada campo trae `valor`, `confianza` (0-1) y `posicion` (caja "
        "normalizada 0-1: x, y, ancho, alto) para poder marcar en la UI los "
        "campos de baja confianza o resaltarlos sobre la imagen original. "
        "A nivel raíz vienen DOS resúmenes de la calidad: `confianza_promedio`, "
        "el promedio de la confianza de todos los campos, que es el que la "
        "interfaz muestra como \"Nivel de confianza obtenida\"; y `confianza_minima`, "
        "la del peor campo, que delata un dato concreto mal leído cuando el resto "
        "salió bien. `_metadata.procesado_en` "
        "es la fecha/hora (UTC) en que este llamado a Document AI terminó. "
        "`_metadata.quality_alert` es `true` cuando la imagen no se reconoció "
        "como una INE (viene con `_metadata.motivo` y sin campos); en cualquier "
        "otro caso es `false` y `motivo` no aparece."
    ),
)
async def extraer_ine(imagen: UploadFile = File(...)):
    contenido = await _leer_subida(imagen)
    try:
        return await ia.extraer_ine(contenido, imagen.content_type)
    except Exception as exc:  # noqa: BLE001
        # El detalle de Google ya quedó en el log dentro de servicios.ia; aquí
        # solo se devuelve el mensaje que corresponde a la causa, nunca el
        # texto crudo.
        logger.exception("Falló la extracción de INE")
        raise _fallar(exc, "No se pudo procesar la credencial con Document AI.") from exc


@router.post(
    "/extraer",
    tags=["IA"],
    summary="Extraer datos con el Custom Extractor de un tipo documental",
    description=(
        "La versión GENÉRICA de `/ia/ine`: recibe un documento y el "
        "`procesador` (el `procesadorId` que devolvió `/procesadores/activar` "
        "al activar ese tipo documental) y extrae con ESE Custom Extractor, "
        "en vez del de INE que está fijo en el `.env`. Es lo que permite que "
        "un tipo dado de alta desde el wizard se pueda extraer de verdad: sin "
        "esto, el pipeline podía clasificar bien un documento y no tener a "
        "dónde mandarlo. `version` es opcional pero recomendada — sin ella "
        "Google usa la que tenga como default en ese momento, que puede "
        "cambiar sin aviso, y la extracción deja de ser reproducible. "
        "La forma de la respuesta es la misma que la de `/ia/ine` "
        "(`confianza_promedio`, `confianza_minima`, `ocr`, `_metadata` y un campo por dato "
        "encontrado), con una diferencia: aquí NO se aplica ninguna limpieza "
        "por nombre de campo — las de INE (quitar el punto de `estado`, partir "
        "`fecha_registro`) solo tienen sentido en una credencial. "
        "DOCUMENTOS LARGOS: Document AI rechaza en línea más de 15 páginas, así "
        "que un documento más largo (un acta constitutiva ronda las 20) se "
        "procesa por bloques de páginas y se unen los resultados; la respuesta "
        "tiene la misma forma, con las páginas del documento entero, y "
        "`_metadata` agrega `paginas_totales`, `bloques` y `paginas_procesadas`. "
        "Por encima de `EXTRACCION_MAX_PAGINAS` (20 por default) se responde 422 "
        "sin procesar nada. "
        "FORMATO (NEX-677): si se guarda (`documento`), a la vez se compara su formato con los ejemplos de referencia del tipo documental y "
        "`_metadata.formato` dice cómo salió: `{estado: verificado | distinto | sin_verificar, causa, coincidencia, umbral, ejemplos, distintos}`. "
        "Con `distinto` el documento queda «En duda». "
        "METADATOS DEL ARCHIVO (NEX-681): `_metadata.archivo` trae lo que el archivo dice de sí mismo, `{creadoEn, modificadoEn, programa}`: cuándo se creó, "
        "cuándo se modificó (ISO 8601, con su desfase solo si el archivo lo trae) y con qué programa o equipo. Cada uno es `null` si el archivo no lo trae: los "
        "tres en `null` es un archivo sin metadatos, algo normal (WhatsApp los borra). El objeto entero es `null` si no se pudieron leer. Son informativos: no "
        "cambian el estado del documento, y no se leen el autor ni la ubicación. Se guardan con la extracción."
    ),
)
async def extraer_generico(
    imagen: UploadFile = File(...),
    procesador: str = Form(...),
    version: str = Form(""),
    documento: str = Form("", description="Opcional. El documento (`documento-…`) del que se extrae: con él, la corrida y sus datos se GUARDAN (pide `tenant` y `tipoDocumental`)."),
    tipoDocumental: str = Form("", description="Con `documento`: el tipo documental (`tipo-…`) de la organización cuyo procesador es `procesador`."),
    tenant: str = Form("", description="Con `documento`: la organización."),
    authorization: str | None = Header(default=None),
):
    procesador = procesador.strip()
    if not procesador:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Falta el procesador con el que extraer.",
        )

    # Guardar es opcional (lo pide el Pipeline; Swagger y las pruebas pueden extraer sin guardar). Si se pide, todo se comprueba ANTES de
    # pagarle a Google: quién pide, que el documento y el tipo sean de su organización y que el procesador sea el del tipo.
    guardar = documento.strip()
    actor = None
    # Con `tenant` (el BFF siempre lo manda, desde la sesión) el procesador tiene que ser de esa organización aunque no se guarde nada (NEX-550):
    # sin eso, cualquiera con sesión pagaba extracciones con el procesador de otra. Sin `tenant` (Swagger y las pruebas, con la llave de servicio)
    # se conserva el comportamiento de siempre.
    if tenant.strip() and not guardar:
        actor = aislamiento.exigir(authorization, tenant, "documento")
        dueno = await run_in_threadpool(procesadores_con_dueno)
        if (dueno.get(procesador) or {}).get("tenant") != tenant:
            aislamiento.intento_cruzado(actor, "procesador", procesador, tenant_pedido=tenant)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese procesador no existe en tu organización.")
        actor = None  # no se guarda nada: solo se comprobó quién pide
    if guardar:
        actor = aislamiento.exigir(authorization, tenant, "documento")
        try:
            await run_in_threadpool(datos_extraidos.comprobar, tenant, guardar, tipoDocumental.strip(), procesador)
        except datos_extraidos.SinBase as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
        except datos_extraidos.DocumentoNoEncontrado as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ese documento no existe.") from exc
        except datos_extraidos.TipoNoEncontrado as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Ese tipo documental no existe en tu organización o no usa ese procesador.",
            ) from exc

    contenido = await _leer_subida(imagen)
    iniciada = datetime.now(timezone.utc).replace(tzinfo=None)
    # NEX-677: al mismo tiempo que la extracción, para no sumarle espera. Nunca levanta.
    comparacion = None
    if actor is not None:
        comparacion = asyncio.create_task(_comparar_formato(tenant, tipoDocumental.strip(), contenido, imagen.content_type or ""))
    try:
        resultado = await ia.extraer_con_procesador(
            procesador, contenido, imagen.content_type or "", version.strip()
        )
    except Exception as exc:  # noqa: BLE001
        if comparacion is not None:
            comparacion.cancel()
        logger.exception("Falló la extracción con el procesador %s", procesador)
        error = _fallar(exc, "No se pudo procesar el documento.")
        if actor is not None:
            await _guardar_extraccion(tenant, guardar, tipoDocumental.strip(), procesador, version.strip(), iniciada, actor.guid, None, str(error.detail))
        raise error from exc

    # NEX-681: van en la respuesta y, si se guarda, con la corrida. Solo son un dato más: nada los juzga.
    resultado.setdefault("_metadata", {})[metadatos_archivo.LLAVE] = await metadatos_archivo.revisar(contenido)
    if actor is not None:
        formato = await comparacion
        extraccion = await _guardar_extraccion(tenant, guardar, tipoDocumental.strip(), procesador, version.strip(), iniciada, actor.guid, resultado, None, formato)
        metadata = resultado.setdefault("_metadata", {})
        metadata["guardado"] = extraccion is not None
        if extraccion:
            metadata["extraccionId"] = extraccion
        if formato:
            metadata["formato"] = formato
    return resultado


async def _comparar_formato(tenant: str, tipo_id: str, contenido: bytes, mime: str) -> dict | None:
    """El formato del documento contra los ejemplos de referencia de su tipo (NEX-677), o `None` si no se compara. Nunca levanta."""
    try:
        tipo = await run_in_threadpool(tipos_documentales.obtener, tenant, tipo_id)
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo leer el tipo documental %s para comparar el formato", tipo_id)
        return None
    return await verificar_formato.revisar(tenant, (tipo or {}).get("datos"), contenido, normalizar_tipo(mime))


async def _guardar_extraccion(tenant, documento, tipo, procesador, version, iniciada, por, resultado, error, formato=None) -> str | None:
    """Guarda la corrida; si no se puede, lo dice el log y la respuesta (`_metadata.guardado: false`), pero la extracción —que ya se pagó—
    se entrega igual."""
    try:
        return await run_in_threadpool(
            datos_extraidos.registrar_extraccion, tenant, documento, tipo, procesador, version, iniciada, por, resultado, error, formato
        )
    except Exception:  # noqa: BLE001
        logger.exception("No se pudo guardar la extracción del documento %s", documento)
        return None


@router.post(
    "/clasificar",
    tags=["IA"],
    summary="Clasificar un documento entrante",
    description=(
        "Recibe un documento (imagen o PDF) y devuelve a cuál tipo documental "
        "activo pertenece, según el Custom Document Classifier. `categoria` es "
        "el **ID DEL TIPO DOCUMENTAL** (normalizado, ver "
        "`esquema_clasificador_desde_tipos`), NO el `procesadorId` de su "
        "Extractor — esta descripción decía lo segundo y era falso, lo que "
        "costó un fallo real en producción el 2026-09-07. Con ese id el "
        "cliente busca el tipo entre los suyos y extrae con `/ia/extraer` "
        "usando el `procesadorId` que guardó al activarlo. La categoría es "
        "`\"otro\"` cuando el documento no corresponde a ningún tipo "
        "configurado — en ese caso NO debe llamarse ningún extractor, el "
        "documento debe quedar marcado para revisión manual. `confianza` "
        "(0-100) es la de la categoría ganadora. Con `documento`, la clasificación "
        "se guarda: es lo que dice de qué tipo es ese documento (el expediente lo "
        "muestra en `tipoDocumental`), y si falla se guarda el intento con su motivo "
        "(«No se pudo leer»). Ya no mete el documento a ningún lado: "
        "desde el 2026-11-05 no hay expedientes virtuales. "
        "Desde el 2026-12-21, cuando el clasificador reconoce un tipo se comprueba que el archivo sea el documento y no una hoja que solo "
        "transcribe sus datos (por ejemplo, el PDF del «Registro de OT» de un pasaporte); desde el 2026-12-27, tampoco un archivo que dice de sí mismo que es "
        "una muestra o una prueba, o que no tiene validez. Si es una de las dos cosas, la respuesta es `categoria: \"otro\"`, "
        "`confianza: null`, el tipo reconocido va primero en `alternativas` y `motivo` dice por qué (un texto que se puede mostrar). Si la "
        "comprobación no se puede hacer, queda lo que dijo el clasificador. "
        "`metadatosArchivo` (NEX-681): cuándo se creó y se modificó el archivo y con qué programa, según él mismo; lo mismo que `_metadata.archivo` en "
        "`/ia/extraer`, aquí también para el documento que no es de ningún tipo."
    ),
)
async def clasificar(
    archivo: UploadFile = File(...),
    tenant: str = Query(..., description="La organización cuyo clasificador se consulta"),
    documento: str = Query("", description="Opcional. El documento (`documento-…`) que se clasifica: con él, la clasificación se GUARDA."),
    authorization: str | None = Header(default=None),
):
    # Primero quién pide y de quién es el clasificador, ANTES de leer el archivo: no se gasta nada en quien no puede.
    actor = aislamiento.exigir(authorization, tenant, "clasificador")
    # Tercera copia que había de los mismos guardias, y ya había divergido: esta
    # decía "El archivo excede" y `_leer_subida` "La imagen excede". Ahora las
    # tres puertas usan la misma política de `servicios/subidas.py`.
    try:
        revisar_tipo(archivo.content_type)
        revisar_tamano(archivo.size, "El archivo")
    except SubidaInvalida as invalida:
        raise HTTPException(status_code=invalida.http_status, detail=invalida.mensaje)

    contenido = await archivo.read()
    if not contenido:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="El archivo llegó vacío."
        )
    if len(contenido) > MAX_SUBIDA_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"El archivo excede el límite de {MAX_SUBIDA_MB:g} MB.",
        )

    try:
        respuesta = await ia.clasificar_documento(contenido, archivo.content_type, tenant)
    except SinClasificador as exc:
        # Lo escribimos nosotros y no nombra nada de Google: se puede mostrar tal cual.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("Falló la clasificación del documento")
        if documento.strip():
            # El intento queda anotado (NEX-664, 0039): sin él, ese documento se vería igual que uno que nunca se procesó.
            try:
                await run_in_threadpool(
                    datos_extraidos.registrar_lectura_fallida, tenant, documento.strip(), motivo_de_lectura(exc, contenido, archivo.content_type or ""), actor.guid
                )
            except Exception:  # noqa: BLE001
                logger.exception("No se pudo anotar que el documento %s no se pudo leer", documento)
        raise _fallar(exc, "No se pudo clasificar el documento.") from exc

    # ¿Es el documento, una hoja que solo transcribe sus datos (2026-12-21) o algo que dice ser una muestra o una prueba (2026-12-27)? Nunca levanta: si no
    # se puede saber, queda lo que dijo el clasificador.
    respuesta = await comprobar_documento.revisar(respuesta, contenido, archivo.content_type or "", tenant)

    if documento.strip():
        # Guardarla nunca cambia la respuesta: la clasificación ya se pagó y el Pipeline la necesita para seguir.
        try:
            await run_in_threadpool(
                datos_extraidos.registrar_clasificacion, tenant, documento.strip(), respuesta, clasificadores.id_de(tenant) or "", actor.guid
            )
        except Exception:  # noqa: BLE001
            logger.exception("No se pudo guardar la clasificación del documento %s", documento)
    return {**respuesta, "metadatosArchivo": await metadatos_archivo.revisar(contenido)}

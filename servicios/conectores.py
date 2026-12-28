"""Los conectores: APIs de terceros que una organización da de alta con su especificación OpenAPI (migración `0023`, `nexus.connectors`).

Moibe, 2026-12-04: «trabajaremos la sección llamada Conectores. Quiero ahí poder recibir especificaciones openapi para recibir la info de apis de
3eros, algo parecido a la integración que hice en buzzword-agentes-ui». La lectura de la especificación viene de `fuentes.py` de
constructor-agente-rag (el mismo autor, la misma lógica), adaptada a Biblioratum: por organización, en SQL y detrás de la guarda contra SSRF.

## Qué es un conector

Quien administra una organización pega la especificación (JSON o YAML; OpenAPI 3.0/3.1 o Swagger 2) o da su dirección, y el servidor la ANALIZA:
saca las operaciones de LECTURA (GET) con sus parámetros —dónde viaja cada uno (ruta, consulta o cabecera), si es obligatorio, su tipo, sus valores
válidos, un ejemplo y su valor por omisión— y la URL base que declara. Elige cuáles exponer, le pone nombre y, si la API la pide, la credencial
(un token Bearer, una cabecera, un parámetro o usuario y contraseña). Después puede PROBAR cada operación: el servidor la llama con los parámetros que
dé y enseña la respuesta. Un conector trae información a Biblioratum, no cambia nada en el sistema del tercero.

Los procesos del motor de reglas lo consultan con `consultar` («Consultar API»). La Búsqueda también, pero solo con las operaciones que quien administra
le deje usar (`permitir_en_busqueda`, NEX-659; ver `servicios/busqueda_conectores.py`). Para eso hace falta saber qué DATOS trae cada una: los que declara
la especificación (`_datos_declarados`) y, como muchas no lo hacen, los que trajo la última prueba que salió bien (`_datos_aprendidos`): solo sus nombres y
tipos, nunca lo que contestó la API.

## POST, solo como consulta autorizada (NEX-680, 2026-12-24)

Hasta el 2026-12-24 un conector solo exponía operaciones GET (Moibe, 2026-12-11: «post no se abre»). La historia D lo abre con candado: muchas APIs de
verdad CONSULTAN con POST (el dato va en el cuerpo, o hay que mandar el archivo). Lo que cambia y lo que no:

- la especificación se lee también en sus operaciones POST, con su cuerpo: JSON, formulario, multipart o el archivo tal cual. Cada dato del cuerpo es un
  parámetro más (`en: "body"`; `llave` dice dónde va dentro del cuerpo), y uno que es un ARCHIVO lo dice (`archivo`: `binario` o `base64`). PUT, PATCH y
  DELETE se siguen dejando fuera;
- una operación POST no se expone sola: quien administra la AUTORIZA una por una como operación de consulta (`postAutorizadas` al dar de alta o editar),
  y queda en la bitácora. Sin eso, exponerla es un 400. Biblioratum no puede saber si un POST consulta o cambia algo: eso lo afirma quien la autoriza;
- la Búsqueda NO usa operaciones POST: a esas las llama un modelo, y ahí se queda en solo lectura;
- la misma guarda contra SSRF, sin redirecciones, el mismo tiempo de espera y el mismo tope de respuesta. Si falta un parámetro obligatorio (también del
  cuerpo, también el archivo) NO se llama a la API y se dice cuál falta;
- el archivo: desde un proceso es un documento de la organización (llega su id y los bytes los lee el servidor: no pasan por el navegador); al probar la
  operación, el archivo que elija quien administra.

## La credencial

Se guarda CIFRADA con Fernet y la misma llave del servidor que cifra los secrets de los webhooks (`WEBHOOKS_CLAVE_CIFRADO`): una sola llave que
cuidar y que ya está en los `.env` de los tres ambientes. Nunca sale del servidor —el front solo sabe si hay una— ni va a la bitácora. Al editar,
no mandarla conserva la que había, pero solo para el MISMO servidor: si la URL base cambia a otro hay que volver a escribirla (NEX-654, 2026-12-17). Si
no, bastaría con apuntar el conector a un servidor propio y «Probar» para leerla. Con OAuth2 igual, porque el token viaja a la URL base. Sin la llave del servidor no se puede dar de alta un conector CON credencial (`SinCifrado`, 503); uno sin
autenticación, sí.

Tampoco sale por un costado: si la API la repite en su respuesta, se tapa antes de enseñarla, y la dirección de la llamada no se escribe en el log del
servidor (`logging_config.llamada_reservada`), porque ahí puede ir la credencial o el dato de una persona.

## Token Bearer

NEX-686, 2026-12-28, migración `0043`: «quiero pegar solo el token, para que Biblioratum arme la cabecera y la conexión no falle por un error de captura».
Con «una cabecera» había que escribir Authorization y anteponer «Bearer » al valor; quien lo olvidaba recibía un 401 que parecía una credencial vencida.
Con este tipo se guarda el token SOLO y la cabecera `Authorization: Bearer <token>` la arma `ejecutar`, igual al probar, en un proceso y en la Búsqueda:

- lo que se pega se limpia (`_auth_bearer`): los espacios y saltos de línea de las orillas y la palabra «Bearer», como venga escrita, así que el prefijo
  va una sola vez. Lo que queda tiene que poder ser un token: con un espacio, unas comillas o un carácter invisible en medio no se guarda, porque la API
  lo rechazaría sin decir por qué;
- si la especificación declara `Authorization` como un parámetro más, no se le pide a nadie ni se manda lo que traiga (`_pide`): la pone el conector. Lo
  mismo con OAuth2;
- si la especificación dice que la API usa Bearer (`_bearer_declarado`), la ventana de alta ya lo propone.

Los conectores que ya mandan su token con «una cabecera» siguen igual.

## OAuth2 (client credentials)

NEX-660, 2026-12-16, migración `0036`: «quiero conectar APIs cuyo token caduca, para no tener que renovarlo a mano». Se guarda la dirección del token,
los permisos que se piden y, cifrados juntos, el client id y el secret (aquí el client id tampoco se vuelve a ver). Antes de llamar a la API se consigue
un token (`_token_oauth2`):

- se pide AL MOMENTO, la primera vez que hace falta, con un POST a la dirección del token, porque así lo manda el estándar (RFC 6749 §4.4), y solo
  lleva la credencial y los permisos. Pasa por la misma guarda contra SSRF y no sigue redirecciones;
- se REUTILIZA mientras sirve, en memoria (`_tokens`): ni la base ni el log lo ven, y al reiniciar el servidor se pide otro. Con varias llamadas a la
  vez lo pide una sola y las demás lo esperan;
- se RENUEVA solo: un poco antes de que venza (`expires_in`), o si la API contesta 401 con uno reutilizado (lo revocaron antes), y entonces la llamada
  se repite una vez. Editar la credencial, la dirección o los permisos lo descarta;
- la credencial viaja como lo pida el servidor: primero en la cabecera Basic, que es lo que el estándar obliga a aceptar, y si la rechaza, en el cuerpo.
  Se recuerda cuál sirvió.

Si no se consigue, no se llama a la API y la prueba dice por qué.

## La guarda contra SSRF

Descargar una especificación y probar una operación es que el servidor le pegue a una URL que escribió alguien, desde la red de CSI. Se usa la
MISMA guarda que la entrega de webhooks (`entrega_webhooks._resolver`): se resuelve el nombre y se rechaza si cualquiera de sus direcciones no es
pública (privadas, loopback, link-local, reservadas, IPv4 escondidas en IPv6) o cae en `WEBHOOKS_REDES_BLOQUEADAS` (la red 172.10.x.x de CSI);
luego se CONECTA a la IP ya revisada, con el nombre original en `Host` y en el SNI (así no se cuela un DNS que cambie entre la revisión y la
conexión), sin proxies del entorno y sin seguir redirecciones a ciegas: la descarga de la especificación sigue hasta 3, revisando cada una; la
prueba de una operación no sigue ninguna (la credencial podría viajar a otro lado) y dice a dónde redirige. Solo `https`; `http` únicamente
hacia loopback y con `WEBHOOKS_PERMITIR_LOCAL`, que es de desarrollo. La única excepción son los servidores de `CONECTORES_INTERNOS_PERMITIDOS`
(2026-12-22): APIs internas de confianza que nombra quien administra el servidor en el `.env`, para todas las organizaciones; esos pasan aunque
resuelvan a una red interna (nunca a loopback, link-local, sin especificar o multidifusión) y todo lo demás les aplica igual. Las respuestas se leen hasta 1 MB y se enseñan hasta 20,000 caracteres.

Además, `limite` deja 30 llamadas salientes por minuto por organización (descargas y pruebas juntas): el servidor no debe servir de relevo de
ráfagas hacia terceros. Los procesos y la Búsqueda tienen el suyo. Viven en memoria: con un solo proceso uvicorn alcanza. Conseguir el token de OAuth2 es
parte de la llamada y no cuenta aparte.

Cada llamada deja un renglón, sin sus parámetros, para ver en Nexus Monitor cómo le va a cada conector: ver `servicios/conectores_uso.py`.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import html
import ipaddress
import json
import logging
import math
import re
import secrets
import socket
import ssl
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any, NamedTuple
from urllib.parse import quote, quote_plus, urlencode, urljoin, urlsplit

import httpx
import pyodbc
from cryptography.fernet import Fernet, InvalidToken

import config
from db import tablas
from logging_config import llamada_reservada
from servicios import conectores_uso, entrega_webhooks

logger = logging.getLogger(__name__)

# ── Límites ─────────────────────────────────────────────────────────────────

MAX_BYTES_SPEC = 3 * 1024 * 1024
MAX_BYTES_RESPUESTA = 1024 * 1024
MAX_CARACTERES_RESPUESTA = 20_000
TIMEOUT_S = 15
MAX_REDIRECCIONES_SPEC = 3
MAX_NOMBRE = 120
MAX_DESCRIPCION = 500
MAX_URL = 500
MAX_AUTH_NOMBRE = 200
MAX_SECRETO = 2000
MAX_LARGO_EJEMPLO = 300
MAX_OPERACIONES = 300
#: Cuántos de los valores que acepta un parámetro se guardan. Con estos puede haber más: la API del clima tiene uno que acepta 356.
MAX_OPCIONES = 60
LLAMADAS_POR_MINUTO = 30
AUTH_TIPOS = ("none", "bearer", "header", "query", "basic", "oauth2")
#: Con estas la cabecera Authorization la arma el servidor con el token.
AUTH_CON_TOKEN = ("bearer", "oauth2")
#: Un token Bearer puede ser un JWT, más largo que una llave: es lo más que cabe, ya cifrado, en `authSecretEncrypted`.
MAX_TOKEN = 2900
MAX_CLIENT_ID = 500
MAX_PERMISOS = 1000
#: Lo que cabe en `authSecretEncrypted` ya cifrado.
MAX_CIFRADO = 4000
#: Cuánto se reutiliza un token cuyo servidor no dice cuándo vence (`expires_in` es recomendado, no obligatorio).
VIDA_DE_TOKEN_SIN_DATO_S = 300
#: Un token se renueva este rato antes de vencer (o un décimo de su vida, si es corta), para que no venza en el camino.
MARGEN_DE_TOKEN_S = 30
#: El cuerpo de una operación POST (NEX-680): cómo se sabe mandar, cuántos de sus datos se leen como parámetros y a cuántos niveles de un JSON.
FORMAS_DE_CUERPO = ("json", "multipart", "formulario", "archivo")
MAX_PARAMETROS_DE_CUERPO = 80
MAX_NIVELES_DE_CUERPO = 4
#: Cómo se llama el parámetro cuando el cuerpo entero es UN dato (un archivo tal cual, una lista, un texto).
NOMBRE_DEL_CUERPO = "cuerpo"
#: Lo que puede pesar el archivo que se manda a una API: el de un documento, lo mismo que se deja subir; el que se elige al probar, menos (viaja en la
#: petición de la prueba).
MAX_BYTES_ARCHIVO_DE_PRUEBA = 8 * 1024 * 1024
#: La credencial de un conector puede llevar su fecha de vencimiento (NEX-679, migración `0042`). Desde cuántos días antes se avisa, y la hora de México
#: (sin horario de verano desde 2022), que es con la que se decide si «hoy» ya pasó esa fecha.
DIAS_DE_AVISO = 3
_MEXICO = timezone(timedelta(hours=-6))
USER_AGENT = "Biblioratum-Conectores/1.0"
#: Qué se pide al llamar una operación: JSON y, si no lo hay, lo que la API dé. No se nombra `text/plain`: hay APIs que a quien dice que acepta texto lo
#: mandan, con un 307, a la página de documentación de esa ruta (ART Hub, 2026-12-28: no contestaba ninguna de sus operaciones).
ACCEPT = "application/json, */*;q=0.5"
#: Y al descargar la especificación, que puede venir en YAML.
ACCEPT_SPEC = "application/json, application/yaml, text/yaml, */*;q=0.5"
PREFIJO_ID = "conector-"
_RE_ID = re.compile(r"^conector-[0-9a-f]{32}$")
# Cabeceras que un parámetro de la especificación no puede poner: las arma el servidor.
_CABECERAS_RESERVADAS = frozenset({"host", "content-length", "transfer-encoding", "connection", "upgrade", "te", "trailer", "proxy-authorization"})
_MENSAJE_INTERNA = (
    "La dirección apunta a una red interna o reservada. Por seguridad, Biblioratum solo consulta APIs en direcciones públicas."
)


class Invalido(ValueError):
    """Lo que mandó quien administra no sirve (la especificación, un campo, una operación): 400 con el motivo."""


class NoEncontrado(LookupError):
    """No existe en ESA organización (o es de otra: se contesta igual)."""


class Duplicado(ValueError):
    """Ya hay un conector con ese nombre en la organización."""


class SinCifrado(RuntimeError):
    """El servidor no tiene con qué cifrar la credencial."""


class Rechazo(Exception):
    """No se pudo hablar con la API (o la dirección no está permitida). El mensaje es para la persona."""


class Limite(Exception):
    """Demasiadas llamadas salientes de la organización en el último minuto."""


# ── La credencial ───────────────────────────────────────────────────────────


def cifrado_disponible() -> bool:
    try:
        _fernet()
        return True
    except SinCifrado:
        return False


def _fernet() -> Fernet:
    clave = (config.WEBHOOKS_CLAVE_CIFRADO or "").strip()
    if not clave:
        raise SinCifrado("El servidor no tiene configurada la llave de cifrado (WEBHOOKS_CLAVE_CIFRADO): no puede guardar credenciales.")
    try:
        return Fernet(clave)
    except (ValueError, TypeError) as exc:
        raise SinCifrado("La llave de cifrado del servidor (WEBHOOKS_CLAVE_CIFRADO) no es válida.") from exc


def _cifrar(texto: str) -> str:
    cifrado = _fernet().encrypt(texto.encode("utf-8")).decode("ascii")
    if len(cifrado) > MAX_CIFRADO:
        raise Invalido("La credencial es demasiado larga para guardarla.")
    return cifrado


def _descifrar(cifrado: str) -> str:
    try:
        return _fernet().decrypt(cifrado.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SinCifrado("No se pudo descifrar la credencial del conector: la llave del servidor cambió. Vuelve a capturarla.") from exc


# ── Leer la especificación ──────────────────────────────────────────────────

_TIPOS = ("string", "integer", "number", "boolean")


def _cargar_spec(texto: str) -> dict:
    texto = (texto or "").strip()
    if not texto:
        raise Invalido("La especificación está vacía.")
    if len(texto.encode("utf-8")) > MAX_BYTES_SPEC:
        raise Invalido("La especificación pesa más de 3 MB.")
    try:
        doc = json.loads(texto)
    except (ValueError, RecursionError):
        doc = _cargar_yaml(texto)
    if not isinstance(doc, dict) or not isinstance(doc.get("paths"), dict):
        raise Invalido("Eso no parece una especificación OpenAPI: no tiene la sección «paths».")
    if not (str(doc.get("openapi") or "").startswith("3") or str(doc.get("swagger") or "").startswith("2")):
        raise Invalido("La especificación no dice su versión: se esperaba «openapi: 3.x» o «swagger: 2.0».")
    return doc


def _cargar_yaml(texto: str) -> Any:
    try:
        import yaml
    except ImportError as exc:  # pyyaml viene en requirements.txt; si faltara, se dice claro
        raise Invalido("La especificación no es JSON válido y el servidor no puede leer YAML.") from exc

    class _SinAlias(yaml.SafeLoader):
        """Sin anclas ni alias: un YAML de pocos KB con alias anidados se vuelve gigabytes al recorrerlo."""

        def compose_node(self, parent, index):  # noqa: ANN001
            if self.check_event(yaml.AliasEvent):
                raise yaml.YAMLError("la especificación usa alias de YAML (*ancla), que no se aceptan")
            return super().compose_node(parent, index)

    try:
        return yaml.load(texto, Loader=_SinAlias)  # noqa: S506 — SafeLoader sin alias
    except (yaml.YAMLError, RecursionError) as exc:
        marca = getattr(exc, "problem_mark", None)
        donde = f" (línea {marca.line + 1})" if marca is not None else ""
        motivo = getattr(exc, "problem", None) or str(exc).splitlines()[0]
        raise Invalido(f"La especificación no es JSON ni YAML válido: {str(motivo)[:160]}{donde}.") from exc


def _resolver_ref(doc: dict, obj: Any) -> Any:
    """Sigue `$ref` locales (#/components/… o #/parameters/…), hasta 10 saltos."""
    vistos = 0
    while isinstance(obj, dict) and "$ref" in obj and vistos < 10:
        ref = obj["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/"):
            break
        nodo: Any = doc
        for parte in ref[2:].split("/"):
            parte = parte.replace("~1", "/").replace("~0", "~")
            if not isinstance(nodo, dict) or parte not in nodo:
                return obj
            nodo = nodo[parte]
        obj = nodo
        vistos += 1
    return obj


def _url_de_servers(servers: Any) -> str:
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        return str(servers[0].get("url") or "").strip().rstrip("/")
    return ""


def _url_base_sugerida(doc: dict) -> str:
    url = _url_de_servers(doc.get("servers"))
    if url:
        return url
    host = doc.get("host")  # Swagger 2
    if isinstance(host, str) and host.strip():
        esquema = (doc.get("schemes") or ["https"])[0]
        return f"{esquema}://{host.strip()}{doc.get('basePath') or ''}".rstrip("/")
    # OpenAPI también deja declarar `servers` por ruta o por operación: se sugiere el de la primera GET que lo traiga (o, sin ninguna, la primera POST).
    for metodo in ("get", "post"):
        for item in (doc.get("paths") or {}).values():
            item = _resolver_ref(doc, item)
            if isinstance(item, dict) and isinstance(item.get(metodo), dict):
                url = _url_de_servers(item[metodo].get("servers")) or _url_de_servers(item.get("servers"))
                if url:
                    return url
    return ""


#: Lo que mide el id de una operación, con todo y el sufijo que lo hace único.
MAX_ID_DE_OPERACION = 64


def _id_de_operacion(operation_id: Any, ruta: str, metodo: str = "get") -> str:
    base = operation_id if isinstance(operation_id, str) and operation_id.strip() else f"{metodo}_" + re.sub(r"[{}]", "", ruta)
    base = re.sub(r"_+", "_", re.sub(r"[^a-zA-Z0-9_-]+", "_", base)).strip("_")
    return (base or "operacion")[:MAX_ID_DE_OPERACION]


def _hacer_unicos(operaciones: list[dict]) -> None:
    """Que ningún id se repita, aunque la especificación repita un `operationId` o no los traiga y dos rutas largas se queden iguales al recortarlas (NEX-680:
    las de Macro Art). La primera con un id lo conserva, porque con él la guardan los conectores que ya existen; a las demás se les pone un sufijo, y el
    recorte se hace ANTES de ponerlo. Tampoco se toma el id que otra operación ya trae por su cuenta."""
    propios = {o["id"] for o in operaciones}
    usados: set[str] = set()
    siguiente: dict[str, int] = {}
    for o in operaciones:
        base = o["id"]
        while o["id"] in usados or (o["id"] != base and o["id"] in propios):
            siguiente[base] = siguiente.get(base, 1) + 1
            sufijo = f"_{siguiente[base]}"
            o["id"] = base[: MAX_ID_DE_OPERACION - len(sufijo)] + sufijo
        usados.add(o["id"])


def _esquema_efectivo(doc: dict, esquema: Any) -> dict:
    """Quita la envoltura de nulabilidad para llegar al tipo real: `anyOf: [{X}, {type: null}]` (así declara FastAPI un parámetro opcional),
    `allOf: [{$ref}]` o `type: [X, 'null']` (OpenAPI 3.1). Lo declarado afuera (default, example, description) gana."""
    esquema = _resolver_ref(doc, esquema)
    for _ in range(3):
        if not isinstance(esquema, dict):
            return {}
        variantes = esquema.get("anyOf") or esquema.get("oneOf") or esquema.get("allOf")
        if "type" in esquema or not isinstance(variantes, list):
            break
        no_nulas = [v for v in (_resolver_ref(doc, x) for x in variantes) if isinstance(v, dict) and v.get("type") != "null"]
        if len(no_nulas) != 1:
            break
        afuera = {k: v for k, v in esquema.items() if k not in ("anyOf", "oneOf", "allOf")}
        esquema = {**no_nulas[0], **afuera}
    if not isinstance(esquema, dict):
        return {}
    tipo = esquema.get("type")
    if isinstance(tipo, list):
        no_nulos = [t for t in tipo if t != "null"]
        esquema = {**esquema, "type": no_nulos[0] if no_nulos else "string"}
    return esquema


def _valor_json(v: Any, profundidad: int = 0) -> Any:
    """Lo que trae la especificación en algo que `json.dumps` acepte: el YAML vuelve `2024-01-01` un `date` y `.nan` un float."""
    if profundidad > 20:
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, (list, tuple)):
        return [_valor_json(x, profundidad + 1) for x in v[:200]]
    if isinstance(v, dict):
        return {str(k): _valor_json(x, profundidad + 1) for k, x in list(v.items())[:200]}
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def _valor_corto(v: Any) -> Any:
    """Un ejemplo o valor por omisión listo para guardar, o None si viene vacío o es enorme."""
    if v is None:
        return None
    v = _valor_json(v)
    return v if len(json.dumps(v, ensure_ascii=False)) <= MAX_LARGO_EJEMPLO else None


def _texto_corto(v: Any, tope: int) -> str:
    return v.strip()[:tope] if isinstance(v, str) else ""


_RE_SALTO_HTML = re.compile(r"<\s*(br|/p|/div|/li)\s*/?\s*>", re.I)
_RE_ETIQUETA_HTML = re.compile(r"</?[a-zA-Z][^<>]{0,200}>")


def _sin_html(v: Any, tope: int) -> str:
    """Una descripción de la especificación, sin sus etiquetas HTML (`<br />`, `<b>`…): muchas APIs las escriben así y en pantalla salían tal cual
    (2026-12-22). Lo que no parece etiqueta (`a < b`) se queda."""
    if not isinstance(v, str):
        return ""
    if "<" in v or "&" in v:
        v = html.unescape(_RE_ETIQUETA_HTML.sub("", _RE_SALTO_HTML.sub(" ", v)))
        v = re.sub(r"[ \t]{2,}", " ", v)
    return v.strip()[:tope]


def _ejemplo(doc: dict, p: dict, esquema: dict, items: dict) -> Any:
    """El primer ejemplo que declare la especificación: `example`/`examples` del parámetro, del esquema (3.1: lista) o `x-example` (Swagger 2)."""
    if p.get("example") is not None:
        return p["example"]
    ejemplos = p.get("examples")
    if isinstance(ejemplos, dict):
        for e in ejemplos.values():
            e = _resolver_ref(doc, e)
            if isinstance(e, dict) and e.get("value") is not None:
                return e["value"]
    elif isinstance(ejemplos, list) and ejemplos:
        return ejemplos[0]
    if esquema.get("example") is not None:
        return esquema["example"]
    if isinstance(esquema.get("examples"), list) and esquema["examples"]:
        return esquema["examples"][0]
    if p.get("x-example") is not None:
        return p["x-example"]
    if items.get("example") is not None:
        return [items["example"]]
    return None


def _separador_lista(p: dict, donde: str) -> str | None:
    """Cómo viaja un arreglo: None = repitiendo el parámetro (?a=1&a=2); si no, el separador con que se juntan (?a=1,2)."""
    if "schema" not in p:
        formato = p.get("collectionFormat") or "csv"  # Swagger 2; por omisión, csv
        return {"ssv": " ", "tsv": "\t", "pipes": "|", "multi": None}.get(formato, ",")
    if donde != "query":
        return ","
    estilo = p.get("style") or "form"
    if p.get("explode", estilo == "form"):
        return None
    return {"spaceDelimited": " ", "pipeDelimited": "|"}.get(estilo, ",")


def _parametro(doc: dict, p: Any) -> dict | None:
    p = _resolver_ref(doc, p)
    if not isinstance(p, dict) or not isinstance(p.get("name"), str):
        return None
    donde = p.get("in")
    if donde not in ("path", "query", "header"):
        return None
    if donde == "header" and p["name"].strip().lower() in _CABECERAS_RESERVADAS:
        return None
    esquema = _esquema_efectivo(doc, p.get("schema") or {})
    tipo = esquema.get("type") or p.get("type") or "string"
    if not isinstance(tipo, str):
        tipo = "string"
    lista = tipo == "array"
    items = _esquema_efectivo(doc, esquema.get("items") or p.get("items") or {}) if lista else {}
    if tipo not in _TIPOS:
        tipo = "string"  # un arreglo se pide como texto separado por comas; `ejecutar` lo parte y lo manda como diga la especificación
    enum = items.get("enum") if lista else (esquema.get("enum") if "enum" in esquema else p.get("enum"))
    d = {
        "nombre": p["name"][:200],
        "en": donde,
        "requerido": bool(p.get("required")) or donde == "path",
        "tipo": tipo,
        "descripcion": _sin_html(p.get("description"), 1000),
        "enum": _valor_json(enum[:MAX_OPCIONES]) if isinstance(enum, list) and enum else None,
        "ejemplo": _valor_corto(_ejemplo(doc, p, esquema, items)),
        "porDefecto": _valor_corto(esquema["default"] if "default" in esquema else p.get("default")),
        "lista": lista,
        "separador": _separador_lista(p, donde) if lista else None,
    }
    return d


def _declarados(doc: dict, item: dict, op: dict) -> list:
    """Los parámetros que declaran la ruta y la operación, tal como vienen. Lo que no es una lista (una especificación mal escrita) no declara nada: que
    una operación venga mal no impide leer las demás."""
    return [_resolver_ref(doc, p) for quien in (item, op) if isinstance(quien.get("parameters"), list) for p in quien["parameters"]]


# ── El cuerpo de una operación POST (NEX-680) ───────────────────────────────


class _CuerpoNoLeido(Exception):
    """La operación pide un cuerpo que no se sabe mandar (XML, texto suelto…): no se ofrece."""


def _es_archivo(esquema: dict) -> str | None:
    """`binario` si el esquema pide un archivo tal cual (`format: binary`; `type: file`, de Swagger 2; `contentMediaType`, de OpenAPI 3.1) o `base64` si lo
    pide como texto en base64 (`format: byte`, `contentEncoding: base64`). `None` si no es un archivo."""
    formato = str(esquema.get("format") or "").strip().lower()
    if formato in ("byte", "base64") or str(esquema.get("contentEncoding") or "").strip().lower() == "base64":
        return "base64"
    medio = str(esquema.get("contentMediaType") or "").strip().lower()
    if esquema.get("type") == "file" or formato == "binary" or (medio and not re.search(r"json|text|xml", medio) and esquema.get("type") in (None, "string")):
        return "binario"
    return None


def _propiedades_del_cuerpo(doc: dict, esquema: Any, nivel: int = 0) -> tuple[dict, set[str]]:
    """Las propiedades de un objeto del cuerpo y cuáles exige: las suyas, las que hereda (`allOf`) y las de sus variantes (`oneOf`, `anyOf`), de las que
    ninguna es obligatoria porque puede venir cualquiera. Las de solo lectura (`readOnly`) son de la respuesta y no se mandan."""
    esquema = _resolver_ref(doc, esquema)
    if not isinstance(esquema, dict) or nivel > MAX_NIVELES_DE_DATOS:
        return {}, set()
    propiedades: dict = {}
    obligatorias: set[str] = set()
    for llave in ("allOf", "oneOf", "anyOf"):
        for variante in esquema.get(llave) if isinstance(esquema.get(llave), list) else ():
            suyas, exige = _propiedades_del_cuerpo(doc, variante, nivel + 1)
            propiedades |= suyas
            if llave == "allOf":
                obligatorias |= exige
    if isinstance(esquema.get("properties"), dict):
        propiedades |= esquema["properties"]
    if isinstance(esquema.get("required"), list):
        obligatorias |= {x for x in esquema["required"] if isinstance(x, str)}
    visibles = {}
    for nombre, hijo in propiedades.items():
        resuelto = _resolver_ref(doc, hijo)
        if isinstance(nombre, str) and nombre.strip() and not (isinstance(resuelto, dict) and resuelto.get("readOnly") is True):
            visibles[nombre] = hijo
    return visibles, obligatorias


def _parametro_de_cuerpo(doc: dict, llave: list[str], crudo: Any, requerido: bool, declarado: dict | None = None) -> dict:
    """Un dato del cuerpo como parámetro. `llave` es dónde va dentro del cuerpo (vacía: el cuerpo entero es ese dato). Uno que no es un dato suelto ni
    una lista de datos sueltos (un objeto sin forma declarada, una lista de objetos) se escribe como JSON (`json`). `declarado` es el parámetro de Swagger 2
    (`in: formData`), que trae su descripción y su ejemplo fuera del esquema."""
    esquema = _esquema_efectivo(doc, crudo)
    declarado = declarado or {}
    tipo = esquema.get("type") if isinstance(esquema.get("type"), str) else "string"
    archivo = _es_archivo(esquema)
    lista, como_json, items = False, False, {}
    if archivo:
        tipo = "string"
    elif tipo == "array":
        items = _esquema_efectivo(doc, esquema.get("items") or {})
        if _es_archivo(items):
            archivo, tipo = _es_archivo(items), "string"  # una lista de archivos: se manda uno
        elif items.get("type") in _TIPOS and not _propiedades_del_cuerpo(doc, items)[0]:
            lista, tipo = True, items["type"]
        else:
            como_json, tipo = True, "string"
    elif tipo not in _TIPOS or (not isinstance(esquema.get("type"), str) and _propiedades_del_cuerpo(doc, crudo)[0]):
        como_json, tipo = True, "string"  # un objeto sin propiedades declaradas, o más hondo de lo que se lee
    enum = items.get("enum") if lista else esquema.get("enum")
    ejemplo = None if archivo else _ejemplo(doc, declarado, esquema, items)
    omision = None if archivo else esquema.get("default")
    if como_json:
        ejemplo, omision = (None if v is None else v if isinstance(v, str) else json.dumps(_valor_json(v), ensure_ascii=False) for v in (ejemplo, omision))
    d = {
        "nombre": (".".join(llave) or NOMBRE_DEL_CUERPO)[:200],
        "en": "body",
        "requerido": requerido,
        "tipo": tipo,
        "descripcion": _sin_html(declarado.get("description") or esquema.get("description"), 1000),
        "enum": _valor_json(enum[:MAX_OPCIONES]) if isinstance(enum, list) and enum and not archivo else None,
        "ejemplo": _valor_corto(ejemplo),
        "porDefecto": _valor_corto(omision),
        "lista": lista,
        "separador": None,
        "llave": [str(x)[:200] for x in llave],
    }
    if archivo:
        d["archivo"] = archivo
    if como_json:
        d["json"] = True
    return d


def _parametros_de_cuerpo(doc: dict, esquema: Any, forma: str, requerido: bool) -> list[dict]:
    """Los datos que pide el cuerpo, cada uno como un parámetro. De un JSON se bajan sus objetos anidados (`domicilio.cp`), hasta `MAX_NIVELES_DE_CUERPO`;
    de un formulario o un multipart solo se leen sus campos (uno anidado viaja como JSON). Un cuerpo que no es un objeto con propiedades es UN parámetro,
    obligatorio si el cuerpo lo es (`requerido`). De un objeto, lo obligatorio es lo que él exige (`required`), diga lo que diga la operación de su cuerpo:
    muchas especificaciones no marcan el cuerpo como obligatorio aunque sin esos datos la API rechace la llamada."""
    salida: list[dict] = []

    def bajar(llave: list[str], crudo: Any, exigido: bool, nivel: int) -> None:
        if len(salida) >= MAX_PARAMETROS_DE_CUERPO:
            return
        propiedades, obligatorias = ({}, set()) if _es_archivo(_esquema_efectivo(doc, crudo)) else _propiedades_del_cuerpo(doc, crudo)
        if propiedades and nivel < (MAX_NIVELES_DE_CUERPO if forma == "json" else 1):
            for nombre, hijo in propiedades.items():
                bajar([*llave, nombre], hijo, (exigido or nivel == 0) and nombre in obligatorias, nivel + 1)
            return
        salida.append(_parametro_de_cuerpo(doc, llave, crudo, exigido))

    bajar([], esquema, requerido, 0)
    return salida


def _forma_de(tipo: str) -> str | None:
    """Con qué forma se manda un tipo de contenido, o `None` si no se sabe mandar."""
    if tipo == "multipart/form-data":
        return "multipart"
    if tipo == "application/json" or tipo.endswith("+json"):
        return "json"
    if tipo == "application/x-www-form-urlencoded":
        return "formulario"
    if tipo in ("application/octet-stream", "application/pdf") or tipo.startswith("image/"):
        return "archivo"
    return None


def _cuerpo_declarado(doc: dict, item: dict, op: dict) -> tuple[str | None, str | None, list[dict]]:
    """Qué cuerpo pide una operación POST: `(forma, tipo de contenido, parámetros)`. `forma` es una de `FORMAS_DE_CUERPO`, o `None` si no lleva cuerpo.
    Si declara varias maneras de mandarlo se toma la primera que se sepa, en el orden de `FORMAS_DE_CUERPO`. Levanta `_CuerpoNoLeido` si ninguna."""
    cuerpo = _resolver_ref(doc, op.get("requestBody"))
    if isinstance(cuerpo, dict) and isinstance(cuerpo.get("content"), dict) and cuerpo["content"]:  # OpenAPI 3
        por_forma: dict[str, tuple[str, Any]] = {}
        for tipo, medio in cuerpo["content"].items():
            tipo = str(tipo).split(";")[0].strip().lower()
            medio = _resolver_ref(doc, medio)
            esquema = medio.get("schema") if isinstance(medio, dict) else None
            forma = _forma_de(tipo)
            if forma is None and tipo in ("*/*", "application/*") and isinstance(esquema, dict):
                # «cualquier cosa»: un archivo si su esquema lo dice; si no, JSON, que es como se manda un objeto.
                forma, tipo = ("archivo", "application/octet-stream") if _es_archivo(_esquema_efectivo(doc, esquema)) else ("json", "application/json")
            if forma is not None:
                por_forma.setdefault(forma, (tipo, esquema))
        forma = next((f for f in FORMAS_DE_CUERPO if f in por_forma), None)
        if forma is None:
            raise _CuerpoNoLeido()
        tipo, esquema = por_forma[forma]
        requerido = bool(cuerpo.get("required"))
        if forma == "archivo":
            return forma, tipo, [{**_parametro_de_cuerpo(doc, [], {"type": "string", "format": "binary"}, True), "nombre": "archivo"}]
        return forma, tipo, _parametros_de_cuerpo(doc, esquema if esquema is not None else {}, forma, requerido)

    # Swagger 2: el cuerpo son parámetros `in: formData` (un formulario) o UNO `in: body` (un JSON, o el archivo tal cual).
    declarados = [p for p in _declarados(doc, item, op)
                  if isinstance(p, dict) and isinstance(p.get("name"), str) and p.get("in") in ("formData", "body")]
    if not declarados:
        return None, None, []
    dichos = op.get("consumes") or doc.get("consumes")
    consume = [x.split(";")[0].strip().lower() for x in dichos if isinstance(x, str)] if isinstance(dichos, list) else []
    de_formulario = [p for p in declarados if p["in"] == "formData"]
    if de_formulario:
        parametros = [
            {**_parametro_de_cuerpo(doc, [p["name"]], {k: v for k, v in p.items() if k in ("type", "format", "items", "enum", "default")}, bool(p.get("required")), p)}
            for p in de_formulario[:MAX_PARAMETROS_DE_CUERPO]
        ]
        multipart = "multipart/form-data" in consume or any(p.get("archivo") == "binario" for p in parametros)
        return ("multipart", "multipart/form-data", parametros) if multipart else ("formulario", "application/x-www-form-urlencoded", parametros)
    entero = declarados[0]
    de_archivo = next((t for t in consume if _forma_de(t) == "archivo"), None)
    if de_archivo and not any(_forma_de(t) == "json" for t in consume):
        return "archivo", de_archivo, [{**_parametro_de_cuerpo(doc, [], {"type": "string", "format": "binary"}, True), "nombre": "archivo"}]
    if consume and not any(_forma_de(t) == "json" for t in consume):
        raise _CuerpoNoLeido()
    return "json", next((t for t in consume if _forma_de(t) == "json"), "application/json"), _parametros_de_cuerpo(doc, entero.get("schema") or {}, "json", bool(entero.get("required")))


def _formas_de_autenticarse(doc: dict) -> list[dict]:
    """Los esquemas de seguridad que declara la especificación: en OpenAPI 3, `components.securitySchemes`; en Swagger 2, `securityDefinitions`."""
    componentes = doc.get("components") if isinstance(doc.get("components"), dict) else {}
    esquemas = componentes.get("securitySchemes") or doc.get("securityDefinitions")
    resueltos = [_resolver_ref(doc, e) for e in esquemas.values()] if isinstance(esquemas, dict) else []
    return [e for e in resueltos if isinstance(e, dict)]


def _bearer_declarado(doc: dict) -> bool:
    """¿La especificación dice que a la API se entra con un token Bearer, y con nada más? (`type: http`, `scheme: bearer`.) Con otra forma además de esa no
    se sabe cuál es la de quien la conecta."""
    formas = _formas_de_autenticarse(doc)
    return bool(formas) and all(e.get("type") == "http" and str(e.get("scheme") or "").strip().lower() == "bearer" for e in formas)


def _oauth2_declarado(doc: dict, url_base: str) -> dict | None:
    """Lo que la especificación dice de su OAuth2 con client credentials, para no tener que escribirlo: `{urlToken, permisos: [{nombre, descripcion}]}`,
    o None si no lo declara (en OpenAPI 3, el flujo `clientCredentials`; en Swagger 2, `application`). Una dirección relativa se completa con la URL
    base."""
    for esquema in _formas_de_autenticarse(doc):
        if esquema.get("type") != "oauth2":
            continue
        flujos = esquema.get("flows")
        flujo = flujos.get("clientCredentials") if isinstance(flujos, dict) else (esquema if esquema.get("flow") == "application" else None)
        if not isinstance(flujo, dict):
            continue
        url = _texto_corto(flujo.get("tokenUrl"), MAX_URL)
        if url and not re.match(r"https?://", url, re.IGNORECASE):
            url = urljoin(url_base.rstrip("/") + "/", url) if re.match(r"https?://", url_base, re.IGNORECASE) else ""
        permisos = flujo.get("scopes") if isinstance(flujo.get("scopes"), dict) else {}
        return {
            "urlToken": url[:MAX_URL],
            "permisos": [{"nombre": str(k)[:200], "descripcion": _sin_html(v, 300)} for k, v in list(permisos.items())[:60] if str(k).strip()],
        }
    return None


def analizar_spec(texto: str) -> dict:
    """`{titulo, version, urlBaseSugerida, operaciones: [...], ignoradas, oauth2, bearer}`: las operaciones GET y, después, las POST (NEX-680; cada una
    dice su `metodo`, y las POST, además, la forma de su `cuerpo`). `ignoradas` cuenta las demás (PUT, PATCH, DELETE y las POST cuyo cuerpo no se sabe
    mandar). `oauth2` y `bearer`: ver `_oauth2_declarado` y `_bearer_declarado`."""
    return _analizar(_cargar_spec(texto))[0]


def _parametros_de(doc: dict, item: dict, op: dict) -> list[dict]:
    """Los parámetros de ruta, consulta y cabecera de una operación: los de su ruta y los suyos, sin repetir."""
    parametros, vistos = [], set()
    for p in _declarados(doc, item, op):
        d = _parametro(doc, p)
        if d and (d["nombre"], d["en"]) not in vistos:
            vistos.add((d["nombre"], d["en"]))
            parametros.append(d)
    return parametros


def _analizar(doc: dict) -> tuple[dict, dict[str, dict]]:
    """Lo de `analizar_spec` y, por id, cada operación como viene en la especificación."""
    operaciones, ignoradas = [], 0
    crudas: list[dict] = []
    de_envio: list[tuple[dict, dict]] = []
    for ruta, item in (doc.get("paths") or {}).items():
        item = _resolver_ref(doc, item)
        if not isinstance(ruta, str) or not isinstance(item, dict):
            continue
        ignoradas += sum(1 for m in ("put", "patch", "delete") if isinstance(item.get(m), dict))
        op = item.get("get")
        if isinstance(op, dict) and len(operaciones) < MAX_OPERACIONES:
            operaciones.append({
                "id": _id_de_operacion(op.get("operationId"), ruta),
                "metodo": "GET",
                "ruta": ruta[:500],
                "resumen": _sin_html(op.get("summary"), 300),
                "descripcion": _sin_html(op.get("description"), 2000),
                "parametros": _parametros_de(doc, item, op),
            })
            crudas.append(op)
        # NEX-680: las POST se leen aparte y van DESPUÉS de todas las GET, para que el id de una GET (que es con lo que la guardan los conectores que ya
        # existen) no cambie porque la especificación traiga una POST con el mismo `operationId`.
        op = item.get("post")
        if isinstance(op, dict):
            if len(de_envio) >= MAX_OPERACIONES:
                ignoradas += 1
                continue
            try:
                forma, tipo, del_cuerpo = _cuerpo_declarado(doc, item, op)
            except _CuerpoNoLeido:
                ignoradas += 1
                continue
            parametros = _parametros_de(doc, item, op)
            # El nombre de cada parámetro es con lo que se le da valor: uno del cuerpo que se llame igual que uno de la ruta o la consulta se distingue.
            nombres = {p["nombre"] for p in parametros}
            for p in del_cuerpo:
                if p["nombre"] in nombres:
                    p["nombre"] = f"{NOMBRE_DEL_CUERPO}.{p['nombre']}"[:200]
                if p["nombre"] not in nombres:
                    nombres.add(p["nombre"])
                    parametros.append(p)
            de_envio.append(({
                "id": _id_de_operacion(op.get("operationId"), ruta, "post"),
                "metodo": "POST",
                "ruta": ruta[:500],
                "resumen": _sin_html(op.get("summary"), 300),
                "descripcion": _sin_html(op.get("description"), 2000),
                "parametros": parametros,
                "cuerpo": forma,
                "tipoDeCuerpo": tipo,
            }, op))
    for operacion, cruda in de_envio:
        if len(operaciones) >= MAX_OPERACIONES:  # el tope es del total: primero caben las GET
            ignoradas += 1
            continue
        operaciones.append(operacion)
        crudas.append(cruda)
    if not operaciones:
        raise Invalido("La especificación no tiene ninguna operación que se pueda consultar (GET, o POST con un cuerpo que se sepa mandar).")
    _hacer_unicos(operaciones)
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    version = f"OpenAPI {doc['openapi']}" if doc.get("openapi") else f"Swagger {doc.get('swagger')}"
    url_base = _url_base_sugerida(doc)[:MAX_URL]
    return {
        "titulo": _texto_corto(info.get("title"), 200),
        "version": version[:40],
        "urlBaseSugerida": url_base,
        "operaciones": operaciones,
        "ignoradas": ignoradas,
        "oauth2": _oauth2_declarado(doc, url_base),
        "bearer": _bearer_declarado(doc),
    }, {o["id"]: cruda for o, cruda in zip(operaciones, crudas)}


# ── Qué datos trae una operación (NEX-659) ──────────────────────────────────

#: De la respuesta de una operación: cuántos datos se conocen (los que declara la especificación, que en la del clima son más de 800, y los que se aprenden
#: al probarla), a cuántos niveles y cuántos valores posibles de cada uno.
MAX_DECLARADOS = 1000
MAX_APRENDIDOS = 60
MAX_NIVELES_DE_DATOS = 6
MAX_VALORES_DE_DATO = 12


def _nombre_declarado(nombre: Any) -> bool:
    """¿El nombre de un dato se puede escribir en una ruta («adeudos[].monto»)? Sus puntos y corchetes se confundirían con los de ella."""
    return isinstance(nombre, str) and 0 < len(nombre.strip()) <= 60 and not re.search(r"[.\[\]«»\r\n]", nombre)


def _nombre_aprendido(nombre: Any) -> bool:
    """Un nombre que no declaró nadie sino que venía en una respuesta: con pinta de dato (un RFC, una fecha, un correo, una persona) no se guarda."""
    return _nombre_declarado(nombre) and re.fullmatch(r"[^\W\d][\w$-]*", nombre) is not None and not re.search(r"\d{4}", nombre)


def _bajo(campo: str, nombre: str) -> str:
    return f"{campo}.{nombre}" if campo else nombre


def _propiedades(doc: dict, esquema: dict, nivel: int = 0) -> dict:
    """Las propiedades de un objeto con las de sus variantes: `allOf` es herencia y, de `oneOf` y `anyOf`, puede venir cualquiera."""
    salida: dict = {}
    for llave in ("allOf", "oneOf", "anyOf"):
        for variante in esquema.get(llave) if isinstance(esquema.get(llave), list) and nivel < MAX_NIVELES_DE_DATOS else ():
            salida |= _propiedades(doc, _esquema_efectivo(doc, variante), nivel + 1)
    return salida | (esquema["properties"] if isinstance(esquema.get("properties"), dict) else {})


def _respuesta_declarada(doc: dict, op: dict) -> tuple[Any, Any]:
    """`(esquema, ejemplo)` de lo que contesta una operación cuando sale bien: 200, otro 2xx o `default`."""
    respuestas = {str(k).upper(): v for k, v in op["responses"].items()} if isinstance(op.get("responses"), dict) else {}
    llave = "200" if "200" in respuestas else next((k for k in sorted(respuestas) if k.startswith("2")), "DEFAULT")
    r = _resolver_ref(doc, respuestas.get(llave))
    if not isinstance(r, dict):
        return None, None

    def de_json(por_tipo: Any) -> Any:
        return next((v for k, v in por_tipo.items() if "json" in str(k).lower()), None) if isinstance(por_tipo, dict) else None

    if "content" not in r:
        return r.get("schema"), de_json(r.get("examples"))  # Swagger 2
    medio = de_json(r["content"])
    medio = medio if isinstance(medio, dict) else {}
    ejemplo = medio.get("example")
    if ejemplo is None and isinstance(medio.get("examples"), dict):
        primero = _resolver_ref(doc, next(iter(medio["examples"].values()), None))
        ejemplo = primero.get("value") if isinstance(primero, dict) else None
    return medio.get("schema"), ejemplo


def _datos_declarados(doc: dict, op: dict) -> list[dict]:
    """Los datos sueltos que la especificación dice que trae una operación, los menos anidados primero: `[{campo, tipo, descripcion, valores}]`. `campo` es
    su ruta, con `[]` por cada lista («adeudos[].monto»); `tipo`, texto, numero, si_no o fecha. Si no declara su forma, los de su ejemplo."""
    esquema, ejemplo = _respuesta_declarada(doc, op)
    datos: dict[str, dict] = {}
    cola = deque([(esquema, "", 0)])
    while cola and len(datos) < MAX_DECLARADOS:
        esquema, campo, nivel = cola.popleft()
        esquema = _esquema_efectivo(doc, esquema)
        propiedades = _propiedades(doc, esquema)
        if propiedades or "items" in esquema or esquema.get("type") in ("array", "object"):
            if nivel < MAX_NIVELES_DE_DATOS:
                cola.extend((hijo, _bajo(campo, n), nivel + 1) for n, hijo in propiedades.items() if _nombre_declarado(n))
                if not propiedades and "items" in esquema:
                    cola.append((esquema["items"], campo + "[]", nivel + 1))
        elif campo:
            tipo, formato, valores = esquema.get("type"), esquema.get("format"), esquema.get("enum")
            datos.setdefault(campo, {
                "campo": campo,
                "tipo": {"integer": "numero", "number": "numero", "boolean": "si_no"}.get(str(tipo)) or ("fecha" if formato in ("date", "date-time") else "texto"),
                "descripcion": _sin_html(esquema.get("description"), 160),
                "valores": [_texto(v)[:60] for v in valores if v is not None][:MAX_VALORES_DE_DATO] if isinstance(valores, list) else [],
            })
    return list(datos.values()) or _datos_aprendidos(ejemplo)


def _datos_aprendidos(respuesta: Any) -> list[dict]:
    """Lo mismo, de una respuesta de verdad: `[{campo, tipo}]`, SOLO los nombres y su tipo. Un objeto con más llaves que `MAX_APRENDIDOS` no es un registro
    sino un directorio de datos (por fecha, por persona), y se deja fuera."""
    datos: dict[str, str | None] = {}
    cola = deque([(respuesta, "", 0)])
    while cola and len(datos) < MAX_APRENDIDOS:
        v, campo, nivel = cola.popleft()
        if isinstance(v, dict):
            if nivel < MAX_NIVELES_DE_DATOS and len(v) <= MAX_APRENDIDOS:
                cola.extend((hijo, _bajo(campo, n), nivel + 1) for n, hijo in v.items() if _nombre_aprendido(n))
        elif isinstance(v, list):
            if nivel < MAX_NIVELES_DE_DATOS:
                cola.extend((x, campo + "[]", nivel + 1) for x in v[:5])
        elif campo and datos.get(campo) is None:  # el que vino vacío se queda sin tipo hasta que otro de la lista lo traiga
            datos[campo] = (
                None if v is None else "si_no" if isinstance(v, bool) else "numero" if isinstance(v, (int, float))
                else "fecha" if isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}(?!\d)", v) else "texto"
            )
    return [{"campo": c, "tipo": t or "texto"} for c, t in datos.items()]


# ── Hablar con un tercero, sin pegarle a la red interna ─────────────────────


class _Limite:
    """Cuántas llamadas puede hacer una organización en un minuto."""

    def __init__(self, tope: Callable[[], int], mensaje: str) -> None:
        self._tope, self._mensaje = tope, mensaje
        self._candado = threading.Lock()
        self._llamadas: dict[str, deque] = {}

    def tomar(self, tenant: str) -> None:
        ahora = time.monotonic()
        with self._candado:
            cola = self._llamadas.setdefault(tenant, deque())
            while cola and ahora - cola[0] > 60:
                cola.popleft()
            if len(cola) >= self._tope():
                raise Limite(self._mensaje)
            cola.append(ahora)


#: Las consultas del motor de reglas (el lienzo con sus ejemplos y cada ejecución) tienen su propio tope, más holgado que el de las pruebas: una
#: ejecución puede hacer varias y no debe quedarse sin ellas porque alguien estuvo probando. Las de la Búsqueda, también: preguntar no debe detener un proceso.
CONSULTAS_POR_MINUTO = 120
limite = _Limite(lambda: LLAMADAS_POR_MINUTO, "Se hicieron muchas llamadas a APIs externas en el último minuto. Espera un momento e intenta de nuevo.")
limite_consultas = _Limite(
    lambda: CONSULTAS_POR_MINUTO, "Los procesos consultaron demasiadas veces las APIs externas en el último minuto. Espera un momento e intenta de nuevo."
)
limite_busqueda = _Limite(lambda: config.BUSQUEDA_CONECTOR_POR_MINUTO, "La Búsqueda llegó a su tope de llamadas por minuto a los conectores.")


def _url_permitida(url: str) -> tuple[str, str, int]:
    """`(esquema, host, puerto)` de una URL con la forma permitida. Solo mira la forma; la dirección la revisa `_pedir` al conectar."""
    try:
        partes = urlsplit((url or "").strip())
        host = partes.hostname
        puerto = partes.port
    except ValueError as exc:
        raise Invalido("La dirección no es válida.") from exc
    esquema = (partes.scheme or "").lower()
    if esquema not in ("https", "http") or not host:
        raise Invalido("La dirección debe empezar con https://.")
    if partes.username or partes.password:
        raise Invalido("La dirección no puede llevar usuario ni contraseña: la credencial va aparte.")
    if esquema == "http" and not (config.WEBHOOKS_PERMITIR_LOCAL and host in ("localhost", "127.0.0.1", "::1")):
        raise Invalido("La dirección debe empezar con https://: la información (y la credencial) no viaja sin cifrar.")
    return esquema, host, puerto or (443 if esquema == "https" else 80)


def _resolver(host: str, puerto: int) -> str:
    """La IP a la que se va a conectar, ya revisada. La guarda de siempre (`entrega_webhooks._resolver`), salvo para un servidor de
    `CONECTORES_INTERNOS_PERMITIDOS`: ese puede estar en una red interna, pero nunca en loopback, link-local (ahí viven los metadatos de una
    nube), sin especificar ni multidifusión."""
    if host.lower().rstrip(".") not in config.CONECTORES_INTERNOS_PERMITIDOS:
        return entrega_webhooks._resolver(host, puerto)
    try:
        infos = socket.getaddrinfo(host, puerto, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise entrega_webhooks.Rechazo(f"No se pudo resolver el nombre {host}. Revisa que la URL esté bien escrita.") from exc
    direcciones = []
    for *_, direccion in infos:
        try:
            direcciones.append(ipaddress.ip_address(str(direccion[0]).split("%")[0]))
        except ValueError:
            continue
    if not direcciones:
        raise entrega_webhooks.Rechazo(f"No se pudo resolver el nombre {host}. Revisa que la URL esté bien escrita.")
    for d in direcciones:
        d = getattr(d, "ipv4_mapped", None) or d
        if d.is_loopback or d.is_link_local or d.is_unspecified or d.is_multicast:
            raise entrega_webhooks.Rechazo(_MENSAJE_INTERNA, definitivo=True)
    return str(direcciones[0])


def _de(quien: str) -> str:
    """«de la API», «del servidor de autorización»."""
    return f"del {quien[3:]}" if quien.startswith("el ") else f"de {quien}"


@functools.lru_cache(maxsize=1)
def _autoridades() -> ssl.SSLContext:
    """Con qué autoridades se revisa el certificado de cada servidor: las de httpx, cargadas una sola vez. `httpx.Client` las volvería a cargar en cada
    llamada, y ese tiempo (0.4 s en la laptop) se le achacaría a la API; una pregunta de la Búsqueda hace hasta tres a la vez."""
    return httpx.create_ssl_context(trust_env=False)


def _pedir(url: str, *, params: list[tuple[str, str]] | None = None, headers: dict | None = None, auth: tuple[str, str] | None = None,
           maximo: int = MAX_BYTES_RESPUESTA, formulario: dict[str, Any] | None = None, quien: str = "la API", metodo: str | None = None,
           contenido: bytes | None = None, partes: list[tuple[str, tuple]] | None = None) -> dict:
    """UNA petición a `url`, conectando a la IP ya revisada: un GET o un POST. El POST lleva `formulario` (un formulario: el token de OAuth2 y las
    operaciones POST que lo piden así), `partes` (multipart, como las entiende httpx: `(campo, (nombre de archivo o None, contenido, tipo))`) o
    `contenido` (el cuerpo tal cual; su tipo va en `headers`). Sin `metodo`, es POST si lleva `formulario` y GET si no.
    `{estatus, tipo, cuerpo (bytes), recortado, ms, ubicacion}`; `ubicacion` es a dónde redirige una 3xx (no se sigue). Levanta `Rechazo` si la
    dirección no está permitida o no se pudo hablar con `quien`."""
    quien_inicial = quien[:1].upper() + quien[1:]
    try:
        esquema, host, puerto = _url_permitida(url)
    except Invalido as exc:
        raise Rechazo(str(exc)) from exc
    try:
        ip = _resolver(host, puerto)
    except entrega_webhooks.Rechazo as exc:
        raise Rechazo(_MENSAJE_INTERNA if exc.definitivo else str(exc)) from exc
    if esquema == "http" and not ipaddress.ip_address(ip).is_loopback:
        raise Rechazo("La dirección debe empezar con https://.")
    direccion = urlsplit(url)  # no `partes`: así se llama lo que va en multipart
    defecto = 443 if esquema == "https" else 80
    nombre = f"[{host}]" if ":" in host else host
    destino_ip = f"[{ip}]" if ":" in ip else ip
    consulta = direccion.query
    if params:
        consulta = "&".join(x for x in (consulta, urlencode(params, doseq=True)) if x)
    destino = f"{esquema}://{destino_ip}:{puerto}{direccion.path or '/'}" + (f"?{consulta}" if consulta else "")
    cabeceras = {
        "Accept": ACCEPT,
        "User-Agent": USER_AGENT,
        **(headers or {}),
        "Host": nombre if puerto == defecto else f"{nombre}:{puerto}",
    }
    extensiones = {"sni_hostname": host} if esquema == "https" else {}
    metodo = metodo or ("GET" if formulario is None else "POST")
    autoridades = _autoridades()
    inicio = time.monotonic()
    reservada = llamada_reservada.set(True)  # la dirección puede llevar la credencial o el dato de una persona: httpx no la escribe en el log
    try:
        with httpx.Client(verify=autoridades, timeout=TIMEOUT_S, follow_redirects=False, trust_env=False) as cliente:
            with cliente.stream(metodo, destino, headers=cabeceras, auth=auth, data=formulario, content=contenido, files=partes, extensions=extensiones) as r:
                trozos, total, recortado = [], 0, False
                for trozo in r.iter_bytes():
                    # El `timeout` de httpx cuenta el tiempo SIN recibir nada: una API que suelta la respuesta a gotas lo libraría para siempre.
                    # Esto pone el tope al total (se revisa con cada trozo, así que como mucho se pasa por otra espera sin recibir nada).
                    if time.monotonic() - inicio > TIMEOUT_S:
                        raise Rechazo(f"{quien_inicial} tardó más de {TIMEOUT_S} segundos en terminar de responder.")
                    total += len(trozo)
                    if total > maximo:
                        trozos.append(trozo[: maximo - (total - len(trozo))])
                        recortado = True
                        break
                    trozos.append(trozo)
                estatus = r.status_code
                tipo = r.headers.get("content-type", "")
                ubicacion = r.headers.get("location")
    except httpx.TimeoutException as exc:
        raise Rechazo(f"{quien_inicial} no respondió en {TIMEOUT_S} segundos.") from exc
    except httpx.ConnectError as exc:
        if "certificate" in str(exc).lower():
            raise Rechazo(f"El certificado HTTPS {_de(quien)} no es válido para ese nombre.") from exc
        raise Rechazo(f"No se pudo conectar con {quien}.") from exc
    except httpx.HTTPError as exc:
        raise Rechazo(f"La conexión con {quien} falló antes de recibir respuesta.") from exc
    finally:
        llamada_reservada.reset(reservada)
    ms = round((time.monotonic() - inicio) * 1000)
    logger.info("Conectores: %s a %s → %s en %s ms", metodo, host, estatus, ms)
    return {
        "estatus": estatus,
        "tipo": tipo,
        "cuerpo": b"".join(trozos),
        "recortado": recortado,
        "ms": ms,
        "ubicacion": urljoin(url, ubicacion) if ubicacion else None,
    }


def descargar_spec(tenant: str, url: str) -> str:
    """Trae la especificación de una dirección (el /openapi.json de un FastAPI, un .yml en GitHub…). Sigue hasta 3 redirecciones, revisando
    cada una con la misma guarda."""
    _url_permitida(url)
    limite.tomar(tenant)
    actual = url.strip()
    for _ in range(MAX_REDIRECCIONES_SPEC + 1):
        r = _pedir(actual, maximo=MAX_BYTES_SPEC + 1, headers={"Accept": ACCEPT_SPEC})
        if 300 <= r["estatus"] < 400 and r["ubicacion"]:
            actual = r["ubicacion"]
            continue
        break
    else:
        raise Rechazo("La dirección redirige demasiadas veces.")
    if r["estatus"] != 200:
        raise Rechazo(f"La dirección de la especificación respondió {r['estatus']}.")
    if r["recortado"] or len(r["cuerpo"]) > MAX_BYTES_SPEC:
        raise Rechazo("La especificación pesa más de 3 MB.")
    texto = r["cuerpo"].decode("utf-8", errors="replace").strip()
    if texto.startswith("<"):
        raise Rechazo("Esa dirección devuelve una página HTML, no una especificación: suele ser la página de documentación. En FastAPI usa /openapi.json.")
    return texto


# ── El token de OAuth2 (client credentials) ─────────────────────────────────

_SERVIDOR = "el servidor de autorización"
#: Lo que significan los códigos de error del estándar (RFC 6749 §5.2), dicho para quien da de alta el conector.
_ERRORES_DE_TOKEN = {
    "invalid_client": "el client id o el secret no son correctos",
    "unauthorized_client": "esa aplicación no tiene permiso para pedir tokens con client credentials",
    "invalid_scope": "alguno de los permisos que se piden no existe o no está autorizado para esa aplicación",
    "unsupported_grant_type": "ese servidor no entrega tokens con client credentials",
    "invalid_request": "el servidor de autorización no aceptó la petición",
}


class SinToken(Rechazo):
    """No se consiguió el token: a la API ni se le llamó."""


class _Token(NamedTuple):
    huella: str
    valor: str
    caduca: float  # reloj monótono: a partir de aquí se pide otro
    vence: float | None  # cuándo vence de verdad, si el servidor lo dijo


class _Tokens:
    """Los tokens ya conseguidos, uno por conector, SOLO en memoria: ni la base ni el log los ven. Con un solo proceso uvicorn alcanza; al reiniciar se
    piden otra vez. `huella` es la de la dirección, los permisos y la credencial con que se pidió: si el conector se edita, el de antes ya no sirve."""

    def __init__(self) -> None:
        self._candado = threading.Lock()
        self._guardados: dict[str, _Token] = {}
        self._turnos: dict[str, threading.Lock] = {}
        self._fallas: dict[tuple[str, str], tuple[float, SinToken]] = {}
        self._en_el_cuerpo: set[str] = set()

    def turno(self, conector: str) -> threading.Lock:
        """Quien pide el token de un conector lo hace solo; los demás esperan aquí y usan el suyo."""
        with self._candado:
            return self._turnos.setdefault(conector, threading.Lock())

    def ver(self, conector: str, huella: str) -> _Token | None:
        with self._candado:
            t = self._guardados.get(conector)
            return t if t is not None and t.huella == huella else None

    def guardar(self, conector: str, token: _Token) -> None:
        with self._candado:
            self._guardados[conector] = token

    def anotar_falla(self, conector: str, huella: str, exc: SinToken) -> None:
        with self._candado:
            self._fallas = {k: v for k, v in self._fallas.items() if k[0] != conector}
            self._fallas[conector, huella] = (time.monotonic(), exc)

    def falla_desde(self, conector: str, huella: str, momento: float) -> SinToken | None:
        """La falla de quien lo pidió mientras yo esperaba mi turno: no hay que repetirla por cada uno que esperaba."""
        with self._candado:
            cuando, exc = self._fallas.get((conector, huella), (float("-inf"), None))
            return exc if cuando >= momento else None

    def olvidar(self, conector: str) -> None:
        with self._candado:
            self._guardados.pop(conector, None)
            self._turnos.pop(conector, None)
            self._fallas = {k: v for k, v in self._fallas.items() if k[0] != conector}

    def va_en_el_cuerpo(self, url: str) -> bool:
        with self._candado:
            return url in self._en_el_cuerpo

    def recordar_forma(self, url: str, en_el_cuerpo: bool) -> None:
        with self._candado:
            (self._en_el_cuerpo.add if en_el_cuerpo else self._en_el_cuerpo.discard)(url)


_tokens = _Tokens()


def _tapar(texto: str, secretos: tuple[str, ...]) -> str:
    """`texto` sin la credencial, por si el otro lado la repite: en su respuesta o en la dirección a la que redirige, donde va codificada. Una de menos
    de 8 caracteres se deja: se confundiría con un dato de la respuesta («1234» dentro de un folio), y la respuesta es lo que usa el motor de reglas."""
    for secreto in secretos:
        if len(secreto) >= 8:
            for forma in {secreto, quote(secreto, safe=""), quote_plus(secreto)}:
                texto = texto.replace(forma, "••••")
    return texto


def _tapar_json(v: Any, secretos: tuple[str, ...]) -> Any:
    """Lo mismo en una respuesta ya interpretada: solo toca sus textos, así que sigue siendo el mismo JSON."""
    if isinstance(v, str):
        return _tapar(v, secretos)
    if isinstance(v, list):
        return [_tapar_json(x, secretos) for x in v]
    if isinstance(v, dict):
        return {_tapar(k, secretos): _tapar_json(x, secretos) for k, x in v.items()}
    return v


def _credencial_oauth2(cifrado: str) -> tuple[str, str]:
    """`(client id, secret)` de lo que se guardó cifrado."""
    datos = json.loads(_descifrar(cifrado))
    return datos["id"], datos["secreto"]


def _intento_de_token(url: str, cliente: str, secreto: str, permisos: str, en_el_cuerpo: bool) -> tuple[dict | None, str, str, int]:
    """Un POST a la dirección del token. `(respuesta, "", "", estatus)` si lo entregó; `(None, código de error, lo que dijo, estatus)` si no."""
    formulario = {"grant_type": "client_credentials", **({"scope": permisos} if permisos else {})}
    auth = None
    if en_el_cuerpo:
        formulario |= {"client_id": cliente, "client_secret": secreto}
    else:
        auth = (quote_plus(cliente), quote_plus(secreto))  # RFC 6749 §2.3.1: en la cabecera van codificados como formulario
    r = _pedir(url, formulario=formulario, auth=auth, headers={"Accept": "application/json"}, quien=_SERVIDOR)
    if 300 <= r["estatus"] < 400:
        raise Rechazo(f"el servidor de autorización respondió con una redirección ({r['estatus']})" + (f" a {r['ubicacion']}" if r["ubicacion"] else "")
                      + ". Usa la dirección final como dirección del token.")
    try:
        cuerpo = json.loads(r["cuerpo"].decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        cuerpo = None
    cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
    if 200 <= r["estatus"] < 300 and not cuerpo.get("error"):
        valor = cuerpo.get("access_token")
        # Va en una cabecera: ni espacios ni saltos de línea.
        if not isinstance(valor, str) or not re.fullmatch(r"[\x21-\x7e]{1,16384}", valor):
            raise Rechazo("el servidor de autorización contestó, pero sin un token que se pueda usar. Revisa la dirección del token.")
        return cuerpo, "", "", r["estatus"]
    error = cuerpo.get("error")
    return None, error.strip()[:80] if isinstance(error, str) else "", _texto_corto(cuerpo.get("error_description"), 300), r["estatus"]


def _que_tan_lejos(codigo: str) -> int:
    """De dos rechazos se enseña el que llegó más lejos: «los permisos no existen» dice más que «falta la credencial»."""
    return 0 if codigo in ("", "invalid_request") else 1 if codigo == "invalid_client" else 2


def _segundos(v: Any) -> int | None:
    try:
        return None if v is None or isinstance(v, bool) else max(0, int(float(v)))
    except (TypeError, ValueError, OverflowError):
        return None


def _pedir_token(fila: dict, huella: str) -> _Token:
    """Consigue un token nuevo. Levanta `Rechazo` con el motivo, sin la credencial."""
    url, permisos = fila["authTokenUrl"], fila["authScopes"] or ""
    cliente, secreto = _credencial_oauth2(fila["authSecretEncrypted"])
    pedido = time.monotonic()
    en_el_cuerpo = _tokens.va_en_el_cuerpo(url)
    cuerpo, codigo, dicho, estatus = _intento_de_token(url, cliente, secreto, permisos, en_el_cuerpo)
    if cuerpo is None and 400 <= estatus < 500 and estatus not in (404, 429) and _que_tan_lejos(codigo) < 2:
        # No todos los servidores aceptan la credencial en la cabecera, y otros solo ahí: se prueba la otra forma antes de darse por vencido. Si ya la
        # aceptó y rechaza otra cosa (los permisos), repetir no cambia nada.
        otro, codigo2, dicho2, estatus2 = _intento_de_token(url, cliente, secreto, permisos, not en_el_cuerpo)
        if otro is not None:
            cuerpo = otro
            _tokens.recordar_forma(url, not en_el_cuerpo)
        elif _que_tan_lejos(codigo2) > _que_tan_lejos(codigo):
            codigo, dicho, estatus = codigo2, dicho2, estatus2
    if cuerpo is None:
        motivo = _ERRORES_DE_TOKEN.get(codigo) or f"el servidor de autorización respondió {estatus}"
        if codigo:
            motivo += f" ({_tapar(codigo, (secreto, cliente))})"
        if estatus == 404:
            motivo += ". Revisa la dirección del token"
        elif dicho:
            motivo += f". Lo que contestó: «{_tapar(dicho, (secreto, cliente)).rstrip('.')}»"
        raise Rechazo(motivo + ".")
    vida = _segundos(cuerpo.get("expires_in"))
    util = VIDA_DE_TOKEN_SIN_DATO_S if vida is None else vida - min(MARGEN_DE_TOKEN_S, vida // 10)
    return _Token(huella, cuerpo["access_token"], pedido + util, None if vida is None else pedido + vida)


def _token_oauth2(fila: dict, rechazado: str | None = None) -> tuple[str, dict]:
    """El token para llamar a la API: el que se tenga si todavía sirve, o uno nuevo. `rechazado` es el que la API acaba de contestar con 401: ese ya no
    sirve aunque no haya vencido. Devuelve `(token, {estado, venceEn})` con `estado` `nuevo`, `reutilizado` o `renovado` (había uno y ya no servía) y
    `venceEn` en segundos, o None si el servidor no lo dijo."""
    conector = fila["publicId"]
    huella = hashlib.sha256("\n".join((fila["authTokenUrl"], fila["authScopes"] or "", fila["authSecretEncrypted"])).encode()).hexdigest()
    llegada = time.monotonic()
    with _tokens.turno(conector):
        previo = _tokens.ver(conector, huella)
        ahora = time.monotonic()
        if previo and previo.valor != rechazado and ahora < previo.caduca:
            token, estado = previo, "reutilizado"
        else:
            falla = _tokens.falla_desde(conector, huella, llegada)
            if falla is not None:
                raise falla
            try:
                token, estado = _pedir_token(fila, huella), "renovado" if previo else "nuevo"
            except Rechazo as exc:
                falla = SinToken(f"No se pudo obtener el token: {str(exc)[:1].lower()}{str(exc)[1:]}")
                _tokens.anotar_falla(conector, huella, falla)
                raise falla from exc
            _tokens.guardar(conector, token)
    return token.valor, {"estado": estado, "venceEn": None if token.vence is None else max(0, round(token.vence - time.monotonic()))}


# ── Probar una operación ────────────────────────────────────────────────────


def _texto(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def _elementos(valor: Any) -> list[str]:
    crudos = list(valor) if isinstance(valor, (list, tuple)) else str(valor).split(",")
    return [t for t in (_texto(x).strip() for x in crudos) if t]


# ── El cuerpo y el archivo de una operación POST (NEX-680) ──────────────────


class _Archivo(NamedTuple):
    """Un archivo listo para mandarse a una API."""

    nombre: str
    tipo: str
    contenido: bytes


class _NoSeArma(Exception):
    """Con esos valores no se puede armar la llamada: no se hace, y el mensaje dice por qué."""


def _nombre_de_archivo(nombre: Any) -> str:
    """El nombre con que viaja un archivo: sin lo que rompería la cabecera de su parte."""
    return re.sub(r"[\x00-\x1f\"\\/]+", "_", nombre if isinstance(nombre, str) else "").strip()[:200] or "archivo"


def _archivo_de_documento(tenant: str) -> Callable[[Any], _Archivo]:
    """De dónde sale el archivo cuando consulta un PROCESO: del documento de la organización cuyo id llega como valor del parámetro. Los bytes los lee
    el servidor del almacén; el navegador solo dijo cuál."""

    def leer(valor: Any) -> _Archivo:
        from servicios import almacen, documentos

        try:
            documento = documentos.obtener(tenant, valor.strip()) if isinstance(valor, str) else None
        except ValueError:
            documento = None
        if documento is None:
            raise _NoSeArma("El archivo que se iba a mandar no es un documento de la organización.")
        try:
            contenido = almacen.leer(documento["rutaRelativa"])
        except almacen.ErrorAlmacen as exc:
            raise _NoSeArma("No se pudo leer el archivo del documento para mandarlo a la API.") from exc
        return _Archivo(_nombre_de_archivo(documento.get("nombreOriginal")), documento.get("mime") or "application/octet-stream", contenido)

    return leer


def _archivo_de_prueba(valor: Any) -> _Archivo:
    """El archivo que eligió quien PRUEBA la operación: `{nombre, tipo, base64}`."""
    if not isinstance(valor, dict) or not isinstance(valor.get("base64"), str) or not valor["base64"].strip():
        raise _NoSeArma("Elige el archivo que se va a mandar.")
    try:
        contenido = base64.b64decode(valor["base64"].strip(), validate=True)
    except ValueError as exc:
        raise _NoSeArma("El archivo no llegó completo. Vuelve a elegirlo.") from exc
    if not contenido:
        raise _NoSeArma("El archivo está vacío.")
    if len(contenido) > MAX_BYTES_ARCHIVO_DE_PRUEBA:
        raise _NoSeArma(f"El archivo pesa más de {MAX_BYTES_ARCHIVO_DE_PRUEBA // (1024 * 1024)} MB: para probar la operación usa uno más chico.")
    tipo = valor.get("tipo").strip() if isinstance(valor.get("tipo"), str) else ""
    return _Archivo(_nombre_de_archivo(valor.get("nombre")), tipo if re.fullmatch(r"[\w.+-]+/[\w.+-]+", tipo) else "application/octet-stream", contenido)


def _convertido(p: dict, texto: str) -> Any:
    """El valor de un dato de un cuerpo JSON: del texto en que llega (de un campo de un documento, de un valor fijo) al tipo que declara la
    especificación. Un número acepta el signo de pesos y las comas de los miles («$ 1,250.50»)."""
    tipo = p.get("tipo")
    if tipo in ("integer", "number"):
        limpio = re.sub(r"^\$", "", texto.strip()).replace(" ", "")
        if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", limpio):
            limpio = limpio.replace(",", "")
        try:
            if re.fullmatch(r"[+-]?\d+", limpio):
                return int(limpio)
            numero = float(limpio) if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", limpio) else math.nan
        except ValueError:  # también un entero de miles de dígitos, que Python no convierte
            numero = math.nan
        if not math.isfinite(numero) or (tipo == "integer" and numero != int(numero)):
            raise _NoSeArma(f"El valor de «{p['nombre']}» no es {'un número entero' if tipo == 'integer' else 'un número'}: «{texto[:60]}».")
        return int(numero) if tipo == "integer" else numero
    if tipo == "boolean":
        bajo = texto.strip().lower()
        if bajo in ("true", "1", "si", "sí", "verdadero"):
            return True
        if bajo in ("false", "0", "no", "falso"):
            return False
        raise _NoSeArma(f"El valor de «{p['nombre']}» no es un sí o un no: «{texto[:60]}».")
    return texto


def _poner_en(cuerpo: dict, llave: list[str], valor: Any) -> None:
    """Deja `valor` en su lugar dentro de un cuerpo JSON, creando los objetos del camino."""
    nodo = cuerpo
    for parte in llave[:-1]:
        if not isinstance(nodo.get(parte), dict):
            nodo[parte] = {}
        nodo = nodo[parte]
    nodo[llave[-1]] = valor


def _armar_cuerpo(operacion: dict, dados: list[tuple[dict, Any]], archivo_de: Callable[[Any], _Archivo] | None) -> dict:
    """Lo que `_pedir` necesita para mandar el cuerpo de una operación POST con los valores `dados` (`[(parámetro, valor)]`: solo los que traen valor, las
    listas ya partidas): `{contenido, tipo}`, `{formulario}` o `{partes}`; vacío si la operación no lleva cuerpo. Un archivo sale de `archivo_de`. Levanta
    `_NoSeArma` si un valor no es de su tipo o el archivo no se puede tomar."""
    forma = operacion.get("cuerpo")
    if forma not in FORMAS_DE_CUERPO:
        return {}

    def archivo(p: dict, valor: Any) -> _Archivo:
        if archivo_de is None:
            raise _NoSeArma(f"«{p['nombre']}» pide un archivo, y aquí no hay de dónde tomarlo.")
        return archivo_de(valor)

    def en_base64(p: dict, valor: Any) -> str:
        return base64.b64encode(archivo(p, valor).contenido).decode("ascii")

    def campo(p: dict) -> str:
        return p["llave"][0] if p.get("llave") else p["nombre"]

    if forma == "archivo":
        if not dados:
            return {"contenido": b"", "tipo": operacion.get("tipoDeCuerpo") or "application/octet-stream"}
        entero = archivo(*dados[0])
        declarado = operacion.get("tipoDeCuerpo") or "application/octet-stream"
        # Si la API pide «lo que sea» (octet-stream) se manda así; si pide un tipo en particular, el que de verdad tiene el archivo.
        return {"contenido": entero.contenido, "tipo": declarado if declarado == "application/octet-stream" else entero.tipo or declarado}
    if forma == "json":
        cuerpo: Any = {}
        for p, valor in dados:
            if p.get("archivo"):
                dato: Any = en_base64(p, valor)  # dentro de un JSON un archivo solo cabe como texto
            elif p.get("json"):
                try:
                    dato = json.loads(valor) if isinstance(valor, str) else valor
                except (ValueError, RecursionError) as exc:
                    raise _NoSeArma(f"El valor de «{p['nombre']}» no es JSON válido.") from exc
            elif p.get("lista"):
                dato = [_convertido(p, x) for x in valor]
            else:
                dato = _convertido(p, _texto(valor))
            if p.get("llave"):
                _poner_en(cuerpo, p["llave"], dato)
            else:
                cuerpo = dato  # el cuerpo entero es ese dato
        return {"contenido": json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"), "tipo": operacion.get("tipoDeCuerpo") or "application/json"}
    if forma == "formulario":
        return {"formulario": {
            campo(p): en_base64(p, valor) if p.get("archivo") else [str(x) for x in valor] if p.get("lista") else _texto(valor) for p, valor in dados
        }}
    partes: list[tuple[str, tuple]] = []
    for p, valor in dados:
        if p.get("archivo") == "binario":
            a = archivo(p, valor)
            partes.append((campo(p), (a.nombre, a.contenido, a.tipo or "application/octet-stream")))
        elif p.get("archivo"):
            partes.append((campo(p), (None, en_base64(p, valor).encode("ascii"))))
        elif p.get("lista"):
            partes += [(campo(p), (None, str(x).encode("utf-8"))) for x in valor]
        elif p.get("json"):
            partes.append((campo(p), (None, _texto(valor).encode("utf-8"), "application/json")))
        else:
            partes.append((campo(p), (None, _texto(valor).encode("utf-8"))))
    return {"partes": partes}


def _fecha(v: Any) -> date | None:
    """Una fecha de la base como `date`: según el controlador de ODBC, una columna `date` llega como `date` o como texto («2026-12-31»)."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str) and v.strip():
        try:
            return date.fromisoformat(v.strip()[:10])
        except ValueError:
            return None
    return None


def _hoy() -> date:
    """El día de hoy en México: con él se sabe si la credencial de un conector ya venció."""
    return datetime.now(_MEXICO).date()


_MESES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def _fecha_larga(d: date) -> str:
    """«20 de diciembre de 2026»."""
    return f"{d.day} de {_MESES[d.month - 1]} de {d.year}"


def _pide(tipo_auth: str, parametros: list[dict]) -> list[dict]:
    """Los parámetros que hay que darle a una operación. Si el conector se autentica con un token (Bearer u OAuth2), la cabecera Authorization la pone el
    servidor: aunque la especificación la declare como un parámetro más, y hasta obligatorio, no se le pide a nadie ni se manda lo que traiga."""
    if tipo_auth not in AUTH_CON_TOKEN:
        return parametros
    return [p for p in parametros if not (p.get("en") == "header" and str(p.get("nombre", "")).strip().lower() == "authorization")]


def ejecutar(fila: dict, operacion: dict, argumentos: dict, con_json: bool = False, archivo_de: Callable[[Any], _Archivo] | None = None) -> dict:
    """Llama a la operación con `argumentos` y la credencial del conector. `{ok, metodo, estatus, url, ms, tipoContenido, esJson, cuerpo, recortado,
    error}`; en `url` la credencial que viaja en la consulta va tapada, y en la respuesta también, si la API la repite. Con OAuth2 trae además
    `token` (`{estado, venceEn}`; ver `_token_oauth2`), con `estado` `fallo` si no se consiguió: entonces no se llamó a la API.

    Una operación POST (NEX-680) manda además su cuerpo, armado con los parámetros `en: "body"`; el archivo, si lo pide, sale de `archivo_de`.

    `credencialVencida` (NEX-679) viene en `True` cuando la llamada no se pudo hacer, o no sirvió, por la credencial: su fecha de vencimiento ya pasó
    (no se llama a la API), no se consiguió el token de OAuth2, o la API contestó 401 a un conector que sí lleva credencial."""
    ruta = operacion["ruta"]
    metodo = "POST" if operacion.get("metodo") == "POST" else "GET"
    tipo = fila.get("authType") or "none"
    params: list[tuple[str, str]] = []
    params_mostrados: list[tuple[str, str]] = []
    headers: dict[str, str] = {}
    del_cuerpo: list[tuple[dict, Any]] = []
    faltan = []
    for p in _pide(tipo, operacion.get("parametros", [])):
        valor = argumentos.get(p["nombre"]) if isinstance(argumentos, dict) else None
        if isinstance(valor, str):
            valor = valor.strip()
        if p.get("lista") and valor not in (None, ""):
            valor = _elementos(valor) or None
        if valor is None or valor == "" or valor == [] or valor == {}:
            if p.get("requerido"):
                faltan.append(p["nombre"])
            continue
        if p["en"] == "body":
            del_cuerpo.append((p, valor))
            continue
        if p.get("lista"):
            if p["en"] == "query" and p.get("separador") is None:
                for v in valor:
                    params.append((p["nombre"], v))
                    params_mostrados.append((p["nombre"], v))
                continue
            valor = (p.get("separador") or ",").join(valor)
        texto = _texto(valor)[:2000]
        if p["en"] == "path":
            ruta = ruta.replace("{" + p["nombre"] + "}", quote(texto, safe=""))
        elif p["en"] == "query":
            params.append((p["nombre"], texto))
            params_mostrados.append((p["nombre"], texto))
        elif p["en"] == "header" and p["nombre"].lower() not in _CABECERAS_RESERVADAS:
            headers[p["nombre"]] = texto.replace("\r", " ").replace("\n", " ")
    vacio = {"ok": False, "metodo": metodo, "estatus": None, "url": None, "ms": 0, "tipoContenido": None, "esJson": False, "cuerpo": None, "recortado": False}
    if faltan:
        return {**vacio, "error": f"Faltan parámetros obligatorios: {', '.join(faltan)}."}
    if "{" in ruta:
        return {**vacio, "error": f"La ruta {ruta} tiene parámetros sin valor."}
    envio: dict = {}
    if metodo == "POST":
        try:
            armado = _armar_cuerpo(operacion, del_cuerpo, archivo_de)
        except _NoSeArma as exc:
            return {**vacio, "error": str(exc)}
        envio = {"metodo": "POST", **{k: v for k, v in armado.items() if k in ("formulario", "partes", "contenido")}}
        if operacion.get("cuerpo") in FORMAS_DE_CUERPO:
            # El tipo del cuerpo lo pone quien lo arma: el que declare un parámetro de la especificación no cuenta (así lo manda OpenAPI).
            headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
        if "tipo" in armado:
            headers["Content-Type"] = armado["tipo"]

    auth = None
    secretos: tuple[str, ...] = ()
    url = fila["baseUrl"].rstrip("/") + "/" + ruta.lstrip("/")
    vence = _fecha(fila.get("authExpiresOn"))
    if tipo != "none" and vence is not None and vence < _hoy():
        # NEX-679: la credencial lleva fecha de vencimiento y ya pasó. No se llama a la API con una credencial que se sabe vencida.
        mostrada = url + ("?" + urlencode(params_mostrados) if params_mostrados else "")
        return {**vacio, "url": mostrada, "credencialVencida": True,
                "error": f"La credencial del conector venció el {_fecha_larga(vence)}. Actualízala en Configuración › Conectores."}
    if tipo == "bearer":
        token = _descifrar(fila["authSecretEncrypted"])
        headers["Authorization"], secretos = f"Bearer {token}", (token,)
    elif tipo in ("header", "query", "basic"):
        secreto = _descifrar(fila["authSecretEncrypted"]) if fila.get("authSecretEncrypted") else ""
        secretos = (secreto,)
        if tipo == "header" and secreto:
            headers[fila["authName"]] = secreto
            secretos = (secreto, secreto.split(None, 1)[-1])  # «Bearer abc»: lo que una API repite suele ser «abc»
        elif tipo == "query" and secreto:
            params.append((fila["authName"], secreto))
            params_mostrados.append((fila["authName"], "••••"))
        elif tipo == "basic" and secreto:
            auth = (fila["authName"], secreto)
            secretos = (secreto, base64.b64encode(f"{fila['authName']}:{secreto}".encode()).decode())

    mostrada = url + ("?" + urlencode(params_mostrados).replace(quote("••••"), "••••") if params_mostrados else "")  # que se lea «••••», no «%E2%80%A2…»
    del_token: dict = {}
    try:
        if tipo == "oauth2":
            token, del_token["token"] = _token_oauth2(fila)
            headers["Authorization"], secretos = f"Bearer {token}", (token,)
        r = _pedir(url, params=params, headers=headers, auth=auth, **envio)
        if tipo == "oauth2" and r["estatus"] == 401 and del_token["token"]["estado"] == "reutilizado":
            # Lo revocaron antes de vencer: se pide otro y se repite UNA vez. Un 401 con un token recién pedido sí es la respuesta de la API.
            token, del_token["token"] = _token_oauth2(fila, rechazado=token)
            headers["Authorization"], secretos = f"Bearer {token}", (*secretos, token)
            r = _pedir(url, params=params, headers=headers, auth=auth, **envio)
    except SinToken as exc:
        # NEX-679: el token venció (o nunca se tuvo) y no se pudo conseguir otro: para quien ejecuta un proceso, la credencial del conector no sirve.
        return {**vacio, "url": mostrada, "token": {"estado": "fallo", "venceEn": None}, "credencialVencida": True, "error": str(exc)}
    except Rechazo as exc:
        return {**vacio, "url": mostrada, **del_token, "error": str(exc)}
    texto = r["cuerpo"].decode("utf-8", errors="replace")
    es_json = False
    datos_json = None
    try:
        datos_json = _tapar_json(json.loads(texto), secretos)
        texto = json.dumps(datos_json, ensure_ascii=False, indent=2)
        es_json = True
    except (ValueError, RecursionError):
        texto = _tapar(texto, secretos)
    recortado = r["recortado"] or len(texto) > MAX_CARACTERES_RESPUESTA
    ok = 200 <= r["estatus"] < 300
    if ok:
        error = None
    elif 300 <= r["estatus"] < 400:
        a_donde = f" a {_tapar(r['ubicacion'], secretos)}" if r["ubicacion"] else ""
        error = f"La API respondió con una redirección ({r['estatus']}){a_donde}. Usa la dirección final como URL base."
    else:
        error = f"La API respondió {r['estatus']}."
        if tipo == "oauth2" and r["estatus"] in (401, 403):
            error += " El token se obtuvo, pero la API no lo aceptó: revisa los permisos que se piden."
    salida = {
        "ok": ok,
        "metodo": metodo,
        "estatus": r["estatus"],
        "url": mostrada,
        "ms": r["ms"],
        "tipoContenido": (r["tipo"] or "")[:120] or None,
        "esJson": es_json,
        "cuerpo": texto[:MAX_CARACTERES_RESPUESTA],
        "recortado": recortado,
        "error": error,
        **del_token,
    }
    if r["estatus"] == 401 and tipo != "none":
        salida["credencialVencida"] = True  # NEX-679: el conector lleva credencial y la API no la aceptó
    if con_json:
        # Para el motor de reglas: la respuesta ya interpretada (de ella se toma el dato que entrega el nodo), si era JSON y llegó completa.
        salida["json"] = datos_json if es_json and not r["recortado"] else None
    return salida


# ── El registro (SQL) ───────────────────────────────────────────────────────

_COLUMNAS = (
    "publicId, tenant, name, description, baseUrl, specTitle, operationsJson, searchOperationsJson, authType, authName, authTokenUrl, authScopes, "
    "authExpiresOn, CASE WHEN authSecretEncrypted IS NULL THEN 0 ELSE 1 END AS conSecreto, createdAt, updatedAt, lastTestAt, lastTestOk, lastTestStatus"
)


def _momento(v: Any) -> str | None:
    return v.isoformat(timespec="seconds") + "Z" if v is not None else None


def _vencimiento(vence: date | None) -> dict | None:
    """Cómo va la fecha de vencimiento de una credencial (NEX-679): `{fecha, dias, estado}`. La credencial sirve hasta ese día, incluido: `dias` son los
    que faltan (0: hoy es el último; negativo: los que lleva vencida) y `estado`, `vigente`, `por_vencer` (faltan `DIAS_DE_AVISO` o menos) o `vencida`.
    `None` si la credencial no tiene fecha."""
    if vence is None:
        return None
    dias = (vence - _hoy()).days
    return {"fecha": vence.isoformat(), "dias": dias, "estado": "vencida" if dias < 0 else "por_vencer" if dias <= DIAS_DE_AVISO else "vigente"}


def por_vencer(tenant: str) -> list[dict]:
    """Los conectores de la organización cuya credencial vence en `DIAS_DE_AVISO` días o menos, o ya venció (NEX-679): `[{id, nombre, fecha, dias,
    estado}]`, primero la que vence antes. Es el aviso que ve quien administra."""
    with tablas.lectura() as cur:
        cur.execute(
            "SELECT publicId, name, authExpiresOn FROM nexus.connectors WHERE tenant = ? AND authType <> 'none' AND authExpiresOn IS NOT NULL "
            "AND authExpiresOn <= ? ORDER BY authExpiresOn, name", tenant, _hoy() + timedelta(days=DIAS_DE_AVISO),
        )
        return [{"id": f["publicId"], "nombre": f["name"], **(_vencimiento(_fecha(f["authExpiresOn"])) or {})} for f in tablas.filas(cur)]


def _operaciones_limpias(ops: list[dict]) -> list[dict]:
    """Las operaciones guardadas ANTES del 2026-12-22 pueden traer HTML en sus textos: se limpia al enseñarlas (las nuevas ya se guardan limpias)."""
    for o in ops:
        for llave in ("resumen", "descripcion"):
            if isinstance(o.get(llave), str) and "<" in o[llave]:
                o[llave] = _sin_html(o[llave], 2000)
        for p in o.get("parametros") or []:
            if isinstance(p, dict) and isinstance(p.get("descripcion"), str) and "<" in p["descripcion"]:
                p["descripcion"] = _sin_html(p["descripcion"], 1000)
    return ops


def _publica(f: dict, spec: str | None = None) -> dict:
    operaciones = _operaciones_limpias(json.loads(f["operationsJson"] or "[]"))
    d = {
        "id": f["publicId"],
        "nombre": f["name"],
        "descripcion": f["description"] or "",
        "urlBase": f["baseUrl"],
        "titulo": f["specTitle"] or "",
        "operaciones": [{**o, "parametros": _pide(f["authType"], o.get("parametros") or [])} for o in operaciones],
        "busqueda": [o["id"] for o in json.loads(f["searchOperationsJson"] or "[]")],  # las que puede usar la Búsqueda (NEX-659)
        "auth": {
            "tipo": f["authType"],
            "nombre": f["authName"] or "",  # vacío en Bearer (no hay nada que nombrar) y en OAuth2 (el client id va cifrado con el secret)
            "configurada": bool(f["conSecreto"]),
            **({"urlToken": f["authTokenUrl"], "permisos": f["authScopes"] or ""} if f["authType"] == "oauth2" else {}),
            # NEX-679: hasta cuándo sirve la credencial, si quien administra lo anotó, y cómo va (`vigente`, `por_vencer` o `vencida`).
            "vencimiento": _vencimiento(_fecha(f.get("authExpiresOn"))) if f["authType"] != "none" else None,
        },
        "creadoEn": _momento(f["createdAt"]),
        "actualizadoEn": _momento(f["updatedAt"]),
        "ultimaPrueba": (
            {"en": _momento(f["lastTestAt"]), "ok": bool(f["lastTestOk"]), "estatus": f["lastTestStatus"]} if f["lastTestAt"] is not None else None
        ),
    }
    if spec is not None:
        d["spec"] = spec
    return d


def _fila(cur: pyodbc.Cursor, tenant: str, identificador: str, completa: bool = False) -> dict | None:
    if not _RE_ID.match(identificador or ""):
        return None
    extra = ", specText, authSecretEncrypted, learnedFieldsJson" if completa else ""
    cur.execute(f"SELECT connectorId, {_COLUMNAS}{extra} FROM nexus.connectors WHERE tenant = ? AND publicId = ?", tenant, identificador)
    return tablas.una(cur)


def listar(tenant: str) -> list[dict]:
    with tablas.lectura() as cur:
        cur.execute(f"SELECT {_COLUMNAS} FROM nexus.connectors WHERE tenant = ? ORDER BY name", tenant)
        return [_publica(f) for f in tablas.filas(cur)]


def obtener(tenant: str, identificador: str) -> dict:
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f:
        raise NoEncontrado("Ese conector no existe.")
    return _publica(f, spec=f["specText"])


def existe_en_otro_tenant(tenant: str, identificador: str) -> bool:
    if not _RE_ID.match(identificador or ""):
        return False
    with tablas.lectura() as cur:
        cur.execute("SELECT 1 FROM nexus.connectors WHERE publicId = ? AND tenant <> ?", identificador, tenant)
        return cur.fetchone() is not None


def _nombre(texto: Any) -> str:
    nombre = re.sub(r"\s+", " ", texto if isinstance(texto, str) else "").strip()
    if not nombre:
        raise Invalido("Escribe el nombre del conector.")
    if len(nombre) > MAX_NOMBRE:
        raise Invalido(f"El nombre no puede pasar de {MAX_NOMBRE} caracteres.")
    return nombre


def _descripcion(texto: Any) -> str | None:
    d = (texto if isinstance(texto, str) else "").strip()
    if len(d) > MAX_DESCRIPCION:
        raise Invalido(f"La descripción no puede pasar de {MAX_DESCRIPCION} caracteres.")
    return d or None


def _url_base(texto: Any, sugerida: str) -> str:
    url = (texto if isinstance(texto, str) and texto.strip() else sugerida or "").strip().rstrip("/")
    if not url:
        raise Invalido("Escribe la URL base de la API: la especificación no la trae completa.")
    if len(url) > MAX_URL:
        raise Invalido(f"La URL base no puede pasar de {MAX_URL} caracteres.")
    if "?" in url or "#" in url:
        raise Invalido("La URL base no lleva consulta (?…) ni ancla (#…).")
    try:
        _url_permitida(url)
    except Invalido as exc:
        raise Invalido(f"URL base: {exc}") from exc
    return url


def _operaciones(spec: str, elegidas: Any) -> tuple[list[dict], dict, Callable[[str], list[dict]]]:
    """Las operaciones elegidas, el análisis de la especificación y una función que dice qué datos declara cada una."""
    doc = _cargar_spec(spec)
    analisis, crudas = _analizar(doc)
    por_id = {o["id"]: o for o in analisis["operaciones"]}
    ids = list(dict.fromkeys(str(x).strip() for x in (elegidas if isinstance(elegidas, list) else []) if str(x).strip()))
    if not ids:
        raise Invalido("Elige al menos una operación de la especificación.")
    desconocidas = [i for i in ids if i not in por_id]
    if desconocidas:
        raise Invalido(f"Estas operaciones no están en la especificación: {', '.join(desconocidas[:5])}.")
    return [por_id[i] for i in ids], analisis, lambda i: _datos_declarados(doc, crudas[i])


def _es_post(operacion: dict) -> bool:
    return operacion.get("metodo") == "POST"


def _post_autorizadas(ops: list[dict], autorizadas: Any, ya: dict[str, str]) -> list[str]:
    """NEX-680: una operación POST solo se expone si quien administra la AUTORIZA como operación de consulta (`autorizadas`, sus ids). `ya` son las que el
    conector ya exponía (`{id: ruta}`): esas no se vuelven a pedir mientras sigan siendo la misma. Devuelve las que se autorizan ahora, para la bitácora;
    levanta `Invalido` si alguna nueva no viene autorizada."""
    dichas = {str(x).strip() for x in autorizadas} if isinstance(autorizadas, list) else set()
    nuevas = [o for o in ops if _es_post(o) and ya.get(o["id"]) != o["ruta"]]
    sin_permiso = [o for o in nuevas if o["id"] not in dichas]
    if sin_permiso:
        nombres = ", ".join(f"«{o['resumen'] or o['id']}»" for o in sin_permiso[:3]) + ("…" if len(sin_permiso) > 3 else "")
        una = len(sin_permiso) == 1
        raise Invalido(
            f"{nombres} {'es una operación' if una else 'son operaciones'} POST: {'envía' if una else 'envían'} información a la API. Para "
            f"{'exponerla' if una else 'exponerlas'}, quien administra tiene que {'autorizarla' if una else 'autorizarlas'} como "
            f"{'operación' if una else 'operaciones'} de consulta."
        )
    return [o["id"] for o in nuevas]


class _Auth(NamedTuple):
    """Cómo se autentica un conector, como se guarda: `authType, authName, authSecretEncrypted, authTokenUrl, authScopes, authExpiresOn`."""

    tipo: str
    nombre: str | None = None
    cifrado: str | None = None
    url_token: str | None = None
    permisos: str | None = None
    vence: date | None = None


def _auth_guardada(fila: dict) -> _Auth:
    return _Auth(fila["authType"], fila["authName"], fila["authSecretEncrypted"], fila["authTokenUrl"], fila["authScopes"], _fecha(fila.get("authExpiresOn")))


def _vence(datos: dict, previa: _Auth | None) -> date | None:
    """Hasta qué día sirve la credencial (`vence`, AAAA-MM-DD; NEX-679). Si no se manda se conserva la guardada; vacía o nula, se quita. Se acepta una
    fecha que ya pasó: el conector queda con la credencial vencida, que es justo lo que se quiere anotar cuando ya venció."""
    if "vence" not in datos:
        return previa.vence if previa is not None else None
    texto = datos["vence"]
    if texto is None or (isinstance(texto, str) and not texto.strip()):
        return None
    try:
        fecha = date.fromisoformat(texto.strip()) if isinstance(texto, str) else None
    except ValueError:
        fecha = None
    if fecha is None or not 2000 <= fecha.year <= 2200:
        raise Invalido("La fecha de vencimiento de la credencial no es válida: se escribe como AAAA-MM-DD.")
    return fecha


def _auth(datos: dict, previa: _Auth | None) -> _Auth:
    """Lo que mandó quien administra, revisado y cifrado, con su fecha de vencimiento. `previa` es la guardada: con el mismo tipo, una credencial vacía
    o ausente la conserva."""
    auth = _credencial(datos, previa)
    if auth.tipo == "none":
        return auth
    return auth._replace(vence=_vence(datos, previa if previa is not None and previa.tipo == auth.tipo else None))


def _credencial(datos: dict, previa: _Auth | None) -> _Auth:
    """La credencial de `_auth`, sin su fecha de vencimiento."""
    tipo = datos.get("tipo")
    tipo = (tipo if isinstance(tipo, str) else "none").strip().lower() or "none"
    if tipo not in AUTH_TIPOS:
        raise Invalido("El tipo de autenticación no es válido.")
    if tipo == "none":
        return _Auth("none")
    if previa is not None and previa.tipo != tipo:
        previa = None
    if tipo == "oauth2":
        return _auth_oauth2(datos, previa)
    if tipo == "bearer":
        return _auth_bearer(datos, previa)
    nombre = datos.get("nombre")
    nombre = (nombre if isinstance(nombre, str) else "").strip()
    if not nombre:
        raise Invalido({"header": "Escribe el nombre de la cabecera (por ejemplo, X-API-Key o Authorization).",
                        "query": "Escribe el nombre del parámetro (por ejemplo, api_key).",
                        "basic": "Escribe el usuario."}[tipo])
    if len(nombre) > MAX_AUTH_NOMBRE:
        raise Invalido(f"El nombre de la credencial no puede pasar de {MAX_AUTH_NOMBRE} caracteres.")
    if tipo == "header" and (nombre.lower() in _CABECERAS_RESERVADAS or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", nombre)):
        raise Invalido("Ese nombre de cabecera no es válido.")
    secreto = datos.get("secreto")
    secreto = secreto.strip() if isinstance(secreto, str) else ""
    if secreto:
        if len(secreto) > MAX_SECRETO:
            raise Invalido(f"La credencial no puede pasar de {MAX_SECRETO} caracteres.")
        if tipo == "header" and re.search(r"[\r\n]", secreto):
            raise Invalido("La credencial no puede llevar saltos de línea.")
        return _Auth(tipo, nombre, _cifrar(secreto))
    if previa is not None and previa.cifrado:
        return _Auth(tipo, nombre, previa.cifrado)
    raise Invalido("Escribe la credencial de la API.")


def _permisos(texto: Any) -> str | None:
    """Los permisos (scopes) como viajan: separados por UN espacio, sin repetir. Se aceptan también escritos con comas y espacios («leer, escribir»)."""
    partes = list(dict.fromkeys(p for p in re.split(r",?\s+", (texto if isinstance(texto, str) else "").strip()) if p))
    malo = next((p for p in partes if not re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", p)), None)
    if malo is not None:
        raise Invalido(f"«{malo[:60]}» no es un permiso válido: se escriben sin acentos ni comillas, separados por espacios.")
    junto = " ".join(partes)
    if len(junto) > MAX_PERMISOS:
        raise Invalido(f"Los permisos no pueden pasar de {MAX_PERMISOS} caracteres.")
    return junto or None


def _de_credencial(texto: Any, tope: int, que: str) -> str:
    """El client id o el secret como se escribió. El estándar solo admite caracteres visibles: así se nota uno invisible que vino al copiar y pegar."""
    texto = (texto if isinstance(texto, str) else "").strip()
    if len(texto) > tope:
        raise Invalido(f"{que} no puede pasar de {tope} caracteres.")
    if texto and not re.fullmatch(r"[\x20-\x7e]+", texto):
        raise Invalido(f"{que} trae un carácter que no se acepta (un acento, un salto de línea o uno invisible). Vuelve a copiarlo.")
    return texto


#: Lo que viene pegado con el token cuando se copia de un ejemplo: el nombre de la cabecera y la palabra «Bearer», a veces dos veces. Un token que solo
#: EMPIEZA con esas letras, sin un espacio después, no se toca.
_RE_ANTES_DEL_TOKEN = re.compile(r"(?:authorization\s*:\s*)?(?:bearer(?:\s+|$))*", re.IGNORECASE)
#: Los espacios de cualquier tipo y los caracteres invisibles que se cuelan al copiar de un correo o de un PDF.
_ORILLAS = "".join(c for c in map(chr, range(0x3001)) if c.isspace()) + "\u200b\u200c\u200d\u2060\ufeff"


def _auth_bearer(datos: dict, previa: _Auth | None) -> _Auth:
    """El token que se pegó, sin sus orillas ni la palabra «Bearer» (NEX-686): el prefijo lo pone el servidor al llamar, una sola vez."""
    escrito = (datos["secreto"] if isinstance(datos.get("secreto"), str) else "").strip(_ORILLAS)
    token = escrito[_RE_ANTES_DEL_TOKEN.match(escrito).end():]
    if not token:
        guardado = previa.cifrado if previa is not None else None
        if not escrito and guardado:
            return _Auth("bearer", None, guardado)  # el campo vacío conserva el que hay
        if not escrito:
            raise Invalido("Falta el token: pega el que te dio la API.")
        # Escribir solo «Bearer» no conserva el guardado: quien lo hizo quería cambiar el token, y creería que lo cambió.
        raise Invalido("Falta el token: solo está la palabra «Bearer», que Biblioratum ya agrega. "
                       + ("Pega el token nuevo, o deja el campo vacío para conservar el guardado." if guardado else "Pega el que te dio la API."))
    if len(token) > MAX_TOKEN:
        raise Invalido(f"El token no puede pasar de {MAX_TOKEN} caracteres.")
    if not re.fullmatch(r"[\x21\x23-\x26\x28-\x7e]+", token):  # lo visible del ASCII, sin las comillas
        raise Invalido("El token trae un espacio, un salto de línea, unas comillas u otro carácter que un token no lleva. Vuelve a copiarlo.")
    return _Auth("bearer", None, _cifrar(token))


def _auth_oauth2(datos: dict, previa: _Auth | None) -> _Auth:
    url = datos.get("urlToken")
    url = (url if isinstance(url, str) else "").strip()
    if not url:
        raise Invalido("Escribe la dirección del token (por ejemplo, https://auth.ejemplo.com/oauth/token).")
    if len(url) > MAX_URL:
        raise Invalido(f"La dirección del token no puede pasar de {MAX_URL} caracteres.")
    if "#" in url:
        raise Invalido("La dirección del token no lleva ancla (#…).")
    try:
        servidor = _url_permitida(url)
    except Invalido as exc:
        raise Invalido(f"Dirección del token: {exc}") from exc
    permisos = _permisos(datos.get("permisos"))
    cliente = _de_credencial(datos.get("nombre"), MAX_CLIENT_ID, "El client id")
    secreto = _de_credencial(datos.get("secreto"), MAX_SECRETO, "El secret")
    # Lo guardado solo se conserva para el MISMO servidor de autorización: si no, bastaría con cambiar la dirección para que Biblioratum le entregara el
    # secret a quien fuera.
    conservar = previa is not None and previa.cifrado is not None and previa.url_token is not None and _mismo_servidor(previa.url_token, servidor)
    if not cliente and not secreto:
        if conservar:
            return _Auth("oauth2", None, previa.cifrado, url, permisos)
        if previa is not None:
            raise Invalido("La dirección del token cambió a otro servidor: escribe otra vez el client id y el secret.")
        raise Invalido("Escribe el client id y el secret.")
    if not secreto:
        raise Invalido("Escribe también el secret: se guarda junto con el client id.")
    if not cliente:
        if not conservar:
            raise Invalido("Escribe también el client id.")
        cliente = _credencial_oauth2(previa.cifrado)[0]  # cambió solo el secret (lo rotaron): el client id es el de antes
    return _Auth("oauth2", None, _cifrar(json.dumps({"id": cliente, "secreto": secreto}, ensure_ascii=False)), url, permisos)


def _mismo_servidor(url: str, servidor: tuple[str, str, int]) -> bool:
    try:
        return _url_permitida(url) == servidor
    except Invalido:
        return False


def _nuevo_id() -> str:
    return PREFIJO_ID + secrets.token_hex(16)


def _es_nombre_repetido(exc: pyodbc.IntegrityError) -> bool:
    return "UQ_connectors_name" in str(exc)


def crear(tenant: str, actor: str, datos: dict) -> dict:
    """Da de alta un conector. Las operaciones POST que exponga tienen que venir en `postAutorizadas` (NEX-680; ver `_post_autorizadas`)."""
    nombre = _nombre(datos.get("nombre"))
    descripcion = _descripcion(datos.get("descripcion"))
    spec = datos.get("spec") if isinstance(datos.get("spec"), str) else ""
    ops, analisis, _ = _operaciones(spec, datos.get("operaciones"))
    _post_autorizadas(ops, datos.get("postAutorizadas"), {})
    url = _url_base(datos.get("urlBase"), analisis["urlBaseSugerida"])
    auth = _auth(datos["auth"] if isinstance(datos.get("auth"), dict) else {}, None)
    identificador = _nuevo_id()
    try:
        with tablas.transaccion() as cur:
            cur.execute(
                "INSERT INTO nexus.connectors (publicId, tenant, name, description, baseUrl, specText, specTitle, operationsJson, authType, authName, "
                "authSecretEncrypted, authTokenUrl, authScopes, authExpiresOn, createdBy, updatedBy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                identificador, tenant, nombre, descripcion, url, spec.strip(), analisis["titulo"] or None, json.dumps(ops, ensure_ascii=False),
                *auth, actor, actor,
            )
    except pyodbc.IntegrityError as exc:
        if _es_nombre_repetido(exc):
            raise Duplicado("Ya hay un conector con ese nombre.") from exc
        raise
    return obtener(tenant, identificador)


def actualizar(tenant: str, actor: str, identificador: str, cambios: dict) -> tuple[dict, list[str], list[str]]:
    """Cambia lo que venga en `cambios` (lo que no viene se conserva; sin `auth.secreto`, la credencial también). Devuelve el conector, qué campos
    cambiaron y qué operaciones POST se autorizaron en este cambio (las dos últimas, para la bitácora). Una operación POST que el conector no exponía
    tiene que venir en `cambios["postAutorizadas"]` (NEX-680)."""
    autorizadas: list[str] = []
    try:
        with tablas.transaccion() as cur:
            actual = _fila(cur, tenant, identificador, completa=True)
            if not actual:
                raise NoEncontrado("Ese conector no existe.")
            nombre = _nombre(cambios["nombre"]) if "nombre" in cambios else actual["name"]
            descripcion = _descripcion(cambios["descripcion"]) if "descripcion" in cambios else actual["description"]
            spec = cambios["spec"] if isinstance(cambios.get("spec"), str) and cambios["spec"].strip() else actual["specText"]
            elegidas = cambios["operaciones"] if "operaciones" in cambios else [o["id"] for o in json.loads(actual["operationsJson"])]
            ops, analisis, datos_de = _operaciones(spec, elegidas)
            expuestas = json.loads(actual["operationsJson"] or "[]")
            autorizadas = _post_autorizadas(ops, cambios.get("postAutorizadas"), {o["id"]: o.get("ruta") for o in expuestas if _es_post(o)})
            url = _url_base(cambios["urlBase"], analisis["urlBaseSugerida"]) if "urlBase" in cambios else actual["baseUrl"]
            previa = _auth_guardada(actual)
            auth = _auth(cambios["auth"], previa) if isinstance(cambios.get("auth"), dict) else previa
            # La credencial es del servidor para el que se escribió: si la URL base apunta a otro, conservarla sería entregársela a quien sea.
            if auth.cifrado is not None and auth.cifrado == previa.cifrado and not _mismo_servidor(actual["baseUrl"], _url_permitida(url)):
                que = {"oauth2": "el client id y el secret", "bearer": "el token"}.get(auth.tipo, "la credencial de la API")
                raise Invalido(f"La URL base cambió a otro servidor: escribe otra vez {que}.")
            # Lo que ya no se expone tampoco lo usa la Búsqueda, y qué trae cada operación se vuelve a leer de la especificación (NEX-659).
            en_busqueda = [o["id"] for o in json.loads(actual["searchOperationsJson"] or "[]")]
            siguen = [o["id"] for o in ops if o["id"] in en_busqueda and not _es_post(o)]  # la Búsqueda no usa operaciones POST
            aprendidos = {k: v for k, v in json.loads(actual["learnedFieldsJson"] or "{}").items() if k in {o["id"] for o in ops}}
            campos = [c for c, antes, despues in (
                ("nombre", actual["name"], nombre), ("descripcion", actual["description"], descripcion), ("urlBase", actual["baseUrl"], url),
                ("spec", actual["specText"], spec.strip()), ("operaciones", expuestas, ops),
                ("busqueda", set(en_busqueda), set(siguen)),
                ("auth", previa._replace(cifrado=None), auth._replace(cifrado=None)),
                ("credencial", previa.cifrado, auth.cifrado or previa.cifrado),  # cifrar dos veces lo mismo da distinto: cambió si se escribió
            ) if antes != despues]
            cur.execute(
                "UPDATE nexus.connectors SET name = ?, description = ?, baseUrl = ?, specText = ?, specTitle = ?, operationsJson = ?, authType = ?, "
                "authName = ?, authSecretEncrypted = ?, authTokenUrl = ?, authScopes = ?, authExpiresOn = ?, searchOperationsJson = ?, learnedFieldsJson = ?, "
                "updatedBy = ?, updatedAt = sysutcdatetime() WHERE connectorId = ?",
                nombre, descripcion, url, spec.strip(), analisis["titulo"] or None, json.dumps(ops, ensure_ascii=False), *auth,
                _en_busqueda([{"id": i, "datos": datos_de(i)} for i in siguen]), json.dumps(aprendidos, ensure_ascii=False) if aprendidos else None, actor, actual["connectorId"],
            )
    except pyodbc.IntegrityError as exc:
        if _es_nombre_repetido(exc):
            raise Duplicado("Ya hay un conector con ese nombre.") from exc
        raise
    if "auth" in campos or "credencial" in campos:
        _tokens.olvidar(identificador)
    return obtener(tenant, identificador), list(dict.fromkeys(campos)), autorizadas


def borrar(tenant: str, identificador: str) -> dict:
    with tablas.transaccion() as cur:
        f = _fila(cur, tenant, identificador)
        if not f:
            raise NoEncontrado("Ese conector no existe.")
        cur.execute("DELETE FROM nexus.connectors WHERE connectorId = ?", f["connectorId"])
    _tokens.olvidar(identificador)
    return {"id": identificador, "nombre": f["name"]}


def _llamar(fila: dict, operacion: dict, argumentos: Any, origen: str, con_json: bool = False, archivo_de: Callable[[Any], _Archivo] | None = None) -> dict:
    """`ejecutar`, y su renglón en la bitácora de uso. Si faltaba un parámetro no se llamó a nadie (`url` viene vacía) y no hay nada que anotar."""
    try:
        resultado = ejecutar(fila, operacion, argumentos if isinstance(argumentos, dict) else {}, con_json, archivo_de)
    except SinCifrado:
        conectores_uso.anotar(fila, operacion["id"], origen, None)
        raise
    if resultado["url"] is not None:
        conectores_uso.anotar(fila, operacion["id"], origen, resultado)
    return resultado


def probar(tenant: str, identificador: str, operacion_id: Any, argumentos: Any) -> tuple[dict, dict]:
    """Llama a una operación expuesta del conector y anota cómo salió. Devuelve `(resultado, conector)` (el conector, para la bitácora)."""
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f:
        raise NoEncontrado("Ese conector no existe.")
    operacion = next((o for o in json.loads(f["operationsJson"] or "[]") if o.get("id") == operacion_id), None)
    if not operacion:
        raise Invalido("Esa operación no está expuesta en este conector.")
    limite.tomar(tenant)
    resultado = _llamar(f, operacion, argumentos, "prueba", con_json=True, archivo_de=_archivo_de_prueba)
    datos = _datos_aprendidos(resultado.pop("json", None)) if resultado["ok"] else []
    if resultado["url"] is not None:
        with tablas.transaccion() as cur:
            cur.execute(
                "UPDATE nexus.connectors SET lastTestAt = sysutcdatetime(), lastTestOk = ?, lastTestStatus = ? WHERE connectorId = ?",
                bool(resultado["ok"]), resultado["estatus"], f["connectorId"],
            )
            if datos:  # así la Búsqueda sabe qué trae aunque la especificación no lo declare
                cur.execute("SELECT learnedFieldsJson FROM nexus.connectors WITH (UPDLOCK) WHERE connectorId = ?", f["connectorId"])
                previos = cur.fetchone()
                if previos:
                    aprendidos = {**json.loads(previos[0] or "{}"), operacion["id"]: datos}
                    cur.execute("UPDATE nexus.connectors SET learnedFieldsJson = ? WHERE connectorId = ?", json.dumps(aprendidos, ensure_ascii=False), f["connectorId"])
    return resultado, {"id": identificador, "nombre": f["name"], "operacion": operacion["id"]}


def consultar(tenant: str, identificador: str, operacion_id: Any, argumentos: Any) -> dict:
    """Lo que usa el motor de reglas («Consultar API», 2026-12-04): llama a una operación expuesta del conector como `probar`, pero devuelve además la
    respuesta interpretada (`json`) y NO toca la última prueba del conector. La credencial no sale de aquí. Trae también la `ruta` de la operación, para
    que el detalle de una ejecución diga qué se consultó (NEX-678). En una operación POST que pide un archivo, el valor de ese parámetro es el id de un
    documento de la organización, y el servidor manda sus bytes (NEX-680)."""
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f:
        raise NoEncontrado("Ese conector no existe.")
    operacion = next((o for o in json.loads(f["operationsJson"] or "[]") if o.get("id") == operacion_id), None)
    if not operacion:
        raise Invalido(f"La operación ya no está expuesta en el conector «{f['name']}».")
    limite_consultas.tomar(tenant)
    resultado = _llamar(f, operacion, argumentos, "proceso", con_json=True, archivo_de=_archivo_de_documento(tenant))
    if resultado.get("json") is not None:
        resultado.pop("cuerpo", None)  # ya va interpretada: no se manda dos veces
    return {**resultado, "conector": f["name"], "ruta": operacion.get("ruta")}


# ── Lo que puede usar la Búsqueda (NEX-659) ─────────────────────────────────

#: Cuántas operaciones puede usar la Búsqueda en una organización: todas se le cuentan al modelo en cada pregunta.
MAX_EN_BUSQUEDA = 20


def _en_busqueda(operaciones: list[dict]) -> str | None:
    """`searchOperationsJson`: de cada una, su id y los datos que se sabe que trae (sin lo que viene vacío: pueden ser cientos)."""
    if not operaciones:
        return None
    return json.dumps([{"id": o["id"], "datos": [{k: v for k, v in d.items() if v} for d in o["datos"]]} for o in operaciones], ensure_ascii=False)


def _conocidos(declarados: list[dict], aprendidos: list[dict]) -> list[dict]:
    """Los datos de una operación: los que declara la especificación y, de los que trajo una prueba, los que no declara."""
    ya = {d["campo"] for d in declarados}
    return [*declarados, *(d for d in aprendidos if d["campo"] not in ya)][:MAX_DECLARADOS]


def _panel(f: dict) -> dict:
    """Las operaciones del conector, si la Búsqueda las puede usar y qué datos se sabe que trae cada una. Solo las de lectura (GET): una operación POST
    (NEX-680) la autoriza quien administra para los procesos, y a la Búsqueda, que la llamaría un modelo, no se le ofrece."""
    ops = [o for o in json.loads(f["operationsJson"]) if not _es_post(o)]
    if not ops:
        return {"operaciones": [], "topes": {"porPregunta": config.BUSQUEDA_CONECTOR_POR_PREGUNTA, "porMinuto": config.BUSQUEDA_CONECTOR_POR_MINUTO}}
    datos_de = _operaciones(f["specText"], [o["id"] for o in ops])[2]
    permitidas = {o["id"] for o in json.loads(f["searchOperationsJson"] or "[]")}
    aprendidos = json.loads(f["learnedFieldsJson"] or "{}")
    return {
        "operaciones": [
            {"id": o["id"], "resumen": o["resumen"], "ruta": o["ruta"], "permitida": o["id"] in permitidas,
             "datos": _conocidos(datos_de(o["id"]), aprendidos.get(o["id"], []))}
            for o in ops
        ],
        "topes": {"porPregunta": config.BUSQUEDA_CONECTOR_POR_PREGUNTA, "porMinuto": config.BUSQUEDA_CONECTOR_POR_MINUTO},
    }


def _completo(tenant: str, identificador: str) -> dict:
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f:
        raise NoEncontrado("Ese conector no existe.")
    return f


def panel_de_busqueda(tenant: str, identificador: str) -> dict:
    """Para elegir qué operaciones del conector puede usar la Búsqueda: `{operaciones: [{id, resumen, ruta, permitida, datos}], topes}`. Una sin `datos`
    todavía no se puede elegir: ni la especificación los declara ni se ha probado."""
    return _panel(_completo(tenant, identificador))


def permitir_en_busqueda(tenant: str, actor: str, identificador: str, elegidas: list[str]) -> tuple[dict, dict]:
    """Deja que la Búsqueda use esas operaciones del conector, y solo esas. Devuelve `(panel, {nombre, cambio})`."""
    f = _completo(tenant, identificador)
    panel = _panel(f)
    de_envio = [o for o in json.loads(f["operationsJson"]) if _es_post(o) and o["id"] in elegidas]
    if de_envio:
        raise Invalido(f"La Búsqueda solo usa operaciones de lectura (GET): «{de_envio[0]['resumen'] or de_envio[0]['id']}» es POST.")
    desconocidas = [i for i in elegidas if i not in {o["id"] for o in panel["operaciones"]}]
    if desconocidas:
        raise Invalido(f"Esta operación no está expuesta en el conector: {', '.join(desconocidas[:5])}.")
    for o in panel["operaciones"]:
        o["permitida"] = o["id"] in elegidas
        if o["permitida"] and not o["datos"]:
            raise Invalido(f"Todavía no se sabe qué datos trae «{o['resumen'] or o['id']}»: la especificación no lo dice. Pruébala una vez y vuelve a intentarlo.")
    permitidas = [o for o in panel["operaciones"] if o["permitida"]]
    with tablas.transaccion() as cur:
        # Con candado en los de toda la organización: el tope es entre todos.
        cur.execute("SELECT publicId, searchOperationsJson FROM nexus.connectors WITH (UPDLOCK, HOLDLOCK) WHERE tenant = ?", tenant)
        en_otros = sum(len(json.loads(x["searchOperationsJson"] or "[]")) for x in tablas.filas(cur) if x["publicId"] != identificador)
        if len(permitidas) + en_otros > MAX_EN_BUSQUEDA:
            raise Invalido(f"La Búsqueda puede usar hasta {MAX_EN_BUSQUEDA} operaciones entre todos los conectores de la organización.")
        cur.execute(
            "UPDATE nexus.connectors SET searchOperationsJson = ?, updatedBy = ?, updatedAt = sysutcdatetime() WHERE connectorId = ?",
            _en_busqueda(permitidas), actor, f["connectorId"],
        )
    return panel, {"nombre": f["name"], "cambio": {o["id"] for o in permitidas} != {o["id"] for o in json.loads(f["searchOperationsJson"] or "[]")}}


def operaciones_en_busqueda(tenant: str) -> list[dict]:
    """Lo que la Búsqueda de la organización puede consultar: `[{conectorId, conector, id, titulo, descripcion, parametros, datos}]`."""
    with tablas.lectura() as cur:
        cur.execute(
            "SELECT publicId, name, authType, operationsJson, searchOperationsJson, learnedFieldsJson FROM nexus.connectors "
            "WHERE tenant = ? AND searchOperationsJson IS NOT NULL ORDER BY connectorId", tenant,
        )
        conectores = tablas.filas(cur)
    salida = []
    for f in conectores:
        expuestas = {o["id"]: o for o in json.loads(f["operationsJson"])}
        aprendidos = json.loads(f["learnedFieldsJson"] or "{}")
        salida += [
            {"conectorId": f["publicId"], "conector": f["name"], "id": o["id"], "titulo": o["resumen"] or o["id"], "descripcion": o["descripcion"],
             "parametros": _pide(f["authType"], o["parametros"]), "datos": _conocidos(permitida["datos"], aprendidos.get(o["id"], []))}
            for permitida in json.loads(f["searchOperationsJson"]) if (o := expuestas.get(permitida["id"])) and not _es_post(o)
        ]
    return salida


def para_la_busqueda(tenant: str, identificador: str, operacion_id: str) -> Callable[[dict], dict]:
    """La operación, lista para que la Búsqueda la llame varias veces (y desde varios hilos): recibe los parámetros y devuelve lo de `ejecutar`, con
    `json`. Cada llamada queda en la bitácora de uso; el tope por minuto (`limite_busqueda`) lo toma quien llama."""
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f or operacion_id not in {o["id"] for o in json.loads(f["searchOperationsJson"] or "[]")}:
        raise NoEncontrado("La Búsqueda ya no puede usar esa operación.")
    operacion = next(o for o in json.loads(f["operationsJson"]) if o["id"] == operacion_id)
    if _es_post(operacion):
        raise NoEncontrado("La Búsqueda solo usa operaciones de lectura.")
    return lambda argumentos: _llamar(f, operacion, argumentos, "busqueda", con_json=True)

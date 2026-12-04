"""Los conectores: APIs de terceros que una organización da de alta con su especificación OpenAPI (migración `0023`, `nexus.connectors`).

Moibe, 2026-12-04: «trabajaremos la sección llamada Conectores. Quiero ahí poder recibir especificaciones openapi para recibir la info de apis de
3eros, algo parecido a la integración que hice en buzzword-agentes-ui». La lectura de la especificación viene de `fuentes.py` de
constructor-agente-rag (el mismo autor, la misma lógica), adaptada a Biblioratum: por organización, en SQL y detrás de la guarda contra SSRF.

## Qué es un conector

Quien administra una organización pega la especificación (JSON o YAML; OpenAPI 3.0/3.1 o Swagger 2) o da su dirección, y el servidor la ANALIZA:
saca las operaciones de LECTURA (GET) con sus parámetros —dónde viaja cada uno (ruta, consulta o cabecera), si es obligatorio, su tipo, sus valores
válidos, un ejemplo y su valor por omisión— y la URL base que declara. Elige cuáles exponer, le pone nombre y, si la API la pide, la credencial
(una cabecera, un parámetro o usuario y contraseña). Después puede PROBAR cada operación: el servidor la llama con los parámetros que dé y enseña
la respuesta. Solo GET, como en la referencia: un conector trae información a Biblioratum, no cambia nada en el sistema del tercero.

Usar esos datos dentro de Biblioratum (en un proceso del motor de reglas, en la búsqueda) es lo que sigue; aquí está el registro y la prueba.

## La credencial

Se guarda CIFRADA con Fernet y la misma llave del servidor que cifra los secrets de los webhooks (`WEBHOOKS_CLAVE_CIFRADO`): una sola llave que
cuidar y que ya está en los `.env` de los tres ambientes. Nunca sale del servidor —el front solo sabe si hay una— ni va a la bitácora. Al editar,
no mandarla conserva la que había. Sin la llave del servidor no se puede dar de alta un conector CON credencial (`SinCifrado`, 503); uno sin
autenticación, sí.

## La guarda contra SSRF

Descargar una especificación y probar una operación es que el servidor le pegue a una URL que escribió alguien, desde la red de CSI. Se usa la
MISMA guarda que la entrega de webhooks (`entrega_webhooks._resolver`): se resuelve el nombre y se rechaza si cualquiera de sus direcciones no es
pública (privadas, loopback, link-local, reservadas, IPv4 escondidas en IPv6) o cae en `WEBHOOKS_REDES_BLOQUEADAS` (la red 172.10.x.x de CSI);
luego se CONECTA a la IP ya revisada, con el nombre original en `Host` y en el SNI (así no se cuela un DNS que cambie entre la revisión y la
conexión), sin proxies del entorno y sin seguir redirecciones a ciegas: la descarga de la especificación sigue hasta 3, revisando cada una; la
prueba de una operación no sigue ninguna (la credencial podría viajar a otro lado) y dice a dónde redirige. Solo `https`; `http` únicamente
hacia loopback y con `WEBHOOKS_PERMITIR_LOCAL`, que es de desarrollo. Las respuestas se leen hasta 1 MB y se enseñan hasta 20,000 caracteres.

Además, `limite` deja 30 llamadas salientes por minuto por organización (descargas y pruebas juntas): el servidor no debe servir de relevo de
ráfagas hacia terceros. Vive en memoria: con un solo proceso uvicorn alcanza.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import secrets
import threading
import time
from collections import deque
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx
import pyodbc
from cryptography.fernet import Fernet, InvalidToken

import config
from db import tablas
from servicios import entrega_webhooks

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
LLAMADAS_POR_MINUTO = 30
AUTH_TIPOS = ("none", "header", "query", "basic")
USER_AGENT = "Biblioratum-Conectores/1.0"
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
    return _fernet().encrypt(texto.encode("utf-8")).decode("ascii")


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
    # OpenAPI también deja declarar `servers` por ruta o por operación: se sugiere el de la primera GET que lo traiga.
    for item in (doc.get("paths") or {}).values():
        item = _resolver_ref(doc, item)
        if isinstance(item, dict) and isinstance(item.get("get"), dict):
            url = _url_de_servers(item["get"].get("servers")) or _url_de_servers(item.get("servers"))
            if url:
                return url
    return ""


def _id_de_operacion(operation_id: Any, ruta: str) -> str:
    base = operation_id if isinstance(operation_id, str) and operation_id.strip() else "get_" + re.sub(r"[{}]", "", ruta)
    base = re.sub(r"_+", "_", re.sub(r"[^a-zA-Z0-9_-]+", "_", base)).strip("_")
    return (base or "operacion")[:64]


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
        "descripcion": _texto_corto(p.get("description"), 1000),
        "enum": _valor_json(enum[:60]) if isinstance(enum, list) and enum else None,
        "ejemplo": _valor_corto(_ejemplo(doc, p, esquema, items)),
        "porDefecto": _valor_corto(esquema["default"] if "default" in esquema else p.get("default")),
        "lista": lista,
        "separador": _separador_lista(p, donde) if lista else None,
    }
    return d


def analizar_spec(texto: str) -> dict:
    """`{titulo, version, urlBaseSugerida, operaciones: [...], ignoradas}`: SOLO las operaciones GET (`ignoradas` cuenta las demás)."""
    doc = _cargar_spec(texto)
    operaciones, ignoradas = [], 0
    for ruta, item in (doc.get("paths") or {}).items():
        item = _resolver_ref(doc, item)
        if not isinstance(ruta, str) or not isinstance(item, dict):
            continue
        ignoradas += sum(1 for m in ("post", "put", "patch", "delete") if isinstance(item.get(m), dict))
        op = item.get("get")
        if not isinstance(op, dict):
            continue
        parametros, vistos = [], set()
        for p in list(item.get("parameters") or []) + list(op.get("parameters") or []):
            d = _parametro(doc, p)
            if d and (d["nombre"], d["en"]) not in vistos:
                vistos.add((d["nombre"], d["en"]))
                parametros.append(d)
        operaciones.append({
            "id": _id_de_operacion(op.get("operationId"), ruta),
            "metodo": "GET",
            "ruta": ruta[:500],
            "resumen": _texto_corto(op.get("summary"), 300),
            "descripcion": _texto_corto(op.get("description"), 2000),
            "parametros": parametros,
        })
        if len(operaciones) >= MAX_OPERACIONES:
            break
    if not operaciones:
        raise Invalido("La especificación no tiene ninguna operación de lectura (GET): por ahora un conector solo trae información.")
    # Ids únicos aunque la especificación repita un operationId.
    usados: dict[str, int] = {}
    for o in operaciones:
        n = usados.get(o["id"], 0)
        usados[o["id"]] = n + 1
        if n:
            o["id"] = f"{o['id']}_{n + 1}"[:64]
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    version = f"OpenAPI {doc['openapi']}" if doc.get("openapi") else f"Swagger {doc.get('swagger')}"
    return {
        "titulo": _texto_corto(info.get("title"), 200),
        "version": version[:40],
        "urlBaseSugerida": _url_base_sugerida(doc)[:MAX_URL],
        "operaciones": operaciones,
        "ignoradas": ignoradas,
    }


# ── Hablar con un tercero, sin pegarle a la red interna ─────────────────────


class _Limite:
    def __init__(self) -> None:
        self._candado = threading.Lock()
        self._llamadas: dict[str, deque] = {}

    def tomar(self, tenant: str) -> None:
        ahora = time.monotonic()
        with self._candado:
            cola = self._llamadas.setdefault(tenant, deque())
            while cola and ahora - cola[0] > 60:
                cola.popleft()
            if len(cola) >= LLAMADAS_POR_MINUTO:
                raise Limite("Se hicieron muchas llamadas a APIs externas en el último minuto. Espera un momento e intenta de nuevo.")
            cola.append(ahora)


limite = _Limite()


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


def _pedir(url: str, *, params: list[tuple[str, str]] | None = None, headers: dict | None = None, auth: tuple[str, str] | None = None,
           maximo: int = MAX_BYTES_RESPUESTA) -> dict:
    """UN GET a `url`, conectando a la IP ya revisada. `{estatus, cabeceras, cuerpo (bytes), recortado, ms, ubicacion}`; `ubicacion` es a dónde
    redirige una 3xx (no se sigue). Levanta `Rechazo` si la dirección no está permitida o no se pudo hablar con ella."""
    try:
        esquema, host, puerto = _url_permitida(url)
    except Invalido as exc:
        raise Rechazo(str(exc)) from exc
    try:
        ip = entrega_webhooks._resolver(host, puerto)
    except entrega_webhooks.Rechazo as exc:
        raise Rechazo(_MENSAJE_INTERNA if exc.definitivo else str(exc)) from exc
    if esquema == "http" and not ipaddress.ip_address(ip).is_loopback:
        raise Rechazo("La dirección debe empezar con https://.")
    partes = urlsplit(url)
    defecto = 443 if esquema == "https" else 80
    nombre = f"[{host}]" if ":" in host else host
    destino_ip = f"[{ip}]" if ":" in ip else ip
    consulta = partes.query
    if params:
        consulta = "&".join(x for x in (consulta, urlencode(params, doseq=True)) if x)
    destino = f"{esquema}://{destino_ip}:{puerto}{partes.path or '/'}" + (f"?{consulta}" if consulta else "")
    cabeceras = {
        "Accept": "application/json, application/yaml, text/yaml, text/plain;q=0.8, */*;q=0.5",
        "User-Agent": USER_AGENT,
        **(headers or {}),
        "Host": nombre if puerto == defecto else f"{nombre}:{puerto}",
    }
    extensiones = {"sni_hostname": host} if esquema == "https" else {}
    inicio = time.monotonic()
    try:
        with httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, trust_env=False) as cliente:
            with cliente.stream("GET", destino, headers=cabeceras, auth=auth, extensions=extensiones) as r:
                trozos, total, recortado = [], 0, False
                for trozo in r.iter_bytes():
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
        raise Rechazo(f"La API no respondió en {TIMEOUT_S} segundos.") from exc
    except httpx.ConnectError as exc:
        if "certificate" in str(exc).lower():
            raise Rechazo("El certificado HTTPS de la API no es válido para ese nombre.") from exc
        raise Rechazo("No se pudo conectar con la API.") from exc
    except httpx.HTTPError as exc:
        raise Rechazo("La conexión con la API falló antes de recibir respuesta.") from exc
    return {
        "estatus": estatus,
        "tipo": tipo,
        "cuerpo": b"".join(trozos),
        "recortado": recortado,
        "ms": round((time.monotonic() - inicio) * 1000),
        "ubicacion": urljoin(url, ubicacion) if ubicacion else None,
    }


def descargar_spec(tenant: str, url: str) -> str:
    """Trae la especificación de una dirección (el /openapi.json de un FastAPI, un .yml en GitHub…). Sigue hasta 3 redirecciones, revisando
    cada una con la misma guarda."""
    _url_permitida(url)
    limite.tomar(tenant)
    actual = url.strip()
    for _ in range(MAX_REDIRECCIONES_SPEC + 1):
        r = _pedir(actual, maximo=MAX_BYTES_SPEC + 1)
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


def ejecutar(fila: dict, operacion: dict, argumentos: dict, con_json: bool = False) -> dict:
    """Llama a la operación con `argumentos` y la credencial del conector. `{ok, estatus, url, ms, tipoContenido, esJson, cuerpo, recortado,
    error}`; en `url` la credencial que viaja en la consulta va tapada."""
    ruta = operacion["ruta"]
    params: list[tuple[str, str]] = []
    params_mostrados: list[tuple[str, str]] = []
    headers: dict[str, str] = {}
    faltan = []
    for p in operacion.get("parametros", []):
        valor = argumentos.get(p["nombre"]) if isinstance(argumentos, dict) else None
        if isinstance(valor, str):
            valor = valor.strip()
        if p.get("lista") and valor not in (None, ""):
            valor = _elementos(valor) or None
        if valor is None or valor == "" or valor == []:
            if p.get("requerido"):
                faltan.append(p["nombre"])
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
    vacio = {"ok": False, "estatus": None, "url": None, "ms": 0, "tipoContenido": None, "esJson": False, "cuerpo": None, "recortado": False}
    if faltan:
        return {**vacio, "error": f"Faltan parámetros obligatorios: {', '.join(faltan)}."}
    if "{" in ruta:
        return {**vacio, "error": f"La ruta {ruta} tiene parámetros sin valor."}

    auth = None
    tipo = fila.get("authType") or "none"
    if tipo != "none":
        secreto = _descifrar(fila["authSecretEncrypted"]) if fila.get("authSecretEncrypted") else ""
        if tipo == "header" and secreto:
            headers[fila["authName"]] = secreto
        elif tipo == "query" and secreto:
            params.append((fila["authName"], secreto))
            params_mostrados.append((fila["authName"], "••••"))
        elif tipo == "basic" and secreto:
            auth = (fila["authName"], secreto)

    url = fila["baseUrl"].rstrip("/") + "/" + ruta.lstrip("/")
    mostrada = url + ("?" + urlencode(params_mostrados) if params_mostrados else "")
    try:
        r = _pedir(url, params=params, headers=headers, auth=auth)
    except Rechazo as exc:
        return {**vacio, "url": mostrada, "error": str(exc)}
    texto = r["cuerpo"].decode("utf-8", errors="replace")
    es_json = False
    datos_json = None
    try:
        datos_json = json.loads(texto)
        texto = json.dumps(datos_json, ensure_ascii=False, indent=2)
        es_json = True
    except (ValueError, RecursionError):
        pass
    recortado = r["recortado"] or len(texto) > MAX_CARACTERES_RESPUESTA
    ok = 200 <= r["estatus"] < 300
    if ok:
        error = None
    elif 300 <= r["estatus"] < 400:
        error = f"La API respondió con una redirección ({r['estatus']})" + (f" a {r['ubicacion']}" if r["ubicacion"] else "") + ". Usa la dirección final como URL base."
    else:
        error = f"La API respondió {r['estatus']}."
    salida = {
        "ok": ok,
        "estatus": r["estatus"],
        "url": mostrada,
        "ms": r["ms"],
        "tipoContenido": (r["tipo"] or "")[:120] or None,
        "esJson": es_json,
        "cuerpo": texto[:MAX_CARACTERES_RESPUESTA],
        "recortado": recortado,
        "error": error,
    }
    if con_json:
        # Para el motor de reglas: la respuesta ya interpretada (de ella se toma el dato que entrega el nodo), si era JSON y llegó completa.
        salida["json"] = datos_json if es_json and not r["recortado"] else None
    return salida


# ── El registro (SQL) ───────────────────────────────────────────────────────

_COLUMNAS = (
    "publicId, tenant, name, description, baseUrl, specTitle, operationsJson, authType, authName, "
    "CASE WHEN authSecretEncrypted IS NULL THEN 0 ELSE 1 END AS conSecreto, createdAt, updatedAt, lastTestAt, lastTestOk, lastTestStatus"
)


def _momento(v: Any) -> str | None:
    return v.isoformat(timespec="seconds") + "Z" if v is not None else None


def _publica(f: dict, spec: str | None = None) -> dict:
    d = {
        "id": f["publicId"],
        "nombre": f["name"],
        "descripcion": f["description"] or "",
        "urlBase": f["baseUrl"],
        "titulo": f["specTitle"] or "",
        "operaciones": json.loads(f["operationsJson"] or "[]"),
        "auth": {"tipo": f["authType"], "nombre": f["authName"] or "", "configurada": bool(f["conSecreto"])},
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
    extra = ", specText, authSecretEncrypted" if completa else ""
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


def _operaciones(spec: str, elegidas: Any) -> tuple[list[dict], dict]:
    analisis = analizar_spec(spec)
    por_id = {o["id"]: o for o in analisis["operaciones"]}
    ids = list(dict.fromkeys(str(x).strip() for x in (elegidas if isinstance(elegidas, list) else []) if str(x).strip()))
    if not ids:
        raise Invalido("Elige al menos una operación de la especificación.")
    desconocidas = [i for i in ids if i not in por_id]
    if desconocidas:
        raise Invalido(f"Estas operaciones no están en la especificación: {', '.join(desconocidas[:5])}.")
    return [por_id[i] for i in ids], analisis


def _auth(tipo: Any, nombre: Any, secreto: Any, previo: str | None) -> tuple[str, str | None, str | None]:
    """`(authType, authName, authSecretEncrypted)`. `secreto` None o vacío conserva `previo`."""
    tipo = (tipo if isinstance(tipo, str) else "none").strip().lower() or "none"
    if tipo not in AUTH_TIPOS:
        raise Invalido("El tipo de autenticación no es válido.")
    if tipo == "none":
        return "none", None, None
    nombre = (nombre if isinstance(nombre, str) else "").strip()
    if not nombre:
        raise Invalido({"header": "Escribe el nombre de la cabecera (por ejemplo, X-API-Key o Authorization).",
                        "query": "Escribe el nombre del parámetro (por ejemplo, api_key).",
                        "basic": "Escribe el usuario."}[tipo])
    if len(nombre) > MAX_AUTH_NOMBRE:
        raise Invalido(f"El nombre de la credencial no puede pasar de {MAX_AUTH_NOMBRE} caracteres.")
    if tipo == "header" and (nombre.lower() in _CABECERAS_RESERVADAS or not re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+", nombre)):
        raise Invalido("Ese nombre de cabecera no es válido.")
    secreto = secreto.strip() if isinstance(secreto, str) else ""
    if secreto:
        if len(secreto) > MAX_SECRETO:
            raise Invalido(f"La credencial no puede pasar de {MAX_SECRETO} caracteres.")
        if tipo == "header" and re.search(r"[\r\n]", secreto):
            raise Invalido("La credencial no puede llevar saltos de línea.")
        return tipo, nombre, _cifrar(secreto)
    if previo:
        return tipo, nombre, previo
    raise Invalido("Escribe la credencial de la API.")


def _nuevo_id() -> str:
    return PREFIJO_ID + secrets.token_hex(16)


def _es_nombre_repetido(exc: pyodbc.IntegrityError) -> bool:
    return "UQ_connectors_name" in str(exc)


def crear(tenant: str, actor: str, datos: dict) -> dict:
    nombre = _nombre(datos.get("nombre"))
    descripcion = _descripcion(datos.get("descripcion"))
    spec = datos.get("spec") if isinstance(datos.get("spec"), str) else ""
    ops, analisis = _operaciones(spec, datos.get("operaciones"))
    url = _url_base(datos.get("urlBase"), analisis["urlBaseSugerida"])
    auth = datos.get("auth") if isinstance(datos.get("auth"), dict) else {}
    tipo, auth_nombre, cifrado = _auth(auth.get("tipo"), auth.get("nombre"), auth.get("secreto"), None)
    identificador = _nuevo_id()
    try:
        with tablas.transaccion() as cur:
            cur.execute(
                "INSERT INTO nexus.connectors (publicId, tenant, name, description, baseUrl, specText, specTitle, operationsJson, authType, authName, "
                "authSecretEncrypted, createdBy, updatedBy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                identificador, tenant, nombre, descripcion, url, spec.strip(), analisis["titulo"] or None, json.dumps(ops, ensure_ascii=False),
                tipo, auth_nombre, cifrado, actor, actor,
            )
    except pyodbc.IntegrityError as exc:
        if _es_nombre_repetido(exc):
            raise Duplicado("Ya hay un conector con ese nombre.") from exc
        raise
    return obtener(tenant, identificador)


def actualizar(tenant: str, actor: str, identificador: str, cambios: dict) -> tuple[dict, list[str]]:
    """Cambia lo que venga en `cambios` (lo que no viene se conserva; sin `auth.secreto`, la credencial también). Devuelve el conector y qué
    campos cambiaron (para la bitácora)."""
    try:
        with tablas.transaccion() as cur:
            actual = _fila(cur, tenant, identificador, completa=True)
            if not actual:
                raise NoEncontrado("Ese conector no existe.")
            nombre = _nombre(cambios["nombre"]) if "nombre" in cambios else actual["name"]
            descripcion = _descripcion(cambios["descripcion"]) if "descripcion" in cambios else actual["description"]
            spec = cambios["spec"] if isinstance(cambios.get("spec"), str) and cambios["spec"].strip() else actual["specText"]
            elegidas = cambios["operaciones"] if "operaciones" in cambios else [o["id"] for o in json.loads(actual["operationsJson"])]
            ops, analisis = _operaciones(spec, elegidas)
            url = _url_base(cambios["urlBase"], analisis["urlBaseSugerida"]) if "urlBase" in cambios else actual["baseUrl"]
            auth = cambios.get("auth") if isinstance(cambios.get("auth"), dict) else None
            if auth is not None:
                previo = actual["authSecretEncrypted"] if (auth.get("tipo") or "none") == actual["authType"] else None
                tipo, auth_nombre, cifrado = _auth(auth.get("tipo"), auth.get("nombre"), auth.get("secreto"), previo)
            else:
                tipo, auth_nombre, cifrado = actual["authType"], actual["authName"], actual["authSecretEncrypted"]
            campos = [c for c, antes, despues in (
                ("nombre", actual["name"], nombre), ("descripcion", actual["description"], descripcion), ("urlBase", actual["baseUrl"], url),
                ("spec", actual["specText"], spec.strip()), ("operaciones", json.loads(actual["operationsJson"]), ops),
                ("auth", (actual["authType"], actual["authName"]), (tipo, auth_nombre)),
            ) if antes != despues]
            if auth is not None and isinstance(auth.get("secreto"), str) and auth["secreto"].strip():
                campos.append("credencial")
            cur.execute(
                "UPDATE nexus.connectors SET name = ?, description = ?, baseUrl = ?, specText = ?, specTitle = ?, operationsJson = ?, authType = ?, "
                "authName = ?, authSecretEncrypted = ?, updatedBy = ?, updatedAt = sysutcdatetime() WHERE connectorId = ?",
                nombre, descripcion, url, spec.strip(), analisis["titulo"] or None, json.dumps(ops, ensure_ascii=False), tipo, auth_nombre,
                cifrado, actor, actual["connectorId"],
            )
    except pyodbc.IntegrityError as exc:
        if _es_nombre_repetido(exc):
            raise Duplicado("Ya hay un conector con ese nombre.") from exc
        raise
    return obtener(tenant, identificador), list(dict.fromkeys(campos))


def borrar(tenant: str, identificador: str) -> dict:
    with tablas.transaccion() as cur:
        f = _fila(cur, tenant, identificador)
        if not f:
            raise NoEncontrado("Ese conector no existe.")
        cur.execute("DELETE FROM nexus.connectors WHERE connectorId = ?", f["connectorId"])
    return {"id": identificador, "nombre": f["name"]}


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
    resultado = ejecutar(f, operacion, argumentos if isinstance(argumentos, dict) else {})
    if resultado["estatus"] is not None or resultado["url"] is not None:
        with tablas.transaccion() as cur:
            cur.execute(
                "UPDATE nexus.connectors SET lastTestAt = sysutcdatetime(), lastTestOk = ?, lastTestStatus = ? WHERE connectorId = ?",
                bool(resultado["ok"]), resultado["estatus"], f["connectorId"],
            )
    return resultado, {"id": identificador, "nombre": f["name"], "operacion": operacion["id"]}


#: Las consultas del motor de reglas (el lienzo con sus ejemplos y cada ejecución) tienen su propio tope, más holgado que el de las pruebas: una
#: ejecución puede hacer varias y no debe quedarse sin ellas porque alguien estuvo probando.
CONSULTAS_POR_MINUTO = 120


class _LimiteDeConsultas(_Limite):
    def tomar(self, tenant: str) -> None:
        ahora = time.monotonic()
        with self._candado:
            cola = self._llamadas.setdefault(tenant, deque())
            while cola and ahora - cola[0] > 60:
                cola.popleft()
            if len(cola) >= CONSULTAS_POR_MINUTO:
                raise Limite("Los procesos consultaron demasiadas veces las APIs externas en el último minuto. Espera un momento e intenta de nuevo.")
            cola.append(ahora)


limite_consultas = _LimiteDeConsultas()


def consultar(tenant: str, identificador: str, operacion_id: Any, argumentos: Any) -> dict:
    """Lo que usa el motor de reglas («Consultar API», 2026-12-04): llama a una operación expuesta del conector como `probar`, pero devuelve además la
    respuesta interpretada (`json`) y NO toca la última prueba del conector. La credencial no sale de aquí."""
    with tablas.lectura() as cur:
        f = _fila(cur, tenant, identificador, completa=True)
    if not f:
        raise NoEncontrado("Ese conector no existe.")
    operacion = next((o for o in json.loads(f["operationsJson"] or "[]") if o.get("id") == operacion_id), None)
    if not operacion:
        raise Invalido(f"La operación ya no está expuesta en el conector «{f['name']}».")
    limite_consultas.tomar(tenant)
    resultado = ejecutar(f, operacion, argumentos if isinstance(argumentos, dict) else {}, con_json=True)
    if resultado.get("json") is not None:
        resultado.pop("cuerpo", None)  # ya va interpretada: no se manda dos veces
    return {**resultado, "conector": f["name"]}

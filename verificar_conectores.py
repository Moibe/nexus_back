"""¿Los conectores (2026-12-04: `servicios/conectores.py` y `/conectores`) leen bien una especificación OpenAPI, guardan la credencial cifrada sin
devolverla nunca, prueban una operación contra la API y NO dejan que el servidor le pegue a la red interna?

    .venv/Scripts/python verificar_conectores.py

Corre contra el SQL Server desechable de `pruebas_sql.py` (sin Docker se salta y lo dice). La «API de terceros» es un servidor HTTP de la propia
prueba en 127.0.0.1: para alcanzarlo se enciende `WEBHOOKS_PERMITIR_LOCAL` (lo de desarrollo), y se apaga para comprobar que sin eso la guarda
lo rechaza. Lo que se prueba:
- leer la especificación: OpenAPI 3.1 en JSON y 3.0 en YAML, Swagger 2; `$ref` locales, `anyOf [X, null]`, arreglos y cómo viajan, ejemplos,
  valores por omisión, enums; solo GET (las demás se cuentan como ignoradas); ids únicos; rechazos (vacía, sin paths, sin versión, sin GET, YAML
  con alias, más de 3 MB);
- qué datos trae cada operación, para la Búsqueda (NEX-659): los que declara la especificación (`$ref`, `allOf`, listas, Swagger 2, un ejemplo) y los que se
  aprenden de una respuesta, de los que solo se guardan nombres y tipos (lo demás de la Búsqueda está en `verificar_busqueda_conectores.py`);
- la guarda: http hacia fuera, una IP privada, la red 172.10.x.x de CSI, loopback sin el permiso de desarrollo, usuario en la URL, un certificado que no firmó
  ninguna autoridad conocida;
- la ruta: alta (con y sin credencial), listado, detalle, edición (conserva la credencial si no se manda, la pide si cambia el tipo o si la URL base pasa a otro servidor), nombre
  repetido 409, borrado; la credencial NUNCA sale en una respuesta ni en la bitácora y en la base va cifrada;
- probar: parámetros de ruta, consulta (también arreglos repetidos o con comas) y cabecera; la credencial llega a la API por cabecera, por consulta
  (tapada en la URL que se enseña) o basic; obligatorios que faltan; un 404 de la API; una redirección no se sigue; la última prueba queda anotada;
- OAuth2 con client credentials (NEX-660): lo que sugiere la especificación; el client id y el secret cifrados y sin volver a salir; el token se pide al
  momento, se reutiliza, se renueva al vencer o si la API lo rechaza, y lo pide uno solo aunque lleguen varias llamadas a la vez; la credencial en la
  cabecera o en el cuerpo, según el servidor; qué dice la prueba cuando no se consigue; qué pasa al editar;
- que la credencial no salga por un costado: en una respuesta que la repite, en una redirección ni en el log del servidor;
- permisos y aislamiento: un Viewer recibe 403; otra organización no ve ni toca el conector (404 y CROSS_TENANT_ACCESS);
- la descarga de una especificación por URL (y que una URL que devuelve HTML se rechaza con su motivo);
- los límites de las llamadas (NEX-657): hasta 3 redirecciones al descargar, respuestas de hasta 1 MB, 15 segundos de espera, y 30 pruebas y descargas
  (juntas) y 120 consultas de procesos por minuto, por organización;
- lo que ve Nexus Monitor (NEX-661): cada llamada deja un renglón sin sus parámetros, con de dónde vino y cómo terminó; las de 7 y 30 días, también las
  de un conector ya borrado; y nunca la credencial, ni siquiera si va en la ruta de la URL base.
"""

import base64
import ipaddress
import json
import logging
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote_plus, unquote_plus, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-conectores-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["CORREO_MODO"] = "silencio"
os.environ["WEBHOOKS_PERMITIR_LOCAL"] = "1"

import verificacion_comun  # noqa: E402,F401  (fija AUTH_JWT_SECRET)
import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-conectores", 14345)

import pyodbc  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402

os.environ["WEBHOOKS_CLAVE_CIFRADO"] = Fernet.generate_key().decode()

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
import config  # noqa: E402
from servicios import auditoria, auth, conectores_uso, usuarios  # noqa: E402
from servicios import conectores as servicio  # noqa: E402

config.WEBHOOKS_CLAVE_CIFRADO = os.environ["WEBHOOKS_CLAVE_CIFRADO"]
config.WEBHOOKS_PERMITIR_LOCAL = True

fallos = 0


def rev(descripcion: str, ok: bool, extra: str = "") -> None:
    global fallos
    print(("OK   " if ok else "FALLA") + " " + descripcion + ("" if ok or not extra else f"\n      {str(extra)[:600]}"))
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n[{t}]")


c = TestClient(app)


def cab(bearer: str | None = None) -> dict:
    return {"x-api-key": SERVICIO, **({"Authorization": f"Bearer {bearer}"} if bearer else {})}


def entrar(correo: str, contrasena: str) -> str:
    r = c.post("/auth/login", json={"email": correo, "password": contrasena, "ip": "127.0.0.1", "userAgent": "verificar"}, headers=cab())
    assert r.status_code == 200, r.text
    return r.json()["accessToken"]


def con_primer_acceso(correo: str, temporal: str, definitiva: str) -> str:
    r = c.post("/auth/contrasena", json={"nueva": definitiva, "confirmacion": definitiva}, headers=cab(entrar(correo, temporal)))
    assert r.status_code == 200, r.text
    return entrar(correo, definitiva)


def crear_organizacion(bearer_super: str, nombre: str, correo: str, contrasena: str) -> tuple[str, str]:
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Admin", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], contrasena)


def sumar_persona(bearer_admin: str, correo: str, rol: str, contrasena: str) -> str:
    r = c.post("/usuarios/", json={"nombre": rol.title(), "apellidoPaterno": "Prueba", "email": correo, "rol": rol}, headers=cab(bearer_admin))
    assert r.status_code == 201, r.text
    return con_primer_acceso(correo, r.json()["contrasenaTemporal"], contrasena)


# ── La «API de terceros» ────────────────────────────────────────────────────
recibidas: list[dict] = []


class Autorizacion:
    """El servidor de autorización de la «API de terceros»: lo que acepta y lo que ha entregado."""

    cliente = "biblio-cliente-01"
    secreto = "Zx/9+k=&% " + secrets.token_hex(8)  # con lo que hay que codificar en la cabecera y en el cuerpo
    donde = "cabecera"  # dónde acepta la credencial: «cabecera» o «cuerpo»
    vida: object = 3600  # expires_in; None = no lo dice
    demora = 0.0
    pedidos: list[dict] = []
    vigentes: set[str] = set()


class Api(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silencio
        pass

    def do_POST(self):  # noqa: N802
        partes = urlsplit(self.path)
        crudo = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        formulario = {k: v[0] for k, v in parse_qs(crudo, keep_blank_values=True).items()}
        Autorizacion.pedidos.append({"ruta": partes.path, "cabeceras": {k.lower(): v for k, v in self.headers.items()}, "formulario": formulario})
        time.sleep(Autorizacion.demora)
        if partes.path == "/oauth/mudado":
            self.send_response(302)
            self.send_header("Location", API + "/oauth/token")
            self.end_headers()
        elif partes.path == "/oauth/pagina":
            self._texto(200, "<!doctype html><html><body>Entrar</body></html>", "text/html")
        elif partes.path == "/oauth/caido":
            self._texto(500, "Internal Server Error", "text/plain")
        elif partes.path == "/oauth/eco":
            self._json(400, {"error": "invalid_grant", "error_description": f"No se aceptó {Autorizacion.cliente} con {Autorizacion.secreto}."})
        elif partes.path in ("/oauth/token", "/oauth/v2/token"):
            self._entregar(formulario)
        else:
            self._json(404, {"mensaje": "aquí no es"})

    def _entregar(self, formulario):
        basic = self.headers.get("authorization") or ""
        if Autorizacion.donde == "cabecera":
            par = base64.b64decode(basic[6:]).decode() if basic.startswith("Basic ") else ":"
            credencial = tuple(unquote_plus(x) for x in par.split(":", 1))
        else:
            credencial = (formulario.get("client_id"), formulario.get("client_secret"))
        if credencial != (Autorizacion.cliente, Autorizacion.secreto):
            self._json(401, {"error": "invalid_client"})
        elif formulario.get("grant_type") != "client_credentials":
            self._json(400, {"error": "unsupported_grant_type"})
        elif set((formulario.get("scope") or "").split()) - {"leer", "escribir", "clima:leer"}:
            self._json(400, {"error": "invalid_scope", "error_description": "Permiso desconocido"})
        else:
            token = "tok." + secrets.token_urlsafe(24)
            Autorizacion.vigentes.add(token)
            self._json(200, {"access_token": token, "token_type": "Bearer", **({} if Autorizacion.vida is None else {"expires_in": Autorizacion.vida})})

    def do_GET(self):  # noqa: N802
        partes = urlsplit(self.path)
        recibidas.append({"ruta": partes.path, "consulta": parse_qs(partes.query), "cabeceras": {k.lower(): v for k, v in self.headers.items()}})
        if partes.path == "/v1/saldo":
            portador = (self.headers.get("authorization") or "").removeprefix("Bearer ")
            self._json(200, {"saldo": 1250.5}) if portador in Autorizacion.vigentes else self._json(401, {"error": "invalid_token"})
            return
        if partes.path == "/v1/rechaza":
            self._json(401, {"error": "insufficient_scope"})
            return
        if partes.path == "/v1/eco":  # como httpbin o postman-echo: repite lo que recibió
            self._json(200, {"cabeceras": dict(self.headers.items()), "url": API + self.path, "numero": 12345678})
            return
        if partes.path == "/v1/con-barra":  # como FastAPI: redirige con la consulta completa
            self.send_response(307)
            self.send_header("Location", f"{API}{partes.path}/?{partes.query}")
            self.end_headers()
            return
        if partes.path.startswith("/v1/clima/"):
            ciudad = partes.path.rsplit("/", 1)[1]
            cuerpo = {"ciudad": ciudad, "temperatura": 21.5, "unidades": parse_qs(partes.query).get("unidades", ["c"])[0]}
            self._json(200, cuerpo)
        elif partes.path == "/v1/lista":
            self._json(200, {"ids": parse_qs(partes.query).get("id", [])})
        elif partes.path == "/v1/no-existe":
            self._json(404, {"error": "no encontrado"})
        elif partes.path == "/v1/mudado":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/otro")
            self.end_headers()
        elif partes.path == "/openapi.json":
            self._texto(200, json.dumps(SPEC_31), "application/json")
        elif partes.path.startswith("/salto/"):  # /salto/3 redirige tres veces antes de entregar la especificación
            faltan = int(partes.path.rsplit("/", 1)[1])
            self.send_response(302)
            self.send_header("Location", f"{API}/salto/{faltan - 1}" if faltan > 1 else API + "/openapi.json")
            self.end_headers()
        elif partes.path == "/salto-interno":
            self.send_response(302)
            self.send_header("Location", "https://172.10.30.15/openapi.json")
            self.end_headers()
        elif partes.path.startswith("/v1/clima-pesado/"):
            self._texto(200, "x" * int(partes.path.rsplit("/", 1)[1]), "text/plain")
        elif partes.path == "/v1/callada":  # acepta la conexión y no contesta
            time.sleep(1.5)
        elif partes.path == "/v1/a-gotas":  # contesta, pero suelta la respuesta de a un byte cada 0.2 s durante 2 s
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "10")
            self.end_headers()
            for _ in range(10):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.2)
        elif partes.path == "/docs":
            self._texto(200, "<!doctype html><html><body>docs</body></html>", "text/html")
        else:
            self._json(404, {"error": "?"})

    def _json(self, codigo, cuerpo):
        self._texto(codigo, json.dumps(cuerpo), "application/json")

    def _texto(self, codigo, texto, tipo):
        datos = texto.encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)


servidor = ThreadingHTTPServer(("127.0.0.1", 0), Api)
threading.Thread(target=servidor.serve_forever, daemon=True).start()
API = f"http://127.0.0.1:{servidor.server_address[1]}"

SPEC_31 = {
    "openapi": "3.1.0",
    "info": {"title": "Clima de prueba", "version": "1.0"},
    "servers": [{"url": API + "/v1"}],
    "components": {
        "parameters": {"Unidades": {"name": "unidades", "in": "query", "schema": {"anyOf": [{"type": "string", "enum": ["c", "f"]}, {"type": "null"}], "default": "c"}}},
        "schemas": {"Ciudad": {"type": "string", "example": "Mexicali"}},
    },
    "paths": {
        "/clima/{ciudad}": {
            "get": {
                "operationId": "clima_de_ciudad",
                "summary": "El clima de una ciudad",
                "parameters": [
                    {"name": "ciudad", "in": "path", "required": True, "schema": {"$ref": "#/components/schemas/Ciudad"}},
                    {"$ref": "#/components/parameters/Unidades"},
                    {"name": "X-Idioma", "in": "header", "schema": {"type": "string"}, "example": "es"},
                    {"name": "Host", "in": "header", "schema": {"type": "string"}},
                ],
            },
            "post": {"operationId": "no_se_expone"},
        },
        "/lista": {"get": {"operationId": "lista", "parameters": [{"name": "id", "in": "query", "schema": {"type": "array", "items": {"type": "integer", "example": 7}}}]}},
        "/lista-comas": {"get": {"operationId": "lista", "parameters": [{"name": "id", "in": "query", "explode": False, "schema": {"type": "array", "items": {"type": "integer"}}}]}},
        "/no-existe": {"get": {"operationId": "no_existe"}},
        "/mudado": {"get": {"summary": "Redirige"}},
        "/borrar": {"delete": {"operationId": "borrar"}},
    },
}

SPEC_OAUTH = {
    "openapi": "3.0.3",
    "info": {"title": "Banco"},
    "servers": [{"url": API + "/v1"}],
    "components": {"securitySchemes": {
        "llave": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
        "oauth": {"type": "oauth2", "flows": {"clientCredentials": {"tokenUrl": API + "/oauth/token", "scopes": {"leer": "Ver saldos", "escribir": "Mover"}}}},
    }},
    "paths": {
        "/saldo": {"get": {"operationId": "saldo", "parameters": [{"name": "Authorization", "in": "header", "schema": {"type": "string"}}]}},
        "/rechaza": {"get": {"operationId": "rechaza"}},
        "/eco": {"get": {"operationId": "eco", "parameters": [{"name": "rfc", "in": "query", "schema": {"type": "string"}}]}},
        "/con-barra": {"get": {"operationId": "con_barra"}},
    },
}

SPEC_YAML = f"""
openapi: 3.0.3
info:
  title: Clima YAML
servers:
  - url: {API}/v1
paths:
  /clima/{{ciudad}}:
    get:
      operationId: clima
      parameters:
        - name: ciudad
          in: path
          required: true
          schema:
            type: string
          example: 2024-01-01
"""

SWAGGER_2 = {
    "swagger": "2.0",
    "info": {"title": "Viejo"},
    "host": "api.ejemplo.com",
    "basePath": "/v2",
    "schemes": ["https"],
    "paths": {"/cosas": {"get": {"parameters": [{"name": "ids", "in": "query", "type": "array", "items": {"type": "string"}, "collectionFormat": "pipes", "x-example": "a"}]}}},
}

# ── [1] Leer la especificación ──────────────────────────────────────────────
titulo("1 · leer la especificación")
a = servicio.analizar_spec(json.dumps(SPEC_31))
ops = {o["id"]: o for o in a["operaciones"]}
rev("OpenAPI 3.1: título, versión, URL base de `servers` y solo las GET (2 ignoradas: post y delete)",
    a["titulo"] == "Clima de prueba" and a["version"] == "OpenAPI 3.1.0" and a["urlBaseSugerida"] == API + "/v1" and a["ignoradas"] == 2
    and sorted(ops) == sorted(["clima_de_ciudad", "lista", "lista_2", "no_existe", "get_mudado"]), json.dumps(a)[:600])
p = {x["nombre"]: x for x in ops["clima_de_ciudad"]["parametros"]}
rev("parámetro de ruta por $ref al esquema: obligatorio, con su ejemplo", p["ciudad"]["en"] == "path" and p["ciudad"]["requerido"] and p["ciudad"]["ejemplo"] == "Mexicali", p.get("ciudad"))
rev("parámetro por $ref con anyOf [X, null]: tipo, enum y valor por omisión", p["unidades"]["tipo"] == "string" and p["unidades"]["enum"] == ["c", "f"] and p["unidades"]["porDefecto"] == "c" and not p["unidades"]["requerido"], p.get("unidades"))
rev("una cabecera con su ejemplo; la cabecera Host de la especificación se descarta", p["X-Idioma"]["en"] == "header" and p["X-Idioma"]["ejemplo"] == "es" and "Host" not in p, list(p))
l1, l2 = ops["lista"]["parametros"][0], ops["lista_2"]["parametros"][0]
rev("arreglos: repetido por omisión (form, explode) y con comas si explode es false; ejemplo de items como lista",
    l1["lista"] and l1["separador"] is None and l1["ejemplo"] == [7] and l2["separador"] == ",", (l1, l2))
y = servicio.analizar_spec(SPEC_YAML)
rev("OpenAPI 3.0 en YAML; una fecha sin comillas como ejemplo queda como texto", y["titulo"] == "Clima YAML" and y["operaciones"][0]["parametros"][0]["ejemplo"] == "2024-01-01", y)
s2 = servicio.analizar_spec(json.dumps(SWAGGER_2))
rev("Swagger 2: URL base de host+basePath, arreglo con collectionFormat pipes y x-example",
    s2["urlBaseSugerida"] == "https://api.ejemplo.com/v2" and s2["operaciones"][0]["parametros"][0]["separador"] == "|" and s2["operaciones"][0]["parametros"][0]["ejemplo"] == "a", s2)
for texto, motivo in (
    ("", "vacía"),
    ('{"openapi": "3.0.0"}', "paths"),
    ('{"paths": {"/a": {"get": {}}}}', "versión"),
    ('{"openapi": "3.0.0", "paths": {"/a": {"post": {}}}}', "GET"),
    ("openapi: 3.0.0\na: &x [1]\nb: *x\npaths: {}\n", "alias"),
    ("{" + " " * (3 * 1024 * 1024) + "}", "3 MB"),
    ("esto: [no: es", "ni YAML"),
):
    try:
        servicio.analizar_spec(texto)
        rev(f"se rechaza ({motivo})", False, "pasó")
    except servicio.Invalido as exc:
        rev(f"se rechaza ({motivo}): {exc}", motivo.lower() in str(exc).lower(), str(exc))

# ── [1b] Qué datos trae una operación (NEX-659) ─────────────────────────────
titulo("1b · qué datos trae una operación")


def declara(respuestas, esquemas: dict | None = None, **doc) -> dict[str, str]:
    """`{campo: tipo}` de una operación que contesta `respuestas`."""
    op = {"responses": respuestas}
    doc = {"openapi": "3.0.0", "components": {"schemas": esquemas or {}}, "paths": {"/x": {"get": op}}, **doc}
    analisis, crudas = servicio._analizar(doc)
    return {d["campo"]: d["tipo"] for d in servicio._datos_declarados(doc, crudas[analisis["operaciones"][0]["id"]])}


def en_json(**medio) -> dict:
    return {"200": {"content": {"application/json": medio}}}


TEXTO, NUMERO = {"type": "string"}, {"type": "number"}
persona = {"type": "object", "properties": {"nombre": TEXTO, "jefe": {"$ref": "#/components/schemas/Persona"}}}
anidados = declara(en_json(schema={"$ref": "#/components/schemas/Persona"}), {"Persona": persona})
rev("un esquema que se llama a sí mismo no se cicla: los menos anidados primero, hasta seis niveles", list(anidados)[:2] == ["nombre", "jefe.nombre"] and len(anidados) == 6, anidados)
rev("allOf suma lo heredado, y de oneOf y anyOf se toma lo de todas",
    declara(en_json(schema={"allOf": [{"$ref": "#/components/schemas/Base"}, {"properties": {"b": NUMERO}}], "oneOf": [{"properties": {"c": TEXTO}}, {"properties": {"d": {"type": "boolean"}}}]}),
            {"Base": {"properties": {"a": TEXTO}}}) == {"a": "texto", "b": "numero", "c": "texto", "d": "si_no"})
rev("una lista en la raíz, una de textos y una dentro de otra",
    declara(en_json(schema={"type": "array", "items": {"properties": {"x": NUMERO, "etiquetas": {"type": "array", "items": TEXTO}, "hijos": {"type": "array", "items": {"properties": {"y": {"type": "string", "format": "date-time"}}}}}}}))
    == {"[].x": "numero", "[].etiquetas[]": "texto", "[].hijos[].y": "fecha"})
rev("OpenAPI 3.1 con un tipo que acepta null, y un 201 cuando no hay 200", declara({"201": {"content": {"application/json; charset=utf-8": {"schema": {"properties": {"x": {"type": ["integer", "null"]}}}}}}}) == {"x": "numero"})
rev("`default` si no hay otra; un 404 no cuenta", declara({"default": {"content": {"text/json": {"schema": {"properties": {"x": TEXTO}}}}}}) == {"x": "texto"} and declara({"404": {"content": {"application/json": {"schema": {"properties": {"x": TEXTO}}}}}}) == {})
rev("Swagger 2: el esquema va directo en la respuesta", declara({"200": {"schema": {"$ref": "#/definitions/C"}}}, openapi="2.0", swagger="2.0", definitions={"C": {"properties": {"monto": NUMERO}}}) == {"monto": "numero"})
rev("sin esquema, los de su ejemplo (suelto o de la lista de ejemplos)",
    declara(en_json(example={"folio": "A1", "total": 3})) == {"folio": "texto", "total": "numero"} and declara(en_json(examples={"uno": {"value": {"activo": True}}})) == {"activo": "si_no"})
rev("un nombre con punto, corchetes o comillas angulares no se puede escribir en una ruta: se deja fuera", declara(en_json(schema={"properties": {"a.b": TEXTO, "c[0]": TEXTO, "d»": TEXTO, "con espacio": TEXTO}})) == {"con espacio": "texto"})
rev("una respuesta que no es JSON, sin respuestas o mal formada: ninguno", declara({"200": {"content": {"text/csv": {"schema": TEXTO}}}}) == {} and declara(None) == {} and declara({"200": "ok"}) == {} and declara(en_json(schema="x")) == {})
rev("una especificación con cientos de datos se conoce entera (la del clima declara más de 800), hasta 1,000",
    [len(declara(en_json(schema={"properties": {f"c{i}": TEXTO for i in range(n)}}))) for n in (850, 1500)] == [850, 1000])
aprende = lambda x: {d["campo"]: d["tipo"] for d in servicio._datos_aprendidos(x)}  # noqa: E731
rev("de una respuesta se aprende el nombre y el tipo de cada dato; el que vino vacío toma el tipo del siguiente elemento",
    aprende({"rfc": "XAXX010101000", "n": 1.5, "ok": False, "dia": "2026-01-31T10:00:00", "lista": [{"a": None}, {"a": 3}], "nada": None, "vacia": []})
    == {"rfc": "texto", "n": "numero", "ok": "si_no", "dia": "fecha", "nada": "texto", "lista[].a": "numero"})
rev("un nombre con pinta de dato no se guarda: un RFC, una fecha, un correo, una persona",
    aprende({"XAXX010101000": {"x": 1}, "2026-01-31": 2, "ana@ejemplo.com": 3, "Ana Pérez": 4, "situación_fiscal": 5, "$id": 6, "col2": 7}) == {"situación_fiscal": "numero", "col2": "numero"})
rev("un objeto con cientos de llaves es un directorio, no un registro", aprende({"clientes": {f"cliente_{'abcdefghij'[i % 10]}{i}": 1 for i in range(200)}, "total": 200}) == {"total": "numero"})
rev("y de una respuesta se aprenden hasta 60", len(aprende([{f"a{'bcdefghij'[i % 9]}{i}": 1 for i in range(50)}, {f"z{'bcdefghij'[i % 9]}{i}": 1 for i in range(50)}])) == 60)
rev("un texto, un número o nada: ninguno", aprende("hola") == aprende(3) == aprende(None) == {})

# ── [2] La guarda ───────────────────────────────────────────────────────────
titulo("2 · la guarda contra SSRF")
for url, pista in (
    ("http://api.ejemplo.com/v1", "https"),
    ("https://10.0.0.5/v1", "interna"),
    ("https://172.10.30.15:8090/hooks", "interna"),
    ("https://169.254.169.254/latest", "interna"),
    ("https://usuario:clave@api.ejemplo.com", "usuario"),
    ("ftp://api.ejemplo.com", "https"),
):
    try:
        servicio._pedir(url)
        rev(f"se rechaza {url}", False, "pasó")
    except servicio.Rechazo as exc:
        rev(f"se rechaza {url}: {exc}", pista in str(exc).lower(), str(exc))
config.WEBHOOKS_PERMITIR_LOCAL = False
try:
    servicio._pedir(API + "/v1/lista")
    rev("sin el permiso de desarrollo, loopback se rechaza", False, "pasó")
except servicio.Rechazo as exc:
    rev("sin el permiso de desarrollo, loopback (http://127.0.0.1) se rechaza", True)
config.WEBHOOKS_PERMITIR_LOCAL = True

# Servidores internos de confianza (CONECTORES_INTERNOS_PERMITIDOS, 2026-12-22): pasan aunque resuelvan a una red interna; los demás no.
import socket as _socket  # noqa: E402

_DNS_FALSO = {"api.interna.mx": "10.1.2.3", "otra.interna.mx": "10.1.2.4", "csi.interna.mx": "172.10.30.15", "trampa.interna.mx": "127.0.0.1",
              "nube.interna.mx": "169.254.169.254", "mapeada.interna.mx": "::ffff:127.0.0.1"}
_getaddrinfo = _socket.getaddrinfo


def _dns_falso(host, puerto, *a, **k):
    if host in _DNS_FALSO:
        ip = _DNS_FALSO[host]
        return [(_socket.AF_INET6 if ":" in ip else _socket.AF_INET, _socket.SOCK_STREAM, 6, "", (ip, puerto))]
    return _getaddrinfo(host, puerto, *a, **k)


_socket.getaddrinfo = _dns_falso
_lista_previa = config.CONECTORES_INTERNOS_PERMITIDOS
try:
    config.CONECTORES_INTERNOS_PERMITIDOS = frozenset()
    for nombre in ("api.interna.mx", "csi.interna.mx"):
        try:
            servicio._resolver(nombre, 443)
            rev(f"sin lista, {nombre} (red interna) se rechaza", False, "pasó")
        except servicio.entrega_webhooks.Rechazo as exc:
            rev(f"sin lista, {nombre} (red interna) se rechaza", exc.definitivo, str(exc))
    config.CONECTORES_INTERNOS_PERMITIDOS = frozenset({"api.interna.mx", "csi.interna.mx", "trampa.interna.mx", "nube.interna.mx", "mapeada.interna.mx"})
    rev("en la lista, un servidor de red privada pasa", servicio._resolver("api.interna.mx", 443) == "10.1.2.3")
    rev("en la lista, pasa sin importar mayúsculas ni el punto final", servicio._resolver("api.interna.mx", 443) == servicio._resolver("api.interna.mx", 8443) == "10.1.2.3"
        and "API.Interna.MX.".lower().rstrip(".") in config.CONECTORES_INTERNOS_PERMITIDOS)
    rev("en la lista, uno de la red de CSI (WEBHOOKS_REDES_BLOQUEADAS) pasa", servicio._resolver("csi.interna.mx", 443) == "172.10.30.15")
    try:
        servicio._resolver("otra.interna.mx", 443)
        rev("otro servidor interno que NO está en la lista se sigue rechazando", False, "pasó")
    except servicio.entrega_webhooks.Rechazo as exc:
        rev("otro servidor interno que NO está en la lista se sigue rechazando", exc.definitivo, str(exc))
    for nombre, que in (("trampa.interna.mx", "loopback"), ("nube.interna.mx", "link-local"), ("mapeada.interna.mx", "loopback escondido en IPv6")):
        try:
            servicio._resolver(nombre, 443)
            rev(f"ni estando en la lista pasa uno que resuelve a {que}", False, "pasó")
        except servicio.entrega_webhooks.Rechazo as exc:
            rev(f"ni estando en la lista pasa uno que resuelve a {que}", exc.definitivo, str(exc))
    try:
        servicio._pedir("http://api.interna.mx/v1/lista")
        rev("en la lista, http sin cifrar se sigue rechazando", False, "pasó")
    except servicio.Rechazo as exc:
        rev("en la lista, http sin cifrar se sigue rechazando", "https" in str(exc), str(exc))
    try:
        servicio._pedir("https://otra.interna.mx/v1/lista")
        rev("fuera de la lista, la persona lee el mensaje de red interna", False, "pasó")
    except servicio.Rechazo as exc:
        rev("fuera de la lista, la persona lee el mensaje de red interna", "red interna" in str(exc), str(exc))
finally:
    config.CONECTORES_INTERNOS_PERMITIDOS = _lista_previa
    _socket.getaddrinfo = _getaddrinfo

# Las descripciones de la especificación llegan sin etiquetas HTML (2026-12-22).
rev("una descripción con <br /> y <b> se limpia", servicio._sin_html("Devuelve catálogos.\n<br /><b>NOTA: </b> Dudas con <b>Producto</b>", 500) == "Devuelve catálogos.\n NOTA: Dudas con Producto",
    servicio._sin_html("Devuelve catálogos.\n<br /><b>NOTA: </b> Dudas con <b>Producto</b>", 500))
rev("lo que no es etiqueta se queda (a < b, &amp;)", servicio._sin_html("si a < b &amp; c > d", 500) == "si a < b & c > d", servicio._sin_html("si a < b &amp; c > d", 500))
rev("las operaciones guardadas con HTML se limpian al enseñarlas",
    servicio._operaciones_limpias([{"resumen": "<i>Lista</i>", "descripcion": "x<br/>y", "parametros": [{"descripcion": "<b>id</b>"}]}])
    == [{"resumen": "Lista", "descripcion": "x y", "parametros": [{"descripcion": "id"}]}])


def certificado_propio() -> bytes:
    """Un certificado para 127.0.0.1 firmado por él mismo; con su llave, en `prueba.pem`."""
    llave, nombre, ahora = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "prueba")]), datetime.now(timezone.utc)
    certificado = (
        x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(llave.public_key()).serial_number(1)
        .not_valid_before(ahora - timedelta(days=1)).not_valid_after(ahora + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False).sign(llave, hashes.SHA256())
    ).public_bytes(serialization.Encoding.PEM)
    (RAIZ / "prueba.pem").write_bytes(
        certificado + llave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return certificado


SUYO = certificado_propio()
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain(RAIZ / "prueba.pem")
con_https = ThreadingHTTPServer(("127.0.0.1", 0), Api)
con_https.socket = tls.wrap_socket(con_https.socket, server_side=True)
threading.Thread(target=con_https.serve_forever, daemon=True).start()
POR_HTTPS = f"https://127.0.0.1:{con_https.server_address[1]}/v1/lista"
try:
    servicio._pedir(POR_HTTPS)
    rev("un certificado que no firmó ninguna autoridad conocida se rechaza", False, "pasó")
except servicio.Rechazo as exc:
    rev(f"un certificado que no firmó ninguna autoridad conocida se rechaza: {exc}", "certificado" in str(exc).lower(), str(exc))
servicio._autoridades().load_verify_locations(cadata=SUYO.decode())
rev("las autoridades se cargan una sola vez: con esa dada de alta, la siguiente llamada pasa", servicio._pedir(POR_HTTPS)["estatus"] == 200)
con_https.shutdown()

# ── [3] La ruta ─────────────────────────────────────────────────────────────
titulo("3 · alta, listado, detalle, edición y borrado")
temporal_super = auth.contrasena_temporal()
usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal_super))
bearer_super = con_primer_acceso("super@ejemplo.com", temporal_super, "Cobre-Lento-Azul-47!")
ORG_A, a_admin = crear_organizacion(bearer_super, "Alfa", "rita@ejemplo.com", "Rumbo-Sereno-Azul-47!")
ORG_B, b_admin = crear_organizacion(bearer_super, "Beta", "beto@ejemplo.com", "Rumbo-Sereno-Rojo-48!")
a_viewer = sumar_persona(a_admin, "vera@ejemplo.com", "VIEWER", "Cielo-Abierto-Verde-53!")
SECRETO = "clave-" + secrets.token_hex(8)
SPEC = json.dumps(SPEC_31)

r = c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("listado vacío al principio, y dice que hay con qué cifrar", r.status_code == 200 and r.json() == {"conectores": [], "cifradoDisponible": True}, r.text)
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "spec": SPEC}, headers=cab(a_admin))
rev("analizar por la ruta: 200 con las operaciones", r.status_code == 200 and len(r.json()["operaciones"]) == 5, r.text[:300])
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "spec": "{}"}, headers=cab(a_admin))
rev("analizar algo que no es OpenAPI: 400 con el motivo", r.status_code == 400 and "paths" in r.json()["detail"], r.text)

alta = {"tenant": ORG_A, "nombre": "Clima", "descripcion": "El clima por ciudad", "spec": SPEC, "operaciones": ["clima_de_ciudad", "lista", "lista_2", "no_existe", "get_mudado"],
        "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO}}
r = c.post("/conectores/", json=alta, headers=cab(a_admin))
cuerpo = r.json() if r.status_code == 201 else {}
ID = cuerpo.get("id", "")
rev("alta con credencial: 201, URL base de la especificación, la credencial solo como «configurada»",
    r.status_code == 201 and cuerpo["urlBase"] == API + "/v1" and cuerpo["auth"] == {"tipo": "header", "nombre": "X-API-Key", "configurada": True}
    and SECRETO not in r.text and r.headers.get("cache-control") == "no-store", r.text[:400])
r = c.post("/conectores/", json={**alta, "operaciones": ["clima_de_ciudad"]}, headers=cab(a_admin))
rev("otro con el mismo nombre: 409", r.status_code == 409, r.text)
r = c.post("/conectores/", json={**alta, "nombre": "Sin ops", "operaciones": []}, headers=cab(a_admin))
rev("sin operaciones elegidas: 400", r.status_code == 400 and "operación" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta, "nombre": "Ops falsas", "operaciones": ["inventada"]}, headers=cab(a_admin))
rev("una operación que no está en la especificación: 400", r.status_code == 400 and "inventada" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta, "nombre": "Sin secreto", "auth": {"tipo": "query", "nombre": "api_key"}}, headers=cab(a_admin))
rev("con autenticación pero sin credencial: 400", r.status_code == 400 and "credencial" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta, "nombre": "Interna", "urlBase": "https://172.10.30.15/api"}, headers=cab(a_admin))
rev("una URL base hacia la red de CSI se acepta como forma pero no se le podrá pegar (la guarda es al llamar)", r.status_code == 201, r.text)
ID_INTERNA = r.json().get("id", "")
r = c.post("/conectores/", json={**alta, "nombre": "Http fuera", "urlBase": "http://api.ejemplo.com"}, headers=cab(a_admin))
rev("una URL base http:// hacia fuera: 400", r.status_code == 400 and "https" in r.json()["detail"], r.text)

fila = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor().execute("SELECT authSecretEncrypted, specText FROM nexus.connectors WHERE publicId = ?", ID).fetchone()
rev("en la base la credencial va cifrada (y se descifra con la llave del servidor)", fila and SECRETO not in fila[0] and Fernet(config.WEBHOOKS_CLAVE_CIFRADO.encode()).decrypt(fila[0].encode()).decode() == SECRETO, fila[0] if fila else None)
r = c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("el listado trae los dos, sin la especificación ni la credencial", r.status_code == 200 and [x["nombre"] for x in r.json()["conectores"]] == ["Clima", "Interna"] and "spec" not in r.json()["conectores"][0] and SECRETO not in r.text, r.text[:300])
r = c.get(f"/conectores/{ID}", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("el detalle trae la especificación, sin la credencial", r.status_code == 200 and r.json()["spec"] == SPEC and SECRETO not in r.text, r.text[:200])

r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "nombre": "Clima MX", "operaciones": ["clima_de_ciudad", "lista", "lista_2", "no_existe", "get_mudado"]}, headers=cab(a_admin))
rev("editar el nombre sin mandar la credencial la conserva", r.status_code == 200 and r.json()["nombre"] == "Clima MX" and r.json()["auth"]["configurada"], r.text[:300])
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "auth": {"tipo": "query", "nombre": "api_key"}}, headers=cab(a_admin))
rev("cambiar el tipo de credencial sin mandar la nueva: 400 (la de antes no sirve para otro tipo)", r.status_code == 400, r.text)
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "nombre": "Interna"}, headers=cab(a_admin))
rev("renombrarlo como otro que ya existe: 409", r.status_code == 409, r.text)

# La credencial es de UN servidor (NEX-654): con otra URL base no se conserva, o bastaría con apuntarla a un servidor propio y «Probar» para leerla.


def conector_en_base(identificador: str) -> tuple:
    return tuple(BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor().execute(
        "SELECT baseUrl, authType, authName, authSecretEncrypted FROM nexus.connectors WHERE publicId = ?", identificador).fetchone())


OTRO = "https://otro.ejemplo.com/v1"
antes = conector_en_base(ID)
for que, cambio in (
    ("otro dominio, sin mandar la autenticación", {"urlBase": OTRO}),
    ("otro dominio, con la autenticación y la credencial vacía", {"urlBase": OTRO, "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": ""}}),
    ("otro dominio, con otro nombre de cabecera", {"urlBase": OTRO, "auth": {"tipo": "header", "nombre": "X-Otra"}}),
    ("otro puerto del mismo equipo", {"urlBase": "http://127.0.0.1:9/v1"}),
    ("un dominio que solo empieza igual", {"urlBase": API.replace("127.0.0.1", "127.0.0.1.ejemplo.com").replace("http://", "https://") + "/v1"}),
):
    r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, **cambio}, headers=cab(a_admin))
    rev(f"URL base a {que}: 400, pide otra vez la credencial y no cambia nada", r.status_code == 400 and "otro servidor" in r.json()["detail"]
        and "credencial" in r.json()["detail"] and SECRETO not in r.text and conector_en_base(ID) == antes, (r.text, conector_en_base(ID)[0]))
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": API + "/v1/otra"}, headers=cab(a_admin))
rev("…otra ruta del mismo servidor sí la conserva", r.status_code == 200 and conector_en_base(ID) == (API + "/v1/otra", *antes[1:]), r.text[:200])
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": OTRO, "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": "la-de-otro"}}, headers=cab(a_admin))
rev("…y escribiéndola, sí se puede cambiar de servidor: queda la nueva", r.status_code == 200 and r.json()["urlBase"] == OTRO
    and Fernet(config.WEBHOOKS_CLAVE_CIFRADO.encode()).decrypt(conector_en_base(ID)[3].encode()).decode() == "la-de-otro", r.text[:200])
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": API + "/v1", "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO}}, headers=cab(a_admin))
rev("…de vuelta a la API de la prueba", r.status_code == 200 and r.json()["urlBase"] == API + "/v1", r.text[:200])
for tipo, nombre in (("query", "api_key"), ("basic", "ana")):
    c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "auth": {"tipo": tipo, "nombre": nombre, "secreto": SECRETO}}, headers=cab(a_admin))
    antes = conector_en_base(ID)
    r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": OTRO, "auth": {"tipo": tipo, "nombre": nombre}}, headers=cab(a_admin))
    rev(f"…igual con «{tipo}»", r.status_code == 400 and "otro servidor" in r.json()["detail"] and conector_en_base(ID) == antes, r.text)
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": OTRO, "auth": {"tipo": "none"}}, headers=cab(a_admin))
rev("…al quitar la autenticación no pide nada: la credencial se borra", r.status_code == 200 and conector_en_base(ID) == (OTRO, "none", None, None), r.text[:200])
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": "https://tercero.ejemplo.com"}, headers=cab(a_admin))
rev("…ni cuando no hay credencial", r.status_code == 200, r.text[:200])
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "urlBase": API + "/v1", "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO}}, headers=cab(a_admin))

titulo("4 · probar una operación")
recibidas.clear()
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "clima_de_ciudad", "parametros": {"ciudad": "San José", "unidades": "f", "X-Idioma": "es"}}, headers=cab(a_admin))
res = r.json() if r.status_code == 200 else {}
ult = recibidas[-1] if recibidas else {}
rev("clima de una ciudad: 200, ok, la respuesta en JSON con sangría", r.status_code == 200 and res.get("ok") and res["estatus"] == 200 and res["esJson"] and '"temperatura": 21.5' in res["cuerpo"], r.text[:400])
rev("…la API recibió la ruta con el valor codificado, la consulta, la cabecera del parámetro y la credencial en su cabecera",
    ult.get("ruta") == "/v1/clima/San%20Jos%C3%A9" and ult.get("consulta") == {"unidades": ["f"]} and ult["cabeceras"].get("x-idioma") == "es"
    and ult["cabeceras"].get("x-api-key") == SECRETO and ult["cabeceras"].get("user-agent", "").startswith("Biblioratum-Conectores"), ult)
rev("…y la respuesta de la ruta no trae la credencial", SECRETO not in r.text, r.text[:200])
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "clima_de_ciudad", "parametros": {}}, headers=cab(a_admin))
rev("sin el parámetro obligatorio: no se llama y lo dice", r.status_code == 200 and not r.json()["ok"] and "ciudad" in r.json()["error"] and r.json()["estatus"] is None, r.text)
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {"id": "1, 2,3"}}, headers=cab(a_admin))
rev("un arreglo repetido: ?id=1&id=2&id=3", r.status_code == 200 and recibidas[-1]["consulta"] == {"id": ["1", "2", "3"]}, recibidas[-1])
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "lista_2", "parametros": {"id": [4, 5]}}, headers=cab(a_admin))
rev("un arreglo con comas: ?id=4,5", r.status_code == 200 and recibidas[-1]["consulta"] == {"id": ["4,5"]}, recibidas[-1])
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "no_existe", "parametros": {}}, headers=cab(a_admin))
rev("la API responde 404: la ruta contesta 200 con ok=false, estatus 404 y el cuerpo", r.status_code == 200 and r.json()["estatus"] == 404 and not r.json()["ok"] and "no encontrado" in r.json()["cuerpo"], r.text)
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "get_mudado", "parametros": {}}, headers=cab(a_admin))
rev("una redirección NO se sigue: dice a dónde va", r.status_code == 200 and r.json()["estatus"] == 302 and "redirección" in r.json()["error"] and "127.0.0.1:1/otro" in r.json()["error"], r.text)
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "borrar", "parametros": {}}, headers=cab(a_admin))
rev("una operación no expuesta: 400", r.status_code == 400, r.text)
r = c.post(f"/conectores/{ID_INTERNA}/probar", json={"tenant": ORG_A, "operacion": "clima_de_ciudad", "parametros": {"ciudad": "x"}}, headers=cab(a_admin))
rev("el conector con URL base en la red de CSI: no se llama, por la guarda", r.status_code == 200 and not r.json()["ok"] and "interna" in r.json()["error"], r.text)
r = c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin))
ultima = next(x for x in r.json()["conectores"] if x["id"] == ID)["ultimaPrueba"]
rev("la última prueba queda anotada (la del 302)", ultima and ultima["estatus"] == 302 and ultima["ok"] is False, ultima)

r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "auth": {"tipo": "query", "nombre": "api_key", "secreto": SECRETO}}, headers=cab(a_admin))
c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {}}, headers=cab(a_admin))
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {"id": "9"}}, headers=cab(a_admin))
rev("credencial en la consulta: llega a la API y en la URL que se enseña va tapada",
    recibidas[-1]["consulta"].get("api_key") == [SECRETO] and SECRETO not in r.text and r.json()["url"].endswith("?id=9&api_key=••••"), (recibidas[-1], r.json().get("url")))
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "auth": {"tipo": "basic", "nombre": "ana", "secreto": SECRETO}}, headers=cab(a_admin))
c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {}}, headers=cab(a_admin))
esperado = "Basic " + base64.b64encode(f"ana:{SECRETO}".encode()).decode()
rev("credencial basic: llega como Authorization", recibidas[-1]["cabeceras"].get("authorization") == esperado, recibidas[-1]["cabeceras"].get("authorization"))
r = c.put(f"/conectores/{ID}", json={"tenant": ORG_A, "auth": {"tipo": "none"}}, headers=cab(a_admin))
fila = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor().execute("SELECT authType, authName, authSecretEncrypted FROM nexus.connectors WHERE publicId = ?", ID).fetchone()
rev("quitar la autenticación borra la credencial de la base", r.status_code == 200 and tuple(fila) == ("none", None, None), tuple(fila) if fila else None)

titulo("4b · consultar desde el motor de reglas")
a_analista = sumar_persona(a_admin, "ana@ejemplo.com", "ANALISTA", "Rio-Manso-Ocre-61!")
antes = next(x for x in c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["conectores"] if x["id"] == ID)["ultimaPrueba"]
recibidas.clear()
r = c.post(f"/conectores/{ID}/consultar", json={"tenant": ORG_A, "operacion": "clima_de_ciudad", "parametros": {"ciudad": "Mexicali"}}, headers=cab(a_analista))
res = r.json() if r.status_code == 200 else {}
rev("quien organiza (Analista) puede consultar: 200 con la respuesta interpretada en `json` y sin el cuerpo en texto",
    r.status_code == 200 and res.get("ok") and res.get("estatus") == 200 and res.get("json", {}).get("temperatura") == 21.5 and "cuerpo" not in res
    and res.get("conector") == "Clima MX", r.text[:400])
rev("…la API recibió la llamada", recibidas and recibidas[-1]["ruta"] == "/v1/clima/Mexicali", recibidas[-1:])
despues = next(x for x in c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["conectores"] if x["id"] == ID)["ultimaPrueba"]
rev("…y no toca la «última prueba» del conector", despues == antes, (antes, despues))
r = c.post(f"/conectores/{ID}/consultar", json={"tenant": ORG_A, "operacion": "no_existe", "parametros": {}}, headers=cab(a_analista))
rev("la API responde 404: 200 con ok=false y estatus 404 (es un dato, no un error de la ruta)", r.status_code == 200 and r.json()["estatus"] == 404 and not r.json()["ok"], r.text)
r = c.post(f"/conectores/{ID}/consultar", json={"tenant": ORG_A, "operacion": "borrar", "parametros": {}}, headers=cab(a_analista))
rev("una operación que ya no se expone: 400", r.status_code == 400, r.text)
r = c.post(f"/conectores/{ID}/consultar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {}}, headers=cab(a_viewer))
rev("un Viewer no consulta: 403", r.status_code == 403, r.text)
r = c.post(f"/conectores/{ID}/consultar", json={"tenant": ORG_B, "operacion": "lista", "parametros": {}}, headers=cab(b_admin))
rev("otra organización: 404", r.status_code == 404, r.text)
r = c.post("/conectores/conector-00000000000000000000000000000000/consultar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {}}, headers=cab(a_analista))
rev("un conector que no existe: 404", r.status_code == 404, r.text)
r = c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_analista))
rev("el Analista sigue sin poder administrar conectores (listarlos): 403", r.status_code == 403, r.text)

titulo("4c · OAuth2: lo que se guarda")
sugerido = servicio.analizar_spec(json.dumps(SPEC_OAUTH))["oauth2"]
rev("la especificación (OpenAPI 3) sugiere la dirección del token y los permisos",
    sugerido == {"urlToken": API + "/oauth/token", "permisos": [{"nombre": "leer", "descripcion": "Ver saldos"}, {"nombre": "escribir", "descripcion": "Mover"}]}, sugerido)


def con_flujo(esquema: dict, **mas) -> dict:
    return {**SPEC_OAUTH, "components": {"securitySchemes": {"o": {"type": "oauth2", **esquema}}}, **mas}


rev("…una dirección relativa se completa con la URL base",
    servicio.analizar_spec(json.dumps(con_flujo({"flows": {"clientCredentials": {"tokenUrl": "/oauth/token", "scopes": {}}}})))["oauth2"] == {"urlToken": API + "/oauth/token", "permisos": []})
rev("…en Swagger 2 es el flujo «application»",
    servicio.analizar_spec(json.dumps({**SWAGGER_2, "securityDefinitions": {"o": {"type": "oauth2", "flow": "application", "tokenUrl": "https://auth.ejemplo.com/token",
                                                                                 "scopes": {"read": "Leer"}}}}))["oauth2"]
    == {"urlToken": "https://auth.ejemplo.com/token", "permisos": [{"nombre": "read", "descripcion": "Leer"}]})
rev("…y si solo declara otro flujo (el de entrar como persona) o ninguno, no sugiere nada",
    servicio.analizar_spec(json.dumps(con_flujo({"flows": {"authorizationCode": {"authorizationUrl": "https://a.com", "tokenUrl": "https://a.com/t", "scopes": {}}}})))["oauth2"] is None
    and a["oauth2"] is None)

servicio.limite._llamadas.clear()
OAUTH = {"tipo": "oauth2", "urlToken": API + "/oauth/token", "nombre": Autorizacion.cliente, "secreto": Autorizacion.secreto, "permisos": "leer, escribir  leer"}
alta_o = {"tenant": ORG_A, "nombre": "Banco", "spec": json.dumps(SPEC_OAUTH), "operaciones": ["saldo", "rechaza", "eco", "con_barra"], "auth": OAUTH}


def en_la_base(identificador: str) -> tuple:
    cur = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor()
    return tuple(cur.execute("SELECT authType, authName, authSecretEncrypted, authTokenUrl, authScopes FROM nexus.connectors WHERE publicId = ?", identificador).fetchone())


def descifrada(identificador: str) -> dict:
    return json.loads(Fernet(config.WEBHOOKS_CLAVE_CIFRADO.encode()).decrypt(en_la_base(identificador)[2].encode()).decode())


r = c.post("/conectores/", json=alta_o, headers=cab(a_admin))
ID_O = r.json().get("id", "") if r.status_code == 201 else ""
rev("alta: 201 con la dirección del token y los permisos (sin repetir); del client id y el secret solo dice que están",
    r.status_code == 201 and r.json()["auth"] == {"tipo": "oauth2", "nombre": "", "configurada": True, "urlToken": API + "/oauth/token", "permisos": "leer escribir"}
    and Autorizacion.cliente not in r.text and Autorizacion.secreto not in r.text, r.text[:500])
fila = en_la_base(ID_O)
rev("en la base, los dos van cifrados juntos (el client id tampoco queda a la vista)",
    fila[0] == "oauth2" and fila[1] is None and Autorizacion.cliente not in fila[2] and descifrada(ID_O) == {"id": Autorizacion.cliente, "secreto": Autorizacion.secreto}
    and fila[3:] == (API + "/oauth/token", "leer escribir"), fila)
for que, cambio, pista in (
    ("sin dirección del token", {"urlToken": ""}, "dirección del token"),
    ("con la dirección del token en http hacia fuera", {"urlToken": "http://auth.ejemplo.com/token"}, "https"),
    ("con la credencial dentro de la dirección", {"urlToken": "https://id:clave@auth.ejemplo.com/token"}, "usuario"),
    ("sin client id", {"nombre": " "}, "client id"),
    ("sin secret", {"secreto": None}, "secret"),
    ("sin ninguno de los dos", {"nombre": "", "secreto": ""}, "client id y el secret"),
    ("con un permiso entre comillas", {"permisos": '"leer"'}, "permiso"),
    ("con un carácter invisible en el secret", {"secreto": "abc​def"}, "invisible"),
):
    r = c.post("/conectores/", json={**alta_o, "nombre": "No entra", "auth": {**OAUTH, **cambio}}, headers=cab(a_admin))
    rev(f"{que}: 400 ({r.json().get('detail', '')[:90]})", r.status_code == 400 and pista in r.json()["detail"], r.text[:300])

titulo("4d · OAuth2: pedir, reutilizar y renovar el token")


def probar_o(operacion: str = "saldo", identificador: str | None = None, **parametros) -> dict:
    """La prueba y cuántas peticiones le costó al servidor de autorización y a la API."""
    servicio.limite._llamadas.clear()
    tokens, llamadas = len(Autorizacion.pedidos), len(recibidas)
    r = c.post(f"/conectores/{identificador or ID_O}/probar", json={"tenant": ORG_A, "operacion": operacion, "parametros": parametros}, headers=cab(a_admin))
    assert r.status_code == 200, r.text
    assert Autorizacion.secreto not in r.text and not any(t in r.text for t in Autorizacion.vigentes), "la credencial o el token salieron en la respuesta"
    return {**r.json(), "pidio": len(Autorizacion.pedidos) - tokens, "llamo": len(recibidas) - llamadas}


res = probar_o()
pedido = Autorizacion.pedidos[-1] if Autorizacion.pedidos else {}
rev("la primera vez pide el token al momento y con él llama a la API: 200, «nuevo», vence en una hora",
    res["ok"] and res["estatus"] == 200 and "1250.5" in res["cuerpo"] and res["token"]["estado"] == "nuevo" and 3590 <= res["token"]["venceEn"] <= 3600 and (res["pidio"], res["llamo"]) == (1, 1), res)
rev("…lo pidió como manda el estándar: client credentials, los permisos y la credencial en la cabecera Basic (no en el cuerpo)",
    pedido.get("formulario") == {"grant_type": "client_credentials", "scope": "leer escribir"}
    and pedido["cabeceras"]["authorization"] == "Basic " + base64.b64encode(f"{quote_plus(Autorizacion.cliente)}:{quote_plus(Autorizacion.secreto)}".encode()).decode()
    and pedido["cabeceras"]["content-type"] == "application/x-www-form-urlencoded", pedido)
rev("…y la API recibió «Authorization: Bearer <token>»", recibidas[-1]["cabeceras"].get("authorization", "").removeprefix("Bearer ") in Autorizacion.vigentes, recibidas[-1])
res = probar_o(Authorization="Bearer otro")
rev("la segunda lo reutiliza: ninguna petición más al servidor de autorización", res["ok"] and res["token"]["estado"] == "reutilizado" and (res["pidio"], res["llamo"]) == (0, 1), res)
rev("…y un parámetro «Authorization» de la especificación no pisa el token", res["estatus"] == 200, res)
Autorizacion.vigentes.clear()
res = probar_o()
rev("si la API ya no lo acepta (lo revocaron), pide otro y repite la llamada una vez: 200, «renovado»",
    res["ok"] and res["token"]["estado"] == "renovado" and (res["pidio"], res["llamo"]) == (1, 2), res)
Autorizacion.vida = 1
Autorizacion.vigentes.clear()
probar_o()
Autorizacion.vida = 3600
time.sleep(1.1)
res = probar_o()
rev("cuando vence lo renueva solo, sin llamar antes a la API con el vencido", res["ok"] and res["token"]["estado"] == "renovado" and (res["pidio"], res["llamo"]) == (1, 1), res)
servicio._tokens.olvidar(ID_O)
res = probar_o("rechaza")
rev("un 401 con un token recién pedido es la respuesta de la API: no insiste y habla de los permisos",
    not res["ok"] and res["estatus"] == 401 and "permisos" in res["error"] and (res["pidio"], res["llamo"]) == (1, 1), res)
res = probar_o("rechaza")
rev("…y con uno reutilizado insiste una sola vez", res["estatus"] == 401 and (res["pidio"], res["llamo"]) == (1, 2), res)
Autorizacion.vida = None
servicio._tokens.olvidar(ID_O)
res, otra = probar_o(), probar_o()
rev("si el servidor no dice cuándo vence: se usa y se reutiliza un rato (5 min), sin prometer una hora",
    res["token"] == {"estado": "nuevo", "venceEn": None} and otra["token"] == {"estado": "reutilizado", "venceEn": None} and otra["pidio"] == 0, (res, otra))
Autorizacion.vida = "60"
servicio._tokens.olvidar(ID_O)
res = probar_o()
guardado = servicio._tokens._guardados[ID_O]
rev("una vida corta (60 s, y como texto) también vale: se renueva 6 s antes de vencer", 58 <= res["token"]["venceEn"] <= 60 and abs(guardado.vence - guardado.caduca - 6) < 0.01, (res["token"], guardado.vence - guardado.caduca))
Autorizacion.vida = 3600

servicio._tokens.olvidar(ID_O)
Autorizacion.demora = 0.4
antes_de = len(Autorizacion.pedidos)
salidas: list[dict] = []
hilos = [threading.Thread(target=lambda: salidas.append(servicio.consultar(ORG_A, ID_O, "saldo", {}))) for _ in range(8)]
[h.start() for h in hilos]
[h.join() for h in hilos]
estados = sorted(x["token"]["estado"] for x in salidas)
rev("ocho llamadas a la vez: el token lo pide una y las otras siete lo esperan", len(salidas) == 8 and all(x["ok"] for x in salidas) and estados == ["nuevo"] + ["reutilizado"] * 7
    and len(Autorizacion.pedidos) - antes_de == 1, (estados, len(Autorizacion.pedidos) - antes_de))
Autorizacion.demora = 0.0

Autorizacion.donde = "cuerpo"
servicio._tokens.olvidar(ID_O)
res = probar_o()
rev("un servidor que solo acepta la credencial en el cuerpo: lo intenta en la cabecera y luego así", res["ok"] and res["pidio"] == 2
    and Autorizacion.pedidos[-1]["formulario"].get("client_secret") == Autorizacion.secreto and "authorization" not in Autorizacion.pedidos[-1]["cabeceras"], res)
servicio._tokens.olvidar(ID_O)
res = probar_o()
rev("…y lo recuerda: la siguiente vez va directo", res["ok"] and res["pidio"] == 1, res)
Autorizacion.donde = "cabecera"
servicio._tokens.olvidar(ID_O)
res = probar_o()
servicio._tokens.olvidar(ID_O)
otra = probar_o()
rev("…si el servidor cambia de opinión, también se entera", res["ok"] and res["pidio"] == 2 and otra["ok"] and otra["pidio"] == 1, (res["pidio"], otra["pidio"]))

titulo("4e · OAuth2: cuando no se consigue el token")


def con_auth(**cambio) -> dict:
    """Edita el conector y lo prueba."""
    r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {**OAUTH, **cambio}}, headers=cab(a_admin))
    assert r.status_code == 200, r.text
    return probar_o()


with socket.socket() as libre:
    libre.bind(("127.0.0.1", 0))
    PUERTO_CERRADO = libre.getsockname()[1]
for que, cambio, pistas in (
    ("secret equivocado", {"secreto": "este-no-es-el-secret"}, ("client id o el secret", "invalid_client")),
    ("un permiso que no existe", {"permisos": "leer borrar-todo"}, ("permisos", "invalid_scope", "Permiso desconocido")),
    ("la dirección no es la del token", {"urlToken": API + "/oauth/otra"}, ("404", "dirección del token")),
    ("redirige", {"urlToken": API + "/oauth/mudado"}, ("redirección", "/oauth/token")),
    ("contesta una página", {"urlToken": API + "/oauth/pagina"}, ("sin un token",)),
    ("está caído", {"urlToken": API + "/oauth/caido"}, ("500",)),
    ("no hay nadie en esa dirección", {"urlToken": f"http://127.0.0.1:{PUERTO_CERRADO}/token"}, ("conectar", "autorización")),
    ("está en la red de CSI", {"urlToken": "https://172.10.30.15/oauth/token"}, ("interna",)),
    ("repite la credencial en su error", {"urlToken": API + "/oauth/eco"}, ("invalid_grant", "••••")),
):
    res = con_auth(**cambio)
    rev(f"{que}: «{res['error']}»", not res["ok"] and res["estatus"] is None and res["token"] == {"estado": "fallo", "venceEn": None} and res["llamo"] == 0
        and res["error"].startswith("No se pudo obtener el token: ") and all(x in res["error"] for x in pistas) and Autorizacion.cliente not in res["error"], res)
ultima = next(x for x in c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["conectores"] if x["id"] == ID_O)["ultimaPrueba"]
rev("la última prueba queda como fallida, sin código de la API", ultima["ok"] is False and ultima["estatus"] is None, ultima)
c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {**OAUTH, "secreto": "este-no-es-el-secret"}}, headers=cab(a_admin))
Autorizacion.demora = 0.3
antes_de, salidas = len(Autorizacion.pedidos), []
hilos = [threading.Thread(target=lambda: salidas.append(servicio.consultar(ORG_A, ID_O, "saldo", {}))) for _ in range(6)]
[h.start() for h in hilos]
[h.join() for h in hilos]
Autorizacion.demora = 0.0
rev("seis llamadas a la vez con el secret equivocado: el servidor de autorización solo ve el intento de una (cabecera y cuerpo)",
    len(salidas) == 6 and all(x["token"]["estado"] == "fallo" for x in salidas) and len(Autorizacion.pedidos) - antes_de == 2, len(Autorizacion.pedidos) - antes_de)
con_auth()

titulo("4f · OAuth2: editar")


def editar(**auth_nueva):
    return c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {"tipo": "oauth2", "urlToken": API + "/oauth/token", "permisos": "leer escribir", **auth_nueva}}, headers=cab(a_admin))


antes_c = en_la_base(ID_O)[2]
r = editar(permisos="leer")
res = probar_o()
rev("cambiar los permisos sin escribir la credencial la conserva, y pide un token nuevo con los de ahora",
    r.status_code == 200 and en_la_base(ID_O)[2] == antes_c and en_la_base(ID_O)[4] == "leer" and res["token"]["estado"] == "nuevo"
    and Autorizacion.pedidos[-1]["formulario"]["scope"] == "leer", (r.text[:200], res))
r = editar(permisos="", urlToken=API + "/oauth/v2/token")
res = probar_o()
rev("…también al cambiar la dirección dentro del mismo servidor; sin permisos, no manda `scope`",
    r.status_code == 200 and r.json()["auth"]["permisos"] == "" and en_la_base(ID_O)[4] is None and res["ok"] and Autorizacion.pedidos[-1]["ruta"] == "/oauth/v2/token"
    and "scope" not in Autorizacion.pedidos[-1]["formulario"], (r.text[:200], res))
r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "descripcion": "El banco"}, headers=cab(a_admin))
res = probar_o()
rev("editar otra cosa (la descripción) no toca el token", r.status_code == 200 and res["token"]["estado"] == "reutilizado", res)
antes_de = len(Autorizacion.pedidos)
r = editar(urlToken=f"http://127.0.0.1:{PUERTO_CERRADO}/token")
rev("llevar la dirección del token a OTRO servidor pide escribir otra vez el client id y el secret (si no, se le entregarían)",
    r.status_code == 400 and "otro servidor" in r.json()["detail"] and en_la_base(ID_O)[3] == API + "/oauth/v2/token" and len(Autorizacion.pedidos) == antes_de, r.text)
r = editar(urlToken=f"http://127.0.0.1:{PUERTO_CERRADO}/token", secreto="otro-secret")
rev("…y con el secret solo, también el client id", r.status_code == 400 and "client id" in r.json()["detail"], r.text)
base_o = conector_en_base(ID_O)
r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "urlBase": "https://otro.ejemplo.com/v1"}, headers=cab(a_admin))
rev("llevar la URL base a otro servidor también los pide: allá viajaría el token", r.status_code == 400 and "otro servidor" in r.json()["detail"]
    and "client id y el secret" in r.json()["detail"] and conector_en_base(ID_O) == base_o, r.text)
r = editar(nombre="otro-cliente")
rev("cambiar el client id sin su secret: 400", r.status_code == 400 and "secret" in r.json()["detail"], r.text)
viejo, Autorizacion.secreto = Autorizacion.secreto, "Nuevo-" + secrets.token_hex(10)
r = editar(secreto=Autorizacion.secreto)
res = probar_o()
rev("rotar el secret: se escribe solo él y el client id sigue siendo el de antes", r.status_code == 200 and descifrada(ID_O) == {"id": Autorizacion.cliente, "secreto": Autorizacion.secreto}
    and res["ok"] and res["token"]["estado"] == "nuevo", (r.text[:200], res))
r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {"tipo": "header", "nombre": "X-API-Key"}}, headers=cab(a_admin))
rev("pasar a otra forma de autenticación sin su credencial: 400 (el secret no se reutiliza)", r.status_code == 400 and "credencial" in r.json()["detail"], r.text)
r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": "llave-de-cabecera"}}, headers=cab(a_admin))
rev("…con ella: se borran la dirección del token, los permisos y la credencial anterior", r.status_code == 200 and "urlToken" not in r.json()["auth"] and en_la_base(ID_O)[3:] == (None, None)
    and ID_O not in servicio._tokens._guardados, (r.text[:200], en_la_base(ID_O)))
r = editar()
rev("…y al volver a OAuth2 se piden otra vez el client id y el secret", r.status_code == 400 and "client id y el secret" in r.json()["detail"], r.text)
OAUTH["secreto"] = Autorizacion.secreto
con_auth()
campos = [e["campos"] for e in auditoria.eventos({auditoria.CONNECTOR_UPDATED}) if e.get("conector") == ID_O]
rev("la bitácora dice qué cambió (la autenticación o la credencial), sin valores", ["auth"] in campos and ["credencial"] in campos and ["descripcion"] in campos
    and not any(x in json.dumps(auditoria.eventos({auditoria.CONNECTOR_UPDATED, auditoria.CONNECTOR_CREATED, auditoria.CONNECTOR_TESTED}))
                for x in (viejo, Autorizacion.secreto, Autorizacion.cliente)), campos)
res = servicio.consultar(ORG_A, ID_O, "saldo", {})
rev("el motor de reglas lo consulta igual que a los demás: la respuesta interpretada, con su token", res["ok"] and res["json"] == {"saldo": 1250.5} and res["token"]["estado"] == "reutilizado", res)

titulo("4g · la credencial no sale por un costado")
anotado: list[str] = []


class Oido(logging.Handler):
    def emit(self, registro):
        anotado.append(registro.getMessage())


oido = Oido()
logging.getLogger().addHandler(oido)
res = probar_o("eco", rfc="XAXX010101000")
rev("una API que repite lo que recibió (como httpbin): el token va tapado y lo demás llega igual", res["ok"] and "Bearer ••••" in res["cuerpo"] and '"numero": 12345678' in res["cuerpo"], res)
res = servicio.consultar(ORG_A, ID_O, "eco", {})
rev("…también en lo que recibe el motor de reglas", res["json"]["cabeceras"]["Authorization"] == "Bearer ••••" and res["json"]["numero"] == 12345678, res["json"])
CLARA = "clave+con/signos=" + secrets.token_hex(6)
for tipo, nombre in (("header", "X-API-Key"), ("query", "api_key"), ("basic", "ana")):
    r = c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": {"tipo": tipo, "nombre": nombre, "secreto": CLARA}}, headers=cab(a_admin))
    textos = [json.dumps(probar_o(op, **({"rfc": "XAXX010101000"} if op == "eco" else {})), ensure_ascii=False) for op in ("eco", "con_barra")]
    formas = (CLARA, quote_plus(CLARA), base64.b64encode(f"ana:{CLARA}".encode()).decode())
    rev(f"con la credencial «{tipo}»: ni en la respuesta que la repite ni en la redirección que la lleva", r.status_code == 200 and not any(f in t for f in formas for t in textos)
        and "redirección (307)" in textos[1], textos)
logging.getLogger().removeHandler(oido)
junto = "\n".join(anotado)
rev("el log del servidor anota a qué host se llamó y cómo respondió, sin la dirección completa, ni la credencial, ni el token, ni los parámetros",
    "Conectores: GET a 127.0.0.1 → 200" in junto and not any(x in junto for x in (CLARA, quote_plus(CLARA), Autorizacion.secreto, "XAXX010101000", "/v1/eco", *Autorizacion.vigentes)),
    [x for x in anotado if "Conectores" in x or "/v1/" in x][:6])
c.put(f"/conectores/{ID_O}", json={"tenant": ORG_A, "auth": OAUTH}, headers=cab(a_admin))
probar_o()
habia = ID_O in servicio._tokens._guardados
r = c.delete(f"/conectores/{ID_O}", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("al borrar el conector su token también se olvida", habia and r.status_code == 200 and ID_O not in servicio._tokens._guardados, r.text)
servicio.limite._llamadas.clear()

titulo("5 · descargar la especificación por URL")
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "url": API + "/openapi.json"}, headers=cab(a_admin))
rev("por URL: la descarga, la analiza y devuelve el texto", r.status_code == 200 and r.json()["titulo"] == "Clima de prueba" and json.loads(r.json()["spec"]) == SPEC_31, r.text[:300])
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "url": API + "/docs"}, headers=cab(a_admin))
rev("una URL que devuelve HTML: 422 con el consejo de /openapi.json", r.status_code == 422 and "openapi.json" in r.json()["detail"], r.text)
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "url": "https://10.1.2.3/openapi.json"}, headers=cab(a_admin))
rev("una URL interna: 422 por la guarda", r.status_code == 422 and "interna" in r.json()["detail"], r.text)

titulo("5b · los límites de las llamadas (NEX-657)")


def analizar_url(ruta: str, tenant: str = ORG_A, bearer: str | None = None):
    return c.post("/conectores/analizar", json={"tenant": tenant, "url": API + ruta}, headers=cab(bearer or a_admin))


servicio.limite._llamadas.clear()
r = analizar_url("/salto/3")
rev("al descargar sigue hasta 3 redirecciones", r.status_code == 200 and r.json()["titulo"] == "Clima de prueba", r.text[:200])
r = analizar_url("/salto/4")
rev("…con 4 se detiene y lo dice", r.status_code >= 400 and "redirige demasiadas veces" in r.json()["detail"], r.text)
r = analizar_url("/salto-interno")
rev("…y cada una pasa por la guarda: una que lleva a la red de CSI no se sigue", r.status_code >= 400 and "interna" in r.json()["detail"], r.text)
grande = servicio._pedir(f"{API}/v1/clima-pesado/{servicio.MAX_BYTES_RESPUESTA + 5000}")
justa = servicio._pedir(f"{API}/v1/clima-pesado/{servicio.MAX_BYTES_RESPUESTA}")
rev("una respuesta se lee hasta 1 MB y se marca recortada; la que mide justo 1 MB va completa", servicio.MAX_BYTES_RESPUESTA == 1024 * 1024
    and len(grande["cuerpo"]) == servicio.MAX_BYTES_RESPUESTA and grande["recortado"] and len(justa["cuerpo"]) == servicio.MAX_BYTES_RESPUESTA and not justa["recortado"],
    (len(grande["cuerpo"]), grande["recortado"], justa["recortado"]))
espera, servicio.TIMEOUT_S = servicio.TIMEOUT_S, 0.5
try:
    servicio._pedir(API + "/v1/callada")
    dicho = "contestó"
except servicio.Rechazo as exc:
    dicho = str(exc)
servicio.TIMEOUT_S = espera
rev("a una API que no contesta se le esperan 15 segundos (aquí, medio) y se dice", espera == 15 and "no respondió en 0.5 segundos" in dicho, (espera, dicho))
servicio.TIMEOUT_S = 0.5
t0 = time.monotonic()
try:
    servicio._pedir(API + "/v1/a-gotas")
    dicho = "contestó"
except servicio.Rechazo as exc:
    dicho = str(exc)
tardo = time.monotonic() - t0
servicio.TIMEOUT_S = espera
rev("una que suelta la respuesta a gotas tampoco pasa del tope: cuenta el total, no solo el tiempo sin recibir nada", "tardó más de 0.5 segundos" in dicho and tardo < 1.2, (dicho, round(tardo, 2)))
time.sleep(1.6)  # que la API falsa termine de soltar esa respuesta antes de seguir

servicio.limite._llamadas.clear()
servicio.limite_consultas._llamadas.clear()
LISTA = {"tenant": ORG_A, "operacion": "lista", "parametros": {}}
recibidas.clear()
codigos = [analizar_url("/openapi.json").status_code for _ in range(10)] + [
    c.post(f"/conectores/{ID}/probar", json=LISTA, headers=cab(a_admin)).status_code for _ in range(20)]
rev("30 llamadas en un minuto, entre descargas y pruebas, salen", codigos == [200] * 30 and len(recibidas) == 30, (codigos, len(recibidas)))
r, r2 = c.post(f"/conectores/{ID}/probar", json=LISTA, headers=cab(a_admin)), analizar_url("/openapi.json")
rev("…la siguiente, de cualquiera de las dos, ya no sale: 429 y lo dice", r.status_code == r2.status_code == 429 and "último minuto" in r.json()["detail"] and len(recibidas) == 30, (r.text, r2.text))
rev("…otra organización no se queda sin las suyas", analizar_url("/openapi.json", ORG_B, b_admin).status_code == 200)
rev("…ni los procesos, que tienen su propio tope de 120", servicio.CONSULTAS_POR_MINUTO == 120 and c.post(f"/conectores/{ID}/consultar", json=LISTA, headers=cab(a_admin)).status_code == 200)
servicio.limite_consultas._llamadas[ORG_A] = deque([time.monotonic()] * 119)
codigos = [c.post(f"/conectores/{ID}/consultar", json=LISTA, headers=cab(a_admin)).status_code for _ in range(2)]
rev("…la consulta 120 sale y la 121 no", codigos == [200, 429], codigos)
servicio.limite._llamadas.clear()
servicio.limite_consultas._llamadas.clear()

titulo("6 · permisos y aislamiento")
r = c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_viewer))
rev("un Viewer: 403", r.status_code == 403, r.text)
r = c.get(f"/conectores/{ID}", params={"tenant": ORG_B}, headers=cab(b_admin))
rev("otra organización pidiendo el conector con SU tenant: 404 igual que uno que no existe", r.status_code == 404 and r.json()["detail"] == "Ese conector no existe.", r.text)
r = c.get(f"/conectores/{ID}", params={"tenant": ORG_A}, headers=cab(b_admin))
rev("otra organización pidiendo con el tenant ajeno: 403", r.status_code == 403, r.text)
r = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_B, "operacion": "lista", "parametros": {}}, headers=cab(b_admin))
r2 = c.delete(f"/conectores/{ID}", params={"tenant": ORG_B}, headers=cab(b_admin))
rev("…ni probarlo ni borrarlo (404)", r.status_code == 404 and r2.status_code == 404, (r.text, r2.text))
cruzados = [e for e in auditoria.eventos({auditoria.CROSS_TENANT_ACCESS}) if e.get("recurso") == "conector"]
rev("…y el intento quedó anotado como CROSS_TENANT_ACCESS", len(cruzados) >= 1, cruzados[-1:] if cruzados else None)

titulo("7 · bitácora y borrado")
r = c.delete(f"/conectores/{ID}", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("borrar: 200 y ya no está", r.status_code == 200 and c.get(f"/conectores/{ID}", params={"tenant": ORG_A}, headers=cab(a_admin)).status_code == 404, r.text)
eventos = auditoria.eventos({auditoria.CONNECTOR_CREATED, auditoria.CONNECTOR_UPDATED, auditoria.CONNECTOR_DELETED, auditoria.CONNECTOR_TESTED})
acciones = {e["accion"] for e in eventos}
rev("la bitácora tiene alta, edición, prueba y borrado", acciones == {"CONNECTOR_CREATED", "CONNECTOR_UPDATED", "CONNECTOR_DELETED", "CONNECTOR_TESTED"}, acciones)
editado = [e for e in eventos if e["accion"] == "CONNECTOR_UPDATED" and "credencial" in (e.get("campos") or [])]
rev("una edición con credencial nueva dice «credencial», sin su valor", editado and SECRETO not in json.dumps(eventos), editado[:1])

titulo("8 · lo que ve Nexus Monitor: qué conectores tiene cada organización y cómo les va")
sql = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor()
ORG_C, _ = crear_organizacion(bearer_super, "Gama", "gala@ejemplo.com", "Rumbo-Sereno-Gris-49!")
SECRETO_B = "clave-" + secrets.token_hex(8)
EN_LA_RUTA = "bot" + secrets.token_hex(10)  # hay APIs que llevan la credencial en la ruta
RFC = "XAXX010101000"


def alta_b(nombre: str, **cambio) -> str:
    r = c.post("/conectores/", json={"tenant": ORG_B, "nombre": nombre, "spec": SPEC, "operaciones": ["clima_de_ciudad", "lista", "no_existe"], **cambio}, headers=cab(b_admin))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def llamar_b(identificador: str, operacion: str, como: str = "consultar", **parametros):
    return c.post(f"/conectores/{identificador}/{como}", json={"tenant": ORG_B, "operacion": operacion, "parametros": parametros}, headers=cab(b_admin))


def anotadas(identificador: str) -> list[tuple]:
    return [tuple(f) for f in sql.execute("SELECT origin, outcome, httpStatus, operation FROM nexus.connectorCalls WHERE connectorPublicId = ? ORDER BY callId", identificador)]


def monitor() -> dict:
    r = c.get("/monitor-conectores/", headers=cab())
    assert r.status_code == 200, r.text
    return {**r.json(), "texto": r.text}


def de_b(p: dict) -> dict[str, dict]:
    return {x["nombre"]: x for o in p["organizaciones"] if o["guid"] == ORG_B for x in o["conectores"]}


SALDOS = alta_b("Saldos", auth={"tipo": "header", "nombre": "X-Llave-Rara", "secreto": SECRETO_B})
AVISOS = alta_b("Avisos", urlBase=f"{API}/{EN_LA_RUTA}")
INTERNO = alta_b("Interno", urlBase="https://172.10.30.15/api")
BANCO = alta_b("Banco", spec=json.dumps(SPEC_OAUTH), operaciones=["saldo"], auth={**OAUTH, "secreto": "este-no-es-el-secret"})
alta_b("Sin usar")
llamar_b(SALDOS, "lista", "probar")
llamar_b(SALDOS, "no_existe", "probar")
llamar_b(SALDOS, "clima_de_ciudad", "probar")
llamar_b(SALDOS, "borrar", "probar")
rev("una prueba que contestó y una con 404 dejan su renglón; sin el parámetro obligatorio o con una operación no expuesta no se llamó a nadie y no hay",
    anotadas(SALDOS) == [("prueba", "ok", 200, "lista"), ("prueba", "error", 404, "no_existe")], anotadas(SALDOS))
[llamar_b(SALDOS, "clima_de_ciudad", ciudad=RFC) for _ in range(3)]
rev("lo que consulta el motor de reglas queda como «proceso»", anotadas(SALDOS)[2:] == [("proceso", "ok", 200, "clima_de_ciudad")] * 3, anotadas(SALDOS))
servicio.limite_consultas._llamadas[ORG_B] = deque([time.monotonic()] * servicio.CONSULTAS_POR_MINUTO)
r = llamar_b(SALDOS, "lista")
rev("la que frena el tope por minuto tampoco es una llamada", r.status_code == 429 and len(anotadas(SALDOS)) == 5, r.text)
servicio.limite_consultas._llamadas.clear()
llamar_b(AVISOS, "lista")
llamar_b(INTERNO, "lista")
llamar_b(BANCO, "saldo")
rev("una dirección a la que no se le puede hablar es «sin respuesta» y un token que no se consigue, «sin token»: sin código",
    anotadas(INTERNO) == [("proceso", "sin_respuesta", None, "lista")] and anotadas(BANCO) == [("proceso", "sin_token", None, "saldo")], (anotadas(INTERNO), anotadas(BANCO)))
buena, config.WEBHOOKS_CLAVE_CIFRADO = config.WEBHOOKS_CLAVE_CIFRADO, Fernet.generate_key().decode()
r = llamar_b(SALDOS, "lista")
config.WEBHOOKS_CLAVE_CIFRADO = buena
rev("si el servidor ya no puede descifrar la credencial, también queda (la llamada no salió, pero el conector no sirve)",
    r.status_code == 503 and anotadas(SALDOS)[5:] == [("proceso", "sin_credencial", None, "lista")], (r.text, anotadas(SALDOS)))
buenas, conectores_uso.tablas = conectores_uso.tablas, SimpleNamespace()
r = llamar_b(SALDOS, "lista")
conectores_uso.tablas = buenas
rev("si no se puede anotar, la llamada sale igual", r.status_code == 200 and r.json()["ok"] and len(anotadas(SALDOS)) == 6, r.text)
columnas = {f[0] for f in sql.execute("SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('nexus.connectorCalls')")}
rev("el renglón no tiene dónde guardar los parámetros, la dirección ni la respuesta",
    columnas == {"callId", "tenant", "connectorPublicId", "connectorName", "operation", "origin", "outcome", "httpStatus", "durationMs", "createdAt"}, columnas)
for que, valores in (("un «ok» sin código", ("prueba", "ok", None, None)), ("un origen inventado", ("otro", "ok", 200, 5)), ("«sin respuesta» con código", ("prueba", "sin_respuesta", 200, 5))):
    try:
        sql.execute("INSERT INTO nexus.connectorCalls (tenant, connectorPublicId, connectorName, operation, origin, outcome, httpStatus, durationMs) "
                    "VALUES (?, ?, 'x', 'x', ?, ?, ?, ?)", ORG_B, SALDOS, *valores)
        rev(f"la base rechaza {que}", False, "pasó")
    except pyodbc.IntegrityError:
        rev(f"la base rechaza {que}", True)

p = monitor()
b = de_b(p)
rev("Monitor: cada organización con sus conectores, también el que nadie ha usado; la que no tiene ninguno no sale",
    sorted(b) == ["Avisos", "Banco", "Interno", "Saldos", "Sin usar"] and [o["nombre"] for o in p["organizaciones"] if o["guid"] == ORG_B] == ["Beta"]
    and ORG_C not in {o["guid"] for o in p["organizaciones"]}, p["texto"][:500])
x = b["Saldos"]
rev("…de «Saldos»: 6 llamadas y 2 fallidas, de dónde vinieron y por qué fallaron",
    x["en7"] == x["en30"] == {"llamadas": 6, "fallidas": 2} and x["porOrigen"] == {"prueba": 2, "proceso": 4, "busqueda": 0}
    and sorted(map(lambda f: (f["motivo"], f["estatus"], f["veces"]), x["fallas"]), key=str) == [("error", 404, 1), ("sin_credencial", None, 1)]
    and isinstance(x["msPromedio"], int) and x["ultimaEn"] and x["borrado"] is False, x)
rev("…a qué servidor le habla, con qué tipo de autenticación y cuántas operaciones expone",
    (x["servidor"], x["autenticacion"], x["operaciones"]) == (API.removeprefix("http://"), "header", 3) and b["Banco"]["autenticacion"] == "oauth2" and b["Banco"]["operaciones"] == 1, x)
rev("…«Sin usar» en ceros, sin fecha ni promedio", b["Sin usar"]["en30"] == {"llamadas": 0, "fallidas": 0} and b["Sin usar"]["ultimaEn"] is None and b["Sin usar"]["msPromedio"] is None, b["Sin usar"])
suma = {k: sum(v["en30"][k] for v in b.values()) for k in ("llamadas", "fallidas")}
org = next(o for o in p["organizaciones"] if o["guid"] == ORG_B)
todas = sql.execute("SELECT COUNT(*), SUM(CASE WHEN outcome <> 'ok' THEN 1 ELSE 0 END) FROM nexus.connectorCalls").fetchone()
rev("…las sumas de la organización y los totales cuadran con la bitácora", org["en30"] == suma == {"llamadas": 9, "fallidas": 5} and p["totales"]["en30"] == {"llamadas": todas[0], "fallidas": todas[1]}
    and p["totales"]["conectores"] == sql.execute("SELECT COUNT(*) FROM nexus.connectors").fetchone()[0] and p["totales"]["organizaciones"] == len(p["organizaciones"]), (org["en30"], suma, p["totales"], tuple(todas)))
rev("…nunca la credencial (ni la que va en la ruta de la URL base), ni el client id, ni el nombre de la cabecera, ni un parámetro",
    not any(t in p["texto"] for t in (SECRETO_B, EN_LA_RUTA, Autorizacion.cliente, "X-Llave-Rara", "este-no-es-el-secret", RFC)), p["texto"][:300])
rev("…y desde cuándo se cuenta: el día en que esta base recibió la 0037",
    p["cuentaDesde"] == sql.execute("SELECT aplicadaEn FROM nexus.schemaMigrations WHERE version = 37").fetchone()[0].strftime("%Y-%m-%dT%H:%M:%SZ"), p["cuentaDesde"])
sql.execute("UPDATE nexus.connectorCalls SET createdAt = DATEADD(day, -8, createdAt) WHERE connectorPublicId = ? AND origin = 'proceso' AND outcome = 'ok'", SALDOS)
x = de_b(monitor())["Saldos"]
rev("las de hace 8 días cuentan en los 30 pero no en los 7", x["en7"] == {"llamadas": 3, "fallidas": 2} and x["en30"] == {"llamadas": 6, "fallidas": 2}, x)
sql.execute("UPDATE nexus.connectorCalls SET createdAt = DATEADD(day, -31, createdAt) WHERE connectorPublicId = ? AND outcome = 'error'", SALDOS)
x = de_b(monitor())["Saldos"]
rev("…y las de hace 31, en ninguno", x["en7"] == {"llamadas": 2, "fallidas": 1} and x["en30"] == {"llamadas": 5, "fallidas": 1} and [f["motivo"] for f in x["fallas"]] == ["sin_credencial"], x)
c.put(f"/conectores/{AVISOS}", json={"tenant": ORG_B, "nombre": "Avisos nuevos"}, headers=cab(b_admin))
llamar_b(AVISOS, "lista")
rev("uno renombrado sale con su nombre de ahora y todas sus llamadas", de_b(monitor()).get("Avisos nuevos", {}).get("en30") == {"llamadas": 2, "fallidas": 2}, sorted(de_b(monitor())))
c.delete(f"/conectores/{AVISOS}", params={"tenant": ORG_B}, headers=cab(b_admin))
p = monitor()
x = de_b(p).get("Avisos nuevos", {})
rev("uno borrado sigue saliendo mientras tenga llamadas en los 30 días, marcado y con el último nombre que tuvo; ya no cuenta como conector",
    x.get("borrado") is True and x["en30"] == {"llamadas": 2, "fallidas": 2} and x["servidor"] is None and x["operaciones"] is None
    and p["totales"]["conectores"] == sql.execute("SELECT COUNT(*) FROM nexus.connectors").fetchone()[0], x)
sql.execute("UPDATE nexus.connectorCalls SET createdAt = DATEADD(day, -31, createdAt) WHERE connectorPublicId = ?", AVISOS)
rev("…y después ya no", "Avisos nuevos" not in de_b(monitor()))
rev("sin la llave de servicio: 401", c.get("/monitor-conectores/").status_code == 401)

servidor.shutdown()
print("\n" + ("TODO EN VERDE" if not fallos else f"{fallos} FALLA(S)"))
sys.exit(1 if fallos else 0)

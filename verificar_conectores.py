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
  de un conector ya borrado; y nunca la credencial, ni siquiera si va en la ruta de la URL base;
- las operaciones POST como consulta (NEX-680, secciones 9 a 9d): cómo se lee su cuerpo de la especificación (JSON con sus datos anidados, multipart,
  formulario, el archivo tal cual o en base64; Swagger 2), que solo se exponen las que autoriza quien administra (y queda en la bitácora), lo que recibe
  la API al probarlas, que desde un proceso el archivo es un documento de la organización que lee el servidor, y que la Búsqueda no las usa;
- la credencial con fecha de vencimiento (NEX-679, sección 10): los tres estados, el aviso a quien administra 3 días antes, que vencida no se llama a
  la API y se marca (`credencialVencida`), lo mismo si el token no se renueva o la API contesta 401, y que su valor no sale por ningún lado;
- «Token Bearer» (NEX-686, sección 11): se guarda solo el token, venga como venga pegado, y la API recibe UNA cabecera «Authorization: Bearer <token>» al
  probar, desde un proceso, en una POST y desde la Búsqueda; sin token no se guarda; vacío al editar conserva el guardado; y un conector que ya mandaba
  el suyo con «una cabecera» sigue igual;
- un servidor interno autorizado (NEX-687, sección 12): la lista solo lo deja pasar la guarda de red. Se le sigue pidiendo https y un certificado a su
  nombre, al probar no se sigue su redirección, al descargar se siguen hasta 3 y cada una pasa por la guarda, y tiene los mismos topes de tamaño, de
  espera y de llamadas por minuto. Para alcanzarlo, la prueba hace de red interna: ver `_red_interna`.
"""

import base64
import ipaddress
import json
import logging
import os
import re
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


def partes_de(tipo: str, bruto: bytes) -> list[dict]:
    """Las partes de un multipart, leídas a mano para no tocar un solo byte del archivo: `[{campo, archivo, tipo, contenido}]`."""
    limite = re.search(r'boundary="?([^";]+)"?', tipo).group(1).encode()
    salida = []
    for trozo in bruto.split(b"--" + limite)[1:-1]:
        cabecera, _, contenido = trozo.removeprefix(b"\r\n").partition(b"\r\n\r\n")
        texto = cabecera.decode("utf-8")
        de = lambda patron: (m.group(1) if (m := re.search(patron, texto)) else None)  # noqa: E731
        salida.append({"campo": de(r'(?<![a-z])name="([^"]*)"'), "archivo": de(r'filename="([^"]*)"'), "tipo": de(r"(?im)^content-type:\s*(.+?)\s*$"),
                       "contenido": contenido.removesuffix(b"\r\n")})
    return salida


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

    def _a_la_documentacion(self, ruta: str) -> bool:
        """Como ART Hub (2026-12-28): a quien dice que acepta texto no le contesta la operación, lo manda a la página que la documenta. Toda esta API se porta
        así: si el servidor volviera a pedir `text/plain`, fallarían todas las llamadas."""
        if not ruta.startswith("/v1/") or "text/plain" not in (self.headers.get("accept") or ""):
            return False
        self.send_response(307)
        self.send_header("Location", f"{API}{ruta}.md")
        self.end_headers()
        return True

    def do_POST(self):  # noqa: N802
        partes = urlsplit(self.path)
        bruto = self.rfile.read(int(self.headers.get("content-length") or 0))
        if partes.path.startswith("/v1/"):  # una operación POST de la API (NEX-680); lo demás es el servidor de autorización
            self._operacion_post(partes, bruto)
            return
        crudo = bruto.decode()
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

    def _operacion_post(self, partes, bruto: bytes):
        """Una operación POST: anota lo que recibió (método, ruta, consulta, cabeceras y el cuerpo, ya leído según su tipo) y contesta."""
        cabeceras = {k.lower(): v for k, v in self.headers.items()}
        tipo = cabeceras.get("content-type", "")
        recibido = {"metodo": "POST", "ruta": partes.path, "consulta": parse_qs(partes.query), "cabeceras": cabeceras, "tipo": tipo.split(";")[0].strip(), "bruto": bruto,
                    "autorizaciones": self.headers.get_all("authorization") or []}
        if recibido["tipo"] == "application/json":
            recibido["json"] = json.loads(bruto.decode("utf-8"))
        elif recibido["tipo"] == "application/x-www-form-urlencoded":
            recibido["formulario"] = parse_qs(bruto.decode("utf-8"), keep_blank_values=True)
        elif recibido["tipo"] == "multipart/form-data":
            recibido["partes"] = partes_de(tipo, bruto)
        recibidas.append(recibido)
        if self._a_la_documentacion(partes.path):
            return
        if partes.path == "/v1/mover":  # como /v1/saldo: solo con un token vigente
            portador = (self.headers.get("authorization") or "").removeprefix("Bearer ")
            self._json(200, {"movido": recibido.get("json")}) if portador in Autorizacion.vigentes else self._json(401, {"error": "invalid_token"})
        elif partes.path == "/v1/eco-post":
            self._json(200, {"cabeceras": dict(self.headers.items()), "bytes": len(bruto), "numero": 5})
        elif partes.path.startswith("/v1/expedientes/"):
            archivo = next((p for p in recibido.get("partes", []) if p["archivo"] is not None), None)
            self._json(201, {"recibido": True, "nombre": archivo and archivo["archivo"], "bytes": archivo and len(archivo["contenido"])})
        elif partes.path in ("/v1/validar", "/v1/formulario", "/v1/crudo", "/v1/en-base64", "/v1/crear"):
            self._json(200, {"valido": True, "folio": "F-1", "bytes": len(bruto)})
        else:
            self._json(404, {"error": "?"})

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
        recibidas.append({"ruta": partes.path, "consulta": parse_qs(partes.query), "cabeceras": {k.lower(): v for k, v in self.headers.items()},
                          "autorizaciones": self.headers.get_all("authorization") or []})  # todas: una cabecera repetida no se ve en `cabeceras`
        if self._a_la_documentacion(partes.path):
            return
        if partes.path == "/v1/saldo":
            portador = (self.headers.get("authorization") or "").removeprefix("Bearer ")
            self._json(200, {"saldo": 1250.5}) if portador in Autorizacion.vigentes else self._json(401, {"error": "invalid_token"})
            return
        if partes.path == "/v1/rechaza":
            self._json(401, {"error": "insufficient_scope"})
            return
        if partes.path == "/v1/eco":  # como httpbin o postman-echo: repite lo que recibió
            self._json(200, {"cabeceras": dict(self.headers.items()), "url": API + self.path, "numero": 12345678,
                             "portador": (self.headers.get("authorization") or "").partition(" ")[2]})  # y la credencial sin su esquema, como httpbin en /bearer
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
        elif partes.path == "/v1/validar":
            self._json(200, {"valido": True})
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
rev("OpenAPI 3.1: título, versión, URL base de `servers`, las GET y, después de todas ellas, la POST (1 ignorada: delete)",
    a["titulo"] == "Clima de prueba" and a["version"] == "OpenAPI 3.1.0" and a["urlBaseSugerida"] == API + "/v1" and a["ignoradas"] == 1
    and [o["id"] for o in a["operaciones"]] == ["clima_de_ciudad", "lista", "lista_2", "no_existe", "get_mudado", "no_se_expone"]
    and [o["metodo"] for o in a["operaciones"]] == ["GET"] * 5 + ["POST"] and ops["no_se_expone"]["cuerpo"] is None and "cuerpo" not in ops["lista"], json.dumps(a)[:600])
p = {x["nombre"]: x for x in ops["clima_de_ciudad"]["parametros"]}
rev("parámetro de ruta por $ref al esquema: obligatorio, con su ejemplo", p["ciudad"]["en"] == "path" and p["ciudad"]["requerido"] and p["ciudad"]["ejemplo"] == "Mexicali", p.get("ciudad"))
rev("parámetro por $ref con anyOf [X, null]: tipo, enum y valor por omisión", p["unidades"]["tipo"] == "string" and p["unidades"]["enum"] == ["c", "f"] and p["unidades"]["porDefecto"] == "c" and not p["unidades"]["requerido"], p.get("unidades"))
rev("una cabecera con su ejemplo; la cabecera Host de la especificación se descarta", p["X-Idioma"]["en"] == "header" and p["X-Idioma"]["ejemplo"] == "es" and "Host" not in p, list(p))
l1, l2 = ops["lista"]["parametros"][0], ops["lista_2"]["parametros"][0]
rev("arreglos: repetido por omisión (form, explode) y con comas si explode es false; ejemplo de items como lista",
    l1["lista"] and l1["separador"] is None and l1["ejemplo"] == [7] and l2["separador"] == ",", (l1, l2))
# NEX-680 (QA, 2026-12-28, con la de Macro Art): sin `operationId`, el id sale de la ruta y se recorta; dos rutas largas que solo cambian al final se quedaban con el
# mismo, porque el sufijo que las distinguía también se recortaba. Con ids repetidos la ventana se quedaba en «Analizando…».
LARGA = "/III_2_MX/InformacionLaboral/VerificacionDeEmpleo/GetEmploymentVerificationsInquiryId"
largas = servicio.analizar_spec(json.dumps({"openapi": "3.0.1", "info": {"title": "Rutas largas"}, "paths": {
    **{LARGA + fin: {"get": {"summary": fin or "IMSS"}} for fin in ("", "ISSSTE", "ISSSTEDetalle")}, LARGA + "Alta": {"post": {"summary": "Alta"}}, "/corta": {"get": {}}}}))["operaciones"]
ids = [o["id"] for o in largas]
rev("rutas largas sin operationId: cada operación con su id, de 64 letras o menos, y la primera conserva el que tenía",
    len(set(ids)) == len(ids) == 5 and max(map(len, ids)) == 64 and ids[0] == servicio._id_de_operacion(None, LARGA) and ids[1].endswith("_2") and ids[2].endswith("_3"), ids)
rev("…y cada id lleva a su propia ruta", [o["ruta"] for o in largas] == [LARGA, LARGA + "ISSSTE", LARGA + "ISSSTEDetalle", "/corta", LARGA + "Alta"], largas)
rep = [o["id"] for o in servicio.analizar_spec(json.dumps({"openapi": "3.0.1", "paths": {f"/{i}": {"get": {"operationId": n}} for i, n in enumerate(("a", "a", "a_2", "a"))}}))["operaciones"]]
rev("un operationId repetido no toma el id que otra operación ya trae: a, a_3, a_2, a_4", rep == ["a", "a_3", "a_2", "a_4"], rep)
y = servicio.analizar_spec(SPEC_YAML)
rev("OpenAPI 3.0 en YAML; una fecha sin comillas como ejemplo queda como texto", y["titulo"] == "Clima YAML" and y["operaciones"][0]["parametros"][0]["ejemplo"] == "2024-01-01", y)
s2 = servicio.analizar_spec(json.dumps(SWAGGER_2))
rev("Swagger 2: URL base de host+basePath, arreglo con collectionFormat pipes y x-example",
    s2["urlBaseSugerida"] == "https://api.ejemplo.com/v2" and s2["operaciones"][0]["parametros"][0]["separador"] == "|" and s2["operaciones"][0]["parametros"][0]["ejemplo"] == "a", s2)
for texto, motivo in (
    ("", "vacía"),
    ('{"openapi": "3.0.0"}', "paths"),
    ('{"paths": {"/a": {"get": {}}}}', "versión"),
    ('{"openapi": "3.0.0", "paths": {"/a": {"delete": {}}}}', "GET"),
    ('{"openapi": "3.0.0", "paths": {"/a": {"post": {"requestBody": {"content": {"application/xml": {"schema": {"type": "object"}}}}}}}}', "POST con un cuerpo"),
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
rev("analizar por la ruta: 200 con las operaciones (5 GET y 1 POST)", r.status_code == 200 and len(r.json()["operaciones"]) == 6, r.text[:300])
r = c.post("/conectores/analizar", json={"tenant": ORG_A, "spec": "{}"}, headers=cab(a_admin))
rev("analizar algo que no es OpenAPI: 400 con el motivo", r.status_code == 400 and "paths" in r.json()["detail"], r.text)

alta = {"tenant": ORG_A, "nombre": "Clima", "descripcion": "El clima por ciudad", "spec": SPEC, "operaciones": ["clima_de_ciudad", "lista", "lista_2", "no_existe", "get_mudado"],
        "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO}}
r = c.post("/conectores/", json=alta, headers=cab(a_admin))
cuerpo = r.json() if r.status_code == 201 else {}
ID = cuerpo.get("id", "")
rev("alta con credencial: 201, URL base de la especificación, la credencial solo como «configurada»",
    r.status_code == 201 and cuerpo["urlBase"] == API + "/v1" and cuerpo["auth"] == {"tipo": "header", "nombre": "X-API-Key", "configurada": True, "vencimiento": None}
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
rev("…y la pide en JSON, sin decir que acepta texto (hay APIs que con eso mandan a su documentación)",
    ult["cabeceras"].get("accept") == servicio.ACCEPT and "application/json" in servicio.ACCEPT and "text/plain" not in servicio.ACCEPT, ult["cabeceras"].get("accept"))
servicio.ACCEPT, _de_hoy = "application/json, application/yaml, text/yaml, text/plain;q=0.8, */*;q=0.5", servicio.ACCEPT  # la que se mandaba antes
r2 = c.post(f"/conectores/{ID}/probar", json={"tenant": ORG_A, "operacion": "clima_de_ciudad", "parametros": {"ciudad": "x"}}, headers=cab(a_admin))
servicio.ACCEPT = _de_hoy
rev("(con la de antes, la API de prueba contesta como ART Hub: 307 a su documentación)", r2.json()["estatus"] == 307 and "/v1/clima/x.md" in r2.json()["error"], r2.text[:300])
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
    r.status_code == 201 and r.json()["auth"] == {"tipo": "oauth2", "nombre": "", "configurada": True, "urlToken": API + "/oauth/token", "permisos": "leer escribir", "vencimiento": None}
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
rev("…y la pide en JSON o en YAML, también sin decir que acepta texto", recibidas[-1]["ruta"] == "/openapi.json" and recibidas[-1]["cabeceras"].get("accept") == servicio.ACCEPT_SPEC
    and "application/yaml" in servicio.ACCEPT_SPEC and "text/plain" not in servicio.ACCEPT_SPEC, recibidas[-1]["cabeceras"].get("accept"))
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

# ── [9] Operaciones POST como consulta autorizada (NEX-680) ─────────────────
titulo("9 · operaciones POST: leerlas de la especificación (NEX-680)")
SPEC_POST = {
    "openapi": "3.0.3",
    "info": {"title": "Validaciones"},
    "servers": [{"url": API + "/v1"}],
    "components": {"schemas": {
        "Domicilio": {"type": "object", "required": ["cp"], "properties": {"cp": {"type": "string"}, "estado": {"type": "string"}}},
        "Validacion": {"type": "object", "required": ["rfc", "monto"], "properties": {
            "rfc": {"type": "string", "example": "XAXX010101000"},
            "monto": {"type": "number"},
            "vigente": {"type": "boolean"},
            "anios": {"type": "integer"},
            "etiquetas": {"type": "array", "items": {"type": "string"}},
            "domicilio": {"$ref": "#/components/schemas/Domicilio"},
            "extras": {"type": "object"},
            "folio": {"type": "string", "readOnly": True},
        }},
    }},
    "paths": {
        "/validar": {
            "get": {"operationId": "validar", "responses": {"200": {"content": {"application/json": {"schema": {"properties": {"valido": {"type": "boolean"}}}}}}}},
            "post": {
                "operationId": "validar", "summary": "Validar un RFC",
                "parameters": [{"name": "rfc", "in": "query", "schema": {"type": "string"}}, {"name": "X-Canal", "in": "header", "schema": {"type": "string"}},
                               {"name": "Content-Type", "in": "header", "schema": {"type": "string"}}],
                "requestBody": {"required": True, "content": {"application/xml": {"schema": {"type": "object"}}, "application/json": {"schema": {"$ref": "#/components/schemas/Validacion"}}}},
            },
        },
        "/expedientes/{id}/documentos": {"post": {
            "operationId": "subir_documento", "summary": "Subir un documento",
            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
            "requestBody": {"content": {"multipart/form-data": {"schema": {"type": "object", "required": ["archivo"], "properties": {
                "archivo": {"type": "string", "format": "binary"}, "tipo": {"type": "string"}, "etiquetas": {"type": "array", "items": {"type": "string"}}}}}}},
        }},
        "/formulario": {"post": {"operationId": "formulario", "requestBody": {"content": {"application/x-www-form-urlencoded": {"schema": {
            "type": "object", "required": ["curp"], "properties": {"curp": {"type": "string"}, "ids": {"type": "array", "items": {"type": "integer"}}}}}}}}},
        "/crudo": {"post": {"operationId": "crudo", "requestBody": {"required": True, "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}}}}},
        "/en-base64": {"post": {"operationId": "en_base64", "requestBody": {"content": {"application/json": {"schema": {
            "type": "object", "required": ["documento"], "properties": {"documento": {"type": "string", "format": "byte"}, "nombre": {"type": "string"}}}}}}}},
        "/eco-post": {"post": {"operationId": "eco_post"}},
        "/mover": {"post": {"operationId": "mover", "requestBody": {"content": {"application/json": {"schema": {"type": "object", "required": ["monto"], "properties": {"monto": {"type": "number"}}}}}}}},
        "/solo-xml": {"post": {"operationId": "solo_xml", "requestBody": {"content": {"application/xml": {"schema": {"type": "object"}}}}}},
        "/reemplazar": {"put": {"operationId": "reemplazar"}},
    },
}
TODAS_P = ["validar", "validar_2", "subir_documento", "formulario", "crudo", "en_base64", "eco_post", "mover"]
ap = servicio.analizar_spec(json.dumps(SPEC_POST))
pops = {o["id"]: o for o in ap["operaciones"]}
rev("las POST van después de las GET, y una GET y una POST con el mismo operationId no se pisan (la GET conserva el suyo); un cuerpo solo en XML y un PUT se ignoran",
    [o["id"] for o in ap["operaciones"]] == TODAS_P and ap["ignoradas"] == 2 and pops["validar"]["metodo"] == "GET" and pops["validar_2"]["metodo"] == "POST",
    ([o["id"] for o in ap["operaciones"]], ap["ignoradas"]))
rev("de cada POST, con qué forma se manda su cuerpo (si declara varias, la que se sabe mandar)",
    {i: (o.get("cuerpo"), o.get("tipoDeCuerpo")) for i, o in pops.items() if o["metodo"] == "POST"} == {
        "validar_2": ("json", "application/json"), "subir_documento": ("multipart", "multipart/form-data"), "formulario": ("formulario", "application/x-www-form-urlencoded"),
        "crudo": ("archivo", "application/pdf"), "en_base64": ("json", "application/json"), "eco_post": (None, None), "mover": ("json", "application/json")},
    {i: (o.get("cuerpo"), o.get("tipoDeCuerpo")) for i, o in pops.items()})
v = {x["nombre"]: x for x in pops["validar_2"]["parametros"]}
rev("un cuerpo JSON se abre en sus datos, también los anidados; lo de solo lectura no se pide; el que se llama igual que uno de la consulta se distingue",
    list(v) == ["rfc", "X-Canal", "Content-Type", "cuerpo.rfc", "monto", "vigente", "anios", "etiquetas", "domicilio.cp", "domicilio.estado", "extras"]
    and v["rfc"]["en"] == "query" and v["cuerpo.rfc"]["en"] == "body" and v["cuerpo.rfc"]["llave"] == ["rfc"] and v["cuerpo.rfc"]["ejemplo"] == "XAXX010101000", list(v))
rev("…cada dato con su tipo, si es obligatorio, si es una lista o si se escribe como JSON",
    (v["cuerpo.rfc"]["requerido"], v["monto"]["requerido"], v["vigente"]["requerido"]) == (True, True, False)
    and (v["monto"]["tipo"], v["vigente"]["tipo"], v["anios"]["tipo"]) == ("number", "boolean", "integer") and v["etiquetas"]["lista"] and v["etiquetas"]["tipo"] == "string"
    and v["domicilio.cp"]["llave"] == ["domicilio", "cp"] and not v["domicilio.cp"]["requerido"] and v["extras"].get("json") is True and "json" not in v["monto"], v)
m = {x["nombre"]: x for x in pops["subir_documento"]["parametros"]}
rev("un multipart: el parámetro de la ruta y sus campos; el archivo se reconoce (binario) y es obligatorio",
    list(m) == ["id", "archivo", "tipo", "etiquetas"] and m["id"]["en"] == "path" and m["archivo"].get("archivo") == "binario" and m["archivo"]["requerido"]
    and "archivo" not in m["tipo"] and m["etiquetas"]["lista"], m)
rev("un cuerpo que es el archivo tal cual: un solo parámetro, obligatorio; y un archivo dentro de un JSON va en base64",
    [(x["nombre"], x.get("archivo"), x["requerido"], x["llave"]) for x in pops["crudo"]["parametros"]] == [("archivo", "binario", True, [])]
    and [(x["nombre"], x.get("archivo"), x["requerido"]) for x in pops["en_base64"]["parametros"]] == [("documento", "base64", True), ("nombre", None, False)],
    (pops["crudo"]["parametros"], pops["en_base64"]["parametros"]))
SWAGGER_POST = {
    "swagger": "2.0", "info": {"title": "Viejo con POST"}, "host": "api.ejemplo.com", "basePath": "/v2", "schemes": ["https"],
    "paths": {
        "/subir": {"post": {"operationId": "subir", "consumes": ["multipart/form-data"], "parameters": [
            {"name": "archivo", "in": "formData", "type": "file", "required": True, "description": "El <b>PDF</b>"},
            {"name": "nota", "in": "formData", "type": "string", "x-example": "hola"}]}},
        "/crear": {"post": {"operationId": "crear", "parameters": [{"name": "datos", "in": "body", "required": True, "schema": {
            "type": "object", "required": ["nombre"], "properties": {"nombre": {"type": "string"}, "edad": {"type": "integer"}}}}]}},
        "/forma": {"post": {"operationId": "forma", "parameters": [{"name": "a", "in": "formData", "type": "string"}]}},
        "/xml": {"post": {"operationId": "xml", "consumes": ["application/xml"], "parameters": [{"name": "datos", "in": "body", "schema": {"type": "object"}}]}},
    },
}
s2p = servicio.analizar_spec(json.dumps(SWAGGER_POST))
s2 = {o["id"]: o for o in s2p["operaciones"]}
rev("Swagger 2: `formData` con un archivo es multipart, sin archivo es un formulario, e `in: body` es un JSON; lo que solo se manda en XML se ignora",
    {i: o["cuerpo"] for i, o in s2.items()} == {"subir": "multipart", "crear": "json", "forma": "formulario"} and s2p["ignoradas"] == 1
    and [(x["nombre"], x.get("archivo"), x["requerido"], x["descripcion"], x["ejemplo"]) for x in s2["subir"]["parametros"]] == [("archivo", "binario", True, "El PDF", None), ("nota", None, False, "", "hola")]
    and [(x["nombre"], x["tipo"], x["requerido"]) for x in s2["crear"]["parametros"]] == [("nombre", "string", True), ("edad", "integer", False)], json.dumps(s2p)[:900])
# Una operación mal escrita no impide leer las demás: los conectores que ya existen se vuelven a leer con este código, y antes una POST ni se miraba.
mal_escrita = json.loads(json.dumps(SWAGGER_POST))
mal_escrita["consumes"] = 5
mal_escrita["paths"] |= {
    "/ver": {"get": {"operationId": "ver", "parameters": [{"name": "folio", "in": "query", "type": "string"}]}, "post": {"operationId": "rara", "parameters": True, "consumes": True}},
    "/nada": {"parameters": 3.5, "get": {"operationId": "nada", "parameters": "folio"}},
}
raras = {o["id"]: o for o in servicio.analizar_spec(json.dumps(mal_escrita))["operaciones"]}
rev("una operación con `parameters` o `consumes` que no son una lista se lee sin parámetros, y las demás igual que siempre",
    raras.keys() == {"ver", "nada", "subir", "crear", "forma", "rara"} and raras["rara"]["parametros"] == [] and raras["rara"]["cuerpo"] is None and raras["nada"]["parametros"] == []
    and [x["nombre"] for x in raras["ver"]["parametros"]] == ["folio"] and raras["subir"] == s2["subir"], json.dumps(raras)[:900])

titulo("9b · operaciones POST: solo las que autoriza quien administra")
servicio.limite._llamadas.clear()
servicio.limite_consultas._llamadas.clear()
SECRETO_P = "clave-" + secrets.token_hex(8)
alta_p = {"tenant": ORG_A, "nombre": "Validaciones", "spec": json.dumps(SPEC_POST), "operaciones": TODAS_P, "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO_P}}
r = c.post("/conectores/", json=alta_p, headers=cab(a_admin))
rev("alta con operaciones POST sin autorizarlas: 400, y dice que quien administra las tiene que autorizar como operaciones de consulta",
    r.status_code == 400 and "POST" in r.json()["detail"] and "autorizarlas como operaciones de consulta" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta_p, "postAutorizadas": ["validar_2"]}, headers=cab(a_admin))
rev("…autorizando solo una, las demás siguen sin poder exponerse: 400", r.status_code == 400 and "POST" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta_p, "operaciones": ["validar", "validar_2"]}, headers=cab(a_admin))
rev("…con una sola sin autorizar, el mensaje la nombra", r.status_code == 400 and "«Validar un RFC» es una operación POST" in r.json()["detail"] and "autorizarla" in r.json()["detail"], r.text)
r = c.post("/conectores/", json={**alta_p, "operaciones": ["validar", "validar_2"], "postAutorizadas": ["validar_2", "validar", "inventada"]}, headers=cab(a_admin))
ID_P = r.json().get("id", "") if r.status_code == 201 else ""
rev("con la POST autorizada: 201, y cada operación guarda su método y la forma de su cuerpo",
    r.status_code == 201 and [(o["id"], o["metodo"], o.get("cuerpo")) for o in r.json()["operaciones"]] == [("validar", "GET", None), ("validar_2", "POST", "json")], r.text[:400])
creado = [e for e in auditoria.eventos({auditoria.CONNECTOR_CREATED}) if e.get("conector") == ID_P]
rev("…la bitácora del alta dice qué operaciones POST se autorizaron (y solo esas)", bool(creado) and creado[-1].get("postAutorizadas") == ["validar_2"], creado)
sin_post = [e for e in auditoria.eventos({auditoria.CONNECTOR_CREATED}) if e.get("conector") == ID_INTERNA]
rev("…y la de un conector sin POST no trae nada de eso", bool(sin_post) and "postAutorizadas" not in sin_post[-1], sin_post)
r = c.put(f"/conectores/{ID_P}", json={"tenant": ORG_A, "operaciones": TODAS_P}, headers=cab(a_admin))
quedan = c.get(f"/conectores/{ID_P}", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["operaciones"]
rev("al editar, exponer otras POST sin autorizarlas: 400 y no cambia nada", r.status_code == 400 and "POST" in r.json()["detail"] and len(quedan) == 2, r.text)
r = c.put(f"/conectores/{ID_P}", json={"tenant": ORG_A, "operaciones": TODAS_P, "postAutorizadas": TODAS_P}, headers=cab(a_viewer))
rev("un Viewer no autoriza nada: 403", r.status_code == 403, r.text)
NUEVAS_P = ["subir_documento", "formulario", "crudo", "en_base64", "eco_post", "mover"]
r = c.put(f"/conectores/{ID_P}", json={"tenant": ORG_A, "operaciones": TODAS_P, "postAutorizadas": NUEVAS_P}, headers=cab(a_admin))
rev("autorizándolas: 200; la que ya se exponía no hay que repetirla", r.status_code == 200 and [o["id"] for o in r.json()["operaciones"]] == TODAS_P, r.text[:300])
editado = [e for e in auditoria.eventos({auditoria.CONNECTOR_UPDATED}) if e.get("conector") == ID_P]
rev("…y la bitácora dice cuáles se autorizaron en ese cambio", bool(editado) and editado[-1].get("postAutorizadas") == NUEVAS_P and "operaciones" in editado[-1]["campos"], editado[-1:])
r = c.put(f"/conectores/{ID_P}", json={"tenant": ORG_A, "descripcion": "Con operaciones POST"}, headers=cab(a_admin))
editado = [e for e in auditoria.eventos({auditoria.CONNECTOR_UPDATED}) if e.get("conector") == ID_P]
rev("editar otra cosa después no vuelve a pedir la autorización ni la anota otra vez", r.status_code == 200 and editado[-1]["campos"] == ["descripcion"] and "postAutorizadas" not in editado[-1], (r.text[:200], editado[-1:]))
r = c.get(f"/conectores/{ID_P}/busqueda", params={"tenant": ORG_A}, headers=cab(a_admin))
rev("a la Búsqueda solo se le ofrecen las operaciones GET", r.status_code == 200 and [o["id"] for o in r.json()["operaciones"]] == ["validar"], r.text[:300])
r = c.put(f"/conectores/{ID_P}/busqueda", json={"tenant": ORG_A, "operaciones": ["validar_2"]}, headers=cab(a_admin))
rev("…y no puede usar una POST: 400, lo dice", r.status_code == 400 and "solo usa operaciones de lectura (GET)" in r.json()["detail"], r.text)
r = c.put(f"/conectores/{ID_P}/busqueda", json={"tenant": ORG_A, "operaciones": ["validar"]}, headers=cab(a_admin))
rev("…la GET del mismo conector sí", r.status_code == 200 and [x["id"] for x in servicio.operaciones_en_busqueda(ORG_A) if x["conectorId"] == ID_P] == ["validar"], r.text[:300])

titulo("9c · operaciones POST: lo que recibe la API al probarlas")
ARCHIVO = b"%PDF-1.4\r\n\x00\xff\xfe--no-es-el-limite\r\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n"
EN_64 = base64.b64encode(ARCHIVO).decode()
ELEGIDO = {"nombre": "Póliza de Ana.pdf", "tipo": "application/pdf", "base64": EN_64}


def probar_p(operacion: str, parametros: dict, identificador: str | None = None) -> dict:
    """La prueba de una operación del conector de validaciones, y cuántas llamadas le llegaron a la API."""
    servicio.limite._llamadas.clear()
    antes_ = len(recibidas)
    r_ = c.post(f"/conectores/{identificador or ID_P}/probar", json={"tenant": ORG_A, "operacion": operacion, "parametros": parametros}, headers=cab(a_admin))
    assert r_.status_code == 200, r_.text
    return {**r_.json(), "llamo": len(recibidas) - antes_, "texto": r_.text}


logging.getLogger().addHandler(oido)
anotado.clear()
res = probar_p("validar_2", {"rfc": "EN-LA-CONSULTA", "X-Canal": "web", "Content-Type": "text/plain", "cuerpo.rfc": "XAXX010101000", "monto": "$ 1,250.50", "vigente": "sí", "anios": "3",
                             "etiquetas": "a, b", "domicilio.cp": "21000", "domicilio.estado": "", "extras": '{"nivel": [1, 2]}'})
logging.getLogger().removeHandler(oido)
ult = recibidas[-1]
rev("un cuerpo JSON: 200, dice que fue POST y trae la respuesta", res["ok"] and res["metodo"] == "POST" and res["estatus"] == 200 and '"folio": "F-1"' in res["cuerpo"] and res["llamo"] == 1, res)
rev("…la API recibió el JSON armado: cada dato en su lugar y con su tipo (número, sí/no, entero, lista, objeto anidado, JSON libre), sin los vacíos",
    ult.get("json") == {"rfc": "XAXX010101000", "monto": 1250.5, "vigente": True, "anios": 3, "etiquetas": ["a", "b"], "domicilio": {"cp": "21000"}, "extras": {"nivel": [1, 2]}}, ult.get("json"))
rev("…junto con la consulta, la cabecera y la credencial; el tipo del cuerpo lo pone el servidor, no un parámetro",
    ult["metodo"] == "POST" and ult["ruta"] == "/v1/validar" and ult["consulta"] == {"rfc": ["EN-LA-CONSULTA"]} and ult["cabeceras"].get("x-canal") == "web"
    and ult["cabeceras"].get("x-api-key") == SECRETO_P and ult["tipo"] == "application/json", {k: ult[k] for k in ("ruta", "consulta", "tipo")})
junto = "\n".join(anotado)
rev("…y el log del servidor dice que fue un POST, sin la credencial ni los datos", "Conectores: POST a 127.0.0.1 → 200" in junto and not any(x in junto for x in (SECRETO_P, "XAXX010101000", "/v1/validar")),
    [x for x in anotado if "Conectores" in x][:4])
res = probar_p("validar_2", {"cuerpo.rfc": "X", "monto": 10, "vigente": False})
rev("los valores que ya llegan con su tipo (un número, un falso) se mandan igual", res["ok"] and recibidas[-1]["json"] == {"rfc": "X", "monto": 10, "vigente": False}, recibidas[-1].get("json"))
res = probar_p("validar", {})
rev("la GET del mismo conector sigue siendo GET", res["ok"] and res["metodo"] == "GET" and "metodo" not in recibidas[-1] and recibidas[-1]["ruta"] == "/v1/validar", res)
for que, valores, pista in (
    ("falta un dato obligatorio del cuerpo", {"cuerpo.rfc": "X"}, "Faltan parámetros obligatorios: monto."),
    ("faltan los dos", {"rfc": "solo-el-de-la-consulta"}, "Faltan parámetros obligatorios: cuerpo.rfc, monto."),
    ("un número que no lo es", {"cuerpo.rfc": "X", "monto": "mucho"}, "«monto» no es un número"),
    ("un entero con decimales", {"cuerpo.rfc": "X", "monto": "1", "anios": "3.5"}, "«anios» no es un número entero"),
    ("un entero de miles de dígitos", {"cuerpo.rfc": "X", "monto": "1", "anios": "9" * 6000}, "«anios» no es un número entero"),
    ("un sí/no que no lo es", {"cuerpo.rfc": "X", "monto": "1", "vigente": "tal vez"}, "«vigente» no es un sí o un no"),
    ("un JSON mal escrito", {"cuerpo.rfc": "X", "monto": "1", "extras": "{nivel"}, "«extras» no es JSON válido"),
):
    res = probar_p("validar_2", valores)
    rev(f"{que}: no se llama a la API y lo dice («{res['error']}»)", not res["ok"] and res["estatus"] is None and res["llamo"] == 0 and pista in res["error"], res)

res = probar_p("subir_documento", {"id": "E 1", "archivo": ELEGIDO, "tipo": "póliza", "etiquetas": ["x", "y"]})
ult = recibidas[-1]
por_campo = [(x["campo"], x["archivo"], x["tipo"], x["contenido"]) for x in ult.get("partes", [])]
rev("un multipart con archivo: 201 es una respuesta buena", res["ok"] and res["estatus"] == 201 and res["metodo"] == "POST" and '"bytes": %d' % len(ARCHIVO) in res["cuerpo"], res)
rev("…la API recibió el archivo byte por byte, con su nombre (con acentos) y su tipo, y los demás campos como texto (la lista, repetida)",
    ult["ruta"] == "/v1/expedientes/E%201/documentos" and ult["tipo"] == "multipart/form-data"
    and por_campo == [("archivo", "Póliza de Ana.pdf", "application/pdf", ARCHIVO), ("tipo", None, None, "póliza".encode()), ("etiquetas", None, None, b"x"), ("etiquetas", None, None, b"y")]
    and ult["cabeceras"].get("x-api-key") == SECRETO_P, [(x[0], x[1], x[2], len(x[3])) for x in por_campo])
rev("…y el archivo no vuelve en la respuesta de la prueba", EN_64[:40] not in res["texto"] and SECRETO_P not in res["texto"])
for que, valor, pista in (
    ("sin el archivo", None, "Faltan parámetros obligatorios: archivo."),
    ("con un archivo sin contenido", {"nombre": "x.pdf", "tipo": "application/pdf"}, "Elige el archivo"),
    ("con el id de un documento en vez del archivo (eso es de los procesos)", "documento-" + "0" * 32, "Elige el archivo"),
    ("con un archivo que llegó roto", {"nombre": "x.pdf", "base64": "esto no es base64 !!"}, "no llegó completo"),
):
    res = probar_p("subir_documento", {"id": "E1", **({} if valor is None else {"archivo": valor})})
    rev(f"{que}: no se llama a la API («{res['error']}»)", not res["ok"] and res["estatus"] is None and res["llamo"] == 0 and pista in res["error"], res)
tope_archivo, servicio.MAX_BYTES_ARCHIVO_DE_PRUEBA = servicio.MAX_BYTES_ARCHIVO_DE_PRUEBA, len(ARCHIVO) - 1
res = probar_p("subir_documento", {"id": "E1", "archivo": ELEGIDO})
servicio.MAX_BYTES_ARCHIVO_DE_PRUEBA = tope_archivo
rev("un archivo más pesado que el tope de la prueba (8 MB) tampoco sale", tope_archivo == 8 * 1024 * 1024 and res["llamo"] == 0 and "pesa más de" in res["error"], res)

res = probar_p("formulario", {"curp": "PEGA800101HDFRRN09", "ids": "1, 2"})
ult = recibidas[-1]
rev("un formulario: llega como application/x-www-form-urlencoded, la lista repetida", res["ok"] and ult["tipo"] == "application/x-www-form-urlencoded"
    and ult.get("formulario") == {"curp": ["PEGA800101HDFRRN09"], "ids": ["1", "2"]}, ult.get("formulario"))
res = probar_p("formulario", {"ids": "1"})
rev("…sin su dato obligatorio, no sale", res["llamo"] == 0 and "curp" in res["error"], res)
res = probar_p("crudo", {"archivo": ELEGIDO})
ult = recibidas[-1]
rev("un cuerpo que es el archivo tal cual: llegan sus bytes y su tipo", res["ok"] and ult["bruto"] == ARCHIVO and ult["tipo"] == "application/pdf" and "partes" not in ult, (ult["tipo"], len(ult["bruto"])))
res = probar_p("en_base64", {"documento": ELEGIDO, "nombre": "a.pdf"})
rev("un archivo dentro de un JSON: llega en base64", res["ok"] and recibidas[-1].get("json") == {"documento": EN_64, "nombre": "a.pdf"}, str(recibidas[-1].get("json"))[:200])
res = probar_p("eco_post", {})
ult = recibidas[-1]
rev("una POST sin cuerpo: sale vacía y sin tipo de contenido; si la API repite la credencial, va tapada",
    res["ok"] and ult["bruto"] == b"" and "content-type" not in ult["cabeceras"] and SECRETO_P not in res["texto"] and "••••" in res["cuerpo"], (ult["cabeceras"], res["cuerpo"][:300]))
rev("cada prueba POST quedó anotada para Monitor como las demás", ("prueba", "ok", 201, "subir_documento") in anotadas(ID_P) and ("prueba", "ok", 200, "validar_2") in anotadas(ID_P)
    and len([x for x in anotadas(ID_P) if x[3] == "subir_documento"]) == 1, anotadas(ID_P))

r = c.post("/conectores/", json={"tenant": ORG_A, "nombre": "Banco con POST", "spec": json.dumps(SPEC_POST), "operaciones": ["mover"], "postAutorizadas": ["mover"], "auth": OAUTH}, headers=cab(a_admin))
ID_PO = r.json().get("id", "") if r.status_code == 201 else ""
res = probar_p("mover", {"monto": "5"}, ID_PO)
rev("una POST con OAuth2: pide el token y manda el cuerpo", r.status_code == 201 and res["ok"] and res["token"]["estado"] == "nuevo" and recibidas[-1].get("json") == {"monto": 5}
    and recibidas[-1]["cabeceras"].get("authorization", "").removeprefix("Bearer ") in Autorizacion.vigentes, (r.text[:200], res))
Autorizacion.vigentes.clear()
res = probar_p("mover", {"monto": "6"}, ID_PO)
rev("…si la API ya no acepta el token, pide otro y repite la llamada CON su cuerpo", res["ok"] and res["token"]["estado"] == "renovado" and res["llamo"] == 2
    and [x.get("json") for x in recibidas[-2:]] == [{"monto": 6}, {"monto": 6}] and not any(t in res["texto"] for t in Autorizacion.vigentes), res)

titulo("9d · operaciones POST desde un proceso: el archivo es un documento de la organización")


def a_la_bandeja(bearer: str, tenant: str, nombre: str, contenido: bytes) -> str:
    r_ = c.post("/bandeja/", files={"archivo": (nombre, contenido, "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r_.status_code == 201, r_.text
    return r_.json()["documentoId"]


def consultar_p(operacion: str, parametros: dict, bearer: str | None = None):
    """La consulta de un proceso, y cuántas llamadas le llegaron a la API."""
    servicio.limite_consultas._llamadas.clear()
    antes_ = len(recibidas)
    r_ = c.post(f"/conectores/{ID_P}/consultar", json={"tenant": ORG_A, "operacion": operacion, "parametros": parametros}, headers=cab(bearer or a_analista))
    return r_, len(recibidas) - antes_


DOC_A = a_la_bandeja(a_admin, ORG_A, "Acta de Ana.pdf", ARCHIVO)
DOC_B = a_la_bandeja(b_admin, ORG_B, "Acta de Beto.pdf", ARCHIVO + b"%B\n")
r, llamo = consultar_p("subir_documento", {"id": "7", "archivo": DOC_A, "tipo": "acta"})
res, ult = r.json(), recibidas[-1]
rev("quien ejecuta procesos (Analista) consulta una POST: 200 con la respuesta interpretada, el método y la ruta de la operación",
    r.status_code == 200 and res["ok"] and res["metodo"] == "POST" and res["ruta"] == "/expedientes/{id}/documentos" and res["conector"] == "Validaciones"
    and res["json"] == {"recibido": True, "nombre": "Acta de Ana.pdf", "bytes": len(ARCHIVO)} and "cuerpo" not in res and llamo == 1, r.text[:400])
rev("…a la API le llegó el archivo del documento (lo leyó el servidor: de fuera solo vino su id), con su nombre y su tipo",
    [(x["campo"], x["archivo"], x["tipo"], x["contenido"]) for x in ult["partes"]] == [("archivo", "Acta de Ana.pdf", "application/pdf", ARCHIVO), ("tipo", None, None, b"acta")],
    [(x["campo"], x["archivo"], x["tipo"], len(x["contenido"])) for x in ult.get("partes", [])])
rev("…y ni el archivo ni la credencial vuelven en la respuesta", EN_64[:40] not in r.text and SECRETO_P not in r.text)
for que, valor in (("el documento de OTRA organización", DOC_B), ("un documento que no existe", "documento-" + "0" * 32), ("algo que no es un id", "Acta de Ana.pdf"),
                   ("el archivo mismo en vez del id (eso es de «Probar»)", ELEGIDO)):
    r, llamo = consultar_p("subir_documento", {"id": "7", "archivo": valor})
    rev(f"con {que}: no se llama a la API y lo dice", r.status_code == 200 and not r.json()["ok"] and r.json()["estatus"] is None and llamo == 0
        and r.json()["error"] == "El archivo que se iba a mandar no es un documento de la organización.", r.text)
r, llamo = consultar_p("subir_documento", {"id": "7"})
rev("sin el archivo, que es obligatorio: no se llama y nombra el parámetro", not r.json()["ok"] and llamo == 0 and r.json()["error"] == "Faltan parámetros obligatorios: archivo.", r.text)
r, llamo = consultar_p("crudo", {"archivo": DOC_A})
rev("el archivo como cuerpo entero también sale del documento", r.json()["ok"] and recibidas[-1]["bruto"] == ARCHIVO and recibidas[-1]["tipo"] == "application/pdf", r.text[:200])
r, llamo = consultar_p("en_base64", {"documento": DOC_A})
rev("…y el que va en base64 dentro de un JSON", r.json()["ok"] and recibidas[-1].get("json") == {"documento": EN_64}, r.text[:200])
r, llamo = consultar_p("validar_2", {"cuerpo.rfc": "XAXX010101000", "monto": "99.5"})
rev("una POST sin archivo: el cuerpo con los valores del proceso", r.json()["ok"] and r.json()["json"] == {"valido": True, "folio": "F-1", "bytes": len(recibidas[-1]["bruto"])}
    and recibidas[-1]["json"] == {"rfc": "XAXX010101000", "monto": 99.5} and r.json()["ruta"] == "/validar", r.text[:300])
r, llamo = consultar_p("validar_2", {"cuerpo.rfc": "XAXX010101000"})
rev("…sin un dato obligatorio: la API no se llama y el motivo nombra el parámetro (CA-2)", r.status_code == 200 and not r.json()["ok"] and llamo == 0 and "monto" in r.json()["error"], r.text)
r, llamo = consultar_p("subir_documento", {"id": "7", "archivo": DOC_A}, a_viewer)
rev("un Viewer no consulta: 403", r.status_code == 403 and llamo == 0, r.text)
del_proceso = [x for x in anotadas(ID_P) if x[0] == "proceso"]
rev("solo las llamadas que salieron quedaron anotadas como «proceso»",
    del_proceso == [("proceso", "ok", 201, "subir_documento"), ("proceso", "ok", 200, "crudo"), ("proceso", "ok", 200, "en_base64"), ("proceso", "ok", 200, "validar_2")], del_proceso)
almacen_real = servicio._archivo_de_documento


def almacen_caido(tenant_):
    def leer(valor_):
        raise servicio._NoSeArma("No se pudo leer el archivo del documento para mandarlo a la API.")
    return leer


servicio._archivo_de_documento = almacen_caido
r, llamo = consultar_p("crudo", {"archivo": DOC_A})
servicio._archivo_de_documento = almacen_real
rev("si el archivo no se puede leer del almacén: no se llama y lo dice", not r.json()["ok"] and llamo == 0 and "No se pudo leer el archivo" in r.json()["error"], r.text)

# ── [10] La credencial con fecha de vencimiento (NEX-679) ───────────────────
titulo("10 · la credencial con fecha de vencimiento (NEX-679)")
servicio.limite._llamadas.clear()
servicio.limite_consultas._llamadas.clear()
HOY = servicio._hoy()
SECRETO_V = "clave-" + secrets.token_hex(8)


def dia(n: int) -> str:
    return (HOY + timedelta(days=n)).isoformat()


def con_vence(identificador: str, **auth_nueva):
    return c.put(f"/conectores/{identificador}", json={"tenant": ORG_A, "auth": {"tipo": "header", "nombre": "X-API-Key", **auth_nueva}}, headers=cab(a_admin))


def avisos(bearer: str | None = None, tenant: str = ORG_A):
    return c.get("/conectores/avisos", params={"tenant": tenant}, headers=cab(bearer or a_admin))


def vence_en_base(identificador: str):
    v_ = sql.execute("SELECT CONVERT(varchar(10), authExpiresOn, 23) FROM nexus.connectors WHERE publicId = ?", identificador).fetchone()[0]
    return v_


alta_v = {"tenant": ORG_A, "nombre": "Con fecha", "spec": SPEC, "operaciones": ["lista"], "auth": {"tipo": "header", "nombre": "X-API-Key", "secreto": SECRETO_V, "vence": dia(10)}}
r = c.post("/conectores/", json=alta_v, headers=cab(a_admin))
ID_V = r.json().get("id", "") if r.status_code == 201 else ""
rev("alta con fecha de vencimiento: la devuelve con los días que faltan y «vigente»; la credencial sigue sin salir",
    r.status_code == 201 and r.json()["auth"]["vencimiento"] == {"fecha": dia(10), "dias": 10, "estado": "vigente"} and SECRETO_V not in r.text and vence_en_base(ID_V) == dia(10), r.text[:400])
r = avisos()
rev("faltando 10 días todavía no hay aviso (se avisa 3 días antes)", r.status_code == 200 and r.json() == {"porVencer": [], "diasDeAviso": 3}, r.text)
for texto in ("31/12/2030", "2030-02-30", "mañana", "1999-01-01"):
    r = con_vence(ID_V, vence=texto)
    rev(f"una fecha mal escrita («{texto}»): 400 y no cambia nada", r.status_code == 400 and "AAAA-MM-DD" in r.json()["detail"] and vence_en_base(ID_V) == dia(10), r.text)
r = c.put(f"/conectores/{ID_V}", json={"tenant": ORG_A, "descripcion": "Con su fecha"}, headers=cab(a_admin))
rev("editar otra cosa conserva la fecha", r.status_code == 200 and r.json()["auth"]["vencimiento"]["fecha"] == dia(10), r.text[:300])
r = con_vence(ID_V)
rev("…y mandar la autenticación sin la fecha (ni la credencial), también", r.status_code == 200 and r.json()["auth"]["vencimiento"]["fecha"] == dia(10) and r.json()["auth"]["configurada"], r.text[:300])
r = con_vence(ID_V, vence=dia(4))
rev("a 4 días: sigue «vigente»", r.status_code == 200 and r.json()["auth"]["vencimiento"] == {"fecha": dia(4), "dias": 4, "estado": "vigente"} and avisos().json()["porVencer"] == [], r.text[:300])
r = con_vence(ID_V, vence=dia(3))
aviso = avisos().json()["porVencer"]
rev("a 3 días: «por vencer», y quien administra ve el aviso con la fecha (CA-2)", r.json()["auth"]["vencimiento"] == {"fecha": dia(3), "dias": 3, "estado": "por_vencer"}
    and aviso == [{"id": ID_V, "nombre": "Con fecha", "fecha": dia(3), "dias": 3, "estado": "por_vencer"}], (r.text[:300], aviso))
campos = [e["campos"] for e in auditoria.eventos({auditoria.CONNECTOR_UPDATED}) if e.get("conector") == ID_V]
rev("cambiar la fecha queda en la bitácora como un cambio de la autenticación, no de la credencial", campos[-1] == ["auth"], campos[-3:])
r = con_vence(ID_V, vence=dia(0))
recibidas.clear()
res = probar_p("lista", {}, ID_V)
rev("el día que vence todavía sirve: «por vencer» con 0 días, y la llamada sale con la credencial", r.json()["auth"]["vencimiento"] == {"fecha": dia(0), "dias": 0, "estado": "por_vencer"}
    and res["ok"] and res["llamo"] == 1 and recibidas[-1]["cabeceras"].get("x-api-key") == SECRETO_V and "credencialVencida" not in res, (r.text[:300], res))
r = con_vence(ID_V, vence=dia(-1))
rev("una fecha que ya pasó se acepta (así se anota una credencial que ya venció): «vencida», con los días que lleva", r.status_code == 200
    and r.json()["auth"]["vencimiento"] == {"fecha": dia(-1), "dias": -1, "estado": "vencida"}, r.text[:300])
res = probar_p("lista", {"id": "1"}, ID_V)
rev("con la credencial vencida NO se llama a la API: lo dice, con la fecha, y lo marca (CA-3)", not res["ok"] and res["estatus"] is None and res["llamo"] == 0 and res.get("credencialVencida") is True
    and res["error"] == f"La credencial del conector venció el {servicio._fecha_larga(HOY - timedelta(days=1))}. Actualízala en Configuración › Conectores." and SECRETO_V not in res["texto"], res)
servicio.limite_consultas._llamadas.clear()
antes_de = len(recibidas)
r = c.post(f"/conectores/{ID_V}/consultar", json={"tenant": ORG_A, "operacion": "lista", "parametros": {}}, headers=cab(a_analista))
rev("…también desde un proceso: 200 con ok=false, sin código y marcada; la API no recibe nada", r.status_code == 200 and not r.json()["ok"] and r.json()["estatus"] is None
    and r.json().get("credencialVencida") is True and "venció el" in r.json()["error"] and len(recibidas) == antes_de and SECRETO_V not in r.text, r.text)
rev("…y en la bitácora de uso queda como «sin credencial», sin código", anotadas(ID_V)[-2:] == [("prueba", "sin_credencial", None, "lista"), ("proceso", "sin_credencial", None, "lista")], anotadas(ID_V))
ultima = next(x for x in c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["conectores"] if x["id"] == ID_V)
rev("el listado la trae como vencida, y la última prueba como fallida", ultima["auth"]["vencimiento"]["estado"] == "vencida" and ultima["ultimaPrueba"]["ok"] is False and ultima["ultimaPrueba"]["estatus"] is None, ultima)
r = c.post("/conectores/", json={**alta_v, "nombre": "Otra fecha", "auth": {**alta_v["auth"], "vence": dia(2)}}, headers=cab(a_admin))
ID_V2 = r.json()["id"]
c.post("/conectores/", json={**alta_v, "nombre": "Fecha lejana", "auth": {**alta_v["auth"], "vence": dia(40)}}, headers=cab(a_admin))
r = avisos()
rev("el aviso trae la vencida y la que está por vencer, primero la que vence antes, y no la lejana ni las que no tienen fecha",
    [(x["id"], x["estado"], x["dias"]) for x in r.json()["porVencer"]] == [(ID_V, "vencida", -1), (ID_V2, "por_vencer", 2)] and SECRETO_V not in r.text, r.text)
rev("el aviso es de quien administra: un Viewer y un Analista, 403; otra organización ve los suyos (ninguno) y con el tenant ajeno, 403",
    avisos(a_viewer).status_code == 403 and avisos(a_analista).status_code == 403 and avisos(b_admin, ORG_B).json()["porVencer"] == [] and avisos(b_admin).status_code == 403)
r = con_vence(ID_V, secreto="otra-" + SECRETO_V, vence=dia(90))
res = probar_p("lista", {}, ID_V)
rev("al actualizar la credencial y su fecha vuelve a servir, y sale del aviso", r.status_code == 200 and r.json()["auth"]["vencimiento"]["estado"] == "vigente" and res["ok"] and "credencialVencida" not in res
    and recibidas[-1]["cabeceras"].get("x-api-key") == "otra-" + SECRETO_V and [x["id"] for x in avisos().json()["porVencer"]] == [ID_V2], (r.text[:300], res))
r = con_vence(ID_V, vence="")
rev("una fecha vacía la quita: la credencial queda sin vencimiento", r.status_code == 200 and r.json()["auth"]["vencimiento"] is None and vence_en_base(ID_V) is None, r.text[:300])
con_vence(ID_V, vence=dia(1))
r = c.put(f"/conectores/{ID_V}", json={"tenant": ORG_A, "auth": {"tipo": "query", "nombre": "api_key", "secreto": SECRETO_V}}, headers=cab(a_admin))
rev("cambiar a otra forma de autenticación es otra credencial: la fecha de la anterior no se hereda", r.status_code == 200 and r.json()["auth"]["vencimiento"] is None and vence_en_base(ID_V) is None, r.text[:300])
con_vence(ID_V, secreto=SECRETO_V, vence=dia(1))
r = c.put(f"/conectores/{ID_V}", json={"tenant": ORG_A, "auth": {"tipo": "none"}}, headers=cab(a_admin))
rev("…y al quitar la autenticación se borra con ella", r.status_code == 200 and r.json()["auth"]["vencimiento"] is None and vence_en_base(ID_V) is None, r.text[:300])
try:
    sql.execute("UPDATE nexus.connectors SET authExpiresOn = '2030-01-01' WHERE publicId = ?", ID_V)
    rev("la base no deja una fecha de vencimiento en un conector sin credencial", False, "pasó")
except pyodbc.IntegrityError:
    rev("la base no deja una fecha de vencimiento en un conector sin credencial", True)
r = c.post("/conectores/", json={"tenant": ORG_A, "nombre": "Banco con fecha", "spec": json.dumps(SPEC_OAUTH), "operaciones": ["saldo", "rechaza"], "auth": {**OAUTH, "vence": dia(-2)}}, headers=cab(a_admin))
ID_VO = r.json().get("id", "") if r.status_code == 201 else ""
antes_de = len(Autorizacion.pedidos)
res = probar_p("saldo", {}, ID_VO)
rev("con OAuth2 también: vencida la credencial (el secret), ni se pide el token ni se llama a la API", r.status_code == 201 and r.json()["auth"]["vencimiento"]["estado"] == "vencida"
    and res.get("credencialVencida") is True and res["llamo"] == 0 and len(Autorizacion.pedidos) == antes_de and "token" not in res, (r.text[:300], res))
c.put(f"/conectores/{ID_VO}", json={"tenant": ORG_A, "auth": {**OAUTH, "vence": ""}}, headers=cab(a_admin))
res = probar_p("saldo", {}, ID_VO)
antes_de = len(Autorizacion.pedidos)
Autorizacion.vida = 1
servicio._tokens.olvidar(ID_VO)
probar_p("saldo", {}, ID_VO)
Autorizacion.vida = 3600
time.sleep(1.1)
otra = probar_p("saldo", {}, ID_VO)
rev("con el servicio de tokens configurado, el token vencido se renueva solo, sin que nadie intervenga (CA-1)", res["ok"] and otra["ok"] and otra["token"]["estado"] == "renovado"
    and "credencialVencida" not in otra and len(Autorizacion.pedidos) - antes_de == 2, (res, otra))
res = probar_p("rechaza", {}, ID_VO)
rev("si la API contesta 401 a un conector con credencial, se marca como credencial vencida o rechazada (y conserva el 401)", res["estatus"] == 401 and res.get("credencialVencida") is True, res)
c.put(f"/conectores/{ID_VO}", json={"tenant": ORG_A, "auth": {**OAUTH, "secreto": "este-no-es-el-secret"}}, headers=cab(a_admin))
servicio.limite_consultas._llamadas.clear()
res = servicio.consultar(ORG_A, ID_VO, "saldo", {})
rev("si el token no se puede renovar: no se llama a la API y se marca (CA-3)", not res["ok"] and res["estatus"] is None and res.get("credencialVencida") is True and res["token"]["estado"] == "fallo"
    and res["error"].startswith("No se pudo obtener el token: ") and Autorizacion.secreto not in json.dumps(res), res)
rev("…en la bitácora de uso sigue siendo «sin token»", anotadas(ID_VO)[-1] == ("proceso", "sin_token", None, "saldo"), anotadas(ID_VO)[-2:])
r = c.put(f"/conectores/{ID_VO}", json={"tenant": ORG_A, "auth": {"tipo": "none"}}, headers=cab(a_admin))
res = probar_p("rechaza", {}, ID_VO)
rev("un 401 de una API a la que no se le manda credencial no se marca: no hay credencial que venza", r.status_code == 200 and res["estatus"] == 401 and "credencialVencida" not in res, res)
todo = json.dumps([c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json(), avisos().json(),
                   auditoria.eventos({auditoria.CONNECTOR_CREATED, auditoria.CONNECTOR_UPDATED, auditoria.CONNECTOR_TESTED})], ensure_ascii=False, default=str)
rev("el valor de la credencial no aparece ni en el conector, ni en el aviso, ni en la bitácora (CA-4)",
    not any(x in todo for x in (SECRETO_V, "otra-" + SECRETO_V, SECRETO_P, Autorizacion.secreto, Autorizacion.cliente, *Autorizacion.vigentes)), todo[:300])

# ── [11] Token Bearer (NEX-686) ─────────────────────────────────────────────
titulo("11 · Token Bearer (NEX-686)")
servicio.limite._llamadas.clear()
servicio.limite_consultas._llamadas.clear()
TOKEN_T = "eyJhbGciOiJIUzI1NiJ9." + secrets.token_urlsafe(48) + "." + secrets.token_urlsafe(32)
Autorizacion.vigentes.add(TOKEN_T)
# Como muchas APIs hechas con FastAPI: la cabecera Authorization va declarada como un parámetro más, y obligatorio.
CON_AUTHORIZATION = {"parameters": [{"name": "authorization", "in": "header", "required": True, "schema": {"type": "string"}}, {"name": "rfc", "in": "query", "schema": {"type": "string"}}]}
SPEC_T = {
    **SPEC_OAUTH,
    "info": {"title": "Macro de prueba"},
    "components": {"securitySchemes": {"Bearer": {"type": "http", "scheme": "Bearer", "bearerFormat": "JWT"}}},
    "paths": {
        "/saldo": {"get": {"operationId": "saldo", **CON_AUTHORIZATION}},
        "/eco": {"get": {"operationId": "eco"}},
        "/rechaza": {"get": {"operationId": "rechaza"}},
        "/con-barra": {"get": {"operationId": "con_barra"}},
        "/mover": {"post": {**SPEC_POST["paths"]["/mover"]["post"], **CON_AUTHORIZATION}},
    },
}


def con_formas(**formas) -> bool:
    return servicio.analizar_spec(json.dumps({**SPEC_T, "components": {"securitySchemes": formas}}))["bearer"]


HTTP_BEARER, LLAVE = {"type": "http", "scheme": "bearer"}, {"type": "apiKey", "in": "header", "name": "X-API-Key"}
a = servicio.analizar_spec(json.dumps(SPEC_T))
rev("la especificación dice que se entra con un token Bearer: el análisis lo trae, para proponerlo", a["bearer"] is True and a["oauth2"] is None and con_formas(a=HTTP_BEARER, b=HTTP_BEARER))
rev("…y no lo propone si no lo dice, si es otra forma, o si hay más de una y no se sabe cuál", not any((
    servicio.analizar_spec(SPEC)["bearer"], servicio.analizar_spec(json.dumps(SPEC_OAUTH))["bearer"], servicio.analizar_spec(json.dumps(SWAGGER_2))["bearer"], con_formas(), con_formas(a=LLAVE),
    con_formas(a=HTTP_BEARER, b=LLAVE), con_formas(a={"type": "http", "scheme": "basic"}), con_formas(a={"type": "http"}), con_formas(a=7, b="x"))))

alta_t = {"tenant": ORG_A, "nombre": "Macro", "spec": json.dumps(SPEC_T), "operaciones": ["saldo", "eco", "rechaza", "con_barra", "mover"], "postAutorizadas": ["mover"],
          "auth": {"tipo": "bearer", "secreto": TOKEN_T}}


def token_en_base(identificador: str) -> str:
    """El token como quedó guardado, y que no se guardó nada más con él."""
    tipo_, nombre_, cifrado_, url_, permisos_ = en_la_base(identificador)
    assert (tipo_, nombre_, url_, permisos_) == ("bearer", None, None, None) and TOKEN_T not in cifrado_, (tipo_, nombre_, url_, permisos_)
    return Fernet(config.WEBHOOKS_CLAVE_CIFRADO.encode()).decrypt(cifrado_.encode()).decode()


def con_token(identificador: str, **auth_nueva):
    return c.put(f"/conectores/{identificador}", json={"tenant": ORG_A, "auth": {"tipo": "bearer", **auth_nueva}}, headers=cab(a_admin))


r = c.post("/conectores/", json=alta_t, headers=cab(a_admin))
ID_T = r.json().get("id", "") if r.status_code == 201 else ""
rev("alta con «Token Bearer» y solo el token: 201; del token solo dice que está (CA-1, CA-5)",
    r.status_code == 201 and r.json()["auth"] == {"tipo": "bearer", "nombre": "", "configurada": True, "vencimiento": None} and TOKEN_T not in r.text, r.text[:400])
rev("en la base va cifrado y solo, sin la palabra «Bearer» ni nombre de cabecera", token_en_base(ID_T) == TOKEN_T)
res = probar_p("saldo", {}, ID_T)
rev("al probar, la API recibe UNA cabecera «Authorization: Bearer <token>» y contesta 200 (CA-2)",
    res["ok"] and res["estatus"] == 200 and "1250.5" in res["cuerpo"] and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T], (res, len(recibidas[-1]["autorizaciones"])))
rev("…sin pedir el parámetro «authorization» que la especificación declara obligatorio: lo pone el conector", "error" not in res or res["error"] is None, res)
res = probar_p("saldo", {"authorization": "Bearer otro"}, ID_T)
rev("…y si alguien lo manda, no pisa el token ni se repite la cabecera", res["ok"] and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T], res)
r = c.get(f"/conectores/{ID_T}", params={"tenant": ORG_A}, headers=cab(a_admin))
lista = next(x for x in c.get("/conectores/", params={"tenant": ORG_A}, headers=cab(a_admin)).json()["conectores"] if x["id"] == ID_T)
rev("quien arma un proceso tampoco lo ve entre los parámetros; los demás sí", all([p["nombre"] for p in o["parametros"]] == {"saldo": ["rfc"], "mover": ["rfc", "monto"]}.get(o["id"], [])
    for quien in (r.json(), lista) for o in quien["operaciones"]), [(o["id"], [p["nombre"] for p in o["parametros"]]) for o in lista["operaciones"]])
servicio.limite_consultas._llamadas.clear()
r = c.post(f"/conectores/{ID_T}/consultar", json={"tenant": ORG_A, "operacion": "saldo", "parametros": {}}, headers=cab(a_analista))
rev("en un proceso, igual: 200 y la misma cabecera, sin que la vea quien lo ejecuta (CA-2)", r.status_code == 200 and r.json()["ok"] and r.json()["json"] == {"saldo": 1250.5}
    and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T] and TOKEN_T not in r.text, r.text[:300])
res = probar_p("mover", {"monto": "5"}, ID_T)
rev("en una operación POST, también, con su cuerpo", res["ok"] and res["metodo"] == "POST" and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T] and recibidas[-1].get("json") == {"monto": 5}, res)
r = c.put(f"/conectores/{ID_T}/busqueda", json={"tenant": ORG_A, "operaciones": ["saldo"]}, headers=cab(a_admin))
ofrecida = [o for o in servicio.operaciones_en_busqueda(ORG_A) if o["conectorId"] == ID_T]
res = servicio.para_la_busqueda(ORG_A, ID_T, "saldo")({"rfc": "XAXX010101000"})
rev("y desde la Búsqueda: tampoco se le pide al modelo, y la API recibe la misma cabecera", r.status_code == 200 and [p["nombre"] for p in ofrecida[0]["parametros"]] == ["rfc"]
    and res["ok"] and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T] and recibidas[-1]["consulta"] == {"rfc": ["XAXX010101000"]}, (r.text[:200], ofrecida, res))
anotado.clear()
logging.getLogger().addHandler(oido)
res = probar_p("eco", {}, ID_T)
redirigida = probar_p("con_barra", {}, ID_T)
logging.getLogger().removeHandler(oido)
rev("si la API repite lo que recibió, el token va tapado; en el log del servidor tampoco está (CA-5)", res["ok"] and "Bearer ••••" in res["cuerpo"]
    and not any(TOKEN_T in x for x in (res["texto"], redirigida["texto"], "\n".join(anotado))), (res["cuerpo"][:300], [x for x in anotado if TOKEN_T in x]))

# CA-3: como lo pegue, se guarda el token solo y la cabecera lleva el prefijo una vez.
limpios, malos = 0, []
FORMAS_DE_PEGARLO = ("Bearer {}", "bearer {}", "BEARER {}", "bEaReR    {}", "   {}   ", "\n{}\n", "\r\n\t Bearer \t {} \r\n", "Bearer\n{}", "Bearer Bearer {}", "Authorization: Bearer {}",
                     "authorization:bearer {}", "\u00a0Bearer\u00a0{}\u200b", "\ufeff{}")
for i, forma in enumerate(FORMAS_DE_PEGARLO):
    if i % 2:  # la mitad al editar y la mitad al dar de alta
        r = con_token(ID_T, secreto=forma.format(TOKEN_T))
        quien = ID_T
    else:
        r = c.post("/conectores/", json={**alta_t, "nombre": f"Pegado {i}", "auth": {"tipo": "bearer", "nombre": "X-No-Se-Usa", "secreto": forma.format(TOKEN_T)}}, headers=cab(a_admin))
        quien = r.json().get("id", "")
    if r.status_code in (200, 201) and token_en_base(quien) == TOKEN_T and probar_p("saldo", {}, quien)["ok"] and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T] and TOKEN_T not in r.text:
        limpios += 1
    else:
        malos.append((forma, r.status_code, r.text[:200]))
rev("pegado con «Bearer» (como venga escrito), con espacios o saltos de línea, con el nombre de la cabecera o con invisibles: se guarda solo el token y el prefijo va una vez (CA-3)",
    limpios == len(FORMAS_DE_PEGARLO), malos)
r = con_token(ID_T, secreto="bearerABC-123")
rev("un token que solo EMPIEZA con esas letras se respeta", r.status_code == 200 and token_en_base(ID_T) == "bearerABC-123", r.text[:200])
r = con_token(ID_T, secreto="x" * servicio.MAX_TOKEN)
probar_p("eco", {}, ID_T)
rev("uno tan largo como un JWT cargado cabe y llega entero", r.status_code == 200 and recibidas[-1]["autorizaciones"] == ["Bearer " + "x" * servicio.MAX_TOKEN], r.text[:200])
con_token(ID_T, secreto=TOKEN_T)


def cuantos() -> int:
    return sql.execute("SELECT COUNT(*) FROM nexus.connectors").fetchone()[0]


# CA-4: sin token no se guarda, y se dice que falta.
antes, malos = cuantos(), []
for escrito in (..., None, "", "    ", "\n", "\u200b", "Bearer", "bearer", " BEARER \n", "Bearer Bearer", "Authorization: Bearer"):
    r = c.post("/conectores/", json={**alta_t, "nombre": "Sin token", "auth": {"tipo": "bearer", **({} if escrito is ... else {"secreto": escrito})}}, headers=cab(a_admin))
    if r.status_code != 400 or not r.json()["detail"].startswith("Falta el token"):
        malos.append((escrito, r.status_code, r.text[:200]))
rev("una credencial nueva sin token, o con solo la palabra «Bearer»: 400, dice que falta el token y no se guarda (CA-4)", not malos and cuantos() == antes, malos)
malos = []
for escrito in (TOKEN_T[:20] + " " + TOKEN_T[20:], TOKEN_T[:20] + "\n" + TOKEN_T[20:], f'"{TOKEN_T}"', "contraseña", TOKEN_T[:9] + "\u200b" + TOKEN_T[9:], "Basic dXN1YXJpbzpjbGF2ZQ==", "x" * (servicio.MAX_TOKEN + 1)):
    r = c.post("/conectores/", json={**alta_t, "nombre": "Mal copiado", "auth": {"tipo": "bearer", "secreto": escrito}}, headers=cab(a_admin))
    if r.status_code != 400 or "El token" not in r.json()["detail"] or escrito[:12] in r.text:
        malos.append((escrito[:30], r.status_code, r.text[:200]))
rev("lo que no puede ser un token (partido en dos, con comillas, con acentos, demasiado largo): 400 con el motivo y sin repetir lo escrito", not malos and cuantos() == antes, malos)

# CA-5: al editar, vacío conserva el guardado.
guardado_t = en_la_base(ID_T)
for que, cambio in (("cambiar solo el nombre", {"nombre": "Macro MX"}), ("mandar la autenticación sin el token", {"auth": {"tipo": "bearer"}}), ("mandar el token vacío", {"auth": {"tipo": "bearer", "secreto": "  \n"}}),
                    ("mandarlo nulo", {"auth": {"tipo": "bearer", "nombre": None, "secreto": None}})):
    r = c.put(f"/conectores/{ID_T}", json={"tenant": ORG_A, **cambio}, headers=cab(a_admin))
    rev(f"al editar, {que} conserva el token guardado (CA-5)", r.status_code == 200 and r.json()["auth"]["configurada"] and en_la_base(ID_T) == guardado_t and TOKEN_T not in r.text, r.text[:300])
rev("…y sigue funcionando", probar_p("saldo", {}, ID_T)["ok"])
r = con_token(ID_T, secreto="Bearer ")
rev("pero escribir solo «Bearer» no lo conserva en silencio: 400, y no cambia nada", r.status_code == 400 and "deja el campo vacío para conservar el guardado" in r.json()["detail"] and en_la_base(ID_T) == guardado_t, r.text)
OTRO_T = "otro." + secrets.token_urlsafe(24)
Autorizacion.vigentes.add(OTRO_T)
r = con_token(ID_T, secreto="Bearer " + OTRO_T)
res = probar_p("saldo", {}, ID_T)
rev("escribir uno nuevo lo cambia", r.status_code == 200 and res["ok"] and recibidas[-1]["autorizaciones"] == ["Bearer " + OTRO_T], (r.text[:200], res))
guardado_t = en_la_base(ID_T)
r = c.put(f"/conectores/{ID_T}", json={"tenant": ORG_A, "urlBase": OTRO, "auth": {"tipo": "bearer"}}, headers=cab(a_admin))
rev("si la URL base pasa a otro servidor, el token no se le entrega: 400, pide escribirlo otra vez", r.status_code == 400 and r.json()["detail"] == "La URL base cambió a otro servidor: escribe otra vez el token."
    and en_la_base(ID_T) == guardado_t, r.text)
r = c.put(f"/conectores/{ID_T}", json={"tenant": ORG_A, "urlBase": OTRO, "auth": {"tipo": "bearer", "secreto": OTRO_T}}, headers=cab(a_admin))
rev("…y escribiéndolo, sí", r.status_code == 200 and r.json()["urlBase"] == OTRO, r.text[:200])
c.put(f"/conectores/{ID_T}", json={"tenant": ORG_A, "urlBase": API + "/v1", "auth": {"tipo": "bearer", "secreto": OTRO_T}}, headers=cab(a_admin))

# El vencimiento (NEX-679), igual que en las demás.
guardado_t = en_la_base(ID_T)
r = con_token(ID_T, vence=dia(-1))
antes_de = len(recibidas)
res = probar_p("saldo", {}, ID_T)
rev("con su fecha de vencimiento, opcional: vencido no se llama a la API, y se avisa (CA-1)", r.status_code == 200 and r.json()["auth"]["vencimiento"]["estado"] == "vencida" and en_la_base(ID_T) == guardado_t
    and res.get("credencialVencida") is True and len(recibidas) == antes_de and ID_T in [x["id"] for x in avisos().json()["porVencer"]], (r.text[:200], res))
con_token(ID_T, vence="")
res = probar_p("rechaza", {}, ID_T)
rev("si la API lo rechaza (401) se marca como en las demás", res["estatus"] == 401 and res.get("credencialVencida") is True, res)

# CA-6: los que ya mandan su token con «una cabecera», igual que antes.
r = c.post("/conectores/", json={**alta_t, "nombre": "A mano", "auth": {"tipo": "header", "nombre": "Authorization", "secreto": "Bearer " + TOKEN_T}}, headers=cab(a_admin))
ID_M = r.json().get("id", "")
de_antes = en_la_base(ID_M)
res = probar_p("eco", {}, ID_M)
rev("un conector con «una cabecera» y Authorization manda exactamente lo que se escribió (CA-6)", r.json()["auth"] == {"tipo": "header", "nombre": "Authorization", "configurada": True, "vencimiento": None}
    and res["ok"] and recibidas[-1]["autorizaciones"] == ["Bearer " + TOKEN_T], (r.text[:200], res))
rev("…y si la API repite el token, solo o con la palabra, va tapado", '"portador": "••••"' in res["cuerpo"] and TOKEN_T not in res["texto"], res["cuerpo"][:400])
r = c.put(f"/conectores/{ID_M}", json={"tenant": ORG_A, "nombre": "A mano, renombrado", "auth": {"tipo": "header", "nombre": "Authorization"}}, headers=cab(a_admin))
rev("…editarlo no pide otra vez su credencial, y se le siguen enseñando los mismos parámetros", r.status_code == 200 and en_la_base(ID_M) == de_antes and probar_p("eco", {}, ID_M)["ok"]
    and [p["nombre"] for p in r.json()["operaciones"][0]["parametros"]] == ["authorization", "rfc"], r.text[:300])
r = c.post("/conectores/", json={**alta_t, "nombre": "Sin Bearer", "auth": {"tipo": "header", "nombre": "Authorization", "secreto": TOKEN_T}}, headers=cab(a_admin))
res = probar_p("eco", {}, r.json().get("id", ""))
rev("…y ahí el prefijo no se agrega: es lo que ya hacía", recibidas[-1]["autorizaciones"] == [TOKEN_T], res)
r = con_token(ID_M)
rev("pasar uno de «una cabecera» a «Token Bearer» pide el token: 400 sin él y no cambia nada", r.status_code == 400 and r.json()["detail"].startswith("Falta el token") and en_la_base(ID_M) == de_antes, r.text)
r = con_token(ID_M, secreto=TOKEN_T)
rev("…con él, cambia, y ya no guarda nombre de cabecera", r.status_code == 200 and token_en_base(ID_M) == TOKEN_T and probar_p("saldo", {}, ID_M)["ok"], r.text[:200])
r = c.put(f"/conectores/{ID_M}", json={"tenant": ORG_A, "auth": {"tipo": "header", "nombre": "X-API-Key"}}, headers=cab(a_admin))
rev("al revés, el token no se reutiliza como otra credencial: 400", r.status_code == 400 and token_en_base(ID_M) == TOKEN_T, r.text)
r = c.put(f"/conectores/{ID_M}", json={"tenant": ORG_A, "auth": {"tipo": "none"}}, headers=cab(a_admin))
rev("quitar la autenticación borra el token", r.status_code == 200 and en_la_base(ID_M) == ("none", None, None, None, None), r.text[:200])

# La bitácora, Monitor y la base.
eventos = auditoria.eventos({auditoria.CONNECTOR_CREATED, auditoria.CONNECTOR_UPDATED, auditoria.CONNECTOR_TESTED})
suyos = [e for e in eventos if e.get("conector") == ID_T]
rev("la bitácora dice que es un token Bearer y cuándo cambió, nunca cuál (CA-5)", any(e.get("autenticacion") == "bearer" for e in suyos) and any(e.get("campos") == ["credencial"] for e in suyos)
    and not any(t in json.dumps(eventos, default=str) for t in (TOKEN_T, OTRO_T)), suyos[:3])
panorama = monitor()
rev("Nexus Monitor sabe con qué se autentica, sin el token", TOKEN_T not in panorama["texto"] and OTRO_T not in panorama["texto"]
    and [x["autenticacion"] for o in panorama["organizaciones"] for x in o["conectores"] if x.get("id") == ID_T or x.get("nombre") == "Macro MX"] == ["bearer"], [x for o in panorama["organizaciones"] for x in o["conectores"]][:2])
negadas = 0
for cambio in ("authName = N'Authorization'", "authSecretEncrypted = NULL", "authTokenUrl = N'https://auth.ejemplo.com/token'", "authScopes = N'leer'", "authType = 'token'"):
    try:
        sql.execute(f"UPDATE nexus.connectors SET {cambio} WHERE publicId = ?", ID_T)
    except pyodbc.IntegrityError:
        negadas += 1
rev("la base no deja un «bearer» sin token, ni con nombre de cabecera, dirección o permisos, ni un tipo desconocido", negadas == 5, negadas)

# ── [12] NEX-687: un servidor interno autorizado no se libra de nada más ────
titulo("12 · un servidor interno autorizado tiene los mismos límites (NEX-687)")
# Estar en `CONECTORES_INTERNOS_PERMITIDOS` solo deja pasar la guarda de red. Para comprobar lo demás hace falta que el servidor conteste, y uno que
# resuelve a loopback no pasa ni estando en la lista. Así que la prueba hace de red interna: el nombre resuelve a una dirección privada y lo que se
# conecte a ESA dirección llega a la API de la prueba, por https y con un certificado a ese nombre.
INTERNO, IP_INTERNA = "api.interna.mx", "10.1.2.3"
_NOMBRES_INTERNOS = {INTERNO: IP_INTERNA, "sin-certificado.interna.mx": IP_INTERNA}


def certificado_para(nombre: str, archivo: str) -> bytes:
    """Como `certificado_propio`, pero para un nombre de servidor; con su llave, en `archivo`."""
    llave, sujeto, ahora = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, nombre)]), datetime.now(timezone.utc)
    certificado = (
        x509.CertificateBuilder().subject_name(sujeto).issuer_name(sujeto).public_key(llave.public_key()).serial_number(2)
        .not_valid_before(ahora - timedelta(days=1)).not_valid_after(ahora + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(nombre)]), critical=False).sign(llave, hashes.SHA256())
    ).public_bytes(serialization.Encoding.PEM)
    (RAIZ / archivo).write_bytes(certificado + llave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return certificado


servicio._autoridades().load_verify_locations(cadata=certificado_para(INTERNO, "interno.pem").decode())
tls_interno = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls_interno.load_cert_chain(RAIZ / "interno.pem")
interno = ThreadingHTTPServer(("127.0.0.1", 0), Api)
interno.socket = tls_interno.wrap_socket(interno.socket, server_side=True)
threading.Thread(target=interno.serve_forever, daemon=True).start()
PUERTO_INTERNO = interno.server_address[1]
EN_INTERNO = f"https://{INTERNO}:{PUERTO_INTERNO}"
_resolver_real, _conectar_real = socket.getaddrinfo, socket.create_connection


def _dns_interno(host, puerto, *a, **k):
    if host in _NOMBRES_INTERNOS:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_NOMBRES_INTERNOS[host], puerto))]
    return _resolver_real(host, puerto, *a, **k)


def _red_interna(direccion, *a, **k):
    """La «red interna» de la prueba: lo que va a la dirección privada llega al servidor de aquí."""
    return _conectar_real(("127.0.0.1", direccion[1]) if direccion[0] == IP_INTERNA else direccion, *a, **k)


def operacion_de(ruta: str) -> dict:
    return {"id": "x", "ruta": ruta, "metodo": "GET", "parametros": []}


def dijo(resultado: dict) -> str:
    return resultado.get("error") or ""


def descarga(ruta: str) -> str:
    """Lo que dice `descargar_spec` de esa ruta del servidor interno: el título de lo que trajo, o el motivo del rechazo."""
    servicio.limite._llamadas.clear()
    try:
        return "trajo: " + json.loads(servicio.descargar_spec(ORG_A, EN_INTERNO + ruta))["info"]["title"]
    except servicio.Rechazo as exc:
        return str(exc)


FILA_INTERNA = {"baseUrl": EN_INTERNO + "/v1", "authType": "none"}
_lista_previa, _local_previo, _espera_previa = config.CONECTORES_INTERNOS_PERMITIDOS, config.WEBHOOKS_PERMITIR_LOCAL, servicio.TIMEOUT_S
socket.getaddrinfo, socket.create_connection = _dns_interno, _red_interna
config.WEBHOOKS_PERMITIR_LOCAL = True  # los saltos de `/salto/N` terminan en la API de la prueba, que está en 127.0.0.1
try:
    config.CONECTORES_INTERNOS_PERMITIDOS = frozenset()
    recibidas.clear()
    x = servicio.ejecutar(FILA_INTERNA, operacion_de("/lista"), {})
    rev("fuera de la lista no se le llama: es red interna", not x["ok"] and x["estatus"] is None and "red interna" in dijo(x) and not recibidas, (x["error"], len(recibidas)))

    config.CONECTORES_INTERNOS_PERMITIDOS = frozenset({INTERNO, "sin-certificado.interna.mx"})
    x = servicio.ejecutar(FILA_INTERNA, operacion_de("/lista"), {})
    rev("en la lista, la llamada llega (a la dirección privada, con su nombre) y responde 200",
        x["ok"] and x["estatus"] == 200 and len(recibidas) == 1 and recibidas[-1]["cabeceras"].get("host") == f"{INTERNO}:{PUERTO_INTERNO}", (x["error"], recibidas[-1:]))
    x = servicio.ejecutar({**FILA_INTERNA, "baseUrl": f"http://{INTERNO}:{PUERTO_INTERNO}/v1"}, operacion_de("/lista"), {})
    rev("…pero por http no: se le pide https como a cualquiera", not x["ok"] and x["estatus"] is None and "https" in dijo(x) and len(recibidas) == 1, (x["error"], len(recibidas)))
    x = servicio.ejecutar({**FILA_INTERNA, "baseUrl": f"https://sin-certificado.interna.mx:{PUERTO_INTERNO}/v1"}, operacion_de("/lista"), {})
    rev("…y su certificado tiene que ser de ese nombre: otro autorizado que contesta con uno ajeno se rechaza",
        not x["ok"] and x["estatus"] is None and "certificado" in dijo(x).lower() and len(recibidas) == 1, (x["error"], len(recibidas)))

    x = servicio.ejecutar(FILA_INTERNA, operacion_de("/mudado"), {})
    rev("al probar, su redirección NO se sigue y se dice a dónde iba",
        x["estatus"] == 302 and "redirección (302)" in dijo(x) and "127.0.0.1:1/otro" in dijo(x) and len(recibidas) == 2, (x["error"], len(recibidas)))
    rev("al descargar una especificación se siguen hasta 3 redirecciones", descarga("/salto/3") == "trajo: Clima de prueba", descarga("/salto/3"))
    rev("…con 4 se detiene y lo dice", "redirige demasiadas veces" in descarga("/salto/4"), descarga("/salto/4"))
    rev("…y cada una pasa por la guarda: estar autorizado no autoriza a dónde manda (otra dirección interna se rechaza)", "red interna" in descarga("/salto-interno"), descarga("/salto-interno"))

    grande = servicio._pedir(f"{EN_INTERNO}/v1/clima-pesado/{servicio.MAX_BYTES_RESPUESTA + 5000}")
    x = servicio.ejecutar(FILA_INTERNA, operacion_de(f"/clima-pesado/{servicio.MAX_BYTES_RESPUESTA + 5000}"), {})
    rev("su respuesta también se lee hasta 1 MB y se marca recortada", len(grande["cuerpo"]) == servicio.MAX_BYTES_RESPUESTA == 1024 * 1024 and grande["recortado"]
        and x["ok"] and x["recortado"] and len(x["cuerpo"]) == servicio.MAX_CARACTERES_RESPUESTA, (len(grande["cuerpo"]), grande["recortado"], x["recortado"], len(x["cuerpo"] or "")))
    servicio.TIMEOUT_S = 0.5
    x = servicio.ejecutar(FILA_INTERNA, operacion_de("/callada"), {})
    servicio.TIMEOUT_S = _espera_previa
    rev("se le esperan los mismos 15 segundos (aquí, medio) y se dice", _espera_previa == 15 and x["estatus"] is None and "no respondió en 0.5 segundos" in dijo(x), (_espera_previa, x["error"]))
    time.sleep(1.2)  # que la API de la prueba termine esa antes de seguir

    # El tope por minuto, por la ruta: un conector de verdad con la URL base en el servidor autorizado.
    r = c.post("/conectores/", json={**alta, "nombre": "Interno autorizado", "urlBase": EN_INTERNO + "/v1", "auth": {"tipo": "none"}}, headers=cab(a_admin))
    ID_AUTORIZADO = r.json().get("id", "") if r.status_code == 201 else ""
    servicio.limite._llamadas.clear()
    recibidas.clear()
    r = c.post(f"/conectores/{ID_AUTORIZADO}/probar", json={"tenant": ORG_A, "operacion": "get_mudado", "parametros": {}}, headers=cab(a_admin))
    rev("por la ruta, «Probar» contra el servidor autorizado: 302 sin seguirla",
        r.status_code == 200 and r.json()["estatus"] == 302 and "redirección" in r.json()["error"] and len(recibidas) == 1, r.text[:300])
    servicio.limite._llamadas[ORG_A] = deque([time.monotonic()] * 29)  # como si la organización llevara 29 en el último minuto
    recibidas.clear()
    respuestas = [c.post(f"/conectores/{ID_AUTORIZADO}/probar", json=LISTA, headers=cab(a_admin)) for _ in range(2)]
    rev("sus llamadas cuentan en el mismo tope de 30 por minuto de la organización: la 30 sale y la 31 no (429, y no se llama)",
        [x.status_code for x in respuestas] == [200, 429] and respuestas[0].json()["estatus"] == 200 and "último minuto" in respuestas[1].json()["detail"] and len(recibidas) == 1,
        ([x.status_code for x in respuestas], respuestas[1].text[:200], len(recibidas)))
    try:
        servicio.descargar_spec(ORG_A, EN_INTERNO + "/openapi.json")
        sobro = "pasó"
    except servicio.Limite as exc:
        sobro = str(exc)
    rev("…y una descarga de su especificación tampoco sale ya: pruebas y descargas van juntas", "último minuto" in sobro and len(recibidas) == 1, (sobro, len(recibidas)))
finally:
    servicio.limite._llamadas.clear()
    servicio.TIMEOUT_S = _espera_previa
    config.CONECTORES_INTERNOS_PERMITIDOS, config.WEBHOOKS_PERMITIR_LOCAL = _lista_previa, _local_previo
    socket.getaddrinfo, socket.create_connection = _resolver_real, _conectar_real
    interno.shutdown()

servidor.shutdown()
print("\n" + ("TODO EN VERDE" if not fallos else f"{fallos} FALLA(S)"))
sys.exit(1 if fallos else 0)

"""¿Los procesos del motor de reglas viven en el servidor, por organización, y el dibujo se guarda entero?

    .venv/Scripts/python verificar_procesos.py

OFFLINE y sin tocar nada tuyo, como los demás `verificar_*`: el almacén es una carpeta temporal.

Lo que se prueba:

- crear, leer, guardar y borrar un proceso; lo ve TODA la organización (no solo quien lo creó) y ninguna otra;
- dos personas editando lo mismo: la segunda recibe 409 con la revisión vigente y no pisa nada;
- un proceso de otra organización responde como si no existiera (404), y su tenant, 403 `sin_acceso`;
- lo que no es un proceso (id raro, sin nombre, nodos de un tipo inventado, cables a nodos que no existen, ids repetidos, posiciones
  absurdas, enorme) se rechaza, y lo que el servidor pone no se puede forzar;
- lo que se guarda sale LIMPIO: del nodo y del cable solo lo que el lienzo necesita;
- crear y borrar dejan rastro con quién; guardar a secas, no;
- (2026-11-05) un proceso ya NO se liga a ningún tipo (se quitaron los expedientes virtuales): si un cliente viejo todavía manda
  `datos.tipoExpedienteVirtualId` —válido, inexistente o basura— se ignora (se guarda igual, sin él), no viaja al JSON guardado ni se devuelve, ni de lo que
  el almacén traía guardado de antes; `resultado_conectado` sigue pidiendo el nodo, una regla y su punto «a»;
- (2026-12-17, NEX-663) «Alguna fila coincide» se guarda solo bien conectada: con un grupo en «Valor», un campo suelto en «Filas» o una columna que el grupo
  no tiene responde 400 y no guarda nada; lo que falta, y lo que ya estaba guardado cuando cambió la biblioteca, sí se guarda;
- (NEX-641) la documentación de la API dice que los valores fijos van como texto, y su ejemplo se puede guardar tal cual.

Con `--sql` corre LO MISMO contra SQL Server (migración `0005`, contenedor desechable de `pruebas_sql.py`); lo que lee el JSONL a mano se
salta ahí.

    .venv/Scripts/python verificar_procesos.py --sql
"""

import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
# Desde el 2026-11-11 todo se guarda en SQL Server (ya no hay camino JSONL): esta prueba corre SIEMPRE contra uno desechable, y `--sql` ya
# no hace falta (se acepta y no cambia nada). ANTES de importar la app: `config.py` lee el entorno una sola vez.
import pruebas_sql  # noqa: E402

BASE_SQL = pruebas_sql.preparar()

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-procesos-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auth, usuarios  # noqa: E402

fallos = 0


def rev(descripcion: str, ok: bool, extra: str = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + extra if extra and not ok else ''}")
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n=== {t} ===")


def cab(bearer: str | None = None, servicio: bool = True) -> dict:
    return {**({"x-api-key": SERVICIO} if servicio else {}), **({"Authorization": f"Bearer {bearer}"} if bearer else {})}


c = TestClient(app)

def entrar(correo: str, contrasena: str) -> dict:
    r = c.post("/auth/login", json={"email": correo, "password": contrasena, "ip": "127.0.0.1", "userAgent": "verificar"}, headers=cab())
    assert r.status_code == 200, r.text
    return r.json()


def con_primer_acceso(correo: str, temporal: str, definitiva: str) -> str:
    s = entrar(correo, temporal)
    r = c.post("/auth/contrasena", json={"nueva": definitiva, "confirmacion": definitiva}, headers=cab(s["accessToken"]))
    assert r.status_code == 200, r.text
    return entrar(correo, definitiva)["accessToken"]


def nuevo_id() -> str:
    return "proceso-" + uuid.uuid4().hex


def nodo_tipo(nodo_id: str, tipo_id: str, x: float = 0, y: float = 0) -> dict:
    return {"id": nodo_id, "type": "tipo-documental", "position": {"x": x, "y": y}, "data": {"tipoId": tipo_id}}


def nodo_op(nodo_id: str, operador: str, a: str = "", b: str = "", x: float = 300, y: float = 0) -> dict:
    return {"id": nodo_id, "type": "operador", "position": {"x": x, "y": y}, "data": {"operador": operador, "a": a, "b": b}}


def cable(origen: str, salida: str | None, destino: str, entrada: str | None) -> dict:
    return {"id": f"xy-edge__{origen}{salida}-{destino}{entrada}", "source": origen, "sourceHandle": salida, "target": destino, "targetHandle": entrada}


def proceso(nombre: str, **extra) -> dict:
    """Un proceso con dos documentos y una regla: el rfc del acta IGUAL al rfc de la constancia."""
    return {
        "nombre": nombre,
        "descripcion": f"Descripción de {nombre}",
        "nodos": [nodo_tipo("tipo-acta", "tipo-aaaa1111"), nodo_tipo("tipo-const", "tipo-bbbb2222", y=400), nodo_op("operador-1", "igual", "AB1", "ab1")],
        "aristas": [cable("tipo-acta", "rfc", "operador-1", "a"), cable("tipo-const", "rfc", "operador-1", "b")],
        **extra,
    }


def guardar(bearer: str, tenant: str, proceso_id: str, datos: dict, revision: int):
    return c.put(f"/procesos/{proceso_id}", json={"tenant": tenant, "revision": revision, "datos": datos}, headers=cab(bearer))


def listar(bearer: str, tenant: str):
    return c.get("/procesos/", params={"tenant": tenant}, headers=cab(bearer))


def ids(bearer: str, tenant: str) -> list[str]:
    return [p["id"] for p in listar(bearer, tenant).json()["procesos"]]


def auditoria(accion: str) -> list[dict]:
    # Por el servicio y no leyendo el JSONL: con --sql la bitácora vive en nexus.auditEvents (migración 0006).
    from servicios import auditoria as bitacora

    return bitacora.eventos({accion})


def crear_organizacion(bearer_super: str, nombre: str, correo: str, contrasena: str) -> tuple[str, str]:
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Admin", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], contrasena)


try:
    titulo("0 · Montaje: dos organizaciones (la primera con dos personas) y el administrador de plataforma")
    temporal_super = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal_super))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal_super, "Cobre-Lento-Azul-47!")
    org_a, a_admin = crear_organizacion(bearer_super, "Alfa", "rita@ejemplo.com", "Rumbo-Sereno-Azul-47!")
    org_b, b_admin = crear_organizacion(bearer_super, "Beta", "beto@ejemplo.com", "Rumbo-Sereno-Rojo-48!")
    # Supervisor y no Operador: desde NEX-472 (2026-10-22) solo Administrador y Supervisor editan esto (`verificar_roles.py` prueba al resto).
    r = c.post("/usuarios/", json={"nombre": "Omar", "apellidoPaterno": "Supervisor", "email": "omar@ejemplo.com", "rol": "SUPERVISOR"}, headers=cab(a_admin))
    assert r.status_code == 201, r.text
    a_otra = con_primer_acceso("omar@ejemplo.com", r.json()["contrasenaTemporal"], "Cielo-Abierto-Verde-52!")
    guid_rita = usuarios.para_login("rita@ejemplo.com")["guid"]
    guid_omar = usuarios.para_login("omar@ejemplo.com")["guid"]
    rev("hay dos organizaciones distintas y tres personas con sesión", org_a != org_b and a_admin and b_admin and a_otra)

    titulo("1 · Crear, leer, guardar y borrar")
    p1 = nuevo_id()
    r = guardar(a_admin, org_a, p1, proceso("Alta de cliente"), 0)
    rev("crear (revisión 0) responde 200 con revisión 1", r.status_code == 200 and r.json()["revision"] == 1, r.text[:200])
    d = r.json()
    rev("devuelve el proceso con su id dentro de `datos` y quién lo creó", d["datos"]["id"] == p1 and d["creadoPor"] == guid_rita and d["modificadoPor"] == guid_rita and d["creadoEn"], str(d)[:300])
    r = listar(a_admin, org_a)
    rev("aparece en la lista de su organización", r.status_code == 200 and ids(a_admin, org_a) == [p1], r.text[:200])
    guardado = r.json()["procesos"][0]["datos"]
    rev("el dibujo vuelve idéntico: nombre, nodos y cables", guardado["nombre"] == "Alta de cliente" and len(guardado["nodos"]) == 3 and len(guardado["aristas"]) == 2)
    rev("los valores de ejemplo de la regla se conservan", guardado["nodos"][2]["data"] == {"operador": "igual", "a": "AB1", "b": "ab1"}, str(guardado["nodos"][2]))
    rev("y las posiciones", guardado["nodos"][1]["position"] == {"x": 0, "y": 400})

    titulo("2 · Lo ve TODA la organización, y ninguna otra")
    rev("otra persona de la misma organización lo ve", ids(a_otra, org_a) == [p1])
    rev("la otra organización tiene su lista vacía", ids(b_admin, org_b) == [])
    r = listar(b_admin, org_a)
    rev("pedir la lista de OTRA organización: 403 sin_acceso", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_acceso", r.text[:200])
    rev("y no dice nada de la organización ajena", "Alfa" not in r.text and org_a not in r.text, r.text[:200])

    titulo("3 · Otra persona lo edita; el creador se conserva")
    editado = proceso("Alta de cliente")
    editado["nodos"][2] = nodo_op("operador-1", "igual", "AB1", "xyz")
    r = guardar(a_otra, org_a, p1, editado, 1)
    rev("guardar sobre la revisión vigente: 200 y revisión 2", r.status_code == 200 and r.json()["revision"] == 2, r.text[:200])
    d = r.json()
    rev("`modificadoPor` es quien lo editó y `creadoPor` sigue siendo quien lo creó", d["modificadoPor"] == guid_omar and d["creadoPor"] == guid_rita, str(d)[:300])
    rev("lo editado quedó", listar(a_admin, org_a).json()["procesos"][0]["datos"]["nodos"][2]["data"]["b"] == "xyz")

    titulo("4 · Dos personas a la vez: no se pisa nada")
    r = guardar(a_admin, org_a, p1, proceso("Editado por Rita"), 1)
    rev("guardar sobre una revisión vieja: 409", r.status_code == 409, r.text[:200])
    det = r.json()["detail"]
    rev("trae la revisión vigente para volver a leer", det.get("codigo") == "conflicto" and det.get("revisionActual") == 2, str(det))
    rev("y NO se guardó: sigue lo de la otra persona", listar(a_admin, org_a).json()["procesos"][0]["datos"]["nombre"] == "Alta de cliente")
    r = guardar(a_admin, org_a, p1, proceso("Otro"), 0)
    rev("crear con un id que YA existe: 409 con su revisión", r.status_code == 409 and r.json()["detail"]["revisionActual"] == 2, r.text[:200])

    titulo("5 · El de otra organización responde como si no existiera")
    r = guardar(b_admin, org_b, p1, proceso("Robado"), 2)
    rev("editar un id AJENO, con la revisión correcta: 404", r.status_code == 404, r.text[:200])
    r2 = guardar(b_admin, org_b, nuevo_id() + "x", proceso("Nada"), 3)
    rev("es la MISMA respuesta que para uno que no existe", r2.status_code == 404 and r2.json() == r.json(), f"{r.text[:100]} | {r2.text[:100]}")
    r = guardar(b_admin, org_b, p1, proceso("Colado"), 0)
    rev("crear con un id que es de otra organización: 409 sin decir de quién", r.status_code == 409 and r.json()["detail"].get("revisionActual") is None, r.text[:200])
    r = c.delete(f"/procesos/{p1}", params={"tenant": org_b}, headers=cab(b_admin))
    rev("borrar un id ajeno: 404", r.status_code == 404, r.text[:200])
    r = guardar(b_admin, org_a, p1, proceso("Cruzado"), 2)
    rev("escribir poniendo el tenant de OTRA: 403 sin_acceso", r.status_code == 403, r.text[:200])
    rev("nada de lo anterior tocó el proceso de la primera", listar(a_admin, org_a).json()["procesos"][0]["datos"]["nombre"] == "Alta de cliente" and ids(b_admin, org_b) == [])
    intentos = auditoria("CROSS_TENANT_ACCESS")
    rev("los intentos con el tenant ajeno quedan en la bitácora", len(intentos) >= 2 and all(i.get("recurso") == "proceso" for i in intentos), str(intentos[-1:]))

    titulo("6 · Sin llave o sin persona, no pasa nada")
    rev("sin Bearer: 401", c.get("/procesos/", params={"tenant": org_a}, headers=cab()).status_code == 401)
    rev("sin llave de servicio: 401", c.get("/procesos/", params={"tenant": org_a}, headers=cab(a_admin, servicio=False)).status_code == 401)
    rev("escribir sin Bearer: 401", c.put(f"/procesos/{p1}", json={"tenant": org_a, "revision": 2, "datos": proceso("x")}, headers=cab()).status_code == 401)
    rev("borrar sin Bearer: 401", c.delete(f"/procesos/{p1}", params={"tenant": org_a}, headers=cab()).status_code == 401)

    titulo("7 · Lo que no es un proceso se rechaza")

    def rechaza(que: str, datos: dict | None = None, proceso_id: str | None = None, revision: int = 0, texto: str | None = None) -> None:
        r = guardar(a_admin, org_a, proceso_id or nuevo_id(), datos if datos is not None else proceso("Malo"), revision)
        rev(f"{que}: 400", r.status_code == 400 and (texto is None or texto in r.text), f"{r.status_code} {r.text[:200]}")

    rechaza("un id con mayúsculas y espacios", proceso_id="Proceso Raro")
    rechaza("un id que no empieza con «proceso-»", proceso_id="tipo-" + uuid.uuid4().hex)
    rechaza("un id demasiado corto", proceso_id="proceso-ab")
    rechaza("sin nombre", {**proceso("x"), "nombre": "   "})
    rechaza("con un nombre de más de 200 caracteres", {**proceso("x"), "nombre": "a" * 201})
    rechaza("con una descripción que no es texto", {**proceso("x"), "descripcion": 5})
    rechaza("sin la lista de nodos", {k: v for k, v in proceso("x").items() if k != "nodos"})
    rechaza("sin la lista de cables", {k: v for k, v in proceso("x").items() if k != "aristas"})
    rechaza("con los nodos como diccionario", {**proceso("x"), "nodos": {}})
    rechaza("con un nodo que no es un objeto", {**proceso("x"), "nodos": ["nodo"]})
    n = proceso("x")
    n["nodos"][0]["type"] = "marciano"
    rechaza("con un nodo de un tipo que no existe", n, texto="tipo que no existe")
    n = proceso("x")
    del n["nodos"][0]["position"]
    rechaza("con un nodo sin posición", n, texto="posición")
    for malo in (True, "10", None, 10**9, -(10**9)):
        n = proceso("x")
        n["nodos"][0]["position"]["x"] = malo
        rechaza(f"con una posición absurda ({malo!r})", n)
    n = proceso("x")
    n["nodos"][0]["data"] = {}
    rechaza("con un nodo de documento sin su tipo", n)
    n = proceso("x")
    n["nodos"][2]["data"]["operador"] = ""
    rechaza("con un operador sin nombre", n)
    n = proceso("x")
    n["nodos"][2]["data"]["a"] = 5
    rechaza("con un valor de ejemplo que no es texto", n)
    n = proceso("x")
    n["nodos"][2]["data"]["a"] = "x" * 5001
    rechaza("con un valor de ejemplo demasiado largo (más de 5000 caracteres)", n)
    n = proceso("x")
    n["nodos"].append({"id": "constante-1", "type": "constante", "position": {"x": 0, "y": 0}, "data": {"familia": "numero", "valor": "2"}})
    n["nodos"][-1]["data"]["familia"] = "marciano"
    rechaza("con un valor fijo de una clase que no existe", n, texto="clase")
    # NEX-641 «BS-16»: un sí/no o un número de JSON ya se acepta (se guarda como texto, más abajo); una lista o un objeto no, y el mensaje dice el formato.
    n["nodos"][-1]["data"] = {"familia": "numero", "valor": [2]}
    rechaza("con un valor fijo que es una lista", n, texto="va como texto")
    n["nodos"][-1]["data"] = {"familia": "booleano", "valor": {"si": True}}
    rechaza("con un valor fijo que es un objeto", n, texto="va como texto")
    n["nodos"][-1]["data"] = {"familia": "numero", "valor": None}
    rechaza("con un valor fijo nulo", n, texto="va como texto")
    n["nodos"][-1]["data"] = {"valor": "2"}
    rechaza("con un valor fijo sin su clase", n)
    n["nodos"][-1]["data"] = {"familia": "texto", "valor": "x" * 501}
    rechaza("con un valor fijo demasiado largo", n)
    n = proceso("x")
    n["nodos"][1]["id"] = "tipo-acta"
    rechaza("con dos nodos del mismo id", n, texto="mismo identificador")
    n = proceso("x")
    n["aristas"][0]["target"] = "operador-99"
    rechaza("con un cable a un nodo que no existe", n, texto="no existe")
    n = proceso("x")
    n["aristas"][0]["source"] = "fantasma"
    rechaza("con un cable que sale de un nodo que no existe", n, texto="no existe")
    n = proceso("x")
    n["aristas"][1]["id"] = n["aristas"][0]["id"]
    rechaza("con dos cables del mismo id", n, texto="mismo identificador")
    n = proceso("x")
    n["aristas"][0]["id"] = ""
    rechaza("con un cable sin id", n)
    n = proceso("x")
    n["aristas"][0]["sourceHandle"] = 7
    rechaza("con el punto de un cable que no es texto", n)
    n = proceso("x")
    n["nodos"] = [nodo_tipo(f"tipo-{i}", "tipo-aaaa1111") for i in range(301)]
    n["aristas"] = []
    rechaza("con 301 nodos", n, texto="demasiado grande")
    n = proceso("x")
    n["aristas"] = [cable("tipo-acta", f"campo{i}", "operador-1", "a") for i in range(601)]
    rechaza("con 601 cables", n, texto="demasiado grande")
    n = proceso("x")
    n["extra"] = "x" * 1_100_000
    rechaza("enorme (más de 1 MB)", n, texto="demasiado grande")
    r = guardar(a_admin, org_a, nuevo_id(), proceso("x"), -1)
    rev("con una revisión negativa: rechazada", r.status_code in (400, 422), r.text[:200])
    r = c.put(f"/procesos/{nuevo_id()}", json={"tenant": org_a, "revision": 0, "datos": "no"}, headers=cab(a_admin))
    rev("con los datos que no son un objeto: rechazado", r.status_code in (400, 422), r.text[:200])
    rev("nada de lo anterior se guardó", ids(a_admin, org_a) == [p1])

    titulo("8 · Lo que el servidor pone no se puede forzar; lo que sobra se descarta")
    p2 = nuevo_id()
    forzado = proceso("Forzado", revision=99, creadoPor="otra-persona", creadoEn="2000-01-01T00:00:00Z", modificadoPor="x", modificadoEn="y", tenant="otra-org", meta={"x": 1})
    r = guardar(a_admin, org_a, p2, forzado, 0)
    d = r.json()
    rev("se guarda, pero con lo que pone el servidor", r.status_code == 200 and d["revision"] == 1 and d["creadoPor"] == guid_rita and d["creadoEn"] != "2000-01-01T00:00:00Z", str(d)[:300])
    rev("y lo reservado no se cuela dentro de `datos`", not ({"revision", "creadoPor", "creadoEn", "modificadoPor", "modificadoEn", "tenant", "meta"} & set(d["datos"])), str(d["datos"].keys()))
    rev("el proceso es de la organización de quien lo guardó, no de la que dijo el cuerpo", ids(a_admin, org_a).count(p2) == 1 and p2 not in ids(b_admin, org_b))
    sucio = proceso("Sucio")
    sucio["nodos"][0].update({"measured": {"width": 288, "height": 400}, "selected": True, "dragging": False, "zIndex": 4, "internals": {"x": 1}})
    sucio["nodos"][0]["data"]["basura"] = "x"
    sucio["nodos"][2]["data"]["resultado"] = "pasa"
    sucio["aristas"][0].update({"selected": True, "animated": False, "style": "stroke: red", "type": "default"})
    sucio["vista"] = {"x": 10, "y": 20, "zoom": 0.8}
    p3 = nuevo_id()
    r = guardar(a_admin, org_a, p3, sucio, 0)
    d = r.json()["datos"]
    rev("del nodo solo se guardan id, tipo, posición y sus datos", set(d["nodos"][0]) == {"id", "type", "position", "data"}, str(d["nodos"][0]))
    rev("de los datos de un nodo solo lo que el lienzo usa", d["nodos"][0]["data"] == {"tipoId": "tipo-aaaa1111"} and set(d["nodos"][2]["data"]) == {"operador", "a", "b"}, str(d["nodos"]))
    rev("del cable solo id, origen, destino y sus dos puntos", set(d["aristas"][0]) == {"id", "source", "sourceHandle", "target", "targetHandle"}, str(d["aristas"][0]))
    rev("lo demás que mandó la pantalla (la vista) se conserva en `datos`", d.get("vista") == {"x": 10, "y": 20, "zoom": 0.8})
    # `activo` lo marca la lista de procesos del front (2026-10-29). El back no lo interpreta, pero el front depende de que lo conserve
    # (también el `false`) y de poder cambiarlo con un guardado normal sobre la revisión que leyó: si algún día `_validar` descarta lo
    # desconocido, activar y desactivar fallaría en silencio.
    r = guardar(a_admin, org_a, p3, {**d, "activo": False}, 1)
    rev("`activo: false` (lo marca la lista de procesos del front) se conserva al guardar", r.status_code == 200 and r.json()["datos"].get("activo") is False and r.json()["revision"] == 2, r.text[:200])
    leido = next(x for x in listar(a_admin, org_a).json()["procesos"] if x["id"] == p3)
    rev("y al leer la lista, con su dibujo intacto", leido["datos"].get("activo") is False and leido["datos"]["nodos"] == d["nodos"] and leido["datos"]["aristas"] == d["aristas"])
    r = guardar(a_admin, org_a, p3, {**leido["datos"], "activo": True}, leido["revision"])
    rev("y se vuelve a cambiar con un guardado normal (activo: true, revisión 3)", r.status_code == 200 and r.json()["datos"].get("activo") is True and r.json()["revision"] == 3, r.text[:200])

    titulo("8b · Las listas: operadores de listas, valores fijos y muestras de varios renglones")
    listas = proceso("Socios")
    muestra_larga = "\n".join(f"Socio número {i}" for i in range(200))  # unos 3 KB: una lista de ejemplo
    listas["nodos"] += [
        {"id": "operador-2", "type": "operador", "position": {"x": 700, "y": 10}, "data": {"operador": "cantidad", "a": muestra_larga, "b": "", "resultado": "200"}},
        {"id": "constante-1", "type": "constante", "position": {"x": 700, "y": 300}, "data": {"familia": "numero", "valor": "2", "basura": "x"}, "selected": True},
        {"id": "operador-3", "type": "operador", "position": {"x": 1000, "y": 10}, "data": {"operador": "mayor"}},
        # «Entre» (2026-11-10): la única regla con TRES entradas; su tercera muestra va en `c`. Otro operador que la mande no la guarda.
        {"id": "operador-4", "type": "operador", "position": {"x": 1300, "y": 10}, "data": {"operador": "entre", "a": "2026-06-15", "b": "2026-01-01", "c": "2026-12-31"}},
        {"id": "operador-5", "type": "operador", "position": {"x": 1600, "y": 10}, "data": {"operador": "entre"}},
        {"id": "operador-6", "type": "operador", "position": {"x": 1900, "y": 10}, "data": {"operador": "igual", "a": "x", "b": "y", "c": "no va"}},
        # «Antigüedad contra hoy» (2026-11-10): guarda su `maximo` y su `unidad` (3 meses si no trae); el `hoy` de ejemplo del lienzo NO se guarda.
        {"id": "operador-7", "type": "operador", "position": {"x": 2200, "y": 10}, "data": {"operador": "antiguedad", "a": "2026-09-10", "b": "", "maximo": 90, "unidad": "dias", "hoy": "2026-11-04"}},
        {"id": "operador-8", "type": "operador", "position": {"x": 2500, "y": 10}, "data": {"operador": "antiguedad"}},
        {"id": "operador-9", "type": "operador", "position": {"x": 2800, "y": 10}, "data": {"operador": "mayor", "a": "1", "b": "2", "maximo": 5, "unidad": "dias"}},
        # «Igual a» (NEX-579, 2026-11-20): su casilla «Ignorar mayúsculas, acentos, guiones y espacios» se guarda SOLO activada; otro operador no la guarda.
        {"id": "operador-10", "type": "operador", "position": {"x": 3100, "y": 10}, "data": {"operador": "igual", "a": "ABC-123-D", "b": "abc123d", "ignorarEscritura": True}},
        {"id": "operador-11", "type": "operador", "position": {"x": 3400, "y": 10}, "data": {"operador": "igual", "a": "x", "b": "y", "ignorarEscritura": False}},
        {"id": "operador-12", "type": "operador", "position": {"x": 3700, "y": 10}, "data": {"operador": "distinto", "a": "x", "b": "y", "ignorarEscritura": True}},
        # «Fechas con tolerancia» (NEX-646, 2026-12-10): guarda su `tolerancia` en días (0 si no trae); otro operador que la mande no la guarda.
        {"id": "operador-13", "type": "operador", "position": {"x": 4000, "y": 10}, "data": {"operador": "fechas_tolerancia", "a": "2026-09-19", "b": "2026-09-21", "tolerancia": 3, "c": "no va", "maximo": 5, "hoy": "2026-11-04"}},
        {"id": "operador-14", "type": "operador", "position": {"x": 4300, "y": 10}, "data": {"operador": "fechas_tolerancia"}},
        {"id": "operador-15", "type": "operador", "position": {"x": 4600, "y": 10}, "data": {"operador": "fechas_tolerancia", "tolerancia": 0}},
        {"id": "operador-16", "type": "operador", "position": {"x": 4900, "y": 10}, "data": {"operador": "fechas_tolerancia", "tolerancia": 9999}},
        {"id": "operador-17", "type": "operador", "position": {"x": 5200, "y": 10}, "data": {"operador": "igual", "a": "x", "b": "y", "tolerancia": 3}},
        {"id": "operador-18", "type": "operador", "position": {"x": 5500, "y": 10}, "data": {"operador": "dias_entre", "a": "2026-09-19", "b": "2026-09-21", "tolerancia": 3}},
        # Las cuentas (NEX-647, 2026-12-10): sumar, restar, multiplicar, dividir y porcentaje. Se guardan como cualquier operador de dos entradas:
        # sus dos muestras y nada más (ni el número que calcularon, ni `c`, ni la tolerancia, ni el máximo).
        {"id": "operador-19", "type": "operador", "position": {"x": 5800, "y": 10}, "data": {"operador": "sumar", "a": "$1,000.10", "b": "2,000.20", "resultado": "3000.3", "c": "no va"}},
        {"id": "operador-20", "type": "operador", "position": {"x": 6100, "y": 10}, "data": {"operador": "restar", "a": "12500000.50", "b": "8250000.25", "tolerancia": 3}},
        {"id": "operador-21", "type": "operador", "position": {"x": 6400, "y": 10}, "data": {"operador": "multiplicar", "a": "3000.3", "b": "1.16", "maximo": 5, "unidad": "dias"}},
        {"id": "operador-22", "type": "operador", "position": {"x": 6700, "y": 10}, "data": {"operador": "dividir", "a": "8250000.25", "b": "0", "ignorarEscritura": False}},
        {"id": "operador-23", "type": "operador", "position": {"x": 7000, "y": 10}, "data": {"operador": "porcentaje", "nombre": "  10 % del contrato  "}},
        # «Números con tolerancia» (NEX-648, 2026-12-10): guarda su `tolerancia` en % de la referencia (0 a 100, dos decimales; 0 si no trae).
        {"id": "operador-24", "type": "operador", "position": {"x": 7300, "y": 10}, "data": {"operador": "numeros_tolerancia", "a": "$109,333,200.00", "b": "$107,400,000.00", "tolerancia": 5, "c": "no va", "maximo": 5, "minimo": 50}},
        {"id": "operador-25", "type": "operador", "position": {"x": 7600, "y": 10}, "data": {"operador": "numeros_tolerancia"}},
        {"id": "operador-26", "type": "operador", "position": {"x": 7900, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": 2.5}},
        {"id": "operador-27", "type": "operador", "position": {"x": 8200, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": 100}},
        {"id": "operador-28", "type": "operador", "position": {"x": 8500, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": 5.0}},
        {"id": "operador-29", "type": "operador", "position": {"x": 8800, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": 0.1 + 0.2}},
        {"id": "operador-30", "type": "operador", "position": {"x": 9100, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": 99.99, "nombre": " RF-15 "}},
        # «CLABE válida» (NEX-649): no tiene nada propio que guardar; lo que no es suyo (una tolerancia, un mínimo) no se guarda.
        {"id": "operador-31", "type": "operador", "position": {"x": 9400, "y": 10}, "data": {"operador": "clabe", "a": "032 180 00011835971 9", "b": "", "tolerancia": 5, "minimo": 50, "c": "no va"}},
        {"id": "operador-32", "type": "operador", "position": {"x": 9700, "y": 10}, "data": {"operador": "clabe", "nombre": " V-09 "}},
        # «Alguna fila coincide» (NEX-651): sus tres muestras (filas, valor, «y también»), sus dos columnas tal cual y su casilla; nada de lo que no es suyo.
        {"id": "operador-33", "type": "operador", "position": {"x": 10000, "y": 10}, "data": {"operador": "fila_coincide", "nombre": " V-03 ", "a": "LUIS PÉREZ | cónyuge\nEMILIO RAMÍREZ | hijo", "b": "LUIS PÉREZ", "c": "cónyuge", "columnaB": "Nombre completo", "columnaC": "Parentesco", "ignorarEscritura": True, "tolerancia": 5, "minimo": 50}},
        {"id": "operador-34", "type": "operador", "position": {"x": 10300, "y": 10}, "data": {"operador": "fila_coincide", "columnaB": "  ", "columnaC": "", "ignorarEscritura": False}},
        {"id": "operador-35", "type": "operador", "position": {"x": 10600, "y": 10}, "data": {"operador": "alguno", "a": "x", "b": "x", "columnaB": "Nombre completo", "ignorarEscritura": True, "c": "no va"}},
    ]
    listas["aristas"] += [cable("operador-2", "resultado", "operador-3", "a"), cable("constante-1", "valor", "operador-3", "b")]
    p5 = nuevo_id()
    r = guardar(a_admin, org_a, p5, listas, 0)
    rev("un proceso con una cantidad, un valor fijo y una comparación se guarda", r.status_code == 200, r.text[:200])
    d = r.json()["datos"]
    cant = next(n for n in d["nodos"] if n["id"] == "operador-2")
    fijo = next(n for n in d["nodos"] if n["id"] == "constante-1")
    rev("la muestra de varios renglones (unos 3 KB) se conserva entera", cant["data"]["a"] == muestra_larga and len(muestra_larga) > 2500, str(len(cant["data"]["a"])))
    rev("el valor fijo guarda solo su clase y su valor", fijo["data"] == {"familia": "numero", "valor": "2"} and set(fijo) == {"id", "type", "position", "data"}, str(fijo))
    # NEX-641 «BS-16» (reporte de Alexis, 2026-12-07): por API, `true` sin comillas daba 400 «Un valor fijo no es válido».
    for i, (familia, valor, texto) in enumerate((("booleano", True, "true"), ("booleano", False, "false"), ("numero", 150000, "150000"),
                                                 ("numero", 2.0, "2"), ("numero", 0.5, "0.5"), ("numero", -3, "-3"))):
        con_json = proceso(f"Valor fijo de JSON {i}")
        con_json["nodos"].append({"id": "constante-1", "type": "constante", "position": {"x": 0, "y": 0}, "data": {"familia": familia, "valor": valor}})
        r = guardar(a_admin, org_a, nuevo_id(), con_json, 0)
        guardado = next((n["data"] for n in r.json()["datos"]["nodos"] if n["id"] == "constante-1"), None) if r.status_code == 200 else r.text[:200]
        rev(f"un valor fijo {valor!r} de JSON se guarda como «{texto}»", guardado == {"familia": familia, "valor": texto}, str(guardado))
    rev("de un operador solo se guardan cuál es y sus dos muestras (lo que calculó, no)", set(cant["data"]) == {"operador", "a", "b"}, str(cant["data"]))
    rev("un operador sin muestras en sus datos las guarda vacías", next(n for n in d["nodos"] if n["id"] == "operador-3")["data"] == {"operador": "mayor", "a": "", "b": ""})
    datos_de = lambda nodo_id: next(n for n in d["nodos"] if n["id"] == nodo_id)["data"]
    rev("«Entre» guarda sus TRES muestras (valor, desde y hasta)", datos_de("operador-4") == {"operador": "entre", "a": "2026-06-15", "b": "2026-01-01", "c": "2026-12-31"}, str(datos_de("operador-4")))
    rev("«Entre» sin muestras guarda las tres vacías", datos_de("operador-5") == {"operador": "entre", "a": "", "b": "", "c": ""}, str(datos_de("operador-5")))
    rev("otro operador que mande `c` no la guarda (solo tiene dos entradas)", datos_de("operador-6") == {"operador": "igual", "a": "x", "b": "y"}, str(datos_de("operador-6")))
    rev("«Antigüedad contra hoy» guarda su máximo y su unidad, y NO el hoy de ejemplo", datos_de("operador-7") == {"operador": "antiguedad", "a": "2026-09-10", "b": "", "maximo": 90, "unidad": "dias"}, str(datos_de("operador-7")))
    rev("«Antigüedad contra hoy» sin máximo ni unidad guarda 3 meses", datos_de("operador-8") == {"operador": "antiguedad", "a": "", "b": "", "maximo": 3, "unidad": "meses"}, str(datos_de("operador-8")))
    rev("otro operador que mande máximo o unidad no los guarda", datos_de("operador-9") == {"operador": "mayor", "a": "1", "b": "2"}, str(datos_de("operador-9")))
    for que, malo in (("máximo 0", {"maximo": 0}), ("máximo 10000", {"maximo": 10000}), ("máximo con decimales", {"maximo": 2.5}), ("máximo como texto", {"maximo": "3"}), ("máximo true", {"maximo": True}), ("unidad «semanas»", {"unidad": "semanas"}), ("unidad «años» con ñ", {"unidad": "años"})):
        mal = proceso("Antigüedad mala")
        mal["nodos"] = mal["nodos"] + [{"id": "operador-7", "type": "operador", "position": {"x": 2200, "y": 10}, "data": {"operador": "antiguedad", **malo}}]
        r = guardar(a_admin, org_a, nuevo_id(), mal, 0)
        rev(f"«Antigüedad contra hoy» con {que}: 400", r.status_code == 400 and "Antigüedad contra hoy" in r.text, f"{r.status_code} {r.text[:160]}")
    rev("«Igual a» con la casilla activada la guarda", datos_de("operador-10") == {"operador": "igual", "a": "ABC-123-D", "b": "abc123d", "ignorarEscritura": True}, str(datos_de("operador-10")))
    rev("«Igual a» con la casilla apagada se guarda como siempre (sin la llave)", datos_de("operador-11") == {"operador": "igual", "a": "x", "b": "y"}, str(datos_de("operador-11")))
    rev("otro operador que mande la casilla no la guarda", datos_de("operador-12") == {"operador": "distinto", "a": "x", "b": "y"}, str(datos_de("operador-12")))
    for que, malo in (("«sí» como texto", "sí"), ("1", 1), ("null", None)):
        mal = proceso("Igual malo")
        mal["nodos"] = mal["nodos"] + [{"id": "operador-10", "type": "operador", "position": {"x": 3100, "y": 10}, "data": {"operador": "igual", "ignorarEscritura": malo}}]
        r = guardar(a_admin, org_a, nuevo_id(), mal, 0)
        rev(f"«Igual a» con la casilla en {que}: 400", r.status_code == 400 and "Igual a" in r.text, f"{r.status_code} {r.text[:160]}")
    rev("«Fechas con tolerancia» guarda su tolerancia, y nada de lo que no es suyo (`c`, máximo, hoy)", datos_de("operador-13") == {"operador": "fechas_tolerancia", "a": "2026-09-19", "b": "2026-09-21", "tolerancia": 3}, str(datos_de("operador-13")))
    rev("«Fechas con tolerancia» sin tolerancia guarda 0 (el mismo día)", datos_de("operador-14") == {"operador": "fechas_tolerancia", "a": "", "b": "", "tolerancia": 0}, str(datos_de("operador-14")))
    rev("«Fechas con tolerancia» acepta los dos extremos: 0 y 9999", datos_de("operador-15")["tolerancia"] == 0 and datos_de("operador-16")["tolerancia"] == 9999, f"{datos_de('operador-15')} {datos_de('operador-16')}")
    rev("la tolerancia se guarda como número entero, no como texto ni sí/no", type(datos_de("operador-13")["tolerancia"]) is int and type(datos_de("operador-14")["tolerancia"]) is int)
    rev("otro operador que mande tolerancia no la guarda («Igual a», «Días entre fechas»)", datos_de("operador-17") == {"operador": "igual", "a": "x", "b": "y"} and datos_de("operador-18") == {"operador": "dias_entre", "a": "2026-09-19", "b": "2026-09-21"}, f"{datos_de('operador-17')} {datos_de('operador-18')}")
    rev("las cuentas (NEX-647) se guardan con sus dos muestras y nada más: ni lo que calcularon, ni `c`, ni tolerancia, ni máximo, ni la casilla",
        [datos_de(f"operador-{i}") for i in (19, 20, 21, 22)] == [
            {"operador": "sumar", "a": "$1,000.10", "b": "2,000.20"}, {"operador": "restar", "a": "12500000.50", "b": "8250000.25"},
            {"operador": "multiplicar", "a": "3000.3", "b": "1.16"}, {"operador": "dividir", "a": "8250000.25", "b": "0"}],
        str([datos_de(f"operador-{i}") for i in (19, 20, 21, 22)]))
    rev("«Porcentaje de» sin muestras las guarda vacías, con su nombre propio (NEX-613) limpio", datos_de("operador-23") == {"operador": "porcentaje", "nombre": "10 % del contrato", "a": "", "b": ""}, str(datos_de("operador-23")))
    for que, malo in (("-1", -1), ("10000", 10000), ("decimales", 2.5), ("2.0 (número con punto)", 2.0), ("texto", "3"), ("true", True), ("false", False), ("null", None), ("una lista", [3])):
        mal = proceso("Tolerancia mala")
        mal["nodos"] = mal["nodos"] + [{"id": "operador-13", "type": "operador", "position": {"x": 4000, "y": 10}, "data": {"operador": "fechas_tolerancia", "tolerancia": malo}}]
        r = guardar(a_admin, org_a, nuevo_id(), mal, 0)
        rev(f"«Fechas con tolerancia» con tolerancia {que}: 400", r.status_code == 400 and "Fechas con tolerancia" in r.text and "0 a 9999" in r.text, f"{r.status_code} {r.text[:160]}")
    rev("«Números con tolerancia» guarda su tolerancia, y nada de lo que no es suyo (`c`, máximo, mínimo)", datos_de("operador-24") == {"operador": "numeros_tolerancia", "a": "$109,333,200.00", "b": "$107,400,000.00", "tolerancia": 5}, str(datos_de("operador-24")))
    rev("«Números con tolerancia» sin tolerancia guarda 0 (el mismo número)", datos_de("operador-25") == {"operador": "numeros_tolerancia", "a": "", "b": "", "tolerancia": 0}, str(datos_de("operador-25")))
    rev("«Números con tolerancia» acepta decimales (2.5) y el tope (100)", datos_de("operador-26")["tolerancia"] == 2.5 and datos_de("operador-27")["tolerancia"] == 100, f"{datos_de('operador-26')} {datos_de('operador-27')}")
    rev("«Números con tolerancia»: 5.0 se guarda como 5 (entero) y 0.1 + 0.2 como 0.3, sin ruido", datos_de("operador-28")["tolerancia"] == 5 and type(datos_de("operador-28")["tolerancia"]) is int and datos_de("operador-29")["tolerancia"] == 0.3 and type(datos_de("operador-25")["tolerancia"]) is int, f"{datos_de('operador-28')} {datos_de('operador-29')}")
    rev("«Números con tolerancia» con 99.99 y nombre propio limpio", datos_de("operador-30") == {"operador": "numeros_tolerancia", "nombre": "RF-15", "a": "", "b": "", "tolerancia": 99.99}, str(datos_de("operador-30")))
    rev("«CLABE válida» guarda su ejemplo tal cual (con espacios) y nada que no sea suyo", datos_de("operador-31") == {"operador": "clabe", "a": "032 180 00011835971 9", "b": ""}, str(datos_de("operador-31")))
    rev("«CLABE válida» sin ejemplo y con nombre propio limpio", datos_de("operador-32") == {"operador": "clabe", "nombre": "V-09", "a": "", "b": ""}, str(datos_de("operador-32")))
    rev("«Alguna fila coincide» guarda sus tres muestras, sus dos columnas y su casilla, y nada que no sea suyo",
        datos_de("operador-33") == {"operador": "fila_coincide", "nombre": "V-03", "a": "LUIS PÉREZ | cónyuge\nEMILIO RAMÍREZ | hijo", "b": "LUIS PÉREZ", "c": "cónyuge", "ignorarEscritura": True, "columnaB": "Nombre completo", "columnaC": "Parentesco"},
        str(datos_de("operador-33")))
    rev("«Alguna fila coincide» sin columnas elegidas (o en blanco) ni casilla guarda solo sus muestras vacías", datos_de("operador-34") == {"operador": "fila_coincide", "a": "", "b": "", "c": ""}, str(datos_de("operador-34")))
    rev("otro operador de listas que mande columnas, `c` o la casilla no los guarda", datos_de("operador-35") == {"operador": "alguno", "a": "x", "b": "x"}, str(datos_de("operador-35")))
    for que, malo in (("una columna que no es texto", {"columnaB": 3}), ("una columna de 201 caracteres", {"columnaC": "x" * 201}), ("la casilla como texto", {"ignorarEscritura": "sí"})):
        mal = proceso("Fila mala")
        mal["nodos"] = mal["nodos"] + [{"id": "operador-33", "type": "operador", "position": {"x": 10000, "y": 10}, "data": {"operador": "fila_coincide", **malo}}]
        r = guardar(a_admin, org_a, nuevo_id(), mal, 0)
        rev(f"«Alguna fila coincide» con {que}: 400", r.status_code == 400 and "Alguna fila coincide" in r.text, f"{r.status_code} {r.text[:160]}")
        if "columna" in que:
            # El mensaje concuerda en género: «El nombre de la columna … no es válido» (antes decía «La columna … no es válido»).
            rev(f"con {que}, el mensaje dice «El nombre de la columna de «Alguna fila coincide» no es válido.»", r.json().get("detail") == "El nombre de la columna de «Alguna fila coincide» no es válido.", r.text[:160])
    for que, malo in (("-1", -1), ("100.01", 100.01), ("101", 101), ("tres decimales", 2.555), ("texto", "5"), ("true", True), ("false", False), ("null", None), ("una lista", [5])):
        mal = proceso("Tolerancia en porcentaje mala")
        mal["nodos"] = mal["nodos"] + [{"id": "operador-24", "type": "operador", "position": {"x": 7300, "y": 10}, "data": {"operador": "numeros_tolerancia", "tolerancia": malo}}]
        r = guardar(a_admin, org_a, nuevo_id(), mal, 0)
        rev(f"«Números con tolerancia» con tolerancia {que}: 400", r.status_code == 400 and "Números con tolerancia" in r.text and "0 a 100" in r.text, f"{r.status_code} {r.text[:160]}")
    rev("«Fechas con tolerancia» sigue sin aceptar decimales aunque «Números con tolerancia» sí (2.5 en días: 400)", guardar(a_admin, org_a, nuevo_id(), {**proceso("Días con decimales"), "nodos": proceso("x")["nodos"] + [{"id": "operador-13", "type": "operador", "position": {"x": 4000, "y": 10}, "data": {"operador": "fechas_tolerancia", "tolerancia": 2.5}}]}, 0).status_code == 400)
    rev("los cables del valor fijo y del resultado se guardan", {(a["source"], a["sourceHandle"]) for a in d["aristas"]} >= {("operador-2", "resultado"), ("constante-1", "valor")})
    n = proceso("x")
    n["nodos"][2]["data"]["a"] = "x" * 5000
    r = guardar(a_admin, org_a, nuevo_id(), n, 0)
    rev("una muestra de exactamente 5000 caracteres cabe", r.status_code == 200, r.text[:120])
    r = guardar(a_admin, org_a, p5, listas, 1)
    rev("y se puede volver a guardar encima", r.status_code == 200 and r.json()["revision"] == 2, r.text[:120])
    c.delete(f"/procesos/{p5}", params={"tenant": org_a}, headers=cab(a_admin))

    titulo("8c · «Existe documento» e «Implica»: el back las guarda como cualquier operador y respeta el punto del documento")
    con_doc = proceso("Si hay constancia, su RFC debe coincidir")
    con_doc["nodos"] += [
        nodo_op("operador-2", "existe", "si", "", x=700, y=400),
        nodo_op("operador-3", "implica", x=1000, y=200),
    ]
    con_doc["aristas"] += [
        cable("tipo-const", "@documento", "operador-2", "a"),
        cable("operador-2", "resultado", "operador-3", "a"),
        cable("operador-1", "resultado", "operador-3", "b"),
    ]
    p6 = nuevo_id()
    r = guardar(a_admin, org_a, p6, con_doc, 0)
    rev("un proceso con «Existe documento» e «Implica» se guarda", r.status_code == 200, r.text[:200])
    d = r.json()["datos"]
    existe = next(n for n in d["nodos"] if n["id"] == "operador-2")
    implica = next(n for n in d["nodos"] if n["id"] == "operador-3")
    rev("«Existe documento» guarda cuál es y el ejemplo elegido (sí/no) en `a`", existe["data"] == {"operador": "existe", "a": "si", "b": ""}, str(existe))
    rev("«Implica» guarda cuál es y nada más", implica["data"] == {"operador": "implica", "a": "", "b": ""}, str(implica))
    rev("el cable que sale del punto «@documento» del tipo se conserva tal cual", any(a["source"] == "tipo-const" and a["sourceHandle"] == "@documento" and a["target"] == "operador-2" and a["targetHandle"] == "a" for a in d["aristas"]), str(d["aristas"]))
    leido = next(p for p in listar(a_admin, org_a).json()["procesos"] if p["id"] == p6)
    rev("lo que se lee de vuelta es lo mismo que se guardó", leido["datos"]["nodos"] == d["nodos"] and leido["datos"]["aristas"] == d["aristas"])
    c.delete(f"/procesos/{p6}", params={"tenant": org_a}, headers=cab(a_admin))

    titulo("8d · Los nodos FINALES: «Valor final» y «Resultado» (2026-11-03)")

    def nodo_valor_final(nodo_id: str, nombre: str, a: str = "", x: float = 700, y: float = 0) -> dict:
        return {"id": nodo_id, "type": "valor-final", "position": {"x": x, "y": y}, "data": {"nombre": nombre, "a": a}}

    def nodo_resultado(si: str = "Aprobado", no: str = "Rechazado", sin: str = "Sin datos", nodo_id: str = "resultado-final", x: float = 1000, y: float = 0) -> dict:
        return {"id": nodo_id, "type": "resultado-final", "position": {"x": x, "y": y}, "data": {"si": si, "no": no, "sin": sin}}

    con_finales = proceso("Con valores finales y resultado")
    con_finales["nodos"] += [
        nodo_valor_final("valor-final-1", "RFC del acta", "AB1", y=-200),
        nodo_valor_final("valor-final-2", "¿Coincide el RFC?", y=-60),
        nodo_resultado("Certificado", "Rechazado", "Pendiente de documentos"),
    ]
    con_finales["aristas"] += [
        cable("tipo-acta", "rfc", "valor-final-1", "a"),
        cable("operador-1", "resultado", "valor-final-2", "a"),
        cable("operador-1", "resultado", "resultado-final", "a"),
    ]
    p7 = nuevo_id()
    r = guardar(a_admin, org_a, p7, con_finales, 0)
    rev("un proceso con dos valores finales y un resultado se guarda", r.status_code == 200, r.text[:200])
    d = r.json()["datos"]
    vf = next(n for n in d["nodos"] if n["id"] == "valor-final-1")
    res = next(n for n in d["nodos"] if n["id"] == "resultado-final")
    rev("un valor final guarda su nombre y su ejemplo (nada más)", vf["data"] == {"nombre": "RFC del acta", "a": "AB1"} and set(vf) == {"id", "type", "position", "data"}, str(vf))
    rev("el resultado guarda sus tres palabras, tal como se escribieron", res["data"] == {"si": "Certificado", "no": "Rechazado", "sin": "Pendiente de documentos"}, str(res))
    rev("los cables hacia los nodos finales se guardan", {(a["source"], a["target"], a["targetHandle"]) for a in d["aristas"]} >= {("tipo-acta", "valor-final-1", "a"), ("operador-1", "resultado-final", "a")})
    leido = next(p for p in listar(a_admin, org_a).json()["procesos"] if p["id"] == p7)
    rev("lo que se lee de vuelta es lo mismo que se guardó", leido["datos"]["nodos"] == d["nodos"] and leido["datos"]["aristas"] == d["aristas"])
    sucio = proceso("Datos de más")
    sucio["nodos"] += [
        {"id": "valor-final-1", "type": "valor-final", "position": {"x": 1, "y": 2}, "data": {"nombre": "X", "a": "", "basura": "x", "valor": "7"}},
        {"id": "resultado-final", "type": "resultado-final", "position": {"x": 1, "y": 2}, "data": {"si": "Sí", "no": "No", "sin": "?", "basura": "x"}, "selected": True},
    ]
    r = guardar(a_admin, org_a, nuevo_id(), sucio, 0)
    rev("de un nodo final solo se guarda lo suyo (lo que sobra se descarta)", r.status_code == 200 and next(n for n in r.json()["datos"]["nodos"] if n["id"] == "valor-final-1")["data"] == {"nombre": "X", "a": ""} and set(next(n for n in r.json()["datos"]["nodos"] if n["id"] == "resultado-final")["data"]) == {"si", "no", "sin"}, r.text[:200])
    sin_nombre = proceso("Sin nombre de valor final")
    sin_nombre["nodos"].append({"id": "valor-final-1", "type": "valor-final", "position": {"x": 1, "y": 2}, "data": {}})
    r = guardar(a_admin, org_a, nuevo_id(), sin_nombre, 0)
    rev("un valor final sin nombre se guarda con el nombre vacío (el lienzo le pone el suyo por su número)", r.status_code == 200 and next(n for n in r.json()["datos"]["nodos"] if n["id"] == "valor-final-1")["data"] == {"nombre": "", "a": ""}, r.text[:200])
    largo = proceso("Nombre de 80")
    largo["nodos"].append(nodo_valor_final("valor-final-1", "n" * 80))
    r = guardar(a_admin, org_a, nuevo_id(), largo, 0)
    rev("un nombre de exactamente 80 caracteres cabe", r.status_code == 200, r.text[:120])
    largo["nodos"][-1]["data"]["nombre"] = "n" * 81
    rev("uno de 81 no", guardar(a_admin, org_a, nuevo_id(), largo, 0).status_code == 400)
    r = guardar(a_admin, org_a, nuevo_id(), {**proceso("Texto de 60"), "nodos": proceso("x")["nodos"] + [nodo_resultado("s" * 60)]}, 0)
    rev("una palabra del resultado de exactamente 60 caracteres cabe", r.status_code == 200, r.text[:120])
    rev("una de 61 no", guardar(a_admin, org_a, nuevo_id(), {**proceso("Texto de 61"), "nodos": proceso("x")["nodos"] + [nodo_resultado("s" * 61)]}, 0).status_code == 400)
    for caso in ("si", "no", "sin"):
        incompleto = proceso("Resultado incompleto")
        nodo = nodo_resultado()
        del nodo["data"][caso]
        incompleto["nodos"].append(nodo)
        rev(f"al resultado le falta la palabra «{caso}»: no se guarda", guardar(a_admin, org_a, nuevo_id(), incompleto, 0).status_code == 400)
        vacio = proceso("Resultado vacío")
        nodo = nodo_resultado()
        nodo["data"][caso] = "   "
        vacio["nodos"].append(nodo)
        rev(f"la palabra «{caso}» en blanco: no se guarda", guardar(a_admin, org_a, nuevo_id(), vacio, 0).status_code == 400)
    # NEX-650 «BS-25»: la cuarta palabra, «alerta», es opcional: se guarda solo si viene, y si viene tiene que ser una palabra.
    con_alerta = proceso("Resultado con alerta")
    nodo = nodo_resultado()
    nodo["data"]["alerta"] = "  Aprobada con observaciones "
    con_alerta["nodos"].append(nodo)
    con_alerta["aristas"].append(cable("operador-1", "resultado", "resultado-final", "alerta"))
    r = guardar(a_admin, org_a, nuevo_id(), con_alerta, 0)
    guardado = next((n for n in r.json()["datos"]["nodos"] if n["id"] == "resultado-final"), {}) if r.status_code == 200 else {}
    rev(
        "NEX-650: un Resultado con palabra de «alerta» la guarda tal cual, con su cable a la entrada «alerta»",
        r.status_code == 200
        and guardado.get("data", {}).get("alerta") == "  Aprobada con observaciones "
        and any(a["targetHandle"] == "alerta" for a in r.json()["datos"]["aristas"]),
        r.text[:200],
    )
    sin_alerta = proceso("Resultado sin alerta")
    sin_alerta["nodos"].append(nodo_resultado())
    r = guardar(a_admin, org_a, nuevo_id(), sin_alerta, 0)
    rev(
        "NEX-650: un Resultado sin «alerta» se guarda como antes (no se le agrega la llave)",
        r.status_code == 200 and set(next(n for n in r.json()["datos"]["nodos"] if n["id"] == "resultado-final")["data"]) == {"si", "no", "sin"},
        r.text[:200],
    )
    for mala_alerta, que in (("   ", "en blanco"), ("a" * 61, "de 61 caracteres"), (7, "que no es texto"), (None, "nula")):
        malo = proceso("Alerta mala")
        nodo = nodo_resultado()
        nodo["data"]["alerta"] = mala_alerta
        malo["nodos"].append(nodo)
        rev(f"NEX-650: la palabra «alerta» {que}: no se guarda", guardar(a_admin, org_a, nuevo_id(), malo, 0).status_code == 400)
    mala = proceso("Palabra que no es texto")
    mala["nodos"].append(nodo_resultado(si=7))
    rev("una palabra del resultado que no es texto: no se guarda", guardar(a_admin, org_a, nuevo_id(), mala, 0).status_code == 400)
    dos = proceso("Dos resultados")
    dos["nodos"] += [nodo_resultado(nodo_id="resultado-final"), nodo_resultado("Otra", nodo_id="resultado-final-2", y=200)]
    r = guardar(a_admin, org_a, nuevo_id(), dos, 0)
    rev("dos nodos de resultado en un proceso: no se guarda, y dice que es uno solo", r.status_code == 400 and "solo puede tener un resultado" in r.text, r.text[:200])
    dos_valores = proceso("Dos valores finales")
    dos_valores["nodos"] += [nodo_valor_final("valor-final-1", "Igual"), nodo_valor_final("valor-final-2", "Igual", y=100)]
    rev("en cambio puede haber todos los valores finales que hagan falta, aun con el mismo nombre (el lienzo avisa, el servidor no se mete)", guardar(a_admin, org_a, nuevo_id(), dos_valores, 0).status_code == 200)
    c.delete(f"/procesos/{p7}", params={"tenant": org_a}, headers=cab(a_admin))

    titulo("8e · El nombre propio de cada regla (NEX-613, 2026-11-26)")
    con_nombre = proceso("Reglas con nombre")
    con_nombre["nodos"][2]["data"]["nombre"] = "  Vigencia   de la INE "
    con_nombre["nodos"].append({**nodo_op("operador-2", "igual", "x", "y", x=600), "data": {"operador": "igual", "a": "x", "b": "y", "nombre": "   "}})
    r = guardar(a_admin, org_a, nuevo_id(), con_nombre, 0)
    por_id = {n["id"]: n["data"] for n in r.json()["datos"]["nodos"]} if r.status_code == 200 else {}
    rev("una regla con nombre lo guarda sin espacios de más", r.status_code == 200 and por_id.get("operador-1", {}).get("nombre") == "Vigencia de la INE", r.text[:300])
    rev("un nombre de puros espacios cuenta como sin nombre: no se guarda la llave", "nombre" not in por_id.get("operador-2", {"nombre": 1}), str(por_id.get("operador-2")))
    sin = guardar(a_admin, org_a, nuevo_id(), proceso("Regla sin nombre"), 0)
    rev("una regla sin nombre se guarda igual que antes", sin.status_code == 200 and sin.json()["datos"]["nodos"][2]["data"] == {"operador": "igual", "a": "AB1", "b": "ab1"}, sin.text[:200])
    iguales = proceso("Dos reglas iguales")
    iguales["nodos"][2]["data"]["nombre"] = "RFC igual"
    iguales["nodos"].append({**nodo_op("operador-2", "igual", x=600), "data": {"operador": "distinto", "a": "", "b": "", "nombre": " rfc  IGUAL "}})
    r = guardar(a_admin, org_a, nuevo_id(), iguales, 0)
    rev("dos reglas con el mismo nombre (sin distinguir mayúsculas ni espacios): no se guarda, y lo dice", r.status_code == 400 and "se llaman igual" in r.text, r.text[:200])
    largo = proceso("Nombre largo")
    largo["nodos"][2]["data"]["nombre"] = "x" * 81
    rev("un nombre de más de 80 caracteres: no se guarda", guardar(a_admin, org_a, nuevo_id(), largo, 0).status_code == 400)
    final_y_regla = proceso("Regla y valor final con el mismo nombre")
    final_y_regla["nodos"][2]["data"]["nombre"] = "RFC"
    final_y_regla["nodos"].append({"id": "valor-final-1", "type": "valor-final", "position": {"x": 900, "y": 0}, "data": {"nombre": "RFC", "a": ""}})
    rev("una regla y un valor final pueden llamarse igual (son cosas distintas)", guardar(a_admin, org_a, nuevo_id(), final_y_regla, 0).status_code == 200)

    titulo("8f · «Consultar API» (2026-12-04): el nodo de consulta a un conector")
    CONECTOR = "conector-" + "a1" * 16

    def nodo_consulta(datos: dict, nodo_id: str = "consulta-1") -> dict:
        return {"id": nodo_id, "type": "consulta", "position": {"x": 600, "y": 0}, "data": datos}

    completa = {"conectorId": CONECTOR, "conector": "Padrón", "operacionId": "estatus_rfc", "operacion": "Estatus de un RFC",
                "parametros": [{"nombre": "rfc", "requerido": True}, {"nombre": "fecha", "requerido": False}],
                "campo": "datos.0.estatus", "familia": "texto", "p:rfc": "XAXX010101000", "p:otro": "se va", "sobra": 1}
    con_consulta = proceso("Con consulta")
    con_consulta["nodos"].append(nodo_consulta(completa))
    con_consulta["nodos"].append({"id": "valor-final-1", "type": "valor-final", "position": {"x": 900, "y": 0}, "data": {"nombre": "Estatus SAT", "a": ""}})
    con_consulta["aristas"].append(cable("tipo-acta", "rfc", "consulta-1", "p:rfc"))
    con_consulta["aristas"].append(cable("consulta-1", "valor", "valor-final-1", "a"))
    r = guardar(a_admin, org_a, nuevo_id(), con_consulta, 0)
    guardado = next((n for n in r.json()["datos"]["nodos"] if n["id"] == "consulta-1"), {}) if r.status_code == 200 else {}
    rev("una consulta completa se guarda con su foto del conector, sus parámetros y el ejemplo de cada uno",
        r.status_code == 200 and guardado.get("type") == "consulta" and guardado["data"].get("conectorId") == CONECTOR
        and guardado["data"].get("parametros") == completa["parametros"] and guardado["data"].get("p:rfc") == "XAXX010101000", r.text[:400])
    rev("…sin lo que sobra (ejemplos de parámetros que no tiene, llaves extrañas)", "p:otro" not in guardado.get("data", {}) and "sobra" not in guardado.get("data", {}), str(guardado.get("data")))
    vacia = proceso("Consulta recién puesta")
    vacia["nodos"].append(nodo_consulta({"conectorId": "", "conector": "", "operacionId": "", "operacion": "", "parametros": [], "campo": "", "familia": "texto"}))
    rev("una consulta recién puesta (sin conector todavía) se guarda", guardar(a_admin, org_a, nuevo_id(), vacia, 0).status_code == 200)
    for que, cambio in (
        ("un conector con otra forma", {"conectorId": "../conectores"}),
        ("una clase de dato que no existe", {"familia": "imagen"}),
        ("un parámetro sin «requerido»", {"parametros": [{"nombre": "rfc"}]}),
        ("51 parámetros", {"parametros": [{"nombre": f"p{i}", "requerido": False} for i in range(51)]}),
        ("una ruta de dato de más de 300", {"campo": "x" * 301}),
    ):
        mala = proceso(f"Consulta mala {que}")
        mala["nodos"].append(nodo_consulta({**completa, **cambio}))
        rev(f"se rechaza una consulta con {que}", guardar(a_admin, org_a, nuevo_id(), mala, 0).status_code == 400)

    titulo("8g · «Alguna fila coincide» se guarda solo bien conectada (NEX-663, 2026-12-17)")

    def campo_def(nombre: str, tipo_dato: str = "texto", varios: bool = False, columnas: tuple = ()) -> dict:
        return {"nombre": nombre, "tipoDato": tipo_dato, "cardinalidad": "multiple" if varios else "unico", "subcampos": [{"nombre": n, "tipoDato": t} for n, t in columnas]}

    def guardar_tipo(tipo_id: str, nombre: str, campos: list[dict], revision: int = 0, bearer: str = a_admin, tenant: str = org_a):
        datos = {"nombre": nombre, "descripcion": "", "estado": "borrador", "campos": campos}
        r = c.put(f"/tipos-documentales/{tipo_id}", json={"tenant": tenant, "revision": revision, "datos": datos}, headers=cab(bearer))
        assert r.status_code == 200, r.text
        return tipo_id

    CAMPOS_AVISO = [
        campo_def("Nombre del reclamante"),
        campo_def("Parentesco del reclamante"),
        campo_def("Teléfonos", varios=True),
        campo_def("no. de folio"),
        campo_def("Domicilio", "grupo", columnas=(("Calle", "texto"),)),
    ]
    COLUMNAS = (("Nombre completo", "texto"), ("Parentesco", "texto"), ("Porcentaje", "numero"))
    aviso = guardar_tipo("tipo-" + uuid.uuid4().hex, "Formato de aviso", CAMPOS_AVISO)
    anexo = guardar_tipo(
        "tipo-" + uuid.uuid4().hex, "Anexo de beneficiarios", [campo_def("Beneficiario", "grupo", True, COLUMNAS), campo_def("Testigo", "grupo", True, (("Nombre", "texto"),))]
    )

    FILAS, VALOR, TAMBIEN = cable("t-anexo", "Beneficiario", "operador-1", "a"), cable("t-aviso", "Nombre del reclamante", "operador-1", "b"), cable("t-aviso", "Parentesco del reclamante", "operador-1", "c")

    def de_filas(nombre: str, /, *cables: dict, nodos: tuple = (), **datos) -> dict:
        """El proceso de NEX-651: ¿el reclamante está en los beneficiarios, con su parentesco? Con otros cables o columnas, si se piden."""
        regla = nodo_op("operador-1", "fila_coincide")
        regla["data"].update({"c": "", "columnaB": "Nombre completo", "columnaC": "Parentesco", **datos})
        return {"nombre": nombre, "descripcion": "", "nodos": [nodo_tipo("t-aviso", aviso), nodo_tipo("t-anexo", anexo), regla, *nodos], "aristas": list(cables or (FILAS, VALOR, TAMBIEN))}

    def en_el_servidor(proceso_id: str) -> dict | None:
        return next((p for p in listar(a_admin, org_a).json()["procesos"] if p["id"] == proceso_id), None)

    pf = nuevo_id()
    r = guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios"), 0)
    rev("bien conectada (grupo en «Filas», campos en «Valor» e «Y también», sus columnas) se crea", r.status_code == 200, r.text[:300])
    r = guardar(a_admin, org_a, pf, {**de_filas("Reclamante en los beneficiarios"), "activo": False}, 1)
    rev("…y se vuelve a guardar (CA2)", r.status_code == 200 and r.json()["revision"] == 2, r.text[:300])

    grupo_en_valor = (FILAS, cable("t-anexo", "Beneficiario", "operador-1", "b"), TAMBIEN)
    campo_en_filas = (cable("t-aviso", "Nombre del reclamante", "operador-1", "a"), VALOR, TAMBIEN)
    fijo = {"id": "constante-1", "type": "constante", "position": {"x": 0, "y": 0}, "data": {"familia": "texto", "valor": "LUIS"}}
    contar, otra = nodo_op("operador-2", "cantidad"), nodo_op("operador-3", "igual")
    # (qué se guarda, sus cables —ninguno = los buenos—, los nodos de más, los datos de la regla, lo que tiene que decir el mensaje)
    MALOS = (
        ("el grupo en «Valor» (PUT 2 de QA)", grupo_en_valor, (), {}, ("«Valor» de «Alguna fila coincide #1» recibe un solo valor", "el grupo «Beneficiario»", "va en «Filas»")),
        ("un campo suelto en «Filas» (PUT 3 de QA)", campo_en_filas, (), {}, ("«Filas» de «Alguna fila coincide #1» recibe un grupo que se repite", "«Nombre del reclamante»")),
        ("una columna que no existe (PUT 4 de QA)", (), (), {"columnaB": "Columna que no existe"}, ("«Columna que no existe» no es una columna del grupo «Beneficiario»", "«Valor»", "«Nombre completo», «Parentesco», «Porcentaje».")),
        ("una columna que no existe en «Y también»", (), (), {"columnaC": "Edad"}, ("«Edad» no es una columna", "«Y también»")),
        ("una columna que no existe en «Y también», aunque no tenga cable", (FILAS, VALOR), (), {"columnaC": "Edad"}, ("«Edad» no es una columna",)),
        ("una columna escrita distinto", (), (), {"columnaB": "nombre completo"}, ("«nombre completo» no es una columna",)),
        ("el grupo en «Y también»", (FILAS, VALOR, cable("t-anexo", "Testigo", "operador-1", "c")), (), {}, ("«Y también»", "el grupo «Testigo»")),
        ("una lista en «Valor»", (FILAS, cable("t-aviso", "Teléfonos", "operador-1", "b")), (), {}, ("«Valor»", "«Teléfonos», que trae varios valores")),
        ("una columna del grupo en «Filas»", (cable("t-anexo", "Beneficiario.Parentesco", "operador-1", "a"), VALOR), (), {}, ("«Filas»", "«Beneficiario.Parentesco», que trae varios valores")),
        ("un grupo que no se repite en «Filas»", (cable("t-aviso", "Domicilio", "operador-1", "a"), VALOR), (), {}, ("«Filas»", "un grupo que no se repite")),
        ("un documento entero en «Valor»", (FILAS, cable("t-aviso", "@documento", "operador-1", "b")), (), {}, ("«Valor»", "un documento entero")),
        ("un documento entero en «Filas»", (cable("t-anexo", "@documento", "operador-1", "a"), VALOR), (), {}, ("«Filas»", "un documento entero")),
        ("un valor fijo en «Filas»", (cable("constante-1", "valor", "operador-1", "a"), VALOR), (fijo,), {}, ("«Filas»", "un valor fijo")),
        ("el pasa / no pasa de otra regla en «Valor»", (FILAS, cable("operador-3", "resultado", "operador-1", "b")), (otra,), {}, ("«Valor»", "el pasa / no pasa de una regla")),
        ("un campo que el tipo no tiene", (FILAS, cable("t-aviso", "CURP", "operador-1", "b")), (), {}, ("«CURP», un campo que su tipo documental no tiene",)),
        ("un punto que un valor fijo no tiene", (FILAS, cable("constante-1", "resultado", "operador-1", "b")), (fijo,), {}, ("un punto que no existe («resultado»; el de ese nodo es «valor»)",)),
        ("un cable a una entrada que no existe", (FILAS, VALOR, cable("t-aviso", "no. de folio", "operador-1", "d")), (), {}, ("no tiene una entrada «d»",)),
        ("dos cables en «Valor»", (FILAS, VALOR, cable("t-aviso", "no. de folio", "operador-1", "b")), (), {}, ("«Valor»", "más de un cable")),
        ("el mismo campo en «Valor» y en «Y también»", (FILAS, VALOR, cable("t-aviso", "Nombre del reclamante", "operador-1", "c")), (), {}, ("«Valor» e «Y también»", "lo mismo")),
        ("una regla con nombre propio, mal conectada", grupo_en_valor, (), {"nombre": "V-03 Beneficiario"}, ("«Valor» de «V-03 Beneficiario»",)),
    )
    antes = en_el_servidor(pf)
    for que, cables, nodos, datos, dice in MALOS:
        r = guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios", *cables, nodos=nodos, **datos), 2)
        detalle = r.json().get("detail") if r.status_code == 400 else r.text
        rev(f"{que}: 400, y dice cuál es el problema", r.status_code == 400 and isinstance(detalle, str) and all(d in detalle for d in dice), f"{r.status_code} {str(detalle)[:300]}")
    rev("…y ninguno de esos guardados tocó el proceso (misma revisión, mismo dibujo)", en_el_servidor(pf) == antes and antes["revision"] == 2, str(en_el_servidor(pf))[:200])
    for que, cables, nodos, datos, _ in MALOS[:3]:
        nuevo = nuevo_id()
        r = guardar(a_admin, org_a, nuevo, de_filas(f"Nuevo con {que[:40]}", *cables, nodos=nodos, **datos), 0)
        rev(f"crear un proceso con {que}: 400 y no se crea", r.status_code == 400 and en_el_servidor(nuevo) is None, r.text[:200])
    rev("con una revisión vieja y mal conectada manda el 400 (lo que llegó no es guardable)", guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios", *grupo_en_valor), 1).status_code == 400)
    rev("con una revisión vieja y bien conectada, el 409 de siempre", guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios"), 1).status_code == 409)

    consulta = {"id": "consulta-1", "type": "consulta", "position": {"x": 0, "y": 0}, "data": {"conectorId": "", "operacionId": "", "parametros": [], "campo": "", "familia": "texto"}}
    BUENOS = (
        ("un valor fijo en «Valor»", (FILAS, cable("constante-1", "valor", "operador-1", "b")), (fijo,), {}),
        ("el dato de una consulta en «Valor»", (FILAS, cable("consulta-1", "valor", "operador-1", "b")), (consulta,), {}),
        ("el número de otra regla en «Valor»", (FILAS, cable("operador-2", "resultado", "operador-1", "b")), (contar,), {"columnaB": "Porcentaje"}),
        ("el subcampo de un grupo que no se repite en «Valor»", (FILAS, cable("t-aviso", "Domicilio.Calle", "operador-1", "b")), (), {}),
        ("un campo con un punto en su nombre («no. de folio»)", (FILAS, cable("t-aviso", "no. de folio", "operador-1", "b")), (), {}),
        ("otro grupo, con su columna", (cable("t-anexo", "Testigo", "operador-1", "a"), VALOR), (), {"columnaB": "Nombre", "columnaC": ""}),
        ("sin nada conectado", (cable("t-aviso", "no. de folio", "operador-3", "a"),), (otra,), {}),
        ("solo el grupo conectado", (FILAS,), (), {}),
        ("sin elegir columnas", (), (), {"columnaB": "", "columnaC": ""}),
        ("con columnas elegidas y sin grupo todavía", (VALOR,), (), {"columnaB": "Lo que sea"}),
    )
    for que, cables, nodos, datos in BUENOS:
        r = guardar(a_admin, org_a, nuevo_id(), de_filas(f"Bueno: {que}", *cables, nodos=nodos, **datos), 0)
        rev(f"{que}: se guarda", r.status_code == 200, r.text[:300])
    otro_operador = proceso("Otra regla con un grupo")
    otro_operador["aristas"].append(cable("tipo-acta", "Lo que sea", "operador-1", "z"))
    rev("las demás reglas se siguen guardando sin revisar sus cables", guardar(a_admin, org_a, nuevo_id(), otro_operador, 0).status_code == 200)

    # La biblioteca cambia DESPUÉS de armar el proceso: «Nombre completo» pasa a llamarse «Nombre» y el reclamante, a traer varios valores.
    guardar_tipo(anexo, "Anexo de beneficiarios", [campo_def("Beneficiario", "grupo", True, (("Nombre", "texto"), *COLUMNAS[1:]))], revision=1)
    guardar_tipo(aviso, "Formato de aviso", [campo_def("Nombre del reclamante", varios=True), *CAMPOS_AVISO[1:]], revision=1)
    r = guardar(a_admin, org_a, pf, {**en_el_servidor(pf)["datos"], "activo": True}, 2)
    rev("si un campo cambió en la biblioteca, activar el proceso desde la lista (guarda el dibujo entero) sigue funcionando", r.status_code == 200 and r.json()["revision"] == 3, r.text[:300])
    movido = {**en_el_servidor(pf)["datos"]}
    movido["nodos"] = [{**n, "position": {"x": 5, "y": 5}} for n in movido["nodos"]]
    movido["aristas"] = [{**a, "id": f"cable-{i}"} for i, a in enumerate(movido["aristas"])]
    r = guardar(a_admin, org_a, pf, movido, 3)
    rev("…y mover un nodo (con los cables renumerados), también", r.status_code == 200 and r.json()["revision"] == 4, r.text[:300])
    r = guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios", columnaC="Edad"), 4)
    rev("…pero agregarle otra columna que no existe, no", r.status_code == 400 and "«Edad»" in r.text, r.text[:300])
    r = guardar(a_admin, org_a, nuevo_id(), de_filas("Nuevo con lo de antes"), 0)
    rev("…y un proceso NUEVO con lo que ya no existe, tampoco", r.status_code == 400, r.text[:300])
    r = guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios", FILAS, TAMBIEN, columnaB="Nombre"), 4)
    rev("corregirlo se guarda", r.status_code == 200 and r.json()["revision"] == 5, r.text[:300])
    r = guardar(a_admin, org_a, pf, de_filas("Reclamante en los beneficiarios"), 5)
    rev("y ya corregido, volver a lo de antes es 400", r.status_code == 400, r.text[:300])

    # Un tipo documental que ya no está en la biblioteca (o que es de otra organización) no se puede juzgar: deja al proceso inactivo, pero se guarda.
    ajeno = guardar_tipo("tipo-" + uuid.uuid4().hex, "De otra organización", [campo_def("Beneficiario", "grupo", True, COLUMNAS)], bearer=b_admin, tenant=org_b)
    for que, tipo_id in (("que no existe", "tipo-" + "0" * 32), ("de otra organización", ajeno)):
        sin_tipo = de_filas(f"Con un tipo {que}", FILAS, TAMBIEN, columnaB="Lo que sea")
        sin_tipo["nodos"][1]["data"]["tipoId"] = tipo_id
        r = guardar(a_admin, org_a, nuevo_id(), sin_tipo, 0)
        rev(f"con un tipo documental {que}: se guarda, y no dice nada de él", r.status_code == 200, r.text[:300])

    titulo("8h · La documentación de la API: los valores fijos van como texto (NEX-641)")
    api = c.get("/openapi-interno.json").json()
    ruta_put = api["paths"]["/procesos/{proceso_id}"]["put"]
    rev("«Crear o guardar un proceso» dice que los valores fijos van como texto, con un ejemplo de cada clase",
        all(x in ruta_put["description"] for x in ("### Los valores fijos van como texto", '`"150000"`', '`"2026-01-31"`', '`"true"` o `"false"`')), ruta_put["description"][:300])
    rev("…y cómo se conecta «Alguna fila coincide»", all(x in ruta_put["description"] for x in ("`fila_coincide`", "`columnaB`", "responde 400")))
    ejemplo = api["components"]["schemas"][ruta_put["requestBody"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]]["examples"][0]
    r = guardar(a_admin, org_a, nuevo_id(), ejemplo["datos"], ejemplo["revision"])
    fijo_guardado = next((n["data"] for n in r.json()["datos"]["nodos"] if n["type"] == "constante"), None) if r.status_code == 200 else None
    rev("el ejemplo de la documentación se guarda tal cual, con su valor fijo como texto", fijo_guardado == {"familia": "booleano", "valor": "true"}, r.text[:300])

    titulo("9 · Un proceso vacío y uno con cables a un punto sin nombre")
    p4 = nuevo_id()
    r = guardar(a_admin, org_a, p4, {"nombre": "Vacío", "nodos": [], "aristas": []}, 0)
    rev("un lienzo sin nada se puede guardar", r.status_code == 200 and r.json()["datos"]["nodos"] == [] and r.json()["datos"]["descripcion"] == "", r.text[:200])
    sin_punto = proceso("Sin punto")
    sin_punto["aristas"][0]["sourceHandle"] = None
    r = guardar(a_admin, org_a, nuevo_id(), sin_punto, 0)
    rev("un cable sin punto de salida (null) es válido: así lo manda la librería", r.status_code == 200 and r.json()["datos"]["aristas"][0]["sourceHandle"] is None, r.text[:200])

    titulo("10 · Borrar")
    r = c.delete(f"/procesos/{p2}", params={"tenant": org_a}, headers=cab(a_otra))
    rev("otra persona de la organización puede borrarlo", r.status_code == 200 and r.json() == {"eliminado": True}, r.text[:200])
    rev("ya no está en la lista", p2 not in ids(a_admin, org_a))
    r = c.delete(f"/procesos/{p2}", params={"tenant": org_a}, headers=cab(a_admin))
    rev("borrarlo otra vez: 404", r.status_code == 404, r.text[:200])
    r = guardar(a_admin, org_a, p2, proceso("Resucitado"), 1)
    rev("editar uno borrado: 404", r.status_code == 404, r.text[:200])
    r = guardar(a_admin, org_a, p2, proceso("De nuevo"), 0)
    rev("el id de uno borrado se puede volver a usar (empieza en revisión 1)", r.status_code == 200 and r.json()["revision"] == 1, r.text[:200])

    titulo("11 · Rastro")
    creados = auditoria("PROCESS_CREATED")
    borrados = auditoria("PROCESS_DELETED")
    rev("crear deja rastro con quién, de qué organización y qué proceso", any(e.get("procesoId") == p1 and e.get("usuarioGuid") == guid_rita and e.get("tenant") == org_a and e.get("nombre") == "Alta de cliente" for e in creados), str(creados[:1]))
    rev("borrar deja rastro con quién lo hizo", any(e.get("procesoId") == p2 and e.get("usuarioGuid") == guid_omar for e in borrados), str(borrados))
    rev("guardar a secas NO deja rastro (el proceso 1 se guardó dos veces y se anotó una sola vez)", sum(1 for e in creados if e.get("procesoId") == p1) == 1 and not any(e.get("procesoId") == p1 for e in borrados))
    rev("el rastro no lleva el dibujo ni los valores de ejemplo", not any("nodos" in e or "aristas" in e or "datos" in e for e in creados + borrados))


    titulo("13 · Un proceso ya no se liga a ningún tipo (Moibe, 2026-11-05: se quitaron los expedientes virtuales)")
    from servicios import procesos as servicio_procesos  # noqa: E402

    rev("ningún proceso guardado trae `tipoExpedienteVirtualId`", all("tipoExpedienteVirtualId" not in x["datos"] for x in listar(a_admin, org_a).json()["procesos"]))
    # Lo que un cliente viejo todavía puede mandar. Antes de esta decisión lo válido se guardaba y lo demás era 400; ahora TODO se ignora y nada falla.
    mandados = {
        "un tipo que parece válido": "tipo-expediente-" + "a" * 32,
        "un tipo que no existe": "tipo-expediente-" + "0" * 32,
        "algo sin forma de id": "cualquier-cosa",
        "un número": 123,
        "null": None,
    }
    for que, valor in mandados.items():
        r = guardar(a_admin, org_a, nuevo_id(), proceso(f"De un cliente viejo con {que}", tipoExpedienteVirtualId=valor), 0)
        rev(f"un cliente viejo que manda `tipoExpedienteVirtualId` ({que}): se guarda igual (200) y la respuesta no lo trae",
            r.status_code == 200 and "tipoExpedienteVirtualId" not in r.json()["datos"] and r.json()["revision"] == 1, f"{r.status_code} {r.text[:200]}")
    listados = listar(a_admin, org_a).json()["procesos"]
    rev("y al listarlos tampoco: ningún proceso lo trae, ni siquiera `null`", all("tipoExpedienteVirtualId" not in x["datos"] for x in listados) and sum(1 for x in listados if x["datos"]["nombre"].startswith("De un cliente viejo")) == len(mandados))
    pl = nuevo_id()
    guardar(a_admin, org_a, pl, proceso("Validar crédito"), 0)
    r = guardar(a_admin, org_a, pl, proceso("Validar crédito", tipoExpedienteVirtualId="tipo-expediente-" + "b" * 32), 1)
    rev("actualizar un proceso mandando el campo: se ignora igual, la revisión sube y el dibujo no cambia",
        r.status_code == 200 and r.json()["revision"] == 2 and "tipoExpedienteVirtualId" not in r.json()["datos"] and r.json()["datos"]["nodos"] == proceso("Validar crédito")["nodos"], r.text[:200])
    rev("abrir ese proceso por la lista lo devuelve sin el campo", "tipoExpedienteVirtualId" not in next(x for x in listar(a_admin, org_a).json()["procesos"] if x["id"] == pl)["datos"])
    # Lo que quedó GUARDADO (no solo lo que se devuelve): el campo no viaja al JSON del proceso.
    con = BASE_SQL["conectar"]("usrNexus", BASE_SQL["app"], BASE_SQL["base"])
    con_campo = con.cursor().execute("SELECT count(*) FROM nexus.processes WHERE dataJson LIKE '%tipoExpedienteVirtualId%'").fetchone()[0]
    rev("en la base, ningún `dataJson` guarda el campo", con_campo == 0, f"{con_campo} procesos lo guardaron")
    # Una fila con la liga DENTRO de su JSON: solo se puede por SQL directo (desde la 0005 la liga iba en su propia columna y la 0012 la borró), pero el
    # contrato dice que el campo NUNCA se devuelve, y eso no puede depender de cómo llegó la fila.
    legado = nuevo_id()
    antiguo = {"nombre": "Con la liga dentro de su JSON", "descripcion": "", "nodos": [], "aristas": [], "activo": False, "tipoExpedienteVirtualId": "tipo-expediente-" + "c" * 32}
    con.cursor().execute("INSERT INTO nexus.processes (publicId, tenant, revision, dataJson, createdBy) VALUES (?, ?, 1, ?, 'x')", legado, org_a, json.dumps(antiguo))
    visto = next(x for x in listar(a_admin, org_a).json()["procesos"] if x["id"] == legado)
    rev("una fila con la liga dentro de su JSON (solo por SQL directo) se lee sin ella y con lo demás intacto",
        "tipoExpedienteVirtualId" not in visto["datos"] and visto["datos"]["nombre"] == "Con la liga dentro de su JSON" and visto["datos"]["activo"] is False, str(visto["datos"]))
    r = guardar(a_admin, org_a, legado, {**visto["datos"], "nombre": "Con la liga dentro de su JSON (editado)"}, 1)
    rev("y al editarla se vuelve a guardar sin ella", r.status_code == 200 and "tipoExpedienteVirtualId" not in r.json()["datos"], r.text[:200])
    quedan = con.cursor().execute("SELECT count(*) FROM nexus.processes WHERE publicId = ? AND dataJson LIKE '%tipoExpedienteVirtualId%'", legado).fetchone()[0]
    rev("y en la base ya no la guarda", quedan == 0, f"{quedan}")
    con.close()
    c.delete(f"/procesos/{legado}", params={"tenant": org_a}, headers=cab(a_admin))
    # `resultado_conectado` es lo que hace EJECUTABLE a un proceso (lo usan `/ejecuciones/procesos` y `/ejecuciones/preparar`).
    con_resultado = proceso("Con resultado")
    con_resultado["nodos"].append({"id": "resultado-final", "type": "resultado-final", "position": {"x": 1000, "y": 0}, "data": {"si": "Sí", "no": "No", "sin": "Sin datos"}})
    con_resultado["aristas"].append(cable("operador-1", "resultado", "resultado-final", "a"))
    rev("`resultado_conectado`: pide el nodo, la regla (no un campo) y su punto «a»", servicio_procesos.resultado_conectado(con_resultado) and not servicio_procesos.resultado_conectado(proceso("Sin resultado"))
        and not servicio_procesos.resultado_conectado({**con_resultado, "aristas": [a for a in con_resultado["aristas"] if a["target"] != "resultado-final"]})
        and not servicio_procesos.resultado_conectado({**con_resultado, "aristas": [cable("tipo-acta", "rfc", "resultado-final", "a")]})
        and not servicio_procesos.resultado_conectado({**con_resultado, "aristas": [cable("operador-1", "resultado", "resultado-final", "b")]}))
    rev("el servicio ya no sabe de tipos de expediente: sin `de_tipo` y sin la liga", not hasattr(servicio_procesos, "de_tipo") and not hasattr(servicio_procesos, "tipos_expediente"))
    titulo("8d · (2026-11-04, NEX-529 y NEX-542) el nombre es único en la organización; el nodo del tipo recuerda su versión")
    mio = nuevo_id()
    r = guardar(a_admin, org_a, mio, proceso("Nombre único"), 0)
    rev("un nombre que nadie tiene se guarda", r.status_code == 200, r.text[:160])
    r = guardar(a_admin, org_a, nuevo_id(), proceso("Nombre único"), 0)
    rev("crear otro con el MISMO nombre: 409 `ya_existe`, con su mensaje", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_existe" and "ese nombre" in r.json()["detail"]["mensaje"], r.text[:200])
    r = guardar(a_admin, org_a, nuevo_id(), proceso("  NOMBRE   único "), 0)
    rev("…también con otras mayúsculas y espacios de más", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_existe", r.text[:200])
    rev("…y no se creó nada (en la lista sigue uno solo con ese nombre)", [x["datos"]["nombre"] for x in listar(a_admin, org_a).json()["procesos"]].count("Nombre único") == 1)
    r = guardar(b_admin, org_b, nuevo_id(), proceso("Nombre único"), 0)
    rev("otra organización SÍ puede usar ese nombre (la regla es por organización)", r.status_code == 200, r.text[:160])
    otro_nombre = nuevo_id()
    guardar(a_admin, org_a, otro_nombre, proceso("Otro nombre distinto"), 0)
    r = guardar(a_admin, org_a, otro_nombre, proceso("nombre único"), 1)
    rev("renombrar a uno que ya tiene OTRO proceso: 409 `ya_existe` y el proceso se queda como estaba", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_existe" and next(x for x in listar(a_admin, org_a).json()["procesos"] if x["id"] == otro_nombre)["datos"]["nombre"] == "Otro nombre distinto", r.text[:200])
    r = guardar(a_admin, org_a, mio, proceso("NOMBRE ÚNICO".replace("Ú", "ú").replace("NOMBRE ", "Nombre ")), 1)
    rev("cambiar solo las mayúsculas del PROPIO nombre sí se puede (no choca consigo mismo)", r.status_code == 200, r.text[:160])
    r = guardar(a_admin, org_a, mio, proceso("Nombre único", activo=False), 2)
    rev("guardar sin cambiar el nombre (activar o desactivar) no se revisa ni falla", r.status_code == 200 and r.json()["datos"]["activo"] is False, r.text[:160])
    r = guardar(a_admin, org_a, otro_nombre, proceso("Otro nombre libre"), 1)
    rev("renombrar a uno libre funciona, y el nombre anterior queda libre", r.status_code == 200 and guardar(a_admin, org_a, nuevo_id(), proceso("Otro nombre distinto"), 0).status_code == 200, r.text[:160])
    rev("sin nombre sigue siendo 400 (no es un conflicto)", guardar(a_admin, org_a, nuevo_id(), proceso("  "), 0).status_code == 400)

    con_version = proceso("Con versión del tipo")
    con_version["nodos"][0]["data"]["version"] = 3
    pv = nuevo_id()
    r = guardar(a_admin, org_a, pv, con_version, 0)
    rev("el nodo de un tipo documental guarda la versión con la que se armó", r.status_code == 200 and r.json()["datos"]["nodos"][0]["data"].get("version") == 3, r.text[:200])
    rev("…y los nodos sin versión (procesos de antes) se guardan igual, sin inventarla", "version" not in r.json()["datos"]["nodos"][1]["data"])
    for malo in (-1, 1.5, "3", True, 10**9):
        d = proceso(f"Versión mala {malo!r}")
        d["nodos"][0]["data"]["version"] = malo
        rev(f"una versión que no es un entero razonable ({malo!r}) se rechaza con 400", guardar(a_admin, org_a, nuevo_id(), d, 0).status_code == 400)
except Exception:  # noqa: BLE001 — una excepción que no es una aserción (p. ej. un resultado sin la forma que se esperaba) se anota como falla, y la prueba llega a su resumen
    import traceback

    traceback.print_exc()
    rev("la prueba se cayó por una EXCEPCIÓN antes de terminar (no por una aserción): " + traceback.format_exc().strip().splitlines()[-1][:200], False)
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print()
if fallos:
    print(f"{fallos} FALLA(S)")
    raise SystemExit(1)
print("Todo bien.")

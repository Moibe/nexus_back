"""¿Funcionan los ejemplos CANDIDATOS? (HU 8 de HITL, NEX-625; migración `0035`, `servicios/ejemplos_candidatos.py`)

    .venv/Scripts/python verificar_ejemplos_candidatos.py
    .venv/Scripts/python verificar_ejemplos_candidatos.py --dejar     (deja vivo el contenedor para investigar)

Corre contra el SQL Server desechable de `pruebas_sql.py`; Document AI de mentiras.

Lo que se prueba:

- cuándo NO se puede registrar, con su motivo: sin datos, no se pudo leer, con campos por revisar, se le cambió el tipo y no se ha leído;
- un valor corregido cuenta como corrección; un «Está bien» NO (cuenta aparte, como confirmado);
- registrar guarda la foto (valor validado, lo que se había leído, cómo se revisó), quién y cuándo; dos veces da 409 `registrado`;
- un documento al que una persona le cambió el tipo queda como candidato del tipo ELEGIDO, marcado como reclasificado; confirmar el mismo tipo no;
- el candidato no cambia nada: ni etiquetas ni documentos de ejemplo del tipo;
- quien administra lo ve en el tipo (lista y conteo), lo activa (sus valores quedan como etiquetas del documento de ejemplo) o lo descarta;
- permisos (403), organización ajena (404), candidato ya resuelto (409), ejemplo que no es su archivo (409);
- descartado se puede registrar otra vez; borrar el documento se lleva sus candidatos; queda rastro en la bitácora.
"""

import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-candidatos-prueba", 14381, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-candidatos-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auditoria as bitacora  # noqa: E402
from servicios import auth, ia, usuarios  # noqa: E402

fallos = 0
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def rev(descripcion: str, ok: bool, extra: object = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + str(extra)[:500] if extra != '' and not ok else ''}")
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n=== {t} ===")


def cab(bearer: str | None = None) -> dict:
    return {"x-api-key": SERVICIO, **({"Authorization": f"Bearer {bearer}"} if bearer else {})}


c = TestClient(app)


def entrar(correo: str, contrasena: str) -> str:
    r = c.post("/auth/login", json={"email": correo, "password": contrasena, "ip": "127.0.0.1", "userAgent": "verificar"}, headers=cab())
    assert r.status_code == 200, r.text
    return r.json()["accessToken"]


def con_primer_acceso(correo: str, temporal: str, definitiva: str) -> str:
    r = c.post("/auth/contrasena", json={"nueva": definitiva, "confirmacion": definitiva}, headers=cab(entrar(correo, temporal)))
    assert r.status_code == 200, r.text
    return entrar(correo, definitiva)


def organizacion(bearer_super: str, nombre: str, correo: str) -> tuple[str, str]:
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Rita", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")


def persona(bearer_admin: str, correo: str, rol: str, contrasena: str) -> str:
    r = c.post("/usuarios/", json={"nombre": "Vera", "apellidoPaterno": rol.title(), "email": correo, "rol": rol}, headers=cab(bearer_admin))
    assert r.status_code == 201, r.text
    return con_primer_acceso(correo, r.json()["contrasenaTemporal"], contrasena)


def subir(bearer: str, tenant: str, n: int) -> str:
    r = c.post("/bandeja/", files={"archivo": (f"doc{n}.pdf", PDF + f"%{n}\n".encode(), "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()["documentoId"]


CAMPOS = [
    {"nombre": "Denominación", "tipoDato": "texto", "descripcion": "", "obligatorio": True, "cardinalidad": "unico"},
    {"nombre": "Capital", "tipoDato": "texto", "descripcion": "", "obligatorio": True, "cardinalidad": "unico"},
    {"nombre": "Socios", "tipoDato": "grupo", "descripcion": "", "obligatorio": False, "cardinalidad": "multiple",
     "subcampos": [{"nombre": "Nombre", "tipoDato": "texto", "descripcion": "", "obligatorio": True}, {"nombre": "Acciones", "tipoDato": "texto", "descripcion": "", "obligatorio": True}]},
]


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, campos: list) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {"nombre": nombre, "descripcion": "", "estado": "activo", "procesadorId": procesador, "campos": campos}
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def tipo(bearer: str, tenant: str, tid: str) -> dict:
    r = c.get("/tipos-documentales/", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return next(t for t in r.json()["tipos"] if t["id"] == tid)


def entidad(nombre: str, texto: str, confianza: float = 0.9) -> dict:
    return {"type": nombre, "mentionText": texto, "confidence": confianza, "pageAnchor": {"pageRefs": [{"page": 0}]}}


# denominacion 97, socios[2].nombre 60 (< 75), capital y socios[2].acciones ausentes (obligatorios): 3 campos piden revisión.
ACTA = {"document": {"text": "", "pages": [{}], "entities": [
    entidad("denominacion", "ACME SA DE CV", 0.97),
    {"type": "socios", "mentionText": "", "confidence": 0.9, "properties": [entidad("nombre", "Ana", 0.95), entidad("acciones", "50", 0.9)]},
    {"type": "socios", "mentionText": "", "confidence": 0.9, "properties": [entidad("nombre", "Beto", 0.6)]},
]}}
LIMPIA = {"document": {"text": "", "pages": [{}], "entities": [entidad("denominacion", "ZETA SC", 0.99), entidad("capital", "100", 0.95)]}}
ESTRUCTURA = {
    "denominacion": {"obligatorio": True, "multiple": False},
    "capital": {"obligatorio": True, "multiple": False},
    "socios": {"obligatorio": False, "multiple": True, "hijos": {"nombre": {"obligatorio": True, "multiple": False}, "acciones": {"obligatorio": True, "multiple": False}}},
}
respuestas: dict[str, dict] = {}


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    return respuestas[procesador_id]


async def _estructura_falsa(procesador_id):
    return ESTRUCTURA


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]


def extraer(bearer, tenant, doc, tid, procesador):
    data = {"procesador": procesador, "version": "7", "documento": doc, "tipoDocumental": tid, "tenant": tenant}
    return c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")}, data=data, headers=cab(bearer))


def corregir(bearer, tenant, doc, ruta, valor):
    r = c.post(f"/expedientes/documentos/{doc}/datos/correcciones", json={"tenant": tenant, "ruta": ruta, "valor": valor}, headers=cab(bearer))
    assert r.status_code == 201, r.text


def esta_bien(bearer, tenant, doc, ruta):
    r = c.post(f"/expedientes/documentos/{doc}/datos/confirmaciones", json={"tenant": tenant, "ruta": ruta}, headers=cab(bearer))
    assert r.status_code == 201, r.text


def situacion(bearer, tenant, doc):
    return c.get(f"/expedientes/documentos/{doc}/ejemplo-candidato", params={"tenant": tenant}, headers=cab(bearer))


def registrar(bearer, tenant, doc):
    return c.post(f"/expedientes/documentos/{doc}/ejemplo-candidato", json={"tenant": tenant}, headers=cab(bearer))


def lista(bearer, tenant, tid):
    return c.get(f"/tipos-documentales/{tid}/ejemplos-candidatos", params={"tenant": tenant}, headers=cab(bearer))


def pendientes(bearer, tenant):
    return c.get("/tipos-documentales/ejemplos-candidatos/pendientes", params={"tenant": tenant}, headers=cab(bearer))


def activar(bearer, tenant, tid, cid, ejemplo):
    return c.post(f"/tipos-documentales/{tid}/ejemplos-candidatos/{cid}/activacion", json={"tenant": tenant, "ejemplo": ejemplo}, headers=cab(bearer))


def descartar(bearer, tenant, tid, cid):
    return c.post(f"/tipos-documentales/{tid}/ejemplos-candidatos/{cid}/descarte", json={"tenant": tenant}, headers=cab(bearer))


def archivo(bearer, tenant, doc) -> dict:
    r = c.get(f"/expedientes/documentos/{doc}/datos", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()["documento"]


def agregar_ejemplo(bearer, tenant, tid, ejemplo_id, doc) -> None:
    """Lo que hace la pantalla al activar: agrega el archivo del documento a `documentosEjemplo` del tipo, como al subir un ejemplo."""
    t = tipo(bearer, tenant, tid)
    a = archivo(bearer, tenant, doc)
    ejemplos = [*(t["datos"].get("documentosEjemplo") or []), {
        "id": ejemplo_id, "nombre": a["nombre"], "tipo": "PDF", "tamanoBytes": a["tamanoBytes"], "rutaRelativa": a["rutaRelativa"], "mime": a["mime"],
    }]
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": t["revision"], "datos": {**t["datos"], "documentosEjemplo": ejemplos}}, headers=cab(bearer))
    assert r.status_code == 200, r.text


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


def codigo(r) -> object:
    d = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else None
    return d.get("codigo") if isinstance(d, dict) else d


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    viewer = persona(adm, "viewer@ejemplo.com", "VIEWER", "Rumbo-Sereno-Azul-48!")
    r = c.get("/usuarios/roles", headers=cab(adm))
    acta = tipo_documental(adm, org, "Acta constitutiva", "proc-acta", CAMPOS)
    poder = tipo_documental(adm, org, "Poder notarial", "proc-poder", CAMPOS[:2])
    respuestas["proc-acta"] = ACTA
    respuestas["proc-poder"] = LIMPIA
    d_acta, d_sin, d_limpio, d_reclas, d_falla, d_conf = (subir(adm, org, n) for n in range(1, 7))
    d_ajeno = subir(adm_b, otra, 9)
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "ACME"}, headers=cab(adm)).json()["id"]
    for d in (d_acta, d_sin, d_limpio, d_reclas, d_falla, d_conf):
        c.put(f"/expedientes/{exp}/documentos/{d}", params={"tenant": org}, headers=cab(adm))
    assert extraer(adm, org, d_acta, acta, "proc-acta").status_code == 200
    respuestas["proc-acta"] = LIMPIA
    assert extraer(adm, org, d_limpio, acta, "proc-acta").status_code == 200
    assert extraer(adm, org, d_reclas, acta, "proc-acta").status_code == 200
    assert extraer(adm, org, d_conf, acta, "proc-acta").status_code == 200
    rev("montaje listo", True)

    titulo("1 · Cuándo no se puede, con su motivo")
    r = situacion(adm, org, d_sin)
    rev("sin datos extraídos ni tipo: no se puede (sin_tipo)", r.status_code == 200 and r.json()["puede"] is False and r.json()["bloqueo"]["codigo"] == "sin_tipo", r.text)
    r = situacion(adm, org, d_acta)
    j = r.json()
    rev("con 3 campos por revisar: bloqueado por `pendientes`, y lo dice", r.status_code == 200 and j["puede"] is False and j["bloqueo"]["codigo"] == "pendientes"
        and "3 campos" in j["bloqueo"]["mensaje"] and j["tipoDocumental"]["id"] == acta, r.text)
    r = registrar(adm, org, d_acta)
    rev("registrarlo así: 409 con el mismo motivo", r.status_code == 409 and codigo(r) == "pendientes", r.text)
    rev("registrar sin datos: 409", registrar(adm, org, d_sin).status_code == 409)
    respuestas.pop("proc-acta")
    rev("(una extracción que falla)", extraer(adm, org, d_falla, acta, "proc-acta").status_code >= 400)
    r = situacion(adm, org, d_falla)
    rev("no se pudo leer: bloqueado (no_se_pudo_leer o sin_tipo)", r.status_code == 200 and r.json()["bloqueo"]["codigo"] in ("no_se_pudo_leer", "sin_tipo"), r.text)
    rev("documento de otra organización: 404", situacion(adm, org, d_ajeno).status_code == 404 and registrar(adm, org, d_ajeno).status_code == 404)
    rev("con el tenant de otra organización: 403", situacion(adm, otra, d_acta).status_code == 403 and registrar(adm, otra, d_acta).status_code == 403)
    rev("quien solo lee puede consultar", situacion(viewer, org, d_limpio).status_code == 200)
    rev("…pero no registrar: 403", registrar(viewer, org, d_limpio).status_code == 403)

    titulo("2 · Corregido cuenta; «Está bien» no es corrección")
    corregir(adm, org, d_acta, "capital", "1000")
    esta_bien(adm, org, d_acta, "socios[2].nombre")
    esta_bien(adm, org, d_acta, "socios[2].acciones")
    j = situacion(adm, org, d_acta).json()
    rev("ya sin pendientes se puede", j["puede"] is True and j["bloqueo"] is None, j)
    rev("resumen: 1 corregido, 2 confirmados sin cambios, sin reclasificar", j["resumen"]["corregidos"] == 1 and j["resumen"]["confirmados"] == 2
        and j["resumen"]["reclasificado"] is False and j["resumen"]["campos"] >= 5, j["resumen"])
    j = situacion(adm, org, d_limpio).json()
    rev("un documento sin nada que revisar también se puede, con 0 correcciones", j["puede"] is True and j["resumen"]["corregidos"] == 0 and j["resumen"]["confirmados"] == 0, j)

    titulo("3 · Registrar")
    r = registrar(adm, org, d_acta)
    j = r.json() if r.status_code == 201 else {}
    cand = (j.get("candidato") or {})
    rev("201, queda como candidato del tipo, con quién y cuándo", r.status_code == 201 and cand.get("estado") == "candidato" and cand["tipoDocumental"]["id"] == acta
        and cand["registradoPorNombre"] == "Rita Alfa" and cand["registradoEn"] and cand["corregidos"] == 1 and cand["confirmados"] == 2 and cand["reclasificado"] is False, r.text)
    rev("la situación ahora dice `registrado`", j.get("puede") is False and j["bloqueo"]["codigo"] == "registrado", j)
    r = registrar(adm, org, d_acta)
    rev("registrarlo otra vez: 409 `registrado`", r.status_code == 409 and codigo(r) == "registrado", r.text)
    k = base().cursor()
    k.execute("SELECT statusCode, labelsJson, correctedCount, confirmedCount, reclassified, createdBy, exampleId, resolvedAt, documentTypeRevision FROM nexus.exampleCandidates")
    filas = k.fetchall()
    foto = {x["ruta"]: x for x in json.loads(filas[0][1])["campos"]} if filas else {}
    rev("en la base: un renglón `candidato`, sin resolver, con sus cuentas", len(filas) == 1 and filas[0][0] == "candidato" and (filas[0][2], filas[0][3], filas[0][4]) == (1, 2, False)
        and filas[0][5] and filas[0][6] is None and filas[0][7] is None, filas)
    rev("la foto: capital corregido a 1000 (se había leído nada)", foto.get("capital", {}).get("valor") == "1000" and foto["capital"]["origen"] == "corregido"
        and foto["capital"]["extraido"] is None and foto["capital"]["revisado"] == "corregido", foto.get("capital"))
    rev("la foto: «Está bien» conserva el valor leído y es `confirmado`, no `corregido`", foto.get("socios[2].nombre", {}).get("valor") == "Beto"
        and foto["socios[2].nombre"]["origen"] == "confirmado" and foto["socios[2].nombre"]["revisado"] == "esta_bien", foto.get("socios[2].nombre"))
    rev("la foto: «Está bien» a un campo sin valor queda `ausente`", foto.get("socios[2].acciones", {}).get("valor") is None and foto["socios[2].acciones"]["origen"] == "ausente"
        and foto["socios[2].acciones"]["revisado"] == "esta_bien", foto.get("socios[2].acciones"))
    rev("la foto: lo que nadie tocó queda `confirmado` sin revisión", foto.get("denominacion", {}).get("valor") == "ACME SA DE CV" and foto["denominacion"]["origen"] == "confirmado"
        and foto["denominacion"]["revisado"] is None, foto.get("denominacion"))
    rev("queda EXAMPLE_CANDIDATE_REGISTERED en la bitácora", len(bitacora.eventos({"EXAMPLE_CANDIDATE_REGISTERED"})) == 1)

    titulo("4 · El candidato no cambia nada (queda inactivo)")
    k.execute("SELECT count(*) FROM nexus.exampleLabels")
    rev("no hay etiquetas nuevas", k.fetchone()[0] == 0)
    rev("el tipo no tiene documentos de ejemplo nuevos", not (tipo(adm, org, acta)["datos"].get("documentosEjemplo") or []))
    corregir(adm, org, d_acta, "denominacion", "ACME SA")
    k.execute("SELECT labelsJson FROM nexus.exampleCandidates")
    rev("es una foto: corregir después el documento no la mueve", {x["ruta"]: x for x in json.loads(k.fetchone()[0])["campos"]}["denominacion"]["valor"] == "ACME SA DE CV")

    titulo("5 · Reclasificado")
    r = c.post(f"/expedientes/{exp}/documentos/{d_conf}/tipo", json={"tenant": org, "tipo": acta}, headers=cab(adm))
    rev("(una persona confirma el mismo tipo)", r.status_code == 200 and r.json()["confirmado"] is True, r.text)
    j = situacion(adm, org, d_conf).json()
    rev("confirmar el tipo que ya tenía no es reclasificar", j["puede"] is True and j["resumen"]["reclasificado"] is False, j)
    r = c.post(f"/expedientes/{exp}/documentos/{d_reclas}/tipo", json={"tenant": org, "tipo": poder}, headers=cab(adm))
    rev("(una persona le cambia el tipo: se vuelve a leer con el elegido)", r.status_code == 200 and r.json()["confirmado"] is False, r.text)
    j = situacion(adm, org, d_reclas).json()
    rev("todavía no se puede: el tipo se eligió a mano y falta confirmar que sí es (NEX-676)", j["puede"] is False and j["bloqueo"]["codigo"] == "pendientes"
        and "Poder notarial" in j["bloqueo"]["mensaje"] and registrar(adm, org, d_reclas).status_code == 409, j)
    r = c.post(f"/expedientes/{exp}/documentos/{d_reclas}/tipo", json={"tenant": org, "tipo": poder}, headers=cab(adm))
    rev("(una persona confirma, ya leído, que sí es de ese tipo)", r.status_code == 200 and r.json()["confirmado"] is True, r.text)
    j = situacion(adm, org, d_reclas).json()
    rev("se puede, es del tipo ELEGIDO y dice que se reclasificó y de cuál venía", j["puede"] is True and j["tipoDocumental"]["id"] == poder
        and j["resumen"]["reclasificado"] is True and j["resumen"]["antes"] == "Acta constitutiva", j)
    r = registrar(adm, org, d_reclas)
    rev("queda como candidato del tipo elegido, reclasificado", r.status_code == 201 and r.json()["candidato"]["tipoDocumental"]["id"] == poder
        and r.json()["candidato"]["reclasificado"] is True, r.text)

    titulo("6 · Quien administra los ve en el tipo")
    r = lista(adm, org, acta)
    L = r.json()["candidatos"] if r.status_code == 200 else []
    rev("el tipo trae su candidato, con documento, expediente, quién y cuentas", len(L) == 1 and L[0]["documento"]["id"] == d_acta and L[0]["expediente"]["id"] == exp
        and L[0]["registradoPorNombre"] == "Rita Alfa" and L[0]["corregidos"] == 1 and L[0]["confirmados"] == 2 and L[0]["estado"] == "candidato", r.text[:500])
    campos = {x["ruta"]: x for x in L[0]["campos"]} if L else {}
    rev("cada campo con su rótulo, valor, lo leído y si sigue vigente", campos.get("capital", {}).get("etiqueta") == "Capital" and campos["capital"]["valor"] == "1000"
        and campos["capital"]["vigente"] is True and "Nombre" in campos["socios[2].nombre"]["etiqueta"], campos.get("capital"))
    r = lista(adm, org, poder)
    rev("el del otro tipo sale en el suyo, con de cuál venía", r.status_code == 200 and len(r.json()["candidatos"]) == 1 and r.json()["candidatos"][0]["antes"] == "Acta constitutiva"
        and r.json()["candidatos"][0]["reclasificado"] is True, r.text[:400])
    r = pendientes(adm, org)
    rev("el conteo por tipo", r.status_code == 200 and r.json()["pendientes"] == {acta: 1, poder: 1}, r.text)
    rev("quien solo lee no los ve: 403", lista(viewer, org, acta).status_code == 403 and pendientes(viewer, org).status_code == 403)
    rev("otra organización no ve nada: 404 en la lista y vacío en el conteo", lista(adm_b, otra, acta).status_code == 404 and pendientes(adm_b, otra).json()["pendientes"] == {})
    rev("tipo que no existe: 404", lista(adm, org, "tipo-" + "0" * 32).status_code == 404)

    titulo("7 · Activar")
    cid = L[0]["id"]
    cid_poder = lista(adm, org, poder).json()["candidatos"][0]["id"]
    rev("quien solo lee: 403", activar(viewer, org, acta, cid, "ej-acta-1").status_code == 403)
    r = activar(adm, org, acta, cid, "ej-acta-1")
    rev("sin que el documento de ejemplo esté en el tipo: 404", r.status_code == 404, r.text)
    agregar_ejemplo(adm, org, acta, "ej-otro", d_limpio)
    r = activar(adm, org, acta, cid, "ej-otro")
    rev("con un ejemplo que no es su archivo: 409", r.status_code == 409, r.text)
    rev("candidato con el tipo equivocado en la ruta: 404", activar(adm, org, poder, cid, "ej-otro").status_code == 404)
    rev("candidato que no existe: 404", activar(adm, org, acta, "candidato-" + "0" * 32, "ej-otro").status_code == 404)
    agregar_ejemplo(adm, org, acta, "ej-acta-1", d_acta)
    r = activar(adm, org, acta, cid, "ej-acta-1")
    rev("con su archivo ya en el tipo: se activa", r.status_code == 200 and r.json()["estado"] == "activado" and r.json()["ejemplo"] == "ej-acta-1" and r.json()["etiquetas"] >= 5, r.text)
    k.execute("SELECT labelsJson, createdBy, sha256 FROM nexus.exampleLabels WHERE exampleId = 'ej-acta-1'")
    fila = k.fetchone()
    etiquetas = {x["ruta"]: x for x in json.loads(fila[0])["campos"]} if fila else {}
    rev("sus valores validados quedan como las etiquetas del ejemplo (las de la foto, no las de después)", etiquetas.get("capital", {}).get("valor") == "1000"
        and etiquetas["capital"]["origen"] == "corregido" and etiquetas["denominacion"]["valor"] == "ACME SA DE CV" and etiquetas["socios[2].acciones"]["origen"] == "ausente"
        and set(etiquetas["capital"]) == {"ruta", "valor", "pagina", "caja", "origen"}, etiquetas)
    r = c.get(f"/tipos-documentales/{acta}/etiquetas", params={"tenant": org}, headers=cab(adm))
    rev("y salen por la ruta de siempre de las etiquetas del tipo, como un ejemplo etiquetado más", r.status_code == 200 and "ej-acta-1" in r.text and "1000" in r.text,
        f"{r.status_code} {r.text[:300]}")
    k.execute("SELECT statusCode, exampleId, resolvedBy FROM nexus.exampleCandidates WHERE publicId = ?", cid)
    f = k.fetchone()
    rev("en la base queda `activado`, con su ejemplo y quién lo resolvió", f[0] == "activado" and f[1] == "ej-acta-1" and f[2], tuple(f))
    rev("ya no espera en el tipo", lista(adm, org, acta).json()["candidatos"] == [] and pendientes(adm, org).json()["pendientes"] == {poder: 1})
    rev("activarlo otra vez: 409", activar(adm, org, acta, cid, "ej-acta-1").status_code == 409)
    rev("descartarlo ya activado: 409", descartar(adm, org, acta, cid).status_code == 409)
    j = situacion(adm, org, d_acta).json()
    rev("el documento dice que ya es ejemplo", j["puede"] is False and j["bloqueo"]["codigo"] == "ya_es_ejemplo" and j["candidato"]["estado"] == "activado", j)
    rev("registrarlo de nuevo: 409 `ya_es_ejemplo`", codigo(registrar(adm, org, d_acta)) == "ya_es_ejemplo")
    rev("queda EXAMPLE_CANDIDATE_ACTIVATED en la bitácora", len(bitacora.eventos({"EXAMPLE_CANDIDATE_ACTIVATED"})) == 1)

    titulo("8 · Descartar y volver a registrar")
    rev("quien solo lee: 403", descartar(viewer, org, poder, cid_poder).status_code == 403)
    r = descartar(adm, org, poder, cid_poder)
    rev("se descarta", r.status_code == 200 and r.json()["estado"] == "descartado", r.text)
    rev("descartarlo otra vez: 409", descartar(adm, org, poder, cid_poder).status_code == 409)
    rev("ya no espera", lista(adm, org, poder).json()["candidatos"] == [] and pendientes(adm, org).json()["pendientes"] == {})
    j = situacion(adm, org, d_reclas).json()
    rev("el documento se puede registrar otra vez", j["puede"] is True and j["candidato"] is None, j)
    r = registrar(adm, org, d_reclas)
    rev("y queda un candidato nuevo", r.status_code == 201 and r.json()["candidato"]["id"] != cid_poder, r.text)
    rev("queda EXAMPLE_CANDIDATE_DISCARDED en la bitácora", len(bitacora.eventos({"EXAMPLE_CANDIDATE_DISCARDED"})) == 1)

    titulo("9 · Si quitan el ejemplo del tipo, el documento puede volver a ser candidato")
    t = tipo(adm, org, acta)
    sin = [e for e in t["datos"]["documentosEjemplo"] if e["id"] != "ej-acta-1"]
    r = c.put(f"/tipos-documentales/{acta}", json={"tenant": org, "revision": t["revision"], "datos": {**t["datos"], "documentosEjemplo": sin}}, headers=cab(adm))
    rev("(se quita el documento de ejemplo del tipo)", r.status_code == 200, r.text)
    j = situacion(adm, org, d_acta).json()
    rev("vuelve a poderse", j["puede"] is True, j)
    r = registrar(adm, org, d_acta)
    rev("se registra, y el activado de antes queda cerrado", r.status_code == 201, r.text)
    k.execute("SELECT statusCode FROM nexus.exampleCandidates c JOIN nexus.documents d ON d.documentId = c.documentId WHERE d.publicId = ? ORDER BY c.candidateId", d_acta)
    rev("en la base: descartado + candidato", [f[0] for f in k.fetchall()] == ["descartado", "candidato"])

    titulo("10 · Restricciones de la base y cascada")
    con = base()
    k = con.cursor()
    try:
        k.execute("UPDATE nexus.exampleCandidates SET statusCode = 'otro' WHERE statusCode = 'candidato'")
        con.commit()
        rev("la base no admite un estado inventado", False)
    except Exception:  # noqa: BLE001
        con.rollback()
        rev("la base no admite un estado inventado", True)
    try:
        k.execute("INSERT INTO nexus.exampleCandidates (publicId, tenant, documentTypeId, documentId, extractionPublicId, sha256, relativePath, mime, originalName, sizeBytes, "
                  "documentTypeRevision, labelsJson, correctedCount, confirmedCount, reclassified, createdBy) "
                  "SELECT 'candidato-' + REPLICATE('a', 32), tenant, documentTypeId, documentId, extractionPublicId, sha256, relativePath, mime, originalName, sizeBytes, "
                  "documentTypeRevision, labelsJson, 0, 0, 0, createdBy FROM nexus.exampleCandidates WHERE statusCode = 'candidato'")
        con.commit()
        rev("la base no admite dos candidatos vivos del mismo documento y tipo", False)
    except Exception:  # noqa: BLE001
        con.rollback()
        rev("la base no admite dos candidatos vivos del mismo documento y tipo", True)
    k.execute("SELECT documentId FROM nexus.documents WHERE publicId = ?", d_reclas)
    did = k.fetchone()[0]
    try:
        k.execute("DELETE FROM nexus.caseDocuments WHERE documentId = ?", did)
        k.execute("DELETE FROM nexus.documents WHERE documentId = ?", did)
        con.commit()
        k.execute("SELECT count(*) FROM nexus.exampleCandidates WHERE documentId = ?", did)
        rev("borrar el documento se lleva sus candidatos", k.fetchone()[0] == 0)
    except Exception as exc:  # noqa: BLE001
        con.rollback()
        rev("borrar el documento no lo impiden sus candidatos", False, exc)
    r = c.delete(f"/tipos-documentales/{poder}", params={"tenant": org}, headers=cab(adm))
    rev("borrar un tipo con candidatos no truena", r.status_code == 200, r.text)
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print(f"\n{'TODO BIEN' if not fallos else f'{fallos} FALLAS'}")
sys.exit(1 if fallos else 0)

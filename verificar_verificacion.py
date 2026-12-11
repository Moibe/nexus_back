"""¿Funciona la VERIFICACIÓN de documentos? (migración `0027`, `servicios/datos_extraidos.verificar` y `verificaciones_de`)

    .venv/Scripts/python verificar_verificacion.py
    .venv/Scripts/python verificar_verificacion.py --dejar     (deja vivo el contenedor para investigar)

Moibe, 2026-12-08: «dame una columna de verificación, en la que nos indique ya sea que requiere verificación, ya fue verificado, o verificado sin
petición de verificación». Corre contra el SQL Server desechable de `pruebas_sql.py`; Document AI de mentiras.

Lo que se prueba:

- el expediente trae `verificacion` por documento: `requiere_verificacion` (con cuántos campos la piden), `sin_pendientes`, y `null` sin datos;
- un campo pide revisión si viene sin valor o con confianza menor a su umbral (el del tipo; 75 si no tiene), igual que la pantalla de corrección;
- corregir parte de lo pendiente lo deja en «requiere» con menos; corregirlo TODO lo deja `verificado` (`porCorrecciones`, con quién);
- «Verificar» da `verificado` si la extracción lo pedía (aunque ya se hubiera corregido) y `verificado_sin_solicitud` si no; con quién y cuándo;
- volver a extraer deja lo nuevo sin verificar; la verificación de antes se queda en la base;
- solo quien organiza verifica (403 a quien solo lee); documento ajeno 404; sin datos extraídos 409; queda `DOCUMENT_VERIFIED` en la bitácora;
- borrar el documento se lleva sus verificaciones;
- (HU 1 de HITL) «no se pudo leer» y la zona de cada campo;
- (HU 2 de HITL, NEX-619) la lista de documentos de la organización trae la misma `verificacion`, con el motivo (`sinValor`, `confianzaBaja`).
"""

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-verificacion-prueba", 14373, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-verificacion-"))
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
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + str(extra)[:400] if extra != '' and not ok else ''}")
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


def subir(bearer: str, tenant: str, n: int) -> str:
    r = c.post("/bandeja/", files={"archivo": (f"doc{n}.pdf", PDF + f"%{n}\n".encode(), "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()["documentoId"]


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, campos: list | None = None) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {"nombre": nombre, "descripcion": "", "estado": "activo", "procesadorId": procesador, **({"campos": campos} if campos else {})}
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def entidad(tipo: str, texto: str, confianza: float = 0.9) -> dict:
    return {"type": tipo, "mentionText": texto, "confidence": confianza, "pageAnchor": {"pageRefs": [{"page": 0}]}}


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


def extraer(bearer, tenant, doc, tipo, procesador):
    data = {"procesador": procesador, "version": "7", "documento": doc, "tipoDocumental": tipo, "tenant": tenant}
    r = c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")}, data=data, headers=cab(bearer))
    assert r.status_code == 200, r.text


def verificacion(bearer, tenant, exp) -> dict:
    r = c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return {d["id"]: d["verificacion"] for d in r.json()["documentos"]}


def verificar(bearer, tenant, doc):
    return c.post(f"/expedientes/documentos/{doc}/datos/verificacion", json={"tenant": tenant}, headers=cab(bearer))


def corregir(bearer, tenant, doc, ruta, valor):
    r = c.post(f"/expedientes/documentos/{doc}/datos/correcciones", json={"tenant": tenant, "ruta": ruta, "valor": valor}, headers=cab(bearer))
    assert r.status_code == 201, r.text


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    r = c.post("/usuarios/", json={"nombre": "Vera", "apellidoPaterno": "Prueba", "email": "viewer@ejemplo.com", "rol": "VIEWER"}, headers=cab(adm))
    viewer = con_primer_acceso("viewer@ejemplo.com", r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-48!")
    acta = tipo_documental(adm, org, "Acta constitutiva", "proc-acta")
    # Con umbrales propios: «Denominación» pide 99, así que su 97 pide revisión aunque pase el 75 de siempre.
    exigente = tipo_documental(adm, org, "Acta exigente", "proc-exigente", [
        {"nombre": "Denominación", "tipoDato": "texto", "umbralConfianza": "99"},
        {"nombre": "Capital", "tipoDato": "texto", "umbralConfianza": "50"},
    ])
    respuestas["proc-acta"] = ACTA
    respuestas["proc-exigente"] = LIMPIA
    d_acta, d_sin, d_limpio, d_exig = (subir(adm, org, n) for n in range(1, 5))
    d_ajeno = subir(adm_b, otra, 9)
    extraer(adm, org, d_acta, acta, "proc-acta")
    respuestas["proc-acta"] = LIMPIA
    extraer(adm, org, d_limpio, acta, "proc-acta")
    respuestas["proc-acta"] = ACTA
    extraer(adm, org, d_exig, exigente, "proc-exigente")
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "ACME"}, headers=cab(adm)).json()["id"]
    for d in (d_acta, d_sin, d_limpio, d_exig):
        c.put(f"/expedientes/{exp}/documentos/{d}", params={"tenant": org}, headers=cab(adm))
    rev("montaje listo", True)

    titulo("1 · El expediente dice la verificación de cada documento")
    v = verificacion(adm, org, exp)
    rev("con campos por revisar: requiere_verificacion, 3 pendientes de 3", v[d_acta] and v[d_acta]["estado"] == "requiere_verificacion" and v[d_acta]["pendientes"] == 3 and v[d_acta]["solicitados"] == 3, v[d_acta])
    rev("sin datos extraídos: null", v[d_sin] is None, v[d_sin])
    rev("todo arriba del umbral: sin_pendientes", v[d_limpio] and v[d_limpio]["estado"] == "sin_pendientes" and v[d_limpio]["pendientes"] == 0, v[d_limpio])
    rev("el umbral del tipo manda: 99 % que pide, 99 % que trae → sin_pendientes; con 97 % (abajo) lo pediría", v[d_exig]["estado"] == "sin_pendientes", v[d_exig])
    respuestas["proc-exigente"] = {"document": {"text": "", "pages": [{}], "entities": [entidad("denominacion", "ZETA SC", 0.97), entidad("capital", "100", 0.55)]}}
    extraer(adm, org, d_exig, exigente, "proc-exigente")
    v = verificacion(adm, org, exp)
    rev("…y con 97 % pide revisión (umbral 99), y el 55 % de capital no (umbral 50)", v[d_exig]["estado"] == "requiere_verificacion" and v[d_exig]["pendientes"] == 1, v[d_exig])
    rev("quien solo lee también ve la columna", verificacion(viewer, org, exp)[d_acta]["estado"] == "requiere_verificacion")

    titulo("2 · Corregir lo que pide revisión")
    corregir(adm, org, d_acta, "capital", "1000")
    corregir(adm, org, d_acta, "socios[2].nombre", "Alberto")
    v = verificacion(adm, org, exp)[d_acta]
    rev("corregir 2 de 3: sigue requiriendo, ahora 1", v["estado"] == "requiere_verificacion" and v["pendientes"] == 1 and v["solicitados"] == 3, v)
    corregir(adm, org, d_acta, "socios[2].acciones", "50")
    v = verificacion(adm, org, exp)[d_acta]
    rev("corregir los 3: verificado, por correcciones, con quién y cuándo", v["estado"] == "verificado" and v["porCorrecciones"] is True and v["pendientes"] == 0
        and v["verificadoPorNombre"] == "Rita Alfa" and v["verificadoEn"], v)

    titulo("3 · «Verificar»")
    rev("quien solo lee: 403", verificar(viewer, org, d_acta).status_code == 403)
    rev("con el tenant de otra organización: 403", verificar(adm, otra, d_acta).status_code == 403)
    rev("documento de otra organización: 404", verificar(adm, org, d_ajeno).status_code == 404)
    r = verificar(adm, org, d_sin)
    rev("sin datos extraídos: 409", r.status_code == 409, r.text)
    r = verificar(adm, org, d_acta)
    rev("lo que pedía revisión (ya corregido): verificado, ya no por correcciones", r.status_code == 200 and r.json()["estado"] == "verificado" and r.json()["porCorrecciones"] is False
        and r.json()["solicitados"] == 3 and r.json()["verificadoPorNombre"] == "Rita Alfa", r.text)
    r = verificar(adm, org, d_exig)
    rev("con un campo abierto: verificado (la persona lo da por bueno), y sigue diciendo que 1 no se corrigió", r.status_code == 200 and r.json()["estado"] == "verificado" and r.json()["pendientes"] == 1, r.text)
    r = verificar(adm, org, d_limpio)
    rev("sin nada que pidiera revisión: verificado_sin_solicitud", r.status_code == 200 and r.json()["estado"] == "verificado_sin_solicitud" and r.json()["solicitados"] == 0, r.text)
    v = verificacion(adm, org, exp)
    rev("el expediente lo refleja", (v[d_acta]["estado"], v[d_limpio]["estado"], v[d_exig]["estado"]) == ("verificado", "verificado_sin_solicitud", "verificado"), v)
    k = base().cursor()
    k.execute("SELECT requested, pendingFields FROM nexus.documentVerifications ORDER BY verificationId")
    rev("en la base: pedida (3), pedida (1), sin pedir (0)", [tuple(f) for f in k.fetchall()] == [(True, 3), (True, 1), (False, 0)])
    rev("queda DOCUMENT_VERIFIED en la bitácora, una por verificación", len(bitacora.eventos({"DOCUMENT_VERIFIED"})) == 3, len(bitacora.eventos({"DOCUMENT_VERIFIED"})))

    titulo("4 · Volver a extraer")
    respuestas["proc-acta"] = ACTA
    extraer(adm, org, d_limpio, acta, "proc-acta")
    v = verificacion(adm, org, exp)[d_limpio]
    rev("la extracción nueva ya no está verificada (pide revisión otra vez)", v["estado"] == "requiere_verificacion", v)
    k.execute("SELECT count(*) FROM nexus.documentVerifications")
    rev("la verificación de antes se queda en la base", k.fetchone()[0] == 3)

    titulo("5 · Borrar el documento se lleva sus verificaciones")
    d_borrar = subir(adm, org, 7)
    respuestas["proc-acta"] = LIMPIA
    extraer(adm, org, d_borrar, acta, "proc-acta")
    rev("(verificado para la prueba)", verificar(adm, org, d_borrar).status_code == 200)
    con = base()
    k = con.cursor()
    k.execute("SELECT documentId FROM nexus.documents WHERE publicId = ?", d_borrar)
    did = k.fetchone()[0]
    try:
        k.execute("DELETE FROM nexus.documents WHERE documentId = ?", did)
        con.commit()
        k.execute("SELECT count(*) FROM nexus.documentVerifications WHERE documentId = ?", did)
        rev("borrar el documento se lleva sus verificaciones (en cascada por su extracción)", k.fetchone()[0] == 0)
    except Exception as exc:  # noqa: BLE001
        rev("borrar el documento no lo impiden sus verificaciones", False, exc)

    titulo("6 · «No se pudo leer» (HU 1 de HITL, NEX-618)")
    d_falla = subir(adm, org, 11)
    c.put(f"/expedientes/{exp}/documentos/{d_falla}", params={"tenant": org}, headers=cab(adm))
    respuestas.pop("proc-acta")  # el procesador de mentiras truena: la extracción falla y queda su corrida en error
    r = c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")},
               data={"procesador": "proc-acta", "version": "7", "documento": d_falla, "tipoDocumental": acta, "tenant": org}, headers=cab(adm))
    rev("(la extracción falla)", r.status_code >= 400, r.status_code)
    v = verificacion(adm, org, exp)
    rev("un intento que falló y sin datos: no_se_pudo_leer, con la extracción en error", v[d_falla] and v[d_falla]["estado"] == "no_se_pudo_leer" and v[d_falla]["extraccion"] == "error"
        and v[d_falla]["pendientes"] == 0, v[d_falla])
    rev("sin ningún intento sigue en null", v[d_sin] is None, v[d_sin])
    rev("los demás no cambian", v[d_acta]["estado"] == "verificado", v[d_acta])
    rev("no se puede verificar lo que no se leyó: 409", verificar(adm, org, d_falla).status_code == 409)
    respuestas["proc-acta"] = LIMPIA
    extraer(adm, org, d_falla, acta, "proc-acta")
    rev("al extraerse bien deja de estarlo", verificacion(adm, org, exp)[d_falla]["estado"] == "sin_pendientes")
    respuestas.pop("proc-acta")
    c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")},
           data={"procesador": "proc-acta", "version": "7", "documento": d_falla, "tipoDocumental": acta, "tenant": org}, headers=cab(adm))
    rev("un fallo posterior conserva los datos de antes (no vuelve a «no se pudo leer»)", verificacion(adm, org, exp)[d_falla]["estado"] == "sin_pendientes")

    titulo("7 · La zona de donde salió cada dato (HU 1 de HITL, NEX-618)")
    ancla = lambda a, z: {"textAnchor": {"textSegments": [{"startIndex": a, "endIndex": z}]}}  # noqa: E731
    caja = lambda x, y, w, h: {"boundingPoly": {"normalizedVertices": [{"x": x, "y": y}, {"x": x + w, "y": y}, {"x": x + w, "y": y + h}, {"x": x, "y": y + h}]}}  # noqa: E731
    texto = "ACME SA DE CV\nCapital 100\n"
    respuestas["proc-acta"] = {"document": {"text": texto, "pages": [{"pageNumber": 1, "dimension": {"width": 1000, "height": 1400, "unit": "pixels"}, "lines": [
        {"layout": {**ancla(0, 13), **caja(0.1, 0.2, 0.4, 0.05), "confidence": 0.99}},
        {"layout": {**ancla(14, 25), **caja(0.1, 0.3, 0.3, 0.05), "confidence": 0.99}},
    ]}], "entities": [
        {**entidad("denominacion", "ACME SA DE CV", 0.99), **ancla(0, 13)},
        entidad("capital", "100", 0.95),  # sin ancla: no se sabe de qué línea salió
    ]}}
    d_zona = subir(adm, org, 12)
    extraer(adm, org, d_zona, acta, "proc-acta")
    r = c.get(f"/expedientes/documentos/{d_zona}/datos", params={"tenant": org}, headers=cab(adm))
    campos = {x["ruta"]: x for x in r.json()["campos"]} if r.status_code == 200 else {}
    z = (campos.get("denominacion") or {}).get("zona")
    rev("el campo con línea trae su zona: página y caja en fracciones", bool(z) and z["pagina"] == 1 and abs(z["x"] - 0.1) < 1e-4 and abs(z["y"] - 0.2) < 1e-4
        and abs(z["ancho"] - 0.4) < 1e-4 and abs(z["alto"] - 0.05) < 1e-4, campos.get("denominacion"))
    rev("el campo sin línea trae zona null", "capital" in campos and campos["capital"]["zona"] is None, campos.get("capital"))
    rev("cada campo trae su umbral (o null si el tipo no lo fija)", all("umbral" in x for x in campos.values()), campos)
    rev("quien solo lee también recibe la zona", c.get(f"/expedientes/documentos/{d_zona}/datos", params={"tenant": org}, headers=cab(viewer)).json()["campos"][0]["zona"] is not None)
    corregir(adm, org, d_zona, "denominacion", "ACME SA")
    r = c.get(f"/expedientes/documentos/{d_zona}/datos", params={"tenant": org}, headers=cab(adm))
    rev("un campo corregido conserva la zona de lo que se leyó", {x["ruta"]: x for x in r.json()["campos"]}["denominacion"]["zona"] == z, r.text[:300])

    titulo("8 · «Archivos procesados» trae el estado y su motivo (HU 2 de HITL, NEX-619)")
    d_suelta = subir(adm, org, 13)  # sin expediente: también sale en la lista
    respuestas.pop("proc-acta")
    c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")},
           data={"procesador": "proc-acta", "version": "7", "documento": d_suelta, "tipoDocumental": acta, "tenant": org}, headers=cab(adm))
    r = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm))
    lista = {d["id"]: d for d in r.json()["documentos"]} if r.status_code == 200 else {}
    rev("cada documento de la lista trae la llave `verificacion`", r.status_code == 200 and lista and all("verificacion" in d for d in lista.values()), r.text[:300])
    v = (lista.get(d_limpio) or {}).get("verificacion") or {}
    # ACTA: socios[2].nombre con 60 % (confianza baja); capital y socios[2].acciones no vinieron (sin valor).
    rev("en duda, con su motivo: 2 sin valor y 1 con confianza baja", v.get("estado") == "requiere_verificacion" and v.get("pendientes") == 3
        and v.get("sinValor") == 2 and v.get("confianzaBaja") == 1, v)
    v = (lista.get(d_exig) or {}).get("verificacion") or {}
    rev("revisado con un campo que se dio por bueno: el motivo dice cuál quedaba (1 con confianza baja)", v.get("estado") == "verificado"
        and v.get("sinValor") == 0 and v.get("confianzaBaja") == 1 and v.get("verificadoEn") and v.get("solicitados") == 1, v)
    v = (lista.get(d_suelta) or {}).get("verificacion") or {}
    rev("el que no se pudo leer, aunque no esté en ningún expediente", v.get("estado") == "no_se_pudo_leer" and v.get("sinValor") == 0 and v.get("confianzaBaja") == 0, v)
    rev("sin ningún intento: null", d_sin in lista and lista[d_sin]["verificacion"] is None, lista.get(d_sin))
    en_exp = verificacion(adm, org, exp)
    rev("lo mismo que dice el expediente, documento por documento", all(lista[d]["verificacion"] == en_exp[d] for d in en_exp), {d: (lista[d]["verificacion"], en_exp[d]) for d in en_exp if lista[d]["verificacion"] != en_exp[d]})
    rev("el expediente también trae el motivo", en_exp[d_limpio]["sinValor"] == 2 and en_exp[d_limpio]["confianzaBaja"] == 1, en_exp[d_limpio])
    r = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(viewer))
    rev("quien solo lee también la recibe", r.status_code == 200 and {d["id"]: d for d in r.json()["documentos"]}[d_limpio]["verificacion"]["estado"] == "requiere_verificacion", r.text[:300])
    rev("no trae documentos de otra organización", d_ajeno not in lista)
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print(f"\n{'TODO BIEN' if fallos == 0 else f'{fallos} FALLA(S)'}")
sys.exit(1 if fallos else 0)

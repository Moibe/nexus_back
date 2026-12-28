"""¿Funcionan los DESCARTES y lo demás de la HU 4 de HITL? (NEX-621, migración `0030`, `routers/expedientes.py`)

    .venv/Scripts/python verificar_descartes.py
    .venv/Scripts/python verificar_descartes.py --dejar     (deja vivo el contenedor para investigar)

Moibe, 2026-12-14: «si, adelante» (entrega 1 de la HU 4: criterios 3, 6, 7 y 8). Corre contra el SQL Server desechable de `pruebas_sql.py`; el
clasificador y Document AI son de mentiras.

Lo que se prueba:

- tipo documental repetido: los dos se marcan; «eleccion» deja uno y DESCARTA los demás (`otro_elegido`, a favor del elegido, quién y cuándo); sin otro
  del mismo tipo, 409; quien solo lee, 403;
- `descartados` del expediente: el documento ya no cuenta (total, tipo repetido) pero se ve aparte, del más reciente al más viejo;
- descartar con motivo; el DELETE de siempre también descarta (sin motivo); motivo inválido no cambia nada; documento que no está, 404;
- devolver: vuelve a contar y se cierra el descarte; devolver lo que no está descartado, 404; meterlo por la API también cierra el descarte;
- un tipo que ADMITE VARIOS no se marca repetido, «eleccion» da 409, y un proceso que lo usa toma el más reciente (`usado`, primero en `encontrados`);
- volver a procesar: con tipo, solo extrae (sin clasificar); sin tipo, clasifica y extrae; deja `CASE_DOCUMENT_REPROCESSED`;
- reemplazar: sube el nuevo (se clasifica y se extrae) y descarta el viejo (`reemplazado`, a favor del nuevo); formato inválido o documento que no está
  en el expediente no dejan nada;
- la base: las restricciones de `caseDocumentDiscards` y que borrar el expediente se lleva sus descartes.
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

BASE = pruebas_sql.preparar("nexus-descartes-prueba", 14374, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-descartes-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auditoria as bitacora  # noqa: E402
from servicios import auth, ia, tipos_documentales, usuarios  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402

fallos = 0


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


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, campos: list | None = None) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {"nombre": nombre, "descripcion": "", "estado": "activo", "procesadorId": procesador, **({"campos": campos} if campos else {})}
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def entidad(tipo: str, texto: str, confianza: float = 0.95) -> dict:
    return {"type": tipo, "mentionText": texto, "confidence": confianza, "pageAnchor": {"pageRefs": [{"page": 0}]}}


def respuesta(*entidades) -> dict:
    return {"document": {"text": "", "pages": [{}], "entities": list(entidades)}}


# ── Document AI de mentiras: la extracción contesta lo que diga `respuestas[procesador]` (sin respuesta, truena); el clasificador lee la marca
#    `#TIPO=<id>` que cada archivo de prueba trae en su contenido (sin marca, «otro»). Se cuentan las llamadas de cada uno.
respuestas: dict[str, dict] = {}
llamadas = {"extraer": 0, "clasificar": 0}


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    llamadas["extraer"] += 1
    if procesador_id not in respuestas:
        raise RuntimeError("Document AI de mentiras: sin respuesta")
    return respuestas[procesador_id]


async def _estructura_falsa(procesador_id):
    campo = "saldo" if procesador_id == "proc-edc" else "curp"
    return {campo: {"obligatorio": True, "multiple": False}}


reclasificar_como: dict[str, str] = {}
#: Sección 6b (0031): la confianza y los tipos cercanos que dice el clasificador de mentiras para un tipo (sin entrada: 91 % y ninguno).
confianza_de: dict[str, float] = {}
alternativas_de: dict[str, list] = {}


async def _clasificar_falso(contenido: bytes, mime_type: str, tenant: str) -> dict:
    llamadas["clasificar"] += 1
    marca = contenido.split(b"#TIPO=")[-1].split(b"\n")[0].decode() if b"#TIPO=" in contenido else ""
    marca = reclasificar_como.get(marca, marca)
    return {"categoria": normalizar_nombre(marca) if marca else "otro", "confianza": confianza_de.get(marca, 91.0), "alternativas": alternativas_de.get(marca, [])}


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]
ia.clasificar_documento = _clasificar_falso  # type: ignore[assignment]


def archivo(n: int, tipo: str | None) -> bytes:
    return b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n" + f"%{n}\n".encode() + (f"#TIPO={tipo}\n".encode() if tipo else b"")


def subir(bearer: str, tenant: str, exp: str, n: int, tipo: str | None) -> dict:
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": (f"doc{n}.pdf", archivo(n, tipo), "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()


def ver(bearer: str, tenant: str, exp: str) -> dict:
    r = c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def ids(lista: list[dict]) -> list[str]:
    return [d["id"] for d in lista]


def eleccion(bearer, tenant, exp, documento):
    return c.post(f"/expedientes/{exp}/tipos-repetidos/eleccion", json={"tenant": tenant, "documento": documento}, headers=cab(bearer))


def descarte(bearer, tenant, exp, doc, motivo=None):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/descarte", json={"tenant": tenant, **({"motivo": motivo} if motivo is not None else {})}, headers=cab(bearer))


def devolucion(bearer, tenant, exp, doc):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/devolucion", json={"tenant": tenant}, headers=cab(bearer))


def reproceso(bearer, tenant, exp, doc):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/reproceso", json={"tenant": tenant}, headers=cab(bearer))


def reemplazo(bearer, tenant, exp, doc, contenido: bytes, nombre="nuevo.pdf", mime="application/pdf"):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/reemplazo", files={"archivo": (nombre, contenido, mime)}, data={"tenant": tenant}, headers=cab(bearer))


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


def cuantos(sql: str, *params) -> int:
    k = base().cursor()
    k.execute(sql, *params)
    return k.fetchone()[0]


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    r = c.post("/usuarios/", json={"nombre": "Vera", "apellidoPaterno": "Prueba", "email": "viewer@ejemplo.com", "rol": "VIEWER"}, headers=cab(adm))
    viewer = con_primer_acceso("viewer@ejemplo.com", r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-48!")
    ine = tipo_documental(adm, org, "INE", "proc-ine", [{"nombre": "CURP", "tipoDato": "texto"}])
    edc = tipo_documental(adm, org, "Estado de cuenta", "proc-edc", [{"nombre": "Saldo", "tipoDato": "texto"}])
    respuestas["proc-ine"] = respuesta(entidad("curp", "PEPJ800101HDFRRN09"))
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Juan Pérez"}, headers=cab(adm)).json()["id"]
    ine1 = subir(adm, org, exp, 1, ine)
    ine2 = subir(adm, org, exp, 2, ine)
    i1, i2 = ine1["documento"]["id"], ine2["documento"]["id"]
    rev("montaje: dos INE subidos, clasificados y extraídos",
        ine1["clasificacion"]["estado"] == "clasificado" and ine2["extraccion"]["estado"] == "extraido", (ine1["clasificacion"], ine2["extraccion"]))

    titulo("1 · Tipo documental repetido: elegir cuál se usa (criterio 7)")
    e = ver(adm, org, exp)
    rev("los dos se marcan y el expediente trae el tipo repetido", all(d["duplicado"] for d in e["documentos"]) and len(e["duplicados"]) == 1, e["duplicados"])
    rev("todavía no hay descartados", e["descartados"] == [], e["descartados"])
    rev("quien solo lee no elige: 403", eleccion(viewer, org, exp, i2).status_code == 403)
    rev("con el tenant de otra organización: 403", eleccion(adm, otra, exp, i2).status_code == 403)
    rev("un documento que no está en el expediente: 404", eleccion(adm, org, exp, "documento-" + "0" * 32).status_code == 404)
    r = eleccion(adm, org, exp, i2)
    rev("elegir el segundo: 200, descarta el primero", r.status_code == 200 and r.json()["usado"] == i2 and r.json()["descartados"] == [i1]
        and r.json()["tipo"]["nombre"] == "INE", r.text)
    e = ver(adm, org, exp)
    rev("ya no cuenta: el expediente tiene uno, sin tipo repetido", ids(e["documentos"]) == [i2] and e["totalDocumentos"] == 1 and e["duplicados"] == []
        and not e["documentos"][0]["duplicado"], e)
    d = e["descartados"][0] if e["descartados"] else {}
    rev("…y se ve en descartados: otro elegido, a favor del segundo, quién y cuándo",
        ids(e["descartados"]) == [i1] and d["descarte"]["tipo"] == "otro_elegido" and d["descarte"]["aFavorDe"] == {"id": i2, "nombre": "doc2.pdf"}
        and d["descarte"]["descartadoPorNombre"] == "Rita Alfa" and d["descarte"]["descartadoEn"] and d["descarte"]["motivo"] is None
        and d["nombreOriginal"] == "doc1.pdf", d)
    r = eleccion(adm, org, exp, i2)
    rev("elegir otra vez: 409 sin_repetidos", r.status_code == 409 and r.json()["detail"]["codigo"] == "sin_repetidos", r.text)
    ev = [x for x in bitacora.eventos({"CASE_DOCUMENT_REMOVED"}) if x.get("documentoId") == i1]
    rev("queda CASE_DOCUMENT_REMOVED con el descarte y a favor de cuál", len(ev) == 1 and ev[0].get("descarte") == "otro_elegido" and ev[0].get("aFavorDe") == i2, ev)

    titulo("2 · Devolver un descartado")
    rev("quien solo lee no devuelve: 403", devolucion(viewer, org, exp, i1).status_code == 403)
    r = devolucion(adm, org, exp, i1)
    rev("devolver: 200", r.status_code == 200, r.text)
    e = ver(adm, org, exp)
    rev("vuelve a contar (y vuelve el tipo repetido); ya no está en descartados", sorted(ids(e["documentos"])) == sorted([i1, i2]) and len(e["duplicados"]) == 1
        and e["descartados"] == [], e)
    rev("devolver lo que no está descartado: 404", devolucion(adm, org, exp, i1).status_code == 404)
    rev("en la base: el descarte quedó cerrado con quién y cuándo", cuantos(
        "SELECT count(*) FROM nexus.caseDocumentDiscards WHERE restoredAt IS NOT NULL AND restoredBy IS NOT NULL") == 1)
    rev("queda CASE_DOCUMENT_RESTORED", len(bitacora.eventos({"CASE_DOCUMENT_RESTORED"})) == 1)

    titulo("3 · Descartar a mano, con motivo (criterio 3)")
    r = descarte(adm, org, exp, i1, "x" * 501)
    rev("motivo de más de 500: 400 y no cambia nada", r.status_code == 400 and len(ver(adm, org, exp)["documentos"]) == 2, r.text)
    rev("quien solo lee no descarta: 403", descarte(viewer, org, exp, i1).status_code == 403)
    rev("un documento que no está: 404", descarte(adm, org, exp, "documento-" + "1" * 32).status_code == 404)
    r = descarte(adm, org, exp, i1, "  Copia   ilegible ")
    e = ver(adm, org, exp)
    d = e["descartados"][0] if e["descartados"] else {}
    rev("descartar con motivo: sale, y el descarte es manual, con el motivo limpio y sin «a favor de»", r.status_code == 200 and ids(e["documentos"]) == [i2]
        and d.get("descarte", {}).get("tipo") == "manual" and d["descarte"]["motivo"] == "Copia ilegible" and d["descarte"]["aFavorDe"] is None, (r.text, d))
    rev("descartar lo que ya está descartado: 404", descarte(adm, org, exp, i1).status_code == 404)
    r = c.put(f"/expedientes/{exp}/documentos/{i1}", params={"tenant": org}, headers=cab(adm))
    e = ver(adm, org, exp)
    rev("meterlo otra vez por la API cierra su descarte", r.status_code == 200 and i1 in ids(e["documentos"]) and e["descartados"] == [], e["descartados"])
    r = c.delete(f"/expedientes/{exp}/documentos/{i1}", params={"tenant": org}, headers=cab(adm))
    e = ver(adm, org, exp)
    rev("el DELETE de siempre también descarta (manual, sin motivo)", r.status_code == 200 and ids(e["descartados"]) == [i1]
        and e["descartados"][0]["descarte"]["tipo"] == "manual" and e["descartados"][0]["descarte"]["motivo"] is None, e["descartados"])
    rev("…y lo anota con el descarte", any(x.get("documentoId") == i1 and x.get("descarte") == "manual" and "motivo" not in x
                                           for x in bitacora.eventos({"CASE_DOCUMENT_REMOVED"})))
    rev("el documento no se borró", cuantos("SELECT count(*) FROM nexus.documents WHERE publicId = ?", i1) == 1)
    rev("quien solo lee ve los descartados", ids(ver(viewer, org, exp)["descartados"]) == [i1])
    rev("otra organización no ve el expediente: 404", c.get(f"/expedientes/{exp}", params={"tenant": otra}, headers=cab(adm_b)).status_code == 404)
    rev("(se devuelve para lo que sigue)", devolucion(adm, org, exp, i1).status_code == 200)

    titulo("4 · Un tipo que ADMITE VARIOS (criterio 8)")
    respuestas["proc-edc"] = respuesta(entidad("saldo", "100"))
    e1 = subir(adm, org, exp, 3, edc)["documento"]["id"]
    respuestas["proc-edc"] = respuesta(entidad("saldo", "200"))
    e2 = subir(adm, org, exp, 4, edc)["documento"]["id"]
    e = ver(adm, org, exp)
    rev("sin el interruptor: los dos estados de cuenta se marcan repetidos", {g["tipoNombre"] for g in e["duplicados"]} == {"INE", "Estado de cuenta"}, e["duplicados"])

    # Un proceso que lee el saldo del estado de cuenta.
    def cable(origen, salida, destino, entrada):
        return {"id": f"cable-{origen}-{salida}-{destino}-{entrada}", "source": origen, "sourceHandle": salida, "target": destino, "targetHandle": entrada}

    pid = "proceso-" + uuid.uuid4().hex
    datos_p = {
        "nombre": "Saldo suficiente", "descripcion": "",
        "nodos": [
            {"id": f"tipo-{edc}", "type": "tipo-documental", "position": {"x": 0, "y": 0}, "data": {"tipoId": edc}},
            {"id": "operador-1", "type": "operador", "position": {"x": 300, "y": 0}, "data": {"operador": "igual", "a": "", "b": ""}},
            {"id": "constante-1", "type": "constante", "position": {"x": 300, "y": 400}, "data": {"familia": "texto", "valor": "200"}},
            {"id": "resultado-final", "type": "resultado-final", "position": {"x": 1000, "y": 0}, "data": {"si": "Sí", "no": "No", "sin": "Pendiente"}},
        ],
        "aristas": [cable(f"tipo-{edc}", "Saldo", "operador-1", "a"), cable("constante-1", "valor", "operador-1", "b"), cable("operador-1", "resultado", "resultado-final", "a")],
    }
    r = c.put(f"/procesos/{pid}", json={"tenant": org, "revision": 0, "datos": datos_p}, headers=cab(adm))
    assert r.status_code == 200, r.text
    prep = c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": exp, "proceso": pid}, headers=cab(adm)).json()
    rev("…y el proceso los ve como duplicados (no corre)", [g["tipoId"] for g in prep["duplicados"]] == [edc], prep.get("duplicados"))

    actual = tipos_documentales.obtener(org, edc)
    r = c.put(f"/tipos-documentales/{edc}", json={"tenant": org, "revision": actual["revision"], "datos": {**actual["datos"], "admiteVarios": True}}, headers=cab(adm))
    rev("prender «Admite varios» con el tipo ACTIVO se puede (no es su definición)", r.status_code == 200, r.text)
    e = ver(adm, org, exp)
    rev("con el interruptor: el estado de cuenta ya no es repetido (el INE sí)", [g["tipoNombre"] for g in e["duplicados"]] == ["INE"]
        and not any(d["duplicado"] for d in e["documentos"] if d["id"] in (e1, e2)), e["duplicados"])
    r = eleccion(adm, org, exp, e1)
    rev("«eleccion» con un tipo que admite varios: 409 sin_repetidos", r.status_code == 409, r.text)
    prep = c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": exp, "proceso": pid}, headers=cab(adm)).json()
    doc = next(x for x in prep["documentos"] if x["tipoId"] == edc)
    rev("el proceso ya corre: sin duplicados, usa el más reciente (primero en encontrados) con SUS valores",
        prep["duplicados"] == [] and doc.get("usado") == e2 and doc["encontrados"][0]["id"] == e2 and len(doc["encontrados"]) == 2
        and "200" in json.dumps(doc["valores"]) and "100" not in json.dumps(doc["valores"]), doc)
    rev("el tipo guardó admiteVarios", tipos_documentales.admite_varios(tipos_documentales.obtener(org, edc)))

    titulo("5 · Volver a procesar desde el expediente (criterio 6)")
    respuestas.pop("proc-ine")
    falla = subir(adm, org, exp, 5, ine)
    f1 = falla["documento"]["id"]
    estado = next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == f1)["verificacion"]
    rev("montaje: un INE cuya extracción falló queda «no se pudo leer»", falla["extraccion"]["estado"] == "error" and estado and estado["estado"] == "no_se_pudo_leer", (falla["extraccion"], estado))
    respuestas["proc-ine"] = respuesta(entidad("curp", "LOPA900202MDFRRN01"))
    rev("quien solo lee no reprocesa: 403", reproceso(viewer, org, exp, f1).status_code == 403)
    rev("un documento que no está en el expediente: 404", reproceso(adm, org, exp, "documento-" + "2" * 32).status_code == 404)
    antes = dict(llamadas)
    r = reproceso(adm, org, exp, f1)
    j = r.json() if r.status_code == 200 else {}
    rev("con tipo: solo vuelve a extraer (no clasifica) y ahora sí extrae", r.status_code == 200 and j["clasificacion"]["reclasificado"] is False
        and j["extraccion"]["estado"] == "extraido" and llamadas["clasificar"] == antes["clasificar"] and llamadas["extraer"] == antes["extraer"] + 1, (r.text, llamadas, antes))
    estado = next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == f1)["verificacion"]
    rev("…y el documento ya tiene datos", estado["estado"] == "sin_pendientes", estado)
    sin = subir(adm, org, exp, 6, None)
    s1 = sin["documento"]["id"]
    rev("montaje: un archivo que el clasificador no reconoce queda sin tipo", sin["clasificacion"]["estado"] == "sin_tipo"
        and next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == s1)["tipoDocumental"] is None, sin["clasificacion"])
    r = reproceso(adm, org, exp, s1)
    rev("sin tipo: vuelve a clasificar (y sigue sin tipo, sin extraer)", r.status_code == 200 and r.json()["clasificacion"]["reclasificado"] is True
        and r.json()["clasificacion"]["estado"] == "sin_tipo" and r.json()["extraccion"]["estado"] == "sin_tipo", r.text)
    reclasificar_como[""] = ine  # ahora el clasificador lo reconoce como INE
    r = reproceso(adm, org, exp, s1)
    rev("…y si ahora lo reconoce, clasifica Y extrae", r.status_code == 200 and r.json()["clasificacion"]["estado"] == "clasificado"
        and r.json()["extraccion"]["estado"] == "extraido", r.text)
    reclasificar_como.clear()
    ev = bitacora.eventos({"CASE_DOCUMENT_REPROCESSED"})
    rev("queda CASE_DOCUMENT_REPROCESSED con cómo terminó cada paso", len(ev) == 3 and ev[-1].get("extraccion") == "extraido", ev[-1:])

    titulo("6 · Reemplazar el archivo (criterio 6)")
    total_docs = cuantos("SELECT count(*) FROM nexus.documents")
    r = reemplazo(adm, org, exp, f1, b"no soy un pdf", "x.txt", "text/plain")
    rev("formato no admitido: 400 y no sube nada", r.status_code == 400 and cuantos("SELECT count(*) FROM nexus.documents") == total_docs, r.text)
    r = reemplazo(adm, org, exp, "documento-" + "3" * 32, archivo(7, ine))
    rev("un documento que no está en el expediente: 404 y no sube nada", r.status_code == 404 and cuantos("SELECT count(*) FROM nexus.documents") == total_docs, r.text)
    rev("quien solo lee no reemplaza: 403", reemplazo(viewer, org, exp, f1, archivo(7, ine)).status_code == 403)
    r = reemplazo(adm, org, exp, f1, archivo(7, ine), "ine-nueva.pdf")
    j = r.json() if r.status_code == 201 else {}
    nuevo = (j.get("documento") or {}).get("id")
    rev("reemplazar: 201, el nuevo se clasifica y se extrae", r.status_code == 201 and j["reemplazado"] == f1 and j["clasificacion"]["estado"] == "clasificado"
        and j["extraccion"]["estado"] == "extraido", r.text)
    e = ver(adm, org, exp)
    d = next((x for x in e["descartados"] if x["id"] == f1), {})
    rev("el viejo queda descartado como reemplazado, a favor del nuevo; el nuevo está en el expediente",
        nuevo in ids(e["documentos"]) and f1 not in ids(e["documentos"]) and d.get("descarte", {}).get("tipo") == "reemplazado"
        and d["descarte"]["aFavorDe"] == {"id": nuevo, "nombre": "ine-nueva.pdf"}, (ids(e["documentos"]), d))
    rev("descartados del más reciente al más viejo", ids(e["descartados"])[0] == f1, ids(e["descartados"]))

    titulo("6b · Clasificación dudosa: confirmar el tipo o elegir otro (criterios 4 y 5, 0031)")
    confianza_de[ine] = 62.0
    alternativas_de[ine] = [
        {"categoria": normalizar_nombre(ine), "confianza": 62.0},  # el ganador repetido: no cuenta
        {"categoria": "otro", "confianza": 30.0},  # «otro» no es un tipo
        {"categoria": normalizar_nombre(edc), "confianza": 21.0},
        {"categoria": "tipo-que-ya-no-existe", "confianza": 5.0},
    ]
    du = subir(adm, org, exp, 8, ine)["documento"]["id"]
    du2 = subir(adm, org, exp, 9, ine)["documento"]["id"]
    confianza_de.clear()
    alternativas_de.clear()
    claro = subir(adm, org, exp, 10, edc)["documento"]["id"]

    def clasif(i):
        return next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == i)["clasificacion"]

    cl = clasif(du)
    rev("con 62 %: dudosa, del modelo, con su tipo cercano (sin el ganador, sin «otro», sin los que no existen)",
        cl["dudosa"] is True and cl["porPersona"] is False and cl["confianza"] == 62.0 and cl["tipoId"] == ine
        and cl["alternativas"] == [{"id": edc, "nombre": "Estado de cuenta", "confianza": 21.0}], cl)
    rev("con 91 %: no es dudosa", clasif(claro)["dudosa"] is False, clasif(claro))

    def elegir(bearer, i, tipo):
        return c.post(f"/expedientes/{exp}/documentos/{i}/tipo", json={"tenant": org, "tipo": tipo}, headers=cab(bearer))

    rev("quien solo lee no decide el tipo: 403", elegir(viewer, du, ine).status_code == 403)
    rev("un tipo que no existe: 404", elegir(adm, du, "tipo-" + "9" * 32).status_code == 404)
    rev("un documento que no está en el expediente: 404", c.post(f"/expedientes/{exp}/documentos/{'documento-' + '4' * 32}/tipo", json={"tenant": org, "tipo": ine}, headers=cab(adm)).status_code == 404)
    antes = dict(llamadas)
    r = elegir(adm, du, ine)
    rev("confirmar el propuesto: 200, sin volver a extraer ni clasificar", r.status_code == 200 and r.json()["confirmado"] is True and r.json()["extraccion"] is None
        and llamadas == antes, (r.text, llamadas, antes))
    cl = clasif(du)
    rev("…y deja de ser dudosa: la última palabra es de una persona", cl["dudosa"] is False and cl["porPersona"] is True and cl["tipoId"] == ine, cl)
    antes = dict(llamadas)
    r = elegir(adm, du2, edc)
    j = r.json() if r.status_code == 200 else {}
    rev("elegir otro: 200, se vuelve a extraer con ese tipo (una extracción, ninguna clasificación)", r.status_code == 200 and j["confirmado"] is False
        and j["tipo"] == {"id": edc, "nombre": "Estado de cuenta"} and j["extraccion"]["estado"] == "extraido"
        and llamadas["extraer"] == antes["extraer"] + 1 and llamadas["clasificar"] == antes["clasificar"], (r.text, llamadas, antes))
    d2 = next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == du2)
    rev("…y el documento ya es de ese tipo; su clasificación deja de ser dudosa, y falta que alguien confirme el tipo elegido (NEX-676)", d2["tipoDocumental"]["id"] == edc
        and d2["clasificacion"]["dudosa"] is False and d2["verificacion"]["tipoAMano"]["pendiente"] is True and j["tipoPorRevisar"] is True, d2)
    ev = [x for x in bitacora.eventos({"DOCUMENT_TYPE_CONFIRMED", "DOCUMENT_RECLASSIFIED"})]
    rev("bitácora: DOCUMENT_TYPE_CONFIRMED y DOCUMENT_RECLASSIFIED con el tipo de antes y el nuevo",
        len(ev) == 2 and ev[0].get("tipo") == ine and ev[-1].get("tipoAnterior") == ine and ev[-1].get("tipo") == edc, ev)
    con = base()
    k = con.cursor()
    try:
        k.execute("UPDATE TOP (1) nexus.documentClassifications SET source = 'Persona'")
        con.rollback()
        rev("source en mayúsculas: rechazado", False)
    except Exception:  # noqa: BLE001
        con.rollback()
        rev("source en mayúsculas: rechazado", True)
    try:
        k.execute("UPDATE TOP (1) nexus.documentClassifications SET alternativesJson = 'no es json'")
        con.rollback()
        rev("alternativesJson que no es JSON: rechazado", False)
    except Exception:  # noqa: BLE001
        con.rollback()
        rev("alternativesJson que no es JSON: rechazado", True)

    titulo("6c · Documento sin tipo: detectar campos, aceptar como genérico; separar por páginas (criterios 1, 2 y 9, 0032)")
    from servicios import almacen
    from servicios import generico as srv_generico

    detectados = {"n": 0}

    async def _detectar_falso(contenido, mime):
        detectados["n"] += 1
        return {"campos": srv_generico.limpiar([{"nombre": "Folio", "valor": "A-123", "pagina": 1}, {"nombre": "folio", "valor": "A-123"},
                                                {"nombre": "Fecha", "valor": " 01/02/2026 ", "pagina": 1}, {"nombre": "", "valor": "x"}]), "modelo": "gemini-prueba"}

    srv_generico.detectar = _detectar_falso  # type: ignore[assignment]
    suelto = subir(adm, org, exp, 11, None)["documento"]["id"]

    def post(bearer, i, que, cuerpo=None):
        return c.post(f"/expedientes/{exp}/documentos/{i}/{que}", json={"tenant": org, **(cuerpo or {})}, headers=cab(bearer))

    def doc(i):
        return next(d for d in ver(adm, org, exp)["documentos"] if d["id"] == i)

    rev("sin tipo y sin detectar: no trae «generico»", doc(suelto).get("generico") is None, doc(suelto))
    r = post(adm, suelto, "generico")
    rev("aceptar sin haber detectado: 409 sin_deteccion", r.status_code == 409 and r.json()["detail"]["codigo"] == "sin_deteccion", r.text)
    rev("quien solo lee no detecta: 403", post(viewer, suelto, "deteccion").status_code == 403)
    r = post(adm, du2, "deteccion")
    rev("un documento CON tipo no se detecta: 409 ya_tiene_tipo (y no se gasta)", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_tiene_tipo" and detectados["n"] == 0, r.text)
    r = post(adm, suelto, "deteccion")
    g = r.json().get("generico", {}) if r.status_code == 200 else {}
    rev("detectar: 200, los pares limpios (sin repetidos ni vacíos) y aún no aceptado", r.status_code == 200 and detectados["n"] == 1
        and g["campos"] == [{"nombre": "Folio", "valor": "A-123", "pagina": 1}, {"nombre": "Fecha", "valor": "01/02/2026", "pagina": 1}]
        and g["aceptado"] is False and g["modelo"] == "gemini-prueba", r.text)
    rev("detectar no cambia el estado del documento", (doc(suelto).get("verificacion") or {}).get("generico") is None)
    r = post(adm, suelto, "generico")
    rev("aceptar como genérico: 200 y aceptado", r.status_code == 200 and r.json()["generico"]["aceptado"] is True, r.text)
    v = doc(suelto)["verificacion"]
    rev("…y queda «Revisado» con la marca genérico y quién", v["estado"] == "verificado_sin_solicitud" and v["generico"] is True and v["verificadoPor"], v)
    rev("bitácora: DOCUMENT_FIELDS_DETECTED y DOCUMENT_ACCEPTED_AS_GENERIC",
        len(bitacora.eventos({"DOCUMENT_FIELDS_DETECTED"})) == 1 and len(bitacora.eventos({"DOCUMENT_ACCEPTED_AS_GENERIC"})) == 1)

    import io as _io

    import pypdf

    w = pypdf.PdfWriter()
    for _ in range(5):
        w.add_blank_page(width=200, height=200)
    buf = _io.BytesIO()
    w.write(buf)
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": ("lote.pdf", buf.getvalue(), "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    lote = r.json()["documento"]["id"]
    rev("separar con rangos encimados: 400 con el motivo", (lambda x: x.status_code == 400 and "encimarse" in x.text)(post(adm, lote, "separacion", {"paginas": "1-3, 3-5"})))
    rev("separar fuera del documento: 400", (lambda x: x.status_code == 400 and "5 páginas" in x.text)(post(adm, lote, "separacion", {"paginas": "1-2, 4-9"})))
    rev("separar en el documento entero: 400", post(adm, lote, "separacion", {"paginas": "1-5"}).status_code == 400)
    rev("separar algo que no es PDF de varias páginas (una sola página): 400", post(adm, suelto, "separacion", {"paginas": "1"}).status_code == 400)
    antes_docs = len(ver(adm, org, exp)["documentos"])
    r = post(adm, lote, "separacion", {"paginas": "1-2, 3-5"})
    j = r.json() if r.status_code == 200 else {}
    rev("separar «1-2, 3-5»: dos documentos nuevos, con su nombre y sus páginas, clasificados", r.status_code == 200 and len(j["partes"]) == 2
        and j["partes"][0]["documento"]["nombreOriginal"] == "lote (págs. 1-2).pdf" and j["partes"][1]["paginas"] == [3, 5]
        and all(p_["clasificacion"]["estado"] for p_ in j["partes"]), r.text)
    e = ver(adm, org, exp)
    d = next((x for x in e["descartados"] if x["id"] == lote), {})
    rev("el original sale como «separado» a favor de la primera parte, con el motivo; las partes están en el expediente",
        len(e["documentos"]) == antes_docs + 1 and lote not in ids(e["documentos"]) and d.get("descarte", {}).get("tipo") == "separado"
        and d["descarte"]["aFavorDe"]["id"] == j["partes"][0]["documento"]["id"] and d["descarte"]["motivo"] == "Se separó en 2 documentos", (d, len(e["documentos"]), antes_docs))
    paginas = [len(pypdf.PdfReader(_io.BytesIO(almacen.leer(x["rutaRelativa"]))).pages) for x in e["documentos"] if x["id"] in [p_["documento"]["id"] for p_ in j["partes"]]]
    rev("cada parte tiene sus páginas (2 y 3)", sorted(paginas) == [2, 3], paginas)
    rev("bitácora: CASE_DOCUMENT_SPLIT con las partes", (lambda ev: len(ev) == 1 and len(ev[0]["partes"]) == 2)(bitacora.eventos({"CASE_DOCUMENT_SPLIT"})))

    titulo("7 · La base")
    con = base()
    k = con.cursor()
    k.execute("SELECT TOP (1) caseId, documentId FROM nexus.caseDocuments")
    caso, documento_db = k.fetchone()

    def insertar(tipo: str, favor, restaurado: bool = False) -> bool:
        try:
            k.execute(
                "INSERT INTO nexus.caseDocumentDiscards (caseId, documentId, discardKind, inFavorOfDocumentId, discardedBy, originalAddedAt, originalAddedBy, restoredAt, restoredBy) "
                "VALUES (?, ?, ?, ?, 'x', sysutcdatetime(), 'x', ?, ?)",
                caso, documento_db, tipo, favor, *(("2026-12-14", None) if restaurado else (None, None)),
            )
            con.rollback()
            return True
        except Exception:  # noqa: BLE001
            con.rollback()
            return False

    rev("tipo en mayúsculas: rechazado", not insertar("MANUAL", None))
    rev("tipo desconocido: rechazado", not insertar("borrado", None))
    rev("manual con «a favor de»: rechazado", not insertar("manual", documento_db))
    rev("otro elegido sin «a favor de»: rechazado", not insertar("otro_elegido", None))
    rev("a favor de sí mismo: rechazado", not insertar("otro_elegido", documento_db))
    rev("restoredAt sin restoredBy: rechazado", not insertar("manual", None, restaurado=True))
    rev("(un manual bien formado sí entra)", insertar("manual", None))
    k.execute("SELECT TOP (1) caseId, documentId FROM nexus.caseDocumentDiscards WHERE restoredAt IS NULL")
    abierto = k.fetchone()
    try:
        k.execute(
            "INSERT INTO nexus.caseDocumentDiscards (caseId, documentId, discardKind, discardedBy, originalAddedAt, originalAddedBy) VALUES (?, ?, 'manual', 'x', sysutcdatetime(), 'x')",
            *abierto,
        )
        con.rollback()
        rev("dos descartes abiertos del mismo documento en el mismo expediente: rechazado", False)
    except Exception:  # noqa: BLE001
        con.rollback()
        rev("dos descartes abiertos del mismo documento en el mismo expediente: rechazado", True)
    rev("borrar el expediente se lleva sus descartes", c.delete(f"/expedientes/{exp}", params={"tenant": org}, headers=cab(adm)).status_code == 200
        and cuantos("SELECT count(*) FROM nexus.caseDocumentDiscards") == 0)
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print(f"\n{'TODO BIEN' if fallos == 0 else f'{fallos} FALLA(S)'}")
sys.exit(1 if fallos else 0)

"""¿Un documento recibe su VEREDICTO al cargarlo? (historia B, NEX-678: migración `0042`, `servicios/ejecuciones.py`, `routers/expedientes.py`)

    .venv/Scripts/python verificar_veredicto_al_cargar.py

Corre contra el SQL Server desechable de `pruebas_sql.py` (sin Docker se salta y lo dice), con Document AI falseado: no se gasta en pruebas.

La «verificación externa» de un tipo documental es un PROCESO del motor de reglas (el que consulta la API con «Consultar API») que corre solo en cuanto
un documento de ese tipo termina de extraerse al subirlo a un expediente. El back no corre reglas: avisa con qué proceso se verifica, prepara la
ejecución sobre ESE documento y guarda lo que salió; quien corre las reglas es el servidor del front. Lo que se prueba aquí es la parte del back:

- el ajuste del tipo documental (`datos.verificacionAlCargar: {procesoId}`): se pone y se quita con el tipo ACTIVO, y lo que no tiene esa forma se rechaza;
- el aviso al cargar: subir, volver a procesar, reemplazar, elegir otro tipo y meter al expediente uno ya procesado devuelven `verificacionAlCargar:
  {procesoId}` solo cuando la extracción dejó algo que verificar y el tipo tiene el ajuste;
- `GET /ejecuciones/preparar?documento=…`: prepara la verificación de ESE documento (otros de su tipo no cuentan como repetidos), con el proceso del
  tipo si no se dice otro, y cada cosa que lo impide con su código;
- `POST /ejecuciones/` con `documentoId`: la corrida queda ligada al documento, se ve en el historial y deja rastro; uno que no es del expediente, 400;
- el veredicto de cada documento en el detalle del expediente: el de su verificación MÁS RECIENTE, con la causa cuando faltaron datos; solo dentro
  de ese expediente y de esa organización;
- lo que deja «Por decidir» al expediente cuando la verificación termina en una salida que pide decisión humana: por documento, no por proceso;
- lo que la base cuida (`CK_processRuns_verifiedDocumentId`);
- que el veredicto recién emitido no salga «Desactualizado», ni la extracción antes de la llegada del documento, aunque el reloj de este servidor y el de la
  base no coincidan.
"""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar()

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-veredicto-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"
os.environ["CORREO_MODO"] = "silencio"

import pyodbc  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
import routers.expedientes as router_expedientes  # noqa: E402
from servicios import auditoria as bitacora  # noqa: E402
from servicios import auth, datos_extraidos, ejecuciones, expedientes_sql, tipos_documentales, usuarios  # noqa: E402
from servicios import ia as servicio_ia  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402

fallos = 0
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def rev(descripcion: str, ok: bool, extra: object = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + str(extra)[:700] if extra != '' and not ok else ''}")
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
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Admin", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")


def pdf(n: int) -> bytes:
    return PDF + f"%{n}\n".encode()


def campo_def(nombre: str, tipo_dato: str = "texto") -> dict:
    return {
        "id": "campo-" + uuid.uuid4().hex[:8], "nombre": nombre, "tipoDato": tipo_dato, "valorEstructura": "", "descripcion": "", "obligatorio": False,
        "umbralConfianza": "80", "reglaTransformacion": "", "cardinalidad": "unico", "valoresLista": [], "valorListaEnCaptura": "", "subcampos": [],
    }


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, **mas) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {
        "nombre": nombre, "descripcion": "", "vertical": "", "campos": [campo_def("Nombre"), campo_def("Folio")], "pasoMaximo": 3, "guardadoEn": "2026-12-24T00:00:00Z",
        "estado": "activo", "version": 1, "procesadorId": procesador, "procesadorVersion": "1", "procesadorDisplayName": "", "ejemploDocumental": False, "activadoEn": None,
        "historialVersiones": [], "versionEnEdicion": None, "documentosEjemplo": [], "recortesPorDocumento": {}, **mas,
    }
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def el_tipo(bearer: str, tenant: str, tid: str) -> dict:
    return next(x for x in c.get("/tipos-documentales/", params={"tenant": tenant}, headers=cab(bearer)).json()["tipos"] if x["id"] == tid)


SIN = object()


def poner_verificacion(bearer: str, tenant: str, tid: str, valor: object = SIN):
    """Guarda el tipo con ese `verificacionAlCargar` (`SIN`: sin la llave)."""
    t = el_tipo(bearer, tenant, tid)
    datos = {k: v for k, v in t["datos"].items() if k != "verificacionAlCargar"}
    if valor is not SIN:
        datos["verificacionAlCargar"] = valor
    return c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": t["revision"], "datos": datos}, headers=cab(bearer))


def expediente(bearer: str, tenant: str, nombre: str) -> str:
    r = c.post("/expedientes/", json={"tenant": tenant, "nombre": nombre}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def subir_a(bearer: str, tenant: str, exp: str, nombre: str, contenido: bytes):
    return c.post(f"/expedientes/{exp}/documentos", files={"archivo": (nombre, contenido, "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))


def meter(bearer: str, tenant: str, exp: str, doc: str):
    return c.put(f"/expedientes/{exp}/documentos/{doc}", params={"tenant": tenant}, headers=cab(bearer))


def ver_exp(bearer: str, tenant: str, exp: str) -> dict:
    return c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer)).json()


def en_exp(bearer: str, tenant: str, exp: str, doc: str) -> dict:
    return next(d for d in ver_exp(bearer, tenant, exp)["documentos"] if d["id"] == doc)


# ── el dibujo de un proceso ──
def n_tipo(tipo_id: str) -> dict:
    return {"id": f"tipo-{tipo_id}", "type": "tipo-documental", "position": {"x": 0, "y": 0}, "data": {"tipoId": tipo_id}}


def cable(origen: str, salida: str | None, destino: str, entrada: str) -> dict:
    return {"id": f"cable-{origen}-{salida}-{destino}-{entrada}", "source": origen, "sourceHandle": salida, "target": destino, "targetHandle": entrada}


def proceso_de(tipo_id: str, nombre: str) -> dict:
    """«El nombre del documento es el esperado»: usa UN tipo documental y termina en una palabra."""
    return {
        "nombre": nombre, "descripcion": "",
        "nodos": [
            n_tipo(tipo_id),
            {"id": "operador-1", "type": "operador", "position": {"x": 300, "y": 10}, "data": {"operador": "igual", "a": "", "b": ""}},
            {"id": "constante-1", "type": "constante", "position": {"x": 300, "y": 400}, "data": {"familia": "texto", "valor": "Ana"}},
            {"id": "resultado-final", "type": "resultado-final", "position": {"x": 1000, "y": 0}, "data": {"si": "Cumple", "no": "No cumple", "sin": "Faltan datos"}},
        ],
        "aristas": [cable(f"tipo-{tipo_id}", "Nombre", "operador-1", "a"), cable("constante-1", "valor", "operador-1", "b"), cable("operador-1", "resultado", "resultado-final", "a")],
    }


def guardar_proceso(bearer: str, tenant: str, datos: dict) -> str:
    pid = "proceso-" + uuid.uuid4().hex
    r = c.put(f"/procesos/{pid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return pid


def preparar(bearer: str, tenant: str, exp: str, **mas):
    return c.get("/ejecuciones/preparar", params={"tenant": tenant, "expediente": exp, **mas}, headers=cab(bearer))


def registrar(bearer: str, cuerpo: dict):
    return c.post("/ejecuciones/", json=cuerpo, headers=cab(bearer))


# ── Document AI falseado ──
CL: dict = {"tipo": None}
EX: dict = {"alerta": False, "error": None}


async def clasificador_falso(contenido, mime_type, tenant):
    await asyncio.sleep(0)
    return {"categoria": normalizar_nombre(CL["tipo"]) if CL["tipo"] else "otro", "confianza": 93.0}


def campo_x(valor: str, conf: float = 91.0) -> dict:
    return {"value_raw": valor, "value_normalized": valor, "confianza": conf, "confianza_cruda": conf / 100, "metodo_confianza": "extractor_confidence", "page_number": 1}


async def extractor_falso(procesador, contenido, mime_type, version="", *args, **kwargs):
    await asyncio.sleep(0)
    if EX["error"] is not None:
        raise EX["error"]
    sello = hashlib.sha256(contenido).hexdigest()[:8]
    return {
        "confianza_promedio": 90.0, "confianza_minima": 85.0, "nombre": campo_x("Ana", 95.0), "folio": campo_x(f"{procesador}-{sello}", 85.0),
        "ocr": {"paginas": [{}]}, "_metadata": {"quality_alert": EX["alerta"], "paginas_totales": 1},
    }


def al_subir(tipo: str | None, alerta: bool = False, error: Exception | None = None) -> None:
    CL["tipo"] = tipo
    EX.update(alerta=alerta, error=error)


orig_clas, orig_ext = servicio_ia.clasificar_documento, servicio_ia.extraer_con_procesador
servicio_ia.clasificar_documento = clasificador_falso
servicio_ia.extraer_con_procesador = extractor_falso
try:
    titulo("0 · Montaje: dos organizaciones, tipos documentales con procesador y procesos que los usan")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    P = {}
    for rol in ("ANALISTA", "VIEWER"):
        correo = f"{rol.lower()}@ejemplo.com"
        r = c.post("/usuarios/", json={"nombre": rol.title(), "apellidoPaterno": "Prueba", "email": correo, "rol": rol}, headers=cab(adm))
        assert r.status_code == 201, r.text
        P[rol] = con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Cielo-Abierto-Verde-52!")
    td_pol = tipo_documental(adm, org, "Póliza", "proc-pol")
    td_rec = tipo_documental(adm, org, "Recibo", "proc-rec")
    td_b = tipo_documental(adm_b, otra, "Póliza de Beta", "proc-pol-b")
    pid = guardar_proceso(adm, org, proceso_de(td_pol, "Verificar póliza"))
    pid_rec = guardar_proceso(adm, org, proceso_de(td_rec, "Verificar recibo"))
    pid_b = guardar_proceso(adm_b, otra, proceso_de(td_b, "Verificar póliza de Beta"))
    rev("hay tipos documentales activos con su procesador y procesos que los usan", pid.startswith("proceso-") and el_tipo(adm, org, td_pol)["datos"]["estado"] == "activo")

    titulo("1 · El ajuste del tipo documental: con qué proceso se verifica al cargar")
    rev("un tipo recién creado no tiene verificación al cargar", tipos_documentales.verificaciones_al_cargar(org) == {} and "verificacionAlCargar" not in el_tipo(adm, org, td_pol)["datos"])
    r = poner_verificacion(adm, org, td_pol, {"procesoId": pid})
    rev("se pone con el tipo ACTIVO (no es parte de su definición): 200, y el tipo lo conserva", r.status_code == 200 and el_tipo(adm, org, td_pol)["datos"].get("verificacionAlCargar") == {"procesoId": pid}
        and el_tipo(adm, org, td_pol)["datos"]["estado"] == "activo", r.text[:300])
    rev("…y el servicio lo sabe: ese tipo, con ese proceso", tipos_documentales.verificaciones_al_cargar(org) == {td_pol: pid} and tipos_documentales.verificaciones_al_cargar(otra) == {})
    for que, valor in (("un texto suelto", pid), ("un objeto vacío", {}), ("un número por proceso", {"procesoId": 5}), ("algo que no es el id de un proceso", {"procesoId": "otra-cosa"}),
                       ("una llave de más", {"procesoId": pid, "extra": 1}), ("una lista", [pid])):
        r = poner_verificacion(adm, org, td_pol, valor)
        rev(f"{que}: 400 y no cambia nada", r.status_code == 400 and "verificación al cargar" in json.dumps(r.json(), ensure_ascii=False)
            and el_tipo(adm, org, td_pol)["datos"].get("verificacionAlCargar") == {"procesoId": pid}, r.text[:300])
    r = poner_verificacion(P["VIEWER"], org, td_pol, {"procesoId": pid_rec})
    rev("quien solo lee no lo cambia: 403", r.status_code == 403, r.text[:200])
    r = poner_verificacion(adm, org, td_pol, None)
    rev("con `null` se quita", r.status_code == 200 and tipos_documentales.verificaciones_al_cargar(org) == {}, r.text[:300])
    poner_verificacion(adm, org, td_pol, {"procesoId": pid})
    r = poner_verificacion(adm, org, td_pol)
    rev("…y sin la llave, también", r.status_code == 200 and tipos_documentales.verificaciones_al_cargar(org) == {}, r.text[:300])
    poner_verificacion(adm, org, td_pol, {"procesoId": pid})

    titulo("2 · El aviso al cargar: solo cuando hay algo que verificar")
    exp = expediente(adm, org, "Ana Torres")
    al_subir(td_pol)
    r = subir_a(adm, org, exp, "poliza.pdf", pdf(1))
    j = r.json()
    doc = j.get("documento", {}).get("id", "")
    rev("subir un documento de un tipo con verificación: 201, se extrae y la respuesta dice con qué proceso se verifica (CA-1)",
        r.status_code == 201 and j["extraccion"]["estado"] == "extraido" and j["verificacionAlCargar"] == {"procesoId": pid}, r.text[:400])
    al_subir(td_rec)
    r = subir_a(adm, org, exp, "recibo.pdf", pdf(2))
    doc_rec = r.json()["documento"]["id"]
    rev("uno de un tipo sin verificación: se extrae y no hay nada que verificar", r.json()["extraccion"]["estado"] == "extraido" and r.json()["verificacionAlCargar"] is None, r.text[:400])
    al_subir(None)
    r = subir_a(adm, org, exp, "cualquiera.pdf", pdf(3))
    doc_sin_tipo = r.json()["documento"]["id"]
    rev("uno que el clasificador no reconoció: nada que verificar", r.json()["extraccion"]["estado"] == "sin_tipo" and r.json()["verificacionAlCargar"] is None, r.text[:400])
    al_subir(td_pol, error=RuntimeError("Document AI caído"))
    otro_exp = expediente(adm, org, "Luis Mora")
    r = subir_a(adm, org, otro_exp, "poliza-falla.pdf", pdf(4))
    doc_falla = r.json()["documento"]["id"]
    rev("si la extracción falló no se verifica (todavía no hay datos): se verifica al volver a procesarlo", r.status_code == 201 and r.json()["extraccion"]["estado"] in ("error", "no_extraido")
        and r.json()["verificacionAlCargar"] is None, r.text[:400])
    al_subir(td_pol, alerta=True)
    r = subir_a(adm, org, otro_exp, "poliza-borrosa.pdf", pdf(5))
    doc_borroso = r.json()["documento"]["id"]
    rev("si se extrajo pero no se reconocieron los campos, sí se verifica: la regla dirá que faltan datos", r.json()["extraccion"]["estado"] == "no_reconocido"
        and r.json()["verificacionAlCargar"] == {"procesoId": pid}, r.text[:400])
    d = ver_exp(adm, org, exp)["documentos"]
    rev("el expediente dice de cada documento si se verifica al cargar: el de la póliza sí (todavía sin veredicto) y los demás no",
        {x["id"]: x.get("verificacionAlCargar", "falta") for x in d} == {doc: {"procesoId": pid, "ultima": None}, doc_rec: None, doc_sin_tipo: None}, [(x["nombre"] if "nombre" in x else x["id"], x.get("verificacionAlCargar", "falta")) for x in d])

    # Un documento ya procesado que entra a un expediente (desde «Archivos procesados»): la misma regla, con lo que quedó guardado.
    al_subir(None)
    de_archivos = expediente(adm, org, "Desde Archivos procesados")
    entradas = {que: meter(adm, org, de_archivos, d).json() for que, d in (("póliza", doc), ("recibo", doc_rec), ("sin tipo", doc_sin_tipo), ("falló", doc_falla), ("borroso", doc_borroso))}
    rev("meter a un expediente un documento ya procesado también avisa que se verifica, con las mismas reglas que al subirlo", all(e["agregado"] is True for e in entradas.values())
        and {que: e["verificacionAlCargar"] for que, e in entradas.items()} == {"póliza": {"procesoId": pid}, "recibo": None, "sin tipo": None, "falló": None, "borroso": {"procesoId": pid}},
        {que: e.get("verificacionAlCargar", "falta") for que, e in entradas.items()})
    r = meter(adm, org, de_archivos, doc)
    rev("…y si ya estaba no hay nada nuevo que verificar", r.json()["agregado"] is False and r.json()["verificacionAlCargar"] is None, r.text[:300])
    rev("…cada expediente tiene su propio veredicto: ahí todavía no se verifica", en_exp(adm, org, de_archivos, doc)["verificacionAlCargar"] == {"procesoId": pid, "ultima": None})
    al_subir(td_pol)
    r = c.post(f"/expedientes/{otro_exp}/documentos/{doc_falla}/reproceso", json={"tenant": org}, headers=cab(adm))
    rev("volver a procesar el que había fallado: ahora sí se extrae, y avisa que se verifica", r.status_code == 200 and r.json()["extraccion"]["estado"] == "extraido"
        and r.json()["verificacionAlCargar"] == {"procesoId": pid}, r.text[:400])
    r = c.post(f"/expedientes/{exp}/documentos/{doc_rec}/tipo", json={"tenant": org, "tipo": td_rec}, headers=cab(adm))
    rev("confirmar el tipo que ya tenía no vuelve a extraer: nada que verificar", r.status_code == 200 and r.json()["extraccion"] is None and r.json()["verificacionAlCargar"] is None, r.text[:400])
    al_subir(td_pol)
    r = c.post(f"/expedientes/{exp}/documentos/{doc_sin_tipo}/tipo", json={"tenant": org, "tipo": td_pol}, headers=cab(adm))
    rev("elegirle a mano un tipo con verificación: se extrae con ese tipo y avisa que se verifica", r.status_code == 200 and (r.json()["extraccion"] or {}).get("estado") == "extraido"
        and r.json()["verificacionAlCargar"] == {"procesoId": pid}, r.text[:400])
    al_subir(td_pol)
    r = c.post(f"/expedientes/{otro_exp}/documentos/{doc_falla}/reemplazo", files={"archivo": ("poliza-nueva.pdf", pdf(6), "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    doc_nuevo = r.json().get("documento", {}).get("id", "")
    rev("reemplazar un documento por otro: el nuevo se extrae y avisa que se verifica", r.status_code == 201 and r.json()["extraccion"]["estado"] == "extraido"
        and r.json()["verificacionAlCargar"] == {"procesoId": pid} and doc_nuevo != doc_falla, r.text[:400])

    titulo("3 · Preparar la verificación de UN documento")
    r = preparar(adm, org, exp, documento=doc)
    prep = r.json()
    rev("sin decir el proceso: 200 con el que su tipo documental tiene configurado, y dice qué documento se verifica", r.status_code == 200 and prep["proceso"]["id"] == pid
        and prep["documento"] == {"id": doc, "nombre": "poliza.pdf", "tipoId": td_pol}, r.text[:400])
    rev("…trae lo mismo que cualquier ejecución, más el documento", set(prep) == {"expediente", "proceso", "tipos", "documentos", "duplicados", "documento"}, sorted(prep))
    de_pol = next(x for x in prep["documentos"] if x["tipoId"] == td_pol)
    rev("…con los valores REALES de ese documento", [e["id"] for e in de_pol["encontrados"]] == [doc] and de_pol["valores"]["Nombre"]["valores"] == ["Ana"], de_pol)
    # El expediente ya tiene DOS pólizas (la que se subió y la que se eligió a mano): una ejecución de las de siempre las ve repetidas; la verificación de una, no.
    normal = preparar(adm, org, exp, proceso=pid).json()
    rev("con otra póliza en el expediente, una ejecución normal las ve repetidas…", [g["tipoId"] for g in normal["duplicados"]] == [td_pol] and "documento" not in normal
        and set(normal) == {"expediente", "proceso", "tipos", "documentos", "duplicados"}, normal.get("duplicados"))
    for cual in (doc, doc_sin_tipo):
        prep2 = preparar(adm, org, exp, documento=cual).json()
        suyo = next(x for x in prep2["documentos"] if x["tipoId"] == td_pol)
        rev(f"…y la verificación de cada una usa solo ESE documento, sin repetidos ({'la primera' if cual == doc else 'la segunda'})",
            prep2["duplicados"] == [] and [e["id"] for e in suyo["encontrados"]] == [cual] and suyo["valores"] is not None and prep2["documento"]["id"] == cual, prep2.get("duplicados"))
    r = preparar(adm, org, exp, documento=doc, proceso=pid)
    rev("diciendo el proceso también (así se reintenta con el mismo)", r.status_code == 200 and r.json()["documento"]["id"] == doc and r.json()["proceso"]["id"] == pid, r.text[:300])
    r = preparar(P["ANALISTA"], org, exp, documento=doc)
    rev("lo prepara quien ejecuta procesos (Analista)", r.status_code == 200, r.text[:300])
    r = preparar(P["VIEWER"], org, exp, documento=doc)
    rev("quien solo lee, no: 403", r.status_code == 403, r.text[:300])
    for que, mas, codigo, estatus in (
        ("un documento que no está en ese expediente", {"documento": doc_nuevo}, "documento_no_existe", 404),
        ("un documento que no existe", {"documento": "documento-" + "0" * 32}, "documento_no_existe", 404),
        ("un documento cuyo tipo no tiene verificación", {"documento": doc_rec}, "sin_verificacion", 409),
        ("un proceso que no usa el tipo del documento", {"documento": doc, "proceso": pid_rec}, "documento_fuera", 409),
        ("un proceso que no existe, dicho a mano", {"documento": doc, "proceso": "proceso-" + "0" * 32}, "proceso_no_existe", 404),
    ):
        r = preparar(adm, org, exp, **mas)
        rev(f"{que}: {estatus} `{codigo}` («{(r.json().get('detail') or {}).get('mensaje', '') if isinstance(r.json().get('detail'), dict) else ''}»)",
            r.status_code == estatus and isinstance(r.json().get("detail"), dict) and r.json()["detail"].get("codigo") == codigo and r.json()["detail"].get("mensaje"), r.text[:300])
    al_subir(None)
    sin_tipo = subir_a(adm, org, exp, "sin-tipo.pdf", pdf(7)).json()["documento"]["id"]
    r = preparar(adm, org, exp, documento=sin_tipo)
    rev("un documento sin tipo documental: 409 `sin_verificacion`, y dice que todavía no tiene tipo", r.status_code == 409 and r.json()["detail"]["codigo"] == "sin_verificacion"
        and "no tiene tipo documental" in r.json()["detail"]["mensaje"], r.text[:300])
    r = c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": exp}, headers=cab(adm))
    rev("sin proceso ni documento: 400", r.status_code == 400, r.text[:300])
    r = preparar(adm_b, otra, exp, documento=doc)
    rev("otra organización no prepara nada de esta: 404", r.status_code == 404, r.text[:300])
    poner_verificacion(adm, org, td_rec, {"procesoId": "proceso-" + "f" * 32})
    r = preparar(adm, org, exp, documento=doc_rec)
    rev("si el proceso configurado ya no existe: 409 `verificacion_sin_proceso`, y dice que se elija otro", r.status_code == 409 and r.json()["detail"]["codigo"] == "verificacion_sin_proceso"
        and "ya no existe" in r.json()["detail"]["mensaje"], r.text[:300])
    poner_verificacion(adm, org, td_rec, {"procesoId": pid_b})
    r = preparar(adm, org, exp, documento=doc_rec)
    rev("…igual si apunta al proceso de OTRA organización: no se usa ni se sabe de él", r.status_code == 409 and r.json()["detail"]["codigo"] == "verificacion_sin_proceso", r.text[:300])
    poner_verificacion(adm, org, td_rec)

    titulo("4 · Guardar la verificación: la corrida queda ligada a su documento")
    revision = prep["proceso"]["revision"]

    def corrida(caso: str, palabra: str, documento: object = SIN, causa: str | None = None, en: str = exp, **mas) -> dict:
        detalle = {"reglas": [{"id": "operador-1", "etiqueta": "Igual a #1", "estado": "pasa" if caso == "si" else "falla" if caso == "no" else "sin_valores"}],
                   "evidencia": [{"documentoId": doc, "campo": "Nombre", "valor": "Ana", "confianza": 95}]}
        if documento is not SIN:
            detalle["verificacion"] = {"documentoId": documento, **({"causa": causa} if causa else {})}
        return {"tenant": org, "expedienteId": en, "procesoId": pid, "procesoRevision": revision, "resultado": {"caso": caso, "texto": palabra}, "valoresFinales": [], "detalle": detalle,
                **({} if documento is SIN else {"documentoId": documento}), **mas}

    antes = len(bitacora.eventos({"PROCESS_RUN_RECORDED"}))
    r = registrar(adm, corrida("si", "Cumple", doc))
    e1 = r.json()
    rev("guardar la verificación: 201, y la corrida dice qué documento verificó", r.status_code == 201 and e1.get("documento") == {"id": doc, "nombre": "poliza.pdf"} and e1["resultado"] == {"caso": "si", "texto": "Cumple"}, r.text[:400])
    rastro = bitacora.eventos({"PROCESS_RUN_RECORDED"})
    rev("…deja rastro con el documento", len(rastro) == antes + 1 and rastro[-1].get("documentoId") == doc and rastro[-1].get("ejecucionId") == e1["id"], rastro[-1:])
    abierta = c.get(f"/ejecuciones/{e1['id']}", params={"tenant": org}, headers=cab(adm)).json()
    rev("…al abrirla trae el documento y su detalle completo (CA-4: fecha, lo que se consultó y la regla aplicada van en la corrida)",
        abierta["documento"] == {"id": doc, "nombre": "poliza.pdf"} and abierta["ejecutadaEn"] and abierta["detalle"]["verificacion"] == {"documentoId": doc} and abierta["detalle"]["reglas"][0]["estado"] == "pasa", str(abierta)[:400])
    r = registrar(adm, corrida("si", "Cumple"))
    e_normal = r.json()
    rev("una ejecución de las de siempre no verifica ningún documento (`documento: null`) y su rastro no lo lleva", r.status_code == 201 and e_normal["documento"] is None
        and "documentoId" not in bitacora.eventos({"PROCESS_RUN_RECORDED"})[-1], r.text[:300])
    lista = c.get("/ejecuciones/", params={"tenant": org}, headers=cab(adm)).json()
    por_id = {x["id"]: x for x in lista["ejecuciones"]} if isinstance(lista, dict) and "ejecuciones" in lista else {}
    rev("el historial distingue las dos", por_id.get(e1["id"], {}).get("documento") == {"id": doc, "nombre": "poliza.pdf"} and por_id.get(e_normal["id"], {"documento": 0})["documento"] is None, str(lista)[:400])
    for que, valor in (("un documento de otro expediente", doc_nuevo), ("un documento que no existe", "documento-" + "0" * 32), ("un documento de otra organización", "documento-" + "a" * 32)):
        r = registrar(adm, corrida("si", "Cumple", valor))
        rev(f"con {que}: 400 y no se guarda nada", r.status_code == 400 and "no está en ese expediente" in json.dumps(r.json(), ensure_ascii=False), r.text[:300])
    r = registrar(P["VIEWER"], corrida("si", "Cumple", doc))
    rev("quien solo lee no guarda verificaciones: 403", r.status_code == 403, r.text[:300])
    total = len(c.get("/ejecuciones/", params={"tenant": org}, headers=cab(adm)).json().get("ejecuciones", []))
    rev("en el historial quedaron solo las dos que sí se guardaron", total == 2, total)

    titulo("5 · El veredicto de cada documento, en su expediente")
    v = en_exp(adm, org, exp, doc)["verificacionAlCargar"]
    rev("el documento trae su veredicto: con qué proceso, cómo terminó y cuándo", v["procesoId"] == pid and v["ultima"] == {
        "ejecucionId": e1["id"], "proceso": {"id": pid, "nombre": "Verificar póliza"}, "caso": "si", "texto": "Cumple", "ejecutadaEn": e1["ejecutadaEn"], "causa": None,
        "decision": None, "porDecidir": False, "desactualizada": None}, v)
    rev("los demás documentos siguen como estaban: la otra póliza, sin veredicto; el recibo, sin nada",
        en_exp(adm, org, exp, doc_sin_tipo)["verificacionAlCargar"] == {"procesoId": pid, "ultima": None} and en_exp(adm, org, exp, doc_rec)["verificacionAlCargar"] is None)
    CAUSA = "La API no respondió: «Validaciones» no contestó en 15 segundos."
    r = registrar(P["ANALISTA"], corrida("sin", "Faltan datos", doc, CAUSA))
    e2 = r.json()
    v = en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]
    rev("si la API no respondió, la corrida se GUARDA como «Faltan datos» con su causa, y esa es ahora la del documento (CA-3)", r.status_code == 201
        and (v["ejecucionId"], v["caso"], v["texto"], v["causa"]) == (e2["id"], "sin", "Faltan datos", CAUSA), v)
    r = registrar(adm, corrida("no", "No cumple", doc))
    e3 = r.json()
    v = en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]
    rev("al reintentar, vale la más reciente (y ya sin causa)", (v["ejecucionId"], v["caso"], v["causa"]) == (e3["id"], "no", None), v)
    rev("…las anteriores siguen en el historial, intactas", {x["id"] for x in c.get("/ejecuciones/", params={"tenant": org}, headers=cab(adm)).json()["ejecuciones"]} >= {e1["id"], e2["id"], e3["id"]})
    rev("por dentro: una sola por documento, la última", {k: x["ejecucionId"] for k, x in ejecuciones.verificaciones_de(org, exp).items()} == {doc: e3["id"]}
        and ejecuciones.verificaciones_de(otra, exp) == {} and ejecuciones.verificaciones_de(org, otro_exp) == {})
    # El documento cambia DESPUÉS de verificarse: el veredicto no se borra, pero se dice que ya no es de lo que el documento dice hoy.
    r = c.post(f"/expedientes/documentos/{doc}/datos/correcciones", json={"tenant": org, "ruta": "nombre", "valor": "Ana María"}, headers=cab(adm))
    v = en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]
    rev("si después se corrige un dato del documento, su veredicto sigue ahí pero dice que quedó desactualizado, y por qué", r.status_code == 201 and v["ejecucionId"] == e3["id"] and v["caso"] == "no"
        and [(x["id"], x["cambio"]) for x in (v["desactualizada"] or {}).get("documentos", [])] == [(doc, "corregido")], (r.text[:200], v))
    rev("…lo mismo que dice el historial de esa ejecución", c.get(f"/ejecuciones/{e3['id']}", params={"tenant": org}, headers=cab(adm)).json()["desactualizada"] == v["desactualizada"])
    r = registrar(adm, corrida("no", "No cumple", doc))
    e3 = r.json()
    v = en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]
    rev("…y al volver a verificarlo queda al día", r.status_code == 201 and v["ejecucionId"] == e3["id"] and v["desactualizada"] is None, v)
    # El mismo documento puede estar en otro expediente: su veredicto es del expediente donde se verificó.
    tercero = expediente(adm, org, "Otro expediente con la misma póliza")
    meter(adm, org, tercero, doc)
    rev("el mismo documento en OTRO expediente no arrastra el veredicto: allá todavía no se verifica", en_exp(adm, org, tercero, doc)["verificacionAlCargar"] == {"procesoId": pid, "ultima": None})
    r = registrar(adm, corrida("si", "Cumple", doc, en=tercero))
    rev("…y al verificarlo allá, cada expediente guarda el suyo", r.status_code == 201 and en_exp(adm, org, tercero, doc)["verificacionAlCargar"]["ultima"]["caso"] == "si"
        and en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]["ejecucionId"] == e3["id"], r.text[:300])
    rev("otra organización no ve nada de esto", c.get(f"/expedientes/{exp}", params={"tenant": otra}, headers=cab(adm_b)).status_code == 404
        and c.get(f"/ejecuciones/{e3['id']}", params={"tenant": otra}, headers=cab(adm_b)).status_code == 404)
    poner_verificacion(adm, org, td_pol)
    rev("al quitarle la verificación al tipo: el documento ya verificado conserva su veredicto (sin proceso) y el que nunca se verificó queda sin nada",
        en_exp(adm, org, exp, doc)["verificacionAlCargar"] == {"procesoId": None, "ultima": en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]}
        and en_exp(adm, org, exp, doc)["verificacionAlCargar"]["ultima"]["ejecucionId"] == e3["id"] and en_exp(adm, org, exp, doc_sin_tipo)["verificacionAlCargar"] is None,
        en_exp(adm, org, exp, doc)["verificacionAlCargar"])
    al_subir(td_pol)
    r = subir_a(adm, org, exp, "poliza-despues.pdf", pdf(8))
    rev("…y lo que se suba después ya no avisa", r.status_code == 201 and r.json()["extraccion"]["estado"] == "extraido" and r.json()["verificacionAlCargar"] is None, r.text[:300])
    r = preparar(adm, org, exp, documento=doc)
    rev("…ni se puede preparar sin decir el proceso: 409 `sin_verificacion`", r.status_code == 409 and r.json()["detail"]["codigo"] == "sin_verificacion", r.text[:300])
    poner_verificacion(adm, org, td_pol, {"procesoId": pid})

    titulo("6 · «Por decidir»: cada documento verificado cuenta por su lado")
    con_decision = proceso_de(td_pol, "Verificar póliza con decisión")
    con_decision["nodos"][-1]["data"]["decidir"] = ["no"]
    pid_dec = guardar_proceso(adm, org, con_decision)
    poner_verificacion(adm, org, td_pol, {"procesoId": pid_dec})
    cuarto = expediente(adm, org, "Dos pólizas por decidir")
    al_subir(td_pol)
    doc_a = subir_a(adm, org, cuarto, "poliza-a.pdf", pdf(21)).json()["documento"]["id"]
    doc_b = subir_a(adm, org, cuarto, "poliza-b.pdf", pdf(22)).json()["documento"]["id"]
    rev_dec = preparar(adm, org, cuarto, documento=doc_a).json()["proceso"]["revision"]

    def verificar(documento: object, caso: str) -> dict:
        r = registrar(adm, {**corrida(caso, {"si": "Cumple", "no": "No cumple", "sin": "Faltan datos"}[caso], documento, en=cuarto), "procesoId": pid_dec, "procesoRevision": rev_dec})
        assert r.status_code == 201, r.text
        return r.json()

    def pendientes() -> list[tuple]:
        return [(x["ejecucionId"], x["documento"]) for x in ver_exp(adm, org, cuarto)["porDecidir"]]

    def en_la_lista() -> int:
        return next(x for x in c.get("/expedientes/", params={"tenant": org}, headers=cab(adm)).json()["expedientes"] if x["id"] == cuarto)["porDecidir"]

    va, vb = verificar(doc_a, "no"), verificar(doc_b, "no")
    de_a, de_b = {"id": doc_a, "nombre": "poliza-a.pdf"}, {"id": doc_b, "nombre": "poliza-b.pdf"}
    rev("dos documentos verificados con el MISMO proceso, los dos por decidir: el expediente cuenta los dos (la segunda no tapa a la primera), y dice de qué documento es cada uno",
        pendientes() == [(vb["id"], de_b), (va["id"], de_a)] and en_la_lista() == 2, pendientes())
    va2 = verificar(doc_a, "si")
    rev("al volver a verificar el primero y salir otra cosa, solo queda el otro", pendientes() == [(vb["id"], de_b)] and en_la_lista() == 1 and va2["porDecidir"] is False, pendientes())
    normal_dec = verificar(SIN, "no")
    rev("una ejecución de las de siempre del mismo proceso cuenta aparte: no tapa la verificación, ni la verificación a ella", pendientes() == [(normal_dec["id"], None), (vb["id"], de_b)], pendientes())
    vb2 = verificar(doc_b, "si")
    rev("…y verificar el documento no la quita a ella", vb2["porDecidir"] is False and pendientes() == [(normal_dec["id"], None)], pendientes())
    verificar(SIN, "si")
    rev("…la quita volver a ejecutarla, como siempre", pendientes() == [] and en_la_lista() == 0, pendientes())
    vb3 = verificar(doc_b, "no")
    rev("otra vez por decidir el segundo", pendientes() == [(vb3["id"], de_b)], pendientes())
    r = c.request("DELETE", f"/expedientes/{cuarto}/documentos/{doc_b}", params={"tenant": org}, headers=cab(adm))
    rev("si el documento sale del expediente, ya no lo deja «Por decidir» (no hay cómo volver a verificarlo ahí)", r.status_code in (200, 204) and pendientes() == [] and en_la_lista() == 0, (r.status_code, r.text[:200], pendientes()))
    meter(adm, org, cuarto, doc_b)
    rev("…y si vuelve, sí", pendientes() == [(vb3["id"], de_b)] and en_la_lista() == 1, pendientes())
    r = c.post(f"/ejecuciones/{vb3['id']}/decision", json={"tenant": org, "caso": "si", "justificacion": "La póliza sí es la correcta"}, headers=cab(adm))
    v = en_exp(adm, org, cuarto, doc_b)["verificacionAlCargar"]["ultima"]
    rev("al decidir su resultado, el veredicto del documento es el que la persona eligió y el expediente deja de estar por decidir", r.status_code == 200
        and v["caso"] == "no" and v["decision"] == {"caso": "si", "texto": "Cumple"} and v["porDecidir"] is False and pendientes() == [], (r.text[:200], v))

    titulo("7 · Lo que cuida la base (migración 0042)")
    sql = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor()
    columnas = {f[0]: f[1] for f in sql.execute("SELECT c.name, t.name FROM sys.columns c JOIN sys.types t ON t.user_type_id = c.user_type_id WHERE c.object_id = OBJECT_ID('nexus.processRuns')")}
    rev("la corrida tiene dónde guardar el documento que verifica", columnas.get("verifiedDocumentId") == "varchar", columnas.get("verifiedDocumentId"))
    guardado = [tuple(f) for f in sql.execute("SELECT publicId, verifiedDocumentId FROM nexus.processRuns WHERE publicId IN (?, ?)", e1["id"], e_normal["id"])]
    rev("…y así quedó: la verificación con su documento y la normal con NULL", sorted(guardado) == sorted([(e1["id"], doc), (e_normal["id"], None)]), guardado)
    rev("hay un índice para leer la última verificación de cada documento",
        sql.execute("SELECT COUNT(*) FROM sys.indexes WHERE object_id = OBJECT_ID('nexus.processRuns') AND name = 'IX_processRuns_verifiedDocument'").fetchone()[0] == 1)
    rev("y una regla que solo deja el id de un documento",
        sql.execute("SELECT COUNT(*) FROM sys.check_constraints WHERE parent_object_id = OBJECT_ID('nexus.processRuns') AND name = 'CK_processRuns_verifiedDocumentId'").fetchone()[0] == 1)
    try:
        sql.execute(
            "INSERT INTO nexus.processRuns (publicId, tenant, caseId, caseName, processId, processName, processRevision, outcomeCase, outcomeText, status, detailJson, "
            "definitionJson, executedBy, unreviewedCount, decisionRequired, verifiedDocumentId) "
            "SELECT 'ejecucion-' + REPLICATE('9', 32), tenant, caseId, caseName, processId, processName, processRevision, outcomeCase, outcomeText, status, detailJson, "
            "definitionJson, executedBy, unreviewedCount, decisionRequired, 'no-es-un-documento' FROM nexus.processRuns WHERE publicId = ?", e1["id"])
        rev("la base rechaza algo que no es el id de un documento", False, "pasó")
    except pyodbc.Error as exc:
        rev("la base rechaza algo que no es el id de un documento", "CK_processRuns_verifiedDocumentId" in str(exc), str(exc)[:300])

    titulo("8 · Aunque el reloj de este servidor y el de la base no coincidan (en dev, el 2026-12-28, la base iba 41 s atrás)")
    reloj = datos_extraidos._ahora
    try:
        for n, (que, segundos) in enumerate((("adelantado", 41), ("atrasado", -41))):
            datos_extraidos._ahora = lambda s=segundos: reloj() + timedelta(seconds=s)
            # Por si el alta del documento volviera a tomar la hora de aquí.
            expedientes_sql.datetime = type("Corrido", (datetime,), {"now": classmethod(lambda cls, tz=None, s=segundos: datetime.now(tz) + timedelta(seconds=s))})
            al_subir(td_pol)
            exp_r = expediente(adm, org, f"Con el reloj {que}")
            r = subir_a(adm, org, exp_r, f"poliza-{que}.pdf", pdf(80 + n))
            doc_r = r.json()["documento"]["id"]

            def verificada() -> dict:
                return registrar(adm, corrida("si", "Cumple", doc_r, en=exp_r, detalle={
                    "reglas": [{"id": "operador-1", "etiqueta": "Igual a #1", "estado": "pasa"}], "verificacion": {"documentoId": doc_r},
                    "evidencia": [{"documentoId": doc_r, "campo": "Nombre", "valor": "Ana", "confianza": 95}]})).json()

            def cambios() -> list:
                return [(x["id"], x["cambio"]) for x in (en_exp(adm, org, exp_r, doc_r)["verificacionAlCargar"]["ultima"]["desactualizada"] or {}).get("documentos", [])]

            e = verificada()
            rev(f"{que}: el veredicto recién emitido NO sale desactualizado", r.json()["extraccion"]["estado"] == "extraido" and e.get("documento", {}).get("id") == doc_r and cambios() == [], (e, cambios()))
            rev(f"{que}: …tampoco en el historial", c.get(f"/ejecuciones/{e['id']}", params={"tenant": org}, headers=cab(adm)).json()["desactualizada"] is None)
            tardo, hace = sql.execute("SELECT DATEDIFF(ms, r.startedAt, r.finishedAt), DATEDIFF(ms, r.finishedAt, SYSUTCDATETIME()) FROM nexus.extractionRuns r JOIN nexus.documents d "
                                      "ON d.documentId = r.documentId WHERE d.publicId = ?", doc_r).fetchone()
            rev(f"{que}: la extracción queda con la hora de la base, y empieza antes de terminar", tardo >= 0 and 0 <= hace < 30_000, (tardo, hace))
            extraccion = c.get(f"/expedientes/documentos/{doc_r}/datos", params={"tenant": org}, headers=cab(adm)).json()["extraccion"]
            llego, termino = (datetime.fromisoformat(x) for x in (en_exp(adm, org, exp_r, doc_r)["recibidoEn"], extraccion["terminadaEn"]))
            # Un segundo de margen: la llegada se guarda redondeada al segundo.
            rev(f"{que}: el documento llegó antes de que se extrajera, y no 41 s antes", -1 <= (termino - llego).total_seconds() < 30, (str(llego), str(termino)))
            r = c.post(f"/expedientes/documentos/{doc_r}/datos/correcciones", json={"tenant": org, "ruta": "nombre", "valor": "Ana María"}, headers=cab(adm))
            rev(f"{que}: si se corrige un dato, sí", r.status_code == 201 and cambios() == [(doc_r, "corregido")], (r.text[:200], cambios()))
            verificada()
            rev(f"{que}: al volver a verificar queda al día", cambios() == [], cambios())
            r = c.post(f"/expedientes/{exp_r}/documentos/{doc_r}/reproceso", json={"tenant": org}, headers=cab(adm))
            rev(f"{que}: si de verdad se vuelve a procesar, sí", r.status_code == 200 and cambios() == [(doc_r, "procesado")], (r.text[:300], cambios()))
            r = c.post(f"/expedientes/documentos/{doc_r}/datos/correcciones", json={"tenant": org, "ruta": "nombre", "valor": "Ana Luisa"}, headers=cab(adm))
            rev(f"{que}: una corrección hecha después de reprocesar es nueva, no la que se conservó de antes", r.status_code == 201 and r.json()["valor"] == "Ana Luisa"
                and r.json()["correccionTrasladadaDe"] is None, r.text[:300])
    finally:
        datos_extraidos._ahora = reloj
        del expedientes_sql.datetime
finally:
    servicio_ia.clasificar_documento, servicio_ia.extraer_con_procesador = orig_clas, orig_ext

print("\n" + ("TODO EN VERDE" if not fallos else f"{fallos} FALLA(S)"))
sys.exit(1 if fallos else 0)

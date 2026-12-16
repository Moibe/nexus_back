"""¿Un documento que no se pudo leer lo DICE, y su expediente también? (NEX-664, NEX-665, NEX-667 y NEX-668; migración `0039`)

    .venv/Scripts/python verificar_lecturas_fallidas.py
    .venv/Scripts/python verificar_lecturas_fallidas.py --dejar     (deja vivo el contenedor para investigar)

El reporte del 2026-12-16: un PDF dañado subido a un expediente se quedaba «Sin clasificar», sin motivo; el expediente decía «Listo» y no lo contaba.
Si la clasificación fallaba no quedaba rastro de que se intentó. Corre contra el SQL Server desechable de `pruebas_sql.py`; Document AI y Gemini son de
mentiras, pero los PDF (dañado, cortado, con contraseña) son de verdad.

Lo que se prueba:

- por qué no abre un archivo: dañado, cortado, con contraseña e imagen; uno sano que Google rechaza no se acusa de dañado;
- subir uno que no abre: 201, `no_clasificado` con su `motivo`, y en el expediente `no_se_pudo_leer` con el mismo motivo, sin nada del proveedor;
- el expediente: `revision` dice `con_dudas` y lo cuenta; sin él, `listo`; la lista con `con_revision=true` dice lo MISMO que cada expediente abierto;
- volver a procesarlo: si falla otra vez, manda el motivo nuevo; si sale bien, ya no es «No se pudo leer»;
- lo que NO es un intento fallido: sin clasificador no se anota nada; una clasificación que terminó en «ninguno» pesa más que una falla posterior;
- tardarse y no poder guardar también quedan anotados, al clasificar y al extraer;
- `/ia/clasificar` con `documento` (la bandeja) anota la falla; sin `documento` no;
- «Detectar campos» de un archivo que no abre: 422 con el motivo; si Gemini falla por otra cosa sigue siendo 502;
- el relleno de la migración: solo el archivo subido a mano a un expediente de una organización que ya clasificaba;
- aislamiento: otra organización no ve nada, y borrar el documento se lleva sus fallas.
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

BASE = pruebas_sql.preparar("nexus-lecturas-prueba", 14400, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-lecturas-"))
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


import asyncio  # noqa: E402
import io  # noqa: E402

import pypdf  # noqa: E402

from errores import ErrorDocumentAI, SinClasificador  # noqa: E402
from routers import expedientes as router_expedientes  # noqa: E402
from servicios import datos_extraidos, expedientes as servicio_expedientes, gemini, legibilidad, ubicar_campos  # noqa: E402

#: Lo que contestó Google de verdad a un PDF dañado (medido el 2026-12-16): es lo que NO debe llegar a la persona ni a la base.
CRUDO = "Document AI respondió 400: PDF document could not be opened or is corrupted (possible reasons: corrupt document structure…)"


def pdf_sano(paginas: int = 2, clave: str | None = None) -> bytes:
    w = pypdf.PdfWriter()
    for _ in range(paginas):
        w.add_blank_page(width=300, height=300)
    if clave:
        w.encrypt(clave)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


DANADO = b"%PDF-1.7\n" + bytes((i * 37 + 11) % 256 for i in range(3000))
CORTADO = pdf_sano(3)[:200]
CON_CLAVE = pdf_sano(1, "secreta")
SANO = pdf_sano(1)

#: Qué hace el clasificador con cada archivo: una excepción, o segundos de espera. Lo que no esté aquí lo contesta el del arnés (por su marca `#TIPO=`).
_clasificar_del_arnes = ia.clasificar_documento
conducta: dict[bytes, object] = {}


async def _clasificar_con_conducta(contenido: bytes, mime_type: str, tenant: str) -> dict:
    que = conducta.get(contenido)
    if isinstance(que, Exception):
        llamadas["clasificar"] += 1
        raise que
    if isinstance(que, (int, float)):
        await asyncio.sleep(que)
    return await _clasificar_del_arnes(contenido, mime_type, tenant)


ia.clasificar_documento = _clasificar_con_conducta  # type: ignore[assignment]


def ilegible() -> ErrorDocumentAI:
    return ErrorDocumentAI(CRUDO, 400, "archivo_ilegible")


def subir_bytes(bearer: str, tenant: str, exp: str, nombre: str, contenido: bytes, mime: str = "application/pdf") -> dict:
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": (nombre, contenido, mime)}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()


def nuevo_expediente(bearer: str, tenant: str, nombre: str) -> str:
    return c.post("/expedientes/", json={"tenant": tenant, "nombre": nombre}, headers=cab(bearer)).json()["id"]


def lista(bearer: str, tenant: str, con_revision: bool | None = True) -> list[dict]:
    r = c.get("/expedientes/", params={"tenant": tenant, **({} if con_revision is None else {"con_revision": str(con_revision).lower()})}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()["expedientes"]


def de(detalle: dict, doc: str) -> dict:
    return next(d for d in detalle["documentos"] if d["id"] == doc)


def reproceso(bearer, tenant, exp, doc):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/reproceso", json={"tenant": tenant}, headers=cab(bearer))


def deteccion(bearer, tenant, exp, doc):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/deteccion", json={"tenant": tenant}, headers=cab(bearer))


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


def consulta(sql: str, *params) -> list[tuple]:
    k = base().cursor()
    k.execute(sql, *params)
    return [tuple(f) for f in k.fetchall()]


def fallas(doc: str) -> list[str]:
    return [f[0] for f in consulta("SELECT f.reason FROM nexus.documentReadFailures f JOIN nexus.documents d ON d.documentId = f.documentId WHERE d.publicId = ? ORDER BY f.failureId", doc)]


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    ine = tipo_documental(adm, org, "INE", "proc-ine", [{"nombre": "CURP", "tipoDato": "texto"}])
    edc = tipo_documental(adm, org, "Estado de cuenta", "proc-edc", [{"nombre": "Saldo", "tipoDato": "texto"}])
    respuestas["proc-ine"] = respuesta(entidad("curp", "PEPJ800101HDFRRN09"))
    respuestas["proc-edc"] = respuesta(entidad("saldo", "1,200.00"))
    exp = nuevo_expediente(adm, org, "Marcela")
    bueno = subir(adm, org, exp, 1, ine)
    rev("montaje: un INE sano, clasificado y extraído", bueno["extraccion"]["estado"] == "extraido", bueno)
    e = ver(adm, org, exp)
    rev("con todo procesado, el expediente está `listo`", e["revision"] == {"estado": "listo", "porRevisar": 0}, e["revision"])

    titulo("1 · Por qué no abre un archivo")
    casos = [
        ("basura con encabezado de PDF", DANADO, "application/pdf", legibilidad.MENSAJE_PDF_DANADO),
        ("PDF cortado a la mitad", CORTADO, "application/pdf", legibilidad.MENSAJE_PDF_DANADO),
        ("archivo vacío", b"", "application/pdf", legibilidad.MENSAJE_PDF_DANADO),
        ("PDF con contraseña", CON_CLAVE, "application/pdf", legibilidad.MENSAJE_CONTRASENA),
        ("PDF sano que Google no quiso: no se le acusa de dañado", SANO, "application/pdf", legibilidad.MENSAJE_SIN_DISTINGUIR),
        ("imagen que no es imagen", b"no soy un jpg", "image/jpeg", legibilidad.MENSAJE_IMAGEN_DANADA),
        ("otro formato", b"x", "", legibilidad.MENSAJE_SIN_DISTINGUIR),
    ]
    for que, contenido, mime, espera in casos:
        dijo = legibilidad.por_que_no_abre(contenido, mime)
        rev(f"{que}: «{espera[:60]}…»", dijo == espera, dijo)
    for m in (legibilidad.MENSAJE_PDF_DANADO, legibilidad.MENSAJE_CONTRASENA, legibilidad.MENSAJE_IMAGEN_DANADA, legibilidad.MENSAJE_SIN_DISTINGUIR):
        assert len(m) <= 500 and not m.endswith(".")

    titulo("2 · Subir un PDF dañado (NEX-664 y NEX-665)")
    conducta[DANADO] = ilegible()
    s = subir_bytes(adm, org, exp, "T6_corrupto.pdf", DANADO)
    t6 = s["documento"]["id"]
    rev("se sube igual: `no_clasificado`, con el motivo", s["clasificacion"]["estado"] == "no_clasificado" and s["clasificacion"]["motivo"] == legibilidad.MENSAJE_PDF_DANADO
        and s["extraccion"] == {"estado": "sin_tipo"}, s)
    rev("el motivo queda guardado, sin nada de lo que dijo el proveedor", fallas(t6) == [legibilidad.MENSAJE_PDF_DANADO] and "Document AI" not in json.dumps(s), fallas(t6))
    e = ver(adm, org, exp)
    v = de(e, t6)["verificacion"] or {}
    rev("en el expediente: `no_se_pudo_leer`, con el motivo y sin extracción", v.get("estado") == "no_se_pudo_leer" and v.get("motivo") == legibilidad.MENSAJE_PDF_DANADO
        and v.get("extraccion") is None and v.get("pendientes") == 0, v)
    rev("trae las mismas llaves que cualquier otro `verificacion`", set(v) >= {"estado", "pendientes", "solicitados", "sinValor", "confianzaBaja", "verificadoEn", "verificadoPor",
        "verificadoPorNombre", "porCorrecciones", "reabiertoEn", "reabiertoPor", "reabiertoPorNombre"}, sorted(v))
    rev("sigue sin tipo y sin clasificación: la falla no es una opinión sobre su tipo", de(e, t6)["tipoDocumental"] is None and de(e, t6)["clasificacion"] is None, de(e, t6))
    rev("el expediente ya NO está listo, y lo cuenta", e["revision"] == {"estado": "con_dudas", "porRevisar": 1}, e["revision"])
    r = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm))
    suyo = next(d for d in r.json()["documentos"] if d["id"] == t6)
    rev("«Archivos procesados» dice lo mismo", (suyo["verificacion"] or {}).get("estado") == "no_se_pudo_leer" and suyo["verificacion"]["motivo"] == legibilidad.MENSAJE_PDF_DANADO, suyo)
    r = c.get(f"/expedientes/documentos/{t6}/datos", params={"tenant": org}, headers=cab(adm))
    rev("y el detalle del documento también", r.status_code == 200 and (r.json().get("verificacion") or {}).get("estado") == "no_se_pudo_leer", r.text)
    r = c.post(f"/expedientes/documentos/{t6}/verificacion", json={"tenant": org}, headers=cab(adm))
    rev("no se puede marcar como revisado algo que no se leyó", r.status_code in (400, 404, 409), (r.status_code, r.text))

    titulo("3 · Volver a procesarlo")
    conducta[DANADO] = ErrorDocumentAI("Document AI respondió 503", 503, "servicio")
    r = reproceso(adm, org, exp, t6)
    v = de(ver(adm, org, exp), t6)["verificacion"]
    rev("si falla otra vez manda el motivo NUEVO, y quedan los dos", r.status_code == 200 and r.json()["clasificacion"]["estado"] == "no_clasificado" and len(fallas(t6)) == 2
        and v["motivo"] == fallas(t6)[1] != fallas(t6)[0] and "Document AI" not in v["motivo"], (r.text, v, fallas(t6)))
    conducta[DANADO] = RuntimeError("algo que nadie esperaba")
    reproceso(adm, org, exp, t6)
    v = de(ver(adm, org, exp), t6)["verificacion"]
    rev("una falla desconocida dice qué hacer, no la excepción", "Vuelve a procesarlo" in v["motivo"] and "nadie esperaba" not in v["motivo"], v)
    del conducta[DANADO]
    r = reproceso(adm, org, exp, t6)
    e = ver(adm, org, exp)
    rev("si esta vez se clasifica (aunque sea «ninguno»), ya no es «No se pudo leer»", r.json()["clasificacion"]["estado"] == "sin_tipo" and de(e, t6)["verificacion"] is None
        and de(e, t6)["clasificacion"] is not None, de(e, t6))
    rev("pero sigue por revisar: no tiene tipo", e["revision"] == {"estado": "con_dudas", "porRevisar": 1}, e["revision"])
    conducta[DANADO] = ErrorDocumentAI("Document AI respondió 503", 503, "servicio")
    reproceso(adm, org, exp, t6)
    rev("una falla DESPUÉS de haberlo leído no lo vuelve ilegible", de(ver(adm, org, exp), t6)["verificacion"] is None, de(ver(adm, org, exp), t6))

    titulo("4 · Otras formas de no poder leerlo")
    exp4 = nuevo_expediente(adm, org, "Otras fallas")
    conducta[CON_CLAVE] = ilegible()
    s = subir_bytes(adm, org, exp4, "con-clave.pdf", CON_CLAVE)
    rev("con contraseña: lo dice", de(ver(adm, org, exp4), s["documento"]["id"])["verificacion"]["motivo"] == legibilidad.MENSAJE_CONTRASENA, s)
    lento = archivo(401, ine)
    espera = router_expedientes.ESPERA_CLASIFICAR_AL_SUBIR
    router_expedientes.ESPERA_CLASIFICAR_AL_SUBIR = 0.05
    conducta[lento] = 1.0
    s = subir_bytes(adm, org, exp4, "lento.pdf", lento)
    router_expedientes.ESPERA_CLASIFICAR_AL_SUBIR = espera
    v = de(ver(adm, org, exp4), s["documento"]["id"])["verificacion"] or {}
    rev("si el clasificador tarda demasiado: «No se pudo leer», con qué hacer", v.get("estado") == "no_se_pudo_leer" and "tardó demasiado" in (v.get("motivo") or ""), v)
    registrar = datos_extraidos.registrar_clasificacion
    datos_extraidos.registrar_clasificacion = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("la base no contesta"))
    s = subir(adm, org, exp4, 402, ine)
    datos_extraidos.registrar_clasificacion = registrar
    v = de(ver(adm, org, exp4), s["documento"]["id"])["verificacion"] or {}
    rev("si no se pudo guardar la clasificación, también", v.get("estado") == "no_se_pudo_leer" and "no se pudo guardar" in (v.get("motivo") or ""), v)
    anotar = datos_extraidos.registrar_lectura_fallida
    datos_extraidos.registrar_lectura_fallida = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("la base no contesta"))
    conducta[archivo(403, None)] = ilegible()
    s = subir(adm, org, exp4, 403, None)
    datos_extraidos.registrar_lectura_fallida = anotar
    rev("si ni la falla se puede anotar, la subida no se cae", s["clasificacion"]["estado"] == "no_clasificado" and bool(s["clasificacion"]["motivo"]), s)

    titulo("5 · Con tipo, pero la extracción no terminó")
    exp5 = nuevo_expediente(adm, org, "Extracción lenta")
    extraer = ia.extraer_con_procesador

    async def extraer_lento(*a, **k):
        await asyncio.sleep(1.0)
        return await extraer(*a, **k)

    espera = router_expedientes.ESPERA_EXTRAER_AL_SUBIR
    router_expedientes.ESPERA_EXTRAER_AL_SUBIR = 0.05
    ia.extraer_con_procesador = extraer_lento
    s = subir(adm, org, exp5, 501, ine)
    ia.extraer_con_procesador = extraer
    router_expedientes.ESPERA_EXTRAER_AL_SUBIR = espera
    e = ver(adm, org, exp5)
    v = de(e, s["documento"]["id"])["verificacion"] or {}
    rev("si la extracción tarda demasiado queda anotada: «No se pudo leer», y el expediente no dice «Listo»", s["extraccion"]["estado"] == "no_extraido" and v.get("estado") == "no_se_pudo_leer"
        and "tardó demasiado" in (v.get("motivo") or "") and v.get("extraccion") == "error" and e["revision"] == {"estado": "con_dudas", "porRevisar": 1}, (s, v, e["revision"]))
    r = reproceso(adm, org, exp5, s["documento"]["id"])
    e = ver(adm, org, exp5)
    rev("volver a procesarlo lo arregla", r.json()["extraccion"]["estado"] == "extraido" and e["revision"] == {"estado": "listo", "porRevisar": 0}, (r.text, e["revision"]))
    guardar = datos_extraidos.registrar_extraccion
    veces = {"n": 0}

    def guardar_falla_una(*a, **k):
        veces["n"] += 1
        if veces["n"] == 1:
            raise RuntimeError("la base no contesta")
        return guardar(*a, **k)

    datos_extraidos.registrar_extraccion = guardar_falla_una
    s = subir(adm, org, exp5, 502, edc)
    datos_extraidos.registrar_extraccion = guardar
    v = de(ver(adm, org, exp5), s["documento"]["id"])["verificacion"] or {}
    rev("si los datos no se pudieron guardar, también", s["extraccion"]["estado"] == "no_extraido" and v.get("estado") == "no_se_pudo_leer" and "no se pudieron guardar" in (v.get("motivo") or ""), v)
    pdf_ine = archivo(503, ine)

    async def extraer_ilegible(*a, **k):
        raise ilegible()

    ia.extraer_con_procesador = extraer_ilegible
    s = subir_bytes(adm, org, exp5, "x.pdf", CORTADO + f"\n#TIPO={ine}\n".encode())
    ia.extraer_con_procesador = extraer
    v = de(ver(adm, org, exp5), s["documento"]["id"])["verificacion"] or {}
    rev("si el extractor dice que no abre, el motivo también distingue", v.get("motivo") == legibilidad.MENSAJE_PDF_DANADO, v)

    titulo("6 · Lo que NO es un intento")
    exp6 = nuevo_expediente(adm, org, "Solo archivos")
    sin = archivo(601, None)
    conducta[sin] = SinClasificador("sin clasificador")
    s = subir_bytes(adm, org, exp6, "suelto.pdf", sin)
    e = ver(adm, org, exp6)
    rev("sin clasificador no se anota nada y el documento no tiene estado", s["clasificacion"] == {"estado": "sin_clasificador", "tipo": None, "confianza": None} and fallas(s["documento"]["id"]) == []
        and e["documentos"][0]["verificacion"] is None, (s, e["documentos"]))
    rev("un expediente del que nada se ha procesado no dice ni «Listo» ni «Con dudas»", e["revision"] == {"estado": None, "porRevisar": 0}, e["revision"])
    subir(adm, org, exp6, 602, ine)
    e = ver(adm, org, exp6)
    rev("en cuanto otro sí se procesa, el que falta cuenta: «Listo» quiere decir que no falta ninguno", e["revision"] == {"estado": "con_dudas", "porRevisar": 1}, e["revision"])

    titulo("7 · La bandeja: /ia/clasificar con `documento`")
    r = c.post("/expedientes/documentos", files={"archivo": ("bandeja.pdf", CORTADO, "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    suelto = r.json()["id"] if r.status_code == 201 else ""
    conducta[CORTADO] = ilegible()
    antes = consulta("SELECT count(*) FROM nexus.documentReadFailures")[0][0]
    r = c.post("/ia/clasificar", params={"tenant": org}, files={"archivo": ("bandeja.pdf", CORTADO, "application/pdf")}, headers=cab(adm))
    rev("sin `documento`: 422 y no se anota nada", r.status_code == 422 and consulta("SELECT count(*) FROM nexus.documentReadFailures")[0][0] == antes, (r.status_code, r.text))
    r = c.post("/ia/clasificar", params={"tenant": org, "documento": suelto}, files={"archivo": ("bandeja.pdf", CORTADO, "application/pdf")}, headers=cab(adm))
    rev("con `documento`: el mismo 422, y queda anotado", r.status_code == 422 and fallas(suelto) == [legibilidad.MENSAJE_PDF_DANADO], (suelto, r.status_code, r.text, fallas(suelto)))
    r = c.post("/ia/clasificar", params={"tenant": otra, "documento": suelto}, files={"archivo": ("bandeja.pdf", CORTADO, "application/pdf")}, headers=cab(adm_b))
    rev("el documento de otra organización no se toca", r.status_code == 422 and len(fallas(suelto)) == 1, (r.status_code, r.text))

    titulo("8 · «Detectar campos» de un archivo que no abre")
    exp8 = nuevo_expediente(adm, org, "Detectar")
    conducta.pop(DANADO, None)
    d8 = subir_bytes(adm, org, exp8, "raro.pdf", DANADO)["documento"]["id"]
    contesta = {"estado": 400, "cuerpo": {"error": {"status": "INVALID_ARGUMENT", "message": "The document has no pages."}}}

    async def gemini_falso(url, cabeceras, cuerpo, timeout):
        return contesta["estado"], contesta["cuerpo"]

    ubicar_campos._token, ubicar_campos.DOCAI_PROJECT_ID, gemini._llamar = (lambda: "token-de-mentiras"), "proyecto-de-mentiras", gemini_falso
    r = deteccion(adm, org, exp8, d8)
    rev("422 con el motivo, no un 502 genérico", r.status_code == 422 and r.json()["detail"] == legibilidad.MENSAJE_PDF_DANADO + ".", (r.status_code, r.text))
    contesta.update(estado=500, cuerpo={"error": {"status": "INTERNAL", "message": "boom"}})
    r = deteccion(adm, org, exp8, d8)
    rev("si Gemini falla de su lado sigue siendo 502", r.status_code == 502, (r.status_code, r.text))
    contesta.update(estado=429)
    rev("y saturado, 429", deteccion(adm, org, exp8, d8).status_code == 429)

    titulo("9 · La lista de expedientes dice lo mismo que cada uno abierto (NEX-668)")
    nuevo_expediente(adm, org, "Vacío")
    exp9 = nuevo_expediente(adm, org, "Repetidos")
    subir(adm, org, exp9, 901, ine)
    subir(adm, org, exp9, 902, ine)
    confianza_de[edc] = 60.0
    exp10 = nuevo_expediente(adm, org, "Dudosa")
    subir(adm, org, exp10, 903, edc)
    confianza_de.clear()
    # El mismo documento en dos expedientes: cada uno lo cuenta con sus vecinos.
    c.put(f"/expedientes/{exp10}/documentos/{ver(adm, org, exp9)['documentos'][0]['id']}", params={"tenant": org}, headers=cab(adm))
    filas = lista(adm, org)
    abiertos = {f["id"]: ver(adm, org, f["id"])["revision"] for f in filas}
    distintos = [(f["nombre"], f.get("revision"), abiertos[f["id"]]) for f in filas if f.get("revision") != abiertos[f["id"]]]
    rev(f"los {len(filas)} expedientes coinciden con su detalle", len(filas) >= 8 and not distintos, distintos)
    por_nombre = {f["nombre"]: f["revision"] for f in filas}
    rev("vacío: sin estado; repetidos: los dos; dudosa: solo el dudoso", por_nombre["Vacío"] == {"estado": None, "porRevisar": 0} and por_nombre["Repetidos"] == {"estado": "con_dudas", "porRevisar": 2}
        and por_nombre["Dudosa"] == {"estado": "con_dudas", "porRevisar": 1}, por_nombre)
    rev("hay de los tres estados en la lista", {f["revision"]["estado"] for f in filas} == {None, "con_dudas", "listo"} or {f["revision"]["estado"] for f in filas} == {None, "con_dudas"}, por_nombre)
    rev("sin pedirla no viene, ni se gasta en calcularla", all("revision" not in f for f in lista(adm, org, None) + lista(adm, org, False)))
    sin_revision = [{k: v for k, v in f.items() if k != "revision"} for f in filas]
    rev("lo demás de la lista no cambia", sin_revision == lista(adm, org, None))
    rev("la otra organización no ve nada de esto", lista(adm_b, otra) == [] and c.get("/expedientes/", params={"tenant": org, "con_revision": "true"}, headers=cab(adm_b)).status_code == 403)
    leer = datos_extraidos.verificaciones_de
    datos_extraidos.verificaciones_de = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("la base no contesta"))
    sin_leer = ver(adm, org, exp4)
    datos_extraidos.verificaciones_de = leer
    rev("si la verificación no se puede leer, no se inventa que todo está sin procesar", len(sin_leer["documentos"]) == 4
        and all("verificacion" not in d for d in sin_leer["documentos"]) and sin_leer["revision"] == {"estado": None, "porRevisar": 0}, sin_leer["revision"])

    titulo("10 · La regla, caso por caso")
    tipo = {"id": "t", "nombre": "T"}
    cl = {"tipoId": "t", "dudosa": False}
    d_ok = {"tipoDocumental": tipo, "duplicado": False, "verificacion": {"estado": "sin_pendientes"}, "clasificacion": cl, "generico": None}
    reglas = [
        ("sin documentos", [], None, 0),
        ("procesado", [d_ok], "listo", 0),
        ("revisado", [{**d_ok, "verificacion": {"estado": "verificado"}}], "listo", 0),
        ("en duda", [d_ok, {**d_ok, "verificacion": {"estado": "requiere_verificacion"}}], "con_dudas", 1),
        ("no se pudo leer", [{**d_ok, "tipoDocumental": None, "clasificacion": None, "verificacion": {"estado": "no_se_pudo_leer"}}], "con_dudas", 1),
        ("de tipo repetido", [{**d_ok, "duplicado": True}], "con_dudas", 1),
        ("clasificación dudosa", [{**d_ok, "clasificacion": {"tipoId": "t", "dudosa": True}}], "con_dudas", 1),
        ("sin tipo", [{**d_ok, "tipoDocumental": None, "clasificacion": {"tipoId": None, "dudosa": False}, "verificacion": None}], "con_dudas", 1),
        ("sin tipo, aceptado como genérico", [{**d_ok, "tipoDocumental": None, "clasificacion": {"tipoId": None, "dudosa": False}, "verificacion": {"estado": "verificado_sin_solicitud"}, "generico": {"aceptado": True}}], "listo", 0),
        ("con tipo y sin datos", [{**d_ok, "verificacion": None}], "con_dudas", 1),
        ("con tipo, pero su verificación no se pudo leer: no se afirma nada", [{k: v for k, v in d_ok.items() if k != "verificacion"}], None, 0),
        ("nunca intentado, él solo", [{"tipoDocumental": None, "duplicado": False, "verificacion": None, "clasificacion": None, "generico": None}], None, 0),
        ("nunca intentado, junto a uno procesado", [d_ok, {"tipoDocumental": None, "duplicado": False, "verificacion": None, "clasificacion": None, "generico": None}], "con_dudas", 1),
    ]
    for que, docs, estado, n in reglas:
        dijo = servicio_expedientes.revision(docs)
        rev(f"{que}: {estado}, {n}", dijo == {"estado": estado, "porRevisar": n}, dijo)

    titulo("11 · La migración 0039: el relleno y la base")
    k = base()
    k.autocommit = True
    cur = k.cursor()
    cur.execute("DELETE FROM nexus.documentReadFailures")
    relleno = next(t for t in Path("migraciones/0039_lecturas_fallidas.sql").read_text(encoding="utf-8").split("\nGO") if "INSERT INTO [nexus].[documentReadFailures]" in t)
    exp11 = nuevo_expediente(adm, org, "Relleno")
    conducta[sin] = SinClasificador("sin clasificador")
    candidato = subir_bytes(adm, org, exp11, "como-T6.pdf", sin)["documento"]["id"]
    temprano = subir_bytes(adm, org, exp11, "antes-de-clasificar.pdf", sin)["documento"]["id"]
    cur.execute("UPDATE nexus.documents SET receivedAt = '2020-01-01' WHERE publicId = ?", temprano)
    por_api = subir_bytes(adm, org, exp11, "por-api.pdf", sin)["documento"]["id"]
    cur.execute("UPDATE nexus.documents SET channel = 'API', keyId = NULL WHERE publicId = ?", por_api)
    con_tipo = subir(adm, org, exp11, 1101, ine)["documento"]["id"]
    r = c.post("/expedientes/documentos", files={"archivo": ("void.pdf", archivo(1102, None), "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    en_el_void = r.json()["id"]
    exp_b = nuevo_expediente(adm_b, otra, "De Beta")
    de_beta = subir_bytes(adm_b, otra, exp_b, "beta.pdf", sin)["documento"]["id"]
    cur.execute(relleno)
    rellenos = {f[0] for f in consulta("SELECT d.publicId FROM nexus.documentReadFailures f JOIN nexus.documents d ON d.documentId = f.documentId WHERE f.failedBy = 'migracion-0039'")}
    rev("se rellena el que está en un expediente y debió clasificarse", candidato in rellenos, rellenos)
    rev("no: recibido antes de que su organización clasificara, por la API, con tipo, fuera de un expediente, de una organización que nunca ha clasificado",
        not rellenos & {temprano, por_api, con_tipo, en_el_void, de_beta}, rellenos)
    rev("y su expediente ya lo cuenta, con un texto que dice qué hacer", "Vuelve a procesarlo" in de(ver(adm, org, exp11), candidato)["verificacion"]["motivo"], de(ver(adm, org, exp11), candidato))
    for que, sql in (("sin motivo", "INSERT INTO nexus.documentReadFailures (documentId, reason, failedBy) SELECT TOP (1) documentId, N'  ', 'x' FROM nexus.documents"),
                     ("sin quién", "INSERT INTO nexus.documentReadFailures (documentId, reason, failedBy) SELECT TOP (1) documentId, N'x', '' FROM nexus.documents"),
                     ("de un documento que no existe", "INSERT INTO nexus.documentReadFailures (documentId, reason, failedBy) VALUES (-1, N'x', 'x')")):
        try:
            cur.execute(sql)
            rev(f"la base no acepta una falla {que}", False)
        except Exception as exc:  # noqa: BLE001
            rev(f"la base no acepta una falla {que}", "constraint" in str(exc).lower(), exc)
    cur.execute("DELETE FROM nexus.caseDocuments WHERE documentId = (SELECT documentId FROM nexus.documents WHERE publicId = ?)", candidato)
    cur.execute("DELETE FROM nexus.documents WHERE publicId = ?", candidato)
    rev("borrar el documento se lleva sus fallas", fallas(candidato) == [])
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print(f"\n{'TODO BIEN' if not fallos else f'{fallos} FALLAS'}")
sys.exit(1 if fallos else 0)

"""¿Una hoja que solo transcribe los datos de un documento, o un archivo que dice que es una muestra o una prueba, dejan de pasar por ese documento?
(2026-12-21 y 2026-12-27; `servicios/comprobar_documento.py`, migración 0041)

    .venv/Scripts/python verificar_comprobar_documento.py
    .venv/Scripts/python verificar_comprobar_documento.py --dejar     (deja vivo el contenedor para investigar)

El caso: el PDF del «Registro de OT» de un pasaporte se clasificaba como Pasaporte. Corre contra el SQL Server desechable de `pruebas_sql.py`; Document AI
y Gemini son de mentiras (el clasificador lee la marca `#TIPO=` del archivo; Gemini, la marca `#CLASE=` y, para los letreros, las marcas `#AVISO=`).

Lo que se prueba:

- subir una hoja a un expediente: queda SIN tipo, con el motivo, el tipo reconocido como el más cercano, sin extraer y contando entre los que necesitan
  revisión; el motivo lo escribimos nosotros y nombra el tipo;
- subir el documento de verdad: se clasifica y se extrae igual que siempre; «otra cosa» tampoco quita el tipo;
- NUNCA tumba la subida: Gemini que falla, que tarda, que contesta algo que no se entiende o una clase desconocida dejan lo que dijo el clasificador; si
  Google pide esperar o un intento se queda colgado, se insiste;
- si el propio archivo dice que es una muestra, una prueba o que no tiene validez: queda SIN tipo con ese motivo, aunque parezca el documento. No cuentan los
  nombres propios, las copias ni las notas normales de un documento. El texto del letrero no se guarda, no se contesta ni se registra;
- cuándo NO se pregunta: si el clasificador dijo «otro», con un formato que Gemini no lee (TIFF), con la comprobación apagada, o si la categoría no
  corresponde a ningún tipo activo;
- la pregunta lleva el nombre y la descripción del tipo; de un PDF largo solo van sus primeras páginas;
- `/ia/clasificar` (la bandeja): la respuesta trae `otro`, `confianza: null`, el tipo reconocido primero en `alternativas` y el `motivo`; con
  `documento` se guarda (columna `reason`), sin él no;
- una persona le elige el tipo después: se extrae con ese tipo y el motivo deja de valer; «Volver a clasificar» vuelve a preguntar;
- la base: la 0041 rechaza un motivo en blanco y otra organización no ve nada.
"""

import asyncio
import io
import json
import logging
import os
import sys
import tempfile
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# ANTES de preparar la base: `pruebas_sql.preparar` apaga la comprobación para las demás pruebas (con `setdefault`); esta la necesita encendida.
os.environ["COMPROBAR_DOCUMENTO"] = "1"

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-comprobar-prueba", 14401, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-comprobar-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

import pypdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auth, comprobar_documento, ia, usuarios  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402
from servicios.ubicar_campos import ErrorUbicar  # noqa: E402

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


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, descripcion: str = "") -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {"nombre": nombre, "descripcion": descripcion, "estado": "activo", "procesadorId": procesador, "campos": [{"nombre": "Numero", "tipoDato": "texto"}]}
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


# ── Document AI de mentiras: el clasificador lee `#TIPO=<id>` (sin marca, «otro»); la extracción contesta un campo. Se cuentan las llamadas.
llamadas = {"extraer": 0, "clasificar": 0, "gemini": 0, "letrero": 0}


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    llamadas["extraer"] += 1
    return {"document": {"text": "", "pages": [{}], "entities": [{"type": "numero", "mentionText": "X-1", "confidence": 0.97, "pageAnchor": {"pageRefs": [{"page": 0}]}}]}}


async def _estructura_falsa(procesador_id):
    return {"numero": {"obligatorio": True, "multiple": False}}


def _marca(contenido: bytes, nombre: bytes) -> str:
    return contenido.split(nombre)[-1].split(b"\n")[0].decode() if nombre in contenido else ""


categoria_forzada: dict[str, str] = {}


async def _clasificar_falso(contenido: bytes, mime_type: str, tenant: str) -> dict:
    llamadas["clasificar"] += 1
    marca = _marca(contenido, b"#TIPO=")
    if marca in categoria_forzada:
        return {"categoria": categoria_forzada[marca], "confianza": 99.6, "alternativas": []}
    return {"categoria": normalizar_nombre(marca) if marca else "otro", "confianza": 99.65 if marca else 100.0, "alternativas": []}


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]
ia.clasificar_documento = _clasificar_falso  # type: ignore[assignment]

# ── Gemini de mentiras: contesta la clase de la marca `#CLASE=` (sin marca, «el documento») y, a la pregunta de los letreros, las marcas `#AVISO=clase::texto`.
# `CONDUCTA` lo hace fallar, tardar o contestar raro, según la clase o con la llave «letrero»; una lista se gasta de una en una (y luego contesta bien).
preguntas: list[dict] = []
letreros: list[dict] = []
CONDUCTA: dict[str, object] = {}


async def _preguntar_falso(contenido, mime, prompt, esquema, que, fallo, no_disponible, max_tokens=0):
    letrero = "avisos" in esquema["properties"]
    llamadas["letrero" if letrero else "gemini"] += 1
    (letreros if letrero else preguntas).append({"contenido": contenido, "mime": mime, "prompt": prompt, "esquema": esquema})
    clase = _marca(contenido, b"#CLASE=") or comprobar_documento.EL_DOCUMENTO
    que_hacer = CONDUCTA.get("letrero" if letrero else clase)
    if isinstance(que_hacer, list):
        que_hacer = que_hacer.pop(0) if que_hacer else None
    if isinstance(que_hacer, Exception):
        raise que_hacer
    if isinstance(que_hacer, (int, float)):
        await asyncio.sleep(que_hacer)
    if que_hacer == "texto":
        return "esto no es JSON", "STOP"
    if letrero:
        avisos = [dict(zip(("clase", "texto"), m.decode().split("=", 1)[1].split("::", 1))) for m in contenido.split(b"\n") if m.startswith(b"#AVISO=")]
        return json.dumps({"avisos": "ninguno" if que_hacer == "raro" else avisos}, ensure_ascii=False), "STOP"
    return json.dumps({"clase": clase}, ensure_ascii=False), "STOP"


comprobar_documento._preguntar = _preguntar_falso  # type: ignore[assignment]
comprobar_documento.PAUSAS_REINTENTO_S = (0.0, 0.0)

# Lo que el módulo escribe en el registro: el texto de un letrero no debe salir ahí.
registro = io.StringIO()
logging.getLogger("servicios.comprobar_documento").addHandler(logging.StreamHandler(registro))
logging.getLogger("servicios.comprobar_documento").setLevel(logging.INFO)

PDF_MINIMO = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def archivo(n: int, tipo: str | None, clase: str | None = None, avisos: tuple | list = ()) -> bytes:
    marcas = ([f"#TIPO={tipo}"] if tipo else []) + ([f"#CLASE={clase}"] if clase else []) + [f"#AVISO={de_clase}::{texto}" for de_clase, texto in avisos]
    return PDF_MINIMO + f"%{n}\n".encode() + b"".join(m.encode() + b"\n" for m in marcas)


def subir(bearer: str, tenant: str, exp: str, n: int, tipo: str | None, clase: str | None = None, mime: str = "application/pdf", nombre: str = "", avisos: tuple | list = ()) -> dict:
    r = c.post(
        f"/expedientes/{exp}/documentos",
        files={"archivo": (nombre or f"doc{n}.pdf", archivo(n, tipo, clase, avisos), mime)},
        data={"tenant": tenant},
        headers=cab(bearer),
    )
    assert r.status_code == 201, r.text
    return r.json()


def ver(bearer: str, tenant: str, exp: str) -> dict:
    r = c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def de(detalle: dict, doc: str) -> dict:
    return next(d for d in detalle["documentos"] if d["id"] == doc)


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


def consulta(sql: str, *params) -> list[tuple]:
    k = base().cursor()
    k.execute(sql, *params)
    return [tuple(f) for f in k.fetchall()]


def motivos_guardados(doc: str) -> list:
    return [f[0] for f in consulta(
        "SELECT c.reason FROM nexus.documentClassifications c JOIN nexus.documents d ON d.documentId = c.documentId WHERE d.publicId = ? ORDER BY c.classificationId",
        doc,
    )]


T = comprobar_documento.TRANSCRIPCION
OTRA = comprobar_documento.OTRA_COSA

try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    DESCRIPCION = "Libreta oficial con fotografía y zona de lectura mecánica al pie."
    pasaporte = tipo_documental(adm, org, "Pasaporte", "proc-pas", DESCRIPCION)
    recibo = tipo_documental(adm, org, "Recibo de pago de prima", "proc-rec")
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Laura"}, headers=cab(adm)).json()["id"]
    rev("montaje: comprobación encendida", comprobar_documento.COMPROBAR_DOCUMENTO is True)

    titulo("1 · Subir una hoja con los datos de un pasaporte")
    antes = dict(llamadas)
    hoja = subir(adm, org, exp, 1, pasaporte, T, nombre="Registro_OT_pasaporte.pdf")
    esperado = "Parece una hoja que solo transcribe los datos de un «Pasaporte», no el documento mismo."
    rev("la subida contesta 201 y la clasificación queda `sin_tipo`", hoja["clasificacion"]["estado"] == "sin_tipo", hoja["clasificacion"])
    rev("…con el motivo, que nombra el tipo", hoja["clasificacion"].get("motivo") == esperado, hoja["clasificacion"])
    rev("…sin tipo y sin confianza", hoja["clasificacion"]["tipo"] is None and hoja["clasificacion"]["confianza"] is None, hoja["clasificacion"])
    rev("no se extrae", hoja["extraccion"]["estado"] == "sin_tipo" and llamadas["extraer"] == antes["extraer"], (hoja["extraccion"], llamadas))
    rev("se le preguntó una vez a Gemini por el tipo y otra por los letreros", llamadas["gemini"] == antes["gemini"] + 1 and llamadas["letrero"] == antes["letrero"] + 1, llamadas)
    p = preguntas[-1]
    rev("la pregunta lleva el nombre y la descripción del tipo", "«Pasaporte»" in p["prompt"] and DESCRIPCION in p["prompt"], p["prompt"][:300])
    rev("y pide una de las tres clases", p["esquema"]["properties"]["clase"]["enum"] == comprobar_documento.CLASES, p["esquema"])
    e = ver(adm, org, exp)
    d = de(e, hoja["documento"]["id"])
    rev("en el expediente: sin tipo documental", not d.get("tipoDocumental"), d.get("tipoDocumental"))
    cl = d.get("clasificacion") or {}
    rev("…la clasificación trae el motivo", cl.get("motivo") == esperado, cl)
    rev("…no es «dudosa» (no tiene tipo) y no la decidió una persona", cl.get("dudosa") is False and cl.get("porPersona") is False, cl)
    rev("…el Pasaporte queda como el tipo más cercano, con la confianza que dio el clasificador",
        [(a["id"], a["nombre"], a["confianza"]) for a in cl.get("alternativas", [])] == [(pasaporte, "Pasaporte", 99.65)], cl.get("alternativas"))
    rev("…y el expediente la cuenta entre las que necesitan revisión", e["revision"]["estado"] == "con_dudas" and e["revision"]["porRevisar"] == 1, e["revision"])
    rev("en la base: categoría `otro`, sin tipo y con el motivo",
        consulta("SELECT c.category, c.documentTypeId, c.confidence, c.reason FROM nexus.documentClassifications c JOIN nexus.documents d ON d.documentId = c.documentId WHERE d.publicId = ?", hoja["documento"]["id"])
        == [("otro", None, None, esperado)])

    titulo("2 · El documento de verdad sigue igual")
    antes = dict(llamadas)
    bueno = subir(adm, org, exp, 2, pasaporte)
    rev("un pasaporte: `clasificado` como Pasaporte, sin motivo", bueno["clasificacion"]["estado"] == "clasificado" and bueno["clasificacion"]["tipo"]["id"] == pasaporte and "motivo" not in bueno["clasificacion"], bueno["clasificacion"])
    rev("…y se extrae", bueno["extraccion"]["estado"] == "extraido" and llamadas["extraer"] == antes["extraer"] + 1, bueno["extraccion"])
    rev("…en la base, sin motivo", motivos_guardados(bueno["documento"]["id"]) == [None])
    otro_cosa = subir(adm, org, exp, 3, recibo, OTRA)
    rev("«otra cosa» NO quita el tipo (eso lo decide el clasificador)", otro_cosa["clasificacion"]["estado"] == "clasificado" and otro_cosa["clasificacion"]["tipo"]["id"] == recibo, otro_cosa["clasificacion"])
    hoja_recibo = subir(adm, org, exp, 4, recibo, T)
    rev("la hoja de un recibo también se detiene, y el motivo nombra al recibo",
        hoja_recibo["clasificacion"].get("motivo") == "Parece una hoja que solo transcribe los datos de un «Recibo de pago de prima», no el documento mismo.", hoja_recibo["clasificacion"])

    titulo("3 · Nunca tumba la subida")
    casos = [
        ("Gemini falla (502)", ErrorUbicar("falló", 502)),
        ("Gemini sin servicio (503)", ErrorUbicar("no disponible", 503)),
        ("una falla inesperada", RuntimeError("se cayó")),
        ("contesta algo que no es JSON", "texto"),
    ]
    veces = []
    for n, (que, conducta) in enumerate(casos, start=10):
        CONDUCTA[T] = conducta
        antes = llamadas["gemini"]
        r = subir(adm, org, exp, n, pasaporte, T)
        veces.append(llamadas["gemini"] - antes)
        rev(f"{que}: 201, queda lo que dijo el clasificador y se extrae", r["clasificacion"]["estado"] == "clasificado" and r["extraccion"]["estado"] == "extraido", (r["clasificacion"], r["extraccion"]))
    rev("solo se insiste con lo que puede cambiar: tres veces si falló, una si no hay servicio", veces == [3, 1, 1, 1], veces)
    CONDUCTA[T] = ErrorUbicar("no se pudo abrir", 502, rechazado=True)
    antes = llamadas["gemini"]
    subir(adm, org, exp, 14, pasaporte, T)
    rev("…y una si no pudo abrir el archivo", llamadas["gemini"] == antes + 1, llamadas["gemini"] - antes)
    CONDUCTA[T] = [ErrorUbicar("espera", 429), ErrorUbicar("espera", 429)]
    r = subir(adm, org, exp, 15, pasaporte, T)
    rev("si Google pide esperar, se insiste: a la tercera contesta", r["clasificacion"].get("motivo") == esperado, r["clasificacion"])
    intento_antes = comprobar_documento.INTENTO_S
    comprobar_documento.INTENTO_S = 0.2
    CONDUCTA[T] = [1.0]
    r = subir(adm, org, exp, 16, pasaporte, T)
    rev("un intento que se queda colgado se repite", r["clasificacion"].get("motivo") == esperado, r["clasificacion"])
    comprobar_documento.INTENTO_S = intento_antes
    CONDUCTA.clear()
    espera_antes = comprobar_documento.ESPERA_S
    comprobar_documento.ESPERA_S = 0.2
    CONDUCTA[T] = 1.0
    r = subir(adm, org, exp, 20, pasaporte, T)
    rev("si Gemini tarda más que la espera: queda lo que dijo el clasificador", r["clasificacion"]["estado"] == "clasificado", r["clasificacion"])
    comprobar_documento.ESPERA_S = espera_antes
    CONDUCTA.clear()
    r = subir(adm, org, exp, 21, pasaporte, "una clase que no existe")
    rev("una clase desconocida: queda lo que dijo el clasificador", r["clasificacion"]["estado"] == "clasificado", r["clasificacion"])

    titulo("4 · Cuándo NO se pregunta")
    dice = [(comprobar_documento.ES_MUESTRA, "MUESTRA")]
    preguntado = lambda: (llamadas["gemini"], llamadas["letrero"])  # noqa: E731
    antes = preguntado()
    r = subir(adm, org, exp, 30, None, T, avisos=dice)
    rev("si el clasificador dijo «otro»: no se pregunta", r["clasificacion"]["estado"] == "sin_tipo" and preguntado() == antes and "motivo" not in r["clasificacion"], (r["clasificacion"], llamadas))
    r = subir(adm, org, exp, 31, pasaporte, T, mime="image/tiff", nombre="hoja.tif", avisos=dice)
    rev("un TIFF (Gemini no lo lee): no se pregunta y queda como dijo el clasificador", r["clasificacion"]["estado"] == "clasificado" and preguntado() == antes, (r["clasificacion"], llamadas))
    categoria_forzada["fantasma"] = "tipo_que_ya_no_existe"
    r = subir(adm, org, exp, 32, "fantasma", T, avisos=dice)
    rev("una categoría que no es de ningún tipo activo: no se pregunta", preguntado() == antes, llamadas)
    comprobar_documento.COMPROBAR_DOCUMENTO = False
    r = subir(adm, org, exp, 33, pasaporte, T, avisos=dice)
    rev("con COMPROBAR_DOCUMENTO apagado: no se pregunta y queda Pasaporte", r["clasificacion"]["estado"] == "clasificado" and preguntado() == antes, (r["clasificacion"], llamadas))
    comprobar_documento.COMPROBAR_DOCUMENTO = True

    titulo("5 · De un PDF largo solo van sus primeras páginas")
    w = pypdf.PdfWriter()
    for _ in range(5):
        w.add_blank_page(width=200, height=200)
    b = io.BytesIO()
    w.write(b)
    cinco = b.getvalue()
    corto = comprobar_documento.primeras_paginas(cinco)
    rev("primeras_paginas: de 5 a 2", len(pypdf.PdfReader(io.BytesIO(corto)).pages) == 2)
    rev("un PDF de 1 página va tal cual", comprobar_documento.primeras_paginas(PDF_MINIMO) == PDF_MINIMO)
    asyncio.run(comprobar_documento.clase_de_pagina(cinco, "application/pdf", "Pasaporte", ""))
    rev("lo que llega a Gemini es el PDF ya cortado, en las dos preguntas", [len(pypdf.PdfReader(io.BytesIO(x[-1]["contenido"])).pages) for x in (preguntas, letreros)] == [2, 2])
    rev("un archivo más grande que el tope no se manda",
        asyncio.run(comprobar_documento.clase_de_pagina(b"x" * (comprobar_documento.gemini.MAX_BYTES_DOCUMENTOS + 1), "image/png", "Pasaporte", "")) is None)

    titulo("6 · La bandeja (/ia/clasificar)")
    r = c.post("/ia/clasificar", params={"tenant": org}, files={"archivo": ("hoja.pdf", archivo(40, pasaporte, T), "application/pdf")}, headers=cab(adm))
    j = r.json()
    rev("sin `documento`: 200, `otro`, confianza null, el Pasaporte primero en alternativas y el motivo",
        r.status_code == 200 and j["categoria"] == "otro" and j["confianza"] is None and j["alternativas"][0] == {"categoria": normalizar_nombre(pasaporte), "confianza": 99.65} and j["motivo"] == esperado, j)
    doc_bandeja = c.post("/expedientes/documentos", files={"archivo": ("bandeja.pdf", archivo(41, pasaporte, T), "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    if doc_bandeja.status_code in (200, 201):
        doc_id = doc_bandeja.json().get("id") or doc_bandeja.json().get("documento", {}).get("id")
        r = c.post("/ia/clasificar", params={"tenant": org, "documento": doc_id}, files={"archivo": ("bandeja.pdf", archivo(41, pasaporte, T), "application/pdf")}, headers=cab(adm))
        rev("con `documento`: la clasificación se guarda con su motivo", r.status_code == 200 and motivos_guardados(doc_id) == [esperado], (r.status_code, motivos_guardados(doc_id)))
    else:
        rev("se pudo registrar un documento de la bandeja para la prueba", False, doc_bandeja.text)
    r = c.post("/ia/clasificar", params={"tenant": org}, files={"archivo": ("pas.pdf", archivo(42, pasaporte), "application/pdf")}, headers=cab(adm))
    rev("el documento de verdad por la bandeja: Pasaporte y sin `motivo`", r.json().get("categoria") == normalizar_nombre(pasaporte) and "motivo" not in r.json(), r.json())

    titulo("7 · El propio archivo dice que es una muestra o una prueba")
    MUESTRA, SIN_VALIDEZ = comprobar_documento.ES_MUESTRA, comprobar_documento.SIN_VALIDEZ
    DICE = "El propio archivo dice que es una muestra o una prueba, o que no tiene validez."
    LETRERO = "DOCUMENTO DE PRUEBA de Laura Montes - SIN VALIDEZ OFICIAL"
    antes = dict(llamadas)
    m1 = subir(adm, org, exp, 70, pasaporte, nombre="con-letrero.pdf", avisos=[(MUESTRA, LETRERO)])
    rev("parece un Pasaporte, pero dice que es de prueba: `sin_tipo`, con su motivo", m1["clasificacion"]["estado"] == "sin_tipo" and m1["clasificacion"].get("motivo") == DICE, m1["clasificacion"])
    rev("…sin extraer", m1["extraccion"]["estado"] == "sin_tipo" and llamadas["extraer"] == antes["extraer"], m1["extraccion"])
    d = de(ver(adm, org, exp), m1["documento"]["id"])
    rev("…el Pasaporte queda como el más cercano, y el documento por revisar", [a["id"] for a in d["clasificacion"]["alternativas"]] == [pasaporte] and d["clasificacion"]["motivo"] == DICE and not d.get("tipoDocumental"), d)
    rev("…guardado así en la base", motivos_guardados(m1["documento"]["id"]) == [DICE])
    rev("el texto del letrero no se contesta ni queda en el registro", "Laura Montes" not in json.dumps([m1, d], ensure_ascii=False) and "Laura Montes" not in registro.getvalue() and "queda sin tipo" in registro.getvalue(), registro.getvalue()[-300:])
    p = letreros[-1]
    rev("se pregunta una vez, aparte, sin nombrar el tipo", llamadas["letrero"] == antes["letrero"] + 1 and "Pasaporte" not in p["prompt"] and DESCRIPCION not in p["prompt"], p["prompt"][:200])
    rev("y ofrece todas las clases de aviso, también las que no cuentan", p["esquema"]["properties"]["avisos"]["items"]["properties"]["clase"]["enum"] == comprobar_documento.AVISOS and all(f"«{x}»" in p["prompt"] for x in comprobar_documento.AVISOS), p["esquema"])
    r = subir(adm, org, exp, 71, pasaporte, T, avisos=[(SIN_VALIDEZ, "SIN VALIDEZ OFICIAL")])
    rev("si además es una hoja con sus datos, se dice lo del letrero", r["clasificacion"].get("motivo") == DICE, r["clasificacion"])
    r = subir(adm, org, exp, 72, pasaporte, avisos=[("parte de un nombre", "Municipio Ejemplo"), ("es una copia", "COPIA SIN VALOR"), (MUESTRA, "MUESTRA")])
    rev("basta un aviso que cuente entre varios que no", r["clasificacion"].get("motivo") == DICE, r["clasificacion"])
    r = subir(adm, org, exp, 73, pasaporte, avisos=[(x, "COPIA SIN VALOR") for x in comprobar_documento.AVISOS if x not in (MUESTRA, SIN_VALIDEZ)])
    rev("las copias, los nombres, los trámites y las notas normales no le quitan el tipo", r["clasificacion"]["estado"] == "clasificado" and r["extraccion"]["estado"] == "extraido", r["clasificacion"])
    r = subir(adm, org, exp, 74, pasaporte, avisos=[(MUESTRA, "Clínica Médica del Sureste Ejemplo"), (SIN_VALIDEZ, "COPIA SIN VALIDEZ OFICIAL"), (MUESTRA, "  "), ("una clase que no existe", "MUESTRA")])
    rev("ni un nombre propio o una copia que Gemini tomó por letrero, ni un aviso sin texto", r["clasificacion"]["estado"] == "clasificado", r["clasificacion"])
    nombres = ["Clínica Médica del Sureste Ejemplo", "Suministro Eléctrico Ejemplo, S.A. de C.V.", "Entidad Ejemplo", "Banco Ficticio del Centro", "Laboratorios Prueba Plus"]
    avisan = ["MUESTRA", "Ejemplo", "Documento de Prueba", "Datos Ficticios", "Sin Validez Oficial", "PRUEBA FICTICIA DOCUMENTO", "EJEMPLO DE CONSTANCIA", "Documento simulado con fines didácticos.", "Specimen Only", "Not Valid", "VOID - SAMPLE ONLY",
              "Factura de Prueba", "Póliza de Ejemplo", "Ejemplo de Constancia", "Prueba Interna", "Uso Exclusivo Para Pruebas"]
    rev("cómo se distingue un nombre propio de un letrero", all(map(comprobar_documento.es_un_nombre, nombres)) and not any(map(comprobar_documento.es_un_nombre, avisan)),
        [x for x in nombres if not comprobar_documento.es_un_nombre(x)] + [x for x in avisan if comprobar_documento.es_un_nombre(x)])
    for n, conducta in enumerate((ErrorUbicar("falló", 502), "texto", "raro"), start=75):
        CONDUCTA["letrero"] = conducta
        r = subir(adm, org, exp, n, pasaporte, avisos=[(MUESTRA, "MUESTRA")])
        rev(f"si no se sabe si trae letrero ({conducta!r}): queda lo demás", r["clasificacion"]["estado"] == "clasificado", r["clasificacion"])
    r = subir(adm, org, exp, 78, pasaporte, T, avisos=[(MUESTRA, "MUESTRA")])
    rev("…y la hoja con sus datos se detiene igual, por su propio motivo", r["clasificacion"].get("motivo") == esperado, r["clasificacion"])
    CONDUCTA.clear()
    CONDUCTA[comprobar_documento.EL_DOCUMENTO] = ErrorUbicar("no disponible", 503)
    r = subir(adm, org, exp, 79, pasaporte, avisos=[(MUESTRA, "MUESTRA")])
    rev("y al revés: el letrero basta aunque no se sepa lo otro", r["clasificacion"].get("motivo") == DICE, r["clasificacion"])
    CONDUCTA.clear()
    j = c.post("/ia/clasificar", params={"tenant": org}, files={"archivo": ("m.pdf", archivo(80, pasaporte, avisos=[(MUESTRA, "MUESTRA")]), "application/pdf")}, headers=cab(adm)).json()
    rev("por la bandeja: `otro`, el Pasaporte primero en alternativas y el mismo motivo", j["categoria"] == "otro" and j["confianza"] is None and j["alternativas"][0]["categoria"] == normalizar_nombre(pasaporte) and j["motivo"] == DICE, j)
    antes = dict(llamadas)
    r = c.post(f"/expedientes/{exp}/documentos/{m1['documento']['id']}/tipo", json={"tenant": org, "tipo": pasaporte}, headers=cab(adm))
    v = de(ver(adm, org, exp), m1["documento"]["id"])["verificacion"]
    rev("una persona puede decir que sí es: se extrae, queda «En duda» y el motivo se conserva", r.json()["extraccion"]["estado"] == "extraido" and v["estado"] == "requiere_verificacion" and v["tipoAMano"]["motivo"] == DICE
        and (llamadas["gemini"], llamadas["letrero"]) == (antes["gemini"], antes["letrero"]), (r.text, v))

    titulo("8 · Una persona le elige el tipo, o se vuelve a clasificar")
    hoja_id = hoja["documento"]["id"]
    antes = dict(llamadas)
    r = c.post(f"/expedientes/{exp}/documentos/{hoja_id}/tipo", json={"tenant": org, "tipo": pasaporte}, headers=cab(adm))
    rev("elegir «Pasaporte» a mano: 200 y se extrae con ese tipo", r.status_code == 200 and (r.json().get("extraccion") or {}).get("estado") == "extraido" and llamadas["extraer"] == antes["extraer"] + 1, r.text)
    rev("…sin volver a preguntarle a Gemini", llamadas["gemini"] == antes["gemini"], llamadas)
    d = de(ver(adm, org, exp), hoja_id)
    rev("…ahora es Pasaporte, decidido por una persona, y el motivo ya no vale", (d.get("tipoDocumental") or {}).get("id") == pasaporte and d["clasificacion"]["porPersona"] is True and d["clasificacion"]["motivo"] is None, (d.get("tipoDocumental"), d.get("clasificacion")))
    antes = dict(llamadas)
    r = c.post(f"/expedientes/{exp}/documentos/{hoja_recibo['documento']['id']}/reproceso", json={"tenant": org}, headers=cab(adm))
    rev("«Volver a clasificar» la hoja del recibo: vuelve a preguntar y sigue sin tipo, con su motivo",
        r.status_code == 200 and llamadas["gemini"] == antes["gemini"] + 1 and r.json()["clasificacion"]["estado"] == "sin_tipo" and r.json()["clasificacion"].get("motivo", "").startswith("Parece una hoja"), r.text)

    titulo("9 · La base y el aislamiento")
    k = base().cursor()
    try:
        k.execute("UPDATE TOP (1) nexus.documentClassifications SET reason = N'   '")
        k.connection.commit()
        rev("la 0041 rechaza un motivo en blanco", False)
    except Exception as exc:  # noqa: BLE001
        k.connection.rollback()
        rev("la 0041 rechaza un motivo en blanco", "CK_documentClassifications_reason" in str(exc), exc)
    r = c.get(f"/expedientes/{exp}", params={"tenant": otra}, headers=cab(adm_b))
    rev("otra organización no ve el expediente", r.status_code in (403, 404), r.status_code)
    r = c.get(f"/expedientes/{exp}", params={"tenant": org}, headers=cab(adm_b))
    rev("ni pidiéndolo con el tenant ajeno", r.status_code == 403, r.status_code)

finally:
    print(f"\n{'Todo bien' if fallos == 0 else f'{fallos} falla(s)'}.")
    sys.exit(1 if fallos else 0)

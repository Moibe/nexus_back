"""¿Un documento con el tipo documental elegido a mano pasa a revisión, con su motivo y con quién lo eligió? (NEX-676, 2026-12-25)

    .venv/Scripts/python verificar_tipo_a_mano.py
    .venv/Scripts/python verificar_tipo_a_mano.py --dejar     (deja vivo el contenedor para investigar)

El caso de QA (QA-ADV-01): una hoja con los campos de una credencial y datos imposibles quedó «Sin clasificar»; una persona le puso «INE2» y el documento se
dio por válido con 99.98 % de confianza. Los datos imposibles ya los marca NEX-675 (`verificar_datos_invalidos.py`); aquí, lo que falta: elegir el tipo a
mano no se salta las validaciones, y el documento queda «En duda» hasta que alguien confirme que sí es. Corre contra el SQL Server desechable de
`pruebas_sql.py`; el clasificador, la extracción y Gemini son de mentiras (leen las marcas `#TIPO=`, `#CONF=`, `#LEIDO=` y `#CLASE=` del archivo).

Lo que se prueba:

- sin tipo reconocido → se elige uno: «En duda» aunque TODOS sus campos vengan bien, con quién, cuándo y qué había dicho el clasificador; cuenta en el
  expediente, en «Archivos procesados» y en el detalle igual; la respuesta avisa `tipoPorRevisar`;
- «sí es» (elegir otra vez el mismo): «Revisado», con quién; no vuelve a extraer; «Reabrir» lo devuelve a «En duda» y hay que confirmarlo otra vez;
- «Marcar como verificado» también lo resuelve, y queda como verificación que SÍ se pidió;
- con campos en duda además: se resuelve cada cosa por su lado, en cualquier orden;
- el clasificador dijo OTRO tipo: igual, y lo dice con su confianza; elegir el que él había dicho (dudoso o no) no pide nada nuevo; regresar a él, tampoco;
- un documento que ni se pudo clasificar: también, y `clasificador` va vacío;
- la elección NO se confirma sola: ni eligiendo dos veces antes de que se lea, ni al volver a procesar (lo que se lee de nuevo se confirma de nuevo);
- la comprobación del documento corre también a mano: «parece una hoja que solo transcribe…» y «no parece un…» quedan como motivo, no le quitan el tipo, no se
  repite si la clasificación ya la había hecho con ese tipo, y si falla no pasa nada;
- `/ia/extraer` con un tipo distinto del que dijo el clasificador pide revisión; con el mismo, o sin ninguna clasificación, no;
- lo extraído ANTES de que existiera el sello no cambia de estado;
- el historial del documento dice quién eligió y quién confirmó; la bitácora también;
- confirmar no vuelve «Desactualizada» una ejecución (no cambió nada); elegir otro tipo sí;
- un ejemplo candidato espera a que se confirme el tipo;
- el tipo borrado: el documento se sigue pudiendo marcar como verificado, y no se dice que el clasificador «no reconoció nada» si reconoció uno que ya no existe;
- los permisos de siempre: quien solo lee no confirma, y otra organización no ve nada.
"""

import json
import os
import sys
import tempfile
import traceback
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# ANTES de preparar la base: `pruebas_sql.preparar` apaga la comprobación del documento para las demás pruebas (con `setdefault`); esta la necesita encendida.
os.environ["COMPROBAR_DOCUMENTO"] = "1"

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-tipo-a-mano-prueba", 14403, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-tipo-a-mano-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auditoria as bitacora  # noqa: E402
from servicios import auth, comprobar_documento, ia, usuarios  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402
from servicios.ubicar_campos import ErrorUbicar  # noqa: E402

fallos = 0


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
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Rita", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")


def persona(bearer: str, nombre: str, apellido: str, correo: str, rol: str) -> str:
    r = c.post("/usuarios/", json={"nombre": nombre, "apellidoPaterno": apellido, "email": correo, "rol": rol}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")


CAMPOS = [{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "Número", "tipoDato": "texto"}]


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, descripcion: str = "") -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {"nombre": nombre, "descripcion": descripcion, "estado": "activo", "procesadorId": procesador, "campos": CAMPOS}
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


# ── El clasificador, la extracción y Gemini, de mentiras: leen las marcas del archivo. Se cuentan las llamadas.
llamadas = {"extraer": 0, "clasificar": 0, "gemini": 0, "letrero": 0}
FALLA: dict[str, bool] = {"clasificar": False, "extraer": False, "gemini": False}
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def _marca(contenido: bytes, nombre: bytes) -> str:
    return contenido.split(nombre)[-1].split(b"\n")[0].decode() if nombre in contenido else ""


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    llamadas["extraer"] += 1
    if FALLA["extraer"]:
        raise RuntimeError("no contesta")
    confianza = float(_marca(contenido, b"#LEIDO=") or 0.9998)
    pagina = {"pageAnchor": {"pageRefs": [{"page": 0}]}}
    return {"document": {"text": "", "pages": [{}], "entities": [
        {"type": "nombre", "mentionText": "Laura Montes", "confidence": 0.9998, **pagina}, {"type": "numero", "mentionText": "X-1", "confidence": confianza, **pagina}]}}


async def _estructura_falsa(procesador_id):
    return {"nombre": {"obligatorio": False, "multiple": False}, "numero": {"obligatorio": False, "multiple": False}}


async def _clasificar_falso(contenido: bytes, mime_type: str, tenant: str) -> dict:
    llamadas["clasificar"] += 1
    if FALLA["clasificar"]:
        raise RuntimeError("no contesta")
    marca = _marca(contenido, b"#TIPO=")
    return {"categoria": normalizar_nombre(marca) if marca else "otro", "confianza": float(_marca(contenido, b"#CONF=") or 97.5), "alternativas": []}


async def _preguntar_falso(contenido, mime, prompt, esquema, que, fallo, no_disponible, max_tokens=0):
    letrero = "avisos" in esquema["properties"]
    llamadas["letrero" if letrero else "gemini"] += 1
    if FALLA["gemini"]:
        raise ErrorUbicar("no contesta", 502)
    if letrero:
        texto = _marca(contenido, b"#AVISO=")
        return json.dumps({"avisos": [{"texto": texto, "clase": comprobar_documento.ES_MUESTRA}] if texto else []}, ensure_ascii=False), "STOP"
    return json.dumps({"clase": _marca(contenido, b"#CLASE=") or comprobar_documento.EL_DOCUMENTO}, ensure_ascii=False), "STOP"


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]
ia.clasificar_documento = _clasificar_falso  # type: ignore[assignment]
comprobar_documento._preguntar = _preguntar_falso  # type: ignore[assignment]
comprobar_documento.PAUSAS_REINTENTO_S = (0.0, 0.0)

T, OTRA = comprobar_documento.TRANSCRIPCION, comprobar_documento.OTRA_COSA
_n = 0


def archivo(tipo: str | None = None, conf: float | None = None, clase: str | None = None, leido: float | None = None, aviso: str | None = None) -> bytes:
    global _n
    _n += 1
    marcas = {"TIPO": tipo, "CONF": conf, "CLASE": clase, "LEIDO": leido, "AVISO": aviso}
    return PDF + f"%{_n}\n".encode() + b"".join(f"#{k}={v}\n".encode() for k, v in marcas.items() if v is not None)


def subir(bearer: str, tenant: str, exp: str, nombre: str = "doc.pdf", **marcas) -> dict:
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": (nombre, archivo(**marcas), "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()


def elegir(bearer: str, tenant: str, exp: str, doc: str, tipo: str):
    return c.post(f"/expedientes/{exp}/documentos/{doc}/tipo", json={"tenant": tenant, "tipo": tipo}, headers=cab(bearer))


def ver(bearer: str, tenant: str, exp: str) -> dict:
    r = c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def de(bearer: str, tenant: str, exp: str, doc: str) -> dict:
    return next(d for d in ver(bearer, tenant, exp)["documentos"] if d["id"] == doc)


def datos(bearer: str, tenant: str, doc: str) -> dict:
    r = c.get(f"/expedientes/documentos/{doc}/datos", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def accion(bearer: str, tenant: str, doc: str, que: str, **mas):
    return c.post(f"/expedientes/documentos/{doc}/datos/{que}", json={"tenant": tenant, **mas}, headers=cab(bearer))


def base():
    return BASE["conectar"]("sa", BASE["sa"], BASE["base"])


def sql(texto: str, *params) -> list[tuple]:
    con = base()
    k = con.cursor()
    k.execute(texto, *params)
    return [tuple(f) for f in k.fetchall()] if k.description else []


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra_org, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    sofia = persona(adm, "Sofía", "Vega", "sofia@ejemplo.com", "SUPERVISOR")
    lector = persona(adm, "Leo", "Mira", "leo@ejemplo.com", "VIEWER")
    ine = tipo_documental(adm, org, "INE2", "proc-ine", "Identificación cliente")
    pas = tipo_documental(adm, org, "Pasaporte", "proc-pas", "Libreta oficial con fotografía.")
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Tutifruti"}, headers=cab(adm)).json()["id"]
    rev("montaje: comprobación encendida", comprobar_documento.COMPROBAR_DOCUMENTO is True)

    titulo("1 · El caso del reporte: sin tipo reconocido, y una persona le pone «INE2»")
    a = subir(adm, org, exp, "QA-ADV-01.pdf")
    da = a["documento"]["id"]
    rev("al subirlo queda sin tipo y sin extraer", a["clasificacion"]["estado"] == "sin_tipo" and a["extraccion"]["estado"] == "sin_tipo", a)
    antes = dict(llamadas)
    r = elegir(adm, org, exp, da, ine)
    j = r.json()
    rev("elegirle «INE2»: 200, se lee con ese tipo", r.status_code == 200 and j["confirmado"] is False and j["extraccion"]["estado"] == "extraido" and llamadas["extraer"] == antes["extraer"] + 1, r.text)
    rev("…y avisa que queda por revisar", j.get("tipoPorRevisar") is True, j)
    rev("…y la comprobación del documento sí corrió (una vez)", llamadas["gemini"] == antes["gemini"] + 1, llamadas)
    d = de(adm, org, exp, da)
    v = d["verificacion"]
    m = v["tipoAMano"]
    rev("«En duda» aunque ningún campo pida revisión", v["estado"] == "requiere_verificacion" and v["pendientes"] == 0 and v["solicitados"] == 0 and v["verificadoEn"] is None, v)
    rev("dice quién lo eligió y cuándo", m["pendiente"] is True and m["elegidoPorNombre"] == "Rita Alfa" and bool(m["elegidoEn"]) and bool(m["elegidoPor"]), m)
    rev("dice qué había dicho el clasificador: ninguno de los tipos", m["clasificador"] == {"tipoNombre": None, "confianza": 97.5, "tipoBorrado": False}, m)
    rev("nadie lo ha confirmado y no hay motivo aparte", m["confirmadoEn"] is None and m["confirmadoPorNombre"] is None and m["motivo"] is None, m)
    rev("no se cuela nada interno", set(m) == {"pendiente", "elegidoEn", "elegidoPor", "elegidoPorNombre", "clasificador", "motivo", "confirmadoEn", "confirmadoPor", "confirmadoPorNombre"}, m)
    e = ver(adm, org, exp)
    rev("el expediente lo cuenta por revisar y queda «con dudas»", e["revision"] == {"estado": "con_dudas", "porRevisar": 1} or (e["revision"]["estado"] == "con_dudas" and e["revision"]["porRevisar"] == 1), e["revision"])
    lista = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm)).json()["documentos"]
    rev("«Archivos procesados» dice lo mismo", next(x for x in lista if x["id"] == da)["verificacion"] == v, next(x for x in lista if x["id"] == da)["verificacion"])
    D = datos(adm, org, da)
    rev("y el detalle del documento también", D["verificacion"] == v, D["verificacion"])
    rev("la confianza de la lectura se queda como es: son dos cosas", D["extraccion"]["confianzaPromedio"] == 99.98, D["extraccion"])
    h = D["historialRevision"]
    rev("el historial dice quién lo eligió y qué tipo", [(x["accion"], x["porNombre"], x["valor"], x["campo"]) for x in h] == [("tipo_elegido", "Rita Alfa", "INE2", None)], h)

    titulo("2 · «Sí es»: confirmarlo, reabrirlo y marcarlo como verificado")
    rev("quien solo lee no lo confirma: 403", elegir(lector, org, exp, da, ine).status_code == 403)
    rev("…y sigue pendiente", de(adm, org, exp, da)["verificacion"]["tipoAMano"]["pendiente"] is True)
    antes = dict(llamadas)
    r = elegir(sofia, org, exp, da, ine)
    j = r.json()
    rev("elegir otra vez el mismo tipo lo confirma: no se vuelve a leer ni a preguntar", r.status_code == 200 and j["confirmado"] is True and j["extraccion"] is None and llamadas == antes, (r.text, llamadas))
    rev("…y ya no queda por revisar", j["tipoPorRevisar"] is False, j)
    v = de(adm, org, exp, da)["verificacion"]
    rev("queda «Revisado», por quien lo confirmó", v["estado"] == "verificado" and v["porCorrecciones"] is True and v["verificadoPorNombre"] == "Sofía Vega" and bool(v["verificadoEn"]), v)
    rev("conserva quién lo eligió y quién lo confirmó", v["tipoAMano"]["pendiente"] is False and v["tipoAMano"]["elegidoPorNombre"] == "Rita Alfa" and v["tipoAMano"]["confirmadoPorNombre"] == "Sofía Vega"
        and v["tipoAMano"]["confirmadoEn"] == v["verificadoEn"], v)
    rev("el expediente ya no tiene nada por revisar", ver(adm, org, exp)["revision"]["porRevisar"] == 0, ver(adm, org, exp)["revision"])
    h = datos(adm, org, da)["historialRevision"]
    rev("el historial: lo confirmó una, lo eligió la otra", [(x["accion"], x["porNombre"]) for x in h] == [("tipo_confirmado", "Sofía Vega"), ("tipo_elegido", "Rita Alfa")], h)
    r = accion(adm, org, da, "reapertura")
    rev("«Reabrir» lo devuelve a «En duda» por el tipo", r.status_code == 200 and r.json()["estado"] == "requiere_verificacion" and r.json()["pendientes"] == 0 and r.json()["tipoAMano"]["pendiente"] is True
        and r.json()["reabiertoPorNombre"] == "Rita Alfa", r.text)
    rev("…el «sí es» de antes sigue en el historial", [x["accion"] for x in datos(adm, org, da)["historialRevision"]] == ["reabierto", "tipo_confirmado", "tipo_elegido"], datos(adm, org, da)["historialRevision"])
    r = accion(adm, org, da, "verificacion")
    rev("«Marcar como verificado» también lo resuelve, y cuenta como pedida", r.status_code == 200 and r.json()["estado"] == "verificado" and r.json()["porCorrecciones"] is False and r.json()["verificadoPorNombre"] == "Rita Alfa", r.text)
    rev("la base guarda la verificación con cero campos (no se inventa ninguno)", sql("SELECT TOP (1) requested, pendingFields FROM nexus.documentVerifications WHERE eventKind = 'verifica' ORDER BY verificationId DESC") == [(False, 0)])
    r = accion(adm, org, da, "reapertura")
    rev("reabierto otra vez, se confirma otra vez", r.json()["estado"] == "requiere_verificacion" and elegir(adm, org, exp, da, ine).json()["confirmado"] is True
        and de(adm, org, exp, da)["verificacion"]["estado"] == "verificado" and de(adm, org, exp, da)["verificacion"]["verificadoPorNombre"] == "Rita Alfa", de(adm, org, exp, da)["verificacion"])

    titulo("3 · Con un campo en duda además")
    dos = subir(adm, org, exp, "dos.pdf", leido=0.40)["documento"]["id"]
    elegir(adm, org, exp, dos, ine)
    v = de(adm, org, exp, dos)["verificacion"]
    rev("cuenta un campo y, aparte, el tipo", v["estado"] == "requiere_verificacion" and v["pendientes"] == 1 and v["confianzaBaja"] == 1 and v["tipoAMano"]["pendiente"] is True, v)
    rev("resolver el campo no basta", accion(adm, org, dos, "confirmaciones", ruta="numero").status_code == 201 and de(adm, org, exp, dos)["verificacion"]["estado"] == "requiere_verificacion"
        and de(adm, org, exp, dos)["verificacion"]["pendientes"] == 0, de(adm, org, exp, dos)["verificacion"])
    elegir(sofia, org, exp, dos, ine)
    v = de(adm, org, exp, dos)["verificacion"]
    rev("confirmar el tipo también: ya está «Revisado», por quien hizo lo último", v["estado"] == "verificado" and v["solicitados"] == 1 and v["verificadoPorNombre"] == "Sofía Vega", v)
    tres = subir(adm, org, exp, "tres.pdf", leido=0.40)["documento"]["id"]
    elegir(adm, org, exp, tres, ine)
    elegir(sofia, org, exp, tres, ine)
    v = de(adm, org, exp, tres)["verificacion"]
    rev("al revés: con el tipo confirmado sigue «En duda» por el campo", v["estado"] == "requiere_verificacion" and v["pendientes"] == 1 and v["tipoAMano"]["pendiente"] is False, v)
    accion(adm, org, tres, "confirmaciones", ruta="numero")
    rev("…y al resolver el campo, «Revisado»", de(adm, org, exp, tres)["verificacion"]["estado"] == "verificado" and de(adm, org, exp, tres)["verificacion"]["verificadoPorNombre"] == "Rita Alfa", de(adm, org, exp, tres)["verificacion"])

    titulo("4 · El clasificador sí había dicho un tipo")
    b = subir(adm, org, exp, "pasaporte.pdf", tipo=pas)
    dbp = b["documento"]["id"]
    v = de(adm, org, exp, dbp)["verificacion"]
    rev("el tipo del clasificador no pide nada", v["estado"] == "sin_pendientes" and v["tipoAMano"] is None, v)
    elegir(adm, org, exp, dbp, pas)
    v = de(adm, org, exp, dbp)["verificacion"]
    rev("confirmar el que él dijo tampoco cambia el estado (no se pidió nada)", v["estado"] == "sin_pendientes" and v["tipoAMano"] is None, v)
    rev("…y el historial lo cuenta como confirmado", [x["accion"] for x in datos(adm, org, dbp)["historialRevision"]] == ["tipo_confirmado"], datos(adm, org, dbp)["historialRevision"])
    elegir(adm, org, exp, dbp, ine)
    v = de(adm, org, exp, dbp)["verificacion"]
    rev("cambiarlo a «INE2» sí: dice que él lo había reconocido como «Pasaporte», y con cuánto", v["estado"] == "requiere_verificacion" and v["tipoAMano"]["clasificador"] == {"tipoNombre": "Pasaporte", "confianza": 97.5, "tipoBorrado": False}, v)
    r = elegir(sofia, org, exp, dbp, pas)
    v = de(adm, org, exp, dbp)["verificacion"]
    rev("regresar al que él había dicho: se vuelve a leer y no pide revisión", r.json()["confirmado"] is False and r.json()["tipoPorRevisar"] is False and v["estado"] == "sin_pendientes" and v["tipoAMano"] is None, (r.text, v))
    dud = subir(adm, org, exp, "dudoso.pdf", tipo=pas, conf=52.0)["documento"]["id"]
    d = de(adm, org, exp, dud)
    rev("clasificación dudosa (52 %): como siempre, se pregunta en `clasificacion.dudosa` y no aquí", d["clasificacion"]["dudosa"] is True and d["verificacion"]["tipoAMano"] is None, d["clasificacion"])
    elegir(adm, org, exp, dud, pas)
    d = de(adm, org, exp, dud)
    rev("confirmarla la resuelve", d["clasificacion"]["dudosa"] is False and d["verificacion"]["estado"] == "sin_pendientes" and d["verificacion"]["tipoAMano"] is None, d)

    titulo("5 · Ni siquiera se pudo clasificar")
    FALLA["clasificar"] = True
    f = subir(adm, org, exp, "fallo.pdf")["documento"]["id"]
    FALLA["clasificar"] = False
    rev("no se pudo leer", de(adm, org, exp, f)["verificacion"]["estado"] == "no_se_pudo_leer" and de(adm, org, exp, f)["verificacion"]["tipoAMano"] is None, de(adm, org, exp, f)["verificacion"])
    elegir(adm, org, exp, f, ine)
    v = de(adm, org, exp, f)["verificacion"]
    rev("elegirle el tipo a mano lo deja «En duda», y el clasificador no había dicho nada", v["estado"] == "requiere_verificacion" and v["tipoAMano"]["clasificador"] is None and v["tipoAMano"]["elegidoPorNombre"] == "Rita Alfa", v)

    titulo("6 · Elegirlo no es confirmarlo")
    g = subir(adm, org, exp, "reintento.pdf")["documento"]["id"]
    FALLA["extraer"] = True
    r = elegir(adm, org, exp, g, ine)
    rev("se elige, pero la extracción falla: «No se pudo leer»", r.json()["extraccion"]["estado"] == "error" and r.json()["tipoPorRevisar"] is False and de(adm, org, exp, g)["verificacion"]["estado"] == "no_se_pudo_leer", r.text)
    elegir(adm, org, exp, g, ine)
    FALLA["extraer"] = False
    r = c.post(f"/expedientes/{exp}/documentos/{g}/reproceso", json={"tenant": org}, headers=cab(adm))
    v = de(adm, org, exp, g)["verificacion"]
    rev("aunque se haya elegido dos veces antes de leerlo, al leerse queda por confirmar", r.json()["extraccion"]["estado"] == "extraido" and v["estado"] == "requiere_verificacion" and v["tipoAMano"]["pendiente"] is True, v)
    elegir(sofia, org, exp, g, ine)
    rev("confirmado después de leerlo: «Revisado»", de(adm, org, exp, g)["verificacion"]["estado"] == "verificado")
    c.post(f"/expedientes/{exp}/documentos/{g}/reproceso", json={"tenant": org}, headers=cab(adm))
    v = de(adm, org, exp, g)["verificacion"]
    rev("si se vuelve a leer, se vuelve a confirmar (como cualquier revisión)", v["estado"] == "requiere_verificacion" and v["tipoAMano"]["pendiente"] is True and v["tipoAMano"]["elegidoPorNombre"] == "Sofía Vega", v)

    titulo("7 · La comprobación del documento también corre al elegirlo a mano")
    hoja = subir(adm, org, exp, "hoja.pdf", clase=T)["documento"]["id"]
    j = elegir(adm, org, exp, hoja, ine).json()
    v = de(adm, org, exp, hoja)["verificacion"]["tipoAMano"]
    rev("una hoja con los datos: no le quita el tipo, y lo dice", j["extraccion"]["estado"] == "extraido" and v["motivo"] == "Parece una hoja que solo transcribe los datos de un «INE2», no el documento mismo.", v)
    rev("…el motivo no se confunde con «por qué quedó sin tipo»", de(adm, org, exp, hoja)["clasificacion"]["motivo"] is None and de(adm, org, exp, hoja)["clasificacion"]["porPersona"] is True, de(adm, org, exp, hoja)["clasificacion"])
    rev("…y sale en el historial", datos(adm, org, hoja)["historialRevision"][0]["motivo"] == v["motivo"], datos(adm, org, hoja)["historialRevision"])
    ajeno = subir(adm, org, exp, "recibo.pdf", clase=OTRA)["documento"]["id"]
    elegir(adm, org, exp, ajeno, ine)
    rev("otra cosa: «No parece un «INE2».»", de(adm, org, exp, ajeno)["verificacion"]["tipoAMano"]["motivo"] == "No parece un «INE2».", de(adm, org, exp, ajeno)["verificacion"])
    prueba = subir(adm, org, exp, "de-prueba.pdf", aviso="DOCUMENTO DE PRUEBA - SIN VALIDEZ OFICIAL")["documento"]["id"]
    j = elegir(adm, org, exp, prueba, ine).json()
    v = de(adm, org, exp, prueba)["verificacion"]
    rev("si el propio archivo dice que es una prueba: tampoco le quita el tipo, y lo dice", j["extraccion"]["estado"] == "extraido" and v["estado"] == "requiere_verificacion"
        and v["tipoAMano"]["motivo"] == "El propio archivo dice que es una muestra o una prueba, o que no tiene validez.", v)
    # La clasificación ya había dicho que era una hoja con los datos de un Pasaporte: al elegir ese tipo no se pregunta dos veces y se dice lo mismo.
    transcrita = subir(adm, org, exp, "ot.pdf", tipo=pas, clase=T)
    tr = transcrita["documento"]["id"]
    rev("al subirla se quedó sin tipo, con su motivo", transcrita["clasificacion"]["estado"] == "sin_tipo" and "«Pasaporte»" in transcrita["clasificacion"].get("motivo", ""), transcrita["clasificacion"])
    antes = dict(llamadas)
    elegir(adm, org, exp, tr, pas)
    v = de(adm, org, exp, tr)["verificacion"]["tipoAMano"]
    rev("elegirle ese tipo no repite la pregunta y conserva el motivo", llamadas["gemini"] == antes["gemini"] and v["pendiente"] is True and v["motivo"] == transcrita["clasificacion"]["motivo"], (v, llamadas))
    antes = dict(llamadas)
    elegir(adm, org, exp, tr, ine)
    v = de(adm, org, exp, tr)["verificacion"]["tipoAMano"]
    rev("elegirle OTRO tipo sí pregunta, con ese", llamadas["gemini"] == antes["gemini"] + 1 and "«INE2»" in v["motivo"], v)
    FALLA["gemini"] = True
    sin = subir(adm, org, exp, "sin-respuesta.pdf")["documento"]["id"]
    r = elegir(adm, org, exp, sin, ine)
    FALLA["gemini"] = False
    v = de(adm, org, exp, sin)["verificacion"]["tipoAMano"]
    rev("si no se puede comprobar, se elige igual y queda por revisar, sin motivo", r.status_code == 200 and v["pendiente"] is True and v["motivo"] is None, (r.text, v))

    titulo("8 · Por `/ia/extraer`, con y sin clasificación")

    def suelto(nombre: str) -> str:
        r = c.post("/bandeja/", files={"archivo": (nombre, archivo(), "application/pdf")}, data={"tenant": org}, headers=cab(adm))
        assert r.status_code == 201, r.text
        return r.json()["documentoId"]

    def clasificar_con_ia(doc: str, tipo: str | None) -> None:
        r = c.post("/ia/clasificar", params={"tenant": org, "documento": doc}, files={"archivo": ("a.pdf", archivo(tipo=tipo), "application/pdf")}, headers=cab(adm))
        assert r.status_code == 200, r.text

    def extraer_con_ia(doc: str, tipo: str, procesador: str) -> None:
        data = {"procesador": procesador, "version": "7", "documento": doc, "tipoDocumental": tipo, "tenant": org}
        r = c.post("/ia/extraer", files={"imagen": ("a.pdf", archivo(), "application/pdf")}, data=data, headers=cab(adm))
        assert r.status_code == 200, r.text

    s1, s2, s3 = suelto("s1.pdf"), suelto("s2.pdf"), suelto("s3.pdf")
    clasificar_con_ia(s1, pas)
    extraer_con_ia(s1, pas, "proc-pas")
    clasificar_con_ia(s2, pas)
    extraer_con_ia(s2, ine, "proc-ine")
    extraer_con_ia(s3, ine, "proc-ine")
    lista = {x["id"]: x["verificacion"] for x in c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm)).json()["documentos"]}
    rev("con el tipo que dijo el clasificador: nada", lista[s1]["estado"] == "sin_pendientes" and lista[s1]["tipoAMano"] is None, lista[s1])
    rev("con otro: «En duda», y dice quién lo pidió aunque no haya una elección anotada", lista[s2]["estado"] == "requiere_verificacion" and lista[s2]["tipoAMano"]["clasificador"]["tipoNombre"] == "Pasaporte"
        and bool(lista[s2]["tipoAMano"]["elegidoPor"]) and bool(lista[s2]["tipoAMano"]["elegidoEn"]), lista[s2])
    rev("sin ninguna clasificación: nada (no se sabe de dónde salió)", lista[s3]["estado"] == "sin_pendientes" and lista[s3]["tipoAMano"] is None, lista[s3])

    titulo("9 · Lo de antes no cambia de estado")
    viejo = subir(adm, org, exp, "viejo.pdf")["documento"]["id"]
    elegir(adm, org, exp, viejo, ine)
    con = base()
    k = con.cursor()
    k.execute("UPDATE r SET metadataJson = JSON_MODIFY(r.metadataJson, '$.tipoAMano', NULL) FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?", viejo)
    con.commit()
    rev("una extracción sin el sello sigue «Procesado»", de(adm, org, exp, viejo)["verificacion"]["estado"] == "sin_pendientes" and de(adm, org, exp, viejo)["verificacion"]["tipoAMano"] is None, de(adm, org, exp, viejo)["verificacion"])
    for raro in ('"x"', "0", "-3", "true", "[]"):
        k.execute(f"UPDATE r SET metadataJson = JSON_MODIFY(r.metadataJson, '$.tipoAMano', JSON_QUERY('{{\"a\":{raro}}}', '$')) FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?", viejo)
        con.commit()
        if de(adm, org, exp, viejo)["verificacion"]["estado"] != "sin_pendientes":
            rev(f"un sello que no se entiende ({raro}) no manda nada a revisión", False, raro)
            break
    else:
        rev("un sello que no se entiende no manda nada a revisión", True)

    titulo("10 · Las ejecuciones y los ejemplos candidatos")
    x = subir(adm, org, exp, "ejecutado.pdf")["documento"]["id"]
    elegir(adm, org, exp, x, ine)
    proceso = "proceso-" + uuid.uuid4().hex

    def cable(origen: str, salida: str, destino: str, entrada: str) -> dict:
        return {"id": f"cable-{origen}-{salida}-{destino}-{entrada}", "source": origen, "sourceHandle": salida, "target": destino, "targetHandle": entrada}

    dibujo = {
        "nombre": "Validar INE2", "descripcion": "",
        "nodos": [
            {"id": f"tipo-{ine}", "type": "tipo-documental", "position": {"x": 0, "y": 0}, "data": {"tipoId": ine}},
            {"id": "operador-1", "type": "operador", "position": {"x": 300, "y": 10}, "data": {"operador": "igual", "a": "", "b": ""}},
            {"id": "constante-1", "type": "constante", "position": {"x": 300, "y": 400}, "data": {"familia": "texto", "valor": "Laura Montes"}},
            {"id": "resultado-final", "type": "resultado-final", "position": {"x": 1000, "y": 0}, "data": {"si": "Cumple", "no": "No cumple", "sin": "Faltan datos"}},
        ],
        "aristas": [cable(f"tipo-{ine}", "Nombre", "operador-1", "a"), cable("constante-1", "valor", "operador-1", "b"), cable("operador-1", "resultado", "resultado-final", "a")],
    }
    r = c.put(f"/procesos/{proceso}", json={"tenant": org, "revision": 0, "datos": dibujo}, headers=cab(adm))
    rev("(se crea el proceso)", r.status_code == 200, r.text)
    prep = c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": exp, "proceso": proceso, "documento": x}, headers=cab(adm)).json()
    r = c.post("/ejecuciones/", headers=cab(adm), json={
        "tenant": org, "expedienteId": exp, "procesoId": proceso, "documentoId": x, "procesoRevision": prep["proceso"]["revision"],
        "resultado": {"caso": "si", "texto": "Cumple"}, "valoresFinales": [],
        "detalle": {
            "reglas": [{"id": "operador-1", "etiqueta": "Igual a #1", "estado": "pasa"}], "verificacion": {"documentoId": x},
            "evidencia": [{"documentoId": x, "campo": "Nombre", "valor": "Laura Montes", "confianza": 99.98}], "sinRevisar": [{"id": x, "nombre": "ejecutado.pdf"}],
        },
    })
    rev("(se guarda una ejecución que usó ese documento)", r.status_code in (200, 201), r.text)
    eid = r.json()["id"]

    def desactualizada() -> dict | None:
        return c.get(f"/ejecuciones/{eid}", params={"tenant": org}, headers=cab(adm)).json()["desactualizada"]

    rev("recién hecha no está desactualizada", desactualizada() is None, desactualizada())
    elegir(sofia, org, exp, x, ine)
    rev("confirmar el tipo NO la desactualiza: no cambió nada", desactualizada() is None and de(adm, org, exp, x)["verificacion"]["estado"] == "verificado", desactualizada())
    FALLA["extraer"] = True
    elegir(adm, org, exp, x, pas)
    FALLA["extraer"] = False
    rev("elegirle otro tipo sí, aunque todavía no se haya leído con él", (desactualizada() or {}).get("documentos", [{}])[0].get("cambio") == "clasificado", desactualizada())

    cand = subir(adm, org, exp, "candidato.pdf", leido=0.40)["documento"]["id"]
    elegir(adm, org, exp, cand, ine)

    def ejemplo() -> dict:
        r = c.get(f"/expedientes/documentos/{cand}/ejemplo-candidato", params={"tenant": org}, headers=cab(adm))
        assert r.status_code == 200, r.text
        return r.json()

    b1 = (ejemplo()["bloqueo"] or {})
    rev("ejemplo candidato: espera al campo y al tipo", b1.get("codigo") == "pendientes" and b1.get("mensaje") == "Todavía tiene 1 campo por revisar y falta confirmar que es «INE2» (el tipo se eligió a mano).", b1)
    accion(adm, org, cand, "confirmaciones", ruta="numero")
    b2 = (ejemplo()["bloqueo"] or {})
    rev("…luego solo al tipo", b2.get("mensaje") == "Todavía falta confirmar que es «INE2» (el tipo se eligió a mano).", b2)
    elegir(adm, org, exp, cand, ine)
    s = ejemplo()
    rev("…y confirmado, se puede registrar, como reclasificado", s["puede"] is True and s["resumen"]["reclasificado"] is True, s)

    titulo("11 · Si el tipo se borra")
    perdido = tipo_documental(adm, org, "Acta temporal", "proc-acta")
    p1 = subir(adm, org, exp, "p1.pdf")["documento"]["id"]
    elegir(adm, org, exp, p1, perdido)
    p2 = subir(adm, org, exp, "p2.pdf", tipo=perdido)["documento"]["id"]
    elegir(adm, org, exp, p2, ine)
    r = c.delete(f"/tipos-documentales/{perdido}", params={"tenant": org}, headers=cab(adm))
    rev("(se borra el tipo)", r.status_code in (200, 204), (r.status_code, r.text[:300]))
    v = de(adm, org, exp, p1)["verificacion"]
    rev("el que se leyó con él sigue «En duda», con quién lo eligió", v["estado"] == "requiere_verificacion" and v["tipoAMano"]["pendiente"] is True and v["tipoAMano"]["elegidoPorNombre"] == "Rita Alfa", v)
    rev("…no se puede confirmar (404), pero sí marcar como verificado", elegir(adm, org, exp, p1, perdido).status_code == 404 and accion(adm, org, p1, "verificacion").json()["estado"] == "verificado")
    v = de(adm, org, exp, p2)["verificacion"]["tipoAMano"]
    rev("y si el borrado es el que había dicho el clasificador, no se dice que no reconoció nada", v["clasificador"]["tipoNombre"] is None and v["clasificador"]["tipoBorrado"] is True, v)

    titulo("12 · La bitácora y las otras organizaciones")
    pasos = {a: [e for e in bitacora.eventos({a}) if e.get("documentoId") == da] for a in ("DOCUMENT_RECLASSIFIED", "DOCUMENT_TYPE_CONFIRMED")}
    rev("queda quién lo cambió y cada vez que alguien lo confirmó", len(pasos["DOCUMENT_RECLASSIFIED"]) == 1 and len(pasos["DOCUMENT_TYPE_CONFIRMED"]) == 2, {a: len(x) for a, x in pasos.items()})
    con_motivo = [e.get("motivo") for e in bitacora.eventos({"DOCUMENT_RECLASSIFIED"}) if e.get("documentoId") == hoja]
    rev("…y el motivo para dudar, si lo hubo", con_motivo == ["Parece una hoja que solo transcribe los datos de un «INE2», no el documento mismo."], con_motivo)
    rev("otra organización no lo ve", c.get(f"/expedientes/documentos/{da}/datos", params={"tenant": otra_org}, headers=cab(adm_b)).status_code == 404)
    rev("ni pidiéndolo con el tenant ajeno", c.get(f"/expedientes/documentos/{da}/datos", params={"tenant": org}, headers=cab(adm_b)).status_code == 403)

except Exception:  # noqa: BLE001 — una prueba que truena a la mitad no puede decir «Todo bien»
    fallos += 1
    traceback.print_exc()
finally:
    print(f"\n{'Todo bien' if fallos == 0 else f'{fallos} falla(s)'}.")
    sys.exit(1 if fallos else 0)

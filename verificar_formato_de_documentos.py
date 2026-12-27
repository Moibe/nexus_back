"""¿El documento tiene la forma de su tipo documental? Contra los ejemplos de referencia del tipo (NEX-677, 2026-12-25)

    .venv/Scripts/python verificar_formato_de_documentos.py
    .venv/Scripts/python verificar_formato_de_documentos.py --dejar     (deja vivo el contenedor para investigar)

Corre contra el SQL Server desechable de `pruebas_sql.py`; el clasificador, la extracción y Gemini son de mentiras: la comparación lee la marca `#FORMA=` de los
ejemplos y del documento. Que la pregunta de verdad distingue se midió aparte (está en `servicios/verificar_formato.py`).

Lo que se prueba, por criterio de la historia:

- CA-1: con ejemplos activos y el mismo formato, se procesa y queda «verificado», con su coincidencia y su umbral;
- CA-2: mismo contenido con otro formato: «En duda», no «Procesado», con el motivo (en qué es distinto), igual en el expediente, en «Archivos procesados», en el
  detalle y en la respuesta de la carga; se resuelve confirmando que sí es (o marcándolo como verificado), y «Reabrir» lo devuelve;
- CA-3: sin ejemplos, o con «Ejemplo documental» apagado: se procesa y dice que no se verificó, y por qué. No se gasta en preguntar;
- CA-4: el umbral se cambia con el tipo activo, aplica a lo que se carga después (lo de antes no se mueve) y queda registrado quién, cuándo, de cuánto a cuánto;

y además: con el tipo elegido a mano, un solo «sí es» resuelve las dos cosas; con campos en duda, cada cosa por su lado; con ejemplos activos no se hace la otra
comprobación («¿es una hoja que transcribe?»); si el servicio no contesta, tarda o falla, el documento se procesa igual; el TIFF; varios ejemplos (más de los
que caben en una pregunta, uno que no contesta, uno que ya no está en el almacén, uno de otra organización); el pipeline (`/ia/extraer`); lo leído antes de que esto
existiera; el apagador; el ejemplo candidato; y los permisos de siempre.
"""

import json
import os
import sys
import tempfile
import traceback
import uuid
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# ANTES de preparar la base: `pruebas_sql.preparar` apaga estas dos comprobaciones para las demás pruebas (con `setdefault`); aquí se necesitan encendidas.
os.environ["COMPROBAR_DOCUMENTO"] = "1"
os.environ["VERIFICAR_FORMATO"] = "1"

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-formato-prueba", 14404, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-formato-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import almacen, auth, comprobar_documento, gemini, ia, usuarios, verificar_formato  # noqa: E402
from servicios import auditoria as bitacora  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402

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
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
_n = 0


def archivo(**marcas) -> bytes:
    """Un archivo distinto cada vez, con marcas `#TIPO=`, `#CONF=`, `#LEIDO=`, `#CLASE=`, `#AVISO=` y `#FORMA=`."""
    global _n
    _n += 1
    return PDF + f"%{_n}\n".encode() + b"".join(f"#{k.upper()}={v}\n".encode() for k, v in marcas.items() if v is not None)


def ejemplo(tenant: str, forma: str, mime: str = "application/pdf", **mas) -> dict:
    guardado = almacen.guardar(tenant, archivo(forma=forma))
    return {"id": "ej-" + uuid.uuid4().hex, "nombre": f"ejemplo-{forma}.pdf", "tipo": "PDF", "mime": mime, "rutaRelativa": guardado["rutaRelativa"], **mas}


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, **mas) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    cambiar(bearer, tenant, tid, {"nombre": nombre, "descripcion": "", "estado": "activo", "procesadorId": procesador, "campos": CAMPOS, **mas}, 0)
    return tid


def guardar(bearer: str, tenant: str, tid: str, datos: dict, revision: int):
    return c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": revision, "datos": datos}, headers=cab(bearer))


def cambiar(bearer: str, tenant: str, tid: str, datos: dict, revision: int | None = None) -> dict:
    """Guarda el tipo como lo hace la pantalla: entero, con lo que cambia encima."""
    if revision is None:
        actual = next(t for t in c.get("/tipos-documentales/", params={"tenant": tenant}, headers=cab(bearer)).json()["tipos"] if t["id"] == tid)
        datos, revision = {**actual["datos"], **datos}, actual["revision"]
    r = guardar(bearer, tenant, tid, datos, revision)
    assert r.status_code == 200, r.text
    return r.json()


# ── El clasificador, la extracción y Gemini, de mentiras. Se cuentan las llamadas.
llamadas = {"extraer": 0, "clasificar": 0, "transcribe": 0, "letrero": 0, "formato": 0}
FALLA: dict[str, object] = {"extraer": False, "formato": None}
ultima: dict = {}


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
    marca = _marca(contenido, b"#TIPO=")
    return {"categoria": normalizar_nombre(marca) if marca else "otro", "confianza": float(_marca(contenido, b"#CONF=") or 97.5), "alternativas": []}


async def _transcribe_falso(contenido, mime, prompt, esquema, que, fallo, no_disponible, max_tokens=0):
    if "avisos" in esquema["properties"]:
        llamadas["letrero"] += 1
        texto = _marca(contenido, b"#AVISO=")
        return json.dumps({"avisos": [{"texto": texto, "clase": comprobar_documento.ES_MUESTRA}] if texto else []}, ensure_ascii=False), "STOP"
    llamadas["transcribe"] += 1
    return json.dumps({"clase": _marca(contenido, b"#CLASE=") or comprobar_documento.EL_DOCUMENTO}, ensure_ascii=False), "STOP"


def _respuesta(grado: str, plantilla: str, **otros) -> dict:
    return {"giro": "derecho", **{k: grado for k in verificar_formato.ASPECTOS}, "plantilla": plantilla, **otros}


async def _comparar_falso(partes, nombre):
    """Igual si algún ejemplo tiene la misma `#FORMA=`; «otra versión» si comparte la primera letra; si no, otra plantilla."""
    llamadas["formato"] += 1
    formas = [_marca(p[0], b"#FORMA=") for p in partes]
    ultima.update(formas=formas, nombre=nombre, mimes=[p[1] for p in partes])
    falla = FALLA["formato"]
    if callable(falla):
        falla(formas)
    if formas[-1] in formas[:-1]:
        return _respuesta("igual", verificar_formato.MISMA)
    if formas[-1][:1] in {f[:1] for f in formas[:-1]}:
        return _respuesta("parecido", verificar_formato.OTRA_VERSION)
    return _respuesta("distinto", verificar_formato.OTRA, rotulos="igual", diseno="parecido")


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]
ia.clasificar_documento = _clasificar_falso  # type: ignore[assignment]
comprobar_documento._preguntar = _transcribe_falso  # type: ignore[assignment]
_preguntar_de_verdad = verificar_formato.preguntar
verificar_formato.preguntar = _comparar_falso  # type: ignore[assignment]


def subir(bearer: str, tenant: str, exp: str, nombre: str = "doc.pdf", mime: str = "application/pdf", **marcas) -> dict:
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": (nombre, archivo(**marcas), mime)}, data={"tenant": tenant}, headers=cab(bearer))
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


def formato_de(bearer: str, tenant: str, exp: str, doc: str) -> dict | None:
    return de(bearer, tenant, exp, doc)["verificacion"]["formato"]


def registro(bearer: str, tenant: str, tid: str):
    return c.get(f"/tipos-documentales/{tid}/formato", params={"tenant": tenant}, headers=cab(bearer))


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra_org, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    sofia = persona(adm, "Sofía", "Vega", "sofia@ejemplo.com", "SUPERVISOR")
    ana = persona(adm, "Ana", "Lista", "ana@ejemplo.com", "ANALISTA")
    lector = persona(adm, "Leo", "Mira", "leo@ejemplo.com", "VIEWER")
    credencial = ejemplo(org, "credencial")
    ine = tipo_documental(adm, org, "INE", "proc-ine", ejemploDocumental=True, documentosEjemplo=[credencial], admiteVarios=True)
    sin = tipo_documental(adm, org, "Recibo", "proc-recibo", documentosEjemplo=[], ejemploDocumental=False)
    apagado = tipo_documental(adm, org, "Acta", "proc-acta", documentosEjemplo=[ejemplo(org, "acta")], ejemploDocumental=False)
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Formatos"}, headers=cab(adm)).json()["id"]
    rev("montaje: la comparación está encendida", verificar_formato.VERIFICAR_FORMATO is True)

    titulo("1 · CA-1: el formato coincide con los ejemplos")
    a = subir(ana, org, exp, "ine-buena.pdf", tipo=ine, forma="credencial")
    da = a["documento"]["id"]
    esperado = {"estado": "verificado", "causa": None, "coincidencia": 100, "umbral": 60, "ejemplos": 1, "distintos": []}
    rev("se procesa con ese tipo y la respuesta lo dice", a["clasificacion"]["tipo"]["id"] == ine and a["extraccion"]["estado"] == "extraido" and a["extraccion"]["formato"] == esperado, a)
    v = de(adm, org, exp, da)["verificacion"]
    rev("el documento queda «Procesado» y con el formato verificado", v["estado"] == "sin_pendientes" and {k: v["formato"][k] for k in esperado} == esperado and v["formato"]["pendiente"] is False, v)
    rev("no se cuela nada interno", set(v["formato"]) == {*esperado, "pendiente", "confirmadoEn", "confirmadoPor", "confirmadoPorNombre"}, v["formato"])
    rev("se comparó una vez, con el ejemplo primero y el documento al último", llamadas["formato"] == 1 and ultima["formas"] == ["credencial", "credencial"] and ultima["nombre"] == "INE", (llamadas, ultima))
    rev("con ejemplos activos ya no se pregunta si es una hoja que transcribe, solo si trae letreros", llamadas["transcribe"] == 0 and llamadas["letrero"] == 1, llamadas)

    titulo("2 · CA-2: los mismos campos con otro formato")
    h = subir(ana, org, exp, "hoja-con-datos.pdf", tipo=ine, forma="hoja", clase=comprobar_documento.TRANSCRIPCION)
    dh = h["documento"]["id"]
    f = h["extraccion"]["formato"]
    # rótulos igual (20) + diseño parecido (9) = 29, a la mitad y con «otra plantilla» = 14.5 → 14
    rev("la carga lo dice: distinto, con su coincidencia y en qué", f["estado"] == "distinto" and f["coincidencia"] == 14 and f["umbral"] == 60 and f["distintos"] == ["encabezado", "distribucion", "graficos"], f)
    d = de(adm, org, exp, dh)
    v = d["verificacion"]
    rev("conserva su tipo y sus datos, pero «En duda»: no «Procesado»", d["tipoDocumental"]["id"] == ine and v["estado"] == "requiere_verificacion" and v["pendientes"] == 0 and v["solicitados"] == 0, v)
    rev("el motivo va en `formato`, sin confirmar", v["formato"]["pendiente"] is True and v["formato"]["distintos"] == ["encabezado", "distribucion", "graficos"] and v["formato"]["confirmadoEn"] is None and v["tipoAMano"] is None, v)
    e = ver(adm, org, exp)["revision"]
    rev("el expediente queda «con dudas», con uno por revisar", e["estado"] == "con_dudas" and e["porRevisar"] == 1, e)
    lista = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm)).json()["documentos"]
    rev("«Archivos procesados» y el detalle dicen lo mismo", next(x for x in lista if x["id"] == dh)["verificacion"] == v and datos(adm, org, dh)["verificacion"] == v)

    titulo("3 · Alguien dice que sí es: confirmar, reabrir, marcar como verificado")
    rev("quien solo lee no lo confirma", elegir(lector, org, exp, dh, ine).status_code == 403 and formato_de(adm, org, exp, dh)["pendiente"] is True)
    antes = dict(llamadas)
    r = elegir(sofia, org, exp, dh, ine)
    rev("confirmar el tipo no vuelve a leer ni a comparar", r.status_code == 200 and r.json()["confirmado"] is True and llamadas == antes, (r.text, llamadas))
    v = de(adm, org, exp, dh)["verificacion"]
    rev("queda «Revisado» por quien lo confirmó, y sigue diciendo que el formato era distinto", v["estado"] == "verificado" and v["porCorrecciones"] is True and v["verificadoPorNombre"] == "Sofía Vega"
        and v["formato"]["estado"] == "distinto" and v["formato"]["pendiente"] is False and v["formato"]["confirmadoPorNombre"] == "Sofía Vega", v)
    rev("el historial lo cuenta", [(x["accion"], x["porNombre"]) for x in datos(adm, org, dh)["historialRevision"]] == [("tipo_confirmado", "Sofía Vega")], datos(adm, org, dh)["historialRevision"])
    r = accion(adm, org, dh, "reapertura")
    rev("«Reabrir» lo devuelve a «En duda» por su formato", r.status_code == 200 and r.json()["estado"] == "requiere_verificacion" and r.json()["formato"]["pendiente"] is True, r.text)
    r = accion(adm, org, dh, "verificacion")
    rev("«Marcar como verificado» también lo resuelve, y cuenta como pedida", r.status_code == 200 and r.json()["estado"] == "verificado" and r.json()["porCorrecciones"] is False, r.text)
    r = c.post(f"/expedientes/{exp}/documentos/{dh}/reproceso", json={"tenant": org}, headers=cab(adm))
    v = de(adm, org, exp, dh)["verificacion"]
    rev("volver a procesarlo lo compara otra vez y pide revisión otra vez", r.status_code == 200 and r.json()["extraccion"]["formato"]["estado"] == "distinto" and v["estado"] == "requiere_verificacion" and v["formato"]["pendiente"] is True, (r.text, v))
    dos = subir(adm, org, exp, "hoja-dudosa.pdf", tipo=ine, forma="hoja", leido=0.40)["documento"]["id"]
    v = de(adm, org, exp, dos)["verificacion"]
    rev("con un campo en duda además: cuenta uno y, aparte, el formato", v["pendientes"] == 1 and v["confianzaBaja"] == 1 and v["formato"]["pendiente"] is True, v)
    elegir(adm, org, exp, dos, ine)
    v = de(adm, org, exp, dos)["verificacion"]
    rev("confirmar el tipo no resuelve el campo", v["estado"] == "requiere_verificacion" and v["pendientes"] == 1 and v["formato"]["pendiente"] is False, v)
    accion(sofia, org, dos, "confirmaciones", ruta="numero")
    rev("…y al resolver el campo queda «Revisado»", de(adm, org, exp, dos)["verificacion"]["estado"] == "verificado" and de(adm, org, exp, dos)["verificacion"]["verificadoPorNombre"] == "Sofía Vega")

    titulo("4 · Con el tipo elegido a mano (NEX-676)")
    m = subir(adm, org, exp, "a-mano.pdf", forma="hoja")["documento"]["id"]
    r = elegir(adm, org, exp, m, ine)
    v = de(adm, org, exp, m)["verificacion"]
    rev("pide confirmar por las dos cosas", r.json()["extraccion"]["formato"]["estado"] == "distinto" and v["estado"] == "requiere_verificacion" and v["tipoAMano"]["pendiente"] is True and v["formato"]["pendiente"] is True, v)
    elegir(sofia, org, exp, m, ine)
    v = de(adm, org, exp, m)["verificacion"]
    rev("un solo «sí es» resuelve las dos", v["estado"] == "verificado" and v["tipoAMano"]["pendiente"] is False and v["formato"]["pendiente"] is False and v["formato"]["confirmadoPorNombre"] == "Sofía Vega", v)
    m = subir(adm, org, exp, "a-mano-bueno.pdf", forma="credencial")["documento"]["id"]
    elegir(adm, org, exp, m, ine)
    v = de(adm, org, exp, m)["verificacion"]
    rev("si el formato coincide, eso no quita que lo eligió una persona", v["estado"] == "requiere_verificacion" and v["tipoAMano"]["pendiente"] is True and v["formato"]["estado"] == "verificado", v)

    titulo("5 · CA-3: sin ejemplos de referencia activos")
    antes = dict(llamadas)
    s = subir(ana, org, exp, "recibo.pdf", tipo=sin, forma="recibo")
    v = de(adm, org, exp, s["documento"]["id"])["verificacion"]
    rev("sin ejemplos: se procesa y dice que no se verificó", s["extraccion"]["estado"] == "extraido" and v["estado"] == "sin_pendientes" and v["formato"]["estado"] == "sin_verificar" and v["formato"]["causa"] == "sin_ejemplos"
        and v["formato"]["coincidencia"] is None and v["formato"]["pendiente"] is False, v)
    s = subir(ana, org, exp, "acta.pdf", tipo=apagado, forma="otra")
    v = de(adm, org, exp, s["documento"]["id"])["verificacion"]
    rev("con ejemplos pero «Ejemplo documental» apagado: lo mismo, con su causa", v["estado"] == "sin_pendientes" and v["formato"]["causa"] == "ejemplos_apagados" and v["formato"]["ejemplos"] == 1, v)
    rev("no se gastó en comparar, y sí se preguntó si era una hoja que transcribe", llamadas["formato"] == antes["formato"] and llamadas["transcribe"] == antes["transcribe"] + 2, llamadas)
    s = subir(ana, org, exp, "hoja-de-recibo.pdf", tipo=sin, clase=comprobar_documento.TRANSCRIPCION)
    rev("una hoja con los datos de un tipo sin ejemplos sigue quedando sin tipo", s["clasificacion"]["estado"] == "sin_tipo" and "transcribe" in s["clasificacion"]["motivo"], s)

    # Un ejemplar de muestra tiene el formato del documento: la comparación no lo detiene, lo que dice el propio archivo sí.
    aparte = c.post("/expedientes/", json={"tenant": org, "nombre": "Muestras"}, headers=cab(adm)).json()["id"]
    antes = dict(llamadas)
    s = subir(ana, org, aparte, "ine-muestra.pdf", tipo=ine, forma="credencial", aviso="MUESTRA")
    rev("con ejemplos activos y el mismo formato, si dice que es una muestra queda sin tipo, sin leer ni comparar", s["clasificacion"]["estado"] == "sin_tipo"
        and s["clasificacion"]["motivo"] == "El propio archivo dice que es una muestra o una prueba, o que no tiene validez." and s["extraccion"]["estado"] == "sin_tipo"
        and llamadas["extraer"] == antes["extraer"] and llamadas["formato"] == antes["formato"] and llamadas["transcribe"] == antes["transcribe"], (s, llamadas))

    titulo("6 · CA-4: el umbral")
    r = registro(adm, org, ine)
    rev("de fábrica es 60, está activo y nadie lo ha cambiado", r.status_code == 200 and r.json() == {"umbral": 60, "umbralDeFabrica": 60, "activos": True, "ejemplos": 1, "comparables": 1, "cambios": []}, r.text)
    v1 = subir(ana, org, exp, "version-vieja.pdf", tipo=ine, forma="c-edicion-anterior")
    rev("otra versión del documento (60 de coincidencia) pasa con 60", v1["extraccion"]["formato"]["estado"] == "verificado" and v1["extraccion"]["formato"]["coincidencia"] == 60, v1["extraccion"])
    cambiar(sofia, org, ine, {"umbralFormato": 85})
    v2 = subir(ana, org, exp, "version-vieja-2.pdf", tipo=ine, forma="c-edicion-anterior")
    rev("con el umbral en 85 (y el tipo activo), la siguiente carga queda «En duda»", v2["extraccion"]["formato"]["estado"] == "distinto" and v2["extraccion"]["formato"]["umbral"] == 85
        and de(adm, org, exp, v2["documento"]["id"])["verificacion"]["estado"] == "requiere_verificacion", v2["extraccion"])
    v = de(adm, org, exp, v1["documento"]["id"])["verificacion"]
    rev("la de antes no se mueve: guarda con qué umbral se comparó", v["estado"] == "sin_pendientes" and v["formato"]["estado"] == "verificado" and v["formato"]["umbral"] == 60, v)
    x = registro(adm, org, ine).json()
    rev("el cambio queda registrado: quién, cuándo, de cuánto a cuánto", x["umbral"] == 85 and len(x["cambios"]) == 1 and {k: x["cambios"][0][k] for k in ("que", "de", "a", "porNombre")} == {"que": "umbral", "de": 60, "a": 85, "porNombre": "Sofía Vega"}
        and bool(x["cambios"][0]["en"]), x)
    cambiar(adm, org, ine, {"orden": 3})
    rev("guardar otra cosa no anota nada", len(registro(adm, org, ine).json()["cambios"]) == 1)
    cambiar(adm, org, ine, {"ejemploDocumental": False})
    x = registro(adm, org, ine).json()
    rev("apagar «Ejemplo documental» también se registra", x["activos"] is False and [(k["que"], k["de"], k["a"], k["porNombre"]) for k in x["cambios"]] == [("activos", True, False, "Rita Alfa"), ("umbral", 60, 85, "Sofía Vega")], x)
    cambiar(adm, org, ine, {"ejemploDocumental": True, "umbralFormato": 60})
    rev("volver a 60 es otro cambio", [(k["que"], k["a"]) for k in registro(adm, org, ine).json()["cambios"]][:2] in ([("activos", True), ("umbral", 60)], [("umbral", 60), ("activos", True)]), registro(adm, org, ine).json())
    actual = next(t for t in c.get("/tipos-documentales/", params={"tenant": org}, headers=cab(adm)).json()["tipos"] if t["id"] == ine)
    malos = [0, 101, -5, 60.5, "60", True, []]
    rev("un umbral que no es un entero de 1 a 100: 400, y no se guarda", all(guardar(adm, org, ine, {**actual["datos"], "umbralFormato": m}, actual["revision"]).status_code == 400 for m in malos)
        and registro(adm, org, ine).json()["umbral"] == 60)
    rev("el registro lo ve quien puede editar tipos: el analista y quien solo lee, no", registro(sofia, org, ine).status_code == 200 and registro(ana, org, ine).status_code == 403 and registro(lector, org, ine).status_code == 403)
    rev("ni otra organización, ni un tipo que no existe", registro(adm_b, org, ine).status_code == 403 and registro(adm_b, otra_org, ine).status_code == 404 and registro(adm, org, "tipo-" + "0" * 32).status_code == 404)

    titulo("7 · Si no se puede comparar, el documento se procesa igual")

    def no_contesta(_):
        raise verificar_formato._SinRespuesta("HTTP 503")

    def truena(_):
        raise RuntimeError("algo inesperado")

    for nombre, falla in (("el servicio no contesta", no_contesta), ("una falla inesperada", truena)):
        FALLA["formato"] = falla
        s = subir(ana, org, exp, "sin-servicio.pdf", tipo=ine, forma="hoja")
        FALLA["formato"] = None
        v = de(adm, org, exp, s["documento"]["id"])["verificacion"]
        rev(f"{nombre}: se lee y dice «sin verificar», sin quedar en duda", s["extraccion"]["estado"] == "extraido" and v["estado"] == "sin_pendientes" and v["formato"]["estado"] == "sin_verificar" and v["formato"]["causa"] == "no_disponible", v)
    r = c.post(f"/expedientes/{exp}/documentos/{s['documento']['id']}/reproceso", json={"tenant": org}, headers=cab(adm))
    rev("«Volver a procesar» lo compara", r.json()["extraccion"]["formato"]["estado"] == "distinto", r.text)
    antes = dict(llamadas)
    s = subir(ana, org, exp, "escaneo.tiff", mime="image/tiff", tipo=ine, forma="credencial")
    rev("un TIFF no se puede comparar y lo dice", s["extraccion"]["formato"]["causa"] == "no_comparable" and llamadas["formato"] == antes["formato"], s["extraccion"])
    FALLA["extraer"] = True
    s = subir(ana, org, exp, "sin-leer.pdf", tipo=ine, forma="credencial")
    FALLA["extraer"] = False
    v = de(adm, org, exp, s["documento"]["id"])["verificacion"]
    rev("si lo que falla es la lectura, no se dice nada del formato", s["extraccion"]["estado"] == "error" and v["estado"] == "no_se_pudo_leer" and v["formato"] is None, v)

    titulo("8 · Varios ejemplos")
    ajeno = {**ejemplo(otra_org, "ajena")}
    perdido = {**ejemplo(org, "perdida")}
    (RAIZ / perdido["rutaRelativa"]).unlink()
    tif = ejemplo(org, "tif", mime="image/tiff")
    muchos = tipo_documental(adm, org, "Comprobante", "proc-dom", ejemploDocumental=True, documentosEjemplo=[*(ejemplo(org, f"emisor{i}") for i in range(10)), ajeno, perdido, tif])
    antes = dict(llamadas)
    s = subir(ana, org, exp, "emisor9.pdf", tipo=muchos, forma="emisor9")
    rev("basta parecerse a uno, aunque esté en la segunda pregunta", s["extraccion"]["formato"]["estado"] == "verificado" and s["extraccion"]["formato"]["coincidencia"] == 100 and llamadas["formato"] == antes["formato"] + 2, (s["extraccion"], llamadas))
    rev("el que ya no está en el almacén se salta; el de otra organización y el TIFF no cuentan", s["extraccion"]["formato"]["ejemplos"] == 10 and registro(adm, org, muchos).json()["comparables"] == 11 and registro(adm, org, muchos).json()["ejemplos"] == 13, s["extraccion"])
    rev("ninguno se le parece: distinto", subir(ana, org, exp, "x.pdf", tipo=muchos, forma="xx")["extraccion"]["formato"]["estado"] == "distinto")

    def falla_la_primera(formas):
        if "emisor0" in formas:
            raise verificar_formato._SinRespuesta("HTTP 429")

    FALLA["formato"] = falla_la_primera
    s1 = subir(ana, org, exp, "emisor9b.pdf", tipo=muchos, forma="emisor9")["extraccion"]["formato"]
    s2 = subir(ana, org, exp, "emisor1.pdf", tipo=muchos, forma="xx")["extraccion"]["formato"]
    FALLA["formato"] = None
    rev("una pregunta sin respuesta: si otra coincide, vale; si no, no se afirma que sea distinto", s1["estado"] == "verificado" and s2["estado"] == "sin_verificar" and s2["causa"] == "no_disponible", (s1, s2))
    solo_ajeno = tipo_documental(adm, org, "Solo ajeno", "proc-aj", ejemploDocumental=True, documentosEjemplo=[ajeno])
    rev("un tipo que solo apunta al archivo de otra organización: sin ejemplos", subir(ana, org, exp, "aj.pdf", tipo=solo_ajeno, forma="ajena")["extraccion"]["formato"]["causa"] == "sin_ejemplos" and registro(adm, org, solo_ajeno).json()["activos"] is False)

    titulo("9 · El pipeline de las bandejas")
    r = c.post("/bandeja/", files={"archivo": ("bandeja.pdf", archivo(tipo=ine, forma="hoja"), "application/pdf")}, data={"tenant": org}, headers=cab(ana))
    assert r.status_code == 201, r.text
    db = r.json()["documentoId"]
    cuerpo = archivo(tipo=ine, forma="hoja")
    c.post("/ia/clasificar", params={"tenant": org, "documento": db}, files={"archivo": ("bandeja.pdf", cuerpo, "application/pdf")}, headers=cab(ana))
    r = c.post("/ia/extraer", files={"imagen": ("bandeja.pdf", cuerpo, "application/pdf")}, data={"procesador": "proc-ine", "version": "7", "documento": db, "tipoDocumental": ine, "tenant": org}, headers=cab(ana))
    rev("la extracción dice cómo salió el formato", r.status_code == 200 and r.json()["_metadata"]["formato"]["estado"] == "distinto" and r.json()["_metadata"]["guardado"] is True, r.text[:600])
    v = next(x for x in c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm)).json()["documentos"] if x["id"] == db)["verificacion"]
    rev("y en «Archivos procesados» queda «En duda»", v["estado"] == "requiere_verificacion" and v["formato"]["pendiente"] is True, v)
    antes = dict(llamadas)
    r = c.post("/ia/extraer", files={"imagen": ("suelto.pdf", cuerpo, "application/pdf")}, data={"procesador": "proc-ine"}, headers=cab())
    rev("extraer sin guardar no compara nada", r.status_code == 200 and "formato" not in r.json()["_metadata"] and llamadas["formato"] == antes["formato"], r.text[:400])

    titulo("10 · Lo de antes, el apagador y el ejemplo candidato")
    con = base()
    con.cursor().execute(
        "UPDATE r SET metadataJson = JSON_MODIFY(r.metadataJson, '$.formato', NULL) FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?", db)
    con.commit()
    v = next(x for x in c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm)).json()["documentos"] if x["id"] == db)["verificacion"]
    rev("lo leído antes de que esto existiera no dice nada ni pide nada", v["estado"] == "sin_pendientes" and v["formato"] is None, v)
    verificar_formato.VERIFICAR_FORMATO = False
    antes = dict(llamadas)
    s = subir(ana, org, exp, "apagado.pdf", tipo=ine, forma="hoja")
    rev("apagado en el servidor: ni se compara ni se sella, y vuelve la otra comprobación", "formato" not in s["extraccion"] and de(adm, org, exp, s["documento"]["id"])["verificacion"]["formato"] is None
        and llamadas["formato"] == antes["formato"] and llamadas["transcribe"] == antes["transcribe"] + 1, (s, llamadas))
    verificar_formato.VERIFICAR_FORMATO = True
    cand = subir(adm, org, exp, "candidato.pdf", tipo=ine, forma="hoja")["documento"]["id"]
    b = c.get(f"/expedientes/documentos/{cand}/ejemplo-candidato", params={"tenant": org}, headers=cab(adm)).json()
    rev("no se vuelve ejemplo hasta que alguien confirme que sí es", (b.get("bloqueo") or {}).get("mensaje") == "Todavía falta confirmar que es «INE» (su formato no coincide con los ejemplos).", b)
    elegir(adm, org, exp, cand, ine)
    b = c.get(f"/expedientes/documentos/{cand}/ejemplo-candidato", params={"tenant": org}, headers=cab(adm)).json()
    rev("…y ya confirmado, sí se puede", not b.get("bloqueo"), b)

    titulo("11 · La pregunta, contra un Gemini de mentiras")
    verificar_formato.preguntar = _preguntar_de_verdad  # type: ignore[assignment]
    verificar_formato.DOCAI_PROJECT_ID = "proyecto"
    verificar_formato._token = lambda: "token"
    verificar_formato.PAUSAS_REINTENTO_S = (0.01, 0.01)
    vistas: list[dict] = []
    contesta: list[tuple[int, object] | Exception] = []
    esperas: list[float] = []

    async def _llamar_falso(url, headers, cuerpo, timeout):
        vistas.append(cuerpo)
        esperas.append(timeout)
        r = contesta.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    gemini._llamar = _llamar_falso  # type: ignore[assignment]
    bien = lambda d: (200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(d, ensure_ascii=False)}]}}]})  # noqa: E731
    igual = _respuesta("igual", verificar_formato.MISMA)

    def comparar(*respuestas) -> dict:
        contesta[:] = respuestas
        vistas.clear()
        return subir(ana, org, exp, "g.pdf", tipo=ine, forma="credencial")["extraccion"]["formato"]

    f = comparar(bien(igual))
    partes = vistas[0]["contents"][0]["parts"]
    rev("cada archivo va con su rótulo antes, y la pregunta al final", f["estado"] == "verificado" and ["inlineData" in p for p in partes] == [False, True, False, True, False]
        and "«INE»" in partes[0]["text"] and "EJEMPLO DE REFERENCIA" in partes[0]["text"] and "DOCUMENTO NUEVO" in partes[2]["text"] and "SOLO EL FORMATO" in partes[4]["text"], f)
    orden = vistas[0]["generationConfig"]["responseSchema"]["propertyOrdering"]
    rev("…pide primero qué es cada uno, luego el giro, y la plantilla al último", orden[:3] == ["ejemplo_es", "nuevo_es", "giro"] and orden[-1] == "plantilla", orden)
    varios = verificar_formato._partes([(b"a", "image/png"), (b"b", "image/png"), (b"c", "image/png")], "INE «falsa»")
    rev("con varios ejemplos los numera, y el nombre del tipo no puede cerrar sus comillas", ["inlineData" in p for p in varios] == [False, False, True, False, True, False, True, False]
        and varios[1]["text"] == "EJEMPLO 1:" and varios[3]["text"] == "EJEMPLO 2:" and "«INE falsa»" in varios[0]["text"], [p.get("text", "")[:60] for p in varios])
    f = comparar(bien({**igual, "ejemplo_es": "tarjeta de LAURA MONTES", "nuevo_es": "tarjeta de LAURA MONTES"}))
    rev("lo que el modelo dice que es cada uno no se guarda ni sale", f["estado"] == "verificado" and "LAURA" not in json.dumps(f) and set(f) == {"estado", "causa", "coincidencia", "umbral", "ejemplos", "distintos"}, f)
    rev("si Google pide esperar, lo intenta otras dos veces", comparar((429, {}), (429, {}), bien(igual))["estado"] == "verificado" and len(vistas) == 3, vistas and len(vistas))
    rev("…y si lo sigue pidiendo, queda sin verificar", comparar((429, {}), (429, {}), (429, {}))["causa"] == "no_disponible" and len(vistas) == 3)
    rev("si no contesta a tiempo, lo intenta otra vez", comparar(httpx.ReadTimeout("sin respuesta"), bien(igual))["estado"] == "verificado" and len(vistas) == 2, len(vistas))
    rev("…y si no contesta ninguna vez, queda sin verificar", comparar(*[httpx.ConnectError("sin red")] * 3)["causa"] == "no_disponible" and len(vistas) == 3, len(vistas))
    rev("ningún intento se come toda la espera", 0 < max(esperas) <= verificar_formato.ESPERA_S / 2, esperas)
    rev("un error, una respuesta que no es JSON o con algo que no se pidió: sin verificar", all(comparar(x)["causa"] == "no_disponible" for x in (
        (500, {"error": {"message": "secreto de Google"}}), (200, {"candidates": [{"content": {"parts": [{"text": "no es json"}]}}]}), bien({**igual, "diseno": "quién sabe"}), bien({"plantilla": "misma plantilla"}))))
    rev("nada de lo que se guarda nombra al proveedor", not any(p in json.dumps([f, ver(adm, org, exp)], ensure_ascii=False).lower() for p in ("gemini", "google", "document ai")))
    rev("la cuenta: otra plantilla nunca pasa de 50; la misma nunca baja de 50", verificar_formato.coincidencia_de(_respuesta("igual", verificar_formato.OTRA)) == (50, [])
        and verificar_formato.coincidencia_de(_respuesta("distinto", verificar_formato.MISMA))[0] == 50 and sum(p for p, _ in verificar_formato.ASPECTOS.values()) == 100)
    acciones = {e["accion"] for e in bitacora.eventos({"DOCUMENT_TYPE_FORMAT_THRESHOLD_CHANGED", "DOCUMENT_TYPE_EXAMPLES_SWITCHED"})}
    rev("los cambios están en la bitácora", acciones == {"DOCUMENT_TYPE_FORMAT_THRESHOLD_CHANGED", "DOCUMENT_TYPE_EXAMPLES_SWITCHED"}, acciones)

except Exception:  # noqa: BLE001 — una prueba que truena a la mitad no puede decir «Todo bien»
    fallos += 1
    traceback.print_exc()
finally:
    print(f"\n{'Todo bien' if fallos == 0 else f'{fallos} falla(s)'}.")
    sys.exit(1 if fallos else 0)

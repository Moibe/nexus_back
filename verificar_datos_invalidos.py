"""¿Un dato que no puede ser manda el documento a revisión, aunque se haya leído al 100 %? (NEX-675, 2026-12-23)

    .venv/Scripts/python verificar_datos_invalidos.py

El caso de QA (QA-ADV-02): una hoja con rótulos de factura y datos de relleno se clasificó sola como «Factura» y se leyó al 100 %: folio fiscal
`00000000-0000-0000-0000-000000000000`, RFC del emisor `XXX000000XX0`, fecha `00/00/0000` y un total de 9,999.00 con subtotal de 1,000.00 e impuestos
de 160.00. Quedó como un documento bueno. Las reglas están probadas una por una en `verificar_validaciones.py` (pura); aquí, de punta a punta contra el
SQL Server desechable de `pruebas_sql.py`, con la lectura del documento de mentiras:

- ese documento queda «En duda» con sus campos pidiendo revisión por `dato_invalido`, cada uno con su `alerta` (qué regla y por qué, citando el valor),
  y su confianza de lectura sigue diciendo 100 %; una factura con datos posibles y que cuadra no pide nada;
- un dato imposible leído además con poca confianza dice `dato_invalido` (es más preciso), y la cuenta por motivo lo separa de la confianza baja;
- «Está bien» también vale para un dato imposible (lo resuelve, pero la alerta sigue: el valor sigue siendo imposible); corregirlo a un valor posible
  lo resuelve y quita la alerta;
- el total se juzga con los valores de HOY: corregido el subtotal mal leído, el total deja de pedir revisión (y ya no se le puede dar «Está bien»);
- resuelto todo, el documento queda «Revisado»; «Reabrir» lo devuelve a «En duda» con lo que la extracción leyó mal, y la alerta cita lo leído;
- corregir un dato bueno a uno imposible no lo manda a revisión (lo escribió una persona), pero el dato lleva su alerta;
- `validacion: ninguna` en el campo la apaga y `validacion: rfc` la pone donde el nombre no lo dice; cambiarlo en el tipo aplica a lo ya extraído;
- también en los subcampos de un grupo («Socios.RFC»);
- la ejecución de un proceso ve el punto «en duda» mientras nadie lo revise;
- lo que se extrajo ANTES de que existieran estas reglas no se juzga (no cambia de estado el día que se despliegan): cada extracción nueva lleva un
  sello en su `metadataJson`, y solo a las selladas se les aplican; «Volver a procesar» un documento viejo lo trae;
- la CURP y la clave de elector de la INE del otro reporte (NEX-676); el dígito verificador de la CURP solo se exige si se le pone al campo.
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

BASE = pruebas_sql.preparar("nexus-datos-invalidos-prueba", 14402)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-datos-invalidos-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auth, datos_extraidos, ejecuciones, ia, usuarios  # noqa: E402

fallos = 0
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def rev(descripcion: str, ok: bool, extra: object = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + str(extra)[:600] if extra != '' and not ok else ''}")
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


def tipo_documental(bearer: str, tenant: str, nombre: str, procesador: str, campos: list) -> str:
    tid = "tipo-" + uuid.uuid4().hex
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": {"nombre": nombre, "descripcion": "", "estado": "activo", "procesadorId": procesador, "campos": campos}},
              headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def entidad(tipo: str, texto: str, confianza: float = 1.0) -> dict:
    return {"type": tipo, "mentionText": texto, "confidence": confianza, "pageAnchor": {"pageRefs": [{"page": 0}]}}


def lectura(*entidades: dict) -> dict:
    return {"document": {"text": "", "pages": [{}], "entities": list(entidades)}}


def suelto() -> dict:
    return {"obligatorio": False, "multiple": False}


# Como la «Factura» de la organización de QA: los RFC, el folio y las fechas son TEXTO, y todos los campos piden 50 % de confianza.
CAMPOS_FACTURA = [
    {"nombre": n, "tipoDato": t, "umbralConfianza": "50"}
    for n, t in [("Folio fiscal", "texto"), ("Fecha emisión", "texto"), ("Emisor nombre", "texto"), ("Emisor RFC", "texto"), ("Receptor RFC", "texto"), ("Subtotal", "moneda"),
                 ("Descuento total", "moneda"), ("Impuestos trasladados", "numero"), ("Impuestos retenidos", "numero"), ("Total", "moneda")]
]
LLAVES_FACTURA = ["folio_fiscal", "fecha_emision", "emisor_nombre", "emisor_rfc", "receptor_rfc", "subtotal", "descuento_total", "impuestos_trasladados", "impuestos_retenidos", "total"]
ESTRUCTURAS = {
    "proc-factura": {k: suelto() for k in LLAVES_FACTURA},
    "proc-libre": {"emisor_rfc": suelto(), "identificador": suelto()},
    "proc-acta": {"denominacion": suelto(), "socios": {"obligatorio": False, "multiple": True, "hijos": {"nombre": suelto(), "rfc": suelto()}}},
    "proc-ine": {"curp": suelto(), "curp_del_titular": suelto(), "clave_de_elector": suelto()},
}


def factura(**valores: str | tuple[str, float]) -> dict:
    """La lectura de una factura: cada campo con su texto al 100 %, o `(texto, confianza)`."""
    return lectura(*(entidad(k, v[0], v[1]) if isinstance(v, tuple) else entidad(k, v) for k, v in valores.items()))


# La del reporte: todo leído al 100 %.
FALSA = factura(folio_fiscal="00000000-0000-0000-0000-000000000000", fecha_emision="00/00/0000", emisor_nombre="EMPRESA FICTICIA SA DE CV", emisor_rfc="XXX000000XX0",
                receptor_rfc="XAXX010101000", subtotal="$1,000.00", impuestos_trasladados="160.00", total="$9,999.00")
BUENA = factura(folio_fiscal="A1B2C3D4-E5F6-4789-8ABC-DEF012345678", fecha_emision="15/03/2026", emisor_nombre="COMERCIALIZADORA DEL CENTRO SA DE CV", emisor_rfc="CCE010101AB1",
                receptor_rfc="XAXX010101000", subtotal="$1,000.00", impuestos_trasladados="160.00", total="$1,160.00")
respuestas: dict[str, dict] = {}


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    return respuestas[procesador_id]


async def _estructura_falsa(procesador_id):
    return ESTRUCTURAS[procesador_id]


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]


def extraer(bearer, tenant, doc, tipo, procesador, respuesta):
    respuestas[procesador] = respuesta
    data = {"procesador": procesador, "version": "7", "documento": doc, "tipoDocumental": tipo, "tenant": tenant}
    r = c.post("/ia/extraer", files={"imagen": ("a.pdf", PDF, "application/pdf")}, data=data, headers=cab(bearer))
    assert r.status_code == 200, r.text


def verificacion(bearer, tenant, exp) -> dict:
    r = c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return {d["id"]: d["verificacion"] for d in r.json()["documentos"]}


def datos(bearer, tenant, doc) -> dict:
    r = c.get(f"/expedientes/documentos/{doc}/datos", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def campos_de(bearer, tenant, doc) -> dict:
    return {x["ruta"]: x for x in datos(bearer, tenant, doc)["campos"]}


def corregir(bearer, tenant, doc, ruta, valor):
    r = c.post(f"/expedientes/documentos/{doc}/datos/correcciones", json={"tenant": tenant, "ruta": ruta, "valor": valor}, headers=cab(bearer))
    assert r.status_code == 201, r.text


def confirmar(bearer, tenant, doc, ruta):
    return c.post(f"/expedientes/documentos/{doc}/datos/confirmaciones", json={"tenant": tenant, "ruta": ruta}, headers=cab(bearer))


def reabrir(bearer, tenant, doc):
    return c.post(f"/expedientes/documentos/{doc}/datos/reapertura", json={"tenant": tenant}, headers=cab(bearer))


try:
    titulo("0 · Montaje")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    t_factura = tipo_documental(adm, org, "Factura", "proc-factura", CAMPOS_FACTURA)
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Tutifruti"}, headers=cab(adm)).json()["id"]

    def nuevo(n: int, respuesta: dict, tipo: str = "", procesador: str = "proc-factura") -> str:
        doc = subir(adm, org, n)
        c.put(f"/expedientes/{exp}/documentos/{doc}", params={"tenant": org}, headers=cab(adm))
        extraer(adm, org, doc, tipo or t_factura, procesador, respuesta)
        return doc

    d_falsa = nuevo(1, FALSA)
    d_buena = nuevo(2, BUENA)
    rev("montaje listo", True)

    titulo("1 · La factura del reporte: leída al 100 %, y en duda")
    v = verificacion(adm, org, exp)
    f = v[d_falsa]
    rev("queda «En duda» con 4 campos por revisar, los 4 por dato imposible", f["estado"] == "requiere_verificacion" and f["pendientes"] == 4 and f["solicitados"] == 4
        and f["datoInvalido"] == 4 and f["sinValor"] == 0 and f["confianzaBaja"] == 0, f)
    rev("la factura con datos posibles y que cuadra no pide nada", v[d_buena]["estado"] == "sin_pendientes" and v[d_buena]["pendientes"] == 0 and v[d_buena]["datoInvalido"] == 0, v[d_buena])
    D = datos(adm, org, d_falsa)
    k = {x["ruta"]: x for x in D["campos"]}
    imposibles = {"folio_fiscal": "folio_fiscal", "fecha_emision": "fecha", "emisor_rfc": "rfc", "total": "total"}
    rev("cada uno dice `dato_invalido` y trae su alerta con la regla", all(k[r]["pideRevision"] == "dato_invalido" and (k[r]["alerta"] or {}).get("regla") == regla for r, regla in imposibles.items()),
        {r: (k[r]["pideRevision"], k[r]["alerta"]) for r in imposibles})
    rev("la alerta cita el valor y dice por qué", "«00000000-0000-0000-0000-000000000000» son puros ceros" in k["folio_fiscal"]["alerta"]["detalle"]
        and "«00/00/0000» no existe en el calendario" in k["fecha_emision"]["alerta"]["detalle"] and "«XXX000000XX0» lleva dentro una fecha que no existe" in k["emisor_rfc"]["alerta"]["detalle"]
        and "subtotal 1,000.00 + impuestos trasladados 160.00 = 1,160.00, y el documento dice 9,999.00" in k["total"]["alerta"]["detalle"], {r: k[r]["alerta"] for r in imposibles})
    rev("la confianza de la lectura sigue diciendo 100 %: son dos cosas distintas", all(k[r]["confianza"] == 100 for r in imposibles) and D["extraccion"]["confianzaPromedio"] == 100,
        ({r: k[r]["confianza"] for r in imposibles}, D["extraccion"]["confianzaPromedio"]))
    rev("lo que sí puede ser no pide nada ni trae alerta (el RFC genérico del receptor, el nombre, el subtotal)",
        all(k[r]["pideRevision"] is None and k[r]["alerta"] is None for r in ("receptor_rfc", "emisor_nombre", "subtotal", "impuestos_trasladados")),
        {r: (k[r]["pideRevision"], k[r]["alerta"]) for r in ("receptor_rfc", "emisor_nombre", "subtotal", "impuestos_trasladados")})
    rev("el detalle trae el mismo estado que el expediente", D["verificacion"] == f, D["verificacion"])
    kb = campos_de(adm, org, d_buena)
    rev("en la buena, ningún campo trae alerta", all(x["alerta"] is None and x["pideRevision"] is None for x in kb.values()), {r: x["alerta"] for r, x in kb.items() if x["alerta"]})
    r = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm))
    lista = {d["id"]: d for d in r.json()["documentos"]} if r.status_code == 200 else {}
    rev("«Archivos procesados» dice lo mismo, con el motivo", (lista.get(d_falsa) or {}).get("verificacion") == f, (lista.get(d_falsa) or {}).get("verificacion"))

    titulo("2 · Imposible y además con poca confianza: gana el dato imposible")
    d_baja = nuevo(3, factura(folio_fiscal="A1B2C3D4-E5F6-4789-8ABC-DEF012345678", fecha_emision="15/03/2026", emisor_nombre=("COMERCIAL", 0.30), emisor_rfc=("XXX000000XX0", 0.30),
                              receptor_rfc="XAXX010101000", subtotal="1000.00", impuestos_trasladados="160.00", total="1160.00"))
    k = campos_de(adm, org, d_baja)
    v = verificacion(adm, org, exp)[d_baja]
    rev("el RFC imposible al 30 % dice `dato_invalido`; el nombre al 30 %, `confianza_baja`", k["emisor_rfc"]["pideRevision"] == "dato_invalido" and k["emisor_nombre"]["pideRevision"] == "confianza_baja"
        and k["emisor_nombre"]["alerta"] is None, (k["emisor_rfc"]["pideRevision"], k["emisor_nombre"]["pideRevision"]))
    rev("y la cuenta los separa: 1 con dato imposible, 1 con confianza baja", v["pendientes"] == 2 and v["datoInvalido"] == 1 and v["confianzaBaja"] == 1 and v["sinValor"] == 0, v)

    titulo("3 · «Está bien» y corregir")
    r = confirmar(adm, org, d_falsa, "receptor_rfc")
    rev("«Está bien» a un campo que no pide revisión: 409, como siempre", r.status_code == 409, r.text)
    r = confirmar(adm, org, d_falsa, "emisor_rfc")
    j = r.json() if r.status_code == 201 else {}
    rev("«Está bien» a un RFC imposible: queda revisado, pero la alerta sigue (el valor sigue siendo imposible)", r.status_code == 201 and (j.get("revision") or {}).get("como") == "esta_bien"
        and j["pideRevision"] == "dato_invalido" and (j["alerta"] or {}).get("regla") == "rfc" and j["valor"] == "XXX000000XX0" and j["corregido"] is False, r.text)
    corregir(adm, org, d_falsa, "fecha_emision", "15/03/2026")
    k = campos_de(adm, org, d_falsa)
    rev("corregir la fecha a una que existe: queda revisado (corregido) y sin alerta", k["fecha_emision"]["revision"]["como"] == "corregido" and k["fecha_emision"]["alerta"] is None
        and k["fecha_emision"]["pideRevision"] == "dato_invalido" and k["fecha_emision"]["valor"] == "15/03/2026", k["fecha_emision"])
    v = verificacion(adm, org, exp)[d_falsa]
    rev("quedan 2 por revisar (folio y total), de 4 que lo pedían", v["estado"] == "requiere_verificacion" and v["pendientes"] == 2 and v["datoInvalido"] == 2 and v["solicitados"] == 4, v)

    titulo("4 · El total se juzga con los valores de hoy")
    corregir(adm, org, d_falsa, "subtotal", "9839.00")
    k = campos_de(adm, org, d_falsa)
    rev("corregido el subtotal (9,839 + 160 = 9,999), el total ya cuadra: ni pide revisión ni trae alerta", k["total"]["pideRevision"] is None and k["total"]["alerta"] is None, k["total"])
    r = confirmar(adm, org, d_falsa, "total")
    rev("…y ya no se le puede dar «Está bien»: no está en duda (409)", r.status_code == 409, r.text)
    v = verificacion(adm, org, exp)[d_falsa]
    rev("queda 1 por revisar (el folio), de 3 que lo piden", v["pendientes"] == 1 and v["datoInvalido"] == 1 and v["solicitados"] == 3, v)
    d_total = nuevo(4, factura(folio_fiscal="A1B2C3D4-E5F6-4789-8ABC-DEF012345678", fecha_emision="15/03/2026", emisor_nombre="COMERCIAL", emisor_rfc="CCE010101AB1",
                               receptor_rfc="XAXX010101000", subtotal="1000.00", impuestos_trasladados="160.00", total="5000.00"))
    r = confirmar(adm, org, d_total, "total")
    rev("un total que no cuadra también se puede dar por bueno: revisado, con su alerta", r.status_code == 201 and r.json()["revision"]["como"] == "esta_bien"
        and (r.json()["alerta"] or {}).get("regla") == "total", r.text)
    v = verificacion(adm, org, exp)[d_total]
    rev("…y con eso el documento queda «Revisado»", v["estado"] == "verificado" and v["porCorrecciones"] is True and v["pendientes"] == 0 and v["solicitados"] == 1, v)

    titulo("5 · Resolver todo, y reabrir")
    corregir(adm, org, d_falsa, "folio_fiscal", "A1B2C3D4-E5F6-4789-8ABC-DEF012345678")
    v = verificacion(adm, org, exp)[d_falsa]
    rev("resueltos los 3: «Revisado» por sus campos", v["estado"] == "verificado" and v["porCorrecciones"] is True and v["pendientes"] == 0 and v["solicitados"] == 3
        and v["verificadoPorNombre"] == "Rita Alfa", v)
    r = reabrir(adm, org, d_falsa)
    j = r.json() if r.status_code == 200 else {}
    rev("reabrir: vuelve a «En duda» con los 3 que la extracción leyó mal (el total no: hoy cuadra)", r.status_code == 200 and j.get("estado") == "requiere_verificacion"
        and j.get("pendientes") == 3 and j.get("datoInvalido") == 3, r.text)
    k = campos_de(adm, org, d_falsa)
    rev("el folio, que hoy vale uno posible, vuelve a estar pendiente y su alerta cita lo que se LEYÓ", k["folio_fiscal"]["revision"] is None and k["folio_fiscal"]["pideRevision"] == "dato_invalido"
        and k["folio_fiscal"]["valor"] == "A1B2C3D4-E5F6-4789-8ABC-DEF012345678" and "puros ceros" in (k["folio_fiscal"]["alerta"] or {}).get("detalle", ""), k["folio_fiscal"])
    rev("el RFC, que sigue siendo el imposible, también", k["emisor_rfc"]["revision"] is None and (k["emisor_rfc"]["alerta"] or {}).get("regla") == "rfc", k["emisor_rfc"])
    rev("el total sigue sin pedir nada", k["total"]["pideRevision"] is None and k["total"]["alerta"] is None, k["total"])

    titulo("6 · Corregir un dato bueno a uno imposible")
    corregir(adm, org, d_buena, "emisor_rfc", "XXX000000XX0")
    k = campos_de(adm, org, d_buena)
    v = verificacion(adm, org, exp)[d_buena]
    rev("no lo manda a revisión (lo escribió una persona), pero el dato lleva su alerta", k["emisor_rfc"]["pideRevision"] is None and (k["emisor_rfc"]["alerta"] or {}).get("regla") == "rfc"
        and v["estado"] == "sin_pendientes" and v["datoInvalido"] == 0, (k["emisor_rfc"], v))
    corregir(adm, org, d_buena, "total", "7777.00")
    k = campos_de(adm, org, d_buena)
    v = verificacion(adm, org, exp)[d_buena]
    rev("un total corregido a uno que no cuadra SÍ queda con su alerta y, como lo corrigió alguien, revisado", (k["total"]["alerta"] or {}).get("regla") == "total"
        and k["total"]["pideRevision"] == "dato_invalido" and k["total"]["revision"]["como"] == "corregido" and v["estado"] == "verificado" and v["pendientes"] == 0, (k["total"], v))

    titulo("7 · `validacion` en el campo: apagarla, ponerla, y cambiarla después")
    campos_libre = [{"nombre": "Emisor RFC", "tipoDato": "texto", "validacion": "ninguna"}, {"nombre": "Identificador", "tipoDato": "texto", "validacion": "rfc"}]
    t_libre = tipo_documental(adm, org, "Comprobante libre", "proc-libre", campos_libre)
    d_libre = nuevo(5, lectura(entidad("emisor_rfc", "XXX000000XX0"), entidad("identificador", "XXX000000XX0")), t_libre, "proc-libre")
    k = campos_de(adm, org, d_libre)
    rev("con `ninguna` no se revisa aunque el nombre diga RFC; con `rfc` sí aunque no lo diga", k["emisor_rfc"]["pideRevision"] is None and k["emisor_rfc"]["alerta"] is None
        and k["identificador"]["pideRevision"] == "dato_invalido" and (k["identificador"]["alerta"] or {}).get("regla") == "rfc", (k["emisor_rfc"], k["identificador"]))
    r = c.get("/tipos-documentales/", params={"tenant": org}, headers=cab(adm))
    actual = next((x for x in r.json()["tipos"] if x["id"] == t_libre), {}) if r.status_code == 200 else {}
    rev("el tipo guarda la `validacion` de cada campo", [x.get("validacion") for x in (actual.get("datos") or {}).get("campos") or []] == ["ninguna", "rfc"], r.text[:300])
    cambiados = [{"nombre": "Emisor RFC", "tipoDato": "texto"}, {"nombre": "Identificador", "tipoDato": "texto", "validacion": "ninguna"}]
    r = c.put(f"/tipos-documentales/{t_libre}", json={"tenant": org, "revision": actual.get("revision", 1), "datos": {**(actual.get("datos") or {}), "campos": cambiados}}, headers=cab(adm))
    k = campos_de(adm, org, d_libre) if r.status_code == 200 else {}
    rev("cambiarla en el tipo aplica a lo ya extraído, sin volver a leer el documento", r.status_code == 200 and k["emisor_rfc"]["pideRevision"] == "dato_invalido"
        and k["identificador"]["pideRevision"] is None and k["identificador"]["alerta"] is None, (r.status_code, r.text[:200], k.get("emisor_rfc"), k.get("identificador")))
    v = verificacion(adm, org, exp)[d_libre]
    rev("…y el documento lo dice", v["estado"] == "requiere_verificacion" and v["datoInvalido"] == 1, v)

    titulo("8 · En los subcampos de un grupo")
    t_acta = tipo_documental(adm, org, "Acta", "proc-acta", [
        {"nombre": "Denominación", "tipoDato": "texto"},
        {"nombre": "Socios", "tipoDato": "grupo", "cardinalidad": "multiple", "subcampos": [{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "RFC", "tipoDato": "texto"}]},
    ])
    d_acta = nuevo(6, lectura(
        entidad("denominacion", "ACME SA DE CV"),
        {"type": "socios", "mentionText": "", "confidence": 1.0, "properties": [entidad("nombre", "Ana"), entidad("rfc", "GODE561231GR8")]},
        {"type": "socios", "mentionText": "", "confidence": 1.0, "properties": [entidad("nombre", "Beto"), entidad("rfc", "XXX000000XX0")]},
    ), t_acta, "proc-acta")
    k = campos_de(adm, org, d_acta)
    v = verificacion(adm, org, exp)[d_acta]
    rev("el RFC imposible de la fila 2 pide revisión; el de la fila 1 no", k["socios[2].rfc"]["pideRevision"] == "dato_invalido" and (k["socios[2].rfc"]["alerta"] or {}).get("regla") == "rfc"
        and k["socios[1].rfc"]["pideRevision"] is None and v["pendientes"] == 1 and v["datoInvalido"] == 1, (k.get("socios[2].rfc"), k.get("socios[1].rfc"), v))

    titulo("9 · La ejecución de un proceso lo ve en duda")
    d_proc = nuevo(7, FALSA)
    puntos = ejecuciones._valores_de(CAMPOS_FACTURA, datos_extraidos.de_documento(org, d_proc)["campos"])
    rev("el punto «Emisor RFC» va con su valor y marcado en duda; «Receptor RFC», no", puntos["Emisor RFC"]["valores"] == ["XXX000000XX0"] and puntos["Emisor RFC"].get("enDuda") is True
        and "enDuda" not in puntos["Receptor RFC"] and puntos["Total"].get("enDuda") is True, {p: puntos[p] for p in ("Emisor RFC", "Receptor RFC", "Total")})
    confirmar(adm, org, d_proc, "emisor_rfc")
    puntos = ejecuciones._valores_de(CAMPOS_FACTURA, datos_extraidos.de_documento(org, d_proc)["campos"])
    rev("con «Está bien» ya no", "enDuda" not in puntos["Emisor RFC"], puntos["Emisor RFC"])

    titulo("10 · Lo que se extrajo antes de estas reglas no se juzga")

    def metadata_de(doc: str) -> dict:
        with datos_extraidos._tablas().lectura() as cur:
            cur.execute("SELECT TOP (1) r.metadataJson FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ? ORDER BY r.runId DESC", doc)
            return json.loads(cur.fetchone()[0] or "{}")

    def como_de_antes(doc: str, metadata: str | None) -> None:
        # Como quedó guardada una extracción de antes: sin el sello (sin metadataJson, o con uno que no lo trae).
        with datos_extraidos._tablas().transaccion() as cur:
            cur.execute("UPDATE r SET metadataJson = ? FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?", metadata, doc)

    d_vieja = nuevo(8, FALSA)
    rev("cada extracción nueva queda sellada con la versión de las reglas", metadata_de(d_vieja).get("validaciones") == datos_extraidos.VERSION_DE_VALIDACIONES == 1
        and metadata_de(d_buena).get("validaciones") == 1, metadata_de(d_vieja))
    rev("recién extraída, la factura imposible está en duda", verificacion(adm, org, exp)[d_vieja]["datoInvalido"] == 4, verificacion(adm, org, exp)[d_vieja])
    for caso, metadata in (("sin metadataJson", None), ("con un metadataJson que no trae el sello", '{"reglasDeNormalizacion": true}'), ("con un metadataJson ilegible", "no es json")):
        como_de_antes(d_vieja, metadata)
        v = verificacion(adm, org, exp)[d_vieja]
        k = campos_de(adm, org, d_vieja)
        rev(f"una extracción de antes ({caso}): no pide nada ni trae alertas", v["estado"] == "sin_pendientes" and v["pendientes"] == 0 and v["datoInvalido"] == 0
            and all(x["pideRevision"] is None and x["alerta"] is None for x in k.values()), (v, {r: (x["pideRevision"], x["alerta"]) for r, x in k.items() if x["pideRevision"] or x["alerta"]}))
    r = confirmar(adm, org, d_vieja, "emisor_rfc")
    rev("…ni se le puede dar «Está bien» a su RFC: no está en duda (409)", r.status_code == 409, r.text)
    puntos = ejecuciones._valores_de(CAMPOS_FACTURA, datos_extraidos.de_documento(org, d_vieja)["campos"])
    rev("…ni la ejecución lo ve en duda", "enDuda" not in puntos["Emisor RFC"] and "enDuda" not in puntos["Total"], {p: puntos[p] for p in ("Emisor RFC", "Total")})
    r = c.get("/expedientes/documentos", params={"tenant": org}, headers=cab(adm))
    lista = {d["id"]: d for d in r.json()["documentos"]} if r.status_code == 200 else {}
    rev("…y las listas dicen lo mismo", ((lista.get(d_vieja) or {}).get("verificacion") or {}).get("estado") == "sin_pendientes", (lista.get(d_vieja) or {}).get("verificacion"))
    rev("los demás documentos siguen como estaban (el sello es de cada extracción)", verificacion(adm, org, exp)[d_proc]["datoInvalido"] == 3, verificacion(adm, org, exp)[d_proc])
    extraer(adm, org, d_vieja, t_factura, "proc-factura", FALSA)
    v = verificacion(adm, org, exp)[d_vieja]
    rev("volver a procesarlo lo trae: otra vez en duda, con sus 4 datos imposibles", v["estado"] == "requiere_verificacion" and v["datoInvalido"] == 4 and metadata_de(d_vieja).get("validaciones") == 1, v)

    titulo("11 · La INE del otro reporte, y el dígito verificador de la CURP")
    t_ine = tipo_documental(adm, org, "INE", "proc-ine", [
        {"nombre": "CURP", "tipoDato": "texto"},
        {"nombre": "CURP del titular", "tipoDato": "texto", "validacion": "curp_digito"},
        {"nombre": "Clave de elector", "tipoDato": "texto"},
    ])
    d_ine = nuevo(9, lectura(entidad("curp", "XXXX000000XXXXXX00"), entidad("curp_del_titular", "HEGG560427MVZRRL04"), entidad("clave_de_elector", "XXXXXX00000000X000")), t_ine, "proc-ine")
    k = campos_de(adm, org, d_ine)
    rev("la CURP y la clave de elector de relleno piden revisión, cada una con su porqué", k["curp"]["pideRevision"] == "dato_invalido" and "fecha de nacimiento que no existe" in k["curp"]["alerta"]["detalle"]
        and k["clave_de_elector"]["pideRevision"] == "dato_invalido" and (k["clave_de_elector"]["alerta"] or {}).get("regla") == "clave_elector"
        and k["curp_del_titular"]["pideRevision"] is None, {r: (x["pideRevision"], x["alerta"]) for r, x in k.items()})
    # Con buena forma, fecha y estado, pero un dígito verificador que no le corresponde: como casi todas las de los documentos de muestra.
    d_ine2 = nuevo(10, lectura(entidad("curp", "PEPJ800101HDFRRN09"), entidad("curp_del_titular", "PEPJ800101HDFRRN09"), entidad("clave_de_elector", "GMVLMR80070501M100")), t_ine, "proc-ine")
    k = campos_de(adm, org, d_ine2)
    v = verificacion(adm, org, exp)[d_ine2]
    rev("el dígito verificador solo se le exige al campo que lo pide (`validacion: curp_digito`)", k["curp"]["pideRevision"] is None and k["curp"]["alerta"] is None
        and k["curp_del_titular"]["pideRevision"] == "dato_invalido" and "no corresponde con el resto" in k["curp_del_titular"]["alerta"]["detalle"]
        and k["curp_del_titular"]["alerta"]["regla"] == "curp_digito" and k["clave_de_elector"]["pideRevision"] is None and v["datoInvalido"] == 1,
        ({r: (x["pideRevision"], x["alerta"]) for r, x in k.items()}, v))
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print(f"\n{'TODO BIEN' if fallos == 0 else f'{fallos} FALLA(S)'}")
sys.exit(1 if fallos else 0)

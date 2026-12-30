"""Los metadatos del archivo (cuándo se creó, cuándo se modificó y con qué programa) son parte de los datos extraídos (NEX-681, 2026-12-26)

    .venv/Scripts/python verificar_metadatos_de_archivo.py
    .venv/Scripts/python verificar_metadatos_de_archivo.py --dejar     (deja vivo el contenedor para investigar)

Corre contra el SQL Server desechable de `pruebas_sql.py`; el clasificador y la extracción son de mentiras, y los archivos se arman aquí mismo con los metadatos que
cada caso necesita. Que el lector dice lo mismo que otros dos (Pillow y PyMuPDF) se midió aparte, con 7 536 archivos de verdad.

Lo que se prueba:

- lo que dice cada formato (PDF, JPG, PNG y TIFF; `Info`, EXIF, XMP y los renglones de PNG), con y sin desfase, y lo que NO se lee: autor, título y ubicación;
- un archivo sin metadatos no es lo mismo que uno que no se pudo leer; uno dañado, cortado o hecho a propósito no levanta ni se tarda;
- al cargar en un expediente y en el pipeline (`/ia/clasificar`, `/ia/extraer`) se leen y se guardan con la extracción; volver a procesar y elegir el tipo, también;
- NO marcan nada: un archivo modificado después de creado queda con el mismo estado, la misma confianza y los mismos campos que uno sin metadatos;
- el documento de antes, el que no es de ningún tipo y el que falló los dicen igual, leyéndolos del almacén en el momento; si el almacén no contesta, el resto sale;
- las partes de «Separar por páginas» conservan los de su original;
- los permisos de siempre;
- y en una regla (NEX-694): preparar una ejecución los trae solo si el proceso los tiene conectados, también los de un documento de antes, y dice cuándo no se pudieron leer.
"""

import asyncio
import io
import json
import os
import struct
import sys
import tempfile
import time
import traceback
import uuid
import zlib
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-metadatos-prueba", 14405, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-metadatos-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

import pypdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import almacen, auth, ia, metadatos_archivo, separar, usuarios  # noqa: E402
from servicios import procesos as servicio_procesos  # noqa: E402
from servicios.esquema import normalizar_nombre  # noqa: E402
from servicios.metadatos_archivo import leer  # noqa: E402

fallos = 0


def rev(descripcion: str, ok: bool, extra: object = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + str(extra)[:700] if extra != '' and not ok else ''}")
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n=== {t} ===")


# ── Los archivos ────────────────────────────────────────────────────────────

XAP = b"http://ns.adobe.com/xap/1.0/\0"


def xmp(**propiedades: str) -> bytes:
    """Un paquete XMP con esas propiedades de `xmp:`, más un autor y un título, que no se deben leer."""
    atributos = " ".join(f'xmp:{k}="{v}"' for k, v in propiedades.items())
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/" {atributos}>'
        "<dc:creator><rdf:Seq><rdf:li>Autora Privada</rdf:li></rdf:Seq></dc:creator></rdf:Description></rdf:RDF></x:xmpmeta>"
    ).encode()


def pdf(info: dict | None = None, paquete: bytes | None = None, paginas: int = 1, claves: tuple[str, str] | None = None) -> bytes:
    """Un PDF de verdad, con esos metadatos. `claves`: la de abrir y la de dueño."""
    w = pypdf.PdfWriter()
    for _ in range(paginas):
        w.add_blank_page(200, 200)
    w.add_metadata({"/Producer": "", "/Author": "Autora Privada", "/Title": "Título privado", **(info or {})})
    if paquete is not None:
        w.xmp_metadata = paquete
    if claves is not None:
        w.encrypt(user_password=claves[0], owner_password=claves[1], algorithm="RC4-128")
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _directorio(orden: str, en: int, etiquetas: dict[int, object]) -> bytes:
    entradas, cola = b"", b""
    for etiqueta, valor in sorted(etiquetas.items()):
        if isinstance(valor, int):
            tipo, crudo, cuantos = 4, struct.pack(orden + "I", valor), 1
        else:
            crudo = valor.encode() + b"\0" if isinstance(valor, str) else valor
            tipo, cuantos = 2 if isinstance(valor, str) else 1, len(crudo)
        if len(crudo) > 4:
            donde = en + 2 + 12 * len(etiquetas) + 4 + len(cola)
            cola += crudo
            crudo = struct.pack(orden + "I", donde)
        entradas += struct.pack(orden + "HHI", etiqueta, tipo, cuantos) + crudo.ljust(4, b"\0")
    return struct.pack(orden + "H", len(etiquetas)) + entradas + struct.pack(orden + "I", 0) + cola


def tiff(principal: dict[int, object], exif: dict[int, object] | None = None, orden: str = "<") -> bytes:
    """Un TIFF mínimo, que es también como va el EXIF dentro de un JPG o un PNG."""
    cabecera = (b"II*\0" if orden == "<" else b"MM\0*") + struct.pack(orden + "I", 8)
    if exif is None:
        return cabecera + _directorio(orden, 8, principal)
    sigue = 8 + len(_directorio(orden, 8, {**principal, 0x8769: 0}))
    return cabecera + _directorio(orden, 8, {**principal, 0x8769: sigue}) + _directorio(orden, sigue, exif)


def jpg(exif: bytes = b"", paquete: bytes = b"") -> bytes:
    def segmento(d: bytes) -> bytes:
        return b"\xff\xe1" + struct.pack(">H", len(d) + 2) + d

    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\0\x01\x01\0\0\x01\0\x01\0\0" + (segmento(b"Exif\0\0" + exif) if exif else b"") + (segmento(XAP + paquete) if paquete else b"")
        + b"\xff\xda\x00\x02" + b"\x01" * 16 + b"\xff\xd9"
    )


def png(*renglones: tuple[bytes, bytes]) -> bytes:
    def r(clase: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + clase + d + struct.pack(">I", zlib.crc32(clase + d))

    cuerpo = r(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + b"".join(r(*x) for x in renglones)
    return b"\x89PNG\r\n\x1a\n" + cuerpo + r(b"IDAT", zlib.compress(b"\0\0\0\0")) + r(b"IEND", b"")


def dice(creado: str | None = None, modificado: str | None = None, programa: str | None = None) -> dict:
    return {"creadoEn": creado, "modificadoEn": modificado, "programa": programa}


SIN = dice()
#: Un comprobante hecho en un sistema y vuelto a guardar después con un editor: lo que la historia original pedía marcar.
EDITADO = {"/CreationDate": "D:20260110093000-06'00'", "/ModDate": "D:20260315170500-06'00'", "/Creator": "Adobe Illustrator 27.0 (Windows)", "/Producer": "Adobe PDF library 17.00"}
DICE_EDITADO = dice("2026-01-10T09:30:00-06:00", "2026-03-15T17:05:00-06:00", "Adobe Illustrator 27.0 (Windows) · Adobe PDF library 17.00")
TELEFONO = tiff({0x010F: "Apple", 0x0110: "iPhone 14 Pro", 0x0131: "17.5.1", 0x0132: "2026:02:01 10:00:00", 0x013B: "Autora Privada"},
                {0x9003: "2026:02:01 09:59:58", 0x9010: "-06:00", 0x9011: "-06:00"})
DICE_TELEFONO = dice("2026-02-01T09:59:58-06:00", "2026-02-01T10:00:00-06:00", "iPhone 14 Pro · 17.5.1")


# ── La aplicación ───────────────────────────────────────────────────────────

c = TestClient(app)


def cab(bearer: str | None = None) -> dict:
    return {"x-api-key": SERVICIO, **({"Authorization": f"Bearer {bearer}"} if bearer else {})}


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


def marcado(contenido: bytes, **marcas) -> bytes:
    """El mismo archivo con marcas detrás (`#TIPO=`, `#VACIO=`), que es lo que leen el clasificador y la extracción de mentiras."""
    return contenido + b"\n" + b"".join(f"#{k.upper()}={v}\n".encode() for k, v in marcas.items() if v is not None)


def _marca(contenido: bytes, nombre: bytes) -> str:
    return contenido.split(nombre)[-1].split(b"\n")[0].decode() if nombre in contenido else ""


FALLA = {"extraer": False}


async def _procesar_falso(procesador_id, contenido, mime_type, version="", opciones=None):
    if FALLA["extraer"]:
        raise RuntimeError("no contesta")
    pagina = {"pageAnchor": {"pageRefs": [{"page": 0}]}}
    if _marca(contenido, b"#VACIO="):
        return {"document": {"text": "", "pages": [{}]}}  # sin `entities`: no reconoció el documento
    return {"document": {"text": "", "pages": [{}], "entities": [
        {"type": "nombre", "mentionText": "Laura Montes", "confidence": 0.9998, **pagina}, {"type": "numero", "mentionText": "X-1", "confidence": 0.98, **pagina}]}}


async def _estructura_falsa(procesador_id):
    return {"nombre": {"obligatorio": False, "multiple": False}, "numero": {"obligatorio": False, "multiple": False}}


async def _clasificar_falso(contenido: bytes, mime_type: str, tenant: str) -> dict:
    marca = _marca(contenido, b"#TIPO=")
    return {"categoria": normalizar_nombre(marca) if marca else "otro", "confianza": 97.5, "alternativas": []}


ia._procesar = _procesar_falso  # type: ignore[assignment]
ia._estructura_de = _estructura_falsa  # type: ignore[assignment]
ia.clasificar_documento = _clasificar_falso  # type: ignore[assignment]

#: Cuántas veces se fue al almacén a leerlos en el momento, y con qué falla.
del_almacen: list[str] = []
ALMACEN: dict[str, Exception | None] = {"falla": None}
_abrir_de_verdad = almacen.abrir


def _abrir_contado(relativa: str):
    del_almacen.append(relativa)
    if ALMACEN["falla"]:
        raise ALMACEN["falla"]
    return _abrir_de_verdad(relativa)


almacen.abrir = _abrir_contado  # type: ignore[assignment]


def subir(bearer: str, tenant: str, exp: str, contenido: bytes, nombre: str = "doc.pdf", mime: str = "application/pdf") -> dict:
    r = c.post(f"/expedientes/{exp}/documentos", files={"archivo": (nombre, contenido, mime)}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()


def datos(bearer: str, tenant: str, doc: str) -> dict:
    r = c.get(f"/expedientes/documentos/{doc}/datos", params={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return r.json()


def sql(texto: str, *params) -> list[tuple]:
    k = BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor()
    k.execute(texto, *params)
    return [tuple(f) for f in k.fetchall()] if k.description else []


def guardado(doc: str) -> dict:
    """La `_metadata` de su última corrida, como quedó en la base."""
    fila = sql("SELECT TOP (1) r.metadataJson FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ? ORDER BY r.runId DESC", doc)
    return json.loads(fila[0][0]) if fila and fila[0][0] else {}


try:
    titulo("1 · PDF")
    rev("las dos fechas con su desfase y el programa en un renglón", leer(pdf(EDITADO)) == DICE_EDITADO, leer(pdf(EDITADO)))
    rev("sin metadatos: los tres en `null`, y no `None`", leer(pdf()) == SIN, leer(pdf()))
    rev("solo con XMP, se leen de ahí", leer(pdf(paquete=xmp(CreateDate="2026-01-10T09:30:00-06:00", ModifyDate="2026-01-11", CreatorTool="Canva"))) == dice("2026-01-10T09:30:00-06:00", "2026-01-11", "Canva"))
    mezcla = pdf({"/CreationDate": "ayer", "/ModDate": "D:20260315170500Z"}, xmp(CreateDate="2026-01-10T09:30:00", ModifyDate="2020-01-01"))
    rev("el `Info` manda, y una fecha que no se entiende la suple el XMP", leer(mezcla) == dice("2026-01-10T09:30:00", "2026-03-15T17:05:00+00:00"), leer(mezcla))
    rev("con contraseña para abrirlo: no se pudieron leer", leer(pdf(EDITADO, claves=("abrete", "duena"))) is None)
    rev("…y si solo protege contra cambios, sí se leen", leer(pdf(EDITADO, claves=("", "duena"))) == DICE_EDITADO)

    titulo("2 · Imágenes")
    rev("la foto de un teléfono: cuándo se tomó, con su desfase, y el modelo antes que su versión", leer(jpg(TELEFONO)) == DICE_TELEFONO, leer(jpg(TELEFONO)))
    camara = jpg(tiff({0x0110: "EOS R6", 0x0132: "2026:02:01 10:00:00"}, {0x9003: "2026:02:01 10:00:00"}))
    rev("sin desfase, la hora sola: no se le inventa una zona", leer(camara) == dice("2026-02-01T10:00:00", "2026-02-01T10:00:00", "EOS R6"), leer(camara))
    rev("JPG solo con XMP", leer(jpg(paquete=xmp(CreateDate="2026-02-01T10:00:00Z", CreatorTool="Adobe Photoshop 25.0"))) == dice("2026-02-01T10:00:00+00:00", None, "Adobe Photoshop 25.0"))
    rev("como las manda WhatsApp, sin nada", leer(jpg()) == SIN and leer(png()) == SIN and leer(tiff({0x0100: 10})) == SIN)
    p = png((b"tIME", struct.pack(">HBBBBB", 2026, 2, 1, 16, 0, 0)), (b"tEXt", b"Software\0Adobe ImageReady"))
    rev("PNG: `tIME` en hora universal y `Software`", leer(p) == dice(None, "2026-02-01T16:00:00+00:00", "Adobe ImageReady"), leer(p))
    paquete = xmp(CreateDate="2026-02-01T10:00:00-06:00", CreatorTool="Figma")
    rev("PNG con XMP, tal cual o comprimido", leer(png((b"iTXt", b"XML:com.adobe.xmp\0\0\0\0\0" + paquete))) == leer(png((b"iTXt", b"XML:com.adobe.xmp\0\x01\0\0\0" + zlib.compress(paquete))))
        == dice("2026-02-01T10:00:00-06:00", None, "Figma"))
    crudo = b"Exif\0\0" + TELEFONO
    gimp = b"Raw profile type exif\0\0" + zlib.compress(b"\nexif\n%8d\n" % len(crudo) + b"\n".join(crudo.hex().encode()[i : i + 72] for i in range(0, 2 * len(crudo), 72)) + b"\n")
    rev("PNG con EXIF, y como lo guarda GIMP", leer(png((b"eXIf", TELEFONO))) == DICE_TELEFONO and leer(png((b"zTXt", gimp))) == DICE_TELEFONO, leer(png((b"zTXt", gimp))))
    rev("TIFF, en los dos órdenes de bytes", leer(tiff({0x0131: "Escáner 9", 0x0132: "2026:02:01 10:00:00"})) == leer(tiff({0x0131: "Escáner 9", 0x0132: "2026:02:01 10:00:00"}, orden=">")) == dice(None, "2026-02-01T10:00:00", "Escáner 9"))

    titulo("3 · Lo que no se lee, y lo que no es una fecha")
    todos = [pdf(EDITADO, xmp(CreateDate="2026-01-10")), jpg(TELEFONO, xmp(CreatorTool="Figma")), png((b"eXIf", TELEFONO), (b"tEXt", b"Author\0Autora Privada")), TELEFONO]
    rev("ni el autor ni el título salen en ningún formato", all(set(leer(x)) == set(metadatos_archivo.LLAVES) and "rivad" not in json.dumps(leer(x), ensure_ascii=False) for x in todos), [leer(x) for x in todos])
    fecha = metadatos_archivo.fecha
    rev("un reloj sin poner no es una fecha (1970, 1980…), ni una que no existe", [fecha(x) for x in ("1970:01:01 00:00:00", "D:19800101000000", "1904-01-01T00:00:00Z", "2026:02:30 10:00:00", "0000:00:00 00:00:00", "    ", "", None)] == [None] * 8)
    rev("un desfase imposible se ignora: queda la hora", fecha("2026:02:01 10:00:00", "+99:00") == "2026-02-01T10:00:00" and fecha("2026:02:01 10:00:00", "local") == "2026-02-01T10:00:00")
    rev("de un navegador, cuál es y su versión; de Canva, sin el identificador de la cuenta", metadatos_archivo.programa("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36", "Skia/PDF m120")
        == "Google Chrome 120 · Skia/PDF m120" and metadatos_archivo.programa("Canva doc=DAGabc user=UAFxyz brand=BA1 template=", "Canva") == "Canva")
    largo = metadatos_archivo.programa("x" * 5000)
    rev("un programa larguísimo se corta, y uno con renglones queda en uno", len(largo) == 200 and largo.endswith("…") and metadatos_archivo.programa("Word\r\n\t 2019\x00") == "Word 2019", largo)

    titulo("4 · Archivos rotos, cortados o hechos a propósito")
    rev("dañado, vacío o de otro formato: `None`, que no es «sin metadatos»", [leer(x) for x in (b"%PDF-1.7\nbasura", b"", b"hola", b"PK\x03\x04" + b"\0" * 40, b"\xff\xd8")] == [None] * 5)
    inicio = time.perf_counter()
    for entero in (*todos, p, mezcla):
        for corte in range(0, len(entero), max(1, len(entero) // 150)):
            r = leer(entero[:corte])
            assert r is None or set(r) == set(metadatos_archivo.LLAVES), (corte, r)
    rev("cortados en cualquier parte: contesta siempre, y rápido", time.perf_counter() - inicio < 20, time.perf_counter() - inicio)
    en_circulo = b"II*\0" + struct.pack("<I", 8) + struct.pack("<H", 1) + struct.pack("<HHII", 0x8769, 4, 1, 8) + struct.pack("<I", 8)
    lejos = tiff({0x0131: "Editor"}).replace(struct.pack("<I", 26), struct.pack("<I", 0xFFFFFFF0))
    inicio = time.perf_counter()
    hostiles = [en_circulo, lejos, jpg(en_circulo), png((b"zTXt", b"Software\0\0" + zlib.compress(b"A" * 60_000_000))), b"\xff\xd8" + b"\xff" * 2_000_000, b"\xff\xd8\xff\xe1\x00\x00", jpg(paquete=b"<" * 65_000)]
    salidas = [leer(x) for x in hostiles]
    rev("un directorio en círculo, una posición fuera del archivo, un texto que crece al abrirse: contesta en menos de 3 s", time.perf_counter() - inicio < 3 and salidas[0] == SIN and len(salidas[3]["programa"]) == 200, (time.perf_counter() - inicio, salidas))

    titulo("5 · Al cargar en un expediente")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra_org, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    lector = persona(adm, "Leo", "Mira", "leo@ejemplo.com", "VIEWER")
    ine = "tipo-" + uuid.uuid4().hex
    tipo = {"nombre": "INE", "descripcion": "", "estado": "activo", "procesadorId": "proc-ine", "admiteVarios": True,
            "campos": [{"nombre": "Nombre", "tipoDato": "texto"}, {"nombre": "Número", "tipoDato": "texto"}]}
    assert c.put(f"/tipos-documentales/{ine}", json={"tenant": org, "revision": 0, "datos": tipo}, headers=cab(adm)).status_code == 200
    exp = c.post("/expedientes/", json={"tenant": org, "nombre": "Metadatos"}, headers=cab(adm)).json()["id"]

    editado = subir(adm, org, exp, marcado(pdf(EDITADO), tipo=ine), "editado.pdf")
    de = editado["documento"]["id"]
    d = datos(adm, org, de)
    rev("se leen al cargar y salen con los datos del documento", editado["extraccion"]["estado"] == "extraido" and d["metadatosArchivo"] == DICE_EDITADO, d["metadatosArchivo"])
    rev("se guardan con la extracción: verlos no vuelve a abrir el archivo", guardado(de)["archivo"] == DICE_EDITADO and del_almacen == [], (guardado(de), del_almacen))
    limpio = subir(adm, org, exp, marcado(pdf(), tipo=ine), "limpio.pdf")["documento"]["id"]
    dl = datos(adm, org, limpio)
    rev("sin metadatos: los tres en `null`, también guardados", dl["metadatosArchivo"] == SIN and guardado(limpio)["archivo"] == SIN and del_almacen == [], dl["metadatosArchivo"])
    foto = subir(adm, org, exp, marcado(jpg(TELEFONO), tipo=ine), "foto.jpg", "image/jpeg")["documento"]["id"]
    rev("una foto, igual", datos(adm, org, foto)["metadatosArchivo"] == DICE_TELEFONO)

    titulo("6 · No marcan nada: modificado después de creado, con un programa de edición, queda como uno sin metadatos")
    quitar = lambda x: {k: v for k, v in x.items() if k not in ("documento", "metadatosArchivo", "extraccion", "clasificacion")}  # noqa: E731
    mismos = lambda x: [{k: v for k, v in f.items() if k != "corridaId"} for f in x["campos"]]  # noqa: E731
    rev("mismo estado y nada por revisar", d["verificacion"] == dl["verificacion"] and d["verificacion"]["estado"] == "sin_pendientes" and d["verificacion"]["pendientes"] == 0, d["verificacion"])
    rev("mismos campos: no son campos, ni cuentan como tales", mismos(d) == mismos(dl) and len(d["campos"]) == 2 and set(quitar(d)) == set(quitar(dl)), d["campos"])
    rev("misma confianza", (d["extraccion"]["confianzaPromedio"], d["extraccion"]["confianzaMinima"]) == (dl["extraccion"]["confianzaPromedio"], dl["extraccion"]["confianzaMinima"]))
    e = c.get(f"/expedientes/{exp}", params={"tenant": org}, headers=cab(adm)).json()
    rev("el expediente tampoco pide revisión", e["revision"]["porRevisar"] == 0 and {x["verificacion"]["estado"] for x in e["documentos"]} == {"sin_pendientes"}, e["revision"])

    titulo("7 · Lo que no los guardó los lee del archivo, en el momento")
    suelto = subir(adm, org, exp, marcado(pdf({**EDITADO, "/Creator": "Word"})), "sin-tipo.pdf")["documento"]["id"]
    ds = datos(adm, org, suelto)
    rev("un documento que no es de ningún tipo", ds["extraccion"] is None and ds["metadatosArchivo"] == {**DICE_EDITADO, "programa": "Word · Adobe PDF library 17.00"} and len(del_almacen) == 1, (ds["metadatosArchivo"], del_almacen))
    FALLA["extraer"] = True
    fallido = subir(adm, org, exp, marcado(pdf(EDITADO), tipo=ine), "fallo.pdf")["documento"]["id"]
    FALLA["extraer"] = False
    df = datos(adm, org, fallido)
    rev("uno cuya extracción falló", df["extraccion"]["estado"] == "error" and df["metadatosArchivo"] == DICE_EDITADO and len(del_almacen) == 2, (df["extraccion"], df["metadatosArchivo"]))
    sql("UPDATE r SET metadataJson = JSON_MODIFY(r.metadataJson, '$.archivo', NULL) FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?; COMMIT", de)
    viejo = datos(adm, org, de)
    rev("uno procesado antes de que esto existiera, con todo lo demás igual", "archivo" not in guardado(de) and viejo == d and len(del_almacen) == 3, (guardado(de), viejo["metadatosArchivo"]))
    datos(adm, org, de)
    rev("…y verlo no guarda nada: la siguiente vez se vuelve a leer", "archivo" not in guardado(de) and len(del_almacen) == 4, del_almacen)
    ALMACEN["falla"] = almacen.ErrorAlmacen("El almacén no está disponible")
    sin_nas = datos(adm, org, de)
    ALMACEN["falla"] = None
    rev("si el almacén no contesta, sale todo lo demás y ellos en `null`", sin_nas == {**d, "metadatosArchivo": None}, sin_nas["metadatosArchivo"])
    protegido = subir(adm, org, exp, marcado(pdf(EDITADO, claves=("abrete", "duena"))), "protegido.pdf")["documento"]["id"]
    rev("uno con contraseña dice que no se pudieron leer (`null`), no que no los trae", datos(adm, org, protegido)["metadatosArchivo"] is None)
    leer_de_verdad, espera = metadatos_archivo.leer, metadatos_archivo.ESPERA_S
    metadatos_archivo.leer, metadatos_archivo.ESPERA_S = (lambda x: time.sleep(1.5) or SIN), 0.2  # type: ignore[assignment]

    async def cuanto_espera() -> float:
        # Desde adentro: el cliente de pruebas cierra su ciclo en cada petición y espera al hilo; el servidor no.
        inicio = time.perf_counter()
        assert await metadatos_archivo.revisar(b"") is None
        return time.perf_counter() - inicio

    tardo = asyncio.run(cuanto_espera())
    lento = datos(adm, org, de)
    subido_lento = subir(adm, org, exp, marcado(pdf(EDITADO), tipo=ine), "lento.pdf")
    metadatos_archivo.leer, metadatos_archivo.ESPERA_S = leer_de_verdad, espera
    rev("si leerlos tarda, no se espera: ni al verlo ni al cargarlo", lento["metadatosArchivo"] is None and tardo < 1 and subido_lento["extraccion"]["estado"] == "extraido", (tardo, subido_lento["extraccion"]))
    rev("…y ese documento los dice después, del archivo", datos(adm, org, subido_lento["documento"]["id"])["metadatosArchivo"] == DICE_EDITADO)

    titulo("8 · El pipeline")
    cuerpo = marcado(pdf(EDITADO), tipo=ine)
    clasificar = lambda x, **mas: c.post("/ia/clasificar", params={"tenant": org, **mas}, files={"archivo": ("b.pdf", x, "application/pdf")}, headers=cab(adm)).json()  # noqa: E731
    extraer = lambda x, **mas: c.post("/ia/extraer", files={"imagen": ("b.pdf", x, "application/pdf")}, data={"procesador": "proc-ine", "tenant": org, **mas}, headers=cab(adm)).json()  # noqa: E731
    r = clasificar(cuerpo)
    rev("clasificar los trae, además de lo de siempre", r["metadatosArchivo"] == DICE_EDITADO and r["categoria"] == normalizar_nombre(ine) and r["confianza"] == 97.5, r)
    r = clasificar(marcado(pdf()))
    rev("…también si no es de ningún tipo", r["categoria"] == "otro" and r["metadatosArchivo"] == SIN, r)
    r = extraer(cuerpo)
    rev("extraer sin guardar los trae", r["_metadata"]["archivo"] == DICE_EDITADO and "guardado" not in r["_metadata"], r["_metadata"])
    b = c.post("/bandeja/", files={"archivo": ("b.pdf", cuerpo, "application/pdf")}, data={"tenant": org}, headers=cab(adm))
    db = b.json()["documentoId"]
    clasificar(cuerpo, documento=db)
    r = extraer(cuerpo, documento=db, tipoDocumental=ine)
    antes = len(del_almacen)
    rev("extraer y guardar: en la respuesta y con los datos del documento", r["_metadata"]["guardado"] is True and r["_metadata"]["archivo"] == DICE_EDITADO and datos(adm, org, db)["metadatosArchivo"] == DICE_EDITADO and len(del_almacen) == antes, r["_metadata"])
    vacio = marcado(jpg(TELEFONO), tipo=ine, vacio=1)
    r = extraer(vacio, documento=db, tipoDocumental=ine)
    rev("si la extracción no reconoció nada, los metadatos sí quedan", r["_metadata"]["quality_alert"] is True and r["_metadata"]["archivo"] == DICE_TELEFONO and guardado(db)["archivo"] == DICE_TELEFONO, r["_metadata"])

    titulo("9 · Volver a procesar, elegir el tipo y separar por páginas")
    r = c.post(f"/expedientes/{exp}/documentos/{de}/reproceso", json={"tenant": org}, headers=cab(adm))
    rev("volver a procesar uno de antes ya los guarda", r.status_code == 200 and guardado(de)["archivo"] == DICE_EDITADO, r.text)
    r = c.post(f"/expedientes/{exp}/documentos/{suelto}/tipo", json={"tenant": org, "tipo": ine}, headers=cab(adm))
    rev("elegir el tipo a mano, también", r.status_code == 200 and guardado(suelto)["archivo"]["programa"] == "Word · Adobe PDF library 17.00", r.text)
    partes = separar.partir(pdf(EDITADO, paginas=5), [(1, 2), (3, 5)])
    rev("cada parte conserva las fechas y el programa de su original", [leer(x) for x in partes] == [DICE_EDITADO] * 2 and [separar.paginas_de(x) for x in partes] == [2, 3], [leer(x) for x in partes])
    rev("…y ningún dato más: ni el autor ni el título", all("rivad" not in str(dict(pypdf.PdfReader(io.BytesIO(x)).metadata)) for x in partes))
    rev("si el original no los trae, tampoco dicen «pypdf»", [leer(x) for x in separar.partir(pdf(paginas=2), [(1, 1), (2, 2)])] == [SIN] * 2)
    solo_xmp = pdf(paquete=xmp(CreateDate="2026-01-10T09:30:00-06:00", ModifyDate="2026-01-11", CreatorTool="Canva"), paginas=2)
    parte = separar.partir(solo_xmp, [(1, 1)])[0]
    rev("si el original los trae en XMP, la parte los lleva como los escribe cualquier PDF", leer(parte) == leer(solo_xmp) and pypdf.PdfReader(io.BytesIO(parte)).metadata["/CreationDate"] == "D:20260110093000-06'00'", dict(pypdf.PdfReader(io.BytesIO(parte)).metadata))
    varios = subir(adm, org, exp, pdf(EDITADO, paginas=3), "varios.pdf")["documento"]["id"]
    r = c.post(f"/expedientes/{exp}/documentos/{varios}/separacion", json={"tenant": org, "paginas": "1, 2-3"}, headers=cab(adm))
    rev("por la API, igual", r.status_code == 200 and [datos(adm, org, x["documento"]["id"])["metadatosArchivo"] for x in r.json()["partes"]] == [DICE_EDITADO] * 2, r.text)

    titulo("10 · Quién los ve")
    ruta = f"/expedientes/documentos/{de}/datos"
    rev("quien solo consulta, sí", datos(lector, org, de)["metadatosArchivo"] == DICE_EDITADO)
    rev("otra organización, no: 404", c.get(ruta, params={"tenant": otra_org}, headers=cab(adm_b)).status_code == 404 and c.get(ruta, params={"tenant": org}, headers=cab(adm_b)).status_code in (403, 404))
    rev("sin sesión, tampoco", c.get(ruta, params={"tenant": org}, headers=cab()).status_code == 401)

    titulo("11 · En una regla de un proceso (NEX-694)")
    cable = lambda n, de_nodo, sale, a, entra: {"id": f"c{n}", "source": de_nodo, "sourceHandle": sale, "target": a, "targetHandle": entra}  # noqa: E731

    def proceso(nombre: str, desde: str, hasta: str) -> str:
        """Condición: el nombre viene. Alerta: `desde` no va después de `hasta`."""
        pid = "proceso-" + uuid.uuid4().hex
        nodo = lambda i, clase, datos: {"id": i, "type": clase, "position": {"x": 0, "y": 0}, "data": datos}  # noqa: E731
        cuerpo = {"nombre": nombre, "descripcion": "", "nodos": [
            nodo("tipo-1", "tipo-documental", {"tipoId": ine}), nodo("operador-1", "operador", {"operador": "tiene_valor", "a": "", "b": ""}),
            nodo("operador-2", "operador", {"operador": "menor_igual", "a": "", "b": ""}), nodo("resultado-final", "resultado-final", {"si": "Cumple", "no": "No", "sin": "Faltan", "alerta": "Cumple con alerta"})],
            "aristas": [cable(1, "tipo-1", "Nombre", "operador-1", "a"), cable(2, "operador-1", "resultado", "resultado-final", "a"), cable(3, "tipo-1", desde, "operador-2", "a"),
                        cable(4, "tipo-1", hasta, "operador-2", "b"), cable(5, "operador-2", "resultado", "resultado-final", "alerta")]}
        r = c.put(f"/procesos/{pid}", json={"tenant": org, "revision": 0, "datos": cuerpo}, headers=cab(adm))
        assert r.status_code == 200, r.text
        return pid

    CREADO, MODIFICADO, PROGRAMA = metadatos_archivo.SALIDAS
    con, sin = proceso("Con metadatos", MODIFICADO, CREADO), proceso("Sin metadatos", "Número", "Nombre")

    def preparado(pid: str, doc: str) -> dict:
        r = c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": exp, "proceso": pid, "documento": doc}, headers=cab(adm))
        assert r.status_code == 200, r.text
        return r.json()["documentos"][0]

    procesos_vistos = {p["id"]: p["datos"] for p in c.get("/procesos/", params={"tenant": org}, headers=cab(adm)).json()["procesos"]}
    rev("el proceso se guarda con esos cables tal cual", [a["sourceHandle"] for a in procesos_vistos[con]["aristas"]][2:4] == [MODIFICADO, CREADO], procesos_vistos[con]["aristas"])
    antes = len(del_almacen)
    p = preparado(con, de)
    rev("preparar los trae, los guardados con la extracción", p["metadatos"] == DICE_EDITADO and len(del_almacen) == antes, p.get("metadatos"))
    rev("…aparte de los campos, que siguen igual", set(p["valores"]) == {"Nombre", "Número"}, p["valores"])
    rev("un archivo que no los trae: los tres en `null`", preparado(con, limpio)["metadatos"] == SIN)
    rev("si el proceso no los usa, no vienen", "metadatos" not in preparado(sin, de))
    r = c.post(f"/expedientes/{exp}/documentos/{protegido}/tipo", json={"tenant": org, "tipo": ine}, headers=cab(adm))
    assert r.status_code == 200, r.text
    rev("uno con contraseña: `null`, no se pudieron leer", preparado(con, protegido)["metadatos"] is None)
    sql("UPDATE r SET metadataJson = JSON_MODIFY(r.metadataJson, '$.archivo', NULL) FROM nexus.extractionRuns r JOIN nexus.documents d ON d.documentId = r.documentId WHERE d.publicId = ?; COMMIT", de)
    antes = len(del_almacen)
    rev("uno procesado antes de que se guardaran: del archivo mismo", preparado(con, de)["metadatos"] == DICE_EDITADO and len(del_almacen) == antes + 1, del_almacen[antes:])
    antes = len(del_almacen)
    preparado(sin, de)
    rev("…y si el proceso no los usa, ni se abre", len(del_almacen) == antes)
    ALMACEN["falla"] = almacen.ErrorAlmacen("El almacén no está disponible")
    p = preparado(con, de)
    ALMACEN["falla"] = None
    rev("si el almacén no contesta, `null` y lo demás sale", p["metadatos"] is None and p["valores"]["Nombre"]["valores"] == ["Laura Montes"], p)
    metadatos_archivo.leer, metadatos_archivo.ESPERA_S = (lambda x: time.sleep(1.5) or SIN), 0.2  # type: ignore[assignment]
    inicio = time.perf_counter()
    p = preparado(con, de)
    tardo = time.perf_counter() - inicio
    metadatos_archivo.leer, metadatos_archivo.ESPERA_S = leer_de_verdad, espera
    rev("si leerlos tarda, no se espera", p["metadatos"] is None and tardo < 1.4, tardo)
    rev("«Alguna fila coincide» acepta uno como valor suelto", [servicio_procesos._lo_que_da_un_campo([], x)[0] for x in metadatos_archivo.SALIDAS] == ["valor"] * 3)

except Exception:  # noqa: BLE001 — una prueba que truena a la mitad no puede decir «Todo bien»
    fallos += 1
    traceback.print_exc()
finally:
    print(f"\n{'Todo bien' if fallos == 0 else f'{fallos} falla(s)'}.")
    sys.exit(1 if fallos else 0)

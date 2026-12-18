"""¿La Búsqueda contesta con los montos como vienen en el documento («$9,048.00»)? (`migraciones/0040_numero_de_un_monto.sql`, `campo_que_no_llega` con JOIN y
`columnas_de_dinero` en `servicios/busqueda.py`; NEX-666 «INC-H03», 2026-12-16)

    .venv/Scripts/python verificar_montos.py

Corre contra el SQL Server desechable de `pruebas_sql.py` (sin Docker se salta y lo dice), con todas las migraciones y con el modelo falseado. El caso es el
del reporte: un expediente con el recibo de pago de una prima, importe «$9,048.00», y la respuesta decía «—». Lo que se prueba:

1. `valorNumero` de `vDatoExtraido` entiende un monto escrito (con «$», comas de miles, PESOS, MXN, M.N., signo y espacios) y deja en NULL lo que no es UNA
   cifra en pesos: dos montos, texto de más, otra moneda, porcentajes, coma decimal, fechas, rangos. Lo que ya era número no cambia, ni cambia `valor`;
2. lo mismo en los valores finales de las ejecuciones (`vValorFinalDeEjecucion`), y solo en los que son números;
3. las sumas, las comparaciones y el orden por monto ya dan lo que deben;
4. `campo_que_no_llega` también ve la consulta con JOIN que fija un campo y pide otro (la primera del reporte), y se calla con los JOIN que sí pueden;
5. `columnas_de_dinero`: cuáles columnas se enseñan con «$», y cuáles no (cuentas, porcentajes, sesiones, la misma llave con otro tipo de dato);
6. de punta a punta, las dos preguntas del reporte: la primera se corrige sola y contesta «$9,048.00» (desde NEX-634, en el servidor, sin otra llamada
   al modelo); la segunda suma 9048 y dice que es dinero;
7. desde un expediente, si la consulta busca en un tipo documental que ese expediente no tiene y no trae nada, se pide otra diciendo cuáles tiene (la segunda
   pregunta, hecha sola, se iba al «Comprobante de domicilio»); si tampoco trae nada, o falla, queda la primera respuesta; y un 0 sí es una respuesta.
"""

import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-montos-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["CORREO_MODO"] = "silencio"
os.environ["DOCAI_PROJECT_ID"] = "proyecto-de-prueba"

import verificacion_comun  # noqa: E402,F401  (fija AUTH_JWT_SECRET)
import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-montos", 14351)

LECTURA = "usrNexusLectura"
CLAVE = "Lec-" + secrets.token_urlsafe(12) + "-9!"
sa = BASE["conectar"]("sa", BASE["sa"], BASE["base"])
k = sa.cursor()
BASE["conectar"]("sa", BASE["sa"]).cursor().execute(
    f"IF SUSER_ID('{LECTURA}') IS NULL CREATE LOGIN {LECTURA} WITH PASSWORD = '{CLAVE}', CHECK_POLICY = ON ELSE ALTER LOGIN {LECTURA} WITH PASSWORD = '{CLAVE}'"
)
k.execute(f"CREATE USER {LECTURA} FOR LOGIN {LECTURA}")
k.execute(f"GRANT SELECT ON SCHEMA::consulta TO {LECTURA}")
ARCHIVO_LECTURA = Path(tempfile.mkdtemp(prefix="montos-lectura-")) / "lectura.env"
ARCHIVO_LECTURA.write_text(f"SQLSERVER_USER={LECTURA}\nSQLSERVER_PASSWORD='{CLAVE}'\n", encoding="utf-8")
os.environ["NEXUS_LECTURA_ENV"] = str(ARCHIVO_LECTURA)

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from db import consulta, tablas  # noqa: E402
from servicios import auth, busqueda, gemini, usuarios  # noqa: E402
from servicios import busqueda_bitacora as bitacora  # noqa: E402

fallos = 0


def rev(descripcion: str, ok: bool, extra: object = "") -> None:
    global fallos
    print(("OK   " if ok else "FALLA") + " " + descripcion + ("" if ok or extra == "" else f"\n      {extra}"))
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n[{t}]")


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


temporal_super = auth.contrasena_temporal()
usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal_super))
bearer_super = con_primer_acceso("super@ejemplo.com", temporal_super, "Cobre-Lento-Azul-47!")
r = c.post("/organizaciones/", json={"nombre": "Alfa", "adminNombre": "Admin", "adminApellidoPaterno": "Alfa", "adminEmail": "rita@ejemplo.com"}, headers=cab(bearer_super))
assert r.status_code == 201, r.text
ORG = r.json()["organizacion"]["guid"]
admin = con_primer_acceso("rita@ejemplo.com", r.json()["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")
RITA = k.execute("SELECT guid FROM nexus.users WHERE email = 'rita@ejemplo.com'").fetchone()[0]


def campo(nombre: str, tipo_dato: str = "texto", cardinalidad: str = "unico", subcampos: list | None = None) -> dict:
    return {"nombre": nombre, "tipoDato": tipo_dato, "descripcion": "", "obligatorio": False, "cardinalidad": cardinalidad, "valoresLista": [], "subcampos": subcampos or []}


def guardar_tipo(tipo_id: str, nombre: str, campos: list) -> None:
    datos = {"nombre": nombre, "descripcion": f"{nombre}.", "estado": "activo", "procesadorId": "proc-" + tipo_id[-6:], "campos": campos}
    r = c.put(f"/tipos-documentales/{tipo_id}", json={"tenant": ORG, "revision": 0, "datos": datos}, headers=cab(admin))
    assert r.status_code == 200, r.text


T_RECIBO, T_POLIZA, T_ASISTENCIA, T_LUZ = "tipo-prueba-recibo-01", "tipo-prueba-poliza-01", "tipo-prueba-asiste-01", "tipo-prueba-domici-01"
guardar_tipo(T_RECIBO, "Recibo de pago de prima", [campo("Contratante"), campo("Importe pagado", "moneda"), campo("Recargo", "moneda"), campo("Total", "moneda"), campo("Fecha de pago", "fecha")])
guardar_tipo(T_POLIZA, "Póliza", [campo("Asegurado"), campo("Total", "numero"), campo("Cobertura", "grupo", "multiple", [campo("Nombre"), campo("Prima", "moneda")])])
guardar_tipo(T_LUZ, "Comprobante de domicilio", [campo("Titular"), campo("Total a pagar", "moneda")])
guardar_tipo(T_ASISTENCIA, "Reporte de asistencia", [campo("Nombre empleado"), campo("Sesiones asistidas", "numero")])


def expediente(nombre: str) -> tuple[str, int]:
    r = c.post("/expedientes/", json={"tenant": ORG, "nombre": nombre}, headers=cab(admin))
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    publico = cuerpo.get("id") or cuerpo["expediente"]["id"]
    return publico, k.execute("SELECT caseId FROM nexus.cases WHERE publicId = ?", publico).fetchone()[0]


def documento(archivo: str, tipo: str, nombre_tipo: str, datos: list[tuple[str, str]], caso: int | None = None) -> str:
    publico = f"documento-{secrets.token_hex(16)}"
    with tablas.transaccion() as cur:
        sha = secrets.token_hex(32)
        cur.execute(
            "INSERT INTO nexus.documents (publicId, tenant, sha256, relativePath, sizeBytes, mime, originalName, channel) OUTPUT INSERTED.documentId VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            publico, ORG, sha, f"{ORG}/{sha[:2]}/{sha[2:4]}/{sha}", 1234, "application/pdf", archivo, "MANUAL",
        )
        doc = cur.fetchone()[0]
        if caso is not None:
            cur.execute("INSERT INTO nexus.caseDocuments (caseId, documentId, addedBy) VALUES (?, ?, ?)", caso, doc, RITA)
        cur.execute(
            "INSERT INTO nexus.extractionRuns (publicId, documentId, documentTypeId, documentTypePublicId, documentTypeName, documentTypeRevision, engine, processorId, "
            "processorVersion, status, errorDetail, confidenceAverage, confidenceMinimum, pageCount, metadataJson, startedAt, createdBy) "
            "OUTPUT INSERTED.runId VALUES (?, ?, NULL, ?, ?, 1, 'document_ai_extractor', 'proc123', NULL, 'ok', NULL, 90, 80, 1, NULL, SYSUTCDATETIME(), 'prueba')",
            f"extraccion-{secrets.token_hex(16)}", doc, tipo, nombre_tipo,
        )
        corrida = cur.fetchone()[0]
        for ruta, valor in datos:
            fila = int(ruta.split("[")[1].split("]")[0]) if "[" in ruta else None
            cur.execute(
                "INSERT INTO nexus.entityFacts (runId, fieldPath, fieldName, recordIndex, valueRaw, valueNormalized, confidence, nullReason, pageNumber) "
                "VALUES (?, ?, ?, ?, ?, ?, 95, NULL, 1)",
                corrida, ruta, ruta.rsplit(".", 1)[-1], fila, valor, valor,
            )
    return publico


# ── [1] El número de un texto ─────────────────────────────────────────────────────────────────────────────────────────────────────────
titulo("1 · valorNumero: un monto como está escrito")
SI = {
    "9048.00": 9048, "0": 0, "-5": -5, "04231076059": 4231076059,  # lo que ya era número
    "$9,048.00": 9048, "$ 25,569.91": 25569.91, "1,138.13": 1138.13, "1,110": 1110, "$281.85": 281.85, "$1,110,000.00": 1110000, "$0.00": 0, "$9048": 9048,
    "$999,999,999,999.99": 999999999999.99, "$466,666.7": 466666.7, " $9,048.00 ": 9048, "$ 9,048.00": 9048, "$.50": 0.5,
    "57,950 PESOS": 57950, "57,950 pesos": 57950, "$9,048.00 MXN": 9048, "MXN $9,048.00": 9048, "$9,048.00 M.N.": 9048, "$9,048.00 M.N": 9048, "$9,048.00 MN": 9048,
    "$9,048.00 Pesos M.N.": 9048, "-$1,200.50": -1200.5, "$-1,200.50": -1200.5, "- $1,200.50": -1200.5, "-1,200.50": -1200.5,
}
NO = [
    "$ //", "$466,666.7 $200,000.00 $333,333.33", "$100,000.00 US dis. each accident", "5,000 UMA", "10%", "52.1%", "MXN", "Pesos", "$", "-",
    "1.234,50", "12,5", "1,23", "1,2345", "1234,567", "0,123", "1,234,56", "12,34,567", "0,123,456", "1234,567,890", "1,234.5.6", "1,000,", ",100", "1,,000",
    "US$9,048.00", "9,048.00 USD", "USD 9,048.00", "€9,048.00", "1 110.00", "$1 110.00", "9,048.00 $", "$$9,048.00", "$5$", "2024-03-15", "15/03/2024", "10-20",
    "1,000-2,000", "$1,000.00-$2,000.00", "Calle 5, 123", "A1,234", "VEINTE PESOS 91/100 M.N.", "12:30", "(1,200.00)", "1e5", "$1e5", "x" * 200, "$1,000.00 " * 10,
]
documento("numeros.pdf", "tipo-prueba-numeros", "Números", [(f"si_{i}", t) for i, t in enumerate(SI)] + [(f"no_{i}", t) for i, t in enumerate(NO)])
con = BASE["conectar"]("sa", BASE["sa"], BASE["base"])
cur = con.cursor()
cur.execute("EXEC sp_set_session_context N'organizacion', ?, @read_only = 1", ORG)
leidos = {f[0]: (f[1], f[2]) for f in cur.execute("SELECT campo, valorNumero, valor FROM consulta.vDatoExtraido WHERE tipoDocumental = N'Números'").fetchall()}
mal = [(t, leidos[f"si_{i}"][0]) for i, t in enumerate(SI) if leidos[f"si_{i}"][0] is None or abs(float(leidos[f"si_{i}"][0]) - list(SI.values())[i]) > 1e-6]
rev(f"{len(SI)} montos y números escritos de formas distintas dan su número", not mal, mal)
mal = [(t[:40], leidos[f"no_{i}"][0]) for i, t in enumerate(NO) if leidos[f"no_{i}"][0] is not None]
rev(f"{len(NO)} textos que no son UNA cifra en pesos se quedan sin número", not mal, mal)
rev("el valor sigue siendo el texto del documento", leidos["si_4"][1] == "$9,048.00" and leidos["si_5"][1] == "$ 25,569.91", leidos["si_4"])

# ── [2] Los valores finales ───────────────────────────────────────────────────────────────────────────────────────────────────────────
titulo("2 · Los valores finales de una ejecución")
E1, CASO1 = expediente("Cobro de la póliza")
ejecucion = f"ejecucion-{secrets.token_hex(16)}"
with tablas.transaccion() as cur2:
    cur2.execute(
        "INSERT INTO nexus.processRuns (publicId, tenant, caseId, caseName, processId, processName, processRevision, outcomeCase, outcomeText, status, "
        "detailJson, definitionJson, executedAt, executedBy) OUTPUT INSERTED.processRunId VALUES (?, ?, ?, 'Cobro', 'proceso-1', 'Cobros', 1, 'si', 'Aprobado', 'completa', '{}', '{}', SYSUTCDATETIME(), ?)",
        ejecucion, ORG, CASO1, RITA,
    )
    corrida = cur2.fetchone()[0]
    for i, (nombre, forma, familia, estado, texto) in enumerate([
        ("Monto", "valor", "numero", "listo", "$38,744.00"), ("Meses", "valor", "numero", "listo", "12"), ("Clave", "valor", "texto", "listo", "1,234"),
        ("Falta", "valor", "numero", "sin_valores", None), ("Dos", "valor", "numero", "listo", "$1,000.00 $2,000.00"),
    ], 1):
        cur2.execute(
            "INSERT INTO nexus.processRunFinalValues (processRunId, position, nodeId, name, kind, family, status, valueText, valueJson, origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'x')",
            corrida, i, f"valor-final-{i}", nombre, forma, familia, estado, texto,
        )
finales = {f[0]: (float(f[1]) if f[1] is not None else None, f[2]) for f in cur.execute("SELECT valorFinal, valorNumero, valor FROM consulta.vValorFinalDeEjecucion").fetchall()}
rev("«$38,744.00» ya es 38744 y su texto no cambia; un número sigue igual", finales.get("Monto") == (38744.0, "$38,744.00") and finales.get("Meses") == (12.0, "12"), finales)
rev("un texto no se vuelve número, ni lo que faltó, ni dos montos juntos", [finales.get(x, (0,))[0] for x in ("Clave", "Falta", "Dos")] == [None, None, None], finales)

# ── [3] Sumar, comparar y ordenar ─────────────────────────────────────────────────────────────────────────────────────────────────────
titulo("3 · Sumar, comparar y ordenar montos")
D_LAURA = documento("recibo-laura.pdf", T_RECIBO, "Recibo de pago de prima", [("contratante", "Laura Prueba Soto"), ("importe_pagado", "$9,048.00"), ("recargo", "$0.00"), ("fecha_de_pago", "2026-10-05")], CASO1)
documento("recibo-raul.pdf", T_RECIBO, "Recibo de pago de prima", [("contratante", "Raúl Prueba Mora"), ("importe_pagado", "$12,595.34"), ("recargo", "$151.00"), ("fecha_de_pago", "2026-10-06")])
documento("recibo-ines.pdf", T_RECIBO, "Recibo de pago de prima", [("contratante", "Inés Prueba Gil"), ("importe_pagado", "850.50"), ("fecha_de_pago", "2026-10-07")])
documento("poliza.pdf", T_POLIZA, "Póliza", [("asegurado", "Laura Prueba Soto"), ("total", "3"), ("cobertura[1].nombre", "Vida"), ("cobertura[1].prima", "$1,000.00"), ("cobertura[2].nombre", "Gastos"), ("cobertura[2].prima", "$2,500.50")])
E2, CASO2 = expediente("La casa de Raúl")  # el «Comprobante de domicilio» sí está en la organización, en OTRO expediente
documento("luz.pdf", T_LUZ, "Comprobante de domicilio", [("titular", "Raúl Prueba Mora"), ("total_a_pagar", "$612.00")], CASO2)
documento("asistencia.pdf", T_ASISTENCIA, "Reporte de asistencia", [("nombre_empleado", "Laura Prueba Soto"), ("sesiones_asistidas", "12")])


def correr(sql: str, exp: str | None = None) -> list[list]:
    return [[busqueda._valor_json(v) for v in f] for f in consulta.consultar(ORG, busqueda.revisar(sql), expediente=exp).filas]


rev("la suma de los importes", correr("SELECT SUM(valorNumero) AS [Total] FROM consulta.vDatoExtraido WHERE campo = 'importe_pagado'") == [[22493.84]])
rev("los que pagaron más de 9,000, de mayor a menor (como número: el 12 mil va antes que el 9 mil)",
    correr("SELECT valor FROM consulta.vDatoExtraido WHERE campo = 'importe_pagado' AND valorNumero > 9000 ORDER BY valorNumero DESC") == [["$12,595.34"], ["$9,048.00"]])
rev("las primas de un grupo que se repite", correr("SELECT SUM(valorNumero) AS [Prima] FROM consulta.vDatoExtraido WHERE campo LIKE 'cobertura[%].prima'") == [[3500.5]])

# ── [4] El JOIN que no puede traer lo que pide ────────────────────────────────────────────────────────────────────────────────────────
titulo("4 · campo_que_no_llega con JOIN")
DEL_REPORTE = (
    "SELECT TOP (200) d.documento, d.archivo AS [Archivo], MAX(CASE WHEN de.campo = 'importe_pagado' THEN de.valor END) AS [Monto de la prima] "
    "FROM consulta.vDocumentoDeExpediente d JOIN consulta.vDatoExtraido de ON d.documento = de.documento WHERE de.tipoDocumental = 'Recibo de pago de prima' "
    "AND de.campo = 'contratante' AND de.valor LIKE '%Laura%Prueba%' GROUP BY d.documento, d.archivo"
)
rev("sin la revisión, la del reporte corre y sale vacía (por eso nadie se enteraba)",
    [f[2] for f in [[busqueda._valor_json(v) for v in f] for f in consulta.consultar(ORG, DEL_REPORTE).filas]] == [None])
for que, sql, dice in (
    ("la del reporte", DEL_REPORTE, "'importe_pagado'"),
    ("con LEFT JOIN", DEL_REPORTE.replace(" JOIN ", " LEFT JOIN "), "'importe_pagado'"),
    ("con los campos sin alias (solo una de las fuentes los tiene)", DEL_REPORTE.replace("de.campo", "campo"), "'importe_pagado'"),
    ("con el alias en otras mayúsculas", DEL_REPORTE.replace("WHEN de.campo", "WHEN DE.campo"), "'importe_pagado'"),
    ("con nombreCampo fuera del WHERE", DEL_REPORTE.replace("WHEN de.campo", "WHEN de.nombreCampo"), "'importe_pagado'"),
    ("dos campos a la vez del mismo alias", "SELECT d.documento FROM consulta.vDocumentoDeExpediente d JOIN consulta.vDatoExtraido de ON d.documento = de.documento WHERE de.campo = 'contratante' AND de.campo = 'recargo'", "a la vez"),
):
    motivo = busqueda.campo_que_no_llega(sql)
    rev(f"avisa: {que}", motivo is not None and dice in motivo and "HAVING" in motivo, motivo)
for que, sql in (
    ("los datos consigo mismos, cada campo de su alias", "SELECT s.valor AS [Importe] FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento WHERE n.campo = 'contratante' AND n.valor LIKE '%Laura%' AND s.campo = 'importe_pagado'"),
    ("…y con el CASE en el otro alias", "SELECT MAX(CASE WHEN s.campo = 'importe_pagado' THEN s.valor END) AS [Importe] FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento WHERE n.campo = 'contratante' AND n.valor LIKE '%Laura%' GROUP BY s.documento"),
    ("con los dos campos en el WHERE", DEL_REPORTE.replace("de.campo = 'contratante' AND de.valor LIKE '%Laura%Prueba%'", "de.campo IN ('contratante', 'importe_pagado')")),
    ("sin filtrar campo (las condiciones en el HAVING)", DEL_REPORTE.replace(" AND de.campo = 'contratante' AND de.valor LIKE '%Laura%Prueba%'", "") + " HAVING MAX(CASE WHEN de.campo = 'contratante' THEN de.valor END) LIKE '%Laura%'"),
    ("un alias entre corchetes, que no se sabe leer", DEL_REPORTE.replace("WHERE de.tipoDocumental", "WHERE [de].campo <> 'x' AND de.tipoDocumental")),
    ("con APPLY", DEL_REPORTE.replace("JOIN consulta.vDatoExtraido de ON d.documento = de.documento", "CROSS APPLY (SELECT * FROM consulta.vDatoExtraido x WHERE x.documento = d.documento) de")),
    ("con APPLY sin otro SELECT", DEL_REPORTE.replace(" WHERE ", " CROSS APPLY (VALUES (de.valor)) y(otro) WHERE ", 1)),
    ("con OR en el WHERE", DEL_REPORTE.replace("AND de.valor LIKE", "OR de.valor LIKE")),
):
    motivo = busqueda.campo_que_no_llega(sql)
    rev(f"calla: {que}", motivo is None, motivo)

# ── [5] Qué columnas son dinero ───────────────────────────────────────────────────────────────────────────────────────────────────────
titulo("5 · columnas_de_dinero")
CAT = busqueda.catalogo_de(ORG)
V = "consulta.vDatoExtraido"
for que, sql, cuantas, esperado in (
    ("la suma de un campo de moneda que filtra el WHERE", f"SELECT SUM(valorNumero) AS [Total pagado] FROM {V} WHERE campo = 'importe_pagado'", 1, [0]),
    ("…aunque una subconsulta filtre otro campo (la segunda del reporte)", f"SELECT SUM(valorNumero) AS [Total pagado] FROM {V} WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'importe_pagado' AND documento IN (SELECT documento FROM {V} WHERE campo = 'contratante' AND valor LIKE '%Laura%')", 1, [0]),
    ("…y aunque la subconsulta vaya antes", f"SELECT SUM(valorNumero) FROM {V} WHERE documento IN (SELECT documento FROM {V} WHERE (campo = 'contratante')) AND campo = 'importe_pagado'", 1, [0]),
    ("cada columna por el campo de su CASE", f"SELECT documento, MAX(CASE WHEN campo = 'contratante' THEN valor END) AS [C], MAX(CASE WHEN campo = 'importe_pagado' THEN valorNumero END) AS [I], MAX(CASE WHEN campo = 'fecha_de_pago' THEN valorFecha END) AS [F] FROM {V} GROUP BY documento", 4, [2]),
    ("lo que suman dos campos de moneda", f"SELECT SUM(CASE WHEN campo = 'importe_pagado' THEN valorNumero ELSE 0 END) + SUM(CASE WHEN campo IN ('recargo') THEN valorNumero ELSE 0 END) AS [T] FROM {V}", 1, [0]),
    ("el subcampo de un grupo que se repite, con su índice como lo deja el servidor", f"SELECT fila, MAX(CASE WHEN campo LIKE 'cobertura[[]%].prima' THEN valorNumero END) AS [Prima] FROM {V} GROUP BY documento, fila", 2, [1]),
    ("…o por nombreCampo", f"SELECT SUM(valorNumero) AS [Prima] FROM {V} WHERE nombreCampo = 'prima'", 1, [0]),
    ("los datos consigo mismos: cuenta el campo del alias del número", f"SELECT SUM(s.valorNumero) AS [T] FROM {V} n JOIN {V} s ON s.documento = n.documento AND s.campo = 'importe_pagado' WHERE n.campo = 'contratante' AND n.valor LIKE '%Laura%'", 1, [0]),
    ("con TOP, DISTINCT y un CAST", f"SELECT DISTINCT TOP (5) CAST(valorNumero AS decimal(10, 2)) AS [I], archivo FROM {V} WHERE campo = 'importe_pagado'", 2, [0]),
    ("con columnas de un conector al final", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE campo = 'importe_pagado'", 3, [0]),
    ("con las llaves como columnas (lo que reescribe el servidor)", f"WITH llaves_como_columnas AS (SELECT documento AS _doc, MAX(CASE WHEN campo = 'importe_pagado' THEN valorNumero END) AS [importe_pagado] FROM {V} GROUP BY documento) SELECT SUM(importe_pagado) AS [T], archivo FROM {V} JOIN llaves_como_columnas ON llaves_como_columnas._doc = {V}.documento WHERE campo = 'contratante' GROUP BY archivo", 2, [0]),
    ("una llave que es moneda en un tipo y número en otro: con su tipo en la consulta, sí", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'total'", 1, [0]),
    ("…con el otro tipo, no", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE tipoDocumental = 'Póliza' AND campo = 'total'", 1, []),
    ("…y sin decir cuál, no", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE campo = 'total'", 1, []),
    ("un campo que no es de moneda", f"SELECT SUM(valorNumero) AS [S] FROM {V} WHERE campo = 'sesiones_asistidas'", 1, []),
    ("moneda y sesiones sumadas", f"SELECT SUM(valorNumero) AS [S] FROM {V} WHERE campo IN ('sesiones_asistidas', 'importe_pagado')", 1, []),
    ("contar montos", f"SELECT COUNT(valorNumero) AS [N] FROM {V} WHERE campo = 'importe_pagado'", 1, []),
    ("un porcentaje de montos", f"SELECT 100 * SUM(CASE WHEN campo = 'recargo' THEN valorNumero END) / SUM(CASE WHEN campo = 'importe_pagado' THEN valorNumero END) AS [%] FROM {V}", 1, []),
    ("cuántas veces cabe un monto en otro", f"SELECT SUM(CASE WHEN campo = 'importe_pagado' THEN valorNumero END) / SUM(CASE WHEN campo = 'recargo' THEN valorNumero END) AS [Veces] FROM {V}", 1, []),
    ("un promedio por cuenta hecho a mano", f"SELECT CAST(SUM(valorNumero) AS float) / COUNT(*) AS [P] FROM {V} WHERE campo = 'importe_pagado'", 1, []),
    ("comparar montos (un 1 o un 0)", f"SELECT CASE WHEN SUM(valorNumero) > 1000 THEN 1 ELSE 0 END AS [Pasa] FROM {V} WHERE campo = 'importe_pagado'", 1, []),
    ("el texto del monto (ya trae su «$»)", f"SELECT valor AS [I] FROM {V} WHERE campo = 'importe_pagado'", 1, []),
    ("un número sin decir de qué campo", f"SELECT valorNumero FROM {V}", 1, []),
    ("SELECT *", f"SELECT * FROM {V} WHERE campo = 'importe_pagado'", 18, []),
    ("dos SELECT unidos", f"SELECT SUM(valorNumero) FROM {V} WHERE campo = 'importe_pagado' UNION ALL SELECT 1 FROM {V}", 1, []),
    ("dos totales de moneda unidos, uno por tipo documental", f"SELECT 'Recibo' AS [Tipo documental], SUM(valorNumero) AS [Total] FROM {V} WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'importe_pagado' UNION ALL SELECT 'Luz' AS [Tipo documental], SUM(valorNumero) AS [Total] FROM {V} WHERE tipoDocumental = 'Comprobante de domicilio' AND campo = 'total_a_pagar' ORDER BY [Total] DESC", 2, [1]),
    ("…con UNION a secas y tres partes", " UNION ".join(f"SELECT '{n}' AS [Q], SUM(valorNumero) AS [T] FROM {V} WHERE campo = 'importe_pagado'" for n in "abc"), 2, [1]),
    ("…la misma llave, moneda en un tipo y número en el otro: no", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'total' UNION ALL SELECT SUM(valorNumero) FROM {V} WHERE tipoDocumental = 'Póliza' AND campo = 'total'", 1, []),
    ("…un monto y unas sesiones en la misma columna: no", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE campo = 'importe_pagado' UNION ALL SELECT SUM(valorNumero) FROM {V} WHERE campo = 'sesiones_asistidas'", 1, []),
    ("…un UNION escrito dentro de un texto no parte nada", f"SELECT SUM(valorNumero) AS [T] FROM {V} WHERE campo = 'importe_pagado' AND archivo <> 'a UNION ALL b'", 1, [0]),
    ("sin documentos (solo el conector)", busqueda.busqueda_conectores.SIN_DOCUMENTOS, 2, []),
):
    sale = busqueda.columnas_de_dinero(sql, ["x"] * cuantas, CAT)
    rev(f"{que} → {esperado}", sale == esperado, sale)

# ── [6] De punta a punta ──────────────────────────────────────────────────────────────────────────────────────────────────────────────
titulo("6 · Las dos preguntas del reporte")
pedidos: list[str] = []
guion: list[dict] = []


async def llamar_falso(url, headers, cuerpo, timeout):
    if url.endswith(":predict"):
        n = cuerpo["parameters"]["outputDimensionality"]
        return 200, {"predictions": [{"embeddings": {"values": [1.0] + [0.0] * (n - 1), "statistics": {"token_count": 5}}} for _ in cuerpo["instances"]]}
    pedidos.append(cuerpo["contents"][0]["parts"][0]["text"])
    if isinstance(guion[0], int):
        return guion.pop(0), {"error": {"status": "X", "message": "falla de prueba"}}
    return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(guion.pop(0), ensure_ascii=False)}]}, "finishReason": "STOP"}]}


gemini._llamar = llamar_falso
gemini._token = lambda: "token-falso"
bitacora.reusable = lambda *a, **k: None


def preguntar(pregunta: str, *respuestas, exp: str | None = None) -> dict:
    guion[:] = list(respuestas)
    pedidos.clear()
    r = c.post("/busqueda/preguntar", json={"tenant": ORG, "pregunta": pregunta, **({"expediente": exp} if exp else {})}, headers=cab(admin))
    assert r.status_code == 200, r.text
    return r.json()


BUENA = (
    "SELECT documento, archivo AS [Archivo], MAX(CASE WHEN campo = 'importe_pagado' THEN valor END) AS [Monto de la prima] FROM consulta.vDatoExtraido "
    "WHERE tipoDocumental = 'Recibo de pago de prima' GROUP BY documento, archivo HAVING MAX(CASE WHEN campo = 'contratante' THEN valor END) LIKE '%Laura%Prueba%'"
)
r = preguntar("cuál es el monto de la prima que pagó laura prueba", {"consulta": DEL_REPORTE, "explicacion": "Busqué los recibos."}, {"consulta": BUENA}, exp=E1)
rev("la primera, desde su expediente: se corrige sola y contesta «$9,048.00»", r["filas"] == [[D_LAURA, "recibo-laura.pdf", "$9,048.00"]] and r["intentos"] == 1, r["filas"])
# NEX-634 «BS-09» (2026-12-17): ya no se le devuelve al modelo (antes, segunda vuelta con «no llegan»): la condición del contratante pasa al HAVING en el
# servidor (`campo_al_having`), que es lo que él escribía.
rev("…en el servidor, sin otra llamada al modelo: la condición del contratante pasó al HAVING",
    len(pedidos) == 1 and "HAVING MAX(CASE WHEN de.campo = 'contratante' AND de.valor LIKE '%Laura%Prueba%' THEN 1 ELSE 0 END) = 1" in r["consulta"], r["consulta"])
rev("…y su columna es texto: no se le pone otro «$»", r["columnasDinero"] == [], r["columnasDinero"])
SUMA = (
    "SELECT SUM(valorNumero) AS [Total pagado] FROM consulta.vDatoExtraido WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'importe_pagado' AND documento IN "
    "(SELECT documento FROM consulta.vDatoExtraido WHERE tipoDocumental = 'Recibo de pago de prima' AND campo = 'contratante' AND valor LIKE '%Laura%Prueba%Soto%')"
)
r = preguntar("¿Cuánto pagó Laura Prueba Soto en total por su recibo?", {"consulta": SUMA, "explicacion": "Sumé los montos."}, exp=E1)
rev("la segunda: suma 9048 a la primera y dice que es dinero", r["filas"] == [[9048]] and r["columnasDinero"] == [0] and r["intentos"] == 1, (r["filas"], r["columnasDinero"]))
r = preguntar("¿Cuántas sesiones asistió Laura?", {"consulta": "SELECT SUM(valorNumero) AS [Sesiones] FROM consulta.vDatoExtraido WHERE campo = 'sesiones_asistidas'", "explicacion": "x"})
rev("unas sesiones no son dinero", r["filas"] == [[12]] and r["columnasDinero"] == [], r["columnasDinero"])
bitacora.reusable = lambda *a, **k: {"id": "pregunta-x", "consulta": SUMA, "explicacion": "Sumé los montos.", "origen": "anterior", "sugerencias": [], "conector": None}
r = preguntar("¿Cuánto pagó Laura Prueba Soto en total por su recibo?", exp=E1)
rev("la misma pregunta otra vez reusa su consulta y también lo dice", r["filas"] == [[9048]] and r["columnasDinero"] == [0] and r["origen"] == "anterior", r)
bitacora.reusable = lambda *a, **k: {"id": "pregunta-y", "consulta": DEL_REPORTE, "explicacion": "Busqué.", "origen": "anterior", "sugerencias": [], "conector": None}
r = preguntar("cuál es el monto de la prima que pagó laura prueba", {"consulta": BUENA, "explicacion": "Busqué los recibos."}, exp=E1)
rev("y una consulta guardada que salía vacía ya no se reusa: se le pregunta al modelo", r["filas"] == [[D_LAURA, "recibo-laura.pdf", "$9,048.00"]] and r["origen"] == "modelo", r)
original = busqueda.columnas_de_dinero
busqueda.columnas_de_dinero = lambda *a: 1 / 0
bitacora.reusable = lambda *a, **k: None
r = preguntar("¿Cuánto pagó Laura Prueba Soto en total?", {"consulta": SUMA, "explicacion": "x"}, exp=E1)
rev("si esa ayuda fallara, la respuesta sale igual (sin el «$»)", r["filas"] == [[9048]] and r["columnasDinero"] == [], r)
busqueda.columnas_de_dinero = original

# ── [7] Un tipo que el expediente no tiene ────────────────────────────────────────────────────────────────────────────────────────────
titulo("7 · Buscar en un tipo documental que el expediente no tiene")
for que, sql, esperado in (
    ("por nombre", f"SELECT 1 FROM {V} WHERE tipoDocumental = 'Comprobante de domicilio'", ["Comprobante de domicilio"]),
    ("por su id", f"SELECT 1 FROM {V} d WHERE d.tipoDocumentalId = '{T_LUZ}'", ["Comprobante de domicilio"]),
    ("en una lista, sin repetir", f"SELECT 1 FROM {V} WHERE tipoDocumental IN (N'Póliza', 'Comprobante de domicilio') OR tipoDocumentalId IN ('{T_LUZ}')", ["Póliza", "Comprobante de domicilio"]),
    ("un id que no es de la organización, o sin tipo", f"SELECT tipoDocumental FROM {V} WHERE tipoDocumentalId = 'tipo-x' AND tipoDocumental LIKE '%domicilio%' AND valor = 'tipoDocumental = ''Póliza'''", []),
):
    sale = busqueda.tipos_que_busca(sql, CAT)
    rev(f"tipos_que_busca: {que}", sale == esperado, sale)
EN_LUZ = f"SELECT 1 FROM {V} WHERE tipoDocumental = 'Comprobante de domicilio'"
motivo = busqueda.tipo_que_no_esta(EN_LUZ, CAT, ["Póliza", "Recibo de pago de prima"])
rev("tipo_que_no_esta: dice qué buscó y qué hay", motivo and "busca en «Comprobante de domicilio»" in motivo and "«Póliza», «Recibo de pago de prima»" in motivo, motivo)
rev("…y calla si está, aunque con otros acentos o mayúsculas", busqueda.tipo_que_no_esta(EN_LUZ, CAT, ["COMPROBANTE DE DOMICILIO"]) is None)
rev("…si al menos uno de los que busca está", busqueda.tipo_que_no_esta(f"SELECT 1 FROM {V} WHERE tipoDocumental IN ('Póliza', 'Comprobante de domicilio')", CAT, ["Poliza"]) is None)
rev("…si no busca por tipo, o del expediente no se sabe ninguno", busqueda.tipo_que_no_esta(f"SELECT 1 FROM {V}", CAT, ["Póliza"]) is None and busqueda.tipo_que_no_esta(EN_LUZ, CAT, []) is None)

SUMA_LUZ = (
    "SELECT SUM(valorNumero) AS [Total pagado] FROM consulta.vDatoExtraido WHERE tipoDocumental = 'Comprobante de domicilio' AND campo = 'total_a_pagar' AND documento IN "
    "(SELECT documento FROM consulta.vDatoExtraido WHERE campo = 'titular' AND valor LIKE '%Laura%')"
)
EQUIVOCADA = {"consulta": SUMA_LUZ, "explicacion": "Sumé los comprobantes de domicilio de Laura."}
r = preguntar("¿Cuánto pagó Laura en total por su recibo?", EQUIVOCADA, {"consulta": SUMA}, exp=E1)
rev("busca en el recibo, que sí está: 9048", r["filas"] == [[9048]] and r["intentos"] == 2 and r["columnasDinero"] == [0], r)
rev("…y la explicación dice dónde buscó de verdad", "Recibo de pago de prima" in r["explicacion"] and "domicilio" not in r["explicacion"], r["explicacion"])
rev("…al modelo se le dijeron los tipos del expediente, y ningún dato suyo", "Los que tiene son: «Recibo de pago de prima»." in pedidos[-1] and "9,048" not in pedidos[-1] and "recibo-laura" not in pedidos[-1], pedidos[-1][-700:])
r = preguntar("¿Cuánto debe Laura de luz?", EQUIVOCADA, {"consulta": SUMA_LUZ}, exp=E1)
rev("si la segunda tampoco trae nada, queda la primera con su explicación", r["filas"] == [[None]] and r["intentos"] == 2 and r["explicacion"] == EQUIVOCADA["explicacion"], r)
for que, segunda in (("el modelo dice que no se puede", {"consulta": None, "noSePuede": "No hay."}), ("el modelo falla", 500), ("la segunda no pasa la revisión", {"consulta": "DELETE FROM x"}), ("la base rechaza la segunda", {"consulta": "SELECT noexiste FROM consulta.vDatoExtraido"})):
    r = preguntar("¿Cuánto debe Laura de luz?", EQUIVOCADA, *([segunda] * 4), exp=E1)
    rev(f"si {que}, también", r["filas"] == [[None]] and r["explicacion"] == EQUIVOCADA["explicacion"], r)
r = preguntar("¿Cuántos comprobantes de domicilio hay?", {"consulta": "SELECT COUNT(*) AS [N] FROM consulta.vDatoExtraido WHERE tipoDocumental = 'Comprobante de domicilio'", "explicacion": "x"}, exp=E1)
rev("un 0 es una respuesta: no se pide otra", r["filas"] == [[0]] and r["intentos"] == 1, r)
r = preguntar("¿Cuánto pagó Inés?", {"consulta": SUMA.replace("%Laura%Prueba%Soto%", "%Inés%"), "explicacion": "x"}, exp=E1)
rev("el tipo sí está y la persona no: no se pide otra", r["filas"] == [[None]] and r["intentos"] == 1, r)
r = preguntar("¿Cuánto debe Laura de luz?", EQUIVOCADA, exp=E2)
rev("desde el expediente que sí tiene ese tipo, tampoco se pide otra", r["filas"] == [[None]] and r["intentos"] == 1, r)
r = preguntar("¿Cuánto pagó Laura en total por su recibo?", EQUIVOCADA)
rev("fuera de un expediente, tampoco", r["filas"] == [[None]] and r["intentos"] == 1, r)
buena_consulta = busqueda.CONSULTA_TIPOS_DEL_EXPEDIENTE
busqueda.CONSULTA_TIPOS_DEL_EXPEDIENTE = "SELECT x FROM consulta.vNoExiste"
r = preguntar("¿Cuánto debe Laura de luz?", EQUIVOCADA, exp=E1)
rev("si no se pudieran ver los tipos del expediente, queda la respuesta que había", r["filas"] == [[None]] and r["intentos"] == 1, r)
busqueda.CONSULTA_TIPOS_DEL_EXPEDIENTE = buena_consulta

print()
print("TODO BIEN" if fallos == 0 else f"FALLARON {fallos}")
sys.exit(1 if fallos else 0)

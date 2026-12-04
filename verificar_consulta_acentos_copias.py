"""¿La búsqueda en lenguaje natural ya no distingue acentos y cuenta una vez el archivo idéntico? (`migraciones/0024_consulta_sin_acentos_ni_copias.sql`;
NEX-626 «BS-01», NEX-627 «BS-02», NEX-628 «BS-03», 2026-12-04)

    .venv/Scripts/python verificar_consulta_acentos_copias.py

Corre contra el SQL Server desechable de `pruebas_sql.py` (sin Docker se salta y lo dice), con todas las migraciones. Se siembra la organización Alfa con
dos expedientes de capacitación y otro vacío, y la organización Beta, y se miran las vistas `consulta.*` como las mira la búsqueda: con
`SESSION_CONTEXT(N'organizacion')` (y, desde un expediente, `SESSION_CONTEXT(N'expediente')`) fijado. Lo que se prueba:

1. BS-01: el dato está guardado SIN acentos («Maria Fernanda Lopez Ruiz») y se encuentra preguntando con ellos, sin ellos y en otras mayúsculas, con `=`, con
   `LIKE` y dentro de un `MAX(CASE …)`; también por archivo, tipo documental y nombre del campo. La intercalación de la columna manda sobre la del literal;
2. BS-02: el mismo archivo (mismos bytes) subido a dos expedientes cuenta UNA vez: la suma de sesiones de Carlos da 12 y no 24, cada empleado sale una vez en
   una lista, y `copias` dice cuántas veces se subió; un archivo con el MISMO nombre pero OTROS bytes (otro periodo) no se confunde con el primero;
3. BS-03: la misma pregunta con el nombre completo o parcial da el mismo valor (los dos criterios caen en un solo documento);
4. desde un expediente: se ve la copia de ESE expediente (no «la primera»), con `copias` = 1; en uno vacío, nada;
5. el aislamiento no cambia: sin organización nada, con la de Beta solo lo suyo;
6. mismas columnas que antes y `copias` al final.
"""

import os
import secrets
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-consulta-copias-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["CORREO_MODO"] = "silencio"
os.environ["DOCAI_PROJECT_ID"] = "proyecto-de-prueba"

import verificacion_comun  # noqa: E402,F401  (fija AUTH_JWT_SECRET)
import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-consulta-copias", 14349)

sa = BASE["conectar"]("sa", BASE["sa"], BASE["base"])
k = sa.cursor()

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from db import tablas  # noqa: E402
from servicios import auth, usuarios  # noqa: E402

fallos = 0


def rev(descripcion: str, ok: bool, extra: str = "") -> None:
    global fallos
    print(("OK   " if ok else "FALLA") + " " + descripcion + ("" if ok or not extra else f"\n      {extra}"))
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


def crear_organizacion(bearer_super: str, nombre: str, correo: str, contrasena: str) -> tuple[str, str]:
    r = c.post("/organizaciones/", json={"nombre": nombre, "adminNombre": "Admin", "adminApellidoPaterno": nombre, "adminEmail": correo}, headers=cab(bearer_super))
    assert r.status_code == 201, r.text
    return r.json()["organizacion"]["guid"], con_primer_acceso(correo, r.json()["contrasenaTemporal"], contrasena)


temporal_super = auth.contrasena_temporal()
usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal_super))
bearer_super = con_primer_acceso("super@ejemplo.com", temporal_super, "Cobre-Lento-Azul-47!")
ORG_A, a_admin = crear_organizacion(bearer_super, "Alfa", "rita@ejemplo.com", "Rumbo-Sereno-Azul-47!")
ORG_B, b_admin = crear_organizacion(bearer_super, "Beta", "beto@ejemplo.com", "Rumbo-Sereno-Rojo-48!")
RITA = k.execute("SELECT guid FROM nexus.users WHERE email = 'rita@ejemplo.com'").fetchone()[0]


def expediente(bearer: str, tenant: str, nombre: str) -> str:
    r = c.post("/expedientes/", json={"tenant": tenant, "nombre": nombre}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    cuerpo = r.json()
    return cuerpo.get("id") or cuerpo["expediente"]["id"]


def documento(tenant: str, caso: str, archivo: str, nombre_tipo: str, datos: dict, sha: str | None = None) -> str:
    """Un documento extraído dentro de un expediente; `sha` repetido = los mismos bytes. Devuelve su id público."""
    with tablas.transaccion() as cur:
        publico = f"documento-{secrets.token_hex(16)}"
        sha = sha or secrets.token_hex(32)
        cur.execute(
            "INSERT INTO nexus.documents (publicId, tenant, sha256, relativePath, sizeBytes, mime, originalName, channel) OUTPUT INSERTED.documentId VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            publico, tenant, sha, f"{tenant}/{sha[:2]}/{sha[2:4]}/{sha}", 1234, "application/pdf", archivo, "MANUAL",
        )
        doc = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO nexus.extractionRuns (publicId, documentId, documentTypeId, documentTypePublicId, documentTypeName, documentTypeRevision, engine, processorId, "
            "processorVersion, status, errorDetail, confidenceAverage, confidenceMinimum, pageCount, metadataJson, startedAt, createdBy) "
            "OUTPUT INSERTED.runId VALUES (?, ?, NULL, ?, ?, 1, 'document_ai_extractor', 'proc123', NULL, 'ok', NULL, 90, 80, 1, NULL, SYSUTCDATETIME(), 'prueba')",
            f"extraccion-{secrets.token_hex(16)}", doc, "tipo-prueba-" + nombre_tipo[:3].lower(), nombre_tipo,
        )
        corrida = cur.fetchone()[0]
        for ruta, valor in datos.items():
            cur.execute(
                "INSERT INTO nexus.entityFacts (runId, fieldPath, fieldName, recordIndex, valueRaw, valueNormalized, confidence, nullReason, pageNumber) "
                "VALUES (?, ?, ?, NULL, ?, ?, 95, NULL, 1)",
                corrida, ruta, ruta, valor, valor,
            )
        cur.execute("SELECT caseId FROM nexus.cases WHERE publicId = ?", caso)
        cur.execute("INSERT INTO nexus.caseDocuments (caseId, documentId, addedBy) VALUES (?, ?, ?)", cur.fetchone()[0], doc, RITA)
    return publico


E1 = expediente(a_admin, ORG_A, "Capacitacion Persona 2")
E2 = expediente(a_admin, ORG_A, "PRUEBA-E2E Persona 2")
E_VACIO = expediente(a_admin, ORG_A, "Vacío")
E_BETA = expediente(b_admin, ORG_B, "Expediente de Beta")

SHA_CARLOS = secrets.token_hex(32)
D_CARLOS_1 = documento(ORG_A, E1, "Asistencia_Persona2.pdf", "Capacitación", {"nombre_empleado": "Carlos Alberto Medina Ortega", "sesiones": "12"}, SHA_CARLOS)
D_CARLOS_2 = documento(ORG_A, E2, "Asistencia_Persona2.pdf", "Capacitación", {"nombre_empleado": "Carlos Alberto Medina Ortega", "sesiones": "12"}, SHA_CARLOS)
D_CARLOS_OTRO = documento(ORG_A, E1, "Asistencia_Persona2.pdf", "Capacitación", {"nombre_empleado": "Carlos Alberto Medina Ortega", "sesiones": "5"})  # mismo nombre, OTROS bytes
D_MARIA = documento(ORG_A, E1, "Asistencia_Persona1.pdf", "Capacitación", {"nombre_empleado": "Maria Fernanda Lopez Ruiz", "numero_empleado": "QU-004582", "sesiones": "9"})
D_AJENO = documento(ORG_B, E_BETA, "Asistencia_Beta.pdf", "Capacitación", {"nombre_empleado": "Maria Fernanda Lopez Ruiz", "sesiones": "99"})


def ve(organizacion: str | None, sql: str, expediente_id: str | None = None) -> list:
    """Corre `sql` como la búsqueda: con la organización (y el expediente) fijados en la sesión, de solo lectura."""
    con = BASE["conectar"]("sa", BASE["sa"], BASE["base"])
    cur = con.cursor()
    try:
        if organizacion:
            cur.execute("EXEC sp_set_session_context N'organizacion', ?, @read_only = 1", organizacion)
        if expediente_id:
            cur.execute("EXEC sp_set_session_context N'expediente', ?, @read_only = 1", expediente_id)
        return [tuple(f) for f in cur.execute(sql).fetchall()]
    finally:
        con.close()


def uno(organizacion, sql, expediente_id=None):
    filas = ve(organizacion, sql, expediente_id)
    return filas[0][0] if filas else None


titulo("1 · BS-01: sin acentos ni mayúsculas")
for texto in ("María Fernanda López Ruiz", "Maria Fernanda Lopez Ruiz", "MARÍA FERNANDA LÓPEZ RUIZ", "maria fernanda lopez ruiz"):
    n = uno(ORG_A, f"SELECT count(*) FROM consulta.vDatoExtraido WHERE nombreCampo = 'nombre_empleado' AND valor = N'{texto}'")
    rev(f"valor = «{texto}» encuentra el dato guardado sin acentos", n == 1, str(n))
rev("LIKE '%López%' encuentra «Lopez»", uno(ORG_A, "SELECT count(*) FROM consulta.vDatoExtraido WHERE valor LIKE N'%María%López%'") == 1)
rev("y dentro de un MAX(CASE …) con LIKE, como lo escribe el modelo",
    uno(ORG_A, "SELECT count(*) FROM (SELECT documento FROM consulta.vDatoExtraido WHERE tipoDocumental = N'Capacitacion' GROUP BY documento "
               "HAVING MAX(CASE WHEN nombreCampo = 'nombre_empleado' THEN valor END) LIKE N'%María Fernanda%') t") == 1)
rev("el número de empleado de María Fernanda sale (QU-004582)",
    uno(ORG_A, "SELECT TOP 1 d2.valor FROM consulta.vDatoExtraido d JOIN consulta.vDatoExtraido d2 ON d2.documento = d.documento "
               "WHERE d.valor = N'María Fernanda López Ruiz' AND d2.nombreCampo = 'numero_empleado'") == "QU-004582")
rev("el tipo documental «Capacitación» (con acento) encuentra el tipo guardado como «Capacitación» (3: la copia no cuenta)",
    uno(ORG_A, "SELECT count(*) FROM consulta.vDocumentoExtraido WHERE tipoDocumental = N'CAPACITACION'") == 3)
rev("el archivo se busca sin acentos ni mayúsculas", uno(ORG_A, "SELECT count(*) FROM consulta.vDocumentoExtraido WHERE archivo LIKE N'%asistencia_persona1%'") == 1)

titulo("2 · BS-02: el archivo idéntico cuenta una vez")
rev("la suma de sesiones de Carlos: 12 + 5 (otros bytes), no 12 + 12 + 5",
    uno(ORG_A, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
               "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%'") == 17)
rev("documentos de Alfa: 3 (la copia no se cuenta)", uno(ORG_A, "SELECT count(*) FROM consulta.vDocumentoExtraido") == 3)
nombres = [f[0] for f in ve(ORG_A, "SELECT valor FROM consulta.vDatoExtraido WHERE nombreCampo = 'nombre_empleado' ORDER BY valor")]
rev("en una lista cada persona sale una sola vez por archivo (Carlos 2 por sus dos periodos, María 1)", nombres == ["Carlos Alberto Medina Ortega", "Carlos Alberto Medina Ortega", "Maria Fernanda Lopez Ruiz"], str(nombres))
rev("`copias` dice 2 para el archivo subido a dos expedientes y 1 para los demás",
    sorted(f[0] for f in ve(ORG_A, "SELECT copias FROM consulta.vDocumentoExtraido")) == [1, 1, 2])
rev("lo mismo en vDatoExtraido (una fila de nombre con copias = 2)", uno(ORG_A, f"SELECT copias FROM consulta.vDatoExtraido WHERE documento = '{D_CARLOS_1}' AND nombreCampo = 'nombre_empleado'") == 2)
rev("la que se queda es la más antigua", uno(ORG_A, f"SELECT count(*) FROM consulta.vDocumentoExtraido WHERE documento = '{D_CARLOS_1}'") == 1 and uno(ORG_A, f"SELECT count(*) FROM consulta.vDocumentoExtraido WHERE documento = '{D_CARLOS_2}'") == 0)

titulo("3 · BS-03: el criterio de coincidencia del nombre ya no cambia el valor")
completo = uno(ORG_A, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
                      "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%Alberto%Medina%Ortega%'")
parcial = uno(ORG_A, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
                     "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%Medina%'")
rev("nombre completo y «Carlos Medina» dan lo mismo", completo == parcial == 17, f"{completo} / {parcial}")

titulo("4 · Desde un expediente")
rev("desde el 2.º expediente se ve SU copia, con copias = 1",
    ve(ORG_A, "SELECT documento, copias FROM consulta.vDocumentoExtraido", E2) == [(D_CARLOS_2, 1)], str(ve(ORG_A, "SELECT documento, copias FROM consulta.vDocumentoExtraido", E2)))
rev("desde el 1.º: sus tres documentos (la copia no está en él), la de Carlos con copias = 1",
    sorted(f[1] for f in ve(ORG_A, "SELECT documento, copias FROM consulta.vDocumentoExtraido", E1)) == [1, 1, 1])
rev("desde un expediente vacío: nada", ve(ORG_A, "SELECT * FROM consulta.vDocumentoExtraido", E_VACIO) == [] and ve(ORG_A, "SELECT * FROM consulta.vDatoExtraido", E_VACIO) == [])
rev("desde el 2.º expediente, los datos son solo los de su copia", {f[0] for f in ve(ORG_A, "SELECT documento FROM consulta.vDatoExtraido", E2)} == {D_CARLOS_2})

titulo("5 · El aislamiento no cambió")
rev("sin organización fijada: nada", ve(None, "SELECT * FROM consulta.vDocumentoExtraido") == [] and ve(None, "SELECT * FROM consulta.vDatoExtraido") == [])
rev("con la de Beta: solo lo suyo", [f[0] for f in ve(ORG_B, "SELECT documento FROM consulta.vDocumentoExtraido")] == [D_AJENO])
rev("Beta no ve lo de Alfa por nombre", uno(ORG_B, "SELECT count(*) FROM consulta.vDatoExtraido WHERE valor LIKE N'%Carlos%'") == 0)

titulo("6 · Las columnas")
columnas = [f[0] for f in BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor().execute(
    "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('consulta.vDocumentoExtraido') ORDER BY column_id").fetchall()]
rev("vDocumentoExtraido: las de siempre y `copias` al final", columnas[-2:] == ["camposCorregidos", "copias"] and len(columnas) == 22, str(columnas))
columnas = [f[0] for f in BASE["conectar"]("sa", BASE["sa"], BASE["base"]).cursor().execute(
    "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('consulta.vDatoExtraido') ORDER BY column_id").fetchall()]
rev("vDatoExtraido: las de siempre y `copias` al final", columnas[-2:] == ["extraidoEn", "copias"] and len(columnas) == 18, str(columnas))

print()
print("Todo bien." if fallos == 0 else f"FALLARON {fallos}")
sys.exit(1 if fallos else 0)

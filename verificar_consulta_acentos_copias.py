"""¿La búsqueda en lenguaje natural ya no distingue acentos y cuenta una vez el archivo idéntico? (`migraciones/0024_consulta_sin_acentos_ni_copias.sql`
y `0025_consulta_copia_con_extraccion.sql`; NEX-626 «BS-01», NEX-627 «BS-02», NEX-628 «BS-03», 2026-12-04 y 2026-12-07)

    .venv/Scripts/python verificar_consulta_acentos_copias.py

Corre contra el SQL Server desechable de `pruebas_sql.py` (sin Docker se salta y lo dice), con todas las migraciones. Se siembra la organización Alfa con
dos expedientes de capacitación y otro vacío, y la organización Beta, y se miran las vistas `consulta.*` como las mira la búsqueda: con
`SESSION_CONTEXT(N'organizacion')` (y, desde un expediente, `SESSION_CONTEXT(N'expediente')`) fijado. Lo que se prueba:

1. BS-01: el dato está guardado SIN acentos («Maria Fernanda Lopez Ruiz») y se encuentra preguntando con ellos, sin ellos y en otras mayúsculas, con `=`, con
   `LIKE` y dentro de un `MAX(CASE …)`; también por archivo, tipo documental y nombre del campo. La intercalación de la columna manda sobre la del literal;
2. BS-02: el mismo archivo (mismos bytes) subido a dos expedientes cuenta UNA vez: la suma de sesiones de Carlos da 12 y no 24, cada empleado sale una vez en
   una lista, y `copias` dice cuántas veces se subió; un archivo con el MISMO nombre pero OTROS bytes (otro periodo) no se confunde con el primero.
   Desde la 0025 (2026-12-07) la copia que se queda es la lectura más reciente CON extracción: una copia nunca extraída, una «no reconocida» o una con
   error no tapan a las demás, y un archivo leído con dos tipos cuenta una vez, con el tipo de su lectura más reciente (en su propia organización, Gama);
3. BS-03: la misma pregunta con el nombre completo o parcial da el mismo valor (los dos criterios caen en un solo documento);
   3b (2026-12-07): con el nombre repartido en varios campos (nombre, apellido_paterno, apellido_materno), los ejemplos de la búsqueda («¿Cuál es
   la CURP de Juan Pérez?», «¿Qué documentos hay de Juan Pérez?» y «¿Cuál es el RFC de Juan Pérez?») lo encuentran palabra por palabra, sin
   confundirlo con otro Juan ni con otra Pérez, en su propia organización (Delta);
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


def documento(tenant: str, caso: str, archivo: str, nombre_tipo: str, datos: dict, sha: str | None = None, estado: str | None = "ok") -> str:
    """Un documento extraído dentro de un expediente; `sha` repetido = los mismos bytes. `estado` es el de su corrida (`ok`, `no_reconocido` o `error`);
    None = subido y nunca extraído. Devuelve su id público."""
    with tablas.transaccion() as cur:
        publico = f"documento-{secrets.token_hex(16)}"
        sha = sha or secrets.token_hex(32)
        cur.execute(
            "INSERT INTO nexus.documents (publicId, tenant, sha256, relativePath, sizeBytes, mime, originalName, channel) OUTPUT INSERTED.documentId VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            publico, tenant, sha, f"{tenant}/{sha[:2]}/{sha[2:4]}/{sha}", 1234, "application/pdf", archivo, "MANUAL",
        )
        doc = cur.fetchone()[0]
        cur.execute("SELECT caseId FROM nexus.cases WHERE publicId = ?", caso)
        cur.execute("INSERT INTO nexus.caseDocuments (caseId, documentId, addedBy) VALUES (?, ?, ?)", cur.fetchone()[0], doc, RITA)
        if estado is None:
            return publico
        cur.execute(
            "INSERT INTO nexus.extractionRuns (publicId, documentId, documentTypeId, documentTypePublicId, documentTypeName, documentTypeRevision, engine, processorId, "
            "processorVersion, status, errorDetail, confidenceAverage, confidenceMinimum, pageCount, metadataJson, startedAt, createdBy) "
            "OUTPUT INSERTED.runId VALUES (?, ?, NULL, ?, ?, 1, 'document_ai_extractor', 'proc123', NULL, ?, ?, 90, 80, 1, NULL, SYSUTCDATETIME(), 'prueba')",
            f"extraccion-{secrets.token_hex(16)}", doc, "tipo-prueba-" + nombre_tipo[:3].lower(), nombre_tipo, estado,
            "falló la extracción" if estado == "error" else None,
        )
        corrida = cur.fetchone()[0]
        for ruta, valor in (datos if estado == "ok" else {}).items():
            cur.execute(
                "INSERT INTO nexus.entityFacts (runId, fieldPath, fieldName, recordIndex, valueRaw, valueNormalized, confidence, nullReason, pageNumber) "
                "VALUES (?, ?, ?, NULL, ?, ?, 95, NULL, 1)",
                corrida, ruta, ruta, valor, valor,
            )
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
rev("lo mismo en vDatoExtraido (una fila de nombre con copias = 2)", uno(ORG_A, f"SELECT copias FROM consulta.vDatoExtraido WHERE documento = '{D_CARLOS_2}' AND nombreCampo = 'nombre_empleado'") == 2)
rev("la que se queda es la más reciente (0025)", uno(ORG_A, f"SELECT count(*) FROM consulta.vDocumentoExtraido WHERE documento = '{D_CARLOS_2}'") == 1 and uno(ORG_A, f"SELECT count(*) FROM consulta.vDocumentoExtraido WHERE documento = '{D_CARLOS_1}'") == 0)

titulo("2b · 0025: la copia que se queda tiene extracción, y es la lectura más reciente")
# Como en staging (2026-12-07): copias nunca extraídas, el mismo archivo leído con dos tipos, corridas `no_reconocido` y `error`. En su propia
# organización, para no mover los números de arriba.
ORG_G, g_admin = crear_organizacion(bearer_super, "Gama", "gema@ejemplo.com", "Rumbo-Sereno-Verde-49!")
E_G = expediente(g_admin, ORG_G, "Capacitación Gama")
SHA_SIN, SHA_TIPOS, SHA_NR, SHA_ERR = (secrets.token_hex(32) for _ in range(4))
G_SIN_EXTRAER = documento(ORG_G, E_G, "Asistencia_Persona1.pdf", "Reporte de asistencia", {}, SHA_SIN, estado=None)
G_EXTRAIDO = documento(ORG_G, E_G, "Asistencia_Persona1.pdf", "Reporte de asistencia", {"nombre_empleado": "Maria Fernanda Lopez Ruiz", "sesiones": "15"}, SHA_SIN)
G_TIPO_VIEJO = documento(ORG_G, E_G, "Asistencia_Persona2.pdf", "PRUEBA Reporte de asistencia", {"nombre_empleado": "Carlos Alberto Medina Ortega", "sesiones": "12"}, SHA_TIPOS)
G_TIPO_NUEVO = documento(ORG_G, E_G, "Asistencia_Persona2.pdf", "Reporte de asistencia", {"nombre_empleado": "Carlos Alberto Medina Ortega", "sesiones": "12"}, SHA_TIPOS)
G_OK = documento(ORG_G, E_G, "Asistencia_Persona3.pdf", "Reporte de asistencia", {"nombre_empleado": "Jorge Luis Ramirez Soto", "sesiones": "8"}, SHA_NR)
G_NO_RECONOCIDO = documento(ORG_G, E_G, "Asistencia_Persona3.pdf", "Reporte de asistencia", {}, SHA_NR, estado="no_reconocido")
G_OK_2 = documento(ORG_G, E_G, "Asistencia_Persona4.pdf", "Reporte de asistencia", {"nombre_empleado": "Ana Gabriela Lopez", "sesiones": "3"}, SHA_ERR)
G_ERROR = documento(ORG_G, E_G, "Asistencia_Persona4.pdf", "Reporte de asistencia", {}, SHA_ERR, estado="error")
docs_g = {f[0]: f[1] for f in ve(ORG_G, "SELECT documento, copias FROM consulta.vDocumentoExtraido")}
rev("un documento por archivo (4), con todas sus copias contadas", docs_g == {G_EXTRAIDO: 2, G_TIPO_NUEVO: 2, G_OK: 2, G_OK_2: 2}, str(docs_g))
rev("la copia más antigua nunca se extrajo y aun así el archivo se ve (con la 0024 desaparecía)",
    uno(ORG_G, "SELECT MAX(valor) FROM consulta.vDatoExtraido WHERE nombreCampo = 'nombre_empleado' AND valor LIKE N'%María%Fernanda%'") == "Maria Fernanda Lopez Ruiz")
rev("leído con dos tipos, vale la lectura más reciente: su tipo es el nuevo",
    uno(ORG_G, f"SELECT tipoDocumental FROM consulta.vDocumentoExtraido WHERE documento = '{G_TIPO_NUEVO}'") == "Reporte de asistencia")
rev("y las sesiones de Carlos suman 12, no 12 + 12, aunque la consulta no filtre por tipo",
    uno(ORG_G, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
               "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%Medina%'") == 12)
rev("filtrando por el tipo nuevo también sale", uno(ORG_G, "SELECT count(*) FROM consulta.vDatoExtraido WHERE tipoDocumental = N'Reporte de asistencia' AND valor LIKE N'%Carlos%'") == 1)
rev("una copia más reciente «no reconocida» no tapa a la que sí trae campos", G_OK in docs_g and G_NO_RECONOCIDO not in docs_g)
rev("una copia más reciente con error no cuenta", G_OK_2 in docs_g and G_ERROR not in docs_g)
rev("vDatoExtraido trae los mismos documentos que vDocumentoExtraido",
    {f[0] for f in ve(ORG_G, "SELECT DISTINCT documento FROM consulta.vDatoExtraido")} == set(docs_g))

titulo("3 · BS-03: el criterio de coincidencia del nombre ya no cambia el valor")
completo = uno(ORG_A, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
                      "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%Alberto%Medina%Ortega%'")
parcial = uno(ORG_A, "SELECT SUM(s.valorNumero) FROM consulta.vDatoExtraido n JOIN consulta.vDatoExtraido s ON s.documento = n.documento AND s.nombreCampo = 'sesiones' "
                     "WHERE n.nombreCampo = 'nombre_empleado' AND n.valor LIKE N'%Carlos%Medina%'")
rev("nombre completo y «Carlos Medina» dan lo mismo", completo == parcial == 17, f"{completo} / {parcial}")

titulo("3b · BS-01 / BS-03: un nombre repartido en varios campos")
# Como las INE de Dorama en dev (2026-12-07): nombre, apellido_paterno y apellido_materno por separado; la cédula trae nombre y apellidos. Se corren
# los dos ejemplos de la búsqueda tal como los ve el modelo. En su propia organización, para no mover los números de arriba.
from servicios import busqueda  # noqa: E402

ORG_D, d_admin = crear_organizacion(bearer_super, "Delta", "dalia@ejemplo.com", "Rumbo-Sereno-Gris-50!")
E_D = expediente(d_admin, ORG_D, "Identificaciones Delta")
D_JUAN_PEREZ = documento(ORG_D, E_D, "ine-1.pdf", "INE", {"nombre": "JUAN CARLOS", "apellido_paterno": "PEREZ", "apellido_materno": "SOLIS", "curp": "PESJ800101HDFRLN01"})
D_JUAN_OTRO = documento(ORG_D, E_D, "ine-2.pdf", "INE", {"nombre": "JUAN", "apellido_paterno": "LOPEZ", "apellido_materno": "NAVA", "curp": "LONJ900202HDFPVN02"})
D_OTRO_PEREZ = documento(ORG_D, E_D, "cedula-1.pdf", "Cédula", {"nombre": "Ana", "apellidos": "Pérez Gómez"})
D_JUAN_CSF = documento(ORG_D, E_D, "csf-1.pdf", "Constancia fiscal", {"nombre_completo": "JUAN CARLOS PEREZ SOLIS", "rfc": "PESJ800101AB1"})
D_OTRO_CSF = documento(ORG_D, E_D, "csf-2.pdf", "Constancia fiscal", {"nombre_completo": "JUAN LOPEZ NAVA", "rfc": "LONJ900202CD2"})
ejemplo = dict(busqueda.EJEMPLOS)
filas = ve(ORG_D, busqueda.revisar(ejemplo["¿Cuál es la CURP de Juan Pérez?"]))
rev("«¿Cuál es la CURP de Juan Pérez?» (el ejemplo) encuentra la INE con el nombre repartido, y solo esa",
    [(f[0], f[2]) for f in filas] == [(D_JUAN_PEREZ, "PESJ800101HDFRLN01")], str(filas))
filas = ve(ORG_D, busqueda.revisar(ejemplo["¿Qué documentos hay de Juan Pérez?"]))
rev("«¿Qué documentos hay de Juan Pérez?» (el ejemplo): en cualquier campo, sin confundirlo con otro Juan ni con otra Pérez",
    [f[0] for f in filas] == [D_JUAN_CSF, D_JUAN_PEREZ], str(filas))
filas = ve(ORG_D, busqueda.revisar(ejemplo["¿Cuál es el RFC de Juan Pérez?"]))
rev("«¿Cuál es el RFC de Juan Pérez?» (el ejemplo): sin saber el tipo, solo el documento suyo que trae RFC, con su RFC",
    [(f[0], f[3]) for f in filas] == [(D_JUAN_CSF, "PESJ800101AB1")], str(filas))
rev("la forma de antes (las dos palabras en un LIKE sobre nombre) no lo encontraba",
    ve(ORG_D, "SELECT documento FROM consulta.vDatoExtraido WHERE tipoDocumental = 'INE' GROUP BY documento "
              "HAVING MAX(CASE WHEN campo = 'nombre' THEN valor END) LIKE '%Juan%Pérez%'") == [])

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

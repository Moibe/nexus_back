"""¿Las EJECUCIONES funcionan de punta a punta? (migraciones `0009` y `0011`, `servicios/ejecuciones.py`, `routers/ejecuciones.py`)

    .venv/Scripts/python verificar_ejecuciones.py
    .venv/Scripts/python verificar_ejecuciones.py --dejar     (deja vivo el contenedor para investigar)

Las ejecuciones SOLO viven en SQL (decisión del 2026-10-28: «todo lo nuevo directo a SQL»), así que esta prueba corre siempre contra el SQL Server
desechable de `pruebas_sql.py`; sin Docker se salta y lo dice. El almacén (bandeja, usuarios, auditoría) es una carpeta temporal.

Lo que se prueba (Moibe, 2026-11-03: se ejecuta un proceso con los datos REALES de los documentos; con duplicados no se corre, se avisa y los documentos
quedan marcados; el historial es inmutable. Moibe, 2026-11-05: se quitaron los expedientes virtuales, así que un proceso se ejecuta sobre el EXPEDIENTE
completo y sobre cualquiera de la organización):

- `preparar`: el proceso con su dibujo y su revisión, los tipos documentales que usa y, por cada uno, el documento del EXPEDIENTE que lo cubre con sus
  valores VIGENTES por el nombre del campo en la BIBLIOTECA («Año de registro», `socios.nombre`) aunque Document AI los guarde como `ano_de_registro`
  y `socios[2].nombre`; listas, filas de un grupo, campos ausentes, la confianza más baja y la página; una corrección a mano manda sobre lo extraído;
  un documento solo clasificado (sin extraer) cubre su tipo pero no trae valores; un tipo sin documento queda sin ellos; el alcance es el expediente
  completo (un documento de otro expediente no cuenta) y no hay expediente virtual en la respuesta;
- DUPLICADOS: dos documentos del mismo tipo en el expediente se entregan en `duplicados` y no dan valores; el expediente los marca (`duplicado`,
  `duplicados`) y sacar uno quita la marca; un tipo que el proceso no usa puede estar duplicado sin estorbar, también cuando es lo único duplicado;
- lo que impide ejecutar, cada cosa con su código: 404 `expediente_no_existe` y `proceso_no_existe`; 409 proceso inactivo, sin Resultado y con el
  Resultado sin regla. Ya no hay «este proceso no corre aquí» (`no_corre_aqui`): corre sobre cualquier expediente, y un proceso que un cliente viejo
  guardó con `tipoExpedienteVirtualId` no estorba;
- `registrar`: guarda la corrida con los nombres y el dibujo que toma de la base (no de la petición), SIN virtual (las columnas de virtual quedan nulas),
  la lista de valores finales como renglones, y se niega a lo que no cuadra (una palabra que no es la del proceso, un valor final ajeno, una revisión
  vieja, formas imposibles); un cliente viejo que todavía manda `virtualId` no lo estorba ni lo guarda;
- los procesos que se ofrecen (`GET /ejecuciones/procesos`): todos, activos o no, en orden de creación, con `ejecutable`; los ven todos los roles;
- el historial: de la más reciente a la más antigua, filtros, paginación, abrir una; las nuevas traen `virtual: null` y las de antes del 2026-11-05
  conservan su virtual; el filtro por virtual ya no existe; sigue igual si el proceso se renombra o se borra; es inmutable (ninguna ruta lo edita ni lo
  borra) y la base misma rechaza una fila incoherente, también un virtual a medias (`CK_processRuns_virtual`, migración `0011`);
- los FILTROS del historial (Moibe, 2026-11-03: «agrega dichos filtros»): fecha (`desde` incluido, `hasta` no, con zona o sin ella), proceso, persona y
  estado (varios valores por filtro, basta con uno; entre filtros, Y), junto con la paginación; y `/ejecuciones/filtros`, que dice qué se puede elegir
  (lo que está EN el historial, por orden de nombre sin acentos);
- roles (ver todos; ejecutar solo quien organiza), aislamiento entre organizaciones y rastro (sin `expedienteVirtualId`).
"""

import json
import shutil
import sys
import tempfile
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import pruebas_sql  # noqa: E402

BASE = pruebas_sql.preparar("nexus-ejecuciones-prueba", 14341, dejar="--dejar" in sys.argv)

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-ejecuciones-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auth, datos_extraidos, esquema, usuarios  # noqa: E402

fallos = 0
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def rev(descripcion: str, ok: bool, extra: str = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + extra if extra and not ok else ''}")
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


def subir(bearer: str, tenant: str, nombre: str, n: int) -> str:
    r = c.post("/bandeja/", files={"archivo": (nombre, PDF + f"%{n}\n".encode(), "application/pdf")}, data={"tenant": tenant}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()["documentoId"]


def campo_def(nombre: str, tipo_dato: str = "texto", **extra) -> dict:
    return {
        "id": "campo-" + uuid.uuid4().hex[:8], "nombre": nombre, "tipoDato": tipo_dato, "valorEstructura": "", "descripcion": "", "obligatorio": False,
        "umbralConfianza": "80", "reglaTransformacion": "", "cardinalidad": "unico", "valoresLista": [], "valorListaEnCaptura": "", "subcampos": [], **extra,
    }


def sub_def(nombre: str, tipo_dato: str = "texto") -> dict:
    return {"id": "sub-" + uuid.uuid4().hex[:8], "nombre": nombre, "tipoDato": tipo_dato, "descripcion": "", "obligatorio": False}


def tipo_documental(bearer: str, tenant: str, nombre: str, campos: list[dict], estado: str = "activo") -> str:
    tid = "tipo-" + uuid.uuid4().hex
    datos = {
        "nombre": nombre, "descripcion": "", "vertical": "", "campos": campos, "pasoMaximo": 3, "guardadoEn": "2026-11-03T00:00:00Z", "estado": estado, "version": 1,
        "procesadorId": "", "procesadorVersion": "", "procesadorDisplayName": "", "ejemploDocumental": False, "activadoEn": None,
        "historialVersiones": [], "versionEnEdicion": None, "documentosEjemplo": [], "recortesPorDocumento": {},
    }
    r = c.put(f"/tipos-documentales/{tid}", json={"tenant": tenant, "revision": 0, "datos": datos}, headers=cab(bearer))
    assert r.status_code == 200, r.text
    return tid


def expediente(bearer: str, tenant: str, nombre: str) -> str:
    r = c.post("/expedientes/", json={"tenant": tenant, "nombre": nombre}, headers=cab(bearer))
    assert r.status_code == 201, r.text
    return r.json()["id"]


def meter(bearer: str, tenant: str, exp: str, doc: str):
    return c.put(f"/expedientes/{exp}/documentos/{doc}", params={"tenant": tenant}, headers=cab(bearer))


def sacar(bearer: str, tenant: str, exp: str, doc: str):
    return c.delete(f"/expedientes/{exp}/documentos/{doc}", params={"tenant": tenant}, headers=cab(bearer))


def ver_exp(bearer: str, tenant: str, exp: str) -> dict:
    return c.get(f"/expedientes/{exp}", params={"tenant": tenant}, headers=cab(bearer)).json()


# ── los dibujos de un proceso ──
def n_tipo(tipo_id: str) -> dict:
    return {"id": f"tipo-{tipo_id}", "type": "tipo-documental", "position": {"x": 0, "y": 0}, "data": {"tipoId": tipo_id}}


def n_op(n: int, operador: str, a: str = "", b: str = "") -> dict:
    return {"id": f"operador-{n}", "type": "operador", "position": {"x": 300, "y": n * 10}, "data": {"operador": operador, "a": a, "b": b}}


def n_fijo(n: int, familia: str, valor: str) -> dict:
    return {"id": f"constante-{n}", "type": "constante", "position": {"x": 300, "y": 400}, "data": {"familia": familia, "valor": valor}}


def n_vf(n: int, nombre: str, a: str = "") -> dict:
    return {"id": f"valor-final-{n}", "type": "valor-final", "position": {"x": 700, "y": n * 10}, "data": {"nombre": nombre, "a": a}}


def n_res(si: str = "Certificado", no: str = "Rechazado", sin: str = "Pendiente") -> dict:
    return {"id": "resultado-final", "type": "resultado-final", "position": {"x": 1000, "y": 0}, "data": {"si": si, "no": no, "sin": sin}}


def cable(origen: str, salida: str | None, destino: str, entrada: str) -> dict:
    return {"id": f"cable-{origen}-{salida}-{destino}-{entrada}", "source": origen, "sourceHandle": salida, "target": destino, "targetHandle": entrada}


def guardar_proceso(bearer: str, tenant: str, pid: str, datos: dict, revision: int):
    return c.put(f"/procesos/{pid}", json={"tenant": tenant, "revision": revision, "datos": datos}, headers=cab(bearer))


def preparar(bearer: str, tenant: str, exp: str, p: str):
    return c.get("/ejecuciones/preparar", params={"tenant": tenant, "expediente": exp, "proceso": p}, headers=cab(bearer))


def registrar(bearer: str, cuerpo: dict):
    return c.post("/ejecuciones/", json=cuerpo, headers=cab(bearer))


def historial(bearer: str, tenant: str, **filtros):
    return c.get("/ejecuciones/", params={"tenant": tenant, **filtros}, headers=cab(bearer))


def abrir(bearer: str, tenant: str, eid: str):
    return c.get(f"/ejecuciones/{eid}", params={"tenant": tenant}, headers=cab(bearer))


def ofrecidos(bearer: str | None, tenant: str):
    return c.get("/ejecuciones/procesos", params={"tenant": tenant}, headers=cab(bearer))


# ── lo extraído ──
def hecho(valor: str, confianza: float = 90, pagina: int = 1) -> dict:
    """Un campo hoja como lo empaqueta `ia._campo`."""
    return {"value_raw": valor, "value_normalized": valor, "confianza": confianza, "confianza_cruda": confianza / 100, "metodo_confianza": "extractor_confidence", "page_number": pagina}


def extraer(tenant: str, doc: str, tipo_id: str, resultado: dict) -> None:
    datos_extraidos.registrar_extraccion(tenant, doc, tipo_id, "", "", datetime.now(timezone.utc).replace(tzinfo=None), "prueba", resultado={"confianza_promedio": 85, "confianza_minima": 60, "_metadata": {}, **resultado})


def clasificar(tenant: str, doc: str, tipo_id: str, confianza: float = 95) -> None:
    datos_extraidos.registrar_clasificacion(tenant, doc, {"categoria": esquema.normalizar_nombre(tipo_id), "confianza": confianza}, "clasificador-de-prueba", "prueba")


def auditoria(accion: str) -> list[dict]:
    from servicios import auditoria as bitacora

    return bitacora.eventos({accion})


try:
    titulo("0 · Montaje: dos organizaciones, personas de varios roles, tipos documentales con campos y expedientes con sus documentos")
    temporal = auth.contrasena_temporal()
    usuarios.bootstrap_admin("super@ejemplo.com", "Ada", "Lovelace", auth.hash_de(temporal))
    bearer_super = con_primer_acceso("super@ejemplo.com", temporal, "Cobre-Lento-Azul-47!")
    org, adm = organizacion(bearer_super, "Alfa", "rita@ejemplo.com")
    otra, adm_b = organizacion(bearer_super, "Beta", "beto@ejemplo.com")
    guid_rita = usuarios.para_login("rita@ejemplo.com")["guid"]
    P = {}
    for rol in ("ANALISTA", "VIEWER", "AUDITOR"):
        correo = f"{rol.lower()}@ejemplo.com"
        r = c.post("/usuarios/", json={"nombre": rol.title(), "apellidoPaterno": "Prueba", "email": correo, "rol": rol}, headers=cab(adm))
        assert r.status_code == 201, r.text
        P[rol] = con_primer_acceso(correo, r.json()["contrasenaTemporal"], "Cielo-Abierto-Verde-52!")

    CAMPOS_INE = [
        campo_def("Nombre"),
        campo_def("CURP"),
        campo_def("Año de registro", "numero"),
        campo_def("Fecha de nacimiento", "fecha"),
        campo_def("Teléfonos", "texto", cardinalidad="multiple"),
        campo_def("Socios", "grupo", cardinalidad="multiple", subcampos=[sub_def("Nombre"), sub_def("Acciones", "numero")]),
        campo_def("Domicilio", "grupo", subcampos=[sub_def("Calle")]),
    ]
    td_ine = tipo_documental(adm, org, "INE", CAMPOS_INE)
    td_comp = tipo_documental(adm, org, "Comprobante de domicilio", [campo_def("Titular"), campo_def("Monto", "moneda")])
    td_otro = tipo_documental(adm, org, "Estado de cuenta", [campo_def("Saldo", "moneda")])
    td_b = tipo_documental(adm_b, otra, "INE de Beta", [campo_def("Nombre")])

    # El expediente principal: INE, comprobante de domicilio y un estado de cuenta (el proceso de la prueba usa los dos primeros). Un documento puede estar en
    # varios expedientes a la vez: `ana` trae el mismo INE y un comprobante que solo se clasificó; `vacio`, el INE y nada más (le falta el comprobante).
    juan = expediente(adm, org, "Juan Pérez")
    ine1, ine2, comp, cuenta1, cuenta2, suelto = (subir(adm, org, f"{n}.pdf", i) for i, n in enumerate(("ine", "ine-2", "domicilio", "cuenta", "cuenta-2", "suelto")))
    for d in (ine1, comp, cuenta1):
        meter(adm, org, juan, d)
    sin_extraer = subir(adm, org, "sin-extraer.pdf", 200)
    ana = expediente(adm, org, "Ana Torres")
    for d in (ine1, sin_extraer):
        meter(adm, org, ana, d)
    vacio = expediente(adm, org, "Sin comprobante")
    meter(adm, org, vacio, ine1)
    exp_b = expediente(adm_b, otra, "De Beta")
    d_b = subir(adm_b, otra, "beta.pdf", 90)
    meter(adm_b, otra, exp_b, d_b)

    # Lo que Document AI dejó de cada documento.
    for d, td in ((ine1, td_ine), (ine2, td_ine), (comp, td_comp), (cuenta1, td_otro), (cuenta2, td_otro)):
        clasificar(org, d, td)
    extraer(org, ine1, td_ine, {
        "nombre": hecho("Juan Pérez", 95, 1),
        "curp": hecho("PEPJ800101HDFRRN09", 80, 1),
        "ano_de_registro": hecho("2015", 70, 2),
        "fecha_de_nacimiento": hecho("1980-01-01", 99, 1),
        "telefonos": [hecho("5511", 90, 1), hecho("5522", 60, 2)],
        "socios": [{"nombre": hecho("Ana", 90, 3), "acciones": hecho("50", 90, 3)}, {"nombre": hecho("Luis", 85, 3), "acciones": hecho("50", 85, 3)}],
        "domicilio": {"calle": hecho("Reforma 1", 88, 1)},
    })
    extraer(org, comp, td_comp, {"titular": hecho("Juan Pérez", 92, 1), "monto": hecho("$1,250.50", 81, 1)})

    # El proceso de la prueba: «el CURP del INE es el que escribió quien capturó»; entrega dos valores finales y termina en una palabra.
    def proceso_base(**extra) -> dict:
        return {
            "nombre": "Validar identidad", "descripcion": "",
            "nodos": [n_tipo(td_ine), n_tipo(td_comp), n_op(1, "igual"), n_fijo(1, "texto", "PEPJ800101HDFRRN09"), n_vf(1, "CURP"), n_vf(2, "Teléfonos"), n_res()],
            "aristas": [
                cable(f"tipo-{td_ine}", "CURP", "operador-1", "a"), cable("constante-1", "valor", "operador-1", "b"),
                cable(f"tipo-{td_ine}", "CURP", "valor-final-1", "a"), cable(f"tipo-{td_ine}", "Teléfonos", "valor-final-2", "a"),
                cable("operador-1", "resultado", "resultado-final", "a"),
            ],
            **extra,
        }

    pid = "proceso-" + uuid.uuid4().hex
    r = guardar_proceso(adm, org, pid, proceso_base(), 0)
    assert r.status_code == 200, r.text
    rev_p = r.json()["revision"]
    rev("hay un expediente con 3 documentos, un proceso guardado y los documentos con su tipo y sus datos", ver_exp(adm, org, juan)["totalDocumentos"] == 3 and rev_p == 1)

    titulo("1 · Preparar: el proceso, sus tipos y los valores REALES por el nombre de la biblioteca")
    r = preparar(adm, org, juan, pid)
    rev("preparar: 200", r.status_code == 200, r.text[:300])
    prep = r.json()
    rev("trae el expediente y el proceso con su revisión y su dibujo entero, y ya NO trae expediente virtual",
        prep["expediente"] == {"id": juan, "nombre": "Juan Pérez"} and "virtual" not in prep
        and prep["proceso"]["id"] == pid and prep["proceso"]["revision"] == 1 and prep["proceso"]["nombre"] == "Validar identidad"
        and {n["id"] for n in prep["proceso"]["datos"]["nodos"]} >= {"operador-1", "resultado-final", "valor-final-1", "valor-final-2"}, str(prep)[:300])
    rev("lo que trae es exactamente lo del contrato: expediente, proceso, tipos, documentos y duplicados", set(prep) == {"expediente", "proceso", "tipos", "documentos", "duplicados"}, str(sorted(prep)))
    rev("trae los tipos documentales que el proceso usa, con sus campos tal como están en la biblioteca", {t["id"] for t in prep["tipos"]} == {td_ine, td_comp} and next(t for t in prep["tipos"] if t["id"] == td_ine)["campos"][2]["nombre"] == "Año de registro")
    docs = {d["tipoId"]: d for d in prep["documentos"]}
    sin_estado = lambda es: [{k: v for k, v in e.items() if k != "estado"} for e in es]  # noqa: E731
    rev("por cada tipo, los documentos del EXPEDIENTE que lo cubren (uno) y de qué se supo su tipo", sin_estado(docs[td_ine]["encontrados"]) == [{"id": ine1, "nombre": "ine.pdf", "origenTipo": "extraccion"}] and [e["id"] for e in docs[td_comp]["encontrados"]] == [comp], str(docs))
    rev("HU 5 de HITL: el documento que se usa trae su `estado` (el de la verificación)", docs[td_ine]["encontrados"][0].get("estado") in ("sin_pendientes", "requiere_verificacion"), str(docs[td_ine]["encontrados"]))
    rev("un documento de un tipo que el proceso NO usa (el estado de cuenta del expediente) no aparece entre lo que se entrega", td_otro not in docs and cuenta1 not in json.dumps(prep["documentos"]))
    rev("sin duplicados", prep["duplicados"] == [])
    v = docs[td_ine]["valores"]
    rev("un campo suelto: su valor, su confianza y su página", v["Nombre"] == {"forma": "valor", "valores": ["Juan Pérez"], "confianza": 95.0, "pagina": 1}, str(v.get("Nombre")))
    rev("el campo con ñ y mayúsculas («Año de registro») se encuentra aunque Google lo guarde como ano_de_registro", v["Año de registro"]["valores"] == ["2015"] and v["Año de registro"]["pagina"] == 2 and v["Año de registro"]["confianza"] == 70.0, str(v.get("Año de registro")))
    rev("«Fecha de nacimiento» y «CURP», por su nombre de la biblioteca", v["Fecha de nacimiento"]["valores"] == ["1980-01-01"] and v["CURP"]["valores"] == ["PEPJ800101HDFRRN09"])
    rev("un campo «1 a N» es una LISTA en el orden del documento, con la confianza MÁS BAJA (y `enDuda`: el 60 % queda bajo el umbral)", v["Teléfonos"] == {"forma": "lista", "valores": ["5511", "5522"], "confianza": 60.0, "pagina": 1, "enDuda": True}, str(v.get("Teléfonos")))
    rev("un grupo que se repite entrega sus FILAS (cuántas son)", v["Socios"]["forma"] == "filas" and v["Socios"]["valores"] == ["1", "2"], str(v.get("Socios")))
    rev("NEX-651: y lo que trae cada fila, por el nombre de su columna en la biblioteca (para «Alguna fila coincide»)",
        v["Socios"].get("filas") == [{"Nombre": "Ana", "Acciones": "50"}, {"Nombre": "Luis", "Acciones": "50"}], str(v.get("Socios")))
    rev("NEX-651: una columna o un campo suelto no traen `filas`", "filas" not in v["Socios.Nombre"] and "filas" not in v["Nombre"])
    rev("y cada columna del grupo, como lista: «Socios.Nombre» y «Socios.Acciones»", v["Socios.Nombre"]["valores"] == ["Ana", "Luis"] and v["Socios.Acciones"]["valores"] == ["50", "50"] and v["Socios.Nombre"]["confianza"] == 85.0, str(v.get("Socios.Nombre")))
    rev("una columna de un grupo que NO se repite es un valor: «Domicilio.Calle»; y ese grupo no entrega nada por sí mismo", v["Domicilio.Calle"] == {"forma": "valor", "valores": ["Reforma 1"], "confianza": 88.0, "pagina": 1} and "Domicilio" not in v)
    vc = docs[td_comp]["valores"] or {}
    rev("el otro tipo trae sus valores (el monto como lo escribió el documento)", vc.get("Monto", {}).get("valores") == ["$1,250.50"] and vc.get("Titular", {}).get("valores") == ["Juan Pérez"], str(docs[td_comp]))

    # Un tipo puesto dos veces en el dibujo no estorba: se prepara cada uno UNA vez. (Hasta el 2026-11-20 tampoco estorbaba un tipo que ya no estaba en la
    # biblioteca; desde entonces deja el proceso INACTIVO —Moibe: «cuando no se pueda ejecutar entonces pasa a Inactivo»— y se prueba en «5 · Lo que impide
    # ejecutar» con `tipos_no_activos`.)
    pid_raro = "proceso-" + uuid.uuid4().hex
    raro = proceso_base(nombre="Validar identidad (con tipos raros)")  # el nombre de un proceso es único en la organización (NEX-529)
    raro["nodos"] = raro["nodos"] + [{**n_tipo(td_ine), "id": "tipo-repetido"}]
    assert guardar_proceso(adm, org, pid_raro, raro, 0).status_code == 200
    r = preparar(adm, org, juan, pid_raro)
    rev("un tipo puesto dos veces en el dibujo sale UNA sola vez, en `tipos` y en `documentos`", r.status_code == 200 and {t["id"] for t in r.json()["tipos"]} == {td_ine, td_comp} and len(r.json()["tipos"]) == 2 and len(r.json()["documentos"]) == 2, r.text[:300])
    assert c.delete(f"/procesos/{pid_raro}", params={"tenant": org}, headers=cab(adm)).status_code in (200, 204)

    # Una fila de la que SOLO se sabe que le faltó un dato (Document AI la devolvió, pero sin ese campo) también es una fila del grupo.
    solo_ausente = {
        "socios": [{"nombre": hecho("Ana", 90, 3), "acciones": hecho("50", 90, 3)}, {"nombre": hecho("Luis", 85, 3), "acciones": hecho("50", 85, 3)}],
        "_metadata": {"campos_ausentes": ["socios[3].nombre"]},
    }
    hechos_ausentes = [
        {"ruta": f["fieldPath"], "registro": f["recordIndex"], "valor": f["valueNormalized"], "confianza": f["confidence"], "pagina": f["pageNumber"]}
        for f in datos_extraidos.aplanar(solo_ausente)
    ]
    from servicios import ejecuciones as ejecuciones_servicio

    vals_ausentes = ejecuciones_servicio._valores_de(CAMPOS_INE, hechos_ausentes)
    rev("una fila de la que solo se sabe que le faltó un dato cuenta como fila del grupo (3), y sus columnas solo traen lo que sí vino", vals_ausentes["Socios"]["valores"] == ["1", "2", "3"] and vals_ausentes["Socios.Nombre"]["valores"] == ["Ana", "Luis"], str(vals_ausentes.get("Socios")))
    rev("NEX-651: en `filas`, esa tercera fila está con sus columnas vacías (`None`): las filas no se recorren como las listas",
        vals_ausentes["Socios"]["filas"] == [{"Nombre": "Ana", "Acciones": "50"}, {"Nombre": "Luis", "Acciones": "50"}, {"Nombre": None, "Acciones": None}], str(vals_ausentes["Socios"].get("filas")))

    titulo("2 · Los nombres: lo que el lienzo llama de una manera y Google de otra")
    rev("`nombres_en_google`: «Año de registro» → ano_de_registro; un subcampo lleva el grupo; el grupo, su propio nombre", esquema.nombres_en_google(CAMPOS_INE) == {
        "Nombre": (None, "nombre"), "CURP": (None, "curp"), "Año de registro": (None, "ano_de_registro"), "Fecha de nacimiento": (None, "fecha_de_nacimiento"),
        "Teléfonos": (None, "telefonos"), "Socios": (None, "socios"), "Socios.Nombre": ("socios", "nombre"), "Socios.Acciones": ("socios", "acciones"),
        "Domicilio": (None, "domicilio"), "Domicilio.Calle": ("domicilio", "calle")}, str(esquema.nombres_en_google(CAMPOS_INE)))
    rev("dos campos que colapsan al mismo nombre («Año» y «ano») caen en los mismos sufijos que en el esquema que se le mandó a Google",
        esquema.nombres_en_google([campo_def("Año"), campo_def("ano"), campo_def("ANO")]) == {"Año": (None, "ano"), "ano": (None, "ano_2"), "ANO": (None, "ano_3")})
    rev("un grupo sin subcampos usables no se declara en el esquema, y aquí tampoco aparece", esquema.nombres_en_google([campo_def("Vacío", "grupo")]) == {})
    rev("`nombres_en_google` y `esquema_desde_campos` concuerdan: los nombres que declara el esquema son los mismos",
        {p["name"] for p in esquema.esquema_desde_campos("INE", "", CAMPOS_INE)["entityTypes"][0]["properties"]} == {n for (g, n) in esquema.nombres_en_google(CAMPOS_INE).values() if g is None})

    titulo("3 · Lo que falta o cambia: ausentes, correcciones, solo clasificado, sin documento")
    extraer(org, ine1, td_ine, {"nombre": hecho("Juan Pérez", 95, 1), "curp": hecho("PEPJ800101HDFRRN09", 80, 1), "_metadata": {"campos_ausentes": ["ano_de_registro"]}})
    v = {d["tipoId"]: d for d in preparar(adm, org, juan, pid).json()["documentos"]}[td_ine]["valores"]
    rev("una reextracción manda (la última corrida): lo que ya no trae queda sin valores y las listas, vacías", v["Año de registro"]["valores"] == [] and v["Teléfonos"]["valores"] == [] and v["Socios"]["valores"] == [] and v["Nombre"]["valores"] == ["Juan Pérez"], str(v))
    d_ine = {d["tipoId"]: d for d in preparar(adm, org, juan, pid).json()["documentos"]}[td_ine]
    rev("HU 5 de HITL: el campo que la extracción dejó sin valor sigue pidiendo revisión (`enDuda`); los demás no lo traen",
        d_ine["valores"]["Año de registro"].get("enDuda") is True and "enDuda" not in d_ine["valores"]["Nombre"] and "enDuda" not in d_ine["valores"]["Teléfonos"], str(d_ine["valores"]["Año de registro"]))
    rev("HU 5 de HITL: y el documento dice que está en duda", d_ine["encontrados"][0].get("estado") == "requiere_verificacion", str(d_ine["encontrados"]))
    datos_extraidos.confirmar(org, ine1, "ano_de_registro", guid_rita)
    d_ine = {d["tipoId"]: d for d in preparar(adm, org, juan, pid).json()["documentos"]}[td_ine]
    rev("HU 5 de HITL: con «Está bien» ya no está en duda, y el documento tampoco", "enDuda" not in d_ine["valores"]["Año de registro"] and d_ine["encontrados"][0].get("estado") != "requiere_verificacion", str(d_ine))
    datos_extraidos.corregir(org, ine1, "curp", "CORREGIDO", "lo escribió mal", "prueba")
    v = {d["tipoId"]: d for d in preparar(adm, org, juan, pid).json()["documentos"]}[td_ine]["valores"]
    rev("una corrección a mano es el valor vigente", v["CURP"]["valores"] == ["CORREGIDO"], str(v.get("CURP")))
    # Se devuelve la extracción completa para el resto de la prueba.
    extraer(org, ine1, td_ine, {
        "nombre": hecho("Juan Pérez", 95, 1), "curp": hecho("PEPJ800101HDFRRN09", 80, 1), "ano_de_registro": hecho("2015", 70, 2),
        "telefonos": [hecho("5511", 90, 1), hecho("5522", 60, 2)], "socios": [{"nombre": hecho("Ana", 90, 3)}], "domicilio": {"calle": hecho("Reforma 1", 88, 1)},
    })
    clasificar(org, sin_extraer, td_comp)
    prep_solo = preparar(adm, org, ana, pid).json()
    d_comp = {d["tipoId"]: d for d in prep_solo["documentos"]}[td_comp]
    rev("un documento solo CLASIFICADO cubre su tipo pero no trae valores (y dice que su tipo salió de la clasificación; sin estado: nunca se extrajo)", d_comp["encontrados"] == [{"id": sin_extraer, "nombre": "sin-extraer.pdf", "origenTipo": "clasificacion", "estado": None}] and d_comp["valores"]["Monto"]["valores"] == [] and d_comp["valores"]["Titular"]["valores"] == [], str(d_comp))
    prep_vacio = preparar(adm, org, vacio, pid).json()
    d_comp = {d["tipoId"]: d for d in prep_vacio["documentos"]}[td_comp]
    rev("un tipo que el expediente no cubre queda sin documentos y sin valores (el alcance es el expediente: el comprobante de OTRO expediente no cuenta)", d_comp["encontrados"] == [] and d_comp["valores"] is None, str(d_comp))
    rev("y lo que sí tiene (el INE) se encuentra igual", {d["tipoId"]: d for d in prep_vacio["documentos"]}[td_ine]["encontrados"][0]["id"] == ine1 and prep_vacio["expediente"] == {"id": vacio, "nombre": "Sin comprobante"})

    titulo("4 · DUPLICADOS: dos documentos del mismo tipo, en el expediente entero")
    ee = ver_exp(adm, org, juan)
    rev("antes de duplicar, el expediente no marca nada: `duplicados` vacío y ningún documento `duplicado` (ni la marca vieja `duplicadoEn`)",
        ee["duplicados"] == [] and all(d["duplicado"] is False and "duplicadoEn" not in d for d in ee["documentos"]) and "expedientesVirtuales" not in ee, str(ee["duplicados"]))
    rev("meter el segundo INE al expediente", meter(adm, org, juan, ine2).status_code == 200)
    prep = preparar(adm, org, juan, pid).json()
    rev("preparar los entrega en `duplicados`, con los dos documentos, y NO da valores de ese tipo", prep["duplicados"] == [{"tipoId": td_ine, "tipoNombre": "INE", "documentos": [{"id": ine1, "nombre": "ine.pdf"}, {"id": ine2, "nombre": "ine-2.pdf"}]}]
        and {d["tipoId"]: d for d in prep["documentos"]}[td_ine]["valores"] is None and len({d["tipoId"]: d for d in prep["documentos"]}[td_ine]["encontrados"]) == 2, str(prep["duplicados"]))
    rev("el otro tipo sigue dando sus valores", {d["tipoId"]: d for d in prep["documentos"]}[td_comp]["valores"]["Titular"]["valores"] == ["Juan Pérez"])
    ee = ver_exp(adm, org, juan)
    rev("el expediente marca los dos documentos (`duplicado`) y lista el duplicado por tipo", {d["id"]: d["duplicado"] for d in ee["documentos"]} == {ine1: True, comp: False, cuenta1: False, ine2: True}
        and ee["duplicados"] == [{"tipoId": td_ine, "tipoNombre": "INE", "documentos": [{"id": ine1, "nombre": "ine.pdf"}, {"id": ine2, "nombre": "ine-2.pdf"}]}], str(ee["duplicados"]))
    rev("el INE en OTRO expediente donde está solo no se marca (un duplicado es de un expediente)", ver_exp(adm, org, vacio)["duplicados"] == [] and not any(d["duplicado"] for d in ver_exp(adm, org, vacio)["documentos"]))
    # un tipo que el proceso NO usa, duplicado: no estorba
    meter(adm, org, juan, cuenta2)
    prep = preparar(adm, org, juan, pid).json()
    rev("dos estados de cuenta (un tipo que el proceso NO usa) también se marcan en el expediente, pero no estorban a `preparar`: solo se entregan los duplicados de los tipos que el proceso usa",
        [g["tipoId"] for g in prep["duplicados"]] == [td_ine] and any(g["tipoId"] == td_otro for g in ver_exp(adm, org, juan)["duplicados"]))
    rev("sacar uno de los INE quita la marca (se calcula al leer, no se guarda)", sacar(adm, org, juan, ine2).status_code == 200 and [g["tipoId"] for g in preparar(adm, org, juan, pid).json()["duplicados"]] == []
        and not ver_exp(adm, org, juan)["documentos"][0]["duplicado"])
    # lo ÚNICO duplicado es un tipo que el proceso no usa: preparar no se entera
    r = preparar(adm, org, juan, pid)
    rev("con SOLO el estado de cuenta duplicado, el proceso se prepara sin estorbo: 200, sin duplicados y con los valores del INE",
        r.status_code == 200 and r.json()["duplicados"] == [] and {d["tipoId"]: d for d in r.json()["documentos"]}[td_ine]["valores"]["Nombre"]["valores"] == ["Juan Pérez"]
        and [g["tipoId"] for g in ver_exp(adm, org, juan)["duplicados"]] == [td_otro], r.text[:200])
    rev("y el expediente sí los marca, con los dos estados de cuenta",
        ver_exp(adm, org, juan)["duplicados"] == [{"tipoId": td_otro, "tipoNombre": "Estado de cuenta", "documentos": [{"id": cuenta1, "nombre": "cuenta.pdf"}, {"id": cuenta2, "nombre": "cuenta-2.pdf"}]}])
    sacar(adm, org, juan, cuenta2)
    rev("sacar el otro estado de cuenta deja el expediente como estaba: sin marcas", ver_exp(adm, org, juan)["duplicados"] == [] and not any(d["duplicado"] for d in ver_exp(adm, org, juan)["documentos"]))

    titulo("5 · Lo que impide ejecutar, cada cosa con su código")

    def codigo(respuesta) -> str | None:
        return (respuesta.json().get("detail") or {}).get("codigo") if respuesta.status_code in (404, 409) else None

    p_inactivo = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_inactivo, proceso_base(activo=False, nombre="Apagado"), 0)
    r = preparar(adm, org, juan, p_inactivo)
    rev("un proceso desactivado: 409 `proceso_inactivo`", r.status_code == 409 and codigo(r) == "proceso_inactivo" and "desactivado" in r.json()["detail"]["mensaje"], r.text[:200])
    # Moibe, 2026-11-05: un proceso ya no se liga a un tipo de expediente virtual, así que ya no hay «no corre aquí» (`no_corre_aqui`).
    p_viejo = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_viejo, proceso_base(tipoExpedienteVirtualId="tipo-expediente-" + "9" * 32, nombre="Con liga vieja"), 0)
    r = preparar(adm, org, juan, p_viejo)
    rev("un proceso que un cliente viejo guardó con `tipoExpedienteVirtualId` se prepara igual: la liga se ignora y no estorba", r.status_code == 200 and "tipoExpedienteVirtualId" not in r.json()["proceso"]["datos"], r.text[:200])
    rev("el mismo proceso se puede preparar sobre CUALQUIER expediente de la organización (ya no se limita a nada)", all(preparar(adm, org, e_, pid).status_code == 200 for e_ in (juan, ana, vacio)))
    sin_res = proceso_base(nombre="Sin resultado")
    sin_res["nodos"] = [n for n in sin_res["nodos"] if n["type"] != "resultado-final"]
    sin_res["aristas"] = [a for a in sin_res["aristas"] if a["target"] != "resultado-final"]
    p_sin = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_sin, sin_res, 0)
    r = preparar(adm, org, juan, p_sin)
    rev("un proceso sin Resultado (los de antes de que fuera obligatorio): 409 `sin_resultado`", r.status_code == 409 and codigo(r) == "sin_resultado", r.text[:200])
    res_suelto = proceso_base(nombre="Resultado suelto")
    res_suelto["aristas"] = [a for a in res_suelto["aristas"] if a["target"] != "resultado-final"]
    p_suelto = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_suelto, res_suelto, 0)
    r = preparar(adm, org, juan, p_suelto)
    rev("un Resultado sin ninguna regla conectada: 409 `resultado_sin_regla`", r.status_code == 409 and codigo(r) == "resultado_sin_regla", r.text[:200])
    res_campo = proceso_base(nombre="Resultado de un campo")
    res_campo["aristas"] = [a for a in res_campo["aristas"] if a["target"] != "resultado-final"] + [cable(f"tipo-{td_ine}", "CURP", "resultado-final", "a")]
    p_campo = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_campo, res_campo, 0)
    rev("un Resultado cableado a algo que no es una regla (un campo, a mano) tampoco cuenta como conectado", codigo(preparar(adm, org, juan, p_campo)) == "resultado_sin_regla")
    # 2026-11-20 (Moibe: «cuando no se pueda ejecutar entonces pasa a Inactivo»): sin tipos documentales, o con tipos que ya no están activos o se borraron.
    p_sin_tipos = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_sin_tipos, {
        "nombre": "Sin tipos", "descripcion": "", "nodos": [n_op(1, "igual"), n_fijo(1, "texto", "X"), n_res()],
        "aristas": [cable("constante-1", "valor", "operador-1", "a"), cable("constante-1", "valor", "operador-1", "b"), cable("operador-1", "resultado", "resultado-final", "a")],
    }, 0)
    r = preparar(adm, org, juan, p_sin_tipos)
    rev("un proceso sin tipos documentales: 409 `sin_tipos`", r.status_code == 409 and codigo(r) == "sin_tipos" and "tipos documentales" in r.json()["detail"]["mensaje"], r.text[:200])
    td_borrador = tipo_documental(adm, org, "Constancia en borrador", [campo_def("RFC")], estado="borrador")
    p_borrador = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_borrador, proceso_base(nombre="Con borrador", nodos=proceso_base()["nodos"] + [n_tipo(td_borrador)]), 0)
    r = preparar(adm, org, juan, p_borrador)
    rev("un proceso que usa un tipo en borrador: 409 `tipos_no_activos`", r.status_code == 409 and codigo(r) == "tipos_no_activos", r.text[:200])
    p_borrado = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_borrado, proceso_base(nombre="Con borrado", nodos=proceso_base()["nodos"] + [n_tipo("tipo-" + "0" * 32)]), 0)
    r = preparar(adm, org, juan, p_borrado)
    rev("un proceso que usa un tipo que ya no existe: 409 `tipos_no_activos`", r.status_code == 409 and codigo(r) == "tipos_no_activos", r.text[:200])
    rev("un proceso que no existe: 404 `proceso_no_existe`", codigo(preparar(adm, org, juan, "proceso-" + uuid.uuid4().hex)) == "proceso_no_existe")
    r = preparar(adm, org, "expediente-" + uuid.uuid4().hex, pid)
    rev("un expediente que no existe: 404 `expediente_no_existe`, con su mensaje", r.status_code == 404 and codigo(r) == "expediente_no_existe" and r.json()["detail"]["mensaje"] == "Ese expediente no existe.", r.text[:200])
    rev("un expediente de OTRA organización (con el tenant de ésta): 404, igual que si no existiera", codigo(preparar(adm, org, exp_b, pid)) == "expediente_no_existe")
    rev("ids que ni parecen ids: 404, no un error del servidor", codigo(preparar(adm, org, "x", pid)) == "expediente_no_existe" and codigo(preparar(adm, org, juan, "x")) == "proceso_no_existe")
    rev("si fallan los dos, se dice primero que el expediente no existe", codigo(preparar(adm, org, "x", "x")) == "expediente_no_existe")

    titulo("6 · Roles y organizaciones")
    rev("quien organiza (Analista) prepara", preparar(P["ANALISTA"], org, juan, pid).status_code == 200)
    r = preparar(P["VIEWER"], org, juan, pid)
    rev("un rol que solo lee no ejecuta: 403 `sin_permiso`", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_permiso", r.text[:200])
    rev("el Auditor tampoco", preparar(P["AUDITOR"], org, juan, pid).status_code == 403)
    rev("sin sesión: 401", c.get("/ejecuciones/preparar", params={"tenant": org, "expediente": juan, "proceso": pid}, headers=cab()).status_code == 401)
    r = preparar(adm_b, org, juan, pid)
    rev("quien es de OTRA organización, con el tenant ajeno: 403 `sin_acceso`", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_acceso", r.text[:200])
    rev("con SU tenant pero ids ajenos: 404, igual que si no existieran", codigo(preparar(adm_b, otra, juan, pid)) == "expediente_no_existe" and codigo(preparar(adm_b, otra, exp_b, pid)) == "proceso_no_existe")

    titulo("7 · Registrar una ejecución")
    prep = preparar(adm, org, juan, pid).json()

    def cuerpo(**cambios) -> dict:
        base = {
            "tenant": org, "expedienteId": juan, "procesoId": pid, "procesoRevision": prep["proceso"]["revision"],
            "resultado": {"caso": "si", "texto": "Certificado"},
            "valoresFinales": [
                {"nodoId": "valor-final-1", "nombre": "CURP", "forma": "valor", "familia": "texto", "estado": "listo", "valor": "PEPJ800101HDFRRN09", "lista": None, "origen": "CURP · INE"},
                {"nodoId": "valor-final-2", "nombre": "Teléfonos", "forma": "lista", "familia": "texto", "estado": "listo", "valor": "5511, 5522", "lista": ["5511", "5522"], "origen": "Teléfonos · INE"},
            ],
            "detalle": {"reglas": [{"id": "operador-1", "etiqueta": "Igual a #1", "estado": "pasa"}], "evidencia": [{"documentoId": ine1, "campo": "CURP", "valor": "PEPJ800101HDFRRN09", "confianza": 80}]},
        }
        base.update(cambios)
        return base

    antes = auditoria("PROCESS_RUN_RECORDED")
    r = registrar(adm, cuerpo())
    rev("guardar: 201", r.status_code == 201, r.text[:300])
    e1 = r.json()
    rev("su id lo pone el servidor (`ejecucion-` + 32 hexadecimales)", e1["id"].startswith("ejecucion-") and len(e1["id"]) == 42, e1["id"])
    rev("trae quién (con su id), cuándo, sobre qué y con qué proceso, con los NOMBRES que la base tiene, y SIN virtual (`virtual: null`)",
        e1["ejecutadaPor"]["id"] == guid_rita and e1["ejecutadaEn"] and e1["expediente"] == {"id": juan, "nombre": "Juan Pérez"} and e1["virtual"] is None
        and e1["proceso"] == {"id": pid, "nombre": "Validar identidad", "revision": 1}, str(e1)[:300])
    rev("el resultado es la palabra y su caso; con el caso `si` queda `completa`", e1["resultado"] == {"caso": "si", "texto": "Certificado"} and e1["estado"] == "completa")
    rev("la lista de valores finales vuelve en el orden del proceso, completa", [(f["nodoId"], f["nombre"], f["forma"], f["valor"], f["lista"]) for f in e1["valoresFinales"]] == [("valor-final-1", "CURP", "valor", "PEPJ800101HDFRRN09", None), ("valor-final-2", "Teléfonos", "lista", "5511, 5522", ["5511", "5522"])])
    rev("trae la foto de cómo salió cada regla y el proceso tal como estaba", e1["detalle"]["reglas"][0]["estado"] == "pasa" and e1["definicion"]["nombre"] == "Validar identidad" and len(e1["definicion"]["nodos"]) == len(prep["proceso"]["datos"]["nodos"]))
    nuevo_rastro = auditoria("PROCESS_RUN_RECORDED")[-1]
    rev("deja rastro `PROCESS_RUN_RECORDED` con el proceso, el expediente y cómo terminó", len(auditoria("PROCESS_RUN_RECORDED")) == len(antes) + 1 and nuevo_rastro.get("ejecucionId") == e1["id"] and nuevo_rastro.get("caso") == "si" and nuevo_rastro.get("resultado") == "Certificado"
        and nuevo_rastro.get("expedienteId") == juan and nuevo_rastro.get("procesoId") == pid, str(nuevo_rastro))
    rev("…y el rastro ya no lleva `expedienteVirtualId`", "expedienteVirtualId" not in nuevo_rastro, str(nuevo_rastro))
    # Las otras dos palabras
    e_no = registrar(adm, cuerpo(resultado={"caso": "no", "texto": "Rechazado"})).json()
    e_sin = registrar(adm, cuerpo(resultado={"caso": "sin", "texto": "Pendiente"})).json()
    rev("el caso `no` es completa; el caso `sin` (faltaron datos) es INCOMPLETA", e_no["estado"] == "completa" and e_no["resultado"]["texto"] == "Rechazado" and e_sin["estado"] == "incompleta" and e_sin["resultado"]["caso"] == "sin")
    sin_valor = cuerpo(valoresFinales=[
        {"nodoId": "valor-final-1", "nombre": "CURP", "forma": "valor", "familia": "texto", "estado": "sin_valores", "valor": None, "lista": None, "origen": "CURP · INE"},
        {"nodoId": "valor-final-2", "nombre": "Teléfonos", "forma": "veredicto", "familia": None, "estado": "listo", "valor": "Pasa", "lista": None, "origen": "Igual a #1"},
    ])
    rev("un valor final sin valor (faltó el dato) y uno que es el pasa / no pasa de una regla se guardan", registrar(adm, sin_valor).status_code == 201)
    rev("la analista también ejecuta", registrar(P["ANALISTA"], cuerpo()).status_code == 201)

    # Un booleano no vale como revisión del proceso (`True == 1`): por HTTP lo vuelve 1 Pydantic antes de llegar, así que se prueba llamando al servicio.
    try:
        ejecuciones_servicio.registrar(org, guid_rita, {k: v for k, v in cuerpo(procesoRevision=True).items() if k != "tenant"})
        revision_bool = "se guardó"
    except ejecuciones_servicio.EjecucionInvalida:
        revision_bool = "rechazada"
    rev("un booleano no vale como revisión del proceso (aunque `True == 1`): el servicio la rechaza", revision_bool == "rechazada", revision_bool)

    titulo("8 · Lo que NO se guarda")
    def rechazada(que: str, cambios: dict, texto: str | None = None, codigo_http: int = 400) -> None:
        r = registrar(adm, cuerpo(**cambios))
        rev(f"{que}: {codigo_http}", r.status_code == codigo_http and (texto is None or texto in r.text), f"{r.status_code} {r.text[:200]}")

    n_antes = historial(adm, org).json()["total"]
    rechazada("una palabra que no es la que el proceso tiene para ese caso", {"resultado": {"caso": "si", "texto": "Aprobado"}}, "no es la que el proceso")
    rechazada("la palabra de otro caso", {"resultado": {"caso": "si", "texto": "Rechazado"}})
    rechazada("un caso que no existe", {"resultado": {"caso": "quizá", "texto": "Certificado"}}, "El resultado no es válido")
    rechazada("sin palabra", {"resultado": {"caso": "si", "texto": "  "}})
    rechazada("una palabra de más de 60 caracteres", {"resultado": {"caso": "si", "texto": "x" * 61}})
    rechazada("un resultado que no es un objeto", {"resultado": "Certificado"}, codigo_http=422)
    rechazada("un valor final que no es de este proceso", {"valoresFinales": [{"nodoId": "valor-final-9", "nombre": "X", "forma": "valor", "familia": None, "estado": "sin_valores", "valor": None, "lista": None, "origen": None}]}, "no es de este proceso")
    rechazada("el mismo valor final dos veces", {"valoresFinales": [cuerpo()["valoresFinales"][0], cuerpo()["valoresFinales"][0]]}, "repetido")
    rechazada("un valor final sin nombre", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "nombre": "   "}]})
    rechazada("una forma que no existe", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "forma": "mapa"}]})
    rechazada("una clase de dato que no existe", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "familia": "color"}]})
    rechazada("un estado que no existe", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "estado": "casi"}]})
    rechazada("«listo» sin valor", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "valor": None}]})
    rechazada("con valor pero no «listo»", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "estado": "sin_valores"}]})
    rechazada("una lista en algo que no es lista", {"valoresFinales": [{**cuerpo()["valoresFinales"][0], "lista": ["a"]}]})
    rechazada("una lista «lista» y «listo» sin sus elementos", {"valoresFinales": [{**cuerpo()["valoresFinales"][1], "lista": None}]})
    rechazada("una lista con elementos que no son texto", {"valoresFinales": [{**cuerpo()["valoresFinales"][1], "lista": [1, 2]}]})
    rechazada("una lista de más de mil elementos", {"valoresFinales": [{**cuerpo()["valoresFinales"][1], "lista": ["a"] * 1001}]})
    rechazada("una lista que dice no tener valor", {"valoresFinales": [{**cuerpo()["valoresFinales"][1], "estado": "sin_valores", "valor": None}]}, "sin valor no trae lista")
    rechazada("más de 300 valores finales", {"valoresFinales": [cuerpo()["valoresFinales"][0]] * 301}, "Los valores finales no son válidos")
    rechazada("los valores finales que no son una lista", {"valoresFinales": {}}, codigo_http=422)
    rechazada("un detalle que no es un objeto", {"detalle": []}, codigo_http=422)
    rechazada("un detalle de medio megabyte", {"detalle": {"x": "y" * 500_000}}, "demasiado grande")
    rechazada("una revisión que no es número", {"procesoRevision": "uno"}, codigo_http=422)
    rechazada("una revisión de cero", {"procesoRevision": 0}, codigo_http=422)
    r = registrar(adm, cuerpo(expedienteId="expediente-" + uuid.uuid4().hex))
    rev("un expediente que no existe: 404 `expediente_no_existe`", r.status_code == 404 and r.json()["detail"]["codigo"] == "expediente_no_existe")
    r = registrar(adm, cuerpo(expedienteId=exp_b))
    rev("el expediente de OTRA organización (con el tenant de ésta): 404, igual que si no existiera", r.status_code == 404 and r.json()["detail"]["codigo"] == "expediente_no_existe")
    r = registrar(adm, cuerpo(procesoId="proceso-" + uuid.uuid4().hex))
    rev("un proceso que no existe: 404 `proceso_no_existe`", r.status_code == 404 and r.json()["detail"]["codigo"] == "proceso_no_existe")
    rev("nada de lo rechazado quedó en el historial", historial(adm, org).json()["total"] == n_antes)
    r = registrar(P["VIEWER"], cuerpo())
    rev("un rol que solo lee no guarda: 403 `sin_permiso`", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_permiso")
    r = registrar(adm_b, cuerpo())
    rev("otra organización con el tenant ajeno: 403 `sin_acceso`", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_acceso")
    r = registrar(adm_b, cuerpo(tenant=otra))
    rev("con su tenant pero ids ajenos: 404", r.status_code == 404)
    rev("y con todo eso, el historial de la otra organización sigue vacío", historial(adm_b, otra).json() == {"ejecuciones": [], "total": 0, "hayMas": False})

    titulo("9 · El proceso cambió mientras se ejecutaba")
    r = guardar_proceso(adm, org, pid, proceso_base(descripcion="otra versión"), rev_p)
    assert r.status_code == 200, r.text
    r = registrar(adm, cuerpo())
    rev("la revisión que se preparó ya no es la vigente: 409 `proceso_cambio`, con la revisión actual", r.status_code == 409 and r.json()["detail"]["codigo"] == "proceso_cambio" and r.json()["detail"]["revisionActual"] == 2, r.text[:200])
    prep = preparar(adm, org, juan, pid).json()
    rev("preparar de nuevo trae la revisión 2", prep["proceso"]["revision"] == 2)
    e2 = registrar(adm, cuerpo(procesoRevision=2))
    rev("con la revisión vigente se guarda, y la ejecución dice que corrió la 2", e2.status_code == 201 and e2.json()["proceso"]["revision"] == 2 and e2.json()["definicion"]["descripcion"] == "otra versión", e2.text[:200])
    e2 = e2.json()

    titulo("10 · El historial: orden, filtros, páginas, abrir una")
    lista = historial(adm, org).json()
    ids_h = [e["id"] for e in lista["ejecuciones"]]
    rev("de la más reciente a la más antigua, con su total", ids_h[0] == e2["id"] and ids_h[-1] == e1["id"] and lista["total"] == len(ids_h) == 6 and lista["hayMas"] is False, str(ids_h))
    rev("cada renglón trae lo de la tabla: cuándo, expediente, proceso, resultado y estado, y quién (con su nombre)", (lista["ejecuciones"][0]["ejecutadaPor"]["nombre"] or "").startswith("Admin") and lista["ejecuciones"][0]["resultado"]["texto"] == "Certificado" and lista["ejecuciones"][0]["estado"] == "completa", str(lista["ejecuciones"][0]))
    rev("las ejecuciones nuevas traen `virtual: null` (en la lista y al abrirlas)", all(e["virtual"] is None for e in lista["ejecuciones"]) and abrir(adm, org, e2["id"]).json()["virtual"] is None)
    rev("un renglón del historial NO trae la foto pesada (ni el dibujo ni el detalle)", "definicion" not in lista["ejecuciones"][0] and "detalle" not in lista["ejecuciones"][0] and "valoresFinales" not in lista["ejecuciones"][0])
    rev("filtra por expediente y por proceso", historial(adm, org, expediente=juan).json()["total"] == 6 and historial(adm, org, proceso=pid).json()["total"] == 6 and historial(adm, org, expediente="expediente-" + uuid.uuid4().hex).json()["total"] == 0 and historial(adm, org, proceso=p_inactivo).json()["total"] == 0)
    rev("el filtro por virtual YA NO EXISTE: pedirlo no filtra nada (se ignora)", historial(adm, org, virtual="expediente-virtual-" + uuid.uuid4().hex).json()["total"] == 6 and historial(adm, org, virtual="cualquier-cosa").status_code == 200)
    pagina1 = historial(adm, org, limite=2).json()
    rev("pagina: `limite` y `hayMas`, con el total de todas", len(pagina1["ejecuciones"]) == 2 and pagina1["hayMas"] is True and pagina1["total"] == 6)
    pagina2 = historial(adm, org, limite=2, antes=pagina1["ejecuciones"][-1]["id"]).json()
    pagina3 = historial(adm, org, limite=2, antes=pagina2["ejecuciones"][-1]["id"]).json()
    rev("`antes` pide las siguientes sin repetir ni saltar, hasta el final", [e["id"] for e in pagina1["ejecuciones"] + pagina2["ejecuciones"] + pagina3["ejecuciones"]] == ids_h and pagina3["hayMas"] is False)
    rev("un `limite` fuera de rango se rechaza", historial(adm, org, limite=0).status_code == 422 and historial(adm, org, limite=201).status_code == 422)
    rev("lo ven todos los roles: Viewer y Auditor leen el historial", historial(P["VIEWER"], org).json()["total"] == 6 and historial(P["AUDITOR"], org).json()["total"] == 6)
    r = abrir(adm, org, e1["id"])
    rev("abrir una: la misma que se guardó", r.status_code == 200 and r.json() == e1, r.text[:200])
    rev("abrir una de otra organización o que no existe: 404 igual", abrir(adm_b, otra, e1["id"]).status_code == 404 and abrir(adm, org, "ejecucion-" + uuid.uuid4().hex).status_code == 404 and abrir(adm, org, "x").status_code == 404)
    rev("la otra organización con el tenant ajeno: 403", abrir(adm_b, org, e1["id"]).status_code == 403)
    rev("el Auditor puede abrirla", abrir(P["AUDITOR"], org, e1["id"]).status_code == 200)

    titulo("11 · Es una FOTO: no cambia aunque cambie todo lo demás")
    guardar_proceso(adm, org, pid, proceso_base(nombre="Validar identidad (renombrado)"), 2)
    despues = abrir(adm, org, e1["id"]).json()
    rev("la ejecución sigue diciendo los nombres de entonces: el proceso sin renombrar", despues == e1 and despues["proceso"]["nombre"] == "Validar identidad" and despues["expediente"]["nombre"] == "Juan Pérez")
    rev("y el historial sigue completo", historial(adm, org).json()["total"] == 6 and historial(adm, org, expediente=juan).json()["total"] == 6)
    r = c.delete(f"/procesos/{pid}", params={"tenant": org}, headers=cab(adm))
    rev("se borra el proceso: la ejecución se queda con su nombre y su dibujo", r.status_code == 200 and abrir(adm, org, e1["id"]).json()["definicion"]["nombre"] == "Validar identidad")

    titulo("12 · Inmutable: ninguna ruta la edita o la borra, y la base rechaza lo incoherente")
    rev("no hay PUT, PATCH ni DELETE sobre una ejecución (405)", all(m(f"/ejecuciones/{e1['id']}", params={"tenant": org}, headers=cab(adm)).status_code == 405 for m in (c.put, c.patch, c.delete)))
    rev("ni sobre la lista (405)", c.delete("/ejecuciones/", params={"tenant": org}, headers=cab(adm)).status_code == 405 and c.put("/ejecuciones/", params={"tenant": org}, headers=cab(adm)).status_code == 405)
    rev("ni sobre los procesos que se ofrecen (405)", all(m("/ejecuciones/procesos", params={"tenant": org}, headers=cab(adm)).status_code == 405 for m in (c.put, c.patch, c.delete, c.post)))
    rev("el servicio no ofrece cómo editar ni borrar", not any(hasattr(__import__("servicios.ejecuciones", fromlist=["x"]), n) for n in ("editar", "actualizar", "borrar", "eliminar", "modificar")))

    con = BASE["conectar"]("usrNexus", BASE["app"], BASE["base"])
    cur = con.cursor()

    def insertar_corrida(**cambios) -> str | None:
        # La fila mínima es la de una ejecución NUEVA: sin virtual (sus tres columnas quedan nulas).
        valores = {"publicId": "ejecucion-" + uuid.uuid4().hex, "tenant": org, "caseId": "expediente-x", "caseName": "X",
                   "processId": "proceso-x", "processName": "P", "processRevision": 1, "outcomeCase": "si", "outcomeText": "Aprobado", "status": "completa",
                   "detailJson": "{}", "definitionJson": "{}", "executedBy": "prueba"}
        valores.update(cambios)
        try:
            cur.execute(f"INSERT INTO nexus.processRuns ({', '.join(valores)}) VALUES ({', '.join('?' * len(valores))})", *valores.values())
            return None
        except Exception as exc:  # noqa: BLE001
            return str(exc)

    rev("la fila mínima válida entra (control de la prueba), y es una ejecución sin virtual", insertar_corrida() is None)
    cur.execute("SELECT virtualCaseId, virtualCaseName, virtualCaseTypeName FROM nexus.processRuns WHERE publicId = ?", e1["id"])
    rev("la ejecución que se guardó por el servicio dejó nulas las tres columnas de virtual", tuple(cur.fetchone()) == (None, None, None))
    rev("la base rechaza «completa» con el caso `sin` (faltaron datos no es una corrida completa)", "CK_processRuns_statusOutcome" in (insertar_corrida(outcomeCase="sin", status="completa") or ""))
    rev("y «incompleta» con un caso que sí decidió", "CK_processRuns_statusOutcome" in (insertar_corrida(outcomeCase="no", status="incompleta") or ""))
    rev("un caso que no es si / no / sin / alerta", "CK_processRuns_outcomeCase" in (insertar_corrida(outcomeCase="xx") or ""))
    rev("NEX-650: la base acepta `alerta` como corrida completa", insertar_corrida(outcomeCase="alerta") is None)
    rev("NEX-650: y la rechaza como incompleta (sí se decidió)", "CK_processRuns_statusOutcome" in (insertar_corrida(outcomeCase="alerta", status="incompleta") or ""))
    rev("NEX-650: con mayúsculas no es `alerta`", "CK_processRuns_outcomeCase" in (insertar_corrida(outcomeCase="ALERTA") or ""))
    rev("una palabra en blanco", "CK_processRuns_outcomeText" in (insertar_corrida(outcomeText="   ") or ""))
    rev("un detalle que no es JSON", "CK_processRuns_detailJson" in (insertar_corrida(detailJson="no es json") or ""))
    rev("una foto del proceso que no es JSON", "CK_processRuns_definitionJson" in (insertar_corrida(definitionJson="{") or ""))
    rev("un id público que no es `ejecucion-` + 32 hexadecimales en minúsculas", "CK_processRuns_publicId" in (insertar_corrida(publicId="ejecucion-ABC") or "") and "CK_processRuns_publicId" in (insertar_corrida(publicId="ejecucion-" + uuid.uuid4().hex.upper()) or ""))
    rev("una revisión de cero", "CK_processRuns_processRevision" in (insertar_corrida(processRevision=0) or ""))
    rev("un tenant con mayúsculas o espacios", "CK_processRuns_tenant" in (insertar_corrida(tenant="Con Espacio") or ""))
    rev("el mismo id público dos veces", "UQ_processRuns_publicId" in (insertar_corrida(publicId=e1["id"]) or ""))
    # Migración 0011: el virtual de una corrida está completo (como las de antes del 2026-11-05) o no está.
    rev("un virtual COMPLETO (id y nombre, con o sin el nombre de su tipo: así son las ejecuciones de antes) entra",
        insertar_corrida(virtualCaseId="expediente-virtual-x", virtualCaseName="V") is None and insertar_corrida(virtualCaseId="expediente-virtual-x", virtualCaseName="V", virtualCaseTypeName="T") is None)
    rev("el id del virtual sin su nombre: la base lo rechaza (`CK_processRuns_virtual`)", "CK_processRuns_virtual" in (insertar_corrida(virtualCaseId="expediente-virtual-x") or ""))
    rev("el nombre del virtual sin su id, también", "CK_processRuns_virtual" in (insertar_corrida(virtualCaseName="V") or ""))
    rev("el nombre del TIPO del virtual sin virtual, también", "CK_processRuns_virtual" in (insertar_corrida(virtualCaseTypeName="T") or ""))
    cur.execute("SELECT processRunId FROM nexus.processRuns WHERE publicId = ?", e1["id"])
    corrida_id = cur.fetchone()[0]

    def insertar_valor(**cambios) -> str | None:
        valores = {"processRunId": corrida_id, "position": 90, "nodeId": "valor-final-x", "name": "X", "kind": "valor", "family": "texto", "status": "listo", "valueText": "v", "valueJson": None, "origin": None}
        valores.update(cambios)
        try:
            cur.execute(f"INSERT INTO nexus.processRunFinalValues ({', '.join(valores)}) VALUES ({', '.join('?' * len(valores))})", *valores.values())
            return None
        except Exception as exc:  # noqa: BLE001
            return str(exc)

    rev("un valor final válido entra (control)", insertar_valor() is None)
    rev("un valor final «listo» sin valor", "CK_processRunFinalValues_value" in (insertar_valor(position=91, valueText=None) or ""))
    rev("uno sin valor que trae texto", "CK_processRunFinalValues_value" in (insertar_valor(position=92, status="sin_valores") or ""))
    rev("una lista en algo que no es lista", "CK_processRunFinalValues_valueJson" in (insertar_valor(position=93, valueJson='["a"]') or ""))
    rev("una lista cuyo JSON no lo es", "CK_processRunFinalValues_valueJson" in (insertar_valor(position=94, kind="lista", valueJson="[a") or ""))
    rev("una forma, una clase o un estado que no existen", all(x in (insertar_valor(position=95 + i, **cambio) or "") for i, (cambio, x) in enumerate((({"kind": "mapa"}, "kind"), ({"family": "color"}, "family"), ({"status": "casi"}, "status")))))
    rev("la misma posición dos veces en una corrida", "UQ_processRunFinalValues_position" in (insertar_valor(position=90) or ""))
    rev("un valor final de una corrida que no existe", "FK_processRunFinalValues_run" in (insertar_valor(processRunId=999999, position=1) or ""))
    con.close()

    titulo("13 · Los procesos que se ofrecen (`GET /ejecuciones/procesos`): todos, con `ejecutable`")
    pid2 = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, pid2, proceso_base(nombre="Ejecutable"), 0)
    p_sin2 = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, p_sin2, {**sin_res, "nombre": "Sin Resultado conectado"}, 0)
    r = ofrecidos(adm, org)
    rev("200 con `procesos`", r.status_code == 200 and set(r.json()) == {"procesos"} and isinstance(r.json()["procesos"], list), r.text[:200])
    lista_p = r.json()["procesos"]
    rev("cada uno trae id, nombre, si está activo, si es ejecutable y sus motivos de inactividad (nada más: ni el dibujo)", all(set(p) == {"id", "nombre", "activo", "ejecutable", "motivos"} for p in lista_p), str(lista_p[:1]))
    por_nombre = {p["nombre"]: p for p in lista_p}
    rev("TODOS, también los inactivos, y en el orden en que se crearon", [p["nombre"] for p in lista_p] == ["Apagado", "Con liga vieja", "Sin resultado", "Resultado suelto", "Resultado de un campo", "Sin tipos", "Con borrador", "Con borrado", "Ejecutable", "Sin Resultado conectado"], str([p["nombre"] for p in lista_p]))
    rev("los que ya se borraron no se ofrecen", "Validar identidad" not in por_nombre and pid not in {p["id"] for p in lista_p})
    rev("`ejecutable` es tener el Resultado con una regla conectada: el que la tiene sí; sin Resultado, con el Resultado suelto o cableado a un campo, no",
        por_nombre["Ejecutable"]["ejecutable"] is True and por_nombre["Con liga vieja"]["ejecutable"] is True and por_nombre["Sin Resultado conectado"]["ejecutable"] is False and por_nombre["Sin resultado"]["ejecutable"] is False
        and por_nombre["Resultado suelto"]["ejecutable"] is False and por_nombre["Resultado de un campo"]["ejecutable"] is False, str(lista_p)[:400])
    # 2026-11-20: `activo` es el EFECTIVO (el guardado y sin motivos de inactividad), y `motivos` dice por qué no lo está.
    esperado = {
        "Apagado": (False, []), "Con liga vieja": (True, []), "Sin resultado": (False, ["resultado"]), "Resultado suelto": (False, ["resultado_sin_regla"]),
        "Resultado de un campo": (False, ["resultado_sin_regla"]), "Sin tipos": (False, ["documento"]), "Con borrador": (False, ["inactivos"]),
        "Con borrado": (False, ["borrados"]), "Ejecutable": (True, []), "Sin Resultado conectado": (False, ["resultado"]),
    }
    rev("`activo` es el efectivo y `motivos` el porqué: desactivado a mano (sin motivos), o incompleto aunque esté guardado como activo",
        {n: (p["activo"], p["motivos"]) for n, p in por_nombre.items()} == esperado and por_nombre["Apagado"]["ejecutable"] is True, str({n: (p["activo"], p["motivos"]) for n, p in por_nombre.items()})[:600])
    rev("lo que se ofrece trae los ids reales de cada proceso", por_nombre["Ejecutable"]["id"] == pid2 and por_nombre["Apagado"]["id"] == p_inactivo and por_nombre["Sin Resultado conectado"]["id"] == p_sin2)
    rev("lo ven todos los roles: Analista, Viewer y Auditor leen lo mismo", all(ofrecidos(P[rol_], org).json() == r.json() for rol_ in ("ANALISTA", "VIEWER", "AUDITOR")))
    rev("la ruta no se confunde con el id de una ejecución (`/{ejecucion_id}`): abrir una ejecución que no existe sigue dando 404", abrir(adm, org, "ejecucion-" + uuid.uuid4().hex).status_code == 404 and abrir(adm, org, "procesos").status_code == 200)
    # Otra organización: lo suyo, sin mezclar
    p_beta = "proceso-" + uuid.uuid4().hex
    assert guardar_proceso(adm_b, otra, p_beta, {"nombre": "De Beta", "descripcion": "", "nodos": [n_tipo(td_b)], "aristas": []}, 0).status_code == 200
    r_b = ofrecidos(adm_b, otra)
    rev("otra organización ve SOLO los suyos, y aquí no se cuela ninguno de ella", [p["nombre"] for p in r_b.json()["procesos"]] == ["De Beta"] and r_b.json()["procesos"][0]["ejecutable"] is False and p_beta not in {p["id"] for p in ofrecidos(adm, org).json()["procesos"]}, r_b.text[:200])
    r = ofrecidos(adm_b, org)
    rev("con el tenant de otra organización: 403 `sin_acceso`", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_acceso", r.text[:200])
    rev("sin sesión: 401", ofrecidos(None, org).status_code == 401)
    gamma, adm_g = organizacion(bearer_super, "Gamma", "gina@ejemplo.com")
    rev("una organización sin procesos: lista vacía, no un error", ofrecidos(adm_g, gamma).json() == {"procesos": []})
    rev("`resultado_conectado` es solo mirar el dibujo", __import__("servicios.procesos", fromlist=["x"]).resultado_conectado({"nodos": [], "aristas": []}) is False)
    guardada_host = ejecuciones_servicio.SQLSERVER_HOST
    try:
        ejecuciones_servicio.SQLSERVER_HOST = ""
        rev("sin base, los procesos que se ofrecen salen vacíos (igual que el historial y sus filtros) y no se asoma a los procesos de otro almacén", ejecuciones_servicio.procesos_ofrecidos(org) == [])
    finally:
        ejecuciones_servicio.SQLSERVER_HOST = guardada_host
    rev("…y con base vuelven a salir", len(ejecuciones_servicio.procesos_ofrecidos(org)) == 10)

    titulo("14 · Detalles del servicio")
    prep14 = preparar(adm, org, juan, pid2).json()
    r = registrar(adm, {
        "tenant": org, "expedienteId": juan, "procesoId": pid2, "procesoRevision": prep14["proceso"]["revision"],
        "resultado": {"caso": "si", "texto": "  Certificado "},
        "valoresFinales": [{"nodoId": "valor-final-1", "nombre": "  CURP ", "forma": "valor", "familia": "texto", "estado": "listo", "valor": "X", "lista": None, "origen": None}],
        "detalle": {},
    })
    rev("una palabra con espacios de más se reconoce, y se guarda sin ellos", r.status_code == 201 and r.json()["resultado"]["texto"] == "Certificado", r.text[:200])
    rev("y el nombre de un valor final también se guarda sin los espacios de los extremos", r.json()["valoresFinales"][0]["nombre"] == "CURP", r.text[:200])
    rev("el rastro de auditoría de esa ejecución lleva la palabra con la que terminó", auditoria("PROCESS_RUN_RECORDED")[-1].get("resultado") == "Certificado")
    # Un cliente viejo que todavía manda `virtualId` (y hasta uno que no existe): se ignora, la ejecución se guarda sin virtual.
    r = registrar(adm, cuerpo(procesoId=pid2, procesoRevision=prep14["proceso"]["revision"], virtualId="expediente-virtual-" + uuid.uuid4().hex))
    rev("un cliente viejo que todavía manda `virtualId` (aunque no exista): 201, se ignora y la ejecución queda sin virtual", r.status_code == 201 and r.json()["virtual"] is None and r.json()["expediente"]["id"] == juan, r.text[:200])
    rev("el historial acota el límite que se le pide: 0 se vuelve 1", len(ejecuciones_servicio.listar(org, limite=0)["ejecuciones"]) == 1)
    # Un documento sin tipo documental (nunca se clasificó) no es un duplicado de nada, ni se cae al calcular los duplicados.
    meter(adm, org, juan, suelto)
    ee = ver_exp(adm, org, juan)
    marca_suelto = next(d for d in ee["documentos"] if d["id"] == suelto)
    rev("un documento sin tipo documental no es un duplicado de nada (y calcular los duplicados no se cae)", marca_suelto["duplicado"] is False and marca_suelto["tipoDocumental"] is None and all(suelto not in {d["id"] for d in g["documentos"]} for g in ee["duplicados"]), str(ee["duplicados"])[:200])
    from servicios import procesos as procesos_servicio

    rev("un cable a otro punto del Resultado no cuenta: su única entrada es «a»", procesos_servicio.resultado_conectado({
        "nodos": [{"id": "operador-1", "type": "operador"}, {"id": "resultado-final", "type": "resultado-final"}],
        "aristas": [{"source": "operador-1", "target": "resultado-final", "targetHandle": "b"}],
    }) is False)

    titulo("15 · Los filtros del historial: fecha, proceso, estado y persona, y qué opciones se ofrecen")
    # Las corridas se siembran directo en la tabla para fijar CUÁNDO, QUIÉN, CON QUÉ PROCESO y CÓMO terminaron (por el servicio, la fecha sería la de ahora).
    # Se meten en orden cronológico porque el historial va por el orden en que se guardaron. Organización Beta: hasta aquí su historial está vacío.
    # Las de octubre (A, B y C) se siembran CON virtual, como las que se guardaron antes del 2026-11-05; las demás, sin él.
    for correo, nombre, apellido, rol in (("alvaro@ejemplo.com", "Álvaro", "Zúñiga", "OPERADOR"), ("zoe@ejemplo.com", "Zoé", "Prueba", "SUPERVISOR")):
        r = c.post("/usuarios/", json={"nombre": nombre, "apellidoPaterno": apellido, "email": correo, "rol": rol}, headers=cab(adm_b))
        assert r.status_code == 201, r.text
    U1 = usuarios.para_login("beto@ejemplo.com")["guid"]
    U2 = usuarios.para_login("alvaro@ejemplo.com")["guid"]
    U4 = usuarios.para_login("zoe@ejemplo.com")["guid"]
    U3 = "persona-que-ya-no-esta"
    P1, P2, P3, P4 = ("proceso-" + uuid.uuid4().hex for _ in range(4))
    X1, X2 = "expediente-uno", "expediente-dos"
    PALABRA = {"si": "Aprobado", "no": "Rechazado", "sin": "Pendiente"}
    con = BASE["conectar"]("usrNexus", BASE["app"], BASE["base"])
    cur = con.cursor()

    def sembrar(tenant: str, expediente_id: str, quien: str, proceso_id: str, nombre_proceso: str, caso: str, cuando: datetime, con_virtual: bool = False) -> str:
        publico = "ejecucion-" + uuid.uuid4().hex
        valores = {
            "publicId": publico, "tenant": tenant, "caseId": expediente_id, "caseName": "Expediente " + expediente_id, "processId": proceso_id, "processName": nombre_proceso,
            "processRevision": 1, "outcomeCase": caso, "outcomeText": PALABRA[caso], "status": "incompleta" if caso == "sin" else "completa", "detailJson": "{}", "definitionJson": "{}",
            "executedAt": cuando, "executedBy": quien,
        }
        if con_virtual:
            valores.update(virtualCaseId="expediente-virtual-" + expediente_id[-6:], virtualCaseName="Virtual de " + expediente_id, virtualCaseTypeName="Solicitud de crédito")
        cur.execute(f"INSERT INTO nexus.processRuns ({', '.join(valores)}) VALUES ({', '.join('?' * len(valores))})", *valores.values())
        return publico

    L: dict[str, str] = {}  # id público → la letra con que la prueba la nombra
    for letra, pr, nombre_pr, exp_, quien, caso, cuando, viejo in (
        ("A", P1, "Nombre viejo", X1, U1, "si", datetime(2026, 10, 1, 5, 0, 0), True),
        ("B", P1, "Validar identidad", X1, U1, "no", datetime(2026, 10, 15, 12, 0, 0), True),
        ("C", P1, "Validar identidad", X1, U2, "sin", datetime(2026, 10, 31, 23, 30, 0), True),
        ("D", P2, "revisar domicilio", X1, U2, "si", datetime(2026, 11, 1, 1, 0, 0), False),
        ("E", P2, "revisar domicilio", X1, U1, "no", datetime(2026, 11, 2, 3, 30, 0), False),
        ("F", P2, "revisar domicilio", X2, U3, "sin", datetime(2026, 11, 2, 12, 0, 0), False),
        ("G", P3, "Árbol de decisión", X2, U4, "si", datetime(2026, 11, 2, 13, 0, 0), False),
        ("H", P4, "Asignar gestor", X2, U4, "no", datetime(2026, 11, 2, 14, 0, 0), False),
    ):
        L[sembrar(otra, exp_, quien, pr, nombre_pr, caso, cuando, viejo)] = letra

    def F(bearer: str = adm_b, tenant: str = otra, **filtros) -> dict:
        r = historial(bearer, tenant, **filtros)
        assert r.status_code == 200, r.text
        return r.json()

    def letras(r: dict) -> str:
        return "".join(sorted(L.get(e["id"], "?") for e in r["ejecuciones"]))

    def orden(r: dict) -> str:
        return "".join(L.get(e["id"], "?") for e in r["ejecuciones"])

    todo = F()
    rev("sin filtros trae todo, de la más reciente a la más antigua (el orden en que se guardaron)", orden(todo) == "HGFEDCBA" and todo["total"] == 8, orden(todo))
    rev("lo sembrado quedó con la fecha que se le puso (control de la prueba)", todo["ejecuciones"][-1]["ejecutadaEn"].startswith("2026-10-01T05:00:00"), todo["ejecuciones"][-1]["ejecutadaEn"])

    rev("por proceso: uno", letras(F(proceso=P1)) == "ABC" and F(proceso=P1)["total"] == 3)
    rev("por proceso: varios (el parámetro se repite), y basta con ser de UNO", letras(F(proceso=[P1, P3])) == "ABCG")
    rev("un proceso que no está en el historial no trae nada, y un valor vacío no filtra", F(proceso="proceso-" + uuid.uuid4().hex)["total"] == 0 and F(proceso="")["total"] == 8)
    rev("por persona: una", letras(F(persona=U1)) == "ABE")
    rev("por persona: varias", letras(F(persona=[U1, U4])) == "ABEGH")
    rev("alguien que ya no existe también se filtra, por su id", letras(F(persona=U3)) == "F")
    rev("y nadie que no esté en el historial: una persona de otra organización no trae nada", F(persona=guid_rita)["total"] == 0)
    rev("por estado (el caso): `sin` son las incompletas", letras(F(caso="sin")) == "CF" and all(e["estado"] == "incompleta" for e in F(caso="sin")["ejecuciones"]))
    rev("por estado: varios, y «se cumplió» más «no se cumplió» son las completas", letras(F(caso=["si", "no"])) == "ABDEGH" and all(e["estado"] == "completa" for e in F(caso=["si", "no"])["ejecuciones"]))
    rev("los tres estados juntos no dejan fuera nada", F(caso=["si", "no", "sin"])["total"] == 8)
    for malo in ("quizá", "SI", "completa"):
        r = historial(adm_b, otra, caso=malo)
        rev(f"un estado que no existe ({malo!r}): 400, y lo dice", r.status_code == 400 and "«si», «no», «sin» o «alerta»" in r.text, f"{r.status_code} {r.text[:120]}")

    rev("`desde` incluye el instante exacto", letras(F(desde="2026-10-15T12:00:00Z")) == "BCDEFGH" and letras(F(desde="2026-10-15T12:00:01Z")) == "CDEFGH")
    rev("`hasta` NO incluye el instante exacto", letras(F(hasta="2026-10-15T12:00:00Z")) == "A" and letras(F(hasta="2026-10-15T12:00:01Z")) == "AB")
    dia_local = F(desde="2026-10-31T00:00:00-06:00", hasta="2026-11-01T00:00:00-06:00")
    rev("un rango con zona (el 31 de octubre en la hora de México, UTC-6) trae lo de ese día local aunque en UTC ya fuera 1 de noviembre", letras(dia_local) == "CD", letras(dia_local))
    rev("el mismo rango escrito en UTC (06:00 a 06:00) es el mismo", letras(F(desde="2026-10-31T06:00:00Z", hasta="2026-11-01T06:00:00Z")) == "CD")
    rev("sin zona se toma por UTC: el mismo día «a secas» trae solo lo que cayó en ese día UTC", letras(F(desde="2026-10-31T00:00:00", hasta="2026-11-01T00:00:00")) == "C")
    rev("una zona con signo más (`+01:00`, que viaja como `%2B`) también cuenta", letras(F(desde="2026-11-02T04:30:00+01:00")) == "EFGH" and letras(F(desde="2026-11-02T04:31:00+01:00")) == "FGH")
    rev("un rango al revés no trae nada, y no es un error", F(desde="2026-11-02T00:00:00Z", hasta="2026-10-01T00:00:00Z")["total"] == 0)
    rev("una fecha que no es fecha se rechaza (422)", historial(adm_b, otra, desde="ayer").status_code == 422 and historial(adm_b, otra, hasta="2026-13-45").status_code == 422)

    rev("los filtros se combinan con Y: proceso y estado", letras(F(proceso=P2, caso="no")) == "E")
    rev("persona y estado", letras(F(persona=U2, caso="si")) == "D")
    rev("proceso y persona", letras(F(proceso=P1, persona=U2)) == "C")
    rev("proceso, persona, estado y fechas a la vez", letras(F(proceso=P1, persona=U1, caso="no", desde="2026-10-10T00:00:00Z", hasta="2026-10-20T00:00:00Z")) == "B")
    rev("el expediente sigue filtrando junto con los demás", letras(F(expediente=X2, caso="sin")) == "F" and letras(F(expediente=X2)) == "FGH")
    rev("lo que un filtro deja pasar y otro no, no sale", F(proceso=P1, caso="sin", persona=U1)["total"] == 0)

    p1 = F(proceso=[P1, P2], limite=2)
    p2 = F(proceso=[P1, P2], limite=2, antes=p1["ejecuciones"][-1]["id"])
    p3 = F(proceso=[P1, P2], limite=2, antes=p2["ejecuciones"][-1]["id"])
    rev("paginar con filtros: el total es el de lo que cumple (no el de todo) y `antes` sigue donde iba, hasta el final",
        p1["total"] == p2["total"] == p3["total"] == 6 and (p1["hayMas"], p2["hayMas"], p3["hayMas"]) == (True, True, False) and orden(p1) + orden(p2) + orden(p3) == "FEDCBA",
        f"{orden(p1)} {orden(p2)} {orden(p3)}")

    r = historial(adm_b, otra, proceso=[f"proceso-{i}" for i in range(51)])
    rev("más de 50 valores distintos en un filtro: 400", r.status_code == 400 and "hasta 50" in r.text, f"{r.status_code} {r.text[:120]}")
    rev("50 sí", historial(adm_b, otra, persona=[f"persona-{i}" for i in range(50)]).status_code == 200)
    rev("repetir el mismo valor no cuenta de más", F(proceso=[P1] * 60)["total"] == 3)
    rev("el servicio acepta un proceso suelto, no solo una lista", ejecuciones_servicio.listar(otra, proceso=P1)["total"] == 3)
    largo = "x" * 100
    con_largo = "largo-" + uuid.uuid4().hex[:8]
    sembrar(con_largo, X1, largo, P1, "Largo", "si", datetime(2026, 11, 2, 15, 0, 0))
    rev("el id de una persona puede ser largo (la columna admite 254): filtrar por él lo encuentra", ejecuciones_servicio.listar(con_largo, persona=[largo])["total"] == 1)
    con.close()

    rev("lo de otra organización no se cuela por más que se pida su proceso, su persona o su expediente",
        all(F(bearer=adm, tenant=org, **f)["total"] == 0 for f in ({"proceso": P1}, {"persona": U1}, {"expediente": X1}, {"proceso": P2, "caso": "sin"})))
    rev("el historial filtrado lo ven todos los roles: Viewer y Auditor",
        F(bearer=P["VIEWER"], tenant=org, caso="si")["total"] == F(bearer=adm, tenant=org, caso="si")["total"] > 0 and F(bearer=P["AUDITOR"], tenant=org, caso="si")["total"] > 0)

    opc = c.get("/ejecuciones/filtros", params={"tenant": otra}, headers=cab(adm_b))
    rev("las opciones de filtro: 200", opc.status_code == 200, opc.text[:200])
    opc = opc.json()
    rev("procesos: los que están en el historial, UNA vez cada uno, con el nombre más reciente y por orden de nombre sin importar los acentos",
        [(p["id"], p["nombre"]) for p in opc["procesos"]] == [(P3, "Árbol de decisión"), (P4, "Asignar gestor"), (P2, "revisar domicilio"), (P1, "Validar identidad")], str(opc["procesos"]))
    per = opc["personas"]
    rev("personas: con su nombre, por orden de nombre sin importar los acentos (Álvaro antes que Zoé), y quien ya no se puede leer al final, solo con su id",
        [p["id"] for p in per] == [U1, U2, U4, U3] and per[0]["nombre"].startswith("Admin") and per[1]["nombre"].startswith("Álvaro") and per[2]["nombre"].startswith("Zoé") and per[3] == {"id": U3, "nombre": None}, str(per))
    otras = c.get("/ejecuciones/filtros", params={"tenant": org}, headers=cab(adm)).json()
    rev("las opciones de una organización no traen nada de otra",
        all(p["id"] not in {P1, P2, P3} for p in otras["procesos"]) and all(p["id"] not in {U1, U2, U3, U4} for p in otras["personas"]), str(otras)[:300])
    rev("un proceso borrado sigue ofreciéndose, porque sus ejecuciones siguen en el historial", pid in {p["id"] for p in otras["procesos"]} and any(p["id"] == guid_rita for p in otras["personas"]))
    rev("lo ven todos los roles", all(c.get("/ejecuciones/filtros", params={"tenant": org}, headers=cab(P[rol_])).status_code == 200 for rol_ in ("VIEWER", "AUDITOR", "ANALISTA")))
    r = c.get("/ejecuciones/filtros", params={"tenant": org}, headers=cab(adm_b))
    rev("con el tenant de otra organización: 403 `sin_acceso`; sin sesión: 401", r.status_code == 403 and r.json()["detail"]["codigo"] == "sin_acceso" and c.get("/ejecuciones/filtros", params={"tenant": org}, headers=cab()).status_code == 401)
    rev("una organización sin ejecuciones: listas vacías, no un error", c.get("/ejecuciones/filtros", params={"tenant": gamma}, headers=cab(adm_g)).json() == {"procesos": [], "personas": []})

    titulo("16 · Las ejecuciones de antes del 2026-11-05 conservan su virtual, y las nuevas no lo traen")
    por_letra = {L[e["id"]]: e for e in F()["ejecuciones"]}
    viejas = {x: por_letra[x] for x in "ABC"}
    nuevas = {x: por_letra[x] for x in "DEFGH"}
    rev("las de antes salen con su virtual: id, nombre y el nombre de su tipo (`{id, nombre, tipoNombre}`)",
        all(viejas[x]["virtual"] == {"id": "expediente-virtual-" + X1[-6:], "nombre": "Virtual de " + X1, "tipoNombre": "Solicitud de crédito"} for x in "ABC"), str(viejas["A"]["virtual"]))
    rev("las de después, `virtual: null`", all(e["virtual"] is None for e in nuevas.values()) and len(nuevas) == 5)
    rev("el expediente de una vieja es el expediente (no el virtual): sigue filtrando por él, viejas y nuevas juntas", letras(F(expediente=X1)) == "ABCDE" and viejas["A"]["expediente"] == {"id": X1, "nombre": "Expediente " + X1})
    id_vieja = next(i for i, letra in L.items() if letra == "A")
    id_nueva = next(i for i, letra in L.items() if letra == "D")
    vista = abrir(adm_b, otra, id_vieja).json()
    rev("al abrir una vieja, su ventana de detalle trae el virtual igual que en la lista", vista["virtual"] == viejas["A"]["virtual"] and vista["id"] == id_vieja, str(vista.get("virtual")))
    rev("al abrir una nueva, `virtual` es null", abrir(adm_b, otra, id_nueva).json()["virtual"] is None)
    rev("pedir el filtro por virtual (aunque sea el de una vieja) NO filtra: ya no existe", F(virtual=viejas["A"]["virtual"]["id"])["total"] == 8 and F(virtual="expediente-virtual-no-existe")["total"] == 8)
    titulo("17 · NEX-650 «BS-25»: el caso `alerta` del Resultado")
    # NEX-650 «BS-25» (migración 0028): el cuarto caso, `alerta`. Solo vale en un proceso cuyo Resultado tiene esa palabra.
    pid_sin_alerta = "proceso-" + uuid.uuid4().hex
    guardar_proceso(adm, org, pid_sin_alerta, proceso_base(nombre="Validar identidad sin alerta"), 0)
    rev_sin_alerta = preparar(adm, org, juan, pid_sin_alerta).json()["proceso"]["revision"]
    r = registrar(adm, cuerpo(procesoId=pid_sin_alerta, procesoRevision=rev_sin_alerta, resultado={"caso": "alerta", "texto": "Alerta"}))
    rev("NEX-650: el caso `alerta` en un proceso cuyo Resultado no tiene esa palabra: 400", r.status_code == 400 and "no es la que el proceso" in r.text, r.text[:200])
    pid_alerta = "proceso-" + uuid.uuid4().hex
    res_alerta = n_res()
    res_alerta["data"]["alerta"] = "Con observaciones"
    base_alerta = proceso_base(nombre="Validar identidad con alerta")
    base_alerta["nodos"] = [n for n in base_alerta["nodos"] if n["type"] != "resultado-final"] + [res_alerta]
    base_alerta["aristas"] = base_alerta["aristas"] + [cable("operador-1", "resultado", "resultado-final", "alerta")]
    rev("NEX-650: un proceso con la palabra de «alerta» se guarda", guardar_proceso(adm, org, pid_alerta, base_alerta, 0).status_code == 200)
    prep_alerta = preparar(adm, org, juan, pid_alerta).json()
    r = registrar(adm, cuerpo(procesoId=pid_alerta, procesoRevision=prep_alerta["proceso"]["revision"], resultado={"caso": "alerta", "texto": "Con observaciones"}))
    e_alerta = r.json() if r.status_code == 201 else {}
    rev("NEX-650: con esa palabra, el caso `alerta` se guarda y es una ejecución COMPLETA", r.status_code == 201 and e_alerta.get("resultado") == {"caso": "alerta", "texto": "Con observaciones"} and e_alerta.get("estado") == "completa", r.text[:200])
    rev("NEX-650: y se lee igual del historial, también filtrando por `caso=alerta`",
        [e["id"] for e in historial(adm, org, caso="alerta", proceso=pid_alerta).json()["ejecuciones"]] == [e_alerta.get("id")]
        and e_alerta.get("id") not in [e["id"] for e in historial(adm, org, caso=["si", "no", "sin"], proceso=pid_alerta).json()["ejecuciones"]])
    rev("NEX-650: la palabra de «alerta» no vale con otro caso", registrar(adm, cuerpo(procesoId=pid_alerta, procesoRevision=prep_alerta["proceso"]["revision"], resultado={"caso": "si", "texto": "Con observaciones"})).status_code == 400)
    # Guardado por la API con el cable a «alerta» pero sin su palabra: vale la de siempre, «Alerta»; sin el cable, ni esa.
    pid_sin_palabra = "proceso-" + uuid.uuid4().hex
    sin_palabra = proceso_base(nombre="Con cable a alerta y sin palabra")
    sin_palabra["aristas"] = sin_palabra["aristas"] + [cable("operador-1", "resultado", "resultado-final", "alerta")]
    guardar_proceso(adm, org, pid_sin_palabra, sin_palabra, 0)
    rev_sin_palabra = preparar(adm, org, juan, pid_sin_palabra).json()["proceso"]["revision"]
    r = registrar(adm, cuerpo(procesoId=pid_sin_palabra, procesoRevision=rev_sin_palabra, resultado={"caso": "alerta", "texto": "Alerta"}))
    rev("NEX-650: con cable a «alerta» y sin palabra guardada, vale «Alerta» (la de siempre)", r.status_code == 201 and r.json()["resultado"] == {"caso": "alerta", "texto": "Alerta"}, r.text[:200])
    rev("NEX-650: …pero ninguna otra", registrar(adm, cuerpo(procesoId=pid_sin_palabra, procesoRevision=rev_sin_palabra, resultado={"caso": "alerta", "texto": "Alertas"})).status_code == 400)

    titulo("18 · HU 6 de HITL (0033): ejecuciones con documentos sin revisar, y desactualizadas")
    from servicios import expedientes as expedientes_servicio  # noqa: E402

    rev_a = prep_alerta["proceso"]["revision"]

    def con_detalle(**extra) -> dict:
        b = cuerpo(procesoId=pid_alerta, procesoRevision=rev_a)
        b["detalle"] = {**b["detalle"], "evidencia": [{"documentoId": ine1}, {"documentoId": comp}, {"documentoId": "documento-" + uuid.uuid4().hex}], **extra}
        return b

    r = registrar(adm, con_detalle(sinRevisar=[{"id": ine1, "nombre": "ine.pdf"}, {"id": comp, "nombre": "domicilio.pdf"}, {"id": ine1, "nombre": "ine.pdf"}]))
    h1 = r.json() if r.status_code == 201 else {}
    rev("HU 6: guarda cuántos documentos pedían revisión al ejecutarse, sin contar dos veces el mismo (`sinRevisar` = 2)", r.status_code == 201 and h1.get("sinRevisar") == 2, r.text[:200])
    rev("HU 6: recién ejecutada no está desactualizada", h1.get("desactualizada") is None, str(h1.get("desactualizada")))
    con6 = BASE["conectar"]("usrNexus", BASE["app"], BASE["base"])
    k6 = con6.cursor()
    k6.execute(
        "SELECT d.publicId FROM nexus.processRunDocuments u JOIN nexus.processRuns r ON r.processRunId = u.processRunId "
        "JOIN nexus.documents d ON d.documentId = u.documentId WHERE r.publicId = ?", h1.get("id"))
    rev("HU 6: anota los documentos que usó (los de su evidencia que existen en la organización)", sorted(x[0] for x in k6.fetchall()) == sorted([ine1, comp]))
    sin_lista = registrar(adm, con_detalle()).json()
    rev("HU 6: sin `sinRevisar` en el detalle no se sabe: `null`", sin_lista["sinRevisar"] is None)
    rev("HU 6: con la lista vacía, 0 (el expediente estaba Listo)", registrar(adm, con_detalle(sinRevisar=[])).json()["sinRevisar"] == 0)
    rev("HU 6: una lista que no es de documentos no cuenta: `null`", registrar(adm, con_detalle(sinRevisar=["x"])).json()["sinRevisar"] is None)
    en_lista = {e["id"]: e for e in historial(adm, org, proceso=pid_alerta, limite=200).json()["ejecuciones"]}
    rev("HU 6: el historial trae `sinRevisar` y `desactualizada` en cada renglón",
        en_lista[h1["id"]]["sinRevisar"] == 2 and en_lista[h1["id"]]["desactualizada"] is None and en_lista[sin_lista["id"]]["sinRevisar"] is None, str(en_lista.get(h1["id"]))[:300])
    rev("HU 6: las ejecuciones de antes de la 0033 dicen `sinRevisar: null`", abrir(adm, org, e1["id"]).json()["sinRevisar"] is None)

    datos_extraidos.corregir(org, comp, "titular", "Juan Pérez López", "le faltaba un apellido", guid_rita)
    tras = abrir(adm, org, h1["id"]).json()["desactualizada"]
    rev("HU 6: se corrige un documento que usó: la ejecución queda desactualizada, con cuál, qué le pasó y cuándo",
        bool(tras) and [(d["id"], d["nombre"], d["cambio"]) for d in tras["documentos"]] == [(comp, "domicilio.pdf", "corregido")] and bool(tras["documentos"][0]["en"]), str(tras))
    rev("HU 6: y lo dice igual el historial", {e["id"]: e for e in historial(adm, org, proceso=pid_alerta, limite=200).json()["ejecuciones"]}[h1["id"]]["desactualizada"] == tras)
    h2 = registrar(adm, con_detalle(sinRevisar=[])).json()
    rev("HU 6: una corrección de ANTES de ejecutarse no la desactualiza", h2["desactualizada"] is None, str(h2.get("desactualizada")))
    dudoso = next(((d, c["ruta"]) for d in (ine1, comp) for c in datos_extraidos.de_documento(org, d)["campos"] if c.get("pideRevision") and not c.get("revision")), None)
    rev("HU 6: (hay un campo en duda en un documento que usó, para darle «Está bien»)", dudoso is not None)
    if dudoso:
        datos_extraidos.confirmar(org, dudoso[0], dudoso[1], guid_rita)
    rev("HU 6: un «Está bien» tampoco: no cambia ningún valor", abrir(adm, org, h2["id"]).json()["desactualizada"] is None)
    expedientes_servicio.descartar(org, juan, [ine1], guid_rita, "manual", "es de otra persona")
    tras2 = abrir(adm, org, h2["id"]).json()["desactualizada"]
    rev("HU 6: se descarta del expediente un documento que usó: desactualizada", bool(tras2) and [(d["id"], d["cambio"]) for d in tras2["documentos"]] == [(ine1, "descartado")], str(tras2))
    tras1 = abrir(adm, org, h1["id"]).json()["desactualizada"]
    rev("HU 6: con dos documentos cambiados, los dos, del cambio más reciente al más viejo", [(d["id"], d["cambio"]) for d in tras1["documentos"]] == [(ine1, "descartado"), (comp, "corregido")], str(tras1))
    expedientes_servicio.devolver(org, juan, ine1, guid_rita)
    rev("HU 6: si se devuelve, ese descarte ya no cuenta", abrir(adm, org, h2["id"]).json()["desactualizada"] is None)
    h3 = registrar(adm, con_detalle(sinRevisar=[])).json()
    extraer(org, comp, td_comp, {"titular": hecho("Juan Pérez", 95, 1), "monto": hecho("$1,250.50", 90, 1)})
    rev("HU 6: se vuelve a extraer un documento que usó: desactualizada («procesado»)", [(d["id"], d["cambio"]) for d in (abrir(adm, org, h3["id"]).json()["desactualizada"] or {}).get("documentos", [])] == [(comp, "procesado")])
    h4 = registrar(adm, con_detalle(sinRevisar=[])).json()
    clasificar(org, ine1, td_ine, 97)
    rev("HU 6: se vuelve a clasificar: desactualizada («clasificado»)", [(d["id"], d["cambio"]) for d in (abrir(adm, org, h4["id"]).json()["desactualizada"] or {}).get("documentos", [])] == [(ine1, "clasificado")])
    k6.execute("SELECT count(*) FROM nexus.processRuns WHERE unreviewedCount < 0")
    rev("HU 6: la base no admite una cuenta negativa", k6.fetchone()[0] == 0)
    try:
        k6.execute("UPDATE nexus.processRuns SET unreviewedCount = -1 WHERE publicId = ?", h4["id"])
        rev("HU 6: la base rechaza `unreviewedCount` negativo", False)
    except Exception:  # noqa: BLE001
        rev("HU 6: la base rechaza `unreviewedCount` negativo", True)
    con6.close()

    titulo("19 · HU 7 de HITL (0034): decidir sobre el resultado")

    def decidir(bearer: str, tenant: str, eid: str, caso: str, justificacion: str = "Revisé el expediente completo"):
        return c.post(f"/ejecuciones/{eid}/decision", json={"tenant": tenant, "caso": caso, "justificacion": justificacion}, headers=cab(bearer))

    pid_dec = "proceso-" + uuid.uuid4().hex
    base_dec = proceso_base(nombre="Validar identidad con decisión")
    res_dec = n_res(si="Certificado", no="Requiere revisión", sin="Pendiente")
    res_dec["data"]["decidir"] = ["x"]
    base_dec["nodos"] = [n for n in base_dec["nodos"] if n["type"] != "resultado-final"] + [res_dec]
    rev("HU 7: una salida marcada que no es un caso del Resultado: 400", guardar_proceso(adm, org, pid_dec, base_dec, 0).status_code == 400)
    res_dec["data"]["decidir"] = ["no", "no"]
    rev("HU 7: un proceso con una salida marcada «Requiere decisión humana» se guarda", guardar_proceso(adm, org, pid_dec, base_dec, 0).status_code == 200)
    from servicios import procesos as procesos_servicio  # noqa: E402

    guardado = procesos_servicio.obtener(org, pid_dec) or {}
    res_guardado = next((n for n in guardado.get("datos", {}).get("nodos", []) if n["type"] == "resultado-final"), {})
    rev("HU 7: la marca se guarda sin repetir", res_guardado.get("data", {}).get("decidir") == ["no"], str(res_guardado.get("data")))
    sin_marca = procesos_servicio.obtener(org, pid_alerta) or {}
    rev("HU 7: un Resultado sin marcas se guarda como antes (sin `decidir`)",
        all("decidir" not in (n.get("data") or {}) for n in sin_marca.get("datos", {}).get("nodos", []) if n["type"] == "resultado-final"))
    rev_dec = preparar(adm, org, juan, pid_dec).json()["proceso"]["revision"]

    def corrida(caso: str, texto: str, exp: str = juan) -> dict:
        r = registrar(adm, cuerpo(procesoId=pid_dec, procesoRevision=rev_dec, expedienteId=exp, resultado={"caso": caso, "texto": texto}))
        assert r.status_code == 201, r.text
        return r.json()

    d1 = corrida("no", "Requiere revisión")
    rev("HU 7: termina en la salida marcada: `requiereDecision` y `porDecidir`, sin decisión",
        d1["requiereDecision"] is True and d1["porDecidir"] is True and d1["decision"] is None, str({k: d1.get(k) for k in ("requiereDecision", "porDecidir", "decision")}))
    rev("HU 7: trae las salidas del proceso tal como estaba, con cuál pide decisión",
        d1.get("salidas") == [{"caso": "si", "texto": "Certificado", "requiereDecision": False}, {"caso": "no", "texto": "Requiere revisión", "requiereDecision": True},
                              {"caso": "sin", "texto": "Pendiente", "requiereDecision": False}], str(d1.get("salidas")))
    exp_juan = ver_exp(adm, org, juan)
    rev("HU 7: el expediente queda «Por decidir» con esa ejecución", [x["ejecucionId"] for x in exp_juan.get("porDecidir", [])] == [d1["id"]]
        and exp_juan["porDecidir"][0]["proceso"] == "Validar identidad con decisión" and exp_juan["porDecidir"][0]["resultado"] == "Requiere revisión", str(exp_juan.get("porDecidir")))
    lista_exp = {e["id"]: e for e in c.get("/expedientes/", params={"tenant": org}, headers=cab(adm)).json().get("expedientes", [])}
    rev("HU 7: y el listado de expedientes lo cuenta", lista_exp.get(juan, {}).get("porDecidir") == 1, str(lista_exp.get(juan))[:300])
    rev("HU 7: el historial dice lo mismo", {e["id"]: e for e in historial(adm, org, proceso=pid_dec).json()["ejecuciones"]}[d1["id"]]["porDecidir"] is True)
    rev("HU 7: las de antes no piden decisión", abrir(adm, org, e1["id"]).json()["requiereDecision"] is False and abrir(adm, org, e1["id"]).json()["decision"] is None)

    rev("HU 7: el Viewer ve, pero no decide: 403", decidir(P["VIEWER"], org, d1["id"], "si").status_code == 403)
    rev("HU 7: el Auditor tampoco: 403", decidir(P["AUDITOR"], org, d1["id"], "si").status_code == 403)
    rev("HU 7: de otra organización no existe: 404", decidir(adm_b, otra, d1["id"], "si").status_code == 404)
    rev("HU 7: elegir otra salida que también pide decisión: 400", decidir(adm, org, d1["id"], "no").status_code == 400)
    rev("HU 7: un caso que el proceso no tiene: 400", decidir(adm, org, d1["id"], "alerta").status_code == 400)
    rev("HU 7: sin justificación: 400", decidir(adm, org, d1["id"], "si", "   ").status_code == 400)
    rev("HU 7: una justificación de más de 1000 caracteres: 400", decidir(adm, org, d1["id"], "si", "x" * 1001).status_code == 400)
    rev("HU 7: nada de eso dejó decisión", abrir(adm, org, d1["id"]).json()["decision"] is None)
    antes_dec = len(auditoria("PROCESS_RUN_DECIDED"))
    r = decidir(P["ANALISTA"], org, d1["id"], "si", "  La INE es legible y coincide con la póliza  ")
    dec = r.json().get("decision") if r.status_code == 200 else None
    guid_analista = usuarios.para_login("analista@ejemplo.com")["guid"]
    rev("HU 7: la Analista decide: 200, con el original, el final, quién, cuándo y la justificación",
        r.status_code == 200 and dec is not None and dec["tipo"] == "decision" and dec["original"] == {"caso": "no", "texto": "Requiere revisión"}
        and dec["final"] == {"caso": "si", "texto": "Certificado"} and dec["por"]["id"] == guid_analista and bool(dec["en"])
        and dec["justificacion"] == "La INE es legible y coincide con la póliza", r.text[:300])
    rev("HU 7: la foto no cambia: `resultado` sigue siendo el original, y ya no está por decidir",
        r.json().get("resultado") == {"caso": "no", "texto": "Requiere revisión"} and r.json().get("porDecidir") is False)
    rev("HU 7: una sola decisión: decidir otra vez es 409 `ya_decidida`", decidir(adm, org, d1["id"], "sin").status_code == 409 and "ya_decidida" in decidir(adm, org, d1["id"], "sin").text)
    rev("HU 7: el historial trae la decisión", {e["id"]: e for e in historial(adm, org, proceso=pid_dec).json()["ejecuciones"]}[d1["id"]]["decision"] == dec)
    rev("HU 7: el expediente ya no está «Por decidir»", ver_exp(adm, org, juan).get("porDecidir") == [])
    ev = auditoria("PROCESS_RUN_DECIDED")
    ult = ev[-1] if len(ev) > antes_dec else {}
    rev("HU 7: queda PROCESS_RUN_DECIDED con quién, qué, el original, el final y la justificación",
        len(ev) == antes_dec + 1 and ult.get("ejecucionId") == d1["id"] and ult.get("tipo") == "decision" and ult.get("casoOriginal") == "no" and ult.get("caso") == "si"
        and ult.get("resultado") == "Certificado" and ult.get("justificacion") == "La INE es legible y coincide con la póliza", str(ult)[:300])

    d2 = corrida("si", "Certificado")
    rev("HU 7: una ejecución que termina en una salida sin marca no pide decisión", d2["requiereDecision"] is False and d2["porDecidir"] is False)
    rev("HU 7: cuestionarla eligiendo el mismo resultado: 400", decidir(adm, org, d2["id"], "si").status_code == 400)
    r = decidir(adm, org, d2["id"], "sin", "Falta el comprobante original")
    rev("HU 7: «Cuestionar resultado»: se registra igual, como `cuestionamiento`",
        r.status_code == 200 and r.json()["decision"]["tipo"] == "cuestionamiento" and r.json()["decision"]["final"] == {"caso": "sin", "texto": "Pendiente"}, r.text[:300])

    d3 = corrida("no", "Requiere revisión")
    rev("HU 7: otra ejecución por decidir vuelve a dejar el expediente «Por decidir»", [x["ejecucionId"] for x in ver_exp(adm, org, juan)["porDecidir"]] == [d3["id"]])
    corrida("si", "Certificado")
    rev("HU 7: si después el mismo proceso se corre y sale otra cosa, ya no está «Por decidir» (cuenta la más reciente)", ver_exp(adm, org, juan)["porDecidir"] == [])
    rev("HU 7: …y la que quedó sin decidir sigue diciendo `porDecidir` en el historial", abrir(adm, org, d3["id"]).json()["porDecidir"] is True)

    res_al = n_res(si="Certificado", no="Rechazado", sin="Pendiente")
    res_al["data"].update(alerta="Con observaciones", decidir=["alerta"])
    base_al = proceso_base(nombre="Con alerta por decidir")
    base_al["nodos"] = [n for n in base_al["nodos"] if n["type"] != "resultado-final"] + [res_al]
    base_al["aristas"] = base_al["aristas"] + [cable("operador-1", "resultado", "resultado-final", "alerta")]
    pid_al = "proceso-" + uuid.uuid4().hex
    rev("HU 7: se puede marcar la salida «alerta»", guardar_proceso(adm, org, pid_al, base_al, 0).status_code == 200)
    r = registrar(adm, cuerpo(procesoId=pid_al, procesoRevision=preparar(adm, org, juan, pid_al).json()["proceso"]["revision"], resultado={"caso": "alerta", "texto": "Con observaciones"}))
    da = r.json()
    rev("HU 7: termina en alerta marcada: por decidir, y las salidas traen las cuatro, la alerta junto a «se cumple»",
        da.get("porDecidir") is True and [s["caso"] for s in da.get("salidas", [])] == ["si", "alerta", "no", "sin"], str(da.get("salidas")))
    rev("HU 7: se decide por «Rechazado»", decidir(adm, org, da["id"], "no", "La diferencia de ingresos es mayor a la permitida").status_code == 200)

    con7 = BASE["conectar"]("usrNexus", BASE["app"], BASE["base"])
    k7 = con7.cursor()
    k7.execute("SELECT count(*) FROM nexus.processRunDecisions d JOIN nexus.processRuns r ON r.processRunId = d.processRunId WHERE r.publicId = ?", d1["id"])
    rev("HU 7: una fila de decisión por ejecución", k7.fetchone()[0] == 1)
    for sql, que in (("UPDATE nexus.processRunDecisions SET kind = 'otra' WHERE finalCase = 'si'", "un tipo que no existe"),
                     ("UPDATE nexus.processRunDecisions SET justification = '  ' WHERE finalCase = 'si'", "una justificación vacía")):
        try:
            k7.execute(sql)
            rev(f"HU 7: la base rechaza {que}", False)
        except Exception:  # noqa: BLE001
            rev(f"HU 7: la base rechaza {que}", True)
    con7.close()
except Exception:  # noqa: BLE001 — una excepción que no es una aserción (p. ej. un resultado sin la forma que se esperaba) se anota como falla, y la prueba llega a su resumen
    import traceback

    traceback.print_exc()
    rev("la prueba se cayó por una EXCEPCIÓN antes de terminar (no por una aserción): " + traceback.format_exc().strip().splitlines()[-1][:200], False)
finally:
    shutil.rmtree(RAIZ, ignore_errors=True)

print()
print("Todo bien." if not fallos else f"{fallos} FALLA(S).")
sys.exit(1 if fallos else 0)

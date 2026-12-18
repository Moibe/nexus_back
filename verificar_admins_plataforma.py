"""¿Se pueden crear, ver, regenerar y retirar administradores de plataforma desde las rutas que usa Nexus Monitor?

    .venv/Scripts/python verificar_admins_plataforma.py

OFFLINE y sin tocar nada tuyo, como los demás `verificar_*`: el almacén es una carpeta temporal y el servicio de correo se SIMULA.

Lo que se prueba:

- crear: devuelve la contraseña temporal, que sirve para entrar y obliga a cambiarla; el correo sale, no sale (sin canal), falla o se
  omite, y la contraseña se devuelve en todos los casos; un correo repetido o inválido no crea nada;
- listar: los que existen con su estado (pendiente, activo, inactivo), sin el hash, en orden de alta; los retirados ya no salen ahí,
  pero si crearon cuentas salen en `retirados` con ellas (y esas cuentas no se tocan);
- regenerar la contraseña: solo a quien no ha hecho su primer acceso; la anterior deja de servir;
- retirar: pide motivo, cierra sesiones, deja libre el correo, y NO retira al último administrador de plataforma activo;
- solo se toca a administradores de PLATAFORMA: una cuenta de una organización responde como si no existiera;
- `/cuentas/{guid}`: las cuentas de organización sí se retiran, avisando antes qué organización se quedaría sin administrador y
  negándose (409) a dejarla así sin `dejarSinAdmin=true`;
- sin la llave de servicio, nada;
- crear, regenerar y retirar dejan su rastro con `actor: monitor` y jamás la contraseña.
"""

import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

RAIZ = Path(tempfile.mkdtemp(prefix="verificar-admins-"))
(RAIZ / ".nexus-almacen").touch()
SERVICIO = "llave-de-servicio-solo-local"
os.environ["ALMACEN_RUTA"] = str(RAIZ)
os.environ["NEXUS_API_KEY"] = SERVICIO
os.environ["AUTH_JWT_SECRET"] = "secreto-de-prueba-de-al-menos-32-caracteres-xx"
os.environ["CORREO_MODO"] = "archivo"
os.environ["FRONT_URL"] = "http://localhost:3400"
import pruebas_sql  # noqa: E402  (desde el 2026-11-11 todo se guarda en SQL Server: esta prueba corre contra uno desechable)

BASE_SQL = pruebas_sql.preparar()

from fastapi.testclient import TestClient  # noqa: E402

from app import app  # noqa: E402
from servicios import auth, correo, tenants_registro, usuarios  # noqa: E402

fallos = 0


def rev(descripcion: str, ok: bool, extra: str = "") -> None:
    global fallos
    print(f"  {'OK   ' if ok else 'FALLA'} {descripcion}{'  -> ' + extra if extra and not ok else ''}")
    if not ok:
        fallos += 1


def titulo(t: str) -> None:
    print(f"\n=== {t} ===")


def srv() -> dict:
    return {"x-api-key": SERVICIO}


c = TestClient(app)

# Un canal de correo SIMULADO: se queda con lo que se le manda. `falla` lo hace tronar como el servicio real.
enviados: list[dict] = []
estado_canal = {"falla": False}
original_modo, original_enviar = correo.modo, correo.enviar


def enviar_falso(destino, asunto, texto, html=None, timeout=None):
    if estado_canal["falla"]:
        raise correo.ErrorCorreo("el servicio de correo no contestó (prueba)")
    enviados.append({"destino": destino, "asunto": asunto, "texto": texto})
    return "api://falso"


def canal_real() -> None:
    correo.modo = lambda: "api"
    correo.enviar = enviar_falso
    enviados.clear()
    estado_canal["falla"] = False


def sin_canal() -> None:
    correo.modo, correo.enviar = original_modo, original_enviar


def eventos(accion: str) -> list[dict]:
    from servicios import auditoria as _bitacora  # la bitácora vive en `nexus.auditEvents`

    return _bitacora.eventos({accion})


#: Todas las contraseñas temporales que las rutas devolvieron: al final se comprueba que ninguna quedó escrita en la bitácora.
temporales_devueltas: list[str] = []


def anotar_temporal(r):
    if r.status_code in (200, 201) and r.json().get("contrasenaTemporal"):
        temporales_devueltas.append(r.json()["contrasenaTemporal"])
    return r


def crear(email: str, nombre: str = "Ada", apellidos: str = "Lovelace", **extra):
    return anotar_temporal(c.post("/admins-plataforma/", json={"email": email, "nombre": nombre, "apellidos": apellidos, **extra}, headers=srv()))


def regenerar(guid: str):
    return anotar_temporal(c.post(f"/admins-plataforma/{guid}/reenviar-invitacion", headers=srv()))


def lista() -> list[dict]:
    return c.get("/admins-plataforma/", headers=srv()).json()["administradores"]


def correos() -> list[str]:
    return [a["email"] for a in lista()]


def entrar(email: str, contrasena: str):
    return c.post("/auth/login", json={"email": email, "password": contrasena, "ip": "127.0.0.1", "userAgent": "verificar"}, headers=srv())


def primer_acceso(email: str, temporal: str, definitiva: str) -> None:
    s = entrar(email, temporal).json()
    r = c.post("/auth/contrasena", json={"nueva": definitiva, "confirmacion": definitiva}, headers={**srv(), "Authorization": f"Bearer {s['accessToken']}"})
    assert r.status_code == 200, r.text


try:
    titulo("1 · Sin nadie todavía")
    r = c.get("/admins-plataforma/", headers=srv())
    rev("la lista está vacía y dice cuántos son", r.status_code == 200 and r.json() == {"total": 0, "administradores": [], "retirados": []}, r.text[:200])

    titulo("2 · Crear (sin canal de correo: la contraseña es el respaldo)")
    sin_canal()
    r = crear("ada@ejemplo.com")
    d = r.json()
    rev("crea con 201", r.status_code == 201, r.text[:200])
    rev("devuelve el administrador, su contraseña temporal y qué pasó con el correo", d["administrador"]["email"] == "ada@ejemplo.com" and len(d["contrasenaTemporal"]) >= 12 and d["correo"] == "sin_canal", str(d))
    rev("queda como administrador de plataforma, pendiente de su primer acceso", d["administrador"]["estado"] == "pendiente" and d["administrador"]["ultimoLoginEn"] is None and d["administrador"]["temporalEmitidaEn"], str(d["administrador"]))
    rev("el resumen no lleva el hash ni nada de la contraseña", "hash" not in json.dumps(d["administrador"]).lower() and d["contrasenaTemporal"] not in json.dumps(d["administrador"]))
    temporal_ada = d["contrasenaTemporal"]
    s = entrar("ada@ejemplo.com", temporal_ada)
    rev("la contraseña temporal sirve para entrar", s.status_code == 200 and s.json()["usuario"]["esAdminPlataforma"] is True, s.text[:200])
    rev("y la app obligará a cambiarla", s.json()["usuario"]["debeCambiarContrasena"] is True)
    rev("el correo se normaliza (mayúsculas y espacios)", crear("  Beto@Ejemplo.COM ").json()["administrador"]["email"] == "beto@ejemplo.com")

    titulo("3 · Crear con canal de correo")
    canal_real()
    r = crear("carla@ejemplo.com", "Carla", "Pérez Soto")
    d = r.json()
    rev("el correo sale y lo dice", r.status_code == 201 and d["correo"] == "enviado" and len(enviados) == 1 and enviados[0]["destino"] == "carla@ejemplo.com", str(d))
    rev("el correo trae la contraseña que se devolvió", d["contrasenaTemporal"] in enviados[0]["texto"])
    rev("y la contraseña se devuelve igual (es el respaldo de quien opera)", len(d["contrasenaTemporal"]) >= 12)
    rev("el nombre y los apellidos se guardan", d["administrador"]["nombre"] == "Carla" and d["administrador"]["apellidos"] == "Pérez Soto")
    estado_canal["falla"] = True
    r = crear("diego@ejemplo.com")
    rev("si el servicio de correo falla: se crea igual y dice «fallo»", r.status_code == 201 and r.json()["correo"] == "fallo" and r.json()["contrasenaTemporal"], r.text[:200])
    estado_canal["falla"] = False
    n_antes = len(enviados)
    r = crear("elena@ejemplo.com", enviarCorreo=False)
    rev("con enviarCorreo=false no se manda nada y dice «omitido»", r.status_code == 201 and r.json()["correo"] == "omitido" and len(enviados) == n_antes and r.json()["contrasenaTemporal"], r.text[:200])

    titulo("4 · Lo que no se crea")
    antes = correos()
    r = crear("ada@ejemplo.com")
    rev("un correo ya registrado: 409 y no crea nada", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_existe" and correos() == antes, r.text[:200])
    rev("un correo con otras mayúsculas también es el mismo", crear("ADA@ejemplo.com").status_code == 409)
    for correo_malo in ("sin-arroba", "a@b", "", "   "):
        r = crear(correo_malo)
        rev(f"un correo inválido ({correo_malo!r}) se rechaza", r.status_code in (400, 422) and correos() == antes, f"{r.status_code} {r.text[:120]}")
    rev("sin nombre no se crea", crear("x1@ejemplo.com", nombre="   ").status_code in (400, 422))
    rev("sin apellidos no se crea", crear("x2@ejemplo.com", apellidos="").status_code in (400, 422))
    rev("faltando campos: 422", c.post("/admins-plataforma/", json={"email": "x3@ejemplo.com"}, headers=srv()).status_code == 422)
    rev("un nombre larguísimo se rechaza", crear("x4@ejemplo.com", nombre="a" * 101).status_code == 422)
    rev("nada de lo anterior creó a nadie", correos() == antes)

    titulo("5 · Listar con estados")
    por_correo = {a["email"]: a for a in lista()}
    rev("salen los cinco, en el orden de su alta", [a["email"] for a in lista()] == ["ada@ejemplo.com", "beto@ejemplo.com", "carla@ejemplo.com", "diego@ejemplo.com", "elena@ejemplo.com"], str(correos()))
    rev("todos pendientes: ninguno ha entrado con su contraseña definitiva", all(a["estado"] == "pendiente" for a in lista()))
    primer_acceso("ada@ejemplo.com", temporal_ada, "Cobre-Lento-Azul-47!")
    entrar("ada@ejemplo.com", "Cobre-Lento-Azul-47!")  # cambiar la contraseña cierra las sesiones: se vuelve a entrar con la definitiva
    por_correo = {a["email"]: a for a in lista()}
    rev("tras su primer acceso Ada está «activa», con su último acceso y sin fecha de contraseña temporal", por_correo["ada@ejemplo.com"]["estado"] == "activo" and por_correo["ada@ejemplo.com"]["ultimoLoginEn"] and por_correo["ada@ejemplo.com"]["temporalEmitidaEn"] is None, str(por_correo["ada@ejemplo.com"]))
    rev("y tiene una sesión abierta", por_correo["ada@ejemplo.com"]["sesionActiva"] is True and por_correo["beto@ejemplo.com"]["sesionActiva"] is False)
    rev("los demás siguen pendientes", all(por_correo[e]["estado"] == "pendiente" for e in ("beto@ejemplo.com", "carla@ejemplo.com")))
    rev("el resumen no lleva el hash", "hash" not in json.dumps(lista()).lower())
    gina = crear("gina@ejemplo.com").json()["administrador"]
    usuarios.cambiar_estado(gina["guid"], False, "prueba")
    rev("una cuenta desactivada sale como «inactivo»", next(a for a in lista() if a["email"] == "gina@ejemplo.com")["estado"] == "inactivo")

    titulo("6 · Regenerar la contraseña")
    canal_real()
    guid_beto = por_correo["beto@ejemplo.com"]["guid"]
    guid_ada = por_correo["ada@ejemplo.com"]["guid"]
    vieja_beto = None
    r = regenerar(guid_beto)
    d = r.json()
    rev("a quien no ha entrado se le regenera: 200, correo enviado y contraseña nueva", r.status_code == 200 and d["correo"] == "enviado" and len(d["contrasenaTemporal"]) >= 12 and d["contrasenaTemporal"] in enviados[0]["texto"], r.text[:200])
    rev("la contraseña nueva sirve para entrar", entrar("beto@ejemplo.com", d["contrasenaTemporal"]).status_code == 200)
    r2 = regenerar(guid_beto)
    rev("y regenerar otra vez deja sin servir a la anterior", entrar("beto@ejemplo.com", d["contrasenaTemporal"]).status_code == 401 and r2.status_code == 200 and entrar("beto@ejemplo.com", r2.json()["contrasenaTemporal"]).status_code == 200)
    r = c.post(f"/admins-plataforma/{guid_ada}/reenviar-invitacion", headers=srv())
    rev("a quien YA hizo su primer acceso, no: 409 «ya_hizo_su_primer_acceso»", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_hizo_su_primer_acceso", r.text[:200])
    rev("y su contraseña definitiva sigue sirviendo", entrar("ada@ejemplo.com", "Cobre-Lento-Azul-47!").status_code == 200)
    r = c.post(f"/admins-plataforma/{uuid.uuid4()}/reenviar-invitacion", headers=srv())
    rev("regenerar a quien no existe: 404", r.status_code == 404, r.text[:200])
    sin_canal()
    r = regenerar(guid_beto)
    rev("sin canal de correo la contraseña nueva viene igual y dice «sin_canal»", r.status_code == 200 and r.json()["correo"] == "sin_canal" and r.json()["contrasenaTemporal"], r.text[:200])

    titulo("7 · Solo se toca a administradores de plataforma")
    # Una cuenta de una organización, creada por los servicios, NO es un administrador de plataforma.
    usuario_org = usuarios.crear_usuario("rita@ejemplo.com", "Rita", "Rumbo", auth.hash_de(auth.contrasena_temporal()), None, None, "ADMIN")
    guid_org = usuario_org["guid"]
    rev("la cuenta de una organización NO sale en la lista", "rita@ejemplo.com" not in correos())
    r = c.post(f"/admins-plataforma/{guid_org}/reenviar-invitacion", headers=srv())
    rev("regenerarle la contraseña por aquí: 404 (como si no existiera)", r.status_code == 404, r.text[:200])
    r = c.delete(f"/admins-plataforma/{guid_org}", params={"motivo": "prueba"}, headers=srv())
    rev("retirarla por aquí: 404", r.status_code == 404, r.text[:200])
    rev("y la cuenta sigue intacta", usuarios.para_login("rita@ejemplo.com") is not None)
    rev("las dos respuestas 404 son iguales a las de un guid que no existe", c.delete(f"/admins-plataforma/{uuid.uuid4()}", params={"motivo": "x"}, headers=srv()).json() == r.json())

    titulo("8 · Retirar")
    r = c.delete(f"/admins-plataforma/{guid_beto}", headers=srv())
    rev("sin motivo: 422", r.status_code == 422, r.text[:200])
    r = c.delete(f"/admins-plataforma/{guid_beto}", params={"motivo": "   "}, headers=srv())
    rev("con un motivo en blanco: 400", r.status_code == 400, r.text[:200])
    rev("y no se retiró", "beto@ejemplo.com" in correos())
    r = c.delete(f"/admins-plataforma/{guid_beto}", params={"motivo": "Ya no trabaja aquí"}, headers=srv())
    rev("con motivo se retira: 200", r.status_code == 200 and r.json() == {"retirado": True, "email": "beto@ejemplo.com"}, r.text[:200])
    rev("ya no sale en la lista", "beto@ejemplo.com" not in correos())
    rev("ya no puede entrar", entrar("beto@ejemplo.com", "lo-que-sea").status_code == 401)
    r = c.delete(f"/admins-plataforma/{guid_beto}", params={"motivo": "otra vez"}, headers=srv())
    rev("retirarlo otra vez: 404", r.status_code == 404, r.text[:200])
    rev("su correo queda libre para darse de alta otra vez", crear("beto@ejemplo.com").status_code == 201)

    titulo("9 · No se retira al último administrador activo")
    # Quedan Ada (activa), Beto (nuevo, pendiente), Carla, Diego y Elena. Se retiran todos menos uno ACTIVO: los pendientes también
    # cuentan como administradores activos (`activo`), así que se retira a todos menos a Ada.
    for correo_a_retirar in ("beto@ejemplo.com", "carla@ejemplo.com", "diego@ejemplo.com", "elena@ejemplo.com", "gina@ejemplo.com"):
        g = next(a["guid"] for a in lista() if a["email"] == correo_a_retirar)
        r = c.delete(f"/admins-plataforma/{g}", params={"motivo": "limpieza de la prueba"}, headers=srv())
        assert r.status_code == 200, r.text
    rev("solo queda Ada", correos() == ["ada@ejemplo.com"])
    r = c.delete(f"/admins-plataforma/{guid_ada}", params={"motivo": "intento de dejar sin administrador"}, headers=srv())
    rev("retirar al último: 409 «ultimo_superadmin»", r.status_code == 409 and r.json()["detail"]["codigo"] == "ultimo_superadmin", r.text[:200])
    rev("y sigue ahí, pudiendo entrar", correos() == ["ada@ejemplo.com"] and entrar("ada@ejemplo.com", "Cobre-Lento-Azul-47!").status_code == 200)

    titulo("10 · Sesiones y enlaces al retirar")
    nuevo = crear("fabi@ejemplo.com").json()
    primer_acceso("fabi@ejemplo.com", nuevo["contrasenaTemporal"], "Rumbo-Sereno-Azul-47!")
    s = entrar("fabi@ejemplo.com", "Rumbo-Sereno-Azul-47!").json()
    rev("Fabi entra y tiene sesión", next(a for a in lista() if a["email"] == "fabi@ejemplo.com")["sesionActiva"] is True)
    c.delete(f"/admins-plataforma/{nuevo['administrador']['guid']}", params={"motivo": "prueba de sesiones"}, headers=srv())
    rev("al retirarla, su token deja de servir («el usuario ya no existe»)", c.get("/auth/yo", headers={**srv(), "Authorization": f"Bearer {s['accessToken']}"}).status_code in (401, 403, 404))
    rev("y no sale en la lista", "fabi@ejemplo.com" not in correos())

    titulo("11 · Sin la llave de servicio, nada")
    rev("listar sin llave: 401", c.get("/admins-plataforma/").status_code == 401)
    rev("crear sin llave: 401 y no crea nada", c.post("/admins-plataforma/", json={"email": "z@ejemplo.com", "nombre": "Z", "apellidos": "Z"}).status_code == 401 and "z@ejemplo.com" not in correos())
    rev("regenerar sin llave: 401", c.post(f"/admins-plataforma/{guid_ada}/reenviar-invitacion").status_code == 401)
    rev("retirar sin llave: 401", c.delete(f"/admins-plataforma/{guid_ada}", params={"motivo": "x"}).status_code == 401)
    rev("con una llave equivocada: 401", c.get("/admins-plataforma/", headers={"x-api-key": "otra"}).status_code == 401)

    titulo("12 · Rastro")
    creados = eventos("USER_CREATED")
    rev("cada alta deja USER_CREATED con actor «monitor» y qué pasó con el correo", any(e.get("actor") == "monitor" and e.get("correo") == "enviado" for e in creados) and any(e.get("correo") == "sin_canal" for e in creados) and any(e.get("correo") == "fallo" for e in creados) and any(e.get("correo") == "omitido" for e in creados), str(creados[:2]))
    rev("el alta anota el rol y que no es de ninguna organización", all(e.get("rol") == "ADMIN_PLATAFORMA" and e.get("tenantGuid") is None for e in creados if e.get("actor") == "monitor"))
    rev("regenerar deja INVITATION_REISSUED con actor «monitor»", any(e.get("usuarioGuid") == guid_beto and e.get("actor") == "monitor" for e in eventos("INVITATION_REISSUED")))
    borrados = eventos("USER_DELETED")
    rev("retirar deja USER_DELETED con actor, motivo y correo", any(e.get("email") == "beto@ejemplo.com" and e.get("motivo") == "Ya no trabaja aquí" and e.get("actor") == "monitor" and e.get("esAdminPlataforma") is True for e in borrados), str(borrados[:1]))
    todo = pruebas_sql.volcado(BASE_SQL)
    rev("ningún renglón de la bitácora lleva una contraseña temporal (se revisaron todas las que las rutas devolvieron)", len(temporales_devueltas) >= 8 and not any(t in todo for t in temporales_devueltas) and "contrasenaTemporal" not in todo, str(len(temporales_devueltas)))
    rev("los intentos rechazados no dejan alta ni retiro", sum(1 for e in borrados if e.get("motivo") == "intento de dejar sin administrador") == 0)

    titulo("13 · Los scripts de siempre siguen funcionando con lo creado desde aquí")
    rev("un administrador creado por aquí es el mismo que ve `bootstrap_admin` (no se puede repetir)", crear("ada@ejemplo.com").status_code == 409 and usuarios.para_login("ada@ejemplo.com")["esAdminPlataforma"] is True)

    titulo("14 · Retirar cuentas de organización (con aviso si una organización se queda sin administrador)")

    def cuenta_org(email: str, nombre: str) -> str:
        return usuarios.crear_usuario(email, nombre, "Prueba", auth.hash_de(auth.contrasena_temporal()))["guid"]

    def organizacion(nombre: str, *admins: str) -> str:
        t = tenants_registro.crear(nombre, admins[0])["guid"]
        for a in admins:
            usuarios.agregar_membresia(a, t, "ADMIN")
        return t

    uno = cuenta_org("uno@ejemplo.com", "Uno")
    t_uno = organizacion("Organización Uno", uno)
    analista = cuenta_org("ana@ejemplo.com", "Ana")
    usuarios.agregar_membresia(analista, t_uno, "ANALISTA")
    dos, tres = cuenta_org("dos@ejemplo.com", "Dos"), cuenta_org("tres@ejemplo.com", "Tres")
    t_dos = organizacion("Organización Dos", dos, tres)
    cuatro, cinco = cuenta_org("cuatro@ejemplo.com", "Cuatro"), cuenta_org("cinco@ejemplo.com", "Cinco")
    t_tres = organizacion("Organización Tres", cuatro, cinco)
    usuarios.cambiar_estado(cinco, False, "prueba")

    def ver(g: str):
        return c.get(f"/admins-plataforma/cuentas/{g}", headers=srv())

    def retirar_org(g: str, motivo: str | None = "Ya no trabaja aquí", **extra):
        params = {**({"motivo": motivo} if motivo is not None else {}), **extra}
        return c.delete(f"/admins-plataforma/cuentas/{g}", params=params, headers=srv())

    r = ver(uno)
    d = r.json()
    rev("ver al único administrador de una organización: dice cuál se quedaría sin administrador", r.status_code == 200 and d["organizacionesSinAdmin"] == [{"guid": t_uno, "nombre": "Organización Uno"}], r.text[:300])
    rev("y trae su rol en cada organización", d["membresias"] == [{"organizacion": {"guid": t_uno, "nombre": "Organización Uno"}, "rol": "ADMIN", "rolNombre": "Administrador"}] and d["email"] == "uno@ejemplo.com", str(d["membresias"]))
    rev("si la organización tiene otro administrador activo, ninguna se queda sin él", ver(dos).json()["organizacionesSinAdmin"] == [])
    rev("un administrador DESACTIVADO no cuenta: la organización se quedaría sin quien entre", ver(cuatro).json()["organizacionesSinAdmin"] == [{"guid": t_tres, "nombre": "Organización Tres"}])
    rev("una cuenta que no es administrador no deja a nadie sin administrador", ver(analista).json()["organizacionesSinAdmin"] == [])
    rev("un administrador de plataforma por /cuentas: 404", ver(guid_ada).status_code == 404)
    rev("una cuenta que no existe: 404", ver(str(uuid.uuid4())).status_code == 404)

    rev("retirar sin motivo: 422", retirar_org(uno, None).status_code == 422)
    rev("con un motivo en blanco: 400", retirar_org(uno, "   ").status_code == 400)
    r = retirar_org(uno)
    rev("al único administrador, sin confirmar: 409 «organizacion_sin_admin» con la lista", r.status_code == 409 and r.json()["detail"]["codigo"] == "organizacion_sin_admin" and r.json()["detail"]["organizaciones"] == [{"guid": t_uno, "nombre": "Organización Uno"}] and "Organización Uno" in r.json()["detail"]["mensaje"], r.text[:300])
    rev("y no se retiró", usuarios.para_login("uno@ejemplo.com") is not None)
    r = retirar_org(uno, dejarSinAdmin="true")
    rev("confirmándolo se retira: 200 y dice qué organización quedó sin administrador", r.status_code == 200 and r.json() == {"retirado": True, "email": "uno@ejemplo.com", "organizacionesSinAdmin": [{"guid": t_uno, "nombre": "Organización Uno"}]}, r.text[:300])
    rev("ya no puede entrar y ya no sale entre los usuarios de su organización", usuarios.para_login("uno@ejemplo.com") is None and "uno@ejemplo.com" not in [u["email"] for u in usuarios.de_tenant(t_uno)])
    rev("retirarla otra vez: 404", retirar_org(uno, dejarSinAdmin="true").status_code == 404)
    rev("su correo queda libre", cuenta_org("uno@ejemplo.com", "Uno otra vez") is not None)

    r = retirar_org(dos)
    rev("a un administrador con otro al lado se le retira sin confirmar nada", r.status_code == 200 and r.json()["organizacionesSinAdmin"] == [], r.text[:200])
    rev("y entonces el que queda es el único", ver(tres).json()["organizacionesSinAdmin"] == [{"guid": t_dos, "nombre": "Organización Dos"}])
    r = retirar_org(analista)
    rev("una cuenta que no es administrador se retira sin confirmar nada", r.status_code == 200, r.text[:200])

    r = c.delete(f"/admins-plataforma/cuentas/{guid_ada}", params={"motivo": "x", "dejarSinAdmin": "true"}, headers=srv())
    rev("retirar a un administrador de plataforma por /cuentas: 404, y sigue ahí", r.status_code == 404 and correos() == ["ada@ejemplo.com"], r.text[:200])
    rev("sin la llave de servicio: 401 al ver y al retirar", c.get(f"/admins-plataforma/cuentas/{tres}").status_code == 401 and c.delete(f"/admins-plataforma/cuentas/{tres}", params={"motivo": "x"}).status_code == 401)
    borrados = eventos("USER_DELETED")
    rev(
        "el retiro deja USER_DELETED con actor «monitor», motivo y la organización que quedó sin administrador",
        any(e.get("usuarioGuid") == uno and e.get("actor") == "monitor" and e.get("esAdminPlataforma") is False and e.get("organizacionesSinAdmin") == [t_uno] and e.get("motivo") == "Ya no trabaja aquí" for e in borrados),
        str([e for e in borrados if e.get("usuarioGuid") == uno]),
    )
    rev("el intento sin confirmar no dejó retiro", sum(1 for e in borrados if e.get("usuarioGuid") == uno) == 1)

    titulo("15 · Restablecer la contraseña de quien la olvidó (ya hizo su primer acceso)")

    def restablecer(ruta: str):
        return anotar_temporal(c.post(f"/admins-plataforma/{ruta}/restablecer-contrasena", headers=srv()))

    rev("Ada (superadmin, activa) entra con su contraseña definitiva", entrar("ada@ejemplo.com", "Cobre-Lento-Azul-47!").status_code == 200)
    rev("y tiene sesión abierta", next(a for a in lista() if a["email"] == "ada@ejemplo.com")["sesionActiva"] is True)
    r = restablecer(guid_ada)
    d = r.json()
    rev("restablecer: 200 con su correo y una contraseña temporal", r.status_code == 200 and d["email"] == "ada@ejemplo.com" and len(d["contrasenaTemporal"]) >= 12, r.text[:200])
    ada = next(a for a in lista() if a["email"] == "ada@ejemplo.com")
    rev("se le cerraron las sesiones y vuelve a «pendiente» (primer acceso)", ada["sesionActiva"] is False and ada["estado"] == "pendiente" and ada["temporalEmitidaEn"], str(ada))
    rev("la contraseña de antes ya no sirve", entrar("ada@ejemplo.com", "Cobre-Lento-Azul-47!").status_code == 401)
    s = entrar("ada@ejemplo.com", d["contrasenaTemporal"])
    rev("la temporal sí, y al entrar tendrá que poner una propia", s.status_code == 200 and s.json()["usuario"]["debeCambiarContrasena"] is True, s.text[:200])
    primer_acceso("ada@ejemplo.com", d["contrasenaTemporal"], "Trigo-Manso-Rojo-52!")
    rev("pone la suya y queda activa otra vez", entrar("ada@ejemplo.com", "Trigo-Manso-Rojo-52!").status_code == 200 and next(a for a in lista() if a["email"] == "ada@ejemplo.com")["estado"] == "activo")

    r = restablecer(f"cuentas/{tres}")
    rev("una cuenta de organización que sigue en su primer acceso: 200", r.status_code == 200 and r.json()["email"] == "tres@ejemplo.com", r.text[:200])
    primer_acceso("tres@ejemplo.com", r.json()["contrasenaTemporal"], "Nube-Alta-Verde-31!")
    r = restablecer(f"cuentas/{tres}")
    rev("y ya activa, también: la definitiva deja de servir y la temporal entra", r.status_code == 200 and entrar("tres@ejemplo.com", "Nube-Alta-Verde-31!").status_code == 401 and entrar("tres@ejemplo.com", r.json()["contrasenaTemporal"]).status_code == 200, r.text[:200])

    rev("un superadmin por /cuentas: 404", restablecer(f"cuentas/{guid_ada}").status_code == 404)
    rev("una cuenta de organización por la ruta de superadmins: 404", restablecer(tres).status_code == 404)
    rev("una que no existe, o ya retirada: 404", restablecer(str(uuid.uuid4())).status_code == 404 and restablecer(f"cuentas/{analista}").status_code == 404)
    rev("sin la llave de servicio: 401", c.post(f"/admins-plataforma/cuentas/{tres}/restablecer-contrasena").status_code == 401 and c.post(f"/admins-plataforma/{guid_ada}/restablecer-contrasena").status_code == 401)
    rev("la contraseña de Ada no cambió por los intentos fallidos", entrar("ada@ejemplo.com", "Trigo-Manso-Rojo-52!").status_code == 200)
    restablecidas = eventos("PASSWORD_RESET_BY_ADMIN")
    rev(
        "cada restablecimiento deja PASSWORD_RESET_BY_ADMIN con actor «monitor» (uno de Ada, dos de Tres)",
        [e.get("usuarioGuid") for e in restablecidas] == [guid_ada, tres, tres] and all(e.get("actor") == "monitor" for e in restablecidas)
        and restablecidas[0].get("esAdminPlataforma") is True and restablecidas[1].get("esAdminPlataforma") is False,
        str(restablecidas),
    )
    texto = json.dumps(restablecidas, ensure_ascii=False)
    rev("y ninguna contraseña queda en la bitácora", not any(t in texto for t in temporales_devueltas))

    titulo("16 · Crear el administrador de una organización desde Monitor (existente o nueva), a nombre de un superadmin")

    def crear_cuenta(**datos):
        cuerpo = {"email": "x@ejemplo.com", "nombre": "Xavier", "apellidos": "Prueba", "aNombreDe": guid_ada, "enviarCorreo": False, **datos}
        return anotar_temporal(c.post("/admins-plataforma/cuentas", json=cuerpo, headers=srv()))

    r = c.get("/admins-plataforma/organizaciones", headers=srv())
    orgs = {o["nombre"]: o for o in r.json()["organizaciones"]}
    rev("las organizaciones activas, por nombre, con su código", r.status_code == 200 and {"Organización Dos", "Organización Tres"} <= set(orgs) and all(o["codigo"] for o in orgs.values()), r.text[:300])
    tenants_registro.cambiar_estado(t_tres, "SUSPENDED")
    rev("una suspendida no sale", "Organización Tres" not in {o["nombre"] for o in c.get("/admins-plataforma/organizaciones", headers=srv()).json()["organizaciones"]})

    r = crear_cuenta(email="seis@ejemplo.com", nombre="Seis", apellidos="Sánchez Soto", organizacion=t_dos)
    d = r.json()
    rev("en una organización que ya existe: 201 con la cuenta, la organización y la contraseña", r.status_code == 201 and d["cuenta"]["email"] == "seis@ejemplo.com" and d["organizacion"] == {"guid": t_dos, "nombre": "Organización Dos", "nueva": False} and len(d["contrasenaTemporal"]) >= 12 and d["correo"] == "omitido", r.text[:300])
    seis = d["cuenta"]["guid"]
    rev("queda como administrador de esa organización, pendiente de su primer acceso", d["cuenta"]["estado"] == "pendiente" and any(m["tenantGuid"] == t_dos and m["rol"] == "ADMIN" for m in usuarios.por_guid(seis)["membresias"]))
    s = entrar("seis@ejemplo.com", d["contrasenaTemporal"])
    rev("su contraseña temporal sirve para entrar, y tendrá que cambiarla", s.status_code == 200 and s.json()["usuario"]["debeCambiarContrasena"] is True and s.json()["usuario"]["esAdminPlataforma"] is False, s.text[:200])
    rev("Organización Dos ya no depende de un solo administrador", ver(tres).json()["organizacionesSinAdmin"] == [])

    canal_real()
    n_antes = len(enviados)
    r = crear_cuenta(email="siete@ejemplo.com", nombre="Siete", organizacionNueva="  Seguros   del Norte ", enviarCorreo=True)
    d = r.json()
    rev("con una organización NUEVA: la crea con esta cuenta como su administrador", r.status_code == 201 and d["organizacion"]["nombre"] == "Seguros del Norte" and d["organizacion"]["nueva"] is True, r.text[:300])
    t_nueva = d["organizacion"]["guid"]
    org_nueva = tenants_registro.por_guid(t_nueva)
    rev("la organización queda activa, con su código y su administrador", org_nueva["estado"] == "ACTIVE" and org_nueva["codigo"] and org_nueva["adminGuid"] == d["cuenta"]["guid"], str(org_nueva))
    rev("y es el único administrador: si se retirara, se avisaría", ver(d["cuenta"]["guid"]).json()["organizacionesSinAdmin"] == [{"guid": t_nueva, "nombre": "Seguros del Norte"}])
    rev("la bienvenida sale con la contraseña que se devolvió", d["correo"] == "enviado" and len(enviados) == n_antes + 1 and enviados[-1]["destino"] == "siete@ejemplo.com" and d["contrasenaTemporal"] in enviados[-1]["texto"], d["correo"])
    sin_canal()

    altas = [e for e in eventos("USER_CREATED") if e.get("usuarioGuid") in (seis, d["cuenta"]["guid"])]
    rev(
        "la bitácora pone el alta a nombre del superadmin elegido, con via «monitor» y su organización",
        len(altas) == 2 and all(e.get("actor") == guid_ada and e.get("via") == "monitor" and e.get("rol") == "ADMIN" for e in altas)
        and [e.get("tenantGuid") for e in altas] == [t_dos, t_nueva] and [e.get("organizacionNueva") for e in altas] == [False, True],
        str(altas),
    )
    creados_ada = {x["email"]: x for x in next(a for a in lista() if a["guid"] == guid_ada)["creados"]}
    rev(
        "y salen entre los que creó Ada, marcadas como hechas desde Monitor",
        creados_ada.get("seis@ejemplo.com", {}).get("desdeMonitor") is True and creados_ada["siete@ejemplo.com"]["organizacion"] == {"guid": t_nueva, "nombre": "Seguros del Norte"},
        str(creados_ada.get("seis@ejemplo.com")),
    )

    antes_orgs = len(tenants_registro.listar())
    r = crear_cuenta(email="seis@ejemplo.com", organizacionNueva="No Debe Existir")
    rev("un correo ya registrado: 409 «ya_existe», y la organización nueva NO se crea", r.status_code == 409 and r.json()["detail"]["codigo"] == "ya_existe" and len(tenants_registro.listar()) == antes_orgs, r.text[:200])
    rev("ni organización ni nombre nuevo: 400", crear_cuenta(email="o1@ejemplo.com").json()["detail"]["codigo"] == "organizacion_requerida")
    rev("las dos a la vez: 400", crear_cuenta(email="o2@ejemplo.com", organizacion=t_dos, organizacionNueva="Otra").status_code == 400)
    rev("una organización que no existe: 404", crear_cuenta(email="o3@ejemplo.com", organizacion=str(uuid.uuid4())).status_code == 404)
    r = crear_cuenta(email="o4@ejemplo.com", organizacion=t_tres)
    rev("una suspendida: 409 «organizacion_inactiva»", r.status_code == 409 and r.json()["detail"]["codigo"] == "organizacion_inactiva", r.text[:200])
    rev("a nombre de una cuenta que no es superadmin: 400", crear_cuenta(email="o5@ejemplo.com", organizacion=t_dos, aNombreDe=tres).json()["detail"]["codigo"] == "a_nombre_de_invalido")
    rev("a nombre de un guid que no existe: 400", crear_cuenta(email="o6@ejemplo.com", organizacion=t_dos, aNombreDe=str(uuid.uuid4())).status_code == 400)
    rev("un correo inválido: 400", crear_cuenta(email="sin-arroba", organizacion=t_dos).status_code == 400)
    rev("nada de lo rechazado creó cuentas", all(usuarios.para_login(f"o{i}@ejemplo.com") is None for i in range(1, 7)))
    rev("sin la llave de servicio: 401", c.post("/admins-plataforma/cuentas", json={}).status_code == 401 and c.get("/admins-plataforma/organizaciones").status_code == 401)
    rev("ninguna contraseña quedó en la bitácora", not any(t in json.dumps(eventos("USER_CREATED"), ensure_ascii=False) for t in temporales_devueltas))

    titulo("17 · Un superadmin retirado: las cuentas que creó no se tocan y se siguen viendo en «retirados»")

    def completa() -> dict:
        return c.get("/admins-plataforma/", headers=srv()).json()

    rev("de entrada la lista trae «retirados», sin los que se retiraron sin crear a nadie", completa().get("retirados") == [], str(completa().get("retirados")))
    zoe = crear("zoe@ejemplo.com", "Zoe", "Ruiz Mora").json()["administrador"]["guid"]
    d = anotar_temporal(c.post("/admins-plataforma/cuentas", json={"email": "ocho@ejemplo.com", "nombre": "Ocho", "apellidos": "Ochoa", "organizacion": t_dos, "aNombreDe": zoe, "enviarCorreo": False}, headers=srv())).json()
    ocho, temporal_ocho = d["cuenta"]["guid"], d["contrasenaTemporal"]
    antes_ocho = usuarios.por_guid(ocho)
    r = c.delete(f"/admins-plataforma/{zoe}", params={"motivo": "Ya no trabaja en la empresa"}, headers=srv())
    rev("se retira a Zoe: 200", r.status_code == 200, r.text[:200])
    todo = completa()
    rev("ya no sale entre los administradores", zoe not in {a["guid"] for a in todo["administradores"]})
    ret = {x["guid"]: x for x in todo["retirados"]}
    z = ret.get(zoe, {})
    rev(
        "sale en «retirados» con su nombre, su correo, cuándo y el motivo",
        z.get("email") == "zoe@ejemplo.com" and z.get("nombre") == "Zoe" and z.get("apellidos") == "Ruiz Mora" and z.get("motivo") == "Ya no trabaja en la empresa" and bool(z.get("retiradoEn")),
        str(z),
    )
    rev(
        "con la cuenta que creó, su organización y su estado",
        [x["email"] for x in z.get("creados", [])] == ["ocho@ejemplo.com"] and z["creados"][0]["organizacion"] == {"guid": t_dos, "nombre": "Organización Dos"}
        and z["creados"][0]["estado"] == "pendiente" and z["creados"][0]["desdeMonitor"] is True,
        str(z.get("creados")),
    )
    rev("sin hash ni nada de sesión", not ({"hash", "sesionActiva", "membresias"} & set(z)), str(sorted(z)))
    rev("los retirados que no crearon a nadie (Beto y los demás) no salen", set(ret) == {zoe}, str([x["email"] for x in ret.values()]))
    despues_ocho = usuarios.por_guid(ocho)
    rev("la cuenta que creó sigue igual: misma organización, mismo rol, activa", despues_ocho["membresias"] == antes_ocho["membresias"] and despues_ocho["activo"] is True)
    rev("y su contraseña sigue sirviendo para entrar", entrar("ocho@ejemplo.com", temporal_ocho).status_code == 200)
    rev("una cuenta retirada de una organización no sale como superadmin retirado", uno not in ret)
finally:
    sin_canal()
    shutil.rmtree(RAIZ, ignore_errors=True)

print()
if fallos:
    print(f"{fallos} FALLA(S)")
    raise SystemExit(1)
print("Todo bien.")

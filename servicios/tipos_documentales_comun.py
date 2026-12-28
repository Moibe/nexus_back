"""Lo que define a un tipo documental, aparte de dónde se guarda: qué es un tipo válido, cómo se ve hacia afuera y sus errores.

Lo usa `tipos_documentales_sql.py` (la tabla `nexus.documentTypes`), y a través de él la puerta pública,
`servicios/tipos_documentales.py`, que es la que documenta el dominio. (Hasta el 2026-11-11 lo compartía con el almacenamiento en JSONL,
`tipos_documentales_archivo.py`, que ya no existe.)
"""

import json
import re
from datetime import datetime, timezone

from servicios.esquema import esquema_desde_campos

ESTADOS = ("borrador", "activo", "archivado")

# El id lo usa el clasificador (`normalizar_nombre`, hasta 64 caracteres, [a-z0-9_-]) y Google nombra procesadores con él:
# solo minúsculas, dígitos y guiones, y que empiece con `tipo-`. La tabla lo exige también, con su CHECK.
RE_ID = re.compile(r"^tipo-[a-z0-9-]{6,58}$")
#: El id de un proceso del motor de reglas (el mismo patrón que `procesos._RE_ID`): con uno se verifica un documento al cargarlo (NEX-678).
RE_PROCESO = re.compile(r"^proceso-[a-z0-9-]{6,58}$")

#: Tope del documento de un tipo, ya serializado. Un tipo normal pesa unos KB; con muchos ejemplos recortados, decenas.
TOPE_BYTES = 1_000_000

#: Largo máximo de las «instrucciones para la extracción» de un tipo (`datos.instrucciones`, opcionales). Viajan a Google como el
#: `documentPrompt` del extractor (ver `esquema.esquema_desde_campos`): un párrafo de contexto, no un manual.
MAX_INSTRUCCIONES = 1000

#: NEX-677: cuánto tiene que coincidir (0-100) el formato de un documento con los ejemplos de referencia del tipo para darlo por verificado, si el tipo no trae
#: el suyo (`umbralFormato`). Por qué 60: `servicios/verificar_formato.py`.
UMBRAL_FORMATO = 60

#: Lo que NO se acepta dentro de `datos`: lo pone el servidor.
RESERVADAS = frozenset({"revision", "creadoPor", "creadoEn", "modificadoPor", "modificadoEn", "tenant", "meta"})


class TipoInvalido(ValueError):
    """Lo que llegó no es un tipo documental guardable."""


class NoEncontrado(LookupError):
    """No hay tal tipo EN ESA organización (o no existe: no se distingue)."""


class Conflicto(Exception):
    """Alguien lo guardó antes: `revision_actual` es la vigente, o `None` si el id ya es de otro."""

    def __init__(self, revision_actual: int | None):
        super().__init__("conflicto de revisión")
        self.revision_actual = revision_actual


class NombreRepetido(Exception):
    """Ya hay OTRO tipo documental con ese nombre en la organización. Ver `exigir_nombre_libre`."""

    def __init__(self):
        super().__init__("nombre repetido")


class TipoActivo(Exception):
    """Se quiso cambiar la DEFINICIÓN de un tipo que está activo y sigue activo. Ver `exigir_definicion_intacta`. `partes` dice qué cambió."""

    def __init__(self, partes: list[str]):
        super().__init__("tipo activo")
        self.partes = partes


def clave_de_nombre(nombre: object) -> str:
    """Con qué se compara un nombre para saber si choca con otro: sin espacios de más y sin distinguir mayúsculas.

    Es la misma regla que ya usan los procesos. «Cédula  profesional » y «CÉDULA PROFESIONAL» chocan;
    «Cedula profesional» (sin acento) no: es otra palabra.
    """
    return " ".join(str(nombre).split()).casefold()


def exigir_nombre_libre(nuevo: dict, actual: dict | None, otros: list[dict]) -> None:
    """`NombreRepetido` si al guardar `nuevo` el tipo pasa a OCUPAR un nombre que ya ocupa otro tipo de la organización.

    La regla (Moibe, 2026-11-04): el nombre de un tipo documental es único en su organización. Dos tipos con el mismo nombre son dos
    categorías iguales para el clasificador (el nombre es su `displayName`, y la descripción suele ser parecida) y no se distinguen
    en ningún lado donde se listan por nombre: la Biblioteca, los menús del motor de reglas o la columna «Tipo documental» de un
    expediente.

    - Un tipo ARCHIVADO no ocupa nombre: no se lista ni entra al clasificador, así que su nombre se puede volver a usar. Guardar uno
      archivado nunca choca, y los archivados de `otros` no cuentan.
    - Solo se revisa cuando el tipo ENTRA a un nombre: al crearse, al cambiar de nombre (más allá de mayúsculas o espacios) o al
      dejar de estar archivado. Guardar sin tocar el nombre —activarlo, subirle un ejemplo— no puede fallar por un
      duplicado que ya existía antes de esta regla (el mismo criterio que en procesos); esos se resuelven renombrando uno.

    `nuevo` y `actual` son los `datos` (el que llega y el vigente, o `None` si el tipo es nuevo); `otros`, los `datos` de los DEMÁS
    tipos de la organización (al menos `nombre` y `estado`). Quien llama sabe si hace falta leer `otros`: `entra_a_un_nombre`.
    """
    if not entra_a_un_nombre(nuevo, actual):
        return
    clave = clave_de_nombre(nuevo.get("nombre", ""))
    if any(o.get("estado") != "archivado" and clave_de_nombre(o.get("nombre", "")) == clave for o in otros):
        raise NombreRepetido()


def entra_a_un_nombre(nuevo: dict, actual: dict | None) -> bool:
    """Si este guardado hace que el tipo pase a ocupar un nombre que antes no ocupaba (ver `exigir_nombre_libre`).

    Separado para que el almacenamiento en SQL no lea —ni bloquee— los demás tipos de la organización en cada guardado: la mayoría
    (el asistente guarda con cada tecla) no tocan el nombre.
    """
    if nuevo.get("estado") == "archivado":
        return False
    if actual is None or actual.get("estado") == "archivado":
        return True
    return clave_de_nombre(actual.get("nombre", "")) != clave_de_nombre(nuevo.get("nombre", ""))


# ── Un tipo activo no se edita (NEX-640 «BS-15», Moibe, 2026-12-08: «que la API rechace editar un tipo activo») ─────────────────────────
#
# La pantalla ya no deja «Editar» un tipo activo: para cambiarlo se desactiva (vuelve a borrador) o se crea una versión nueva, y al volver
# a activarlo `/procesadores/activar` publica el esquema en Google. La API sí aceptaba un PUT que le cambiara los campos y lo dejara activo,
# y entonces lo guardado dejaba de ser lo que usan el clasificador y el extractor, sin que nadie lo notara (OBS-02 del reporte del 7-dic).
#
# Lo que se protege es la DEFINICIÓN, lo que esos dos usan: el nombre y la descripción (las categorías del clasificador), el esquema que se
# manda al extractor (`esquema.esquema_desde_campos`: campos, tipos de dato, obligatorio, cardinalidad, valores de lista, subcampos,
# descripciones y ejemplos), los nombres de los campos (con ellos se guardan los datos extraídos) y qué procesador y versión tiene.
#
# Lo demás de un tipo activo se sigue guardando: sus documentos y recortes de ejemplo, la marca «ejemplo documental» y el umbral de formato, el orden, las
# instrucciones (desde el 2026-11-10 ya no viajan al extractor y la pantalla ya no las ofrece) y el cambio de estado (desactivarlo o crear
# versión nueva lo regresan a borrador, y AHÍ sí se edita). También quedan fuera, por ahora, el umbral de confianza y la regla de
# normalización de cada campo: no cambian lo que lee el extractor, y la pantalla, al leer un tipo creado por API, reescribe a su manera los
# valores que no conoce, así que compararlos rechazaría guardados legítimos (subir un ejemplo).
#
# Por esa misma razón los campos se comparan COMO LOS LEE LA PANTALLA (`leerCampo` y `leerSubcampo` de `configuracion.svelte.ts`): sin sus
# ids, que regenera en cada lectura; sin lo que es solo de captura; y con un tipo de dato que no conoce leído como vacío, que el esquema
# trata como texto igual que a uno que falte. Así un PUT de la pantalla sobre un tipo activo que solo agrega un ejemplo no cuenta como edición.

_TIPOS_DE_CAMPO = ("texto", "numero", "fecha", "moneda", "booleano", "lista", "grupo")
_TIPOS_DE_SUBCAMPO = ("texto", "numero", "fecha", "moneda", "booleano")


def _texto(valor: object) -> str:
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def campos_como_los_lee_la_pantalla(campos: object) -> list[dict]:
    if not isinstance(campos, list):
        return []
    salida = []
    for c in campos:
        if not isinstance(c, dict):
            continue
        tipo = c.get("tipoDato")
        salida.append(
            {
                "nombre": c.get("nombre") if isinstance(c.get("nombre"), str) else "",
                "tipoDato": tipo if tipo in _TIPOS_DE_CAMPO else "",
                "valorEstructura": c.get("valorEstructura") if isinstance(c.get("valorEstructura"), str) else "",
                "descripcion": c.get("descripcion") if isinstance(c.get("descripcion"), str) else "",
                "obligatorio": c.get("obligatorio") is True,
                "cardinalidad": "multiple" if c.get("cardinalidad") == "multiple" else "unico",
                "valoresLista": [v for v in c.get("valoresLista") or [] if isinstance(v, str)] if isinstance(c.get("valoresLista"), list) else [],
                "subcampos": [
                    {
                        "nombre": s.get("nombre") if isinstance(s.get("nombre"), str) else "",
                        "tipoDato": s.get("tipoDato") if s.get("tipoDato") in _TIPOS_DE_SUBCAMPO else "",
                        "descripcion": s.get("descripcion") if isinstance(s.get("descripcion"), str) else "",
                        "obligatorio": s.get("obligatorio") is True,
                    }
                    for s in (c.get("subcampos") if isinstance(c.get("subcampos"), list) else [])
                    if isinstance(s, dict)
                ],
            }
        )
    return salida


def _version(datos: dict) -> int:
    v = datos.get("version")
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 1


def _definicion(datos: dict) -> dict[str, object]:
    """Las partes de la definición de un tipo, cada una lista para compararse (ver el bloque de arriba)."""
    nombre, descripcion = _texto(datos.get("nombre")), _texto(datos.get("descripcion"))
    campos = campos_como_los_lee_la_pantalla(datos.get("campos"))
    try:
        # Sin el nombre ni la descripción del tipo (el esquema los lleva como `displayName` y `description`): esos se comparan aparte, y así
        # renombrarlo no se reporta también como «los campos».
        esquema = json.dumps(esquema_desde_campos("", "", campos), sort_keys=True, ensure_ascii=False)
    except Exception:  # noqa: BLE001 — un esquema que no se arma se compara por sus campos tal cual
        esquema = json.dumps(campos, sort_keys=True, ensure_ascii=False)
    return {
        "el nombre": nombre,
        "la descripción": descripcion,
        "los campos": (esquema, [(c["nombre"].strip(), [s["nombre"].strip() for s in c["subcampos"]]) for c in campos]),
        "el procesador o la versión": (_texto(datos.get("procesadorId")), _texto(datos.get("procesadorVersion")), _version(datos)),
    }


def exigir_definicion_intacta(nuevo: dict, actual: dict | None) -> None:
    """`TipoActivo` si el tipo ESTÁ activo, se guarda activo y le cambia la definición. `nuevo` y `actual` son los `datos`.

    Crear, guardar un borrador, activarlo (borrador → activo), desactivarlo o archivarlo (activo → otra cosa) no pasan por aquí.
    """
    if actual is None or actual.get("estado") != "activo" or nuevo.get("estado") != "activo":
        return
    antes, ahora_ = _definicion(actual), _definicion(nuevo)
    partes = [parte for parte in antes if antes[parte] != ahora_[parte]]
    if partes:
        raise TipoActivo(partes)


def texto_de_tipo_activo(partes: list[str]) -> str:
    """El mensaje del 409 `tipo_activo`."""
    cambio = partes[0] if len(partes) == 1 else ", ".join(partes[:-1]) + " y " + partes[-1]
    return (
        f"Este tipo documental está activo y su definición no se puede editar (cambiaba {cambio}). Para cambiarla, desactívalo o crea una "
        "versión nueva (guárdalo en estado «borrador»), edítalo y vuelve a activarlo."
    )


def umbral_de_formato(datos: dict | None) -> int:
    """El umbral de coincidencia de formato de un tipo documental (sus `datos`): el suyo o, sin él, `UMBRAL_FORMATO` (NEX-677)."""
    umbral = (datos or {}).get("umbralFormato")
    return umbral if isinstance(umbral, int) and not isinstance(umbral, bool) and 1 <= umbral <= 100 else UMBRAL_FORMATO


def ahora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def momento(valor) -> str | None:
    """Una fecha de SQL Server (`datetime`, en UTC porque así se guarda) con la misma forma que las del almacén."""
    if valor is None:
        return None
    if isinstance(valor, str):
        return valor
    return valor.strftime("%Y-%m-%dT%H:%M:%SZ")


def validar(tipo_id: str, datos: object) -> dict:
    """Devuelve los `datos` limpios (sin lo que pone el servidor) o levanta `TipoInvalido`."""
    if not isinstance(tipo_id, str) or not RE_ID.match(tipo_id):
        raise TipoInvalido("El identificador del tipo documental no es válido.")
    if not isinstance(datos, dict):
        raise TipoInvalido("Faltan los datos del tipo documental.")
    nombre = datos.get("nombre")
    if not isinstance(nombre, str) or not nombre.strip() or len(nombre) > 200:
        raise TipoInvalido("El tipo documental necesita un nombre de hasta 200 caracteres.")
    if not isinstance(datos.get("descripcion", ""), str):
        raise TipoInvalido("La descripción del tipo documental debe ser texto.")
    instrucciones = datos.get("instrucciones", "")
    if not isinstance(instrucciones, str) or len(instrucciones) > MAX_INSTRUCCIONES:
        raise TipoInvalido(f"Las instrucciones para la extracción deben ser texto de hasta {MAX_INSTRUCCIONES} caracteres.")
    if datos.get("estado") not in ESTADOS:
        raise TipoInvalido("El estado del tipo documental no es válido.")
    if not isinstance(datos.get("procesadorId", ""), str):
        raise TipoInvalido("El procesador del tipo documental debe ser texto.")
    # NEX-678: con qué proceso se verifica un documento de este tipo al cargarlo (`tipos_documentales.verificacion_al_cargar`). Sin la llave, o nula, ninguno.
    verificacion = datos.get("verificacionAlCargar")
    if verificacion is not None and not (
        isinstance(verificacion, dict) and set(verificacion) == {"procesoId"} and isinstance(verificacion["procesoId"], str) and RE_PROCESO.match(verificacion["procesoId"])
    ):
        raise TipoInvalido("La verificación al cargar del tipo documental no es válida: se espera el proceso con que se verifica.")
    # NEX-677: el umbral de coincidencia de formato (`umbral_de_formato`). Sin la llave, o nula, el de fábrica.
    umbral = datos.get("umbralFormato")
    if umbral is not None and not (isinstance(umbral, int) and not isinstance(umbral, bool) and 1 <= umbral <= 100):
        raise TipoInvalido("El umbral de coincidencia de formato debe ser un número entero de 1 a 100.")
    limpio = {k: v for k, v in datos.items() if k not in RESERVADAS and k != "id"}
    if len(json.dumps(limpio, ensure_ascii=False).encode("utf-8")) > TOPE_BYTES:
        raise TipoInvalido("El tipo documental es demasiado grande para guardarse.")
    return limpio


def validar_revision(revision: int) -> None:
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise TipoInvalido("La revisión no es válida.")


def publico(t: dict) -> dict:
    """La forma en que el tipo sale hacia el front. `t` trae id, tenant, revision, datos y las cuatro marcas de quién y cuándo."""
    return {
        "id": t["id"],
        "revision": t["revision"],
        "datos": {**t["datos"], "id": t["id"]},
        "creadoPor": t["creadoPor"],
        "creadoEn": t["creadoEn"],
        "modificadoPor": t["modificadoPor"],
        "modificadoEn": t["modificadoEn"],
    }


def activos(tipos: list[dict], tenant: str) -> list[dict]:
    """Los tipos ACTIVOS de una organización con lo que su clasificador necesita. `tipos` ya viene en orden de creación."""
    return [
        {"id": t["id"], "nombre": t["datos"]["nombre"].strip(), "descripcion": (t["datos"].get("descripcion") or "").strip()}
        for t in tipos
        if t["tenant"] == tenant and t["datos"].get("estado") == "activo"
    ]


def dueños_de_procesadores(tipos: list[dict]) -> dict[str, dict]:
    """`{procesadorId: {tenant, tipo, version}}` de cada procesador que algún tipo conoce, vigente o de su historial.

    Es lo que usa la limpieza de procesadores huérfanos: lo que NO está aquí no tiene dueño en ninguna organización. Por eso
    `tipos` tiene que traer los de TODAS las organizaciones, no los de una.
    """
    dueños: dict[str, dict] = {}
    for t in tipos:
        d = t["datos"]
        if d.get("procesadorId"):
            dueños[d["procesadorId"]] = {"tenant": t["tenant"], "tipo": t["id"], "version": d.get("version")}
        vistas = list(d.get("historialVersiones") or [])
        if isinstance(d.get("versionEnEdicion"), dict):
            vistas.append(d["versionEnEdicion"])
        for v in vistas:
            if isinstance(v, dict) and v.get("procesadorId"):
                dueños.setdefault(v["procesadorId"], {"tenant": t["tenant"], "tipo": t["id"], "version": v.get("version")})
    return dueños

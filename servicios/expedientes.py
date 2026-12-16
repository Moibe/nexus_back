"""Registro de los EXPEDIENTES de cada organización.

## Qué es un expediente

Desde el 2026-10-29 (decisión de producto de Moibe) un expediente es solo un RECEPTÁCULO de documentos: la carpeta de un cliente o de un caso,
donde cae todo lo suyo. NO tiene tipo (antes era instancia de un tipo de expediente). Un expediente solo tiene un `nombre`; estado, folio o
una referencia del cliente se agregan cuando haya una necesidad real, no antes.

**Sin expedientes virtuales (Moibe, 2026-11-05: «voy a quitar los expedientes virtuales, ahora podremos meter el expediente completo a la ejecución
de un proceso»).** Entre el 2026-10-29 y ese día un expediente podía tener EXPEDIENTES VIRTUALES (subconjuntos de sus documentos, instancias de un tipo de
expediente virtual) para elegir cuáles documentos alimentaban a un proceso. Se quitaron: un proceso corre sobre el expediente COMPLETO
(`servicios/ejecuciones.py`) y los tipos documentales que dibuja en su lienzo son la declaración de qué documentos necesita. Lo único que sobrevive
de aquello es la marca de duplicados (ver abajo), ahora calculada sobre el expediente entero.

**Sin grupos (Moibe, 2026-11-06: «en aras de la simplicidad por el momento también quitaremos grupos, léase que los expedientes no se agruparán en
Grupos y no se requiere el menú»).** Entre el 2026-11-03 y ese día un expediente vivía en un GRUPO (áreas, departamentos, trimestres… cada organización
lo usaba como quería; migración `0010`, `servicios/grupos.py`). Se quitaron: el expediente ya no tiene `grupo` (ni en la lista, ni en el detalle, ni al
crearlo), `grupoId` ya no se pide al crear (si un cliente viejo todavía lo manda, se IGNORA) y las rutas `/grupos` y `PUT /expedientes/{id}/grupo` no
existen. La migración `0013` borra la tabla de grupos y la columna del expediente, sin vuelta atrás.

## Documentos y expedientes: muchos a muchos

Un documento puede estar en ningún expediente, en uno o en varios (`servicios/documentos.py`; el documento no sabe de ellos). El «void» NO
es un lugar ni una entidad: es un documento sin ninguna pertenencia, y `listar_documentos(sin_expediente=True)` lo encuentra. Sacar un
documento de su último expediente lo devuelve solo al void; nunca se borra un documento por salir de un expediente.

**Borrar un expediente** (Moibe, 2026-11-10: «que pueda borrar un expediente completo») quita el expediente y TODAS sus pertenencias, pero
ningún documento: igual que sacarlos uno por uno, los que no estaban en otro expediente vuelven al void. Su historial de ejecuciones
(`servicios/ejecuciones.py`) guarda el id y el nombre del expediente como texto, así que se conserva intacto.

La pertenencia es una entidad propia (`nexus.caseDocuments`, una fila por documento en un expediente): meter un documento es UNA sola
escritura y nada de esto toca al documento.

## Lo que decide el servidor

El `id` (`expediente-` + 32 hexadecimales), `creadoPor` y `creadoEn`. El nombre se limpia (espacios de más) y tiene tope de 200
caracteres. Dos expedientes pueden llamarse igual: un mismo cliente puede tener dos solicitudes.

## Lo que se calcula al consultar

`totalDocumentos` (cuántos tiene) y `tamanoBytes` (cuánto pesan, la suma de sus documentos) no se guardan: salen de la pertenencia y
de los documentos al consultar. Un documento que viaja de un expediente a otro, o sale, no obliga a reescribir nada.

## Duplicados (Moibe, 2026-11-03; sobre el expediente entero desde el 2026-11-05)

Si un expediente trae DOS O MÁS documentos del mismo tipo documental, no se sabe cuál es «el INE»: un proceso que usa ese tipo NO corre sobre él
(`servicios/ejecuciones.py`) y los documentos quedan marcados. Moibe, 2026-11-05: se MANTIENE, ahora sobre todo el expediente. La marca es solo
informativa y se calcula al leer, nunca se guarda (sacar uno de los dos la quita sola); `duplicados` es la función pura que la calcula y
`routers/expedientes.py` la usa para que el detalle traiga `duplicado` en cada documento y `duplicados` en el expediente.

## Cómo se guarda

En `nexus.cases` y la pertenencia en `nexus.caseDocuments` (migración `0003`, ver `servicios/expedientes_sql.py`). Los ids son de cada
organización: uno ajeno se contesta como un id que no existe, sin nombrar de quién es. Hasta el 2026-11-11, donde no había base, iban a un
JSONL por organización; ese camino ya no existe.
"""

import re

from servicios import almacen, expedientes_sql


MAX_NOMBRE = 200
#: Tope de documentos por expediente: un expediente normal tiene unas decenas; esto es para que un cliente descontrolado no lo infle.
MAX_DOCUMENTOS = 1000
#: Tope del motivo de un descarte (HU 4 de HITL).
MAX_MOTIVO = 500

#: Por qué salió un documento de un expediente (0030): alguien lo descartó, se eligió otro del mismo tipo, o se subió otro archivo en su lugar.
DESCARTE_MANUAL = "manual"
DESCARTE_OTRO_ELEGIDO = "otro_elegido"
DESCARTE_REEMPLAZADO = "reemplazado"
#: Entrega 3 (0032): el archivo se partió por páginas en varios documentos; sale a favor del primero.
DESCARTE_SEPARADO = "separado"
TIPOS_DE_DESCARTE = (DESCARTE_MANUAL, DESCARTE_OTRO_ELEGIDO, DESCARTE_REEMPLAZADO, DESCARTE_SEPARADO)

_RE_ID = re.compile(r"^expediente-[0-9a-f]{32}$")


class ExpedienteInvalido(ValueError):
    """Lo que llegó no se puede guardar (nombre vacío, expediente lleno…)."""


class NoEncontrado(LookupError):
    """No hay tal expediente EN ESA organización (o no existe: no se distingue)."""


class DocumentoNoEncontrado(LookupError):
    """El documento no existe en esa organización, o no está en ese expediente."""


def _limpiar_nombre(nombre: object) -> str:
    if not isinstance(nombre, str):
        raise ExpedienteInvalido("El nombre del expediente no es válido.")
    limpio = " ".join(nombre.split())
    if not limpio or len(limpio) > MAX_NOMBRE or not limpio.isprintable():
        raise ExpedienteInvalido("El nombre del expediente no es válido.")
    return limpio


def duplicados(documentos: list[dict], admiten_varios: frozenset[str] | set[str] = frozenset()) -> list[dict]:
    """Los tipos documentales que tienen DOS O MÁS documentos entre `documentos` (cada uno con su `id`, su `nombreOriginal` y su `tipoDocumental`,
    el de su última extracción o, si no se ha extraído, el de su última clasificación; uno sin tipo no cuenta). Moibe, 2026-11-03: con dos INE no se
    sabe cuál es «el INE», así que un proceso que lo usa NO corre sobre el expediente y los documentos quedan marcados; el 2026-11-05 se mantuvo, ahora
    sobre el expediente entero (ya no hay virtuales que lo acoten).

    Devuelve `[{"tipoId", "tipoNombre", "documentos": [{"id", "nombre"}]}]` en el orden en que aparece el primer documento de cada tipo, con los
    documentos en el orden en que vienen. Es una función pura: no guarda nada, se calcula al leer, así que sacar uno de los dos quita la marca sola.

    HU 4 de HITL (NEX-621): un tipo que ADMITE VARIOS documentos por expediente (`admiten_varios`, los ids de los tipos con `admiteVarios` en su
    configuración) no se marca nunca: varios estados de cuenta en un expediente son lo esperado."""
    por_tipo: dict[str, dict] = {}
    for d in documentos:
        tipo = d.get("tipoDocumental") or {}
        if not tipo.get("id") or tipo["id"] in admiten_varios:
            continue
        grupo = por_tipo.setdefault(tipo["id"], {"tipoId": tipo["id"], "tipoNombre": tipo.get("nombre"), "documentos": []})
        grupo["documentos"].append({"id": d["id"], "nombre": d.get("nombreOriginal")})
    return [g for g in por_tipo.values() if len(g["documentos"]) >= 2]


def _requiere_revision(d: dict) -> bool:
    """¿Alguien tiene que atender este documento DENTRO de su expediente? Es de un tipo repetido, su clasificación es dudosa, no es de ningún tipo y nadie lo
    aceptó como genérico, o su `verificacion` lo pide («En duda», «No se pudo leer»)."""
    clasificacion = d.get("clasificacion")
    if d.get("duplicado") or (clasificacion or {}).get("dudosa"):
        return True
    if not d.get("tipoDocumental") and clasificacion and not (d.get("generico") or {}).get("aceptado"):
        return True
    return (d.get("verificacion") or {}).get("estado") in ("requiere_verificacion", "no_se_pudo_leer")


def revision(documentos: list[dict]) -> dict:
    """El estado de un expediente por sus documentos (HU 1 de HITL; en la lista desde NEX-668): `{"estado": "listo" | "con_dudas" | None, "porRevisar": n}`.

    Es la MISMA regla que pinta el front al abrirlo (`documentosPorRevisar` y `estadoDeExpediente` en `expedientes.ts`): si cambia una, cambia la otra. Un
    documento sin procesar (`verificacion` nula) también cuenta, en cuanto el expediente tenga alguno que sí se haya intentado (NEX-665): «Listo» quiere
    decir que no falta ninguno. Si de ninguno se ha intentado nada (una organización que solo guarda archivos), no hay estado: `None`.

    Cada documento trae `tipoDocumental`, `duplicado`, `verificacion`, `clasificacion` y `generico`, como los da el detalle."""
    if not any(d.get("verificacion") or d.get("tipoDocumental") or _requiere_revision(d) for d in documentos):
        return {"estado": None, "porRevisar": 0}
    # `"verificacion" in d`: sin la llave es que no se pudo leer de la base, y eso no es lo mismo que sin procesar. Con lo que falte no se afirma «Listo».
    por_revisar = sum(1 for d in documentos if _requiere_revision(d) or ("verificacion" in d and d["verificacion"] is None))
    if por_revisar:
        return {"estado": "con_dudas", "porRevisar": por_revisar}
    return {"estado": "listo" if all("verificacion" in d for d in documentos) else None, "porRevisar": 0}


def crear(tenant: str, nombre: object, por: str) -> dict:
    """Crea un expediente vacío y lo devuelve. `ExpedienteInvalido` si el nombre no sirve."""
    limpio = _limpiar_nombre(nombre)
    return expedientes_sql.expedientes_crear(almacen._validar_tenant(tenant), limpio, por)


def listar(tenant: str) -> list[dict]:
    """Los expedientes de UNA organización, en el orden de su creación, cada uno con cuántos documentos tiene y cuánto pesan en total."""
    return expedientes_sql.expedientes_listar(almacen._validar_tenant(tenant))


def obtener(tenant: str, expediente_id: str) -> dict | None:
    """El expediente con sus documentos completos (en el orden en que se agregaron), o `None` si no es de esa organización."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        return None
    return expedientes_sql.expedientes_obtener(almacen._validar_tenant(tenant), expediente_id)


def agregar_documento(tenant: str, expediente_id: str, documento_id: str, por: str) -> bool:
    """Mete un documento a un expediente. Devuelve `True` si lo agregó y `False` si YA estaba (no hace nada y no repite el evento).

    `NoEncontrado` si el expediente no es de esa organización, `DocumentoNoEncontrado` si el documento no lo es, y
    `ExpedienteInvalido` si el expediente ya tiene el máximo."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        raise NoEncontrado(expediente_id)
    if not isinstance(documento_id, str):
        raise DocumentoNoEncontrado(documento_id)
    return expedientes_sql.expedientes_agregar_documento(almacen._validar_tenant(tenant), expediente_id, documento_id, por, MAX_DOCUMENTOS)


def quitar_documento(tenant: str, expediente_id: str, documento_id: str, por: str) -> None:
    """Saca un documento de un expediente (el documento no se borra: si era su único expediente, vuelve al void). Desde la HU 4 de HITL (0030) es
    DESCARTARLO a mano, sin motivo: queda «Descartado», con quién y cuándo, y se puede devolver.

    `NoEncontrado` si el expediente no es de esa organización; `DocumentoNoEncontrado` si el documento no estaba en él."""
    descartar(tenant, expediente_id, [documento_id], por, DESCARTE_MANUAL)


def _motivo(motivo: object) -> str | None:
    if motivo is None:
        return None
    if not isinstance(motivo, str):
        raise ExpedienteInvalido("El motivo no es válido.")
    limpio = " ".join(motivo.split())
    if len(limpio) > MAX_MOTIVO or not limpio.isprintable():
        raise ExpedienteInvalido(f"El motivo no es válido (hasta {MAX_MOTIVO} caracteres).")
    return limpio or None


def descartar(tenant: str, expediente_id: str, documento_ids: list[str], por: str, tipo: str, motivo: object = None, a_favor_de: str | None = None) -> int:
    """DESCARTA documentos de un expediente (HU 4 de HITL, NEX-621): salen de él y queda el registro de quién, cuándo, por qué (`tipo`: `manual`,
    `otro_elegido`, `reemplazado`) y, en los dos últimos, a favor de cuál. Todo o nada. Ver la migración 0030.

    `NoEncontrado`, `DocumentoNoEncontrado` (alguno no está en el expediente) o `ExpedienteInvalido` (motivo inválido)."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        raise NoEncontrado(expediente_id)
    if tipo not in TIPOS_DE_DESCARTE:
        raise ValueError(tipo)
    ids = list(dict.fromkeys(documento_ids))
    if not ids or not all(isinstance(d, str) for d in ids):
        raise DocumentoNoEncontrado(documento_ids)
    if (tipo == DESCARTE_MANUAL) != (a_favor_de is None) or (a_favor_de is not None and a_favor_de in ids):
        raise ValueError("a_favor_de")
    return expedientes_sql.expedientes_descartar(almacen._validar_tenant(tenant), expediente_id, ids, por, tipo, _motivo(motivo), a_favor_de)


def devolver(tenant: str, expediente_id: str, documento_id: str, por: str) -> None:
    """«Devolver al expediente» un documento descartado: vuelve a contar, con su fecha de entrada de antes. `NoEncontrado`, `DocumentoNoEncontrado`
    (no está descartado de ese expediente) o `ExpedienteInvalido` (el expediente está lleno)."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        raise NoEncontrado(expediente_id)
    if not isinstance(documento_id, str):
        raise DocumentoNoEncontrado(documento_id)
    expedientes_sql.expedientes_devolver(almacen._validar_tenant(tenant), expediente_id, documento_id, por, MAX_DOCUMENTOS)


def descartados(tenant: str, expediente_id: str) -> list[dict]:
    """Los documentos descartados de un expediente, con su descarte (`tipo`, `motivo`, `descartadoEn`, `descartadoPor`, `descartadoPorNombre`,
    `aFavorDe`), del más reciente al más viejo."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        return []
    return expedientes_sql.expedientes_descartados(almacen._validar_tenant(tenant), expediente_id)


def borrar(tenant: str, expediente_id: str, por: str) -> dict:
    """Borra el expediente y sus pertenencias; sus documentos NO se borran (los que no están en otro expediente vuelven al void). Devuelve
    `{"nombre", "totalDocumentos"}` de lo que se borró (para la bitácora). `NoEncontrado` si no es de esa organización."""
    if not isinstance(expediente_id, str) or not _RE_ID.match(expediente_id):
        raise NoEncontrado(expediente_id)
    return expedientes_sql.expedientes_borrar(almacen._validar_tenant(tenant), expediente_id)


def listar_documentos(tenant: str, sin_expediente: bool | None = None) -> list[dict]:
    """Los documentos de UNA organización, del más viejo al más nuevo, cada uno con los expedientes en que está (`id` y `nombre`).

    `sin_expediente=True` deja solo el void (los que no están en ninguno); `False`, los que están en al menos uno; `None`, todos."""
    return expedientes_sql.expedientes_listar_documentos(almacen._validar_tenant(tenant), sin_expediente)

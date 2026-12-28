"""Datos que no pueden ser: lo que la extracción leyó, quizá con toda la confianza, pero NO es posible (NEX-675, 2026-12-23).

El caso que lo trajo: una hoja con rótulos de factura y datos de relleno («SIN VALIDEZ FISCAL») se clasificó sola como «Factura» y se leyó al 100 %,
con folio fiscal `00000000-0000-0000-0000-000000000000`, RFC `XXX000000XX0`, fechas `00/00/0000` y un total que no era la suma de sus partes. La
confianza del extractor dice qué tan bien LEYÓ lo impreso, no si lo impreso puede ser cierto. Esto es lo segundo: reglas internas, sin salir a ningún
servicio, que se le aplican a lo que ya está guardado.

Qué se revisa (cada regla contesta con una frase que cita el valor, o `None` si no encuentra nada):
  · rfc            3 o 4 letras, 6 dígitos de fecha (AAMMDD) que EXISTA y 3 caracteres. Los genéricos del SAT (`XAXX010101000`, `XEXX010101000`) pasan.
                   No se exige el dígito verificador: el SAT ha emitido RFC que no lo cumplen.
  · curp           18 caracteres con su estructura, fecha de nacimiento que exista (el siglo lo dice el carácter 17) y clave de estado que exista.
  · curp_digito    lo mismo y, además, el dígito verificador correcto: atrapa un carácter mal leído. Solo si se le pone al campo (ver abajo), porque
                   una CURP inventada con buena forma —las de los documentos de muestra— casi nunca lo cumple.
  · folio_fiscal   32 caracteres hexadecimales en grupos de 8-4-4-4-12 (con o sin guiones) que no sean un solo carácter repetido (puros ceros).
  · clave_elector  6 letras, fecha AAMMDD que exista, 2 dígitos de estado, sexo y 3 dígitos.
  · fecha          lo que tiene FORMA de fecha y no existe en el calendario («00/00/0000», «31/02/2026») o trae un año fuera de 1800-2200. Lo que no
                   tiene forma de fecha («2025», «N/A») no se juzga: no es una fecha imposible, es otra cosa. Tampoco la que sí existe leída con el
                   mes antes que el día («12/25/2026»): no se le llama imposible a lo que solo viene en otro orden.
  · total          ENTRE campos: el total contra subtotal - descuentos + impuestos trasladados - impuestos retenidos, con tolerancia de 1.00. Una parte
                   que el documento no trae cuenta como cero. Se anota en el campo del total.

A qué campo le toca cuál (`regla_de_campo`): la que se le puso en `validacion` (una regla, o `ninguna` para apagarlas) y, si no se le puso nada, la que
dicen su NOMBRE y su tipo de dato: «Emisor RFC» → rfc, «CURP» → curp, «Folio fiscal» → folio_fiscal, «Clave de elector» → clave_elector, un campo de
tipo fecha o con «fecha» en el nombre → fecha. Así los tipos que ya existen quedan cubiertos sin tocarlos; es la misma idea de `transformaciones.
es_de_vigencia`, que decide por el nombre. También aplica a los subcampos de un grupo («Socios.RFC»). Por el nombre nunca toca `curp_digito`: esa se
elige.

A qué extracciones: solo a las que se hicieron con estas reglas ya puestas (`datos_extraidos.VERSION_DE_VALIDACIONES`, el sello de cada corrida). Lo
que se extrajo antes no cambia de estado el día que esto se despliega; «Volver a procesar» un documento lo trae. Eso lo decide quien llama: aquí no
se sabe de corridas.

Sobre qué valor: las reglas de UN campo se le aplican a lo que LEYÓ la extracción (así pide revisión igual que un campo de confianza baja: corregirlo
es atender la petición, no borrarla) y también al valor de hoy (para enseñarlo). La del total, que es entre campos, se aplica a los valores de HOY: si
alguien corrige el subtotal mal leído, el total vuelve a cuadrar y deja de pedir revisión.

Lo que NO hace: no dice que un documento sea auténtico. Un RFC con buena forma puede no existir, y una factura que cuadra puede ser falsa; eso es
contra el SAT (el QR, la consulta del CFDI o el XML), que es otra entrega. Aquí solo se dice «esto no puede ser», nunca «esto es de verdad».

Este módulo es PURO (no toca red ni base): se prueba con `verificar_validaciones.py`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from servicios import transformaciones

RFC = "rfc"
CURP = "curp"
CURP_DIGITO = "curp_digito"
FOLIO_FISCAL = "folio_fiscal"
CLAVE_ELECTOR = "clave_elector"
FECHA = "fecha"
TOTAL = "total"
#: Lo que se le puede poner a un campo en `validacion`: una de estas reglas o `ninguna`. Sin nada (o con otra cosa), decide su nombre.
REGLAS_DE_CAMPO = (RFC, CURP, CURP_DIGITO, FOLIO_FISCAL, CLAVE_ELECTOR, FECHA)
NINGUNA = "ninguna"

#: La diferencia que se le perdona a un total: los redondeos de una factura con muchos conceptos.
TOLERANCIA_DEL_TOTAL = Decimal("1.00")
#: Los años entre los que una fecha es creíble en un documento.
ANIO_MINIMO, ANIO_MAXIMO = 1800, 2200

_TIPO_GRUPO = "grupo"
_MAX_CITA = 60


def _cita(valor: str) -> str:
    """El valor como se cita en una frase: en una línea y sin pasarse de largo."""
    t = " ".join(valor.split())
    return t if len(t) <= _MAX_CITA else t[: _MAX_CITA - 1] + "…"


def _existe(anio: int, mes: int, dia: int) -> bool:
    try:
        date(anio, mes, dia)
    except ValueError:
        return False
    return True


def _aammdd_existe(aa: str, mm: str, dd: str, siglos: tuple[int, ...] = (1900, 2000)) -> bool:
    """¿Los seis dígitos son una fecha en alguno de esos siglos? (El 29 de febrero del 00 existe: el 2000 fue bisiesto.)"""
    return any(_existe(siglo + int(aa), int(mm), int(dd)) for siglo in siglos)


def _compacto(valor: str) -> str:
    """Sin espacios ni guiones y en mayúsculas: «xaxx-010101-000» y «XAXX 010101 000» son el mismo RFC."""
    return re.sub(r"[\s\-]+", "", valor).upper()


# ── Las reglas de un campo ──────────────────────────────────────────────────────────────────────────────────────────────

_RFC = re.compile(r"[A-ZÑ&]{3,4}(\d{2})(\d{2})(\d{2})[A-Z0-9]{3}")


def _rfc(valor: str) -> str | None:
    m = _RFC.fullmatch(_compacto(valor))
    if not m:
        return f"«{_cita(valor)}» no tiene la forma de un RFC: 3 o 4 letras, 6 dígitos de fecha y 3 caracteres más."
    if not _aammdd_existe(m[1], m[2], m[3]):
        return f"El RFC «{_cita(valor)}» lleva dentro una fecha que no existe ({m[1]}{m[2]}{m[3]})."
    return None


_CURP = re.compile(r"[A-Z][AEIOUX][A-Z]{2}(\d{2})(\d{2})(\d{2})[HMX]([A-Z]{2})[B-DF-HJ-NP-TV-Z]{3}([A-Z0-9])(\d)")
#: Las claves de entidad de nacimiento de una CURP: los 32 estados (la Ciudad de México sigue siendo DF) y NE, nacido en el extranjero.
_ESTADOS_DE_CURP = frozenset("AS BC BS CC CL CM CS CH DF DG GT GR HG JC MC MN MS NT NL OC PL QT QR SP SL SR TC TS TL VZ YN ZS NE".split())
_VALORES_DE_CURP = "0123456789ABCDEFGHIJKLMNÑOPQRSTUVWXYZ"


def digito_de_curp(primeros_17: str) -> int:
    """El dígito verificador que le toca a los primeros 17 caracteres de una CURP (el algoritmo de RENAPO)."""
    suma = sum(_VALORES_DE_CURP.index(c) * (18 - i) for i, c in enumerate(primeros_17))
    return (10 - suma % 10) % 10


def _curp(valor: str, con_digito: bool = False) -> str | None:
    t = _compacto(valor)
    m = _CURP.fullmatch(t)
    if not m:
        return f"«{_cita(valor)}» no tiene la forma de una CURP: 18 caracteres (4 letras, 6 dígitos de fecha, sexo, estado, 3 consonantes y 2 caracteres más)."
    # El carácter 17 dice el siglo: un dígito, quien nació hasta 1999; una letra, quien nació del 2000 en adelante.
    siglo = 1900 if m[5].isdigit() else 2000
    if not _aammdd_existe(m[1], m[2], m[3], (siglo,)):
        return f"La CURP «{_cita(valor)}» lleva una fecha de nacimiento que no existe ({m[1]}{m[2]}{m[3]})."
    if m[4] not in _ESTADOS_DE_CURP:
        return f"La CURP «{_cita(valor)}» lleva una clave de estado que no existe ({m[4]})."
    if con_digito and digito_de_curp(t[:17]) != int(m[6]):
        return f"El último dígito de la CURP «{_cita(valor)}» no corresponde con el resto: algún carácter está mal."
    return None


_FOLIO_FISCAL = re.compile(r"[0-9A-F]{8}-?[0-9A-F]{4}-?[0-9A-F]{4}-?[0-9A-F]{4}-?[0-9A-F]{12}")


def _folio_fiscal(valor: str) -> str | None:
    # Un folio largo suele partirse en dos renglones al imprimirse: los espacios no cuentan.
    t = re.sub(r"\s+", "", valor).upper()
    if not _FOLIO_FISCAL.fullmatch(t):
        return f"«{_cita(valor)}» no tiene la forma de un folio fiscal: 32 caracteres (del 0 al 9 y de la A a la F) en grupos de 8, 4, 4, 4 y 12."
    if len(set(t.replace("-", ""))) == 1:
        que = "son puros ceros" if t[0] == "0" else "es un solo carácter repetido"
        return f"El folio fiscal «{_cita(valor)}» {que}: no identifica ninguna factura."
    return None


_CLAVE_ELECTOR = re.compile(r"[A-Z]{6}(\d{2})(\d{2})(\d{2})\d{2}[HMX]\d{3}")


def _clave_elector(valor: str) -> str | None:
    m = _CLAVE_ELECTOR.fullmatch(_compacto(valor))
    if not m:
        return f"«{_cita(valor)}» no tiene la forma de una clave de elector: 18 caracteres (6 letras, 8 dígitos, el sexo y 3 dígitos más)."
    if not _aammdd_existe(m[1], m[2], m[3]):
        return f"La clave de elector «{_cita(valor)}» lleva una fecha de nacimiento que no existe ({m[1]}{m[2]}{m[3]})."
    return None


def _fecha(valor: str) -> str | None:
    partes = transformaciones.partes_de_fecha(valor)
    if partes is None:
        return None
    dia, mes, anio = partes
    if not _existe(anio, mes, dia):
        # «12/25/2026» es el 25 de diciembre escrito con el mes primero: no se entiende como fecha, pero imposible no es.
        if _existe(anio, dia, mes):
            return None
        return f"La fecha «{_cita(valor)}» no existe en el calendario."
    if not ANIO_MINIMO <= anio <= ANIO_MAXIMO:
        return f"La fecha «{_cita(valor)}» trae un año que no es creíble ({anio})."
    return None


def _curp_con_digito(valor: str) -> str | None:
    return _curp(valor, con_digito=True)


_REVISORES = {RFC: _rfc, CURP: _curp, CURP_DIGITO: _curp_con_digito, FOLIO_FISCAL: _folio_fiscal, CLAVE_ELECTOR: _clave_elector, FECHA: _fecha}


def alerta_de_valor(regla: str | None, valor: Any) -> str | None:
    """Por qué `valor` no puede ser lo que su regla dice que es, en una frase; `None` si pasa, si no hay regla o si no hay valor (un campo vacío no es
    un dato imposible: es un dato que falta, y eso ya pide revisión por su cuenta)."""
    revisor = _REVISORES.get(regla or "")
    if revisor is None or not isinstance(valor, str) or not valor.strip():
        return None
    return revisor(valor)


# ── A qué campo le toca cuál ────────────────────────────────────────────────────────────────────────────────────────────

#: Con una de estas palabras, un campo que menciona el RFC o la CURP no ES el RFC ni la CURP: «Nombre del RFC», «Régimen RFC», «Estatus de la CURP».
_NO_ES_EL_DATO = frozenset({"nombre", "razon", "regimen", "tipo", "estatus", "situacion"})
#: Los tipos de dato en que un campo con «fecha» en el nombre guarda una fecha escrita (sin tipo es texto).
_TIPOS_CON_FECHA = (None, "", "texto", "fecha")


def _palabras(campo: dict[str, Any]) -> set[str]:
    """Las palabras del nombre de un campo, como lo conoce el extractor: «Clave de Elector» → {clave, de, elector}."""
    from servicios.esquema import normalizar_nombre

    nombre = campo.get("nombre")
    return {p for p in re.split(r"[_\-]+", normalizar_nombre(nombre)) if p} if isinstance(nombre, str) and nombre.strip() else set()


def regla_de_campo(campo: dict[str, Any]) -> str | None:
    """La regla que le toca a un campo suelto o a un subcampo: la que trae en `validacion` y, sin ella, la que dicen su nombre y su tipo de dato.
    `None` si no le toca ninguna (o si se le puso `ninguna`). Un grupo no tiene regla: la tienen sus subcampos."""
    if campo.get("tipoDato") == _TIPO_GRUPO:
        return None
    puesta = campo.get("validacion")
    if puesta == NINGUNA:
        return None
    if puesta in REGLAS_DE_CAMPO:
        return puesta
    palabras = _palabras(campo)
    if "fecha" in palabras:
        # «Fecha de alta del RFC» es una fecha, no un RFC.
        return FECHA if campo.get("tipoDato") in _TIPOS_CON_FECHA else None
    if campo.get("tipoDato") == FECHA:
        return FECHA
    if palabras & _NO_ES_EL_DATO:
        return None
    candidatas = [
        regla
        for regla, le_toca in (
            (RFC, "rfc" in palabras),
            (CURP, "curp" in palabras),
            (FOLIO_FISCAL, "uuid" in palabras or {"folio", "fiscal"} <= palabras),
            (CLAVE_ELECTOR, {"clave", "elector"} <= palabras),
        )
        if le_toca
    ]
    # «RFC o CURP» puede traer cualquiera de los dos: no se le exige ninguno.
    return candidatas[0] if len(candidatas) == 1 else None


# ── El total contra sus partes ──────────────────────────────────────────────────────────────────────────────────────────

SUBTOTAL, DESCUENTO, TRASLADADO, RETENIDO = "subtotal", "descuento", "trasladado", "retenido"
_DE_RETENIDO = frozenset({"retenido", "retenidos", "retenida", "retenidas", "retencion", "retenciones"})
_DE_TRASLADADO = frozenset({"trasladado", "trasladados", "traslado", "traslados", "iva", "ieps"})
_SOLO_IMPUESTOS = frozenset({"impuesto", "impuestos", "total", "totales", "de", "los"})
#: Las palabras que pueden acompañar a «total» en el nombre del campo que ES el total: «Total», «Importe total», «Total a pagar», «Total de la factura».
_DEL_TOTAL = frozenset({"total", "importe", "monto", "gran", "general", "neto", "a", "pagar", "de", "del", "la", "el", "factura", "comprobante", "cfdi", "documento"})
_TIPOS_DE_MONTO = (None, "", "texto", "numero", "moneda")


def _papel_en_el_total(campo: dict[str, Any]) -> str | None:
    """Qué es un campo en la cuenta del total, por su nombre: `total`, `subtotal`, `descuento`, `trasladado`, `retenido`, o `None` si no entra."""
    if campo.get("tipoDato") not in _TIPOS_DE_MONTO:
        return None
    palabras = _palabras(campo)
    if "subtotal" in palabras or {"sub", "total"} <= palabras:
        return SUBTOTAL
    if palabras & {"descuento", "descuentos"}:
        return DESCUENTO
    if palabras & _DE_RETENIDO:
        return RETENIDO
    if palabras & _DE_TRASLADADO or (palabras & {"impuesto", "impuestos"} and palabras <= _SOLO_IMPUESTOS):
        return TRASLADADO
    if "total" in palabras and palabras <= _DEL_TOTAL:
        return TOTAL
    return None


@dataclass(frozen=True)
class Plan:
    """Lo que hay que revisar en los datos de un tipo documental, por la llave con que el extractor devuelve cada campo."""

    #: Campos sueltos: llave → regla.
    por_llave: dict[str, str] = field(default_factory=dict)
    #: Subcampos de un grupo: (llave del grupo, llave del subcampo) → regla.
    por_subcampo: dict[tuple[str, str], str] = field(default_factory=dict)
    #: La cuenta del total, si el tipo la permite: papel → [(llave, nombre como lo escribió quien armó el tipo)]. `total` y `subtotal` traen uno solo.
    cuenta: dict[str, list[tuple[str, str]]] | None = None

    def regla_de(self, ruta: str) -> str | None:
        """La regla del campo de una ruta de lo extraído: `rfc`, `telefonos[2]`, `socios[3].rfc`, `domicilio.calle`."""
        primera = _RE_PRIMERA_LLAVE.split(ruta, 1)[0]
        if "." not in ruta:
            return self.por_llave.get(primera)
        return self.por_subcampo.get((primera, _RE_INDICE.sub("", ruta.rsplit(".", 1)[-1])))


_RE_PRIMERA_LLAVE = re.compile(r"[\[.]")
_RE_INDICE = re.compile(r"\[\d+\]")


def plan_de(campos: list[dict[str, Any]]) -> Plan:
    """El plan de un tipo documental, de sus campos como están en la biblioteca. La cuenta del total solo se arma si el tipo trae UN total, UN subtotal
    y al menos un campo de impuestos trasladados: sin los impuestos, el total casi nunca es el subtotal y la cuenta avisaría de más. Y no se arma si
    al total se le puso `validacion: ninguna`."""
    from servicios.esquema import nombres_en_google

    campos = [c for c in campos if isinstance(c, dict)]
    nombres = nombres_en_google(campos)
    por_llave: dict[str, str] = {}
    por_subcampo: dict[tuple[str, str], str] = {}
    papeles: dict[str, list[tuple[str, str]]] = {}
    sin_cuenta = False
    for campo in campos:
        nombre = campo.get("nombre", "")
        if campo.get("tipoDato") == _TIPO_GRUPO:
            for sub in campo.get("subcampos") or []:
                if not isinstance(sub, dict):
                    continue
                grupo, llave = nombres.get(f"{nombre}.{sub.get('nombre', '')}", (None, None))
                regla = regla_de_campo(sub)
                if grupo and llave and regla:
                    por_subcampo[(grupo, llave)] = regla
            continue
        grupo, llave = nombres.get(nombre, (None, None))
        if not llave or grupo is not None:
            continue
        regla = regla_de_campo(campo)
        if regla:
            por_llave[llave] = regla
        papel = _papel_en_el_total(campo)
        if papel and campo.get("cardinalidad") != "multiple":
            papeles.setdefault(papel, []).append((llave, str(nombre)))
            if papel == TOTAL and campo.get("validacion") == NINGUNA:
                sin_cuenta = True
    hay_cuenta = not sin_cuenta and len(papeles.get(TOTAL, [])) == 1 and len(papeles.get(SUBTOTAL, [])) == 1 and bool(papeles.get(TRASLADADO))
    return Plan(por_llave, por_subcampo, papeles if hay_cuenta else None)


def _monto(valor: Any) -> Decimal | None | bool:
    """El número de un importe guardado: `Decimal`; `None` si el campo viene vacío; `False` si trae algo que no es un número («EXENTO», «N/A»)."""
    if not isinstance(valor, str) or not valor.strip():
        return None
    t = transformaciones.quitar_moneda(valor)
    return Decimal(t) if re.fullmatch(r"-?\d+(\.\d+)?", t) else False


def _pesos(n: Decimal) -> str:
    return f"{n:,.2f}"


def alerta_de_total(cuenta: dict[str, list[tuple[str, str]]] | None, valores: dict[str, Any]) -> str | None:
    """Por qué el total no cuadra con sus partes, en una frase con la cuenta hecha; `None` si cuadra o si no se puede hacer la cuenta (falta el total
    o el subtotal, o alguna parte trae algo que no es un número).

    `valores`: lo que vale cada campo suelto, por su llave. Cuadra si el total es subtotal - descuentos + trasladados - retenidos, o lo mismo sin
    restar los descuentos (hay facturas que imprimen el subtotal ya con el descuento aplicado), con `TOLERANCIA_DEL_TOTAL` de diferencia."""
    if not cuenta:
        return None
    total = _monto(valores.get(cuenta[TOTAL][0][0]))
    subtotal = _monto(valores.get(cuenta[SUBTOTAL][0][0]))
    if not isinstance(total, Decimal) or not isinstance(subtotal, Decimal):
        return None
    sumas: dict[str, Decimal] = {}
    sin_valor: dict[str, list[str]] = {}
    for papel in (DESCUENTO, TRASLADADO, RETENIDO):
        suma = Decimal(0)
        for llave, nombre in cuenta.get(papel, []):
            monto = _monto(valores.get(llave))
            if monto is False:
                return None
            if monto is None:
                sin_valor.setdefault(papel, []).append(nombre)
            else:
                suma += monto
        sumas[papel] = suma
    esperado = subtotal - sumas[DESCUENTO] + sumas[TRASLADADO] - sumas[RETENIDO]
    if abs(esperado - total) <= TOLERANCIA_DEL_TOTAL or abs(esperado + sumas[DESCUENTO] - total) <= TOLERANCIA_DEL_TOTAL:
        return None
    # Los signos, con el guion de siempre: el signo de menos tipográfico (U+2212) no está en la fuente del informe en PDF.
    partes = f"subtotal {_pesos(subtotal)}"
    for papel, signo, rotulo in ((DESCUENTO, "-", "descuentos"), (TRASLADADO, "+", "impuestos trasladados"), (RETENIDO, "-", "impuestos retenidos")):
        if sumas[papel]:
            partes += f" {signo} {rotulo} {_pesos(sumas[papel])}"
    # Un campo vacío que podría explicar la diferencia: si al total le sobra, un impuesto trasladado que no se leyó; si le falta, un descuento o una
    # retención. Los demás vacíos son lo normal (casi ninguna factura trae descuento) y no se mencionan.
    quiza = sin_valor.get(TRASLADADO, []) if total > esperado else sin_valor.get(DESCUENTO, []) + sin_valor.get(RETENIDO, [])
    falto = f" Sin valor (se tomó como cero): {', '.join(quiza)}." if quiza else ""
    return f"El total no cuadra con sus partes: {partes} = {_pesos(esperado)}, y el documento dice {_pesos(total)}.{falto}"


# ── Todo junto ──────────────────────────────────────────────────────────────────────────────────────────────────────────


def revisar(campos: list[dict[str, Any]] | Plan, hechos: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, str] | None]]:
    """Las alertas de los datos de UN documento, por la ruta del campo. Solo aparecen las rutas con algo que decir.

    `campos`: los del tipo documental, como están hoy en la biblioteca (o su `Plan` ya armado, para no rehacerlo por cada documento de una lista).
    `hechos`: los campos vigentes del documento, cada uno con `fieldPath`, `valueExtracted` (lo que leyó la extracción) y `valueNormalized` (lo que
    vale hoy: lo leído, o su última corrección).

    De cada ruta, dos alertas (`{"regla", "detalle"}` o `None`):
      · `pide`     la que hace que el campo PIDA REVISIÓN: la de lo que leyó la extracción; en el total, la de los valores de hoy;
      · `vigente`  la del valor de hoy: lo que la pantalla enseña junto al dato mientras siga siendo imposible, lo haya revisado alguien o no.
    """
    plan = campos if isinstance(campos, Plan) else plan_de(campos)
    salida: dict[str, dict[str, dict[str, str] | None]] = {}
    for hecho in hechos:
        ruta = hecho.get("fieldPath")
        regla = plan.regla_de(ruta) if isinstance(ruta, str) else None
        if regla is None:
            continue
        leido, hoy = hecho.get("valueExtracted"), hecho.get("valueNormalized")
        de_lo_leido = alerta_de_valor(regla, leido)
        de_hoy = de_lo_leido if hoy == leido else alerta_de_valor(regla, hoy)
        if de_lo_leido or de_hoy:
            salida[ruta] = {
                "pide": {"regla": regla, "detalle": de_lo_leido} if de_lo_leido else None,
                "vigente": {"regla": regla, "detalle": de_hoy} if de_hoy else None,
            }
    if plan.cuenta:
        detalle = alerta_de_total(plan.cuenta, {h.get("fieldPath"): h.get("valueNormalized") for h in hechos if isinstance(h.get("fieldPath"), str)})
        if detalle:
            alerta = {"regla": TOTAL, "detalle": detalle}
            salida[plan.cuenta[TOTAL][0][0]] = {"pide": alerta, "vigente": alerta}
    return salida

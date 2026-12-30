"""Verificación de `servicios.filas_mezcladas`: los datos que Document AI le puso a otra persona al pasar de página vuelven a la suya, y nada más.
Sin red ni base: el texto de unas actas armado a mano, con las filas como las entrega Google cuando junta la primera de una hoja con la última de la
anterior.

Correr con:  python verificar_filas_mezcladas.py
Mismo espíritu que los otros verificar_*.py: casos concretos, salida legible, exit code 1 si algo no cuadra.

Los dos primeros casos son los que lo originaron (2026-12-29): dos actas donde a una socia le quedaron las acciones del socio siguiente, y a un socio el
domicilio de la siguiente, las dos con 100 de confianza.
"""

import asyncio
import copy

from servicios import ia
from servicios.anclas import EN_DUDA, anclar
from servicios.filas_mezcladas import reacomodar

fallas = 0


def ok(texto: str) -> None:
    print(f"  OK  {texto}")


def mal(texto: str) -> None:
    global fallas
    fallas += 1
    print(f"  NO  {texto}")


def caso(titulo: str) -> None:
    print(f"\n{titulo}")


def es(que: str, real: object, esperado: object) -> None:
    if real == esperado:
        ok(que)
    else:
        mal(f"{que}: quedó {real!r}, se esperaba {esperado!r}")


def dato(tipo: str, valor: str, hoja: int = 1, confianza: float = 1.0) -> dict:
    return {"type": tipo, "mentionText": valor, "confidence": confianza, "pageAnchor": {"pageRefs": [{"page": str(hoja - 1)} if hoja > 1 else {}]}}


def fila(*hijas: dict, grupo: str = "accionista") -> dict:
    return {"type": grupo, "mentionText": "", "confidence": 1.0, "properties": list(hijas)}


def documento(hojas: list[str], *entidades: dict) -> dict:
    texto, paginas = "", []
    for hoja in hojas:
        inicio = len(texto)
        texto += hoja + "\n"
        paginas.append({"layout": {"textAnchor": {"textSegments": [{"startIndex": str(inicio), "endIndex": str(len(texto))}]}}})
    return {"text": texto, "pages": paginas, "entities": list(entidades)}


def arregla(hojas: list[str], *entidades: dict) -> tuple[list[dict], dict]:
    """Las filas después de repararlas: `[{campo: valor}]`, con «¿?» al final de lo que quedó en duda, y las cuentas."""
    doc = documento(hojas, *entidades)
    anclar(doc)
    cuenta = reacomodar(doc)
    filas = [{h["type"]: h["mentionText"] + (" ¿?" if h.get(EN_DUDA) else "") for h in e["properties"]} for e in doc["entities"] if "properties" in e]
    return filas, cuenta


# ─────────────────────────────────────────────────────────────────────────────
caso("[1] A la última socia de una hoja le quedaron las acciones del primero de la siguiente, y las suyas en una fila sin nombre")
HOJAS_TERESA = [
    "Comparecen: TERESA LUNA VEGA, originaria de Saltillo, comerciante, con domicilio en Calle Hidalgo 12.",
    "El capital se suscribe así: RAMIRO SOTO PEÑA suscribe 100 acciones; TERESA LUNA VEGA suscribe 20 acciones.",
]
TERESA = fila(dato("ciudad", "Saltillo"), dato("nombre", "TERESA LUNA VEGA"), dato("ocupacion", "comerciante"), dato("acciones", "100", hoja=2))
RAMIRO = fila(dato("nombre", "RAMIRO SOTO PEÑA"), dato("ocupacion", "abogado"))
SIN_NOMBRE = fila(dato("acciones", "20", hoja=2))
hojas = ["Comparece RAMIRO SOTO PEÑA, abogado. " + HOJAS_TERESA[0], HOJAS_TERESA[1]]
filas, cuenta = arregla(hojas, *copy.deepcopy([RAMIRO, TERESA, SIN_NOMBRE]))
es("las 100 son de Ramiro y las 20 de Teresa, sin fila de más", filas, [{"nombre": "RAMIRO SOTO PEÑA", "ocupacion": "abogado", "acciones": "100"}, {"ciudad": "Saltillo", "nombre": "TERESA LUNA VEGA", "ocupacion": "comerciante", "acciones": "20"}])
es("dice que mudó dos datos", cuenta, {"movidos": 2, "en_duda": 0})
filas, cuenta = arregla(hojas, *copy.deepcopy([RAMIRO, SIN_NOMBRE, TERESA]))
es("también si la fila sin nombre llega antes: sus 20 caben cuando se van las 100", ([f["acciones"] for f in filas], cuenta["movidos"]), (["100", "20"], 2))

caso("[2] La ocupación y el domicilio de María quedaron en la fila de Carlos: su nombre se imprimió al final de la hoja anterior")
HOJAS_MARIA = [
    "Son socios: CARLOS RAMÍREZ LÓPEZ, casado, comerciante, 25 acciones; MARÍA GONZÁLEZ SÁNCHEZ, casada, 15 acciones, ocupación",
    "Ingeniera mecánica, con domicilio en Avenida Universidad 1234.",
]
CARLOS = fila(dato("acciones", "25"), dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("estado_civil", "casado"), dato("ocupacion", "Ingeniera mecánica", hoja=2), dato("calle", "Avenida Universidad", hoja=2))
MARIA = fila(dato("acciones", "15"), dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ"), dato("estado_civil", "casada"), dato("ocupacion", "ocupación", confianza=0.2))
filas, cuenta = arregla(HOJAS_MARIA, *copy.deepcopy([CARLOS, MARIA]))
es("a Carlos le queda lo suyo", filas[0], {"acciones": "25", "nombre": "CARLOS RAMÍREZ LÓPEZ", "estado_civil": "casado"})
es("y a María su ocupación, en lugar de la palabra «ocupación»", filas[1], {"acciones": "15", "nombre": "MARÍA GONZÁLEZ SÁNCHEZ", "estado_civil": "casada", "ocupacion": "Ingeniera mecánica", "calle": "Avenida Universidad"})
es("dos datos mudados, ninguno en duda", cuenta, {"movidos": 2, "en_duda": 0})

caso("[3] Una fila que de verdad se cortó en el borde está bien pegada: no se toca")
hojas = ["Socios: ANA SOTO DÍAZ, 10 acciones; JUAN PÉREZ MARTÍNEZ, 35 acciones, divorciado,", "empresario, vecino de Monterrey. LUIS VEGA ROJAS, 5 acciones, de Saltillo."]
buenas = [fila(dato("acciones", "10"), dato("nombre", "ANA SOTO DÍAZ")), fila(dato("acciones", "35"), dato("nombre", "JUAN PÉREZ MARTÍNEZ"), dato("ciudad", "Monterrey", hoja=2), dato("ocupacion", "empresario", hoja=2)), fila(dato("acciones", "5", hoja=2), dato("nombre", "LUIS VEGA ROJAS", hoja=2), dato("ciudad", "Saltillo", hoja=2))]
filas, cuenta = arregla(hojas, *copy.deepcopy(buenas))
es("las tres filas, como llegaron", (filas, cuenta), ([{h["type"]: h["mentionText"] for h in f["properties"]} for f in buenas], {"movidos": 0, "en_duda": 0}))

caso("[4] Si la persona a la que apuntan ya tiene otro valor bien leído, no se decide: se quedan donde estaban, en duda")
hojas = ["CARLOS RAMÍREZ LÓPEZ, 25 acciones, comerciante. MARÍA GONZÁLEZ SÁNCHEZ, 15 acciones, abogada,", "Ingeniera mecánica, vecina de Monterrey."]
filas, cuenta = arregla(
    hojas,
    fila(dato("acciones", "25"), dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("ocupacion", "Ingeniera mecánica", hoja=2)),
    fila(dato("acciones", "15"), dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ"), dato("ocupacion", "abogada")),
)
es("la ocupación sigue en la fila de Carlos, marcada", (filas[0]["ocupacion"], filas[1]["ocupacion"], cuenta), ("Ingeniera mecánica ¿?", "abogada", {"movidos": 0, "en_duda": 1}))
filas, cuenta = arregla(
    ["CARLOS RAMÍREZ LÓPEZ, 25 acciones. MARÍA GONZÁLEZ SÁNCHEZ, 15 acciones,", "ingeniera. LUIS VEGA ROJAS, 5 acciones, vecino de Saltillo."],
    fila(dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("ocupacion", "ingeniera", hoja=2), dato("ciudad", "Saltillo", hoja=2)),
    fila(dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ")),
    fila(dato("nombre", "LUIS VEGA ROJAS", hoja=2)),
)
es("si los datos pegados apuntan a dos personas distintas, tampoco", ([list(f.values()) for f in filas], cuenta), ([["CARLOS RAMÍREZ LÓPEZ", "ingeniera ¿?", "Saltillo ¿?"], ["MARÍA GONZÁLEZ SÁNCHEZ"], ["LUIS VEGA ROJAS"]], {"movidos": 0, "en_duda": 2}))

caso("[5] Una fila sin nombre que no se sabe de quién es se queda como llegó: sin nombre ya se nota")
hojas = ["Socios: ANA SOTO DÍAZ, 10 acciones; JUAN PÉREZ MARTÍNEZ, 10 acciones.", "Suscribe 10 acciones, vecino de Saltillo."]
filas, cuenta = arregla(hojas, fila(dato("acciones", "10"), dato("nombre", "ANA SOTO DÍAZ")), fila(dato("acciones", "10"), dato("nombre", "JUAN PÉREZ MARTÍNEZ")), fila(dato("acciones", "10", hoja=2), dato("ciudad", "Saltillo", hoja=2)))
es("aunque traiga las mismas acciones que Juan: puede ser otra persona cuyo nombre no se leyó", (len(filas), filas[2], cuenta), (3, {"acciones": "10", "ciudad": "Saltillo"}, {"movidos": 0, "en_duda": 0}))

caso("[6] Un grupo donde nada dice de quién es cada fila (las partidas de una factura) no se toca")
hojas = ["Servicio 1 $100.00", "Licencia 2 $250.00"]
filas, cuenta = arregla(hojas, fila(dato("concepto", "Servicio"), dato("cantidad", "1"), dato("importe", "$250.00", hoja=2), grupo="partida"), fila(dato("concepto", "Licencia", hoja=2), dato("cantidad", "2", hoja=2), grupo="partida"))
es("idéntico", (filas[0], cuenta), ({"concepto": "Servicio", "cantidad": "1", "importe": "$250.00"}, {"movidos": 0, "en_duda": 0}))
filas, cuenta = arregla(HOJAS_MARIA, copy.deepcopy(CARLOS))
es("ni uno de una sola fila: no hay con quién confundirse", cuenta, {"movidos": 0, "en_duda": 0})

caso("[7] Lo que se dice después de otro nombre del documento (el notario, el comisario) no es del último socio")
hojas = ["Socios: ANA SOTO DÍAZ, 10 acciones; JUAN PÉREZ MARTÍNEZ, 35 acciones.", "Se designa comisario a RAÚL MENA ORTIZ, contador, vecino de Saltillo."]
entidades = [dato("comisario_nombre", "RAÚL MENA ORTIZ", hoja=2), fila(dato("acciones", "10"), dato("nombre", "ANA SOTO DÍAZ"), dato("ocupacion", "contador", hoja=2)), fila(dato("acciones", "35"), dato("nombre", "JUAN PÉREZ MARTÍNEZ"))]
filas, cuenta = arregla(hojas, *copy.deepcopy(entidades))
es("la ocupación del comisario no se le da a Juan: queda en duda", (filas[0]["ocupacion"], "ocupacion" in filas[1], cuenta), ("contador ¿?", False, {"movidos": 0, "en_duda": 1}))

caso("[8] Si a alguien no se le encontró escrito, sus datos parecerían del nombre de antes: no se muda nada")
hojas = ["CARLOS RAMÍREZ LÓPEZ, 25 acciones; MARÍA GONZÁLEZ SÁNCHEZ, 15 acciones; un tercer socio, 5 acciones,", "Ingeniera mecánica."]
filas, cuenta = arregla(hojas, fila(dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("ocupacion", "Ingeniera mecánica", hoja=2)), fila(dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ")), fila(dato("nombre", "PATRICIA IBARRA LEÓN")))
es("en duda, en su lugar", (filas[0]["ocupacion"], len(filas[1]), cuenta), ("Ingeniera mecánica ¿?", 1, {"movidos": 0, "en_duda": 1}))
hojas = ["CARLOS RAMÍREZ LÓPEZ, 25 acciones; MARÍA GONZÁLEZ SÁNCHEZ, 15 acciones. " + "Las partes convienen lo siguiente. " * 30, "Ingeniera mecánica."]
filas, cuenta = arregla(hojas, fila(dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("ocupacion", "Ingeniera mecánica", hoja=2)), fila(dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ")))
es("y un nombre que quedó muy lejos ya no dice nada", (filas[0]["ocupacion"], cuenta["movidos"]), ("Ingeniera mecánica ¿?", 0))

caso("[9] Un nombre repartido en columnas se reconoce escrito en los dos órdenes")
for renglon in ("MARÍA GONZÁLEZ SÁNCHEZ", "GONZÁLEZ SÁNCHEZ MARÍA"):
    hojas = [f"CARLOS RAMÍREZ LÓPEZ, 25 acciones; {renglon}, 15 acciones, ocupación", "Ingeniera mecánica, de Monterrey."]
    filas, cuenta = arregla(
        hojas,
        fila(dato("apellido_materno", "LÓPEZ"), dato("apellido_paterno", "RAMÍREZ"), dato("nombre", "CARLOS"), dato("ocupacion", "Ingeniera mecánica", hoja=2)),
        fila(dato("apellido_materno", "SÁNCHEZ"), dato("apellido_paterno", "GONZÁLEZ"), dato("nombre", "MARÍA")),
    )
    es(f"«{renglon}»", (filas[1].get("ocupacion"), cuenta), ("Ingeniera mecánica", {"movidos": 1, "en_duda": 0}))
hojas = ["JUAN RAMÍREZ LÓPEZ, 25 acciones; JUAN GONZÁLEZ SÁNCHEZ, 15 acciones, ocupación", "Ingeniero mecánico."]
filas, cuenta = arregla(
    hojas,
    fila(dato("apellido_materno", "LÓPEZ"), dato("apellido_paterno", "RAMÍREZ"), dato("nombre", "JUAN"), dato("ocupacion", "Ingeniero mecánico", hoja=2)),
    fila(dato("apellido_materno", "SÁNCHEZ"), dato("apellido_paterno", "GONZÁLEZ"), dato("nombre", "JUAN")),
)
es("dos que se llaman Juan son dos personas", (filas[1].get("ocupacion"), cuenta["movidos"]), ("Ingeniero mecánico", 1))
hojas = ["RFC RALC801010AB1, 25 acciones; RFC GOSM800423CD2, 15 acciones,", "Ingeniera mecánica."]
filas, cuenta = arregla(hojas, fila(dato("rfc", "RALC801010AB1"), dato("ocupacion", "Ingeniera mecánica", hoja=2)), fila(dato("rfc", "GOSM800423CD2")))
es("sin nombre, por su RFC", (filas[1].get("ocupacion"), cuenta["movidos"]), ("Ingeniera mecánica", 1))

caso("[10] El camino completo: Google → lugares → filas → datos con su confianza")
HIJOS = {c: {"obligatorio": True, "multiple": False} for c in ("acciones", "calle", "ciudad", "estado_civil", "nombre", "ocupacion")}
ESTRUCTURA = {"accionista": {"obligatorio": True, "multiple": True, "hijos": HIJOS}}
respuesta: dict = {}


async def _procesar(procesador_id, contenido, mime_type, version="", opciones=None):
    return {"document": respuesta["document"]}


async def _estructura(procesador_id):
    return ESTRUCTURA


ia._procesar = _procesar  # type: ignore[assignment]
ia._estructura_de = _estructura  # type: ignore[assignment]


def extrae(hojas: list[str], *entidades: dict) -> dict:
    respuesta["document"] = documento(hojas, *copy.deepcopy(entidades))
    return asyncio.run(ia.extraer_con_procesador("proc", b"x", "application/pdf", "v1"))


r = extrae(HOJAS_MARIA, CARLOS, MARIA)
carlos, maria = r["accionista"]
es("la ocupación es de María, con su confianza y su página", (maria["ocupacion"]["value_raw"], maria["ocupacion"]["confianza"], maria["ocupacion"]["page_number"]), ("Ingeniera mecánica", 100.0, 2))
es("a Carlos le falta, y se dice", ("ocupacion" in carlos, "accionista[1].ocupacion" in r["_metadata"]["campos_ausentes"]), (False, True))
r = extrae(["Comparece RAMIRO SOTO PEÑA, abogado. " + HOJAS_TERESA[0], HOJAS_TERESA[1]], RAMIRO, TERESA, SIN_NOMBRE)
es("la fila sin nombre desaparece: quedan dos socios con sus acciones", [f["acciones"]["value_raw"] for f in r["accionista"]], ["100", "20"])
r = extrae(
    ["CARLOS RAMÍREZ LÓPEZ, comerciante. MARÍA GONZÁLEZ SÁNCHEZ, abogada,", "Ingeniera mecánica."],
    fila(dato("nombre", "CARLOS RAMÍREZ LÓPEZ"), dato("ocupacion", "Ingeniera mecánica", hoja=2)),
    fila(dato("nombre", "MARÍA GONZÁLEZ SÁNCHEZ"), dato("ocupacion", "abogada")),
)
dudosa = r["accionista"][0]["ocupacion"]
es("lo que no se pudo decidir sale con 40 de confianza y conserva la de Google", (dudosa["confianza"], dudosa["confianza_cruda"], dudosa["metodo_confianza"]), (40.0, 1.0, "composite"))

caso("[11] Las filas que Google entregó con su lugar (EXTRACT, los tipos que no se han actualizado) se quedan como las armó")
hojas = ["Comparece RAMIRO SOTO PEÑA, abogado. " + HOJAS_TERESA[0], HOJAS_TERESA[1]]
con_lugar = documento(hojas, *copy.deepcopy([RAMIRO, TERESA, SIN_NOMBRE]))
anclar(con_lugar)
r = extrae(hojas, *con_lugar["entities"])
es("las tres filas, con lo que traían", [(f.get("nombre") or {}).get("value_raw") for f in r["accionista"]], ["RAMIRO SOTO PEÑA", "TERESA LUNA VEGA", None])
es("y Teresa con las 100 que le puso Google", r["accionista"][1]["acciones"]["value_raw"], "100")

print()
print("=== FALLÓ ===" if fallas else "=== FILAS MEZCLADAS VERIFICADAS ===")
raise SystemExit(1 if fallas else 0)

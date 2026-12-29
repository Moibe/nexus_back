"""Cambia cómo se le piden a Google los campos de los tipos documentales que YA están activos en una organización.

    .venv/Scripts/python deducir_tipos_activos.py <organización>                          # solo DICE qué cambiaría, no toca nada
    .venv/Scripts/python deducir_tipos_activos.py <organización> --confirmar              # los pide como «lo que entendiste» (DERIVE)
    .venv/Scripts/python deducir_tipos_activos.py <organización> --regresar --confirmar   # los regresa a como estaban (EXTRACT)

Con `--tipo "Nombre"`, que se puede repetir, solo esos. Conviene empezar por uno, extraer un documento suyo y seguir con los demás.

Por qué existe: la forma de pedir los campos (ver `servicios/esquema.METODO_DEDUCIR`) se guarda en Google al ACTIVAR un tipo. Uno que se activó antes del
2026-12-29 conserva la anterior hasta que alguien le publique una versión nueva, y mientras se edita deja de clasificar y de extraer. Esto cambia
SOLO el método de sus campos en el esquema que su extractor ya tiene: el tipo, su versión y su extractor siguen siendo los mismos.

`<organización>` es su guid (o `plataforma`), y es obligatorio: nunca toca los de otra. De esa, solo los ACTIVOS; un borrador ya se activará con la forma
nueva, y las versiones anteriores de un tipo se quedan como estaban. No cuesta: Google cobra por página procesada, no por cambiar un esquema. Lo ya
extraído no cambia.

Hay que correrlo donde estén las credenciales de Google y la base de ese ambiente. Lee el mismo `.env` que la API; a la base solo le pregunta.
"""

import argparse
import asyncio
import sys

from dotenv import load_dotenv

load_dotenv()

from servicios import procesadores, tipos_documentales  # noqa: E402
from servicios.almacen import ErrorAlmacen  # noqa: E402
from servicios.esquema import deducir, no_deducir  # noqa: E402


def _llave(nombre: str) -> str:
    return " ".join(nombre.split()).casefold()


async def main(argumentos: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cambia cómo se piden los campos de los tipos documentales activos de una organización.")
    parser.add_argument("organizacion", metavar="organización", help="El guid de la organización.")
    parser.add_argument("--tipo", action="append", metavar="nombre", help="Solo el tipo activo con ese nombre; se puede repetir. Sin esto, todos.")
    parser.add_argument("--regresar", action="store_true", help="Los regresa a como estaban (EXTRACT).")
    parser.add_argument("--confirmar", action="store_true", help="Los cambia. Sin esto solo se dice qué cambiaría.")
    args = parser.parse_args(argumentos)

    try:
        activos = [t for t in tipos_documentales.listar(args.organizacion) if t["datos"].get("estado") == "activo"]
    except ErrorAlmacen as exc:
        print(f"No se pudieron leer los tipos documentales: {exc}", file=sys.stderr)
        return 1
    if not activos:
        print("Esa organización no tiene tipos documentales activos (¿está bien escrito su guid?).")
        return 1

    if args.tipo:
        pedidos = {_llave(n): n for n in args.tipo}
        faltan = [n for llave, n in pedidos.items() if llave not in {_llave(t["datos"]["nombre"]) for t in activos}]
        if faltan:
            # Con un nombre mal escrito no se cambia ninguno: quien lo corre creería que ese también quedó.
            print(f"No hay un tipo documental activo que se llame así: {', '.join(faltan)}. No se cambió nada.", file=sys.stderr)
            return 1
        activos = [t for t in activos if _llave(t["datos"]["nombre"]) in pedidos]

    print(f"Tipos documentales activos: {len(activos)}\n")
    cambiados = fallos = 0
    for t in activos:
        datos = t["datos"]
        rotulo = f"  {datos['nombre'].strip()[:48]:48} v{datos.get('version') or 1:<3}"
        if not datos.get("procesadorId"):
            print(f"{rotulo} sin extractor: no hay nada que cambiar")
            continue
        try:
            campos = await procesadores.cambiar_esquema(datos["procesadorId"], no_deducir if args.regresar else deducir, args.confirmar)
        except (procesadores.DocumentAIError, RuntimeError) as exc:
            # Uno que falla no detiene a los demás: se puede volver a correr, y los que ya cambiaron se saltan solos.
            fallos += 1
            print(f"{rotulo} FALLÓ: {exc}", file=sys.stderr)
            continue
        cambiados += bool(campos)
        print(f"{rotulo} {f'{campos} campos' if campos else 'ya estaba'}")

    print(f"\n{'Se cambiaron' if args.confirmar else 'Se cambiarían'} {cambiados} de {len(activos)}." + (f" Fallaron {fallos}." if fallos else ""))
    if cambiados and not args.confirmar:
        print("(Solo se dijo. Con --confirmar se cambian.)")
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

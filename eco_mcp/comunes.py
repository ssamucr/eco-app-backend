"""Piezas que comparten las herramientas: tipos de parametros, busqueda por nombre, vista previa y auditoria."""

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from .nombres import elegir

auditoria = logging.getLogger("eco_mcp.auditoria")

# Anotaciones que ve el cliente: crear agrega datos; editar cambia datos que ya existen.
CREA = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}
EDITA = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}

TARJETA = "TARJETA_CREDITO"

Monto = Annotated[float, Field(gt=0, description="Monto en dólares, mayor que 0.")]
Descripcion = Annotated[Optional[str], Field(description="Descripción corta (hasta 100 caracteres).", max_length=100)]
Dia = Annotated[Optional[str], Field(description="AAAA-MM-DD. Si se omite, hoy.")]
Confirmar = Annotated[
    bool,
    Field(
        description="false (por defecto): solo muestra la vista previa. true: guarda de verdad. Pásalo en true "
        "únicamente después de que el usuario haya visto la vista previa y la haya aprobado."
    ),
]
Duplicado = Annotated[
    bool, Field(description="true solo si el usuario confirma que quiere repetir algo idéntico a lo ya registrado.")
]


def dolares(valor):
    return "${:,.2f}".format(valor)


def vista_previa(texto, **extra):
    return {
        "estado": "vista_previa",
        "se_registrara": texto,
        "siguiente_paso": "Muestra este resumen al usuario. Si lo aprueba, repite la llamada con confirmar=true.",
        **{k: v for k, v in extra.items() if v not in (None, [], {})},
    }


def anotar(accion, detalle):
    token = get_access_token()
    claims = (token.claims if token else None) or {}
    auditoria.info("%s | usuario=%s cliente=%s | %s", accion, claims.get("email") or claims.get("sub"),
                   claims.get("client_id"), detalle)


def hecho(accion, texto, **datos):
    """Respuesta de algo que ya se guardo; lo deja en la auditoria."""
    anotar(accion, "%s %s" % (" ".join("%s=%s" % par for par in datos.items()), texto))
    return {"estado": "registrado", "registrado": texto, **datos}


def fecha_de_hoy(config):
    return datetime.now(timezone(timedelta(hours=config.zona_utc))).date().isoformat()


async def catalogos(api):
    datos = await api.leer("/movimientos-opciones")
    return datos["cuentas"], datos["categorias"], datos["personas"]


def cuenta_por(valor, cuentas, que="las cuentas", tipos=None, excluir_tipos=None):
    candidatas = [
        (c["id_cuenta"], c["nombre"]) for c in cuentas
        if (tipos is None or c["tipo"] in tipos) and (excluir_tipos is None or c["tipo"] not in excluir_tipos)
    ]
    id_ = elegir(valor, candidatas, que)
    return next(c for c in cuentas if c["id_cuenta"] == id_)


def subcuenta_por(valor, cuenta):
    if cuenta["tipo"] == TARJETA:
        raise ToolError("Una tarjeta de crédito no tiene subcuentas.")
    subcuentas = cuenta.get("subcuentas") or []
    if not subcuentas:
        raise ToolError("«%s» no tiene subcuentas." % cuenta["nombre"])
    id_ = elegir(valor, [(s["id_subcuenta"], s["nombre"]) for s in subcuentas], "las subcuentas de «%s»" % cuenta["nombre"])
    return next(s for s in subcuentas if s["id_subcuenta"] == id_)


def categoria_por(valor, categorias):
    if not valor:
        return None
    id_ = elegir(valor, [(c["id_categoria"], c["nombre"]) for c in categorias], "las categorías")
    return next(c for c in categorias if c["id_categoria"] == id_)


def persona_por(valor, personas):
    id_ = elegir(valor, [(p["id_persona"], p["nombre"]) for p in personas], "las personas")
    return next(p for p in personas if p["id_persona"] == id_)


async def elemento_por(api, ruta, valor, clave_id, clave_nombre, que):
    """Busca en una lista de la API por id o nombre y devuelve el elemento."""
    lista = await api.leer(ruta)
    id_ = elegir(valor, [(x[clave_id], x[clave_nombre]) for x in lista], que)
    return next(x for x in lista if x[clave_id] == id_)

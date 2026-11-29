"""Exportar la analitica a Excel o PDF.

Un archivo no se puede entregar dentro de la respuesta de una herramienta de forma util, asi que se deja en memoria
y se devuelve un enlace temporal para descargarlo. El enlace no pide iniciar sesion (lo abre el navegador), por eso:
la clave es aleatoria e imposible de adivinar, vence a los pocos minutos, admite pocas descargas y nada se guarda
en disco ni en la base. Si el servicio se reinicia, los enlaces dejan de servir.
"""

import secrets
import time
from typing import Annotated, List, Literal, Optional

from pydantic import Field
from starlette.responses import PlainTextResponse, Response

from .comunes import anotar

MINUTOS_VIGENCIA = 10
MAX_DESCARGAS = 3  # por si el navegador pide el archivo mas de una vez
MAX_ARCHIVOS = 5  # tope de memoria: al pasarlo se descarta el mas antiguo
RUTA = "/mcp/descargas/"

Seccion = Literal[
    "resumen", "ciclos", "gastos", "ritmo", "patrones", "cuentas", "metas", "deuda", "obligaciones", "movimientos"
]


class Almacen:
    def __init__(self, reloj=time.monotonic):
        self._reloj = reloj
        self._archivos = {}

    def _limpiar(self):
        ahora = self._reloj()
        for clave in [k for k, v in self._archivos.items() if v["vence"] <= ahora or v["quedan"] <= 0]:
            del self._archivos[clave]

    def guardar(self, contenido, tipo, nombre):
        self._limpiar()
        while len(self._archivos) >= MAX_ARCHIVOS:
            del self._archivos[next(iter(self._archivos))]
        clave = secrets.token_urlsafe(32)
        self._archivos[clave] = {"contenido": contenido, "tipo": tipo, "nombre": nombre,
                                 "vence": self._reloj() + MINUTOS_VIGENCIA * 60, "quedan": MAX_DESCARGAS}
        return clave

    def tomar(self, clave):
        self._limpiar()
        archivo = self._archivos.get(clave)
        if archivo:
            archivo["quedan"] -= 1
        return archivo


def registrar(mcp, api, config, almacen=None):
    almacen = almacen or Almacen()
    anotaciones = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}

    @mcp.custom_route(RUTA + "{clave}", methods=["GET"])
    async def descargar(peticion):
        archivo = almacen.tomar(peticion.path_params["clave"])
        cabeceras = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
        if archivo is None:
            return PlainTextResponse("El enlace venció o no existe. Pide una nueva exportación.", 404, headers=cabeceras)
        cabeceras["Content-Disposition"] = 'attachment; filename="%s"' % archivo["nombre"]
        return Response(archivo["contenido"], media_type=archivo["tipo"], headers=cabeceras)

    @mcp.tool(annotations=anotaciones)
    async def exportar_analitica(
        formato: Literal["xlsx", "pdf"] = "xlsx",
        id_ciclo: Annotated[Optional[int], Field(description="Id de un ciclo (de `ciclos`). Si se omite, el actual.")] = None,
        ciclos: Annotated[int, Field(ge=1, le=24, description="Cuántos ciclos anteriores comparar.")] = 6,
        secciones: Annotated[Optional[List[Seccion]], Field(description="Qué incluir. Si se omite, todo.")] = None,
    ):
        """Genera el archivo de la analítica en Excel o PDF (el mismo que descarga la app) y devuelve un enlace
        temporal para bajarlo. Entrega el enlace tal cual al usuario; no lo abras ni lo compartas con nadie más."""
        contenido, tipo, nombre = await api.descargar(
            "/analitica/exportar", formato=formato, id_ciclo=id_ciclo, ciclos=ciclos,
            secciones=",".join(secciones) if secciones else None,
        )
        clave = almacen.guardar(contenido, tipo, nombre or "eco-analitica.%s" % formato)
        anotar("exportacion", "formato=%s ciclo=%s bytes=%d" % (formato, id_ciclo or "actual", len(contenido)))
        return {
            "archivo": nombre,
            "enlace_de_descarga": config.url_publica + RUTA + clave,
            "vence_en_minutos": MINUTOS_VIGENCIA,
            "descargas_permitidas": MAX_DESCARGAS,
            "aviso": "Quien tenga este enlace puede descargar el archivo mientras no venza.",
        }

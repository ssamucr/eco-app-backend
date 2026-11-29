"""Ciclos de pago: crear o editar su configuracion y ajustar las fechas de un periodo.

Borrar una configuracion de ciclos solo se hace desde la aplicacion.
"""

from datetime import date, timedelta
from typing import Annotated, List, Literal, Optional

from fastmcp.exceptions import ToolError
from pydantic import Field

from .comunes import EDITA, Confirmar, elemento_por, hecho, vista_previa
from .lectura import fecha_valida

NOMBRE_AJUSTE = {"NINGUNO": "sin ajuste", "ANTERIOR": "al día hábil anterior", "SIGUIENTE": "al día hábil siguiente"}


def _describir(config):
    return "días %s; si cae en fin de semana, %s; %s%s" % (
        ", ".join(str(d) for d in config["dias"]), NOMBRE_AJUSTE[config["ajuste_fin_semana"]],
        "activa" if config["activo"] else "inactiva", ", principal" if config["es_principal"] else "",
    )


def registrar(mcp, api, config):
    @mcp.tool(annotations=EDITA)
    async def guardar_config_ciclos(
        configuracion: Annotated[
            Optional[str], Field(description="Configuración a editar (nombre o id). Si se omite, se crea una nueva.")
        ] = None,
        nombre: Annotated[Optional[str], Field(description="Obligatorio al crear.")] = None,
        dias: Annotated[
            Optional[List[int]], Field(description="Días del mes en que empieza un ciclo, p. ej. [15, 30]. Obligatorio al crear.")
        ] = None,
        ajuste_fin_semana: Annotated[
            Optional[Literal["NINGUNO", "ANTERIOR", "SIGUIENTE"]],
            Field(description="Qué hacer si el inicio cae en sábado o domingo."),
        ] = None,
        es_principal: Annotated[
            Optional[bool], Field(description="true la hace la principal (la que usan el resumen y la analítica).")
        ] = None,
        activo: Optional[bool] = None,
        confirmar: Confirmar = False,
    ):
        """Crea o edita una configuración de ciclos de pago. Para mover las fechas de un solo periodo usa
        `ajustar_ciclo`. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        actual = None
        if configuracion:
            actual = await elemento_por(api, "/ciclos-config", configuracion, "id_ciclo_config", "nombre",
                                        "las configuraciones de ciclos")
        if actual is None and (not nombre or not dias):
            raise ToolError("Para crear una configuración indica nombre y dias.")
        if actual is not None and all(v is None for v in (nombre, dias, ajuste_fin_semana, es_principal, activo)):
            raise ToolError("No indicaste ningún cambio para la configuración.")
        if dias is not None and (not dias or any(d < 1 or d > 31 for d in dias)):
            raise ToolError("Los días deben estar entre 1 y 31.")
        base = actual or {"nombre": None, "dias": [], "ajuste_fin_semana": "ANTERIOR", "es_principal": False, "activo": True}
        cuerpo = {
            "nombre": nombre or base["nombre"],
            "dias": sorted(set(dias)) if dias is not None else base["dias"],
            "ajuste_fin_semana": ajuste_fin_semana or base["ajuste_fin_semana"],
            "es_principal": es_principal if es_principal is not None else base["es_principal"],
            "activo": activo if activo is not None else base["activo"],
        }
        if actual and actual["es_principal"] and es_principal is False:
            raise ToolError("Para quitarle ser la principal, marca otra configuración como principal.")
        if actual:
            texto = "Editar los ciclos «%s». Antes: %s. Después: «%s», %s" % (
                actual["nombre"], _describir(actual), cuerpo["nombre"], _describir(cuerpo))
        else:
            texto = "Crear los ciclos «%s»: %s" % (cuerpo["nombre"], _describir(cuerpo))
        avisos = []
        if actual and (cuerpo["dias"] != actual["dias"] or cuerpo["ajuste_fin_semana"] != actual["ajuste_fin_semana"]):
            avisos.append("Al cambiar los días o el ajuste se recalculan el ciclo actual y los futuros: se pierden los "
                          "ajustes manuales de fechas hechos en ellos. Los ciclos ya terminados no cambian.")
        if cuerpo["es_principal"] and not base["es_principal"]:
            avisos.append("Pasará a ser la principal: el resumen y la analítica usarán estos ciclos.")
        if not confirmar:
            return vista_previa(texto, advertencia=" ".join(avisos) or None)
        if actual:
            guardada = await api.pedir("PUT", "/ciclos-config/%d" % actual["id_ciclo_config"], cuerpo=cuerpo)
        else:
            guardada = await api.crear("/ciclos-config", cuerpo)
        return hecho("ciclos_guardados", texto, id_ciclo_config=guardada["id_ciclo_config"])

    async def _buscar_ciclo(id_ciclo):
        """El ciclo pedido y los de su configuracion."""
        for configuracion in await api.leer("/ciclos-config"):
            ciclos = (await api.leer("/ciclos", id_ciclo_config=configuracion["id_ciclo_config"], limite=200))["ciclos"]
            for ciclo in ciclos:
                if ciclo["id_ciclo"] == id_ciclo:
                    return ciclo, ciclos
        raise ToolError("No existe el ciclo %d." % id_ciclo)

    @mcp.tool(annotations=EDITA)
    async def ajustar_ciclo(
        id_ciclo: Annotated[int, Field(description="Id del ciclo (de la herramienta `ciclos`).")],
        fecha_inicio: Annotated[str, Field(description="Nueva fecha de inicio, AAAA-MM-DD.")],
        confirmar: Confirmar = False,
    ):
        """Mueve la fecha de inicio de un ciclo concreto (por ejemplo, porque la paga llegó antes). El ciclo anterior
        pasa a terminar el día previo. Para cambiar la regla de todos usa `guardar_config_ciclos`. Primero devuelve una
        vista previa; solo guarda con confirmar=true."""
        inicio = date.fromisoformat(fecha_valida(fecha_inicio, "fecha_inicio"))
        ciclo, hermanos = await _buscar_ciclo(id_ciclo)
        antes, fin = date.fromisoformat(str(ciclo["fecha_inicio"])), date.fromisoformat(str(ciclo["fecha_fin"]))
        if inicio == antes:
            raise ToolError("El ciclo ya empieza el %s." % antes.isoformat())
        if inicio > fin:
            raise ToolError("El inicio no puede ser posterior al fin del ciclo (%s)." % fin.isoformat())
        previo = next((c for c in hermanos if c["id_ciclo"] == ciclo["id_anterior"]), None)
        if previo and inicio <= date.fromisoformat(str(previo["fecha_inicio"])):
            raise ToolError("El ciclo anterior empieza el %s: el inicio debe ser posterior." % previo["fecha_inicio"])
        texto = "Ajustar el ciclo %d («%s»): de %s – %s a %s – %s" % (
            id_ciclo, ciclo["config"], antes.isoformat(), fin.isoformat(), inicio.isoformat(), fin.isoformat())
        if previo:
            texto += "; el ciclo anterior (%d) pasa a terminar el %s en vez del %s" % (
                previo["id_ciclo"], (inicio - timedelta(days=1)).isoformat(), previo["fecha_fin"])
        if not confirmar:
            return vista_previa(texto)
        await api.pedir("PUT", "/ciclos/%d" % id_ciclo, cuerpo={"fecha_inicio": inicio.isoformat()})
        return hecho("ciclo_ajustado", texto, id_ciclo=id_ciclo)

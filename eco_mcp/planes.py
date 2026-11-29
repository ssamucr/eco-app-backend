"""Planes recurrentes: ejecutarlos y crearlos o editarlos. Borrar un plan o un destino solo se hace desde la app."""

from typing import Annotated, List, Optional

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from .comunes import (CREA, EDITA, TARJETA, Confirmar, Dia, Duplicado, catalogos, cuenta_por, dolares,
                      elemento_por, fecha_de_hoy, hecho, subcuenta_por, vista_previa)
from .lectura import fecha_valida
from .nombres import normalizar


class DestinoNuevo(BaseModel):
    cuenta: str = Field(description="Cuenta o tarjeta que recibe (nombre o id).")
    subcuenta: Optional[str] = Field(default=None, description="Subcuenta de esa cuenta, si aplica.")
    monto: Optional[float] = Field(default=None, gt=0, description="Monto fijo. Usa monto o porcentaje, no ambos.")
    porcentaje: Optional[float] = Field(default=None, gt=0, le=100, description="Porcentaje del monto a distribuir.")
    activo: bool = True


class CambioDestino(BaseModel):
    id_destino: int = Field(description="Id del destino (de la herramienta `planes_recurrentes`).")
    monto: Optional[float] = Field(default=None, gt=0, description="Nuevo monto fijo.")
    porcentaje: Optional[float] = Field(default=None, gt=0, le=100, description="Nuevo porcentaje.")
    activo: Optional[bool] = Field(default=None, description="false deja de usarlo sin borrarlo; true lo reactiva.")


def _valor(destino):
    if destino.get("monto") is not None:
        return dolares(float(destino["monto"]))
    return "%g %%" % float(destino["porcentaje"])


def _linea(destino):
    nombre = destino["cuenta"] + (" › %s" % destino["subcuenta"] if destino.get("subcuenta") else "")
    return "%s: %s%s" % (nombre, _valor(destino), "" if destino["activo"] else " (inactivo)")


def registrar(mcp, api, config):
    async def plan_por(valor):
        encontrado = await elemento_por(api, "/planes-detalle", valor, "id_plan", "nombre", "los planes")
        return await api.leer("/planes-detalle/%d" % encontrado["id_plan"])

    async def _ya_ejecutado(nombre, dia):
        """Los movimientos que genera un plan se describen «Plan: destino»: si ya hay alguno ese dia, se ejecuto."""
        prefijo = normalizar(nombre + ": ")
        for ruta in ("/movimientos-detalle", "/movimientos-subcuenta-detalle"):
            datos = await api.leer(ruta, desde=dia, hasta=dia, limite=200)
            if any(normalizar(m["descripcion"] or "").startswith(prefijo.strip()) for m in datos["movimientos"]):
                return True
        return False

    @mcp.tool(annotations=CREA)
    async def ejecutar_plan(
        plan: Annotated[str, Field(description="Plan recurrente (nombre o id).")],
        cuenta_origen: Annotated[str, Field(description="Cuenta que tiene el dinero a distribuir (nombre o id).")],
        monto_a_distribuir: Annotated[
            Optional[float],
            Field(gt=0, description="Obligatorio si el plan tiene destinos con porcentaje: sobre él se calculan."),
        ] = None,
        fecha: Dia = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Ejecuta un plan recurrente (por ejemplo el reparto de la quincena): crea las transferencias, pagos a tarjeta
        y asignaciones de todos sus destinos activos. La vista previa muestra cuánto recibe cada destino y cada cuenta
        sin guardar nada; solo guarda con confirmar=true."""
        elegido = await plan_por(plan)
        cuentas, _, _ = await catalogos(api)
        origen = cuenta_por(cuenta_origen, cuentas, "las cuentas de origen", excluir_tipos=(TARJETA,))
        dia = fecha_valida(fecha, "fecha") or fecha_de_hoy(config)
        cuerpo = {"id_cuenta_origen": origen["id_cuenta"], "fecha": dia, "monto_base": monto_a_distribuir}
        ruta = "/plan-recurrente/%d/ejecutar" % elegido["id_plan"]
        # La API calcula y valida todo, y deshace los cambios al terminar.
        simulacion = await api.crear(ruta, {**cuerpo, "simular": True})
        texto = "Ejecutar el plan «%s» desde «%s» el %s: distribuye %s en %d destinos" % (
            elegido["nombre"], origen["nombre"], dia, dolares(simulacion["total"]), len(simulacion["lineas"])
        )
        repetido = False if permitir_duplicado else await _ya_ejecutado(elegido["nombre"], dia)
        if not confirmar:
            avisos = []
            if repetido:
                avisos.append("Parece que este plan ya se ejecutó ese día. Confírmalo con el usuario; si quiere "
                              "ejecutarlo otra vez usa permitir_duplicado=true.")
            if simulacion["excede_saldo"]:
                avisos.append("El plan transfiere %s, más de lo que tiene «%s» (%s): la cuenta quedaría en negativo."
                              % (dolares(simulacion["total_transferido"]), origen["nombre"], dolares(simulacion["saldo_origen"])))
            return vista_previa(
                texto,
                por_destino=simulacion["lineas"],
                por_cuenta=simulacion["cuentas"],
                saldo_actual_origen=simulacion["saldo_origen"],
                advertencia=" ".join(avisos) or None,
            )
        if repetido:
            raise ToolError("Parece que «%s» ya se ejecutó el %s. No lo repetí; si de verdad quieres ejecutarlo otra "
                            "vez usa permitir_duplicado=true." % (elegido["nombre"], dia))
        resultado = await api.crear(ruta, {**cuerpo, "simular": False})
        return hecho("plan_ejecutado", texto, id_plan=elegido["id_plan"], transacciones=resultado["transacciones"],
                     movimientos_subcuenta=resultado["movimientos_subcuenta"], total=resultado["total"])

    def _destino_nuevo(datos, cuentas):
        if (datos.monto is None) == (datos.porcentaje is None):
            raise ToolError("Cada destino nuevo necesita monto o porcentaje (solo uno de los dos).")
        cuenta = cuenta_por(datos.cuenta, cuentas)
        sub = subcuenta_por(datos.subcuenta, cuenta) if datos.subcuenta else None
        cuerpo = {"id_cuenta_destino": cuenta["id_cuenta"], "id_subcuenta_destino": sub and sub["id_subcuenta"],
                  "monto": datos.monto, "porcentaje": datos.porcentaje, "activo": datos.activo}
        return cuerpo, {**cuerpo, "cuenta": cuenta["nombre"], "subcuenta": sub and sub["nombre"]}

    def _destinos_editados(actuales, cambios):
        """La API conserva los destinos que llevan id (solo les cambia el estado), crea los que no lo llevan y borra
        los que faltan. Por eso se envian todos; cambiar un monto es reemplazar ese destino por uno nuevo."""
        por_id = {}
        for cambio in cambios:
            if cambio.id_destino not in {d["id_plan_recurrente_destino"] for d in actuales}:
                raise ToolError("El destino %d no es de este plan." % cambio.id_destino)
            if cambio.id_destino in por_id:
                raise ToolError("El destino %d está repetido en los cambios." % cambio.id_destino)
            if cambio.monto is not None and cambio.porcentaje is not None:
                raise ToolError("En el destino %d indica monto o porcentaje, no ambos." % cambio.id_destino)
            if cambio.monto is None and cambio.porcentaje is None and cambio.activo is None:
                raise ToolError("El destino %d no trae ningún cambio." % cambio.id_destino)
            por_id[cambio.id_destino] = cambio
        enviar, finales, descritos = [], [], []
        for actual in actuales:
            cambio = por_id.get(actual["id_plan_recurrente_destino"])
            nuevo = dict(actual)
            cambia_valor = bool(cambio and (cambio.monto is not None or cambio.porcentaje is not None))
            if cambio:
                if cambio.activo is not None:
                    nuevo["activo"] = cambio.activo
                if cambia_valor:
                    nuevo["monto"], nuevo["porcentaje"] = cambio.monto, cambio.porcentaje
                descritos.append("%s → %s" % (_linea(actual), _linea(nuevo)))
            cuerpo = {k: nuevo[k] for k in ("id_cuenta_destino", "id_subcuenta_destino", "monto", "porcentaje", "activo")}
            if not cambia_valor:
                cuerpo["id_plan_recurrente_destino"] = actual["id_plan_recurrente_destino"]
            enviar.append(cuerpo)
            finales.append(nuevo)
        return enviar, finales, descritos

    @mcp.tool(annotations=EDITA)
    async def guardar_plan(
        plan: Annotated[
            Optional[str], Field(description="Plan a editar (nombre o id). Si se omite, se crea uno nuevo.")
        ] = None,
        nombre: Annotated[Optional[str], Field(description="Obligatorio al crear.")] = None,
        descripcion: Annotated[Optional[str], Field(description="Al editar, si se omite se conserva.")] = None,
        activo: Annotated[Optional[bool], Field(description="Activar o desactivar el plan.")] = None,
        destinos_nuevos: Optional[List[DestinoNuevo]] = None,
        cambios_destinos: Annotated[
            Optional[List[CambioDestino]], Field(description="Solo al editar: cambiar monto/porcentaje o activar/desactivar.")
        ] = None,
        confirmar: Confirmar = False,
    ):
        """Crea un plan recurrente o edita uno existente (nombre, estado y destinos). No borra planes ni destinos (un
        destino que ya no se use se desactiva). No mueve dinero: eso es `ejecutar_plan`. Primero devuelve una vista
        previa; solo guarda con confirmar=true."""
        cuentas, _, _ = await catalogos(api)
        actual = await plan_por(plan) if plan else None
        if actual is None:
            if not nombre:
                raise ToolError("Indica el nombre del plan nuevo.")
            if cambios_destinos:
                raise ToolError("Un plan nuevo no tiene destinos que cambiar: usa destinos_nuevos.")
            enviar, finales, descritos = [], [], []
        else:
            if all(v is None for v in (nombre, descripcion, activo)) and not destinos_nuevos and not cambios_destinos:
                raise ToolError("No indicaste ningún cambio para el plan.")
            enviar, finales, descritos = _destinos_editados(actual["destinos"], cambios_destinos or [])
        for datos in destinos_nuevos or []:
            cuerpo_destino, final = _destino_nuevo(datos, cuentas)
            enviar.append(cuerpo_destino)
            finales.append(final)
            descritos.append("nuevo %s" % _linea(final))
        cuerpo = {
            "nombre": nombre or actual["nombre"],
            "descripcion": descripcion if descripcion is not None else (actual and actual["descripcion"]),
            "activo": activo if activo is not None else (actual["activo"] if actual else True),
            "destinos": enviar,
        }
        suma = sum(float(d["porcentaje"]) for d in finales if d["activo"] and d.get("porcentaje") is not None)
        if suma > 100.0001:
            raise ToolError("Los porcentajes de los destinos activos suman %g %%, más de 100 %%." % suma)
        texto = ("Editar el plan «%s»" % actual["nombre"]) if actual else "Crear el plan «%s»" % cuerpo["nombre"]
        if actual and cuerpo["nombre"] != actual["nombre"]:
            texto += "; nombre nuevo «%s»" % cuerpo["nombre"]
        if actual and cuerpo["activo"] != actual["activo"]:
            texto += "; se %s" % ("activa" if cuerpo["activo"] else "desactiva")
        if descritos:
            texto += ". Destinos: " + "; ".join(descritos)
        if not confirmar:
            return vista_previa(texto, asi_quedan_los_destinos=[_linea(d) for d in finales],
                                activo=cuerpo["activo"])
        if actual:
            guardado = await api.pedir("PUT", "/plan-recurrente/%d" % actual["id_plan"], cuerpo=cuerpo)
        else:
            guardado = await api.crear("/plan-recurrente", cuerpo)
        return hecho("plan_guardado", texto, id_plan=guardado["id_plan"])

"""Financiamientos (compras a cuotas): crearlos o editarlos, sus cuotas y su pago.

Borrar un financiamiento o una cuota, y deshacer un pago, solo se hace desde la aplicacion.
"""

from typing import Annotated, Optional

from fastmcp.exceptions import ToolError
from pydantic import Field

from .comunes import (CREA, EDITA, TARJETA, Confirmar, Dia, Duplicado, catalogos, cuenta_por, dolares,
                      elemento_por, fecha_de_hoy, hecho, subcuenta_por, vista_previa)
from .lectura import fecha_valida
from .nombres import normalizar

Financiamiento = Annotated[str, Field(description="Financiamiento (descripción o id).")]


def registrar(mcp, api, config):
    async def financiamiento_por(valor):
        encontrado = await elemento_por(api, "/financiamientos-detalle", valor, "id_financiamiento", "descripcion",
                                        "los financiamientos")
        return await api.leer("/financiamientos-detalle/%d" % encontrado["id_financiamiento"])

    @mcp.tool(annotations=EDITA)
    async def guardar_financiamiento(
        financiamiento: Annotated[
            Optional[str], Field(description="Financiamiento a editar (descripción o id). Si se omite, se crea uno nuevo.")
        ] = None,
        descripcion: Annotated[Optional[str], Field(max_length=100, description="Obligatoria al crear.")] = None,
        fecha_inicio: Annotated[
            Optional[str], Field(description="AAAA-MM-DD. La primera cuota vence un mes después. Obligatoria al crear.")
        ] = None,
        monto_total: Annotated[Optional[float], Field(gt=0, description="Obligatorio al crear.")] = None,
        numero_cuotas: Annotated[Optional[int], Field(ge=1, description="Obligatorio al crear.")] = None,
        tasa_interes: Annotated[Optional[float], Field(ge=0, le=100)] = None,
        id_transaccion_compra: Annotated[
            Optional[int], Field(description="Id del gasto con tarjeta que se financió (de `movimientos`).")
        ] = None,
        generar_cuotas: Annotated[
            bool, Field(description="Solo al crear: genera el calendario de cuotas mensuales iguales.")
        ] = True,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Crea un financiamiento o edita sus datos. Para una cuota concreta usa `guardar_cuota`; para pagarla,
        `pagar_cuota`. No registra la compra ni mueve dinero. Primero devuelve una vista previa; solo guarda con
        confirmar=true."""
        inicio = fecha_valida(fecha_inicio, "fecha_inicio")
        actual = await financiamiento_por(financiamiento) if financiamiento else None
        if actual is None:
            faltan = [n for n, v in (("descripcion", descripcion), ("fecha_inicio", inicio),
                                     ("monto_total", monto_total), ("numero_cuotas", numero_cuotas)) if v is None]
            if faltan:
                raise ToolError("Para crear el financiamiento falta: %s." % ", ".join(faltan))
            cuerpo = {"descripcion": descripcion, "fecha_inicio": inicio, "monto_total": monto_total,
                      "numero_cuotas": numero_cuotas, "tasa_interes": tasa_interes,
                      "id_transaccion_origen": id_transaccion_compra, "generar_cuotas": generar_cuotas}
            texto = "Crear el financiamiento «%s»: %s en %d cuotas desde el %s%s" % (
                descripcion, dolares(monto_total), numero_cuotas, inicio,
                "" if generar_cuotas else " (sin generar las cuotas)",
            )
            if id_transaccion_compra is not None:
                compra = await api.leer("/movimientos-detalle/%d" % id_transaccion_compra)
                texto += ", sobre la compra %d («%s», %s)" % (
                    id_transaccion_compra, compra.get("descripcion") or "sin descripción", dolares(compra["monto"])
                )
            igual = None
            if not permitir_duplicado:
                igual = next(
                    (f for f in await api.leer("/financiamientos-detalle")
                     if normalizar(f["descripcion"]) == normalizar(descripcion)
                     and abs(f["monto_total"] - monto_total) < 0.005 and str(f["fecha_inicio"]) == inicio),
                    None,
                )
        else:
            cambios = {"descripcion": descripcion, "fecha_inicio": inicio, "monto_total": monto_total,
                       "numero_cuotas": numero_cuotas, "tasa_interes": tasa_interes,
                       "id_transaccion_origen": id_transaccion_compra}
            cambios = {k: v for k, v in cambios.items() if v is not None and v != actual[k]}
            if not cambios:
                raise ToolError("No indicaste ningún cambio para el financiamiento.")
            cuerpo = {k: cambios.get(k, actual[k]) for k in (
                "descripcion", "fecha_inicio", "monto_total", "numero_cuotas", "tasa_interes", "id_transaccion_origen")}
            texto = "Editar el financiamiento «%s»: %s" % (
                actual["descripcion"], "; ".join("%s de %s a %s" % (k, actual[k], v) for k, v in cambios.items())
            )
            igual = None
        if not confirmar:
            extra = {}
            if actual is None and generar_cuotas:
                calendario = await api.crear("/financiamientos/calendario", {
                    "fecha_inicio": inicio, "monto_total": monto_total, "numero_cuotas": numero_cuotas})
                extra["cuotas_que_se_crearan"] = calendario["cuotas"]
            elif actual and ("monto_total" in cambios or "numero_cuotas" in cambios):
                extra["advertencia"] = ("Cambiar el monto o el número de cuotas NO modifica las cuotas que ya existen; "
                                        "ajústalas con `guardar_cuota` si hace falta.")
            if igual:
                extra["advertencia"] = ("Ya existe un financiamiento igual (id %d). Si es otro distinto, usa "
                                        "permitir_duplicado=true." % igual["id_financiamiento"])
            return vista_previa(texto, **extra)
        if igual:
            raise ToolError("Ya existe un financiamiento igual (id %d). No lo repetí." % igual["id_financiamiento"])
        if actual:
            guardado = await api.pedir("PUT", "/financiamientos/%d" % actual["id_financiamiento"], cuerpo=cuerpo)
        else:
            guardado = await api.crear("/financiamientos", cuerpo)
        return hecho("financiamiento_guardado", texto, id_financiamiento=guardado["id_financiamiento"])

    @mcp.tool(annotations=EDITA)
    async def guardar_cuota(
        financiamiento: Financiamiento,
        id_cuota: Annotated[
            Optional[int],
            Field(description="Cuota a editar (id_cuota_financiamiento, de `financiamientos`). Si se omite, se agrega."),
        ] = None,
        numero_cuota: Annotated[Optional[int], Field(ge=1, description="Al agregar, si se omite es la siguiente.")] = None,
        fecha_vencimiento: Annotated[Optional[str], Field(description="AAAA-MM-DD. Obligatoria al agregar.")] = None,
        monto: Annotated[Optional[float], Field(gt=0, description="Obligatorio al agregar.")] = None,
        confirmar: Confirmar = False,
    ):
        """Agrega una cuota a un financiamiento o edita número, monto o vencimiento de una existente. No la marca como
        pagada: eso es `pagar_cuota`. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        actual = await financiamiento_por(financiamiento)
        vence = fecha_valida(fecha_vencimiento, "fecha_vencimiento")
        cuotas = actual["cuotas"]
        if id_cuota is None:
            if vence is None or monto is None:
                raise ToolError("Para agregar una cuota indica fecha_vencimiento y monto.")
            numero = numero_cuota or max((c["numero_cuota"] for c in cuotas), default=0) + 1
            cuerpo = {"id_financiamiento": actual["id_financiamiento"], "numero_cuota": numero,
                      "fecha_vencimiento": vence, "monto": monto}
            texto = "Agregar la cuota %d a «%s»: %s, vence el %s" % (numero, actual["descripcion"], dolares(monto), vence)
            pagada = False
        else:
            cuota = next((c for c in cuotas if c["id_cuota_financiamiento"] == id_cuota), None)
            if cuota is None:
                raise ToolError("La cuota %d no es de «%s»." % (id_cuota, actual["descripcion"]))
            nuevos = {"numero_cuota": numero_cuota, "fecha_vencimiento": vence, "monto": monto}
            cambios = {k: v for k, v in nuevos.items() if v is not None and str(v) != str(cuota[k])}
            if not cambios:
                raise ToolError("No indicaste ningún cambio para la cuota.")
            cuerpo = {"id_financiamiento": actual["id_financiamiento"],
                      **{k: cambios.get(k, cuota[k]) for k in nuevos}}
            texto = "Editar la cuota %d de «%s»: %s" % (
                cuota["numero_cuota"], actual["descripcion"],
                "; ".join("%s de %s a %s" % (k, cuota[k], v) for k, v in cambios.items()),
            )
            pagada = cuota["pagada"]
        if not confirmar:
            return vista_previa(
                texto,
                advertencia="Esta cuota ya está pagada: el cambio no modifica el pago registrado." if pagada else None,
            )
        if id_cuota is None:
            guardada = await api.crear("/cuotas-financiamiento", cuerpo)
        else:
            guardada = await api.pedir("PUT", "/cuotas-financiamiento/%d" % id_cuota, cuerpo=cuerpo)
        return hecho("cuota_guardada", texto, id_cuota=guardada["id_cuota_financiamiento"])

    @mcp.tool(annotations=CREA)
    async def pagar_cuota(
        financiamiento: Financiamiento,
        numero_cuota: Annotated[Optional[int], Field(description="Si se omite, la próxima pendiente.")] = None,
        cuenta_origen: Annotated[
            Optional[str],
            Field(description="Cuenta de la que sale el pago: genera además el pago a la tarjeta (nombre o id)."),
        ] = None,
        subcuenta_origen: Annotated[Optional[str], Field(description="Subcuenta de esa cuenta, si el pago sale de una.")] = None,
        id_transaccion_pago: Annotated[
            Optional[int], Field(description="Si el pago ya estaba registrado, su id: solo se vincula a la cuota.")
        ] = None,
        solo_marcar: Annotated[
            bool, Field(description="true: marca la cuota como pagada sin registrar ni vincular ningún movimiento.")
        ] = False,
        tarjeta: Annotated[
            Optional[str], Field(description="Tarjeta que se paga. Solo si el financiamiento no tiene compra de origen.")
        ] = None,
        monto: Annotated[Optional[float], Field(gt=0, description="Si se omite, el de la cuota.")] = None,
        fecha_pago: Dia = None,
        confirmar: Confirmar = False,
    ):
        """Paga una cuota de un financiamiento y la marca como pagada. Indica exactamente una forma: `cuenta_origen`
        (genera el pago a la tarjeta; no lo registres además con `pagar_tarjeta`), `id_transaccion_pago` (vincula uno
        ya registrado) o `solo_marcar`. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        if sum((bool(cuenta_origen), id_transaccion_pago is not None, solo_marcar)) != 1:
            raise ToolError("Indica exactamente una forma de pago: cuenta_origen, id_transaccion_pago o solo_marcar.")
        if subcuenta_origen and not cuenta_origen:
            raise ToolError("Para pagar desde una subcuenta indica también cuenta_origen.")
        actual = await financiamiento_por(financiamiento)
        if numero_cuota is None:
            cuota = next((c for c in actual["cuotas"] if c["es_proxima"]), None)
            if cuota is None:
                raise ToolError("«%s» no tiene cuotas pendientes." % actual["descripcion"])
        else:
            cuota = next((c for c in actual["cuotas"] if c["numero_cuota"] == numero_cuota), None)
            if cuota is None:
                raise ToolError("«%s» no tiene la cuota %d." % (actual["descripcion"], numero_cuota))
        if cuota["pagada"]:
            raise ToolError("La cuota %d ya está pagada (el %s)." % (cuota["numero_cuota"], cuota["fecha_pago"]))
        dia = fecha_valida(fecha_pago, "fecha_pago") or fecha_de_hoy(config)
        importe = monto if monto is not None else cuota["monto"]
        cuerpo = {"fecha_pago": dia, "monto": monto, "id_transaccion_pago": id_transaccion_pago}
        texto = "Pagar la cuota %d de %d de «%s» por %s el %s (vence el %s)" % (
            cuota["numero_cuota"], actual["numero_cuotas"], actual["descripcion"], dolares(importe), dia,
            cuota["fecha_vencimiento"],
        )
        if cuenta_origen:
            cuentas, _, _ = await catalogos(api)
            origen = cuenta_por(cuenta_origen, cuentas, "las cuentas de origen", excluir_tipos=(TARJETA,))
            sub = subcuenta_por(subcuenta_origen, origen) if subcuenta_origen else None
            libre = float((sub or {}).get("saldo") or 0) if sub else float(origen.get("sin_asignar") or 0)
            if importe > libre + 0.005:
                donde = "la subcuenta «%s»" % sub["nombre"] if sub else "lo sin asignar de «%s»" % origen["nombre"]
                raise ToolError("En %s solo hay %s." % (donde, dolares(max(libre, 0))))
            destino = cuenta_por(tarjeta, cuentas, "las tarjetas", tipos=(TARJETA,)) if tarjeta else None
            if destino is None and not actual.get("tarjeta"):
                raise ToolError("Este financiamiento no tiene compra de origen: indica la tarjeta que se paga.")
            cuerpo.update(id_cuenta_origen=origen["id_cuenta"], id_subcuenta_origen=sub and sub["id_subcuenta"],
                          id_tarjeta=destino and destino["id_cuenta"])
            texto += ": genera el pago a la tarjeta «%s» desde «%s»%s" % (
                destino["nombre"] if destino else actual["tarjeta"], origen["nombre"],
                " (subcuenta «%s»)" % sub["nombre"] if sub else "",
            )
        elif id_transaccion_pago is not None:
            pago = await api.leer("/movimientos-detalle/%d" % id_transaccion_pago)
            texto += ": se vincula al movimiento %d («%s», %s) sin crear otro" % (
                id_transaccion_pago, pago.get("descripcion") or "sin descripción", dolares(pago["monto"])
            )
        else:
            texto += ": solo se marca como pagada, SIN registrar ningún movimiento de dinero"
        if monto is not None and abs(monto - cuota["monto"]) > 0.005:
            texto += ". La cuota quedará con el monto pagado (%s en vez de %s)" % (dolares(monto), dolares(cuota["monto"]))
        if not confirmar:
            return vista_previa(texto)
        await api.crear("/cuotas-financiamiento/%d/pagar" % cuota["id_cuota_financiamiento"], cuerpo)
        return hecho("cuota_pagada", texto, id_cuota=cuota["id_cuota_financiamiento"])

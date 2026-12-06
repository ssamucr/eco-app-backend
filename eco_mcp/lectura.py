"""Herramientas de solo lectura: consultan la API tal cual; los calculos los hace el servidor de Eco."""

from datetime import date
from typing import Annotated, Optional

from fastmcp.exceptions import ToolError
from pydantic import Field

from .nombres import elegir

SOLO_LECTURA = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}

Fecha = Annotated[Optional[str], Field(description="Fecha en formato AAAA-MM-DD.")]
Limite = Annotated[int, Field(ge=1, le=200, description="Cuántos traer (máx. 200).")]
Pagina = Annotated[int, Field(ge=0, description="Página, empezando en 0.")]

# Al filtrar el historial por subcuenta se recorre por paginas; este tope evita una consulta sin fin.
MAX_PAGINAS_HISTORIAL = 50


def fecha_valida(valor, etiqueta):
    if valor is None:
        return None
    try:
        return date.fromisoformat(valor).isoformat()
    except ValueError:
        raise ToolError("%s debe tener el formato AAAA-MM-DD (por ejemplo 2026-11-05)." % etiqueta)


def registrar(mcp, api):
    async def _con_detalle(ruta, clave):
        return [await api.leer("%s/%d" % (ruta, x[clave])) for x in await api.leer(ruta)]

    @mcp.tool(annotations=SOLO_LECTURA)
    async def resumen(
        id_ciclo: Annotated[
            Optional[int],
            Field(description="Para ver un ciclo anterior (id de `ciclos` o `id_anterior` del propio resumen)."),
        ] = None,
    ):
        """Panorama general de las finanzas del ciclo actual o del que se pida: ingresos y gastos del periodo (con
        variación frente al anterior), ahorro, deuda de tarjetas, patrimonio neto, saldos por cuenta, gastos por
        categoría, actividad reciente, lo que te deben o debes y las reposiciones pendientes."""
        return await api.leer("/resumen", id_ciclo=id_ciclo)

    @mcp.tool(annotations=SOLO_LECTURA)
    async def cuentas():
        """Cuentas de ahorro/corriente/efectivo con sus subcuentas (saldo, meta y lo que queda sin asignar) y tarjetas
        de crédito (deuda, límite, disponible y % de uso). Trae los ids de cuentas y subcuentas."""
        return await api.leer("/cuentas-detalle")

    @mcp.tool(annotations=SOLO_LECTURA)
    async def movimientos(
        desde: Fecha = None,
        hasta: Fecha = None,
        categoria: Annotated[Optional[str], Field(description="Nombre de la categoría para filtrar.")] = None,
        limite: Limite = 30,
        pagina: Pagina = 0,
        id_transaccion: Annotated[
            Optional[int],
            Field(description="Para ver un solo movimiento con sus movimientos de subcuenta vinculados."),
        ] = None,
    ):
        """Movimientos de dinero (ingresos, gastos, transferencias y pagos de tarjeta) del más reciente al más
        antiguo, con cuentas y categoría ya resueltas. Se filtran por fechas y categoría. Devuelve también el total.
        El historial interno de las subcuentas está en `movimientos_subcuenta`."""
        if id_transaccion is not None:
            return await api.leer("/movimientos-detalle/%d" % id_transaccion)
        id_categoria = None
        if categoria:
            lista = await api.leer("/categorias")
            id_categoria = elegir(categoria, [(c["id_categoria"], c["nombre"]) for c in lista], "las categorías")
        return await api.leer(
            "/movimientos-detalle",
            desde=fecha_valida(desde, "desde"), hasta=fecha_valida(hasta, "hasta"),
            id_categoria=id_categoria, limite=limite, pagina=pagina,
        )

    @mcp.tool(annotations=SOLO_LECTURA)
    async def movimientos_subcuenta(
        desde: Fecha = None,
        hasta: Fecha = None,
        subcuenta: Annotated[
            Optional[str], Field(description="Solo los que entran o salen de esta subcuenta (nombre o id).")
        ] = None,
        limite: Limite = 30,
        pagina: Pagina = 0,
    ):
        """Historial de movimientos de subcuentas (asignaciones, gastos, traspasos y reposiciones), del más reciente al
        más antiguo, con el movimiento de dinero al que está vinculado cada uno, si lo hay."""
        filtro = {"desde": fecha_valida(desde, "desde"), "hasta": fecha_valida(hasta, "hasta")}
        if not subcuenta:
            return await api.leer("/movimientos-subcuenta-detalle", **filtro, limite=limite, pagina=pagina)
        datos = await api.leer("/movimientos-opciones")
        todas = [(s["id_subcuenta"], "%s (%s)" % (s["nombre"], c["nombre"]), s["nombre"])
                 for c in datos["cuentas"] for s in c["subcuentas"]]
        nombres = [t[2] for t in todas]
        # Se busca por el nombre solo; si se repite en dos cuentas, hay que elegir por «nombre (cuenta)» o id.
        candidatas = [(i, corto if nombres.count(corto) == 1 else largo) for i, largo, corto in todas]
        id_sub = elegir(subcuenta, candidatas, "las subcuentas")
        coinciden, numero = [], 0
        while numero < MAX_PAGINAS_HISTORIAL:
            lote = await api.leer("/movimientos-subcuenta-detalle", **filtro, limite=200, pagina=numero)
            coinciden += [m for m in lote["movimientos"]
                          if id_sub in (m["id_subcuenta_origen"], m["id_subcuenta_destino"])]
            numero += 1
            if numero * 200 >= lote["total"]:
                break
        return {"total": len(coinciden), "movimientos": coinciden[pagina * limite:(pagina + 1) * limite]}

    @mcp.tool(annotations=SOLO_LECTURA)
    async def analitica(
        id_ciclo: Annotated[Optional[int], Field(description="Id de un ciclo (de la herramienta `ciclos`). Si se omite, el actual.")] = None,
        ciclos: Annotated[int, Field(ge=1, le=24, description="Cuántos ciclos anteriores comparar.")] = 6,
    ):
        """Análisis de un ciclo: historial de ciclos, promedios, tasa de ahorro, cobertura de días con tu ahorro, gastos
        por categoría y cuenta, gasto hormiga, metas con fecha estimada y hallazgos explicados. Todo calculado en el
        servidor. Para obtenerlo como archivo usa `exportar_analitica`."""
        return await api.leer("/analitica", id_ciclo=id_ciclo, ciclos=ciclos)

    @mcp.tool(annotations=SOLO_LECTURA)
    async def ciclos(
        limite: Annotated[int, Field(ge=1, le=200)] = 12,
        configuracion: Annotated[
            Optional[str], Field(description="Otra configuración de ciclos (nombre o id). Por defecto, la principal.")
        ] = None,
    ):
        """Configuraciones de ciclos de pago y los ciclos (inicio, fin, ajustado, actual) de la principal o la que se
        pida, del más reciente al más antiguo. Incluye ciclos futuros ya generados. Sirve para conocer los ids que usan
        `resumen`, `analitica` y `ajustar_ciclo`."""
        configuraciones = await api.leer("/ciclos-config")
        id_config = None
        if configuracion:
            id_config = elegir(configuracion, [(c["id_ciclo_config"], c["nombre"]) for c in configuraciones],
                               "las configuraciones de ciclos")
        datos = await api.leer("/ciclos", id_ciclo_config=id_config, limite=limite)
        return {"configuraciones": configuraciones, **datos}

    @mcp.tool(annotations=SOLO_LECTURA)
    async def obligaciones(
        id_obligacion: Annotated[
            Optional[int], Field(description="Para ver una sola con su origen y todos sus pagos.")
        ] = None,
        incluir_liquidadas: Annotated[
            bool, Field(description="true agrega la lista de las ya liquidadas (es larga: todo el historial).")
        ] = False,
    ):
        """Obligaciones pendientes: lo que te deben, lo que debes y las reposiciones, con monto, pendiente y concepto.
        Por defecto no trae las ya liquidadas (solo cuántas son); pídelas con incluir_liquidadas=true. Trae los ids que
        usa `liquidar_obligaciones`."""
        if id_obligacion is not None:
            return await api.leer("/obligaciones-detalle/%d" % id_obligacion)
        datos = await api.leer("/obligaciones-detalle")
        if incluir_liquidadas:
            return datos
        liquidadas = datos.pop("liquidadas")
        return {**datos, "liquidadas_total": len(liquidadas),
                "nota": "Las liquidadas no se incluyen; usa incluir_liquidadas=true para verlas."}

    @mcp.tool(annotations=SOLO_LECTURA)
    async def planes_recurrentes():
        """Planes recurrentes (por ejemplo el reparto del sueldo) con todos sus destinos: cuenta, subcuenta, monto o
        porcentaje, si están activos y sus ids. Para saber cuánto recibiría cada uno al ejecutarlo, usa la vista
        previa de `ejecutar_plan`."""
        return await _con_detalle("/planes-detalle", "id_plan")

    @mcp.tool(annotations=SOLO_LECTURA)
    async def financiamientos():
        """Compras a cuotas con todas sus cuotas: monto, vencimiento, si están pagadas, cuál es la próxima y sus ids.
        Responde siempre con `total` y la lista `financiamientos`; si no hay ninguno, `total` es 0 y trae un aviso."""
        lista = await _con_detalle("/financiamientos-detalle", "id_financiamiento")
        respuesta = {"total": len(lista), "financiamientos": lista}
        if not lista:
            respuesta["aviso"] = "No hay financiamientos registrados."
        return respuesta

    @mcp.tool(annotations=SOLO_LECTURA)
    async def catalogos():
        """Cuentas (con subcuentas), categorías (con descripción y cuántos movimientos tienen) y personas (con lo que
        deben y se les debe). Sirve para identificar nombres e ids."""
        datos = await api.leer("/movimientos-opciones")
        return {
            "cuentas": datos["cuentas"],
            "categorias": await api.leer("/categorias-detalle"),
            "personas": (await api.leer("/personas-detalle"))["personas"],
        }

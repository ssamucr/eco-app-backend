"""Prueba de humo del MCP contra un servidor LOCAL (copia desechable de la base, nunca produccion).

    ECO_MCP_SIN_AUTENTICACION=1 ECO_AUTH_DESACTIVADA=1 ECO_MCP_URL_PUBLICA=http://localhost:8000 \
        uvicorn eco_mcp.asgi:app --port 8000
    python -m eco_mcp.pruebas.probar_local

Ejercita todas las herramientas, borra por la API todo lo que crea y comprueba que la copia quedo como estaba
(movimientos, saldos, obligaciones, planes, financiamientos y ciclos).
"""

import asyncio
import json
import sys
import urllib.error
import urllib.request

from fastmcp import Client
from fastmcp.exceptions import ToolError

from datetime import datetime, timedelta, timezone

from eco_mcp.exportar import Almacen
from fechas import fecha_hoy

BASE = "http://localhost:8000"
# Para las llamadas directas: en Windows `localhost` prueba primero IPv6 y cada peticion perderia ~2 s.
API = "http://127.0.0.1:8000"
FECHA = "2026-01-02"
fallos = []

LECTURA = ["resumen", "cuentas", "movimientos", "movimientos_subcuenta", "analitica", "exportar_analitica", "ciclos",
           "obligaciones", "planes_recurrentes", "financiamientos", "catalogos"]
CREAN = ["registrar_gasto", "registrar_ingreso", "registrar_transferencia", "pagar_tarjeta", "mover_subcuentas",
         "crear_subcuenta", "crear_obligacion", "liquidar_obligaciones", "ejecutar_plan", "pagar_cuota"]
EDITAN = ["guardar_plan", "guardar_financiamiento", "guardar_cuota", "guardar_config_ciclos", "ajustar_ciclo"]


def comprobar(condicion, mensaje):
    print(("  ok   " if condicion else "  FALLA ") + mensaje)
    if not condicion:
        fallos.append(mensaje)


def api(metodo, ruta, cuerpo=None):
    peticion = urllib.request.Request(
        API + ruta, method=metodo, data=None if cuerpo is None else json.dumps(cuerpo).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(peticion, timeout=60) as r:
        return json.load(r)


def datos(resultado):
    if resultado.structured_content is not None:
        contenido = resultado.structured_content
        return contenido["result"] if set(contenido) == {"result"} else contenido
    return json.loads(resultado.content[0].text) if resultado.content else None


def todas_las_paginas(ruta, clave):
    ids, pagina = [], 0
    while True:
        lote = api("GET", "%s?limite=200&pagina=%d" % (ruta, pagina))
        ids += [m[clave] for m in lote["movimientos"]]
        pagina += 1
        if pagina * 200 >= lote["total"]:
            return sorted(ids)


def ids_actuales():
    return {
        "liquidaciones": sorted(x["id_liquidacion"] for x in api("GET", "/liquidaciones")),
        "obligaciones": sorted(x["id_obligacion"] for x in api("GET", "/obligaciones")),
        "financiamientos": sorted(x["id_financiamiento"] for x in api("GET", "/financiamientos")),
        "planes": sorted(x["id_plan"] for x in api("GET", "/planes-detalle")),
        "configs": sorted(x["id_ciclo_config"] for x in api("GET", "/ciclos-config")),
        "transacciones": todas_las_paginas("/movimientos-detalle", "id_transaccion"),
        "mov_sub": todas_las_paginas("/movimientos-subcuenta-detalle", "id_movimiento_subcuenta"),
        "subcuentas": sorted(x["id_subcuenta"] for x in api("GET", "/subcuentas")),
    }


def estado():
    """Todo lo que las pruebas podrian dejar distinto."""
    foto = ids_actuales()
    foto["saldos"] = api("GET", "/cuentas-detalle")
    foto["planes_detalle"] = [api("GET", "/planes-detalle/%d" % i) for i in foto["planes"]]
    foto["financiamientos_detalle"] = [api("GET", "/financiamientos-detalle/%d" % i) for i in foto["financiamientos"]]
    foto["ciclos"] = {i: api("GET", "/ciclos?id_ciclo_config=%d&limite=200" % i) for i in foto["configs"]}
    return foto


def restaurar(antes):
    rutas = (("liquidaciones", "/liquidaciones/%d"), ("obligaciones", "/obligaciones/%d"),
             ("financiamientos", "/financiamientos/%d"), ("planes", "/plan-recurrente/%d"),
             ("configs", "/ciclos-config/%d"), ("transacciones", "/transacciones/%d"),
             ("mov_sub", "/movimientos-subcuenta/%d"), ("subcuentas", "/subcuentas/%d"))
    errores = {}
    for _ in range(6):  # algunos borrados solo se pueden despues de otros (saldos de subcuentas)
        ahora = ids_actuales()
        pendientes = 0
        for clave, ruta in rutas:
            for id_ in sorted(set(ahora[clave]) - set(antes[clave]), reverse=True):
                pendientes += 1
                try:
                    api("DELETE", ruta % id_)
                except urllib.error.HTTPError as e:  # puede haberse borrado en cascada o tocar en otra pasada
                    errores[ruta % id_] = "%d %s" % (e.code, e.read().decode(errors="replace")[:200])
        if not pendientes:
            return
    print("  (aviso) no se pudo borrar todo:", errores)


class Probador:
    def __init__(self, cliente):
        self.cliente = cliente

    async def __call__(self, herramienta, /, **argumentos):
        return datos(await self.cliente.call_tool(herramienta, argumentos))

    async def rechaza(self, mensaje, herramienta, fragmento="", /, **argumentos):
        try:
            await self.cliente.call_tool(herramienta, argumentos)
        except ToolError as e:
            comprobar(fragmento.lower() in str(e).lower(), mensaje + ("" if fragmento.lower() in str(e).lower() else " -> %s" % e))
        else:
            comprobar(False, mensaje + " (no lo rechazo)")

    async def dos_pasos(self, mensaje, herramienta, /, **argumentos):
        """Vista previa (sin cambios en la base) y despues confirmacion."""
        antes = estado()
        vista = await self(herramienta, **argumentos)
        comprobar(vista["estado"] == "vista_previa" and estado() == antes, mensaje + ": vista previa no cambia nada")
        resultado = await self(herramienta, **argumentos, confirmar=True)
        comprobar(resultado["estado"] == "registrado", mensaje + ": guardado")
        return vista, resultado


def cuentas_ahorro():
    return api("GET", "/cuentas-detalle")["ahorro"]["cuentas"]


def cuenta(nombre):
    return next(c for c in cuentas_ahorro() if c["nombre"] == nombre)


def saldo_sub(nombre_cuenta, nombre_sub):
    return next(s["saldo"] for s in cuenta(nombre_cuenta)["subcuentas"] if s["nombre"] == nombre_sub)


def casi(a, b):
    return abs(a - b) < 0.001


def preparar():
    """Dos cuentas con al menos dos subcuentas cada una, con saldo de prueba suficiente en la primera."""
    con_subs = [c for c in cuentas_ahorro() if len(c["subcuentas"]) >= 2]
    if len(con_subs) < 2:
        sys.exit("La copia local necesita dos cuentas con al menos dos subcuentas.")
    a, b = con_subs[0], con_subs[1]
    a1, a2 = a["subcuentas"][0], a["subcuentas"][1]
    api("POST", "/transacciones", {
        "fecha": FECHA, "tipo": "INGRESO", "monto": 10, "id_cuenta_destino": a["id_cuenta"], "descripcion": "prueba fondo",
        "movimientos_subcuenta": [
            {"tipo": "ASIGNACION", "monto": 2, "id_subcuenta_destino": a1["id_subcuenta"]},
            {"tipo": "ASIGNACION", "monto": 2, "id_subcuenta_destino": a2["id_subcuenta"]},
        ],
    })
    return a["nombre"], a1["nombre"], a2["nombre"], b["nombre"], b["subcuentas"][0]["nombre"], b["subcuentas"][1]["nombre"]


async def probar_movimientos(t, a, a1, a2, b, b1, b2, tarjeta, persona):
    print("Movimientos con reparto entre subcuentas")
    s1, s2 = saldo_sub(a, a1), saldo_sub(a, a2)
    _, r = await t.dos_pasos("gasto repartido en dos subcuentas", "registrar_gasto", cuenta=a, monto=0.05,
                             descripcion="prueba gasto", fecha=FECHA,
                             subcuentas_origen=[{"subcuenta": a1, "monto": 0.02}, {"subcuenta": a2, "monto": 0.02}])
    comprobar(casi(saldo_sub(a, a1), s1 - 0.02) and casi(saldo_sub(a, a2), s2 - 0.02), "cada subcuenta bajo lo suyo")
    detalle = await t("movimientos", id_transaccion=r["id_transaccion"])
    comprobar(len(detalle["movimientos_subcuenta"]) == 2, "movimientos(id_transaccion) trae los dos vinculados")
    await t.rechaza("reparto mayor que el gasto rechazado", "registrar_gasto", "supera", cuenta=a, monto=0.01,
                    subcuentas_origen=[{"subcuenta": a1, "monto": 0.01}, {"subcuenta": a2, "monto": 0.01}])
    await t.rechaza("varias subcuentas sin monto rechazado", "registrar_gasto", "monto de cada una", cuenta=a, monto=1,
                    subcuentas_origen=[{"subcuenta": a1}, {"subcuenta": a2}])
    await t.rechaza("subcuenta repetida rechazada", "registrar_gasto", "repetida", cuenta=a, monto=1,
                    subcuentas_origen=[{"subcuenta": a1, "monto": 0.01}, {"subcuenta": a1, "monto": 0.01}])
    await t.rechaza("mas de lo que tiene la subcuenta rechazado en la vista previa", "registrar_gasto", "solo tiene",
                    cuenta=a, monto=99999, subcuentas_origen=[{"subcuenta": a1}])
    await t.rechaza("sin saldo libre suficiente rechazado en la vista previa", "registrar_gasto", "sin asignar",
                    cuenta=a, monto=999999)

    s1, s2, libre = saldo_sub(a, a1), saldo_sub(a, a2), cuenta(a)["sin_asignar"]
    await t.dos_pasos("ingreso repartido en dos subcuentas", "registrar_ingreso", cuenta=a, monto=0.10,
                      descripcion="prueba ingreso", fecha=FECHA,
                      subcuentas_destino=[{"subcuenta": a1, "monto": 0.03}, {"subcuenta": a2, "monto": 0.04}])
    comprobar(casi(saldo_sub(a, a1), s1 + 0.03) and casi(saldo_sub(a, a2), s2 + 0.04)
              and casi(cuenta(a)["sin_asignar"], libre + 0.03), "el resto del ingreso queda sin asignar")
    await t.rechaza("ingreso identico no se duplica", "registrar_ingreso", "idéntico", cuenta=a, monto=0.10,
                    descripcion="prueba ingreso", fecha=FECHA, confirmar=True)

    s1, d1, d2 = saldo_sub(a, a1), saldo_sub(b, b1), saldo_sub(b, b2)
    await t.dos_pasos("transferencia de una subcuenta a dos del destino", "registrar_transferencia", cuenta_origen=a,
                      cuenta_destino=b, monto=0.06, descripcion="prueba transf", fecha=FECHA,
                      subcuentas_origen=[{"subcuenta": a1}],
                      subcuentas_destino=[{"subcuenta": b1, "monto": 0.02}, {"subcuenta": b2, "monto": 0.04}])
    comprobar(casi(saldo_sub(a, a1), s1 - 0.06) and casi(saldo_sub(b, b1), d1 + 0.02)
              and casi(saldo_sub(b, b2), d2 + 0.04), "origen y destinos cuadran")
    await t.rechaza("transferencia a tarjeta rechazada (usa pagar_tarjeta)", "registrar_transferencia", "pagar_tarjeta",
                    cuenta_origen=a, cuenta_destino=tarjeta, monto=0.01)
    await t.rechaza("transferencia a la misma cuenta rechazada", "registrar_transferencia", "distintas",
                    cuenta_origen=a, cuenta_destino=a, monto=0.01)

    await t.dos_pasos("pago de tarjeta desde subcuenta", "pagar_tarjeta", tarjeta=tarjeta, cuenta_origen=a,
                      monto=0.01, fecha=FECHA, descripcion="prueba pago", subcuentas_origen=[{"subcuenta": a2}])

    print("Obligaciones que nacen de un gasto")
    antes = set(ids_actuales()["obligaciones"])

    def nueva_obligacion():
        nuevas = set(ids_actuales()["obligaciones"]) - antes
        comprobar(len(nuevas) == 1, "se creo exactamente una obligacion")
        id_ = nuevas.pop()
        antes.add(id_)
        return api("GET", "/obligaciones-detalle/%d" % id_)

    _, r = await t.dos_pasos("gasto con reposicion en tarjeta", "registrar_gasto", cuenta=tarjeta, monto=0.30,
                             descripcion="prueba reposicion", fecha=FECHA, obligacion={"tipo": "REPOSICION"})
    o = nueva_obligacion()
    comprobar(o["tipo"] == "REPOSICION" and o["cuenta_destino"] == tarjeta and casi(o["monto"], 0.30)
              and o["id_transaccion_origen"] == r["id_transaccion"], "reposicion hacia la tarjeta, ligada al gasto")
    id_repo = o["id_obligacion"]

    _, r = await t.dos_pasos("gasto con parte por cobrar", "registrar_gasto", cuenta=a, monto=0.20,
                             descripcion="prueba cena", fecha=FECHA,
                             obligacion={"tipo": "POR_COBRAR", "persona": persona, "monto": 0.08,
                                         "cuenta_de_liquidacion": a, "concepto": "prueba mitad"})
    o = nueva_obligacion()
    comprobar(o["tipo"] == "POR_COBRAR" and casi(o["monto"], 0.08) and o["id_transaccion_origen"] == r["id_transaccion"],
              "por cobrar por parte del gasto, ligada a el")
    cobro1 = o["id_obligacion"]

    await t.dos_pasos("gasto con algo por pagar", "registrar_gasto", cuenta=tarjeta, monto=0.11,
                      descripcion="prueba prestado", fecha=FECHA,
                      obligacion={"tipo": "POR_PAGAR", "persona": persona, "cuenta_de_liquidacion": a})
    comprobar(nueva_obligacion()["tipo"] == "POR_PAGAR", "por pagar creada")
    await t.rechaza("obligacion por cobrar sin persona rechazada", "registrar_gasto", "persona", cuenta=tarjeta,
                    monto=1, obligacion={"tipo": "POR_COBRAR", "cuenta_de_liquidacion": a})
    await t.rechaza("reposicion sin cuenta en gasto sin tarjeta rechazada", "registrar_gasto", "cuenta_de_liquidacion",
                    cuenta=a, monto=0.01, obligacion={"tipo": "REPOSICION"})

    print("Obligaciones sueltas y liquidaciones")
    _, r = await t.dos_pasos("obligacion suelta", "crear_obligacion", tipo="POR_COBRAR", persona=persona, monto=0.05,
                             concepto="prueba suelta", cuenta_de_liquidacion=a, fecha=FECHA)
    cobro2 = r["id_obligacion"]
    await t.rechaza("liquidar de mas rechazado", "liquidar_obligaciones", "pendientes",
                    ids_obligacion=[cobro2], monto=9, cuenta=a)
    await t.rechaza("pago parcial con varias rechazado", "liquidar_obligaciones", "una obligación",
                    ids_obligacion=[cobro1, cobro2], monto=0.01, cuenta=a)
    await t.rechaza("mezclar por cobrar y reposicion rechazado", "liquidar_obligaciones", "mezcles",
                    ids_obligacion=[cobro1, id_repo], cuenta=a)
    await t.rechaza("obligacion inexistente rechazada", "liquidar_obligaciones", "no existe",
                    ids_obligacion=[99999999], cuenta=a)
    await t.dos_pasos("pago parcial de una", "liquidar_obligaciones", ids_obligacion=[cobro2], monto=0.02,
                      cuenta=a, fecha=FECHA)
    await t.rechaza("el mismo pago parcial no se repite", "liquidar_obligaciones", "no lo repetí",
                    ids_obligacion=[cobro2], monto=0.02, cuenta=a, fecha=FECHA, confirmar=True)
    _, r = await t.dos_pasos("liquidar dos a la vez", "liquidar_obligaciones", ids_obligacion=[cobro1, cobro2],
                             cuenta=a, fecha=FECHA)
    comprobar(r["obligaciones"] == 2 and casi(r["total"], 0.11), "lote: 2 obligaciones por lo pendiente (0.11)")
    pendientes = await t("obligaciones")
    comprobar("liquidadas" not in pendientes and pendientes["liquidadas_total"] >= 2
              and not {cobro1, cobro2} & {x["id_obligacion"] for k in ("te_deben", "debes", "reposiciones") for x in pendientes[k]},
              "obligaciones por defecto no trae las liquidadas, solo cuantas son")
    todas = await t("obligaciones", incluir_liquidadas=True)
    comprobar({cobro1, cobro2} <= {x["id_obligacion"] for x in todas["liquidadas"]}, "ambas quedan liquidadas")
    una = await t("obligaciones", id_obligacion=cobro2)
    comprobar(len(una["liquidaciones"]) == 2, "obligaciones(id) trae sus pagos")
    await t.rechaza("ya liquidada rechazada", "liquidar_obligaciones", "ya está liquidada",
                    ids_obligacion=[cobro1], cuenta=a)


async def probar_crear_subcuenta(t, a, b, tarjeta):
    print("Crear subcuenta")
    libre = cuenta(a)["sin_asignar"]
    n_antes = len(cuenta(a)["subcuentas"])
    vista, r = await t.dos_pasos("subcuenta con monto, meta y descripcion", "crear_subcuenta", cuenta=a,
                                 nombre="Prueba MCP", monto_inicial=0.04, saldo_meta=5, descripcion="solo prueba")
    nueva = next(s for s in cuenta(a)["subcuentas"] if s["nombre"] == "Prueba MCP")
    comprobar(len(cuenta(a)["subcuentas"]) == n_antes + 1 and r["id_subcuenta"] == nueva["id_subcuenta"]
              and r["id_cuenta"] == cuenta(a)["id_cuenta"], "queda asociada a la cuenta pedida")
    comprobar(casi(nueva["saldo"], 0.04) and casi(cuenta(a)["sin_asignar"], libre - 0.04), "el monto sale de lo sin asignar")
    comprobar(nueva["saldo_meta"] == 5 and nueva["descripcion"] == "solo prueba", "guarda la meta y la descripcion")
    historial = await t("movimientos_subcuenta", subcuenta="Prueba MCP", limite=5)
    comprobar(historial["total"] == 1, "deja la asignacion inicial en el historial")
    await t.dos_pasos("subcuenta vacia", "crear_subcuenta", cuenta=b, nombre="Prueba MCP vacia")
    vacia = next(s for s in cuenta(b)["subcuentas"] if s["nombre"] == "Prueba MCP vacia")
    comprobar(casi(vacia["saldo"], 0), "sin monto empieza en cero")
    await t.rechaza("nombre repetido en la cuenta rechazado", "crear_subcuenta", "ya tiene una subcuenta", cuenta=a,
                    nombre="  prueba mcp ")
    await t.rechaza("monto mayor a lo sin asignar rechazado", "crear_subcuenta", "sin asignar", cuenta=a,
                    nombre="Prueba grande", monto_inicial=999999)
    await t.rechaza("nombre vacio rechazado", "crear_subcuenta", "", cuenta=a, nombre="   ")
    await t.rechaza("tarjeta no admite subcuentas", "crear_subcuenta", "", cuenta=tarjeta, nombre="Prueba tarjeta")
    await t.rechaza("cuenta inexistente rechazada", "crear_subcuenta", "Opciones", cuenta="no existe xyz", nombre="x")
    await t.rechaza("monto negativo rechazado", "crear_subcuenta", "", cuenta=a, nombre="Prueba neg", monto_inicial=-1)


async def probar_subcuentas(t, a, a1, a2, tarjeta):
    print("Movimientos de subcuenta")
    s1, s2, libre = saldo_sub(a, a1), saldo_sub(a, a2), cuenta(a)["sin_asignar"]
    await t.dos_pasos("asignacion", "mover_subcuentas", cuenta=a, subcuenta_destino=a1, monto=0.05, fecha=FECHA,
                      descripcion="prueba asigna")
    await t.dos_pasos("traspaso entre subcuentas", "mover_subcuentas", cuenta=a, tipo="TRANSFERENCIA",
                      subcuenta_origen=a1, subcuenta_destino=a2, monto=0.03, fecha=FECHA)
    await t.dos_pasos("descuento de subcuenta", "mover_subcuentas", cuenta=a, tipo="GASTO", subcuenta_origen=a2,
                      monto=0.02, fecha=FECHA)
    await t.dos_pasos("reposicion de subcuenta", "mover_subcuentas", cuenta=a, tipo="REPOSICION", subcuenta_destino=a2,
                      monto=0.01, fecha=FECHA)
    comprobar(casi(saldo_sub(a, a1), s1 + 0.02) and casi(saldo_sub(a, a2), s2 + 0.02)
              and casi(cuenta(a)["sin_asignar"], libre - 0.04), "saldos tras los cuatro movimientos")
    await t.rechaza("asignacion identica no se duplica", "mover_subcuentas", "idéntico", cuenta=a,
                    subcuenta_destino=a1, monto=0.05, fecha=FECHA, descripcion="prueba asigna", confirmar=True)
    await t.rechaza("asignar de mas rechazado", "mover_subcuentas", "sin asignar", cuenta=a, subcuenta_destino=a1,
                    monto=999999)
    await t.rechaza("traspaso sin origen rechazado", "mover_subcuentas", "subcuenta_origen", cuenta=a,
                    tipo="TRANSFERENCIA", subcuenta_destino=a1, monto=0.01)
    await t.rechaza("gasto con destino rechazado", "mover_subcuentas", "no lleva", cuenta=a, tipo="GASTO",
                    subcuenta_origen=a1, subcuenta_destino=a2, monto=0.01)
    await t.rechaza("tarjeta sin subcuentas", "mover_subcuentas", "", cuenta=tarjeta, subcuenta_destino=a1, monto=0.01)
    historial = await t("movimientos_subcuenta", subcuenta=a2, desde=FECHA, hasta=FECHA, limite=200)
    ids_a2 = next(s["id_subcuenta"] for s in cuenta(a)["subcuentas"] if s["nombre"] == a2)
    comprobar(historial["total"] >= 3 and all(
        ids_a2 in (m["id_subcuenta_origen"], m["id_subcuenta_destino"]) for m in historial["movimientos"]),
        "historial filtrado por subcuenta")
    general = await t("movimientos_subcuenta", limite=5)
    comprobar(len(general["movimientos"]) == 5 and general["total"] > 5, "historial general paginado")


async def probar_planes(t, a, a1, a2, b, b1, tarjeta):
    print("Planes recurrentes")
    _, r = await t.dos_pasos("crear plan", "guardar_plan", nombre="Prueba MCP", destinos_nuevos=[
        {"cuenta": b, "subcuenta": b1, "monto": 0.03}, {"cuenta": a, "subcuenta": a2, "porcentaje": 10},
        {"cuenta": tarjeta, "monto": 0.02}])
    id_plan = r["id_plan"]

    def plan():
        return api("GET", "/planes-detalle/%d" % id_plan)

    comprobar(plan()["destinos_activos"] == 3, "el plan nuevo tiene 3 destinos")
    listado = await t("planes_recurrentes")
    comprobar(all("destinos" in p for p in listado) and any(p["id_plan"] == id_plan for p in listado),
              "planes_recurrentes trae los destinos")
    await t.rechaza("porcentajes de mas de 100 rechazados", "guardar_plan", "más de 100", plan=str(id_plan),
                    destinos_nuevos=[{"cuenta": b, "porcentaje": 95}])
    await t.rechaza("destino con monto y porcentaje rechazado", "guardar_plan", "solo uno", nombre="x",
                    destinos_nuevos=[{"cuenta": b, "monto": 1, "porcentaje": 1}])
    await t.rechaza("destino ajeno rechazado", "guardar_plan", "no es de este plan", plan=str(id_plan),
                    cambios_destinos=[{"id_destino": 99999999, "activo": False}])
    await t.rechaza("sin cambios rechazado", "guardar_plan", "ningún cambio", plan=str(id_plan))

    d = {x["subcuenta"] or x["cuenta"]: x for x in plan()["destinos"]}
    await t.dos_pasos("editar plan: cambiar monto y desactivar", "guardar_plan", plan="Prueba MCP",
                      descripcion="editado", cambios_destinos=[
                          {"id_destino": d[b1]["id_plan_recurrente_destino"], "monto": 0.04},
                          {"id_destino": d[tarjeta]["id_plan_recurrente_destino"], "activo": False}])
    actual = plan()
    e = {x["subcuenta"] or x["cuenta"]: x for x in actual["destinos"]}
    comprobar(len(actual["destinos"]) == 3 and casi(e[b1]["monto"], 0.04) and e[tarjeta]["activo"] is False
              and e[a2]["id_plan_recurrente_destino"] == d[a2]["id_plan_recurrente_destino"]
              and actual["descripcion"] == "editado", "no se perdio ningun destino y quedaron los cambios")
    await t.dos_pasos("reactivar destino", "guardar_plan", plan=str(id_plan), cambios_destinos=[
        {"id_destino": e[tarjeta]["id_plan_recurrente_destino"], "activo": True}])
    comprobar(plan()["destinos_activos"] == 3, "destino reactivado")

    await t.rechaza("ejecutar sin base con porcentajes rechazado", "ejecutar_plan", "monto a distribuir",
                    plan="Prueba MCP", cuenta_origen=a)
    s_a2, s_b1 = saldo_sub(a, a2), saldo_sub(b, b1)
    vista, r = await t.dos_pasos("ejecutar plan", "ejecutar_plan", plan="Prueba MCP", cuenta_origen=a,
                                 monto_a_distribuir=0.50, fecha=FECHA)
    por_cuenta = {c["cuenta"]: c for c in vista["por_cuenta"]}
    comprobar(casi(por_cuenta[b]["total"], 0.04) and casi(por_cuenta[a]["total"], 0.05)
              and casi(por_cuenta[tarjeta]["total"], 0.02) and por_cuenta[a]["es_origen"]
              and por_cuenta[tarjeta]["es_tarjeta"], "la vista previa suma lo que recibe cada cuenta")
    comprobar(r["transacciones"] == 2 and r["movimientos_subcuenta"] == 2, "2 transferencias y 2 asignaciones")
    comprobar(casi(saldo_sub(a, a2), s_a2 + 0.05) and casi(saldo_sub(b, b1), s_b1 + 0.04), "subcuentas acreditadas")
    await t.rechaza("el mismo plan el mismo dia no se repite", "ejecutar_plan", "ya se ejecutó", plan="Prueba MCP",
                    cuenta_origen=a, monto_a_distribuir=0.50, fecha=FECHA, confirmar=True)
    v = await t("ejecutar_plan", plan="Prueba MCP", cuenta_origen=a, monto_a_distribuir=0.50, fecha=FECHA)
    comprobar("ya se ejecutó" in v.get("advertencia", ""), "la vista previa avisa que ya se ejecuto")

    for p in api("GET", "/planes-detalle"):
        if p["activo"] and p["id_plan"] != id_plan and p["destinos_activos"]:
            # La cuenta de origen necesita saldo libre para las asignaciones dentro de ella: se le da uno de prueba.
            elegida = cuentas_ahorro()[0]
            api("POST", "/transacciones", {"fecha": FECHA, "tipo": "INGRESO", "monto": 5000,
                                          "id_cuenta_destino": elegida["id_cuenta"], "descripcion": "prueba fondo plan"})
            origen = elegida["nombre"]
            antes = estado()
            v = await t("ejecutar_plan", plan=str(p["id_plan"]), cuenta_origen=origen, monto_a_distribuir=100,
                        fecha=FECHA)
            comprobar(estado() == antes and casi(sum(c["total"] for c in v["por_cuenta"]),
                                                 sum(x["monto"] for x in v["por_destino"])),
                      "plan real «%s»: solo se simula y los totales por cuenta cuadran" % p["nombre"])
            await t.rechaza("plan inexistente rechazado", "ejecutar_plan", "No encontré",
                            plan="plan que no existe", cuenta_origen=origen)


async def probar_financiamientos(t, a, a1, tarjeta):
    print("Financiamientos y cuotas")
    vista, r = await t.dos_pasos("crear financiamiento", "guardar_financiamiento", descripcion="Prueba MCP fin",
                                 fecha_inicio=FECHA, monto_total=0.10, numero_cuotas=3)
    comprobar(len(vista["cuotas_que_se_crearan"]) == 3, "la vista previa muestra el calendario")
    await t.rechaza("financiamiento identico no se duplica", "guardar_financiamiento", "ya existe",
                    descripcion="Prueba MCP fin", fecha_inicio=FECHA, monto_total=0.10, numero_cuotas=3, confirmar=True)
    await t.rechaza("crear incompleto rechazado", "guardar_financiamiento", "falta", descripcion="x")

    def fin():
        return api("GET", "/financiamientos-detalle/%d" % r["id_financiamiento"])

    comprobar(len(fin()["cuotas"]) == 3, "se crearon 3 cuotas")
    v, _ = await t.dos_pasos("editar financiamiento", "guardar_financiamiento", financiamiento="Prueba MCP fin",
                             tasa_interes=2, monto_total=0.13)
    comprobar("NO modifica las cuotas" in v.get("advertencia", ""), "avisa que las cuotas no cambian")
    comprobar(fin()["tasa_interes"] == 2 and fin()["descripcion"] == "Prueba MCP fin" and fin()["numero_cuotas"] == 3,
              "se conserva lo que no se cambio")
    await t.dos_pasos("agregar cuota", "guardar_cuota", financiamiento="Prueba MCP fin",
                      fecha_vencimiento="2026-05-02", monto=0.02)
    cuarta = next(c for c in fin()["cuotas"] if c["numero_cuota"] == 4)
    await t.dos_pasos("editar cuota", "guardar_cuota", financiamiento="Prueba MCP fin",
                      id_cuota=cuarta["id_cuota_financiamiento"], monto=0.03, fecha_vencimiento="2026-05-03")
    cuarta = next(c for c in fin()["cuotas"] if c["numero_cuota"] == 4)
    comprobar(casi(cuarta["monto"], 0.03) and cuarta["fecha_vencimiento"] == "2026-05-03", "cuota editada")
    listado = await t("financiamientos")
    comprobar(listado["total"] == len(listado["financiamientos"]) >= 1
              and any(len(f.get("cuotas", [])) == 4 for f in listado["financiamientos"]), "financiamientos trae las cuotas")

    await t.rechaza("pagar sin decir como rechazado", "pagar_cuota", "exactamente una", financiamiento="Prueba MCP fin")
    await t.rechaza("pagar sin tarjeta conocida rechazado", "pagar_cuota", "indica la tarjeta",
                    financiamiento="Prueba MCP fin", cuenta_origen=a)
    s1 = saldo_sub(a, a1)
    _, _ = await t.dos_pasos("pagar la proxima cuota generando el pago", "pagar_cuota", financiamiento="Prueba MCP fin",
                             cuenta_origen=a, subcuenta_origen=a1, tarjeta=tarjeta, fecha_pago=FECHA)
    primera = fin()["cuotas"][0]
    comprobar(primera["pagada"] and primera["id_transaccion_pago"] and casi(saldo_sub(a, a1), s1 - primera["monto"]),
              "cuota 1 pagada, con su pago y descontada de la subcuenta")
    await t.rechaza("cuota pagada no se paga dos veces", "pagar_cuota", "ya está pagada",
                    financiamiento="Prueba MCP fin", numero_cuota=1, solo_marcar=True)
    antes = len(ids_actuales()["transacciones"])
    await t.dos_pasos("solo marcar", "pagar_cuota", financiamiento="Prueba MCP fin", solo_marcar=True, fecha_pago=FECHA)
    comprobar(len(ids_actuales()["transacciones"]) == antes and fin()["cuotas"][1]["pagada"],
              "solo marcar no crea movimientos")
    pago = api("POST", "/transacciones", {"fecha": FECHA, "tipo": "PAGO_TARJETA", "monto": 0.04,
               "id_cuenta_destino": api("GET", "/cuentas-detalle")["tarjetas"]["cuentas"][0]["id_cuenta"],
               "descripcion": "prueba pago suelto"})
    antes = len(ids_actuales()["transacciones"])
    await t.dos_pasos("vincular un pago existente", "pagar_cuota", financiamiento="Prueba MCP fin",
                      id_transaccion_pago=pago["id_transaccion"], fecha_pago=FECHA)
    comprobar(len(ids_actuales()["transacciones"]) == antes
              and fin()["cuotas"][2]["id_transaccion_pago"] == pago["id_transaccion"], "se vincula sin crear otro")


async def probar_ciclos(t):
    print("Ciclos")
    principal_antes = api("GET", "/ciclos?limite=200")
    _, r = await t.dos_pasos("crear configuracion", "guardar_config_ciclos", nombre="Prueba MCP", dias=[1, 16],
                             ajuste_fin_semana="NINGUNO")
    id_config = r["id_ciclo_config"]
    lista = await t("ciclos", configuracion="Prueba MCP", limite=200)
    comprobar(lista["config"]["id_ciclo_config"] == id_config and len(lista["configuraciones"]) >= 2,
              "ciclos devuelve las configuraciones y la pedida")
    actual = next(c for c in lista["ciclos"] if c["es_actual"])
    nuevo = actual["fecha_inicio"][:8] + ("%02d" % (int(actual["fecha_inicio"][8:]) + 2))
    await t.dos_pasos("ajustar un periodo", "ajustar_ciclo", id_ciclo=actual["id_ciclo"], fecha_inicio=nuevo)
    despues = {c["id_ciclo"]: c for c in api("GET", "/ciclos?id_ciclo_config=%d&limite=200" % id_config)["ciclos"]}
    comprobar(despues[actual["id_ciclo"]]["fecha_inicio"] == nuevo and despues[actual["id_ciclo"]]["ajustado"],
              "el periodo quedo ajustado")
    await t.rechaza("ajuste posterior al fin rechazado", "ajustar_ciclo", "posterior", id_ciclo=actual["id_ciclo"],
                    fecha_inicio="2099-01-01")
    await t.rechaza("ciclo inexistente rechazado", "ajustar_ciclo", "no existe", id_ciclo=99999999,
                    fecha_inicio=FECHA)
    v, _ = await t.dos_pasos("editar configuracion", "guardar_config_ciclos", configuracion="Prueba MCP", dias=[5, 20])
    comprobar("se recalculan" in v.get("advertencia", ""), "avisa que se recalculan los ciclos")
    await t.rechaza("dias invalidos rechazados", "guardar_config_ciclos", "entre 1 y 31", configuracion="Prueba MCP",
                    dias=[40])
    comprobar(api("GET", "/ciclos?limite=200") == principal_antes, "los ciclos principales no se tocaron")

    anterior = api("GET", "/resumen")["ciclo"]["id_anterior"]
    if anterior:
        resumen = await t("resumen", id_ciclo=anterior)
        comprobar(resumen["ciclo"]["id_ciclo"] == anterior and not resumen["ciclo"]["es_actual"],
                  "resumen de un ciclo anterior")


async def probar_exportar(t):
    print("Exportar")
    for formato, firma in (("xlsx", b"PK"), ("pdf", b"%PDF")):
        r = await t("exportar_analitica", formato=formato, secciones=["resumen", "gastos"])
        comprobar(r["enlace_de_descarga"].startswith(BASE + "/mcp/descargas/") and r["archivo"].endswith(formato),
                  "%s: devuelve enlace y nombre" % formato)
        enlace = r["enlace_de_descarga"].replace(BASE, API)
        for intento in range(3):
            with urllib.request.urlopen(urllib.request.Request(enlace, headers={"Host": "localhost:8000"}), timeout=30) as respuesta:
                contenido = respuesta.read()
                if intento == 0:
                    comprobar(contenido.startswith(firma) and "attachment" in respuesta.headers["Content-Disposition"]
                              and respuesta.headers["Cache-Control"] == "no-store",
                              "%s: el archivo descargado es valido (%d bytes)" % (formato, len(contenido)))
        try:
            urllib.request.urlopen(urllib.request.Request(enlace, headers={"Host": "localhost:8000"}), timeout=30)
            comprobar(False, "la cuarta descarga debe fallar")
        except urllib.error.HTTPError as e:
            comprobar(e.code == 404, "%s: agotadas las descargas, el enlace deja de servir" % formato)
    try:
        urllib.request.urlopen(API + "/mcp/descargas/inventado", timeout=30)
        comprobar(False, "enlace inventado debe fallar")
    except urllib.error.HTTPError as e:
        comprobar(e.code == 404, "enlace inventado -> 404")
    reloj = [0.0]
    almacen = Almacen(reloj=lambda: reloj[0])
    clave = almacen.guardar(b"x", "text/plain", "x.txt")
    reloj[0] = 601
    comprobar(almacen.tomar(clave) is None, "a los 10 minutos el enlace vence")
    claves = [almacen.guardar(b"x", "text/plain", "x") for _ in range(8)]
    comprobar(len(almacen._archivos) == 5 and almacen.tomar(claves[0]) is None, "no se acumulan mas de 5 archivos")
    await t.rechaza("seccion desconocida rechazada", "exportar_analitica", "", secciones=["nada"])


async def main():
    assert BASE.startswith("http://localhost"), "solo contra un servidor local"
    async with Client(BASE + "/mcp") as cliente:
        t = Probador(cliente)
        herramientas = {h.name: h for h in await cliente.list_tools()}
        comprobar(set(LECTURA + CREAN + EDITAN) == set(herramientas) and len(herramientas) == 26,
                  "estan exactamente las 26 herramientas previstas")
        comprobar(all(herramientas[n].annotations.read_only_hint for n in LECTURA), "las de lectura son readOnly")
        comprobar(all(not herramientas[n].annotations.read_only_hint and not herramientas[n].annotations.destructive_hint
                      for n in CREAN), "las que crean no son readOnly ni destructivas")
        comprobar(all(not herramientas[n].annotations.read_only_hint and herramientas[n].annotations.destructive_hint
                      for n in EDITAN), "las que editan se marcan como destructivas")
        comprobar(all("confirmar" in herramientas[n].input_schema["properties"] for n in CREAN + EDITAN),
                  "todas las que escriben exigen confirmar")
        comprobar(not any(p in n for n in herramientas for p in ("borrar", "eliminar", "deshacer")),
                  "no hay herramientas para borrar ni deshacer")

        print("Lectura")
        for nombre in [n for n in LECTURA if n != "exportar_analitica"]:
            r = await cliente.call_tool(nombre, {})
            comprobar(not r.is_error and bool(datos(r)), "%s responde bien" % nombre)
        comprobar(len((await t("movimientos", limite=3, desde="2020-01-01"))["movimientos"]) == 3,
                  "movimientos respeta el limite")
        await t.rechaza("fecha mala -> error claro", "movimientos", "AAAA-MM-DD", desde="ayer")
        catalogo = await t("catalogos")
        comprobar("movimientos" in catalogo["categorias"][0] and "por_cobrar" in catalogo["personas"][0],
                  "catalogos trae el detalle de categorias y personas")

        comprobar(fecha_hoy() == (datetime.now(timezone.utc) - timedelta(hours=5)).date(),
                  "la fecha de hoy de la API es la de Panama (UTC-5), no la del servidor")
        vacio = await t("financiamientos")
        comprobar(vacio["total"] == len(vacio["financiamientos"]) and ("aviso" in vacio) == (vacio["total"] == 0),
                  "financiamientos siempre responde con total y avisa si no hay ninguno")

        instantanea = estado()
        try:
            a, a1, a2, b, b1, b2 = preparar()
            tarjeta = api("GET", "/cuentas-detalle")["tarjetas"]["cuentas"][0]["nombre"]
            persona = catalogo["personas"][0]["nombre"]
            await t.rechaza("cuenta inexistente -> lista las opciones", "registrar_ingreso", "Opciones",
                            cuenta="no existe xyz", monto=1)
            await t.rechaza("monto negativo rechazado", "registrar_ingreso", "", cuenta=a, monto=-5)
            await probar_movimientos(t, a, a1, a2, b, b1, b2, tarjeta, persona)
            await probar_subcuentas(t, a, a1, a2, tarjeta)
            await probar_crear_subcuenta(t, a, b, tarjeta)
            await probar_planes(t, a, a1, a2, b, b1, tarjeta)
            await probar_financiamientos(t, a, a1, tarjeta)
            await probar_ciclos(t)
            await probar_exportar(t)
        finally:
            restaurar(instantanea)
        final = estado()
        distintos = [k for k in instantanea if instantanea[k] != final[k]]
        comprobar(not distintos, "copia local restaurada tras todas las pruebas %s" % (distintos or ""))

    print("\n%s" % ("TODO BIEN" if not fallos else "FALLOS: %d\n- %s" % (len(fallos), "\n- ".join(fallos))))
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

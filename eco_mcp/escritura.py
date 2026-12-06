"""Herramientas que registran movimientos y obligaciones.

Todas las que escriben (aqui y en planes.py, financiamientos.py y ciclos.py) trabajan en dos pasos:

1. Sin `confirmar`: solo devuelven una vista previa de lo que se guardaria (nada se escribe).
2. Con `confirmar=true`: llaman a la API, que valida las reglas de negocio y guarda.

No hay herramientas para borrar ni para editar movimientos u obligaciones: eso solo se hace desde la aplicacion.
"""

from typing import Annotated, List, Literal, Optional

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from .comunes import (CREA, TARJETA, Confirmar, Descripcion, Dia, Duplicado, Monto, catalogos, categoria_por,
                      cuenta_por, dolares, fecha_de_hoy, hecho, persona_por, subcuenta_por, vista_previa)
from .lectura import fecha_valida
from .nombres import normalizar


class ParteSubcuenta(BaseModel):
    subcuenta: str = Field(description="Subcuenta (nombre o id).")
    monto: Optional[float] = Field(
        default=None, gt=0, description="Cuánto corresponde a esta subcuenta. Si hay una sola y se omite, es el total."
    )


class ObligacionDelGasto(BaseModel):
    tipo: Literal["POR_COBRAR", "POR_PAGAR", "REPOSICION"] = Field(
        description="POR_COBRAR: alguien te debe (todo o parte de) este gasto. POR_PAGAR: le debes a alguien por él. "
        "REPOSICION: tienes que reponer este dinero (lo normal en un gasto con tarjeta)."
    )
    persona: Optional[str] = Field(default=None, description="Persona (nombre o id). Obligatoria salvo en REPOSICION.")
    monto: Optional[float] = Field(default=None, gt=0, description="Monto de la obligación. Si se omite, el del gasto.")
    concepto: Optional[str] = Field(
        default=None, max_length=100, description="De qué es. Si se omite, la descripción del gasto."
    )
    cuenta_de_liquidacion: Optional[str] = Field(
        default=None,
        description="Cuenta por donde se saldará. Obligatoria salvo en una REPOSICION de un gasto con tarjeta "
        "(por defecto, esa tarjeta).",
    )
    subcuenta_de_liquidacion: Optional[str] = Field(default=None, description="Subcuenta de esa cuenta, si aplica.")


SubcuentasOrigen = Annotated[
    Optional[List[ParteSubcuenta]],
    Field(
        description="De qué subcuentas de la cuenta de origen sale el dinero. Puede ser una o varias; lo que no se "
        "reparta sale de lo sin asignar. Si se omite, todo sale de lo sin asignar."
    ),
]
SubcuentasDestino = Annotated[
    Optional[List[ParteSubcuenta]],
    Field(
        description="En qué subcuentas de la cuenta de destino queda el dinero. Puede ser una o varias; lo que no se "
        "reparta queda sin asignar."
    ),
]


def partes_de_subcuentas(cuenta, partes, total, tipo, descripcion):
    """Convierte el reparto pedido en movimientos de subcuenta vinculados.

    tipo GASTO saca de las subcuentas de `cuenta`; ASIGNACION pone en ellas. Devuelve (movimientos, texto).
    """
    if not partes:
        return [], ""
    movimientos, textos, vistas, suma = [], [], set(), 0.0
    for parte in partes:
        sub = subcuenta_por(parte.subcuenta, cuenta)
        if sub["id_subcuenta"] in vistas:
            raise ToolError("La subcuenta «%s» está repetida." % sub["nombre"])
        vistas.add(sub["id_subcuenta"])
        monto = parte.monto
        if monto is None:
            if len(partes) > 1:
                raise ToolError("Al repartir entre varias subcuentas indica el monto de cada una.")
            monto = total
        monto = round(monto, 2)
        if tipo == "GASTO" and monto > float(sub.get("saldo") or 0) + 0.005:
            raise ToolError("La subcuenta «%s» solo tiene %s." % (sub["nombre"], dolares(float(sub.get("saldo") or 0))))
        suma += monto
        clave = "id_subcuenta_origen" if tipo == "GASTO" else "id_subcuenta_destino"
        movimientos.append({"tipo": tipo, "monto": monto, clave: sub["id_subcuenta"], "descripcion": descripcion})
        textos.append("«%s» %s" % (sub["nombre"], dolares(monto)))
    if suma > total + 0.005:
        raise ToolError("El reparto entre subcuentas (%s) supera el monto del movimiento (%s)." % (dolares(suma), dolares(total)))
    resto = round(total - suma, 2)
    if tipo == "GASTO":
        texto = ", tomado de %s" % ", ".join(textos)
        if resto > 0:
            texto += " y %s de lo sin asignar" % dolares(resto)
    else:
        texto = ", repartido en %s" % ", ".join(textos)
        if resto > 0:
            texto += " (%s quedan sin asignar)" % dolares(resto)
    return movimientos, texto


def _exigir_sin_asignar(cuenta, total, movimientos):
    """Adelanta en la vista previa la regla que la API aplica al guardar: lo que no sale de subcuentas debe estar libre."""
    if cuenta is None or cuenta["tipo"] == TARJETA or cuenta.get("sin_asignar") is None:
        return
    de_sin_asignar = total - sum(m["monto"] for m in movimientos if m["tipo"] == "GASTO")
    libre = float(cuenta["sin_asignar"])
    if de_sin_asignar > libre + 0.005:
        raise ToolError(
            "En «%s» solo hay %s sin asignar y faltan %s por cubrir. Indica de qué subcuentas sale (subcuentas_origen)."
            % (cuenta["nombre"], dolares(max(libre, 0)), dolares(de_sin_asignar))
        )


def registrar(mcp, api, config):
    def hoy():
        return fecha_de_hoy(config)

    async def repetido(cuerpo, origen, destino):
        """Movimiento ya registrado con los mismos datos el mismo dia (para no duplicar por un reintento)."""
        dia = cuerpo["fecha"]
        existentes = await api.leer("/movimientos-detalle", desde=dia, hasta=dia, limite=200)
        for m in existentes["movimientos"]:
            if (
                m["tipo"] == cuerpo["tipo"] and abs(float(m["monto"]) - float(cuerpo["monto"])) < 0.005
                and (m["cuenta_origen"] or None) == (origen["nombre"] if origen else None)
                and (m["cuenta_destino"] or None) == (destino["nombre"] if destino else None)
                and normalizar(m["descripcion"] or "") == normalizar(cuerpo.get("descripcion") or "")
            ):
                return m
        return None

    async def transaccion(cuerpo, origen, destino, texto, confirmar, permitir_duplicado):
        igual = None if permitir_duplicado else await repetido(cuerpo, origen, destino)
        if not confirmar:
            return vista_previa(
                texto,
                saldos_actuales={c["nombre"]: c["saldo"] for c in (origen, destino) if c},
                advertencia=(
                    "Ya hay un movimiento idéntico ese día (id %d). Pregunta al usuario si es otro distinto; "
                    "si lo es, usa permitir_duplicado=true." % igual["id_transaccion"]
                ) if igual else None,
            )
        if igual:
            raise ToolError(
                "Ya existe un movimiento idéntico ese día (id %d). No lo registré para evitar duplicados; si de verdad "
                "es otro, repite con permitir_duplicado=true." % igual["id_transaccion"]
            )
        creada = await api.crear("/transacciones", cuerpo)
        return hecho("transaccion", texto, id_transaccion=creada.get("id_transaccion"))

    @mcp.tool(annotations=CREA)
    async def registrar_gasto(
        cuenta: Annotated[str, Field(description="Cuenta o tarjeta de la que sale el gasto (nombre o id).")],
        monto: Monto,
        descripcion: Descripcion = None,
        categoria: Annotated[Optional[str], Field(description="Categoría (nombre).")] = None,
        fecha: Dia = None,
        subcuentas_origen: SubcuentasOrigen = None,
        obligacion: Annotated[
            Optional[ObligacionDelGasto],
            Field(
                description="Obligación que nace de este gasto (reposición, algo que te deben o que debes). Queda "
                "vinculada al gasto. Úsala en vez de `crear_obligacion` cuando la deuda venga de este gasto."
            ),
        ] = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Registra un gasto, con su reparto entre subcuentas y la obligación que genere. Primero devuelve una vista
        previa; solo guarda con confirmar=true."""
        cuentas, categorias, personas = await catalogos(api)
        origen = cuenta_por(cuenta, cuentas)
        elegida = categoria_por(categoria, categorias)
        cuerpo = {
            "fecha": fecha_valida(fecha, "fecha") or hoy(), "tipo": "GASTO", "monto": monto,
            "id_cuenta_origen": origen["id_cuenta"], "id_categoria": elegida and elegida["id_categoria"],
            "descripcion": descripcion,
        }
        movimientos, reparto = partes_de_subcuentas(origen, subcuentas_origen, monto, "GASTO", descripcion)
        _exigir_sin_asignar(origen, monto, movimientos)
        cuerpo["movimientos_subcuenta"] = movimientos
        texto = "Gasto de %s desde «%s» el %s%s" % (dolares(monto), origen["nombre"], cuerpo["fecha"], reparto)
        if elegida:
            texto += ", categoría «%s»" % elegida["nombre"]
        if descripcion:
            texto += " — «%s»" % descripcion
        if obligacion:
            cuerpo["obligacion"], detalle = _obligacion_de_gasto(obligacion, origen, monto, descripcion, cuentas, personas)
            texto += "; " + detalle
        return await transaccion(cuerpo, origen, None, texto, confirmar, permitir_duplicado)

    def _obligacion_de_gasto(datos, origen, monto, descripcion, cuentas, personas):
        persona = persona_por(datos.persona, personas) if datos.persona else None
        if persona is None and datos.tipo != "REPOSICION":
            raise ToolError("Indica la persona de la obligación.")
        if datos.cuenta_de_liquidacion:
            destino = cuenta_por(datos.cuenta_de_liquidacion, cuentas)
        elif datos.tipo == "REPOSICION" and origen["tipo"] == TARJETA:
            destino = origen
        else:
            raise ToolError("Indica la cuenta_de_liquidacion de la obligación.")
        sub = subcuenta_por(datos.subcuenta_de_liquidacion, destino) if datos.subcuenta_de_liquidacion else None
        importe = datos.monto if datos.monto is not None else monto
        cuerpo = {
            "tipo": datos.tipo, "id_persona": persona and persona["id_persona"], "descripcion": datos.concepto,
            "monto": datos.monto, "id_cuenta_destino_resolucion": destino["id_cuenta"],
            "id_subcuenta_destino_resolucion": sub and sub["id_subcuenta"],
        }
        nombre = {"POR_COBRAR": "por cobrar", "POR_PAGAR": "por pagar", "REPOSICION": "de reposición"}[datos.tipo]
        detalle = "genera una obligación %s por %s%s, a saldar en «%s»%s — «%s»" % (
            nombre, dolares(importe), " con %s" % persona["nombre"] if persona else "", destino["nombre"],
            " (subcuenta «%s»)" % sub["nombre"] if sub else "", datos.concepto or descripcion or "Gasto",
        )
        return cuerpo, detalle

    @mcp.tool(annotations=CREA)
    async def registrar_ingreso(
        cuenta: Annotated[str, Field(description="Cuenta que recibe el dinero (nombre o id).")],
        monto: Monto,
        descripcion: Descripcion = None,
        categoria: Annotated[Optional[str], Field(description="Categoría (nombre).")] = None,
        fecha: Dia = None,
        subcuentas_destino: SubcuentasDestino = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Registra un ingreso (sueldo, pago recibido…) y, si se pide, lo reparte entre subcuentas. Primero devuelve
        una vista previa; solo guarda con confirmar=true."""
        cuentas, categorias, _ = await catalogos(api)
        destino = cuenta_por(cuenta, cuentas)
        elegida = categoria_por(categoria, categorias)
        cuerpo = {
            "fecha": fecha_valida(fecha, "fecha") or hoy(), "tipo": "INGRESO", "monto": monto,
            "id_cuenta_destino": destino["id_cuenta"], "id_categoria": elegida and elegida["id_categoria"],
            "descripcion": descripcion,
        }
        cuerpo["movimientos_subcuenta"], reparto = partes_de_subcuentas(
            destino, subcuentas_destino, monto, "ASIGNACION", descripcion
        )
        texto = "Ingreso de %s a «%s» el %s%s" % (dolares(monto), destino["nombre"], cuerpo["fecha"], reparto)
        if elegida:
            texto += ", categoría «%s»" % elegida["nombre"]
        if descripcion:
            texto += " — «%s»" % descripcion
        return await transaccion(cuerpo, None, destino, texto, confirmar, permitir_duplicado)

    @mcp.tool(annotations=CREA)
    async def registrar_transferencia(
        cuenta_origen: Annotated[str, Field(description="Cuenta de la que sale el dinero (nombre o id).")],
        cuenta_destino: Annotated[str, Field(description="Cuenta que lo recibe (nombre o id). No una tarjeta.")],
        monto: Monto,
        descripcion: Descripcion = None,
        fecha: Dia = None,
        subcuentas_origen: SubcuentasOrigen = None,
        subcuentas_destino: SubcuentasDestino = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Mueve dinero entre dos de tus cuentas, tomándolo y dejándolo en las subcuentas que se indiquen. Para abonar
        a una tarjeta usa `pagar_tarjeta`. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        cuentas, _, _ = await catalogos(api)
        origen = cuenta_por(cuenta_origen, cuentas, "las cuentas de origen", excluir_tipos=(TARJETA,))
        destino = cuenta_por(cuenta_destino, cuentas, "las cuentas de destino (las tarjetas se abonan con `pagar_tarjeta`)",
                             excluir_tipos=(TARJETA,))
        if origen["id_cuenta"] == destino["id_cuenta"]:
            raise ToolError("La cuenta de origen y la de destino deben ser distintas. Para mover saldo entre "
                            "subcuentas de una misma cuenta usa `mover_subcuentas`.")
        cuerpo = {
            "fecha": fecha_valida(fecha, "fecha") or hoy(), "tipo": "TRANSFERENCIA", "monto": monto,
            "id_cuenta_origen": origen["id_cuenta"], "id_cuenta_destino": destino["id_cuenta"],
            "descripcion": descripcion,
        }
        salen, desde = partes_de_subcuentas(origen, subcuentas_origen, monto, "GASTO", descripcion)
        entran, hacia = partes_de_subcuentas(destino, subcuentas_destino, monto, "ASIGNACION", descripcion)
        _exigir_sin_asignar(origen, monto, salen)
        cuerpo["movimientos_subcuenta"] = salen + entran
        texto = "Transferencia de %s de «%s»%s a «%s»%s el %s" % (
            dolares(monto), origen["nombre"], desde + ("," if desde else ""), destino["nombre"], hacia, cuerpo["fecha"]
        )
        if descripcion:
            texto += " — «%s»" % descripcion
        return await transaccion(cuerpo, origen, destino, texto, confirmar, permitir_duplicado)

    @mcp.tool(annotations=CREA)
    async def pagar_tarjeta(
        tarjeta: Annotated[str, Field(description="Tarjeta de crédito que se abona (nombre o id).")],
        monto: Monto,
        cuenta_origen: Annotated[
            Optional[str], Field(description="Cuenta de la que sale el pago (nombre o id). Puede omitirse.")
        ] = None,
        descripcion: Descripcion = None,
        fecha: Dia = None,
        subcuentas_origen: SubcuentasOrigen = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Registra un abono libre a una tarjeta de crédito. Si el pago salda reposiciones u otras obligaciones usa
        `liquidar_obligaciones`, y si es una cuota de un financiamiento usa `pagar_cuota`: esas dos ya generan el pago,
        así que no lo registres además aquí. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        cuentas, _, _ = await catalogos(api)
        destino = cuenta_por(tarjeta, cuentas, "las tarjetas", tipos=(TARJETA,))
        origen = cuenta_por(cuenta_origen, cuentas, "las cuentas de origen", excluir_tipos=(TARJETA,)) if cuenta_origen else None
        cuerpo = {
            "fecha": fecha_valida(fecha, "fecha") or hoy(), "tipo": "PAGO_TARJETA", "monto": monto,
            "id_cuenta_origen": origen["id_cuenta"] if origen else None, "id_cuenta_destino": destino["id_cuenta"],
            "descripcion": descripcion,
        }
        if subcuentas_origen and origen is None:
            raise ToolError("Para tomar el dinero de subcuentas indica también la cuenta de origen.")
        movimientos, reparto = (
            partes_de_subcuentas(origen, subcuentas_origen, monto, "GASTO", descripcion) if origen else ([], "")
        )
        _exigir_sin_asignar(origen, monto, movimientos)
        cuerpo["movimientos_subcuenta"] = movimientos
        texto = "Pago de %s a la tarjeta «%s»%s%s el %s" % (
            dolares(monto), destino["nombre"], " desde «%s»" % origen["nombre"] if origen else "", reparto, cuerpo["fecha"]
        )
        if descripcion:
            texto += " — «%s»" % descripcion
        return await transaccion(cuerpo, origen, destino, texto, confirmar, permitir_duplicado)

    @mcp.tool(annotations=CREA)
    async def mover_subcuentas(
        cuenta: Annotated[str, Field(description="Cuenta dueña de las subcuentas (nombre o id).")],
        monto: Monto,
        tipo: Annotated[
            Literal["ASIGNACION", "TRANSFERENCIA", "GASTO", "REPOSICION"],
            Field(
                description="ASIGNACION: de lo sin asignar a una subcuenta. TRANSFERENCIA: de una subcuenta a otra. "
                "GASTO: descuenta de una subcuenta y el dinero queda sin asignar en la cuenta. REPOSICION: devuelve a "
                "una subcuenta, desde lo sin asignar, algo que se había tomado de ella."
            ),
        ] = "ASIGNACION",
        subcuenta_origen: Annotated[Optional[str], Field(description="Para TRANSFERENCIA y GASTO.")] = None,
        subcuenta_destino: Annotated[Optional[str], Field(description="Para ASIGNACION, TRANSFERENCIA y REPOSICION.")] = None,
        categoria: Annotated[Optional[str], Field(description="Categoría (nombre).")] = None,
        descripcion: Descripcion = None,
        fecha: Dia = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Mueve saldo dentro de las subcuentas de UNA cuenta; no mueve dinero entre cuentas ni registra un gasto de
        dinero (eso es `registrar_gasto` con subcuentas_origen). Primero devuelve una vista previa; solo guarda con
        confirmar=true."""
        cuentas, categorias, _ = await catalogos(api)
        elegida = cuenta_por(cuenta, cuentas, excluir_tipos=(TARJETA,))
        usa_origen, usa_destino = tipo in ("GASTO", "TRANSFERENCIA"), tipo != "GASTO"
        if usa_origen != bool(subcuenta_origen):
            raise ToolError("Un movimiento %s %s subcuenta_origen." % (tipo, "necesita" if usa_origen else "no lleva"))
        if usa_destino != bool(subcuenta_destino):
            raise ToolError("Un movimiento %s %s subcuenta_destino." % (tipo, "necesita" if usa_destino else "no lleva"))
        origen = subcuenta_por(subcuenta_origen, elegida) if usa_origen else None
        destino = subcuenta_por(subcuenta_destino, elegida) if usa_destino else None
        if origen and destino and origen["id_subcuenta"] == destino["id_subcuenta"]:
            raise ToolError("La subcuenta de origen y la de destino deben ser distintas.")
        libre = float(elegida.get("sin_asignar") or 0)
        disponible = float(origen.get("saldo") or 0) if origen else libre
        if monto > disponible + 0.005:
            donde = "«%s» solo tiene %s" if origen else "En «%s» solo hay %s sin asignar"
            raise ToolError(donde % ((origen or elegida)["nombre"], dolares(max(disponible, 0))) + ".")
        clasificacion = categoria_por(categoria, categorias)
        cuerpo = {
            "fecha": fecha_valida(fecha, "fecha") or hoy(), "tipo": tipo, "monto": monto,
            "id_subcuenta_origen": origen and origen["id_subcuenta"],
            "id_subcuenta_destino": destino and destino["id_subcuenta"],
            "id_categoria": clasificacion and clasificacion["id_categoria"], "descripcion": descripcion,
        }
        quedan = []
        if origen:
            quedan.append("«%s» en %s" % (origen["nombre"], dolares(max(float(origen.get("saldo") or 0) - monto, 0))))
        else:
            quedan.append("%s sin asignar" % dolares(max(libre - monto, 0)))
        if destino:
            quedan.append("«%s» en %s" % (destino["nombre"], dolares(float(destino.get("saldo") or 0) + monto)))
        else:
            quedan.append("%s sin asignar" % dolares(libre + monto))
        texto = "%s de %s en «%s»: de %s a %s el %s; quedarían %s" % (
            {"ASIGNACION": "Asignación", "TRANSFERENCIA": "Traspaso entre subcuentas", "GASTO": "Descuento de subcuenta",
             "REPOSICION": "Reposición de subcuenta"}[tipo],
            dolares(monto), elegida["nombre"], "«%s»" % origen["nombre"] if origen else "lo sin asignar",
            "«%s»" % destino["nombre"] if destino else "lo sin asignar", cuerpo["fecha"], " y ".join(quedan),
        )
        if descripcion:
            texto += " — «%s»" % descripcion

        igual = None
        if not permitir_duplicado:
            dia = cuerpo["fecha"]
            existentes = await api.leer("/movimientos-subcuenta-detalle", desde=dia, hasta=dia, limite=200)
            igual = next(
                (m for m in existentes["movimientos"]
                 if m["tipo"] == tipo and abs(m["monto"] - monto) < 0.005
                 and m["id_subcuenta_origen"] == cuerpo["id_subcuenta_origen"]
                 and m["id_subcuenta_destino"] == cuerpo["id_subcuenta_destino"]
                 and normalizar(m["descripcion"] or "") == normalizar(descripcion or "")),
                None,
            )
        if not confirmar:
            return vista_previa(
                texto,
                advertencia=(
                    "Ya hay un movimiento de subcuenta idéntico ese día (id %d). Si es otro distinto, usa "
                    "permitir_duplicado=true." % igual["id_movimiento_subcuenta"]
                ) if igual else None,
            )
        if igual:
            raise ToolError(
                "Ya existe un movimiento de subcuenta idéntico ese día (id %d). No lo registré para evitar duplicados."
                % igual["id_movimiento_subcuenta"]
            )
        creada = await api.crear("/movimientos-subcuenta", cuerpo)
        return hecho("movimiento_subcuenta", texto, id_movimiento_subcuenta=creada.get("id_movimiento_subcuenta"))

    @mcp.tool(annotations=CREA)
    async def crear_subcuenta(
        cuenta: Annotated[str, Field(description="Cuenta a la que pertenecerá la subcuenta (nombre o id).")],
        nombre: Annotated[str, Field(description="Nombre de la subcuenta (hasta 100 caracteres).", min_length=1, max_length=100)],
        monto_inicial: Annotated[
            float,
            Field(ge=0, description="Cuánto de lo sin asignar de la cuenta se le asigna al crearla. 0 (por defecto): empieza vacía."),
        ] = 0,
        saldo_meta: Annotated[Optional[float], Field(ge=0, description="Meta de ahorro de la subcuenta, si tiene una.")] = None,
        descripcion: Annotated[Optional[str], Field(description="Para qué es (opcional).", max_length=200)] = None,
        confirmar: Confirmar = False,
    ):
        """Crea una subcuenta dentro de una cuenta. No mueve dinero entre cuentas: el monto inicial sale de lo que la
        cuenta tiene sin asignar (para asignar más después usa `mover_subcuentas`). Una subcuenta no se puede pasar a
        otra cuenta ni existe en tarjetas de crédito. Primero devuelve una vista previa; solo guarda con confirmar=true."""
        cuentas, _, _ = await catalogos(api)
        elegida = cuenta_por(cuenta, cuentas, excluir_tipos=(TARJETA,))
        nombre = nombre.strip()
        if not nombre:
            raise ToolError("El nombre de la subcuenta es obligatorio.")
        if any(normalizar(s["nombre"]) == normalizar(nombre) for s in elegida.get("subcuentas") or []):
            raise ToolError(
                "«%s» ya tiene una subcuenta llamada «%s». Usa otro nombre para no confundirlas." % (elegida["nombre"], nombre)
            )
        monto = round(monto_inicial, 2)
        libre = float(elegida.get("sin_asignar") or 0)
        if monto > libre + 0.005:
            raise ToolError("En «%s» solo hay %s sin asignar." % (elegida["nombre"], dolares(max(libre, 0))))
        texto = "Crear la subcuenta «%s» en «%s»" % (nombre, elegida["nombre"])
        texto += (
            " con %s asignados (quedarían %s sin asignar)" % (dolares(monto), dolares(libre - monto)) if monto > 0
            else ", vacía"
        )
        if saldo_meta is not None:
            texto += ", con meta de %s" % dolares(saldo_meta)
        if descripcion:
            texto += " — «%s»" % descripcion
        if not confirmar:
            return vista_previa(texto, subcuentas_actuales=[s["nombre"] for s in elegida.get("subcuentas") or []])
        creada = await api.crear(
            "/subcuentas",
            {"id_cuenta": elegida["id_cuenta"], "nombre": nombre, "saldo": monto, "saldo_meta": saldo_meta,
             "descripcion": descripcion},
        )
        return hecho("subcuenta_creada", texto, id_subcuenta=creada.get("id_subcuenta"), id_cuenta=elegida["id_cuenta"])

    @mcp.tool(annotations=CREA)
    async def crear_obligacion(
        tipo: Annotated[
            Literal["POR_COBRAR", "POR_PAGAR"],
            Field(description="POR_COBRAR: alguien te debe a ti. POR_PAGAR: tú le debes a alguien."),
        ],
        persona: Annotated[str, Field(description="Persona (nombre o id).")],
        monto: Monto,
        concepto: Annotated[str, Field(description="De qué es la deuda (hasta 100 caracteres).", max_length=100)],
        cuenta_de_liquidacion: Annotated[
            str, Field(description="Cuenta por donde se saldará la deuda (nombre o id).")
        ],
        subcuenta_de_liquidacion: Annotated[Optional[str], Field(description="Subcuenta de esa cuenta, si aplica.")] = None,
        fecha: Dia = None,
        confirmar: Confirmar = False,
    ):
        """Registra una obligación suelta con una persona (lo que te deben o debes). Si nace de un gasto que vas a
        registrar ahora, no uses esta herramienta: usa `registrar_gasto` con `obligacion`. Primero devuelve una vista
        previa; solo guarda con confirmar=true."""
        cuentas, _, personas = await catalogos(api)
        elegida = persona_por(persona, personas)
        cuenta = cuenta_por(cuenta_de_liquidacion, cuentas)
        sub = subcuenta_por(subcuenta_de_liquidacion, cuenta) if subcuenta_de_liquidacion else None
        cuerpo = {
            "fecha_creacion": fecha_valida(fecha, "fecha") or hoy(), "tipo": tipo, "monto": monto,
            "descripcion": concepto, "id_persona": elegida["id_persona"],
            "id_cuenta_destino_resolucion": cuenta["id_cuenta"],
            "id_subcuenta_destino_resolucion": sub and sub["id_subcuenta"],
        }
        texto = "Obligación %s con %s por %s — «%s», a saldarse por «%s»" % (
            "por cobrar" if tipo == "POR_COBRAR" else "por pagar", elegida["nombre"], dolares(monto), concepto,
            cuenta["nombre"],
        )
        if not confirmar:
            return vista_previa(texto)
        creada = await api.crear("/obligaciones", cuerpo)
        return hecho("obligacion", texto, id_obligacion=creada.get("id_obligacion"))

    @mcp.tool(annotations=CREA)
    async def liquidar_obligaciones(
        ids_obligacion: Annotated[
            List[int], Field(min_length=1, description="Ids de las obligaciones (de la herramienta `obligaciones`).")
        ],
        cuenta: Annotated[
            str,
            Field(description="Cuenta de la que sale el dinero (o, si te deben, la que lo recibe). Nombre o id."),
        ],
        monto: Annotated[
            Optional[float],
            Field(gt=0, description="Solo con UNA obligación: pago parcial. Si se omite, se liquida todo lo pendiente. "
                  "Con varias obligaciones siempre se liquidan completas."),
        ] = None,
        subcuenta: Annotated[Optional[str], Field(description="Subcuenta de esa cuenta, si aplica.")] = None,
        descripcion: Descripcion = None,
        fecha: Dia = None,
        confirmar: Confirmar = False,
        permitir_duplicado: Duplicado = False,
    ):
        """Paga o cobra una o varias obligaciones y genera los movimientos de dinero que lo respaldan (incluido el pago
        a la tarjeta en las reposiciones: no lo registres aparte). Varias a la vez usan la misma cuenta y fecha, y no
        se pueden mezclar las que te deben con las que pagas. Primero devuelve una vista previa; solo guarda con
        confirmar=true."""
        cuentas, _, _ = await catalogos(api)
        elegida = cuenta_por(cuenta, cuentas)
        sub = subcuenta_por(subcuenta, elegida) if subcuenta else None
        ids = list(dict.fromkeys(ids_obligacion))
        if monto is not None and len(ids) > 1:
            raise ToolError("El pago parcial (monto) solo se admite con una obligación.")
        datos = await api.leer("/obligaciones-detalle")
        pendientes = {o["id_obligacion"]: o for o in datos["te_deben"] + datos["debes"] + datos["reposiciones"]}
        saldadas = {o["id_obligacion"] for o in datos["liquidadas"]}
        for id_ in ids:
            if id_ in saldadas:
                raise ToolError("La obligación %d ya está liquidada por completo." % id_)
            if id_ not in pendientes:
                raise ToolError("No existe la obligación %d." % id_)
        elegidas = [pendientes[i] for i in ids]
        if len({o["tipo"] == "POR_COBRAR" for o in elegidas}) > 1:
            raise ToolError("No mezcles obligaciones por cobrar con las que debes pagar o reponer.")
        restante = float(elegidas[0]["monto_pendiente"])
        if monto is not None and monto > restante + 0.005:
            raise ToolError("A la obligación %d solo le quedan %s pendientes." % (ids[0], dolares(restante)))
        total = monto if monto is not None else round(sum(float(o["monto_pendiente"]) for o in elegidas), 2)
        dia = fecha_valida(fecha, "fecha") or hoy()
        lineas = [
            "%d («%s», %s): %s" % (
                o["id_obligacion"], o.get("concepto") or o.get("descripcion") or "sin concepto",
                o.get("persona") or "sin persona", dolares(monto if monto is not None else float(o["monto_pendiente"])),
            )
            for o in elegidas
        ]
        texto = "Liquidación de %s en total usando «%s»%s el %s. %s" % (
            dolares(total), elegida["nombre"], " (subcuenta «%s»)" % sub["nombre"] if sub else "", dia, "; ".join(lineas)
        )
        if len(ids) == 1:
            texto += ". Quedarían %s pendientes" % dolares(max(restante - total, 0))

        # Un pago parcial repetido por un reintento no lo frena la API (todavia queda saldo): se revisa aqui.
        igual = None
        if len(ids) == 1 and not permitir_duplicado:
            detalle = await api.leer("/obligaciones-detalle/%d" % ids[0])
            igual = next(
                (x for x in detalle["liquidaciones"] if str(x["fecha"]) == dia and abs(x["monto"] - total) < 0.005), None
            )
        if not confirmar:
            return vista_previa(
                texto,
                advertencia=(
                    "Esta obligación ya tiene un pago de %s ese día. Si es otro distinto, usa permitir_duplicado=true."
                    % dolares(total)
                ) if igual else None,
            )
        if igual:
            raise ToolError("Esta obligación ya tiene un pago de %s el %s. No lo repetí; si es otro, usa "
                            "permitir_duplicado=true." % (dolares(total), dia))
        comun = {"fecha": dia, "id_cuenta_pago": elegida["id_cuenta"],
                 "id_subcuenta_pago": sub and sub["id_subcuenta"], "descripcion": descripcion}
        if len(ids) == 1:
            creada = await api.crear("/liquidaciones", {**comun, "id_obligacion": ids[0], "monto": total})
            return hecho("liquidacion", texto, id_liquidacion=creada.get("id_liquidacion"))
        resultado = await api.crear("/liquidaciones/lote", {**comun, "ids_obligacion": ids})
        return hecho("liquidacion_lote", texto, obligaciones=resultado["obligaciones"],
                     transacciones_generadas=resultado["transacciones"], total=resultado["total"])

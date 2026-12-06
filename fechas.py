"""Fecha de "hoy" de la aplicacion.

Render corre en UTC: pasadas las 19:00 de Panama el servidor ya cree que es el dia siguiente. Todo lo que dependa de
"hoy" (ciclo actual, vencimientos, fechas por defecto) debe usar `fecha_hoy()` y no `date.today()`.
Panama no cambia de hora en el ano; otra zona se indica con ECO_ZONA_UTC (horas respecto a UTC, por defecto -5).
"""

import os
from datetime import date, datetime, timedelta, timezone

ZONA = timezone(timedelta(hours=float(os.environ.get("ECO_ZONA_UTC", "-5"))))


def fecha_hoy() -> date:
    return datetime.now(ZONA).date()

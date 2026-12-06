# eco_mcp — servidor MCP de Eco

Permite que Claude (Claude.ai, móvil, Desktop o Code) consulte y registre datos de Eco por medio de un conector remoto.
Vive en su propio paquete: `main.py`, `auth.py` y el resto de la API no lo conocen.

## Cómo está armado

```
Claude ──HTTPS──► /mcp  (eco_mcp.asgi)
                   │  verifica el token OAuth (seguridad.py)
                   │  herramientas (lectura, escritura, planes, financiamientos, ciclos, exportar)
                   ▼
                  ClienteApi (api.py): llama a la API de Eco EN EL MISMO PROCESO con el mismo token
                   ▼
                  main.app  → auth.py (token + lista de usuarios) → reglas de negocio → Postgres
```

- `asgi.py` es el punto de entrada (`uvicorn eco_mcp.asgi:app`). Reparte: `/mcp` y `/.well-known/*` van al MCP; todo lo
  demás va a la API sin modificar. Si falta configuración, solo se sirve la API (nunca un MCP abierto).
- El MCP **no toca la base ni repite reglas**: cada herramienta llama a un endpoint de la API, que valida y calcula.
  La API vuelve a exigir el token y la lista de usuarios, así que hay dos controles independientes.

## Autenticación (OAuth 2.1, sin credenciales fijas)

Supabase Auth actúa como servidor OAuth (registro dinámico de clientes). Al agregar el conector, Claude descubre
la autenticación por `/.well-known/oauth-protected-resource/mcp`, se registra, y el usuario aprueba el acceso en la
pantalla de consentimiento del frontend (`/oauth/consent`). El token se renueva solo.

`seguridad.VerificadorEco` acepta un token solo si: firma ES256 válida (JWKS de Supabase), emisor y audiencia correctos,
no vencido, **lleva `client_id`** (es decir, salió del flujo OAuth; el token de la sesión web no sirve) y el usuario está
en `ECO_USUARIOS_PERMITIDOS`.

Limitación conocida: Supabase no soporta RFC 8707 (resource indicators), así que el token no queda atado a este servidor.
Mientras el proyecto de Supabase solo lo use Eco y haya un único usuario permitido, el riesgo es bajo.

## Herramientas

Cada cosa se hace con una sola herramienta, para que no haya dos caminos que puedan confundirse.

**Consulta (11):** `resumen` (también de ciclos anteriores), `cuentas`, `movimientos` (o uno solo con sus vínculos),
`movimientos_subcuenta` (historial, filtrable por subcuenta), `analitica`, `exportar_analitica` (Excel o PDF),
`ciclos` (con sus configuraciones), `obligaciones` (pendientes; las liquidadas solo si se piden, o una con sus pagos), `planes_recurrentes` (con destinos),
`financiamientos` (con cuotas), `catalogos`.

**Escritura (15):** todas en dos pasos: sin `confirmar` solo muestran una vista previa; con `confirmar=true` guardan.

| Herramienta | Qué hace |
|---|---|
| `registrar_gasto` | Gasto, repartido entre varias subcuentas y con la obligación que genere (por cobrar, por pagar o reposición). |
| `registrar_ingreso` | Ingreso, repartido entre subcuentas si se pide. |
| `registrar_transferencia` | Entre cuentas propias (no tarjetas), con subcuentas de origen y destino. |
| `pagar_tarjeta` | Abono libre a una tarjeta (no una reposición ni una cuota). |
| `crear_subcuenta` | Crear una subcuenta dentro de una cuenta (con monto inicial opcional, que sale de lo sin asignar). |
| `mover_subcuentas` | Asignar, traspasar, descontar o reponer saldo entre subcuentas de una cuenta. |
| `crear_obligacion` | Obligación suelta con una persona. |
| `liquidar_obligaciones` | Una (total o parcial) o varias a la vez; genera el movimiento de dinero. |
| `ejecutar_plan` | Ejecuta un plan recurrente; la vista previa muestra cuánto recibe cada destino y cada cuenta. |
| `guardar_plan` | Crea o edita un plan y sus destinos. |
| `guardar_financiamiento` | Crea o edita un financiamiento. |
| `guardar_cuota` | Agrega o edita una cuota. |
| `pagar_cuota` | Paga una cuota (generando el pago, vinculando uno existente o solo marcándola). |
| `guardar_config_ciclos` | Crea o edita una configuración de ciclos. |
| `ajustar_ciclo` | Cambia las fechas de un periodo concreto. |

**Lo que no hace, a propósito:** borrar cualquier cosa, deshacer pagos o liquidaciones, ni editar movimientos u
obligaciones ya registrados; tampoco administra cuentas, categorías o personas. Eso se hace en la aplicación. Las que
modifican datos existentes (`guardar_*`, `ajustar_ciclo`) van marcadas como destructivas para que el cliente pida
aprobación. Al editar un plan nunca se pierde un destino: uno que ya no se use se desactiva, y cambiar su monto lo
reemplaza por otro (la API no permite cambiar el monto de un destino existente).

**Duplicados:** repetir algo idéntico el mismo día (movimiento, movimiento de subcuenta, pago parcial, ejecución de un
plan o financiamiento) se rechaza, para que un reintento no lo registre dos veces; `permitir_duplicado=true` lo permite.

### Enlaces de descarga

`exportar_analitica` no puede entregar el archivo dentro de la respuesta, así que lo deja en memoria y devuelve un
enlace a `/mcp/descargas/<clave>`. Ese enlace **no pide iniciar sesión** (lo abre el navegador). Lo protegen una clave
aleatoria de 256 bits, 10 minutos de vigencia, 3 descargas como máximo y un tope de 5 archivos; nada va a disco ni a
la base, y un reinicio del servicio los borra. Generarlo sí exige el login. La ruta queda en los registros de acceso
del servidor.

## Variables de entorno

| Variable | Para qué |
|---|---|
| `SUPABASE_URL` | Proyecto que emite los tokens (el mismo de la API). |
| `ECO_USUARIOS_PERMITIDOS` | Correos o ids con acceso (el mismo de la API). |
| `ECO_MCP_URL_PUBLICA` | URL pública de la API, p. ej. `https://api.eco.samu0x.dev` (sin `/mcp`). Activa el MCP. |
| `ECO_MCP_HOSTS_PERMITIDOS` | Hosts que pueden llamar a `/mcp` (por defecto, el de la URL pública). |
| `ECO_MCP_ESCRITURA` | `0` deja solo lectura. |
| `ECO_MCP_ZONA_UTC` | Desplazamiento de "hoy" para fechas omitidas (por defecto `-5`). |
| `ECO_MCP_SIN_AUTENTICACION` | `1` apaga el login. Solo con URL pública local (pruebas). |

## Probar en local (nunca contra producción)

Contra una copia desechable de la base:

```bash
ECO_AUTH_DESACTIVADA=1 ECO_MCP_SIN_AUTENTICACION=1 ECO_MCP_URL_PUBLICA=http://localhost:8000 \
  uvicorn eco_mcp.asgi:app --port 8000
python -m eco_mcp.pruebas.probar_local        # las 26 herramientas (limpia lo que crea)
python -m eco_mcp.pruebas.probar_seguridad    # verificador de tokens
```

Con login activado (sin escribir nada): arranca con `SUPABASE_URL`, `ECO_USUARIOS_PERMITIDOS` y
`ECO_MCP_URL_PUBLICA=http://localhost:8002` y ejecuta `PROBAR_URL=http://localhost:8002 python -m eco_mcp.pruebas.probar_seguridad`.

Requiere Python 3.10+ (la API sola corre con menos; la imagen de Render usa 3.12).

## Alta de un cliente en Supabase

Dashboard → Authentication → OAuth Server: activar, ruta de autorización `/oauth/consent`, registro dinámico.
Site URL en Authentication → URL Configuration: `https://eco.samu0x.dev`. Para revocar el acceso de Claude, borrar su
cliente en esa misma pantalla.

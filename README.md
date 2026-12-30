# RecoRadar MVD

Mapa web de los contenedores de residuos domiciliarios de Montevideo, sus circuitos de recolección y una **franja horaria estimada** de paso del camión.

> **No hay GPS en vivo.** La Intendencia de Montevideo no publica la posición en tiempo real de los camiones. Las franjas que muestra la app son una estimación estadística (rango p25–p75) calculada con levantes históricos y reportes de usuarios: son orientativas, nunca una hora garantizada.

Stack: Python 3.12 · Flask · MongoDB (pymongo, índices `2dsphere`) · Leaflet sobre OpenStreetMap.

## Requisitos

- Windows 10 u 11
- [Python 3.12](https://www.python.org/downloads/) (con el lanzador `py`)
- [MongoDB Community Server](https://www.mongodb.com/try/download/community) instalado como servicio, **o** una base en MongoDB Atlas
- Git

## Puesta en marcha en una máquina nueva

Todos los comandos son para PowerShell, parado en la carpeta del proyecto.

```powershell
git clone <URL-del-repositorio> RecoRadar
cd RecoRadar

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item .env.example .env
```

Abrí `.env` y poné un `SECRET_KEY` propio (el archivo explica cómo generarlo). Ese archivo es de cada máquina y **no se sube a git**.

Si PowerShell no deja activar el entorno, habilitalo solo para esa ventana y volvé a activar:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

> **OneDrive:** conviene clonar el repo fuera de una carpeta sincronizada (por ejemplo en `C:\dev\RecoRadar`). El entorno `.venv` tiene miles de archivos y OneDrive intenta subirlos todos.

### Verificar MongoDB local

```powershell
Get-Service MongoDB
```

Debe decir `Running`. Si está detenido: `Start-Service MongoDB` (PowerShell como administrador).

## Probar con datos de prueba (sin red)

Carga 6 circuitos y 240 contenedores inventados en la zona de Cordón, con 70 días de levantes simulados. Usa una base aparte para no pisar datos reales:

```powershell
$env:MONGO_DB_NAME = "recoradar_mock"
flask sync --seed-mock
flask run
```

Abrí <http://localhost:5000>. El panel avisa en rojo que son datos de prueba. Al terminar, cerrá esa ventana de PowerShell (o corré `Remove-Item Env:MONGO_DB_NAME`) para volver a la base normal.

Los datos mock se generan con el mismo formato crudo que publica la IM (UTM 21S incluido), así que recorren los mismos parsers y la misma reproyección que los reales.

## Cargar los datos reales

```powershell
flask sync
flask run
```

| Comando | Qué trae | Demora aprox. |
|---|---|---|
| `flask sync` | Todo: contenedores, circuitos, estado actual, historial de levantes y zonas de Hogares Sustentables | 4 min la primera vez, menos de 1 min después |
| `flask sync --quick` | Solo contenedores, circuitos y "días sin levantar" | 30 s |
| `flask sync --seed-mock` | Datos de prueba, sin red | 5 s |
| `flask init-db` | Solo crea los índices | 1 s |

La sincronización completa descarga un CSV de unos 140 MB a `%TEMP%\recoradar_cache` (no queda dentro del repo). Es idempotente: correrla dos veces deja la base igual.

La IM actualiza el estado de los contenedores cada hora y el historial una vez por día. Para mantener los datos al día alcanza con programar `flask sync --quick` cada hora y `flask sync` una vez por día en el Programador de tareas de Windows, usando `.venv\Scripts\python.exe -m flask sync` como comando e "Iniciar en" la carpeta del proyecto.

Cambiar entre datos reales y de prueba en la misma base borra contenedores, circuitos, zonas, historial y reportes; la CLI pide confirmación antes.

## Actualización automática con GitHub Actions

Si la base está en MongoDB Atlas, el repositorio puede mantenerla al día solo, sin ninguna PC prendida. El workflow [.github/workflows/sync.yml](.github/workflows/sync.yml) corre:

- cada hora, `flask sync --quick` (estado de los contenedores);
- todos los días a las 08:10 de Montevideo, `flask sync` (historial de levantes y zonas de Hogares Sustentables).

Para activarlo, por única vez:

1. En GitHub, abrí el repositorio y andá a **Settings → Secrets and variables → Actions**.
2. Tocá **New repository secret**, poné de nombre `MONGO_URI` y de valor la misma URI de Atlas que usás en tu `.env`.
3. En Atlas, **Network Access** tiene que permitir `0.0.0.0/0`, porque las máquinas de GitHub cambian de IP.

Para probarlo sin esperar al horario: pestaña **Actions → Sincronizar datos → Run workflow**, eligiendo `quick` o `full`. Ahí mismo se ve el historial de corridas y el detalle de cada una.

Para tener en cuenta:

- En repositorios públicos GitHub Actions es gratis, pero las tareas programadas se desactivan tras 60 días sin actividad en el repositorio. Se reactivan desde la pestaña **Actions** o con un commit.
- GitHub puede demorar las tareas programadas cuando tiene mucha carga; no corren al minuto exacto.
- Desde GitHub los servidores de la Intendencia responden más lento que desde Uruguay y a veces no contestan. Cada pedido se reintenta hasta 3 veces (`HTTP_RETRIES`), pero alguna corrida puede fallar igual: la siguiente la compensa, porque el sync es idempotente.
- Las corridas manuales dejan además un diagnóstico de red (anotaciones "Red") con la demora de cada servidor de la IM.
- Si la base tuviera datos de prueba (mock), la tarea falla a propósito en lugar de reemplazarlos.
- Con el workflow activo ya no hace falta correr `flask sync` a mano ni programarlo en Windows.

## Publicar en Render

El repositorio ya trae lo necesario para [Render](https://render.com), que tiene un plan gratuito para apps como esta:

- [render.yaml](render.yaml): describe el servicio (plan gratuito, comandos y variables).
- [gunicorn.conf.py](gunicorn.conf.py): servidor de producción. `flask run` es solo para desarrollo.
- [.python-version](.python-version): fija Python 3.12 (Render usa por defecto una versión más nueva).

Pasos, por única vez:

1. En Atlas, **Network Access** tiene que permitir `0.0.0.0/0`.
2. Entrá a <https://dashboard.render.com> con tu cuenta de GitHub.
3. **New → Blueprint**, elegí el repositorio `RecoRadar`. Render lee `render.yaml`.
4. Cuando pida el valor de `MONGO_URI`, pegá la misma URI de Atlas de tu `.env`.
5. Confirmá. Render instala, arranca y muestra la dirección pública (`https://<nombre>.onrender.com`).

Desde ahí, cada `git push` a `main` vuelve a publicar la app.

Antes de crear el servicio, revisá `region` en `render.yaml`: conviene la más cercana a tu cluster de Atlas y **no se puede cambiar después**.

Para tener en cuenta en el plan gratuito:

- **Se duerme** a los 15 minutos sin visitas y tarda cerca de un minuto en despertar.
- **512 MB de memoria y poca CPU:** alcanza para servir el mapa, no para correr `flask sync`. Por eso `/admin/sync` queda deshabilitado (no se define `ADMIN_TOKEN`) y los datos los actualiza GitHub Actions.
- **IP de los visitantes:** Render pone un proxy delante de la app. `CLIENT_IP_HEADERS` (definida en `render.yaml`) indica de qué cabeceras tomar la IP real; sin eso, el límite de reportes se aplicaría a todos los visitantes juntos. No definas esa variable si la app es accesible sin pasar por un proxy, porque cualquiera podría falsear su IP.
- **`SECRET_KEY`** la genera Render sola.

El workflow [.github/workflows/ci.yml](.github/workflows/ci.yml) corre los tests y prueba el arranque con gunicorn en Linux en cada `push`, porque gunicorn no existe para Windows y no se puede probar en tu PC.

## Tests

```powershell
pytest
```

Los tests de la API crean una base temporal `recoradar_test_xxxx` en el MongoDB configurado y la borran al terminar. Sin MongoDB disponible se saltean y corre el resto.

## Usar MongoDB Atlas en lugar de MongoDB local

La app no depende de que la base sea local: toda la conexión sale de `MONGO_URI`.

1. Creá un cluster en Atlas y un usuario de base de datos.
2. En *Network Access*, autorizá la IP de cada máquina desde la que vayas a conectarte.
3. En `.env` de esa máquina:

   ```
   MONGO_URI=mongodb+srv://USUARIO:CLAVE@cluster0.xxxxx.mongodb.net/?retryWrites=true&w=majority
   MONGO_DB_NAME=recoradar
   MONGO_TIMEOUT_MS=10000
   ```

4. Corré `flask sync` una vez desde cualquier máquina: las demás ya ven los datos.

Para tener en cuenta:

- **Espacio:** con 90 días de historial la base ocupa unos 95 MB entre datos e índices, dentro de los 512 MB del plan gratuito. Se achica bajando `HISTORY_RETENTION_DAYS`.
- **Velocidad:** la primera sincronización sube unos 290.000 documentos; contra Atlas tarda bastante más que en local.
- **Clave con símbolos:** si la contraseña tiene `@`, `:` o `/`, hay que codificarla en la URI (por ejemplo `@` → `%40`).
- Varias máquinas apuntando a la misma base comparten datos y reportes; no hace falta sincronizar desde cada una.

## Configuración

Todo se configura con variables de entorno o con `.env`. Las más usadas:

| Variable | Por defecto | Para qué |
|---|---|---|
| `APP_ENV` | `development` | `development`, `production` o `testing` |
| `SECRET_KEY` | (inseguro) | Obligatoria en producción |
| `MONGO_URI` | `mongodb://localhost:27017` | Conexión a MongoDB local o Atlas |
| `MONGO_DB_NAME` | `recoradar` | Nombre de la base |
| `ADMIN_TOKEN` | vacío | Habilita `/admin/sync`; vacío = deshabilitado |
| `HISTORY_RETENTION_DAYS` | `90` | Días de levantes guardados |
| `ESTIMATE_WINDOW_DAYS` | `56` | Ventana móvil de la estimación |
| `GEOCODING_ENABLED` | `true` | Búsqueda de direcciones con Nominatim |
| `HTTP_RETRIES` | `3` | Intentos por cada pedido a los servidores de la IM |
| `ZONES_KML_URL` | mapa de la IM | KML de las zonas de Hogares Sustentables; vacío = no usarlas |
| `CLIENT_IP_HEADERS` | vacío | Cabeceras con la IP del visitante; solo detrás de un proxy (ver "Publicar en Render") |

La lista completa está en [.env.example](.env.example) y en [app/config.py](app/config.py).

## API

| Método y ruta | Descripción |
|---|---|
| `GET /` | Mapa Leaflet |
| `GET /healthz` | Chequeo de salud para el hosting (no consulta la base) |
| `GET /api/containers?bbox=minLon,minLat,maxLon,maxLat&circuit_id=&include_stale=1&limit=` | GeoJSON de contenedores (`$geoWithin`) |
| `GET /api/circuits?bbox=` | GeoJSON de polígonos de circuitos (`$geoIntersects` si hay `bbox`) |
| `GET /api/zones` | GeoJSON de las zonas de Hogares Sustentables, con los días y horarios que declara la IM |
| `GET /api/containers/<container_id>/estimate` | Franja estimada, tabla por día de semana y turno declarado |
| `POST /api/reports` | Reporte de usuario: `{"container_id", "report_type": "passed"\|"full"\|"empty", "note"?}` |
| `GET /api/geocode?q=` | Búsqueda de direcciones (Nominatim, con caché) |
| `GET /api/meta` | Qué datos hay cargados y de cuándo son |
| `POST /admin/sync?mode=full\|quick` | Dispara la ingesta en segundo plano (requiere token) |
| `GET /admin/sync/status` | Resultado de la última ingesta (requiere token) |

Los errores de `/api` y `/admin` siempre responden JSON: `{"error": {"code": "...", "message": "..."}}`.

Disparar una sincronización por HTTP (con `ADMIN_TOKEN` definido en `.env` y el servidor corriendo):

```powershell
Invoke-RestMethod -Method Post -Uri "http://localhost:5000/admin/sync?mode=quick" -Headers @{ "X-Admin-Token" = "EL-TOKEN-DE-TU-ENV" }
```

## De dónde salen los datos

Fuente: [catálogo de datos abiertos de la Intendencia de Montevideo](https://ckan.montevideo.gub.uy), División Limpieza.

| Recurso | Formato real | Uso en la app |
|---|---|---|
| `Contenedores_domiciliarios.zip` | CSV `;`, UTM 21S | Solo el turno declarado de cada circuito |
| `Circuitos_recoleccion.zip` | CSV `;`, polígonos WKT en UTM 21S | Zonas de los circuitos |
| Levantes de las últimas 24 horas | CSV, WGS84, se actualiza cada hora | Contenedores vigentes y "días sin levantar" |
| Levante contenedores (cuatrimestral) | CSV de ~140 MB, WGS84, foto diaria a las 06:00 | Historial de levantes con hora |

Cosas que no son obvias y condicionan el diseño:

- **`datastore_search` no funciona** para estos recursos (no están en el DataStore). Se usa `package_show` para descubrir las URLs vigentes y se baja el archivo entero.
- **Los circuitos son zonas (polígonos), no el recorrido del camión.**
- **No hay un identificador común** entre el dataset de contenedores (`GID`) y el de levantes (`cod_recorrido` + `posicion`). Los contenedores se toman del dataset de levantes; su id es `<circuito>-<posición>`, por ejemplo `B_DU_RM_CL_06-108`.
- **Solo contenedores y circuitos necesitan reproyección** de SIRGAS2000 / UTM 21S (EPSG:31981) a WGS84 (EPSG:4326). Se hace con `pyproj` y `shapely`.
- **El historial no trae eventos sino fotos diarias** con el campo `ult_levante`. Los levantes se deducen de los valores distintos de ese campo, así que si un contenedor se levanta dos veces en un día solo se ve la última.

### Zonas de Hogares Sustentables

En el [programa Hogares Sustentables](https://montevideo.gub.uy/tipo/area-tematica/ambiente/limpieza/programa-hogares-sustentables) la IM entrega contenedores para usar dentro de cada casa ("intradomiciliarios") o dentro del predio de una cooperativa, complejo o edificio ("intraprediales") y retira los de la calle. Esas zonas explican buena parte de los huecos sin contenedores del mapa, así que se dibujan como una capa aparte; al tocar una se ven los días y horarios de recolección que declara la IM.

- **No están en el CKAN.** La IM las mantiene a mano en un mapa de Google My Maps, que se baja como KML (`ZONES_KML_URL`). No tiene una licencia de datos abiertos declarada como el resto.
- **El formato es frágil:** nombres de campo con espacios de más, carpetas casi repetidas y valores de texto libre ("340 (entre las 5 zonas)"). Se guarda la fecha de entrega cuando se entiende y el resto como texto. Si la IM reorganiza el mapa puede hacer falta ajustar [app/services/zones.py](app/services/zones.py).
- **El mapa manda:** en cada sincronización completa las zonas se reemplazan por las del mapa. Si la descarga falla o viene vacía, se conservan las anteriores y el sync deja un aviso en vez de fallar.
- **Los días y horarios son declarados, no medidos.** La IM no publica levantes de estos contenedores, así que acá no hay franja estimada.
- Una zona recién entregada puede seguir mostrando contenedores de calle por unos días, hasta que la IM los retira y actualiza sus datos.
- **Un hueco fuera de estas zonas no implica contenedores en el hogar:** también puede ser zona rural, un parque o un área industrial.

## Cómo se calcula la franja

Código en [app/services/estimate.py](app/services/estimate.py).

1. Se toman los levantes del contenedor en los últimos `ESTIMATE_WINDOW_DAYS` días, oficiales y reportados por usuarios (los que caen a menos de una hora entre sí cuentan como uno).
2. Se "corta" el reloj en el hueco más grande sin levantes. Así un turno nocturno con levantes a las 23:50 y a las 00:10 queda junto en vez de partido en dos días.
3. Para cada día de la semana con 3 o más levantes se calcula el rango p25–p75 de la hora. Con 2 levantes se usa el rango de todos los días juntos. Con 1 solo se descarta por excepcional.
4. La franja nunca mide menos de 30 minutos.
5. Si no hay historial suficiente se muestra el turno declarado por la IM (por ejemplo 06 a 14 h), marcado como confianza baja.

La columna "Semanas" del popup es la proporción de semanas de la ventana en que hubo levante ese día.

## Modelo de datos (MongoDB)

- `containers`: `container_id`, `circuit_id`, `position`, `frequency` (turno declarado), `location` (Point, índice `2dsphere`), `days_without_pickup`, `status_at`, `in_live_feed`, `inactive`, `last_pickup_at`, `stale`, `updated_at`
- `circuits`: `circuit_id`, `name`, `municipio`, `frequency`, `geometry` (Polygon o MultiPolygon, índice `2dsphere`), `container_count`, `updated_at`
- `pickup_history`: `container_id`, `circuit_id`, `collected_at` (UTC), `weekday` (0 = lunes, hora de Montevideo), `local_minute`, `source` (`ckan` o `crowdsourced`). Índice único `(container_id, collected_at, source)` para el upsert idempotente, más índices de ventana móvil.
- `zones`: `zone_id` (derivado del tipo, el nombre y la ubicación: el mapa no trae uno), `name`, `kind` (`intradomiciliario` o `intrapredial`), `geometry`, `delivered_on` (`AAAA-MM-DD` o nulo), y como texto `households`, `removed_containers`, `equipment`, `mixed_pickup`, `recyclables_pickup`, `address`, `boundaries`, `recycling_points`
- `user_reports`: `container_id`, `circuit_id`, `reported_at`, `report_type`, `note`, `ip_hash`
- `geocode_cache`: resultados de Nominatim, con vencimiento a los 30 días (índice TTL)
- `sync_state`: estado de la última sincronización

Un contenedor queda `stale` (no se muestra salvo que se pida) cuando no figura en el feed en vivo y no tuvo levantes en 30 días.

## Estructura del proyecto

```
RecoRadar/
├── app/
│   ├── __init__.py          Fábrica de la app (create_app)
│   ├── config.py            Configuración por entorno
│   ├── db.py                Conexión a MongoDB e índices
│   ├── errors.py            Errores JSON uniformes
│   ├── cli.py               Comandos flask sync / init-db
│   ├── blueprints/
│   │   ├── main.py          GET /
│   │   ├── api.py           /api/...
│   │   └── admin.py         /admin/sync
│   ├── services/
│   │   ├── ckan.py          Cliente CKAN y descargas
│   │   ├── parsers.py       Lectura de los CSV de la IM
│   │   ├── zones.py         Lectura del KML de Hogares Sustentables
│   │   ├── geo.py           UTM 21S -> WGS84, geometrías
│   │   ├── ingest.py        Normalización y upsert
│   │   ├── estimate.py      Estimación estadística
│   │   ├── schedule.py      Interpretación del turno declarado
│   │   ├── geocode.py       Nominatim con caché y límite de uso
│   │   ├── mock.py          Datos de prueba
│   │   └── jobs.py          Ejecución de sincronizaciones
│   ├── templates/index.html
│   └── static/              css/app.css, js/app.js, favicon.svg y favicon.ico
├── tests/
├── .github/workflows/       sync.yml (actualiza Atlas) y ci.yml (tests)
├── wsgi.py                  Punto de entrada
├── gunicorn.conf.py         Servidor de producción (Linux)
├── render.yaml              Definición del servicio en Render
├── .python-version          Versión de Python para el hosting
├── requirements.txt
├── .env.example             Plantilla de configuración
├── .flaskenv                FLASK_APP (sin secretos, va a git)
└── pytest.ini
```

## Limitaciones conocidas

- La estimación depende de la regularidad real del servicio. En contenedores con recolección irregular la franja es ancha y la confianza baja.
- El historial tiene un día de atraso y no registra más de un levante diario por contenedor.
- Las zonas de Hogares Sustentables salen de un mapa que la IM edita a mano, sin formato garantizado (ver "De dónde salen los datos"). De las islas de reciclables solo se muestra el texto de cada zona, no los puntos en el mapa.
- Tres circuitos del dataset de levantes no tienen polígono publicado: se pueden filtrar, pero no se dibuja su zona.
- El anti-spam de reportes es básico: tope por IP (5 cada 10 minutos) y deduplicación del mismo reporte por 15 minutos. Detrás de un proxy inverso hay que definir `CLIENT_IP_HEADERS` para ver la IP real.
- `flask run` es un servidor de desarrollo. En producción se usa gunicorn, que solo corre en Linux (ver "Publicar en Render").
- El límite de 1 consulta por segundo a Nominatim se aplica por proceso. Las búsquedas de direcciones se envían a ese servicio de OpenStreetMap.
- Leaflet y el plugin de clusters se cargan desde el CDN unpkg (con verificación de integridad), así que el navegador necesita Internet aun con datos mock.

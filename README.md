# gis_EF5_Rain

Descarga precipitación IMERG, la convierte a milímetros por intervalo y calcula
acumulados espaciales para EF5. Los resultados se guardan como NetCDF y CSV; la
salida asociada a IDs de EF5 puede cargarse en PostgreSQL con el proyecto
[`gis_EF5_Data`](../gis_EF5_Data/README.md).

## Requisitos

- Python 3.11 recomendado.
- Conda o Miniforge, especialmente para instalar GDAL.
- Acceso de red al servidor IMERG y a la base PostgreSQL configurada.
- Un correo autorizado para autenticarse con el servicio IMERG.

Crear el entorno desde la raíz del repositorio:

```bash
conda create -n precip_accum --override-channels -c conda-forge \
  python=3.11 numpy pandas xarray dask rasterio netcdf4 matplotlib \
  requests beautifulsoup4 gdal psycopg2 pyparsing
conda activate precip_accum
```

`run_accum.py` también importa utilidades locales del repositorio. Ejecútelo
desde la raíz para que las rutas de entrada y salida relativas sean consistentes.

## Configuración

### Descarga IMERG y recorte espacial

Los valores que controla el script están al inicio de [`run_accum.py`](run_accum.py):

| Variable | Descripción |
| --- | --- |
| `local_timezone` | Zona horaria fija usada en los nombres y columnas locales de salida. El valor actual es GMT-04:00. |
| `email_gpm` | Correo usado como usuario y contraseña HTTP para el servidor IMERG. Use el correo autorizado por el servicio. |
| `server` | URL base del directorio IMERG Early GIS. |
| `precipFolder` | Carpeta temporal para los GeoTIFF descargados y procesados. |
| `qpf_store_path` | Carpeta donde el descargador busca archivos sustitutos cuando faltan intervalos IMERG. |
| `xmin`, `ymin`, `xmax`, `ymax` | Extensión de descarga/procesamiento que recibe `get_new_precip`, en grados geográficos. |
| `bbox` de `read_imerg` | Extensión final de análisis, como `(oeste, sur, este, norte)`. Actualmente limita los datos a Cuba y alrededores. |
| `accumulation_hours` | Duración del acumulado. El script consulta `mod_ef5.nom_config_rain` y procesa cada valor activo de la columna `acumulado`. |
| `pixel_id_map_path` | CSV que relaciona los puntos EF5 con coordenadas; actualmente `pixel_id_map_4km.csv`. Debe tener columnas `ID`, `lat` y `lon`. |
| `output_dir` | Carpeta por duración del acumulado, actualmente `results/imerg_early/<horas>h`. |

La conexión PostgreSQL se define en `file_utils/Config.py`, en `DB_CONFIG`
(`dbname`, `user`, `password`, `host` y `port`). Mantenga las credenciales fuera
de documentación pública y use los mecanismos de configuración segura de su
entorno de despliegue.

El descargador `get_new_precip` recibe `current_timestamp` (hora UTC de
referencia), `ppt_server_path` (servidor), `precipFolder` (destino),
`email` (autenticación), `HindCastMode` (modo histórico), `qpf_store_path`
(respaldo de archivos), los cuatro límites geográficos y, opcionalmente,
`system_start_time` (inicio UTC de warmup). El script actual pasa
`HindCastMode=False` y no especifica `system_start_time`.

## Lógica de procesamiento

1. Redondea la hora actual a la hora local y obtiene su equivalente UTC.
2. Vacía el contenido de `precipFolder` (la función rechaza rutas fuera del
   directorio de trabajo del proyecto).
3. `get_new_precip` descarga los intervalos IMERG disponibles de 30 minutos,
   recorta la extensión de descarga y puede recuperar archivos faltantes desde
   `qpf_store_path`. Si no puede formar una ventana inicial completa de 24
   horas, el proceso falla explícitamente.
4. `read_imerg` ordena los TIFF por hora, comprueba que compartan la misma
   cuadrícula EPSG:4326, interpreta sus marcas temporales y aplica el `bbox`.
   No reproyecta ni interpola la cuadrícula.
5. `to_interval_mm` convierte los valores a precipitación en milímetros por
   intervalo. Para el producto IMERG Early original se usan `units="mm"`,
   `input_kind="interval"` y `value_scale=0.1`.
6. Lee de PostgreSQL los acumulados activos (`dir`, `acumulado`) en
   `mod_ef5.nom_config_rain`. Calcula cada duración configurada y genera el
   mapa de la primera ventana.
7. Guarda la serie original y, si existe el mapa de IDs, asigna a cada punto
   el valor de la celda IMERG más cercana y guarda otra serie con prefijo
   `precipitation_pixel_id_map`.

Los acumulados son ventanas fijas de intervalos completos. Una celda con algún
intervalo faltante queda como `NaN`; no se rellena con cero ni se extrapola.

## Archivos de salida

Para una duración de 24 horas, la carpeta `results/imerg_early/24h/` contiene:

- `precipitation.nc` y `precipitation_pixel_id_map.nc`: campos acumulados y
  cobertura temporal.
- `precipitation.grid_values.csv` y
  `precipitation_pixel_id_map.grid_values.csv`: una fila por punto y ventana.
  La versión de IDs incluye `ID`, `lat`, `lon`, `start_UTC`, `end_UTC`,
  `start_local`, `end_local`, `accumulation_hours` y `accumulation_mm`.
- `*.summary.csv`: resumen de cada ventana, con celdas completas, valores
  mínimo/máximo y nombre del NetCDF.
- `*.settings.json`: parámetros y atributos de la ejecución.
- Archivos `.png` por ventana si se invoca `save_accumulations` con
  `save_figures=True`. El script actual solo grafica la primera ventana.

## Ejecución

Desde la raíz del repositorio:

```bash
conda activate precip_accum
python run_accum.py
```

El programa registra errores y actividad en consola y en `logs/`. Requiere
conectividad con PostgreSQL porque las duraciones se leen de la configuración
activa de la base.

### Ejemplo de uso de la API de acumulación

Para procesar TIFF existentes sin ejecutar la descarga ni consultar la base:

```python
from pathlib import Path

import precipitation_accumulation as precip

tiffs = sorted(Path("precip").glob("*.tif"))
raw = precip.read_imerg(
    tiffs,
    frequency_minutes=30,
    timestamp_position="end",
    nodata_value=29999,
    bbox=(-85.0, 19.8, -74.0, 23.3),
)
interval_mm = precip.to_interval_mm(
    raw,
    units="mm",
    frequency_minutes=30,
    input_kind="interval",
    value_scale=0.1,
)
result = precip.accumulate_precipitation(interval_mm, hours=6)
precip.save_accumulations(
    result,
    "results/manual/6h",
    prefix="precipitation",
    pixel_id_map="pixel_id_map_4km.csv",
)
```

Parámetros importantes de la API:

- `read_imerg(paths, frequency_minutes=30, timestamp_position="end",
  time_regex=..., time_format=..., bbox=None, nodata_value=None)`: `paths`
  acepta uno o varios TIFF; `timestamp_position` indica si la marca del nombre
  corresponde al inicio o al final del intervalo.
- `to_interval_mm(data, units, frequency_minutes, input_kind="auto",
  value_scale=1.0, value_offset=0.0, negative_tolerance_mm=1e-5)`: convierte
  tasas o cantidades al intervalo. `input_kind` admite `auto`, `rate`,
  `interval`, `cumulative` y `grib_accumulation`. No aplique `value_scale=0.1`
  dos veces a TIFF que ya estén escalados.
- `accumulate_precipitation(interval_mm, hours, frequency_minutes=None,
  start=None, end=None)`: suma ventanas completas; `start` y `end`, si se
  especifican, deben estar alineados con los intervalos.
- `save_accumulations(result, output_dir, prefix="precipitation",
  save_figures=False, pixel_id_map=None, local_timezone=...)`: exporta NetCDF,
  CSV, resumen y configuración; el mapa de IDs es opcional.

## Integración con gis_EF5_Data

1. Ejecute `run_accum.py` para generar los CSV en `results/imerg_early/<horas>h`.
2. Configure `PATH_BASE_RAIN` en `gis_EF5_Data/common/Config.py` para que apunte
   a `gis_EF5_Rain/results`. Su valor actual es relativo al directorio desde el
   que se ejecuta el handler.
3. Configure los directorios y duraciones activos de `mod_ef5.nom_config_rain`.
4. Ejecute `HandlerRain.py` desde el repositorio de datos; consulte su README
   para el mapeo de campos y las tablas de destino.

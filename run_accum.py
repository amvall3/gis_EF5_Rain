from datetime import datetime as dt, timedelta, timezone

import file_utils.CoreManagerRain as CoreManagerRain
import file_utils.Utils as Utils
from file_utils.Config import DB_CONFIG
import file_utils.DBManager as DBManager
from file_utils.file_handling import clear_folder_contents, newline
import precipitation_accumulation as precip

from pathlib import Path

from qpe_utils.imerg_retrieve import get_new_precip

local_timezone = timezone(timedelta(hours=-4), name="GMT-04:00")
currentTimeLocal = dt.now(local_timezone).replace(minute=0, second=0, microsecond=0)
currentTime = currentTimeLocal.astimezone(timezone.utc)
email_gpm = 'vrobledodelgado@uiowa.edu'
server = 'https://jsimpsonhttps.pps.eosdis.nasa.gov/imerg/gis/early/'
precipFolder = "precip/"
qpf_store_path = 'qpf_store/'
xmin = -101.0
xmax = -49.2
ymin = 3.5
ymax = 39.5

try:
    print("=== Iniciando acumulacion de precipitacion ===")
    print(f"Hora local (GMT-04:00): {currentTimeLocal.isoformat()}")
    print(f"Hora UTC equivalente: {currentTime.isoformat()}")
    print(f"Limpiando el contenido de '{precipFolder}'...")
    clear_folder_contents(precipFolder)
    print(f"Buscando y descargando una ventana IMERG completa de 24 horas desde {server}")
    get_new_precip(currentTime, server, precipFolder, email_gpm, False, qpf_store_path, xmin, ymin, xmax, ymax)
    newline(1)
    precip_paths = sorted(Path(precipFolder).glob("*.tif"))
    print(f"Descarga finalizada. Se encontraron {len(precip_paths)} archivos TIFF.")

    # Read the original IMERG Early TIFFs.
    print("Leyendo y recortando los archivos IMERG...")
    raw = precip.read_imerg(
        precip_paths,
        frequency_minutes=30,
        nodata_value=29999,
        bbox=(-85.0, 19.8, -74.0, 23.3),
    )

    # Convert raw values to millimeters per interval.
    print("Convirtiendo la precipitacion a milimetros por intervalo...")
    rain_mm = precip.to_interval_mm(
        raw,
        units="mm",
        frequency_minutes=30,
        input_kind="interval",
        value_scale=0.1,
    )

    db = DBManager.DBManager(**DB_CONFIG)
    if db.conectar():
        configs = CoreManagerRain.obtener_config(db)
        if configs:
            for config in configs:
                accumulation_hours = config["acumulado"]
                if accumulation_hours:
                    # Calculate accumulations.
                    print(f"Calculando la acumulacion de {accumulation_hours:g} horas...")
                    results = precip.accumulate_precipitation(rain_mm, hours=accumulation_hours)
                    results.attrs["run_time_local"] = currentTimeLocal.isoformat()
                    results.attrs["run_time_UTC"] = currentTime.isoformat()

                    # Plot the first accumulation window.
                    print("Generando el mapa de la primera ventana...")
                    precip.plot_accumulation(results, window=0)

                    # Save the results and figures.
                    output_dir = f"results/imerg_early/{accumulation_hours:g}h"
                    pixel_id_map_path = "pixel_id_map_4km.csv"
                    print(f"Guardando la salida original de IMERG en '{output_dir}'...")
                    precip.save_accumulations(results, output_dir, local_timezone=local_timezone)
                    if Path(pixel_id_map_path).is_file():
                        print(f"Asignando la lluvia IMERG mas cercana a cada ID de '{pixel_id_map_path}'...")
                        print(f"Guardando la salida aproximada en la malla de IDs en '{output_dir}'...")
                        precip.save_accumulations(
                            results,
                            output_dir,
                            prefix="precipitation_pixel_id_map",
                            pixel_id_map=pixel_id_map_path,
                            local_timezone=local_timezone,
                        )
                    else:
                        print(f"No se encontro '{pixel_id_map_path}'; no se genero la salida aproximada.")
                else:
                    Utils.log("⚠️  No se encontró acumulado en la configuración.", "WAR")
        else:
            Utils.log("⚠️  No se encontró configuración activa.", "WAR")
        db.cerrar()

except Exception as error:
    Utils.log("Error en el proceso principal.", "ERROR", error)

print("Proceso finalizado.", "INFO")

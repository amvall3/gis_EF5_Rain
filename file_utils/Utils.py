import traceback
from datetime import datetime
from pathlib import Path

def log(mensaje: str, tipo: str = "INFO", exception: Exception = None):
    ahora = datetime.now()

    # Crear carpeta logs si no existe
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)

    # Archivo del día: logs/2026-10-23.log
    log_file = log_dir / f"{ahora:%Y-%m-%d}.log"

    linea = f"[{ahora:%Y-%m-%d %H:%M:%S}] [{tipo.upper()}] {mensaje}"

    if exception:
        linea += f"\n{str(exception)}"
        linea += f"\n{traceback.format_exc()}"

    # Consola
    print(linea)

    # Archivo
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(linea)
        f.write("\n\n")

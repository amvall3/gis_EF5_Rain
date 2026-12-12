from typing import List
from pyparsing import Dict

def obtener_config(db) -> List[Dict]:
    query = """
    SELECT
    dir,
    acumulado
    FROM mod_ef5.nom_config_rain
    Where activo
    """
    resultados = db.seleccionar(query)
    
    return resultados


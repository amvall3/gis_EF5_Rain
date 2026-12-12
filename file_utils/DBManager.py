import psycopg2

class DBManager:
    """Gestor mínimo de base de datos PostgreSQL."""
    
    def __init__(self, dbname, user, password, host='localhost', port=5432):
        self.config = {
            'dbname': dbname,
            'user': user,
            'password': password,
            'host': host,
            'port': port
        }
        self.conn = None
        self.cursor = None
    
    def conectar(self):
        """Conecta a la base de datos."""
        try:
            self.conn = psycopg2.connect(**self.config)
            self.cursor = self.conn.cursor()
            return True
        except Exception as e:
            raise e
    
    def cerrar(self):
        """Cierra la conexión."""
        if self.cursor:
            self.cursor.close()
        if self.conn:
            self.conn.close()
    
    def ejecutar(self, sql, params=None):
        """Ejecuta una consulta SQL."""
        try:
            self.cursor.execute(sql, params or ())
            self.conn.commit()
            return True
        except Exception as e:
            self.conn.rollback()
            raise e
    
    def seleccionar(self, sql, params=None):
        """Ejecuta una consulta SELECT y retorna resultados."""
        try:
            self.cursor.execute(sql, params or ())
            columnas = [desc[0] for desc in self.cursor.description]
            resultados = self.cursor.fetchall()
            return [dict(zip(columnas, fila)) for fila in resultados]
        except Exception as e:
            raise e
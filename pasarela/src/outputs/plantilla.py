"""Plantilla de salida: copiar este fichero como src/outputs/<protocolo>.py y cambiar lo marcado con ►.

Esta plantilla funciona tal cual, para ver el mecanismo entero: al conectarse un cliente TCP le envía una línea
de texto por señal con su valor actual y cierra. No es un protocolo de verdad (no delimita peticiones ni
respuestas): solo enseña las piezas. Probarla con la pasarela en marcha:

    [salidas] activas = mqtt, opcua, modbus, plantilla      (en config/pasarela.ini; se aplica en directo)
    nc 127.0.0.1 9999                                        (en el contenedor: publicar el puerto en compose.yml)

Guía completa, con lo que hay que hacer en cada sitio: docs/nueva_salida.md.
"""
from __future__ import annotations

try:
    from .base import SalidaBase              # como paquete: outputs.plantilla
except ImportError:
    from base import SalidaBase               # src/outputs en sys.path (pruebas)


class SalidaPlantilla(SalidaBase):
    nombre = "plantilla"                       # ► el nombre de la salida (el mismo que en [salidas] activas)
    # modo_buzon = "cola"                      # ► si hace falta cada cambio y no solo el último de cada señal
    # escuchar_cambios = False                 # ► si el protocolo solo responde preguntas (como Modbus)

    def __init__(self, opciones=None):
        super().__init__(opciones)
        # ► Opciones de [salida.<nombre>] del INI: llegan como texto, se convierten aquí
        self.puerto = int(self.opciones.get("puerto", 9999))
        self.host = self.opciones.get("host", "0.0.0.0")
        self.ultimas: dict = {}                # copia propia, si el protocolo la necesita

    # --- ciclo de vida -------------------------------------------------------
    def al_arrancar(self, estado):
        """Estado inicial (path -> Signal) y arranque del servidor del protocolo."""
        self.ultimas.update(estado)
        self.puerto = self.servidor_tcp(self.atender, self.puerto, self.host)

    def al_cambiar(self, lote):
        """Cambios del núcleo. Aquí se traducirían al protocolo (enviar a suscriptores, actualizar nodos...)."""
        for s in lote:
            self.ultimas[s.path] = s

    def al_parar(self):
        self.ultimas.clear()                   # el servidor TCP lo cierra la base

    # --- protocolo -----------------------------------------------------------
    def atender(self, sock, direccion):
        """Un cliente, en su propio hilo. ► Aquí va el protocolo: leer peticiones y responder.
        Para leer un mensaje de tamaño conocido: recibir_exacto(sock, n) de outputs.base."""
        self.contar("peticiones")
        for path, s in sorted(self.todas().items()):   # o self.leer(path) para una sola señal
            # ► La calidad tiene que verse en el protocolo: un BAD no se presenta como un valor bueno (regla 5)
            sock.sendall(f"{path} {s.value} {s.quality} {s.ts_origin}\n".encode())

    def contadores_propios(self):
        return {"senales": len(self.ultimas)}  # ► contadores del protocolo (salen en /salud)


def crear(opciones: dict, base: str) -> SalidaPlantilla:
    """Lo que llama la pasarela. `opciones`: la sección [salida.<nombre>] del INI; `base`: carpeta del INI,
    para resolver rutas relativas de ficheros (como hace Modbus con su mapa)."""
    return SalidaPlantilla(opciones)

"""Servidor NTP mínimo: da a los PLC de la planta la hora de este equipo. Explicado en docs/servidor_ntp.md."""
import socket
import struct
import time

DE_1900_A_1970 = 2208988800  # NTP cuenta los segundos desde 1900; time.time(), desde 1970


def hora_ntp(t):
    return struct.pack("!II", int(t) + DE_1900_A_1970, int(t % 1 * 2**32))


s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind(("0.0.0.0", 123))
while True:
    peticion, cliente = s.recvfrom(1024)
    if len(peticion) < 48 or not cliente[0].startswith("172.21."):
        continue  # solo la red de la planta
    llegada = time.time()
    cabecera = bytes([peticion[0] & 0x38 | 4, 2, 6, 0xEC]) + bytes(8) + b"LOCL"
    s.sendto(cabecera + hora_ntp(llegada) + peticion[40:48] + hora_ntp(llegada) + hora_ntp(time.time()), cliente)

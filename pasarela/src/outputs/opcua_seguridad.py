"""Seguridad de la salida OPC UA: certificado del servidor y clientes de confianza (tarea 2.5).

En OPC UA cada aplicación tiene su certificado. El canal se abre con los dos (servidor y cliente): así se firma y se
cifra todo, y cada lado sabe con quién habla. Que el canal esté cifrado no basta: cualquiera puede fabricarse un
certificado. Por eso el servidor solo admite a los clientes cuyo certificado esté en la carpeta de confianza.

    clave y certificado del servidor    se crean solos la primera vez; la clave no sale de su carpeta (permisos 600)
    carpeta de confianza                un fichero .der/.pem/.crt por cliente admitido; se lee en cada conexión, así
                                        que añadir o borrar un fichero vale para la siguiente, sin reiniciar
    carpeta de rechazados               copia de los certificados no admitidos, para poder aprobarlos

La comparación es por certificado exacto, no por quién lo firma: los autofirmados de OPC UA van marcados como CA, y
aceptar lo que firmen dejaría que un cliente admitido admitiera a otros.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from asyncua import ua
from asyncua.common.utils import ServiceError
from asyncua.crypto.cert_gen import dump_private_key_as_pem, generate_private_key, generate_self_signed_app_certificate
from asyncua.crypto.permission_rules import User, UserRole
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID

log = logging.getLogger("salida_opcua.seguridad")

EXTENSIONES = (".der", ".pem", ".crt", ".cer")
MAX_RECHAZADOS = 50      # que un cliente no pueda llenar el disco a base de certificados nuevos
DIAS_VALIDEZ = 3 * 365
DIAS_AVISO = 30


def huella(cert: x509.Certificate) -> str:
    return cert.fingerprint(hashes.SHA256()).hex()


def nombre_de(cert: x509.Certificate) -> str:
    cn = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
    return str(cn[0].value) if cn else "sin nombre"


def cargar_certificado(ruta: Path) -> x509.Certificate:
    datos = ruta.read_bytes()
    return x509.load_pem_x509_certificate(datos) if b"-----BEGIN" in datos else x509.load_der_x509_certificate(datos)


def asegurar_certificado(cert: Path, clave: Path, uri: str, nombre: str, equipos: list[str],
                         servidor: bool = True) -> x509.Certificate:
    """Devuelve el certificado de la aplicación; si no existen ni él ni su clave, crea los dos."""
    if cert.exists() != clave.exists():
        raise ValueError(f"falta la pareja: {cert} y {clave} tienen que existir los dos o ninguno")
    if not cert.exists():
        privada = generate_private_key()
        alternativos: list[x509.GeneralName] = [x509.UniformResourceIdentifier(uri)]   # lo exige OPC UA
        for e in equipos:
            try:
                alternativos.append(x509.IPAddress(ipaddress.ip_address(e)))
            except ValueError:
                alternativos.append(x509.DNSName(e))
        uso = ExtendedKeyUsageOID.SERVER_AUTH if servidor else ExtendedKeyUsageOID.CLIENT_AUTH
        nuevo = generate_self_signed_app_certificate(privada, nombre, {"organizationName": "MUAECI Grupo 4"},
                                                     alternativos, [uso], days=DIAS_VALIDEZ)
        for ruta in (cert, clave):
            ruta.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(clave, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(dump_private_key_as_pem(privada))
        cert.write_bytes(nuevo.public_bytes(Encoding.DER))
        log.info("creado el certificado %s (%s)", cert, nombre)
    actual = cargar_certificado(cert)
    queda = actual.not_valid_after_utc - datetime.now(timezone.utc)
    if queda < timedelta(days=DIAS_AVISO):
        log.warning("el certificado %s caduca el %s: borrar %s y %s para crear otro", cert,
                    actual.not_valid_after_utc.date(), cert.name, clave.name)
    return actual


class Confianza:
    """Decide qué clientes entran. asyncua la consulta en dos momentos:

    - validar()   al crear la sesión, con el certificado que el cliente declara. Permite dar el error exacto, pero
                  asyncua se la salta si el cliente no declara ninguno.
    - get_user()  al activarla, con el certificado que de verdad abrió el canal. Es la que no se puede evitar.
    """

    def __init__(self, confianza: Path, rechazados: Path | None = None):
        self.confianza, self.rechazados = confianza, rechazados
        self.no_admitidos = 0
        self._avisados: set[str] = set()

    def admitidos(self) -> dict[str, str]:
        """huella -> nombre del fichero, leído de la carpeta en este momento."""
        vistos: dict[str, str] = {}
        for ruta in sorted(self.confianza.glob("*")):
            if ruta.suffix.lower() in EXTENSIONES:
                try:
                    vistos[huella(cargar_certificado(ruta))] = ruta.name
                except (OSError, ValueError) as e:
                    self._avisar(ruta.name, "certificado ilegible en la carpeta de confianza: %s (%s)", ruta, e)
        return vistos

    def motivo_rechazo(self, cert: x509.Certificate) -> int | None:
        """Código de estado OPC UA por el que no se admite, o None si se admite."""
        ahora = datetime.now(timezone.utc)
        if huella(cert) not in self.admitidos():
            return ua.StatusCodes.BadCertificateUntrusted
        if not cert.not_valid_before_utc <= ahora <= cert.not_valid_after_utc:
            return ua.StatusCodes.BadCertificateTimeInvalid
        return None

    async def validar(self, cert: x509.Certificate, aplicacion: ua.ApplicationDescription) -> None:
        motivo = self.motivo_rechazo(cert)
        if motivo is None:
            try:
                san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                uris = san.get_values_for_type(x509.UniformResourceIdentifier)
            except x509.ExtensionNotFound:
                uris = []
            if aplicacion.ApplicationUri not in uris:
                motivo = ua.StatusCodes.BadCertificateUriInvalid
        if motivo is not None:
            self._rechazar(cert, motivo)
            raise ServiceError(motivo)

    def get_user(self, iserver, username=None, password=None, certificate=None) -> User | None:
        """Nunca da el papel de administrador: en asyncua ese papel puede escribir en cualquier nodo (O1)."""
        if not certificate:              # None o vacío, según cómo abra el canal
            self.no_admitidos += 1       # canal abierto sin certificado: asyncua lo permite para descubrir endpoints
            self._avisar("sin certificado", "cliente no admitido: intenta abrir sesión sin cifrar ni certificado")
            return None
        cert = certificate if isinstance(certificate, x509.Certificate) else x509.load_der_x509_certificate(certificate)
        motivo = self.motivo_rechazo(cert)
        if motivo is not None:
            self._rechazar(cert, motivo)
            return None
        return User(role=UserRole.User, name=nombre_de(cert))

    def _rechazar(self, cert: x509.Certificate, motivo: int) -> None:
        self.no_admitidos += 1
        h = huella(cert)
        destino = ""
        if self.rechazados is not None and motivo == ua.StatusCodes.BadCertificateUntrusted:
            try:
                self.rechazados.mkdir(parents=True, exist_ok=True)
                ruta = self.rechazados / f"{h[:16]}.der"
                if not ruta.exists() and sum(1 for _ in self.rechazados.iterdir()) < MAX_RECHAZADOS:
                    ruta.write_bytes(cert.public_bytes(Encoding.DER))
                destino = f"; copia en {ruta}" if ruta.exists() else ""
            except OSError as e:
                log.warning("no se puede guardar el certificado rechazado: %s", e)
        self._avisar(h, "cliente no admitido: %r, huella %s (%s)%s", nombre_de(cert), h[:16],
                     ua.StatusCode(motivo).name, destino)

    def _avisar(self, clave: str, texto: str, *datos) -> None:
        """Una vez por certificado: un cliente que reintenta cada segundo no debe llenar el registro."""
        if clave not in self._avisados and len(self._avisados) < 1000:
            self._avisados.add(clave)
            log.warning(texto, *datos)


class SoloLectura:
    """Gestor de usuarios sin certificados (seguridad = ninguna): todos son usuarios normales, nadie administra."""

    def get_user(self, iserver, username=None, password=None, certificate=None) -> User:
        return User(role=UserRole.User)

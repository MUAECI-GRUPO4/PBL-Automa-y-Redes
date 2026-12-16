# Salida OPC UA (2.5)

Publica cada `Signal` del núcleo como una variable OPC UA de solo lectura. Implementa `OutputConnector` ([contratos.md §2](contratos.md)): solo usa `subscribe()` y `snapshot()` del núcleo, así que no depende de cómo llegan los datos al núcleo.

| Fichero | Qué es |
|---|---|
| `src/outputs/opcua.py` | `SalidaOpcua`, el conector |
| `src/outputs/opcua_seguridad.py` | Certificado del servidor y clientes de confianza |
| `tools/opcua/cliente_opcua.py` | Cliente de prueba con certificado: leer, suscribirse e intentar escribir |
| `tools/opcua/test_salida_opcua.py` | Pruebas con un núcleo falso, un servidor y un cliente OPC UA reales |

## Uso

```python
from outputs.opcua import SalidaOpcua

salida = SalidaOpcua({"endpoint": "opc.tcp://0.0.0.0:4840/pasarela/"})
salida.start(core)   # cualquier objeto que cumpla Core (subscribe, snapshot)
...
salida.stop()
```

`start()` arranca el servidor asyncua en un hilo propio con su bucle y vuelve cuando ya acepta clientes. `subscribe()` puede llamar al callback desde cualquier hilo: los valores se encolan y, si llegan varios seguidos de la misma señal, solo se escribe el último. `health()` devuelve los contadores de la salida.

## Espacio de direcciones

Espacio de nombres `urn:muaeci-grupo4:pasarela` (su índice lo da el servidor; los clientes lo buscan por URI).

```
Objects/Pasarela/
  planta/estacion_a/nivel        NodeId ns=<i>;s=planta/estacion_a/nivel
    Unidad  (String)             del campo unit
    EngineeringUnits             la misma unidad en el formato estándar (EUInformation), si la señal tiene
    PlcId   (Int32)              del campo plc_id
  _estado/
    Nodos, Actualizaciones, Descartadas
```

- Las carpetas salen de los segmentos del `path`. Los nodos se crean con el primer valor que llega (el snapshot al arrancar trae todos los que ya existen).
- Tipo de la variable, fijado con el primer valor: `bool` a Boolean, `int` a Int32 (Int64 si no cabe), `float` a Double. Si después llega un valor que no encaja (por ejemplo un `float` en un Boolean), se descarta y se cuenta en `Descartadas`.
- `quality` GOOD a StatusCode `Good`; BAD a `Bad` (§4). Con `Bad` el cliente recibe el valor vacío (Null), porque un dato malo no es fiable; el tipo del nodo no cambia. `ts_origin` va en SourceTimestamp y la hora de escritura en ServerTimestamp.
- Solo lectura (O1): las variables no son escribibles y no hay métodos. Una escritura desde un cliente devuelve `BadUserAccessDenied`.
- Unidades: se escriben en el fichero de variables del PLC, entre corchetes al final de la línea (`fuerza = DB40.DBD0:real = 50 [kN]`). `EngineeringUnits` lleva el código UNECE de la unidad (°C, kN, bar...); las que no están en la tabla de `opcua.py` van solo con su texto.

## Seguridad

```
 cliente                                                     servidor (pasarela)
   │── GetEndpoints (sin cifrar: solo descubrir) ─────────────► │  ofrece solo SignAndEncrypt
   │── OpenSecureChannel: certificado del cliente ────────────► │  canal firmado y cifrado con los dos certificados
   │── CreateSession ─────────────────────────────────────────► │  ¿certificado en la carpeta? ¿vigente? ¿su URI?
   │── ActivateSession ───────────────────────────────────────► │  ¿el certificado que abrió el canal es de confianza?
   │◄─ leer, suscribirse (escribir: BadNotWritable) ──────────  │
```

| Qué | Cómo |
|---|---|
| Políticas | `Basic256Sha256` y `Aes256_Sha256_RsaPss`, siempre en modo firmar y cifrar |
| Certificado del servidor | Autofirmado, RSA 2048, 3 años. Se crea en el primer arranque; la clave privada (permisos 600) no sale de la carpeta `pki` |
| Clientes admitidos | Un fichero por cliente en la carpeta `clientes`. Se lee en cada conexión: añadir o borrar uno vale para la siguiente, sin reiniciar. Borrarlo no corta una sesión ya abierta |
| Clientes rechazados | Se registran, se cuentan en `/salud` y se guarda copia del certificado en `pki/rechazados` para poder aprobarlo |
| Usuarios | Ninguno: se identifica a la aplicación por su certificado. Nadie tiene papel de administrador |

Tres comportamientos de asyncua 2.2.0 que la salida corrige, cada uno con su prueba:

1. **Un usuario llamado `admin`, sin contraseña, podía escribir** en los nodos (O1). Nadie recibe ya ese papel.
2. El validador de certificados no se ejecuta si el cliente **no declara su certificado** al crear la sesión.
3. Aunque solo se ofrezcan políticas cifradas, acepta abrir un **canal sin cifrar**.

Los casos 2 y 3 se paran al activar la sesión, comprobando el certificado que de verdad abrió el canal.

### Admitir a un cliente

1. Conectarse una vez: el servidor lo rechaza con `BadCertificateUntrusted` y guarda su certificado.
2. Mirar en el registro el nombre y la huella, y **comprobar que son los de ese cliente**: cualquiera que lo intente deja ahí una copia.
3. Copiar ese fichero de `pki/rechazados` a la carpeta de clientes y volver a conectar.

Órdenes con Docker: `despliegue/README.md`. Al revés, el cliente debe confiar también en el certificado del servidor (UaExpert lo pregunta la primera vez).

### Captura de Wireshark (O4)

Con seguridad, la captura muestra el saludo, los certificados y que el contenido va cifrado. Para interpretar también los mensajes, hacer otra con `seguridad = ninguna` en la red aislada y volver a `certificados`. Las dos juntas enseñan qué aporta la seguridad.

## Configuración

Sección `[salida.opcua]` de `pasarela.ini` (`despliegue/config/`), que se pasa como diccionario al constructor. Todas las opciones tienen valor por defecto.

```ini
[salida.opcua]
endpoint = opc.tcp://0.0.0.0:4840/pasarela/
nombre = Pasarela PBL2 Grupo 4
uri_espacio = urn:muaeci-grupo4:pasarela
# cada cuánto se refresca Objects/Pasarela/_estado
periodo_estado_s = 1
# certificados (por defecto) o ninguna
seguridad = certificados
# clave y certificado del servidor, y copias de los rechazados
pki = pki/opcua
# certificados de los clientes admitidos (por defecto, <pki>/clientes)
clientes = opcua_clientes
# nombres e IP del servidor que van en su certificado. Para cambiarlos después: borrar servidor.der y
# servidor_clave.pem de pki y reiniciar (los clientes tendrán que volver a confiar en él)
equipos = localhost, 127.0.0.1
```

## Probar

Requiere Python 3.11 o superior (objetivo 3.14) y `requirements.txt`. Desde la carpeta `pasarela/`:

```sh
pip install -r requirements.txt
python tools/opcua/test_salida_opcua.py
```

Para ver los nodos, conectar un cliente OPC UA (por ejemplo UaExpert, o `tools/opcua/cliente_opcua.py`) al endpoint configurado.

## Pendiente

1. Probar con UaExpert: hasta ahora solo se ha probado con clientes asyncua.
2. Unidades de las señales de los PLC reales, en `config/variables/`. Ojo: `puente_nucleo.py` (`main.py`) no entiende los corchetes.

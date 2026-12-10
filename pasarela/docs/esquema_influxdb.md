# Esquema de InfluxDB (tarea 2.9, C2)

**Estado:** propuesta de DG para acordar en el grupo. Lo pendiente está en el [apartado 8](#8-por-acordar).
Cumple I4 (esquema justificado) e I5 (marca de origen). Parte del modelo `Signal` de [`contratos.md`](contratos.md).

## 1. Vista general

```mermaid
flowchart LR
    N[Núcleo<br/>de<br/>Datos] --> M[MQTT] --> A[Alimentador]
    A --> S[(señal)]
    A --> AL[(alarma)]
    A --> R[(recepción)]
    A --> P[(plc)]
    A --> SA[(salida)]
    A --> F[(alimentador)]
    S --> G1[Proceso]
    AL --> G2[Alarmas]
    R --> G3[Salud de las comunicaciones]
    P --> G3
    SA --> G3
    F --> G3
```

- **Measurement:** qué clase de dato es (como una tabla).
- **Tag:** texto indexado por el que se filtra. Cada combinación de tags crea una serie.
- **Field:** el valor medido. No está indexado y no crea series.

Todo va al bucket `planta`, con precisión de milisegundos.

## 2. Measurements

| Measurement | Tags | Fields | Marca de tiempo | Requisito |
|---|---|---|---|---|
| `senal` | `planta`, `estacion`, `senal` | `valor_b`, `valor_i` o `valor_f` (solo uno), `calidad`, `ts_rx` | `ts_origin` (PLC) | D1, I5 |
| `alarma` | `planta`, `estacion`, `senal`, `tipo` | `activa` | pasarela | D3, panel de alarmas |
| `recepcion` | `planta`, `estacion`, `senal` | `intervalo_ms`, `maximo_ms` | pasarela | D3 |
| `plc` | `planta`, `estacion` | `en_linea`, `recibidos`, `perdidos`, `duplicados`, `desordenados`, `rechazados` | pasarela | D2, O3 |
| `salida` | `protocolo` | `clientes`, `descartados` | pasarela | O3 |
| `alimentador` | (ninguno) | `escritos`, `pendientes`, `perdidos`, `latencia_ms` | alimentador | I2, O3 |

Tipos de los fields:

| Field | Tipo | Valores |
|---|---|---|
| `valor_b` | booleano | BOOL |
| `valor_i` | entero | BYTE, INT, DINT, TIME, WORD... |
| `valor_f` | real | REAL |
| `calidad` | entero | 1 = `GOOD`, 0 = `BAD` |
| `ts_rx` | entero | ms desde epoch UTC, llegada a la pasarela |
| `activa`, `en_linea` | booleano | |
| `intervalo_ms`, `maximo_ms`, `latencia_ms` | entero | ms |
| contadores | entero | acumulados desde el arranque |

Valores de `tipo` en `alarma`: `fuera_de_rango` (proceso); `tiempo_recepcion` y `perdida_plc` (comunicaciones).
Con ese tag, el panel separa los problemas de proceso de los de comunicaciones. En `perdida_plc`, `senal` vale `_plc`.

## 3. De `path` a tags

```
path  =  cplab / camara / estado_estacion/palet_en_posicion
         planta  estacion   senal (todo lo que queda)
```

El `path` canónico lo pone el núcleo. El alimentador **no renombra**: si lo hiciera, la señal no se llamaría igual en
InfluxDB que en las otras salidas (D1).

## 4. Ejemplos (line protocol)

```lp
senal,planta=cplab,estacion=camara,senal=estado_estacion/palet_en_posicion valor_b=true,calidad=1i,ts_rx=1795622400012i 1795622400000
senal,planta=cplab,estacion=prensa,senal=db_app_prensa/prensado_acumulado_ms valor_i=1500i,calidad=1i,ts_rx=1795622400015i 1795622400000
alarma,planta=cplab,estacion=camara,senal=estado_estacion/palet_en_posicion,tipo=tiempo_recepcion activa=true 1795622403100
alarma,planta=cplab,estacion=out,senal=_plc,tipo=perdida_plc activa=true 1795622403100
recepcion,planta=cplab,estacion=camara,senal=estado_estacion/palet_en_posicion intervalo_ms=104i,maximo_ms=300i 1795622405000
plc,planta=cplab,estacion=camara en_linea=true,recibidos=1200i,perdidos=3i,duplicados=0i,desordenados=1i,rechazados=0i 1795622405000
salida,protocolo=mqtt clientes=2i,descartados=0i 1795622405000
alimentador escritos=5000i,pendientes=0i,perdidos=0i,latencia_ms=85i 1795622405000
```

## 5. Decisiones y pruebas

Probado el 25 de noviembre de 2026 en InfluxDB 2.7.12, en un bucket temporal que ya está borrado.

| Decisión | Por qué | Prueba |
|---|---|---|
| Un field por tipo de valor | Un field no puede cambiar de tipo dentro de un measurement | `valor=1i` y después `valor=true`: **rechazado** (422, *field type conflict*). Con `valor_i` y `valor_b`: aceptados |
| `calidad` es field | Como tag duplica las series y parte la señal en dos líneas | 200 señales: **200 series** como field, **400** como tag |
| `ts_rx`, `seq` y contadores no son tags | Cambian en cada dato y crean series sin fin | `seq` como tag, 200 señales y 5 envíos: **1000 series** |
| La marca es `ts_origin` (I5) | Dice cuándo ocurrió, no cuándo se guardó | El mismo punto escrito 3 veces queda **una vez**: reenviar un lote es seguro (I2) |
| Al superar el tiempo máximo se escribe `alarma`, **no** `senal` | El `ts_origin` es el del último valor bueno | Repetir el punto con `calidad=0` **borró** la calidad buena original |
| Un 422 no se reintenta: se registra y se cuenta | InfluxDB guarda el resto del lote | Lote de 3 con uno malo: **guardados 2** |
| Se vigila el reloj del PLC | Una marca anterior a la retención no se guarda | Marca de hace 48 h con retención de 24 h: **rechazada** |

`planta` y `estacion` no añaden series, porque cada señal pertenece a una sola estación. `plc_id` y `unit` no se guardan:
el primero equivale a `estacion` y la segunda se pone en el panel.

## 6. Cardinalidad y volumen

Con las señales que envían hoy los cuatro PLC (PR 3):

| Qué se guarda en `senal` | Series | Valores por segundo |
|---|---|---|
| Todo, cada 100 ms | 3600 | 36 000 |
| Todo menos los elementos de array, cada 100 ms | 1576 | 15 760 |
| **Objetivo propuesto:** hasta 60 señales por estación, cada 1 s | 240 | 240 |

2024 de las 3600 señales son elementos de array, sobre todo bytes del RFID y de la imagen del palé.

Series totales con el objetivo: 240 (`senal`) + 240 (`recepcion`) + hasta 480 (`alarma`: dos tipos por señal)
+ 4 (`perdida_plc`) + 4 (`plc`) + 4 (`salida`) + 1 (`alimentador`) = **973 como máximo**. El número está acotado:
depende de la configuración, no del tiempo que lleve funcionando.

Periodos propuestos: `recepcion` (peor intervalo de la ventana), `plc`, `salida` y `alimentador`, cada 5 s; `alarma`, al cambiar.

## 7. Ausencia de datos visible

- Un PLC caído deja de escribir en `senal`: el hueco queda en los datos. En Grafana no se unen los huecos mayores que
  el tiempo máximo ni se usa `fill(usePrevious: true)`.
- `plc.en_linea` pasa a `false` y se activa `alarma` con `tipo=perdida_plc`.
- Por eso `senal` se escribe periódicamente **aunque el valor no cambie**: si solo se escribiera al cambiar, no se
  distinguiría un valor estable de un PLC caído.

## 8. Por acordar

1. **DL:** `path` canónico en minúsculas. Hoy llegan rutas como `cplab/out/db_app_out/entradas_app/Eje_z_arriba`, con
   mayúsculas y más niveles que `planta/estacion/senal`.
2. **DL:** qué devuelve `health()`. De ahí salen `plc`, `recepcion` y `salida`.
3. **DL y Automatización:** qué señales se publican y con qué periodo (D4). Entre las actuales no hay ninguna REAL, y el
   panel de proceso continuo necesita señales analógicas.
4. **Sergio:** que el mensaje MQTT lleve valor, `ts_origin`, `ts_rx` y calidad; y por qué topic llegan salud y alarmas.
5. **Quien programe los PLC:** sincronizar sus relojes (NTP). Sin eso, `ts_origin` y `latencia_ms` no valen.
6. Retención: 30 días, provisional.

# PLC_Out: variables esenciales para monitorizar

31 peticiones de 256. Basado en la lógica exportada el 01/12/2026. Sin probar en el PLC.

## E/S físicas (5, 100 ms), un byte = 8 señales

| Dirección | bit 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| IB0 | Eje_z_arriba | Eje_z_abajo | Gripper_abierto | Almacen_izq_lleno | Almacen_dch_lleno | Eje_referenciado | Motion_complete | Ready |
| IB1 | Boton_marcha | Boton_paro (NC) | Selector_modo | Boton_rearme | Sensor_ind_bien_pos | Seta_emergencia (NC) | Sensor_palet_izq | Sensor_palet_dch |
| IB42 | Sensor_ind_0 | Sensor_ind_1 | Sensor_ind_2 | Sensor_ind_3 | reservado (encoder) | reservado | reservado | Sensor_stopper_abajo |
| QB0 | Subir_cilindro | Bajar_cilindro | Abrir_freno | Abrir_garra | Activar_driver_motor | Bit_pos_0 | Bit_pos_1 | Iniciar_mov_driver_motor |
| QB1 | Led_marcha | Led_rearme | Led_ciclo_auto | Led_emergencia | Cinta_dch | Cinta_izq | Cinta_velocidad_baja | Bajar_stopper |

NC: a 1 en reposo, a 0 al pulsar.

## Secuencias (5, 100 ms)

| Variable | Valores |
|---|---|
| DB_App_out.Etapa_app | 0 reposo, 1-6 coger pieza, 7-8 mover, 9 esperar almacén libre, 10-14 soltar y terminar, 20-23 recolocar y referenciar, 24 espera rearme con pieza, 30 emergencia |
| DB_App_out.Posicion_objetivo | posición pedida al eje (0 a 3) |
| Est_DB_Gestor.Etapa_gestion | 0 espera palet, 1 leer RFID, 2 aplicación, 3 escribir RFID, 4 evacuar, 5 fin, 6 fallo RFID |
| Est_DB_Gestor.FB3_Cinta_Instance.Etapa_cinta | 0 parada, 1 avance, 3 palet en posición, 4-8 liberar y sacar |
| Est_DB_Gestor.FB4_RFID_Instance.Etapa_rfid | 0 reposo, 1-2 preparar, 3 y 7 leer, 4 y 9 escribir, 5 leído, 6 escrito, 8 error |

## Estado y alarmas (16, 200 ms)

Prefijo `Est_DB_Gestor.Estado_Estacion.`: Modo_auto, Ciclo_auto_activo, Ciclo_manual_activo, Emergencia,
Rearme_requerido, Rearme_requerido_gestion, Marcha_permitida, Estacion_cond_iniciales, Palet_en_posicion,
Palet_en_estacion, Rfid_error, Rfid_codigo_error.

Además: DB_App_out.App_rearme_requerido, DB_App_out.Pieza_en_garra, DB_App_out.Recuperando,
Est_DB_Gestor.FB3_Cinta_Instance.Aviso_lento.

## Producción (5, 500 ms)

DB_App_out.Out_hora_fin (cambia una vez por pieza terminada: sirve para contar), DB_App_out.Calidad_final
(1 buena, 2 mala), DB_App_out.Almacen_destino (1 izq, 2 dch), DB_App_out.Incompleta,
Est_DB_Gestor.FB3_Cinta_Instance.Palets_en_cinta.

## No usar

| Variable                                                  | Motivo                                                            |
| --------------------------------------------------------- | ----------------------------------------------------------------- |
| Registro_nuevo, Rearme, Palet_evacuado                    | duran un solo ciclo, el muestreo las pierde                       |
| App_terminada                                             | dura poco; usar Etapa_app y Out_hora_fin                          |
| App_alarma                                                | parpadea cada 500 ms; almacén lleno = Etapa_app 9 e IB0.3 o IB0.4 |
| Encoder_cuentas                                           | la lógica de la cinta nunca la escribe                            |
| Estado_Estacion.Ciclo_manual_terminado, Etapa_0 a Etapa_5 | no se usan en la lógica leída                                     |

## Comando

```
python3 servidor.py IB0=100 IB1=100 IB42=100 QB0=100 QB1=100 \
 DB_App_out.{Etapa_app,Posicion_objetivo}=100 \
 Est_DB_Gestor.Etapa_gestion=100 \
 Est_DB_Gestor.FB3_Cinta_Instance.Etapa_cinta=100 \
 Est_DB_Gestor.FB4_RFID_Instance.Etapa_rfid=100 \
 Est_DB_Gestor.Estado_Estacion.{Modo_auto,Ciclo_auto_activo,Ciclo_manual_activo,Emergencia,Rearme_requerido,Rearme_requerido_gestion,Marcha_permitida,Estacion_cond_iniciales,Palet_en_posicion,Palet_en_estacion,Rfid_error,Rfid_codigo_error}=200 \
 DB_App_out.{App_rearme_requerido,Pieza_en_garra,Recuperando}=200 \
 Est_DB_Gestor.FB3_Cinta_Instance.Aviso_lento=200 \
 DB_App_out.{Out_hora_fin,Calidad_final,Almacen_destino,Incompleta}=500 \
 Est_DB_Gestor.FB3_Cinta_Instance.Palets_en_cinta=500
```


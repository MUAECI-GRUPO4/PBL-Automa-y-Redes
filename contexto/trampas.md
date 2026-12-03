# Trampas conocidas (síntoma · causa · arreglo)

- **Temporizador SCL en S7-1500**: leer `.Q` o `.ET` también actualiza el temporizador; con `#T(IN := NOT #T.Q, ...)` y `IF #T.Q` el pulso se pierde y la lógica se congela · usar un Bool intermedio: `#T(IN := NOT #Tic, ...); #Tic := #T.Q; IF #Tic THEN`. El simulador no reproduce este fallo.
- **Tildes y eñes en comentarios SCL** rompen TIA · comentarios sin ellas.
- **`ResolveSymbols` no compila en 1512SP V2.9** y **`PEEK*` no sirve con DB optimizados** · usar `Serialize` y los nombres de variables.
- **TP700**: `DirectMovementAnimation` no se actualiza; `HorizontalMovementAnimation` por Openness necesita `XDelta`; WinCC Comfort XML rechaza `.` o `,` en `FormatPattern` (usar `ShiftDecimalPoint`).
- **Los bloques del proyecto ya no enlazan a tipos de librería** · se actualizan importando XML (quitando los textos en-US).
- **El conector de Drive rechaza ficheros grandes** (~7 MB): `.zal20` y zips se suben a mano.
- **Fuentes desfasadas respecto al PLC vivo** · antes de tocar un PLC, exportar la versión viva con Openness.
- **ufw y TCON** en el portátil de pruebas: abrir el puerto del UDP solo desde la subred de los PLC.

# Cierre de tarea (para cualquier IA)

Hazlo al terminar cada tarea o sesión que haya cambiado algo o descubierto algo, sin esperar a que te lo pidan. Si no hay nada duradero, no escribas nada.

1. **¿Qué es duradero?** Lo que otra IA o persona necesitaría saber y no se deduce del código ni de `git log`: una decisión y su motivo, un error con su causa y arreglo, qué se probó y qué no, qué queda pendiente.
2. **Dónde va** (añade al final, no reescribas lo ajeno; una línea o un apartado corto):
   - Decisión → `contexto/decisiones.md`: `AAAA-MM-DD · decisión · motivo · quién`.
   - Error o trampa → `contexto/trampas.md`: `- **síntoma** · causa · arreglo`.
   - Hecho, pendiente o sin probar → editar el apartado que toque de `contexto/estado.md` y la fecha de «Última revisión».
   - Cómo encajan las piezas (cambió la arquitectura) → `contexto/arquitectura.md`.
   - Siglas nuevas, norma de equipo o de estilo que vale para los dos repos → `contexto/comun/` y sincronizar (ver `como-usar-ia.md`).
   - Resumen de la sesión → `contexto/bitacora/AAAA-MM-DD-usuario-tema.md` (≈20 líneas: qué se hizo, decidió, queda y no se probó). Una nota nueva por sesión: nunca editar la de otro.
3. **Antes de escribir:** `rg` el tema en `contexto/` para no duplicar; si ya existe, corrígelo en su sitio. Si el contexto contradice al código o a un contrato, arregla el contexto y dilo.
4. **Formato:** corto, un hecho por línea, sin relatos. Sin claves, `.env`, DNI, correos ni rutas personales.
5. **Commit:** en la rama de la tarea, mismo PR que el código (`docs(ID): contexto de ...` si va aparte). Identidad Git de la persona; no abrir PR sin que lo pida.
6. **Dilo:** termina tu respuesta con una línea: «Contexto actualizado: <ficheros>» o «Sin cambios de contexto».

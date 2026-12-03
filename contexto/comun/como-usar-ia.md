# Cómo trabajar con la IA en estos repos (común)

Vale para cualquier asistente (Claude Code, Antigravity, Gemini, Codex, Cursor…). `AGENTS.md` de la raíz es la entrada; `CLAUDE.md` y `GEMINI.md` solo lo importan.

## Al empezar
1. Leer `AGENTS.md` y `contexto/comun/equipo-y-normas.md`.
2. Leer solo lo que el índice de `AGENTS.md` indique para la tarea (arquitectura, trampas, estado). No cargar todo el repo.
3. Crear la rama `pbl1/<ID>-tema` o `pbl2/<ID>-tema` desde `main`.

## Al terminar algo con valor duradero
Añadir **en el mismo PR** lo que otro asistente necesitaría saber, cada cosa en su fichero y corta:
- `decisiones.md`: `AAAA-MM-DD · decisión · motivo · quién` (solo se añade al final).
- `trampas.md`: error visto, síntoma, causa y arreglo.
- `estado.md`: qué está hecho y qué falta por ID de tarea, y qué no se ha probado en máquina.
- `bitacora/AAAA-MM-DD-usuario-tema.md`: lo que se hizo en la sesión (una nota por persona y sesión, para que no haya conflictos de merge).

## Qué no guardar
Claves, contraseñas, `.env`, certificados, DNI, correos, rutas personales, ni texto de enunciados con derechos. Lo que ya está en código o en Git no se repite: se enlaza.

## Formato y tamaño
Un hecho por apartado, ≈2 KB por fichero; si crece, partirlo. Enlazar a `docs/contratos.md` y al código en vez de copiarlos: **el contrato manda**; si el contexto lo contradice, se corrige el contexto y se avisa.

## Núcleo común
`contexto/comun/` es idéntico en los dos repos. No se edita a mano en uno solo: se cambia en `PBL-Vision-Robotica-y-Redes`, se ejecuta `tools/sync-contexto.sh <ruta del otro clon>` y se abre un PR en cada repo. Una GitHub Action avisa si divergen.

## Límites de la IA
Preguntar antes de: tocar código de otro compañero (cada app de la estación es suya), cambiar un contrato, subir a `main` o abrir un PR, borrar algo, o publicar material de la universidad. No inventar datos que no estén en el repo.

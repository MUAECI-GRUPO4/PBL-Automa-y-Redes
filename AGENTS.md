# AGENTS.md — PBL Automatización y Redes (PBL 2, MUAECI Grupo 4)

Contexto compartido para cualquier asistente de IA (y para las personas). Si eres una IA: léelo entero (es corto) antes de tocar nada.

## Qué es este repo
- **`CPLabCore/`**: librería global de TIA Portal V20 con lo común de una estación de la CP Lab (modos, emergencia, cinta, stopper, RFID, secuencia del palet), su guía (LaTeX y PDF), ejemplos de aplicación y simulador de pruebas.
- **`pasarela/`**: pasarela multiprotocolo de Redes entre los PLC (OT) y los sistemas superiores (IT): adquisición UDP, núcleo de datos, salidas, InfluxDB y Grafana. Contrato: `pasarela/docs/contratos.md`.

## Reglas duras
1. Español en todo lo que escribas; identificadores, rutas y errores literales.
2. Rama `pbl2/<ID>-tema`, commits `tipo(ID): descripción`. Nunca `push` a `main`; nunca abrir PR sin que la persona lo pida (avisa a tres compañeros).
3. Commits con la identidad Git de la persona que trabaja, no la de la IA. La política de atribución de IA está por decidir (`contexto/comun/equipo-y-normas.md`): no añadas `Co-Authored-By` salvo que la persona lo pida.
4. Repo público: nada de claves, `.env`, certificados, DNI, correos ni rutas personales.
5. El contrato manda: `pasarela/docs/contratos.md`. Si hay duda o contradicción, avisa; no inventes campos ni valores.
6. **No edites el código de otro compañero.** Las aplicaciones de Cámara, BackCover y Press son de sus autores: cambios mínimos y aislados, en un bloque propio aparte; antes de tocar un PLC, exportar la versión viva (las fuentes del repo pueden estar desfasadas).
7. SCL: comentarios sin tildes ni eñes, en minúsculas y solo en zonas clave (TIA se rompe con tildes).
8. Cambios mínimos; di siempre qué probaste y qué no. Todo lo de TIA falta por **descargar al PLC y probar en máquina**: no lo des por probado.
9. **Cierre obligatorio, sin que te lo pidan:** al terminar cada tarea o sesión, actualiza `contexto/` siguiendo `contexto/comun/cierre.md` (decisiones, trampas, estado, bitácora) en el mismo commit que el código, y acaba tu respuesta con «Contexto actualizado: <ficheros>» o «Sin cambios de contexto». `contexto/comun/` se puede ampliar, pero se sincroniza con el otro repo (`tools/sync-contexto.sh`).

## Qué leer según la tarea
| Tarea | Lee |
|---|---|
| Cualquiera, al empezar | `contexto/comun/equipo-y-normas.md`, `contexto/estado.md` |
| Entender cómo encaja todo | `contexto/arquitectura.md` |
| Algo no funciona / comportamiento raro | `contexto/trampas.md` (puede estar ya resuelto) |
| Por qué se hizo así | `contexto/decisiones.md` |
| Escribir documentos o código (SCL, HMI) | `contexto/comun/estilo.md` |
| Siglas | `contexto/comun/glosario.md` |
| Al terminar cualquier tarea | `contexto/comun/cierre.md` (o `/cierre` en Claude Code) |
| Retomar el trabajo de otra persona | `contexto/bitacora/` (las notas más recientes) |
| Librería de estación | `CPLabCore/README.md`, `CPLabCore/LEEME_tecnico.md` |
| Pasarela, datagrama UDP, InfluxDB | `pasarela/README.md`, `pasarela/docs/contratos.md` |

## Comandos útiles
- Simulador de la librería: `python3 CPLabCore/sim/test_libreria.py && python3 CPLabCore/sim/test_ejemplos.py` (48 comprobaciones; no sustituye probar en la maqueta).
- Guía de CPLabCore: `cd CPLabCore/doc && python3 gen_tablas.py && tectonic main.tex`.
- Núcleo común entre repos: `tools/sync-contexto.sh --check <ruta del clon de PBL-Vision-Robotica-y-Redes>`.

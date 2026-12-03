# Estilo (común a los dos repos)

- **Idioma:** español en documentación, comentarios de commit y mensajes al usuario. Identificadores, rutas, comandos y errores se dejan literales.
- **Citas y fuentes:** formato IEEE.
- **Informes y documentos técnicos:** cortos y al grano; unidades SI; figuras numeradas y referenciadas; trazabilidad entre requisito, decisión y prueba. Plantilla `IEEEtran` si es LaTeX.
- **Cambios pequeños:** hacer lo mínimo que resuelve la tarea; no refactorizar ni añadir opciones que nadie pidió. Si algo no está claro, preguntar antes de inventar.
- **Código:** nombres con significado (nada de letras sueltas), una función una idea. Python: la biblioteca estándar siempre que se pueda (el Python portable de Windows del laboratorio no trae librerías).
- **SCL (TIA Portal):** comentarios sin tildes ni eñes, en minúsculas y solo en zonas clave (TIA se rompe con tildes); constantes `IDX_` para los bytes del mapa.
- **HMI:** mismo estilo en todos los paneles; botones grandes, sin desplegables ni listas; solo etiquetas cortas y estados, sin textos de ayuda en pantalla (las explicaciones van en el informe).
- **Pruebas:** si el cambio toca un protocolo o un contrato, comprobarlo con el simulador o con el robot falso antes de subirlo; decir claramente qué se probó y qué no.

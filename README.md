# Asistente del Sueño

Aplicación web en español con FastAPI, autenticación, PostgreSQL y un asistente RAG que consulta `app/data/documento_sueno.pdf`. La interfaz y la API se sirven desde el mismo contenedor, por lo que `docker compose up --build` despliega ambas.

## Puesta en marcha

1. Para usar Bedrock localmente, configura un perfil AWS (se recomienda AWS IAM Identity Center/SSO), inicia sesión con `aws sso login --profile <perfil>` y define `AWS_PROFILE` y `AWS_REGION` en `.env`. No guardes claves AWS permanentes en el repositorio. Docker Compose monta `~/.aws` como solo lectura para que Boto3 use ese perfil.
2. Desde la raíz del proyecto, inicia PostgreSQL y habilita la extensión vectorial (el comando es idempotente y también sirve si ya tienes un volumen de datos):

   ```sh
   docker compose up -d db
   docker compose exec db psql -U usuario_sueno -d sueno_db -c "CREATE EXTENSION IF NOT EXISTS vector;"
   docker compose up --build
   ```

3. Abre <http://localhost:8000>. La API está en `/api/v1` y su estado en `/api/v1/health`.

El frontend es parte de la imagen `web`; no requiere un servidor de desarrollo ni dependencias JavaScript externas. PostgreSQL conserva usuarios, sus datos y los embeddings de la guía mediante pgvector. En el primer arranque, la aplicación genera e indexa los fragmentos del PDF con Amazon Titan Text Embeddings V2; necesita credenciales AWS con acceso a Bedrock y que PostgreSQL tenga habilitada la extensión `vector`. Para probar solo recuperación sin conectarse a AWS, usa `RAG_BACKEND=tfidf`; ese modo no genera respuestas. Los eventos de métricas descritos abajo se mantienen en memoria y se reinician al recrear el proceso.

## Perfil, seguimiento y recompensas

Al iniciar sesión, cada usuario puede guardar un nombre para mostrar, un rango de edad, un objetivo de horas y su zona horaria. El registro diario recoge fecha, duración, calidad percibida y despertares. Los datos se guardan por usuario en tablas separadas y las rutas de perfil, progreso y PDF requieren el token Bearer que devuelve el login (dura 12 horas).

La gamificación premia el hábito de registrar: 10 puntos por noche única, una insignia por el primer registro, otra por una racha de siete noches y otra al llegar a 30 noches. No se dan puntos por dormir más ni por una puntuación de calidad concreta. El panel dibuja duración y calidad de las últimas 14 noches; el PDF descargable contiene el perfil, el historial, un gráfico de las últimas 14 noches y las recompensas.

| Ruta | Uso |
| --- | --- |
| `PUT /api/v1/profile` / `GET /api/v1/profile` | Crear o consultar el perfil del usuario autenticado. |
| `POST /api/v1/sleep-logs` | Añadir un registro diario (una noche por fecha y cuenta). |
| `GET /api/v1/progress` | Consultar historial, gráfico y estado de gamificación. |
| `GET /api/v1/reports/progress.pdf` | Descargar el informe PDF del usuario autenticado. |

`JWT_SECRET_KEY` firma sesiones; en Docker Compose tiene una clave local de desarrollo predeterminada. En AWS, configura claves distintas por entorno en AWS Secrets Manager y haz que la definición de tarea ECS las inyecte como variables de entorno. No compartas ni reutilices claves entre entornos.

## Recuperación semántica y base vectorial

El PDF se separa en fragmentos, Amazon Titan Text Embeddings V2 genera embeddings normalizados de 1024 dimensiones y pgvector los almacena en la misma base PostgreSQL de la aplicación. Amazon Nova Micro genera las respuestas mediante la API Converse de Bedrock. La búsqueda usa distancia coseno y un índice HNSW; si cambia el contenido del PDF, el modelo de embeddings o el formato de indexado, se reindexa automáticamente bajo un bloqueo advisory para evitar duplicar trabajo si arrancan varias réplicas a la vez. Al pasar de la versión antigua de 768 dimensiones, solo se elimina y recrea la tabla de fragmentos vectoriales (un índice generado desde el PDF), y se vuelve a indexar; los datos de usuarios no se modifican. Para cada pregunta se envían a Bedrock como máximo los dos fragmentos más cercanos, no el documento completo. Si la similitud más alta no alcanza el umbral, la API rechaza la pregunta sin llamar al modelo de generación. Las peticiones de contar hasta un millón también se rechazan directamente.

Configura estos parámetros antes de iniciar el servicio:

| Variable | Predeterminado | Significado |
| --- | ---: | --- |
| `RAG_BACKEND` | `pgvector` | `pgvector` en producción; `tfidf` solo para pruebas/local sin PostgreSQL ni API de embeddings. |
| `RAG_CONFIDENCE_THRESHOLD` | `0.55` | Similitud coseno mínima, expresada como decimal entre 0 y 1. Debe calibrarse con el corpus y el modelo reales. |
| `RAG_TOP_K` | `2` | Máximo de fragmentos que se pasan al modelo. |
| `AWS_REGION` | Región del perfil AWS | Región donde están disponibles Bedrock y PostgreSQL. |
| `AWS_PROFILE` | `default` | Perfil local de AWS para Docker Compose; en ECS se usa el rol de tarea, no este perfil. |
| `BEDROCK_GENERATION_MODEL` | `amazon.nova-micro-v1:0` | Identificador del modelo de generación compatible con Converse. |
| `BEDROCK_EMBEDDING_MODEL` | `amazon.titan-embed-text-v2:0` | Modelo que genera embeddings de preguntas y fragmentos. |
| `SLEEP_GUIDE_PDF` | `app/data/documento_sueno.pdf` | Ruta al documento de referencia. |

El porcentaje que devuelve la API es similitud semántica coseno, **no** una probabilidad de que la respuesta sea cierta. El umbral `0.55` es un punto de partida, no una calibración certificada: compara falsos rechazos y aceptaciones incorrectas con el dataset antes de producción.

## Golden dataset y evaluación

`data/golden_dataset.csv` contiene preguntas con comportamiento y respuesta esperados: tanto consultas cubiertas por el documento como consultas ajenas al dominio. Ejecuta:

```sh
python scripts/evaluate_golden_dataset.py
```

Ese comando evalúa el baseline TF-IDF sin requerir servicios externos. Para medir el recuperador real de producción, configura `DATABASE_URL` hacia PostgreSQL con pgvector habilitado y credenciales AWS con permisos para invocar el modelo de embeddings, y ejecuta:

```sh
python scripts/evaluate_golden_dataset.py --backend pgvector
```

En ambos modos se puede especificar `--threshold 0.55`. El evaluador informa matriz de confusión, precisión/recall de aceptación, tasa de preguntas fuera de dominio aceptadas por error y exactitud de la decisión de recuperar o rechazar; termina con error si algún caso no coincide con lo esperado. El modo TF-IDF es una comprobación de referencia y no sustituye la validación con pgvector. `respuesta_esperada` sirve para revisión humana de la generación; no se compara como texto literal porque las respuestas de Bedrock pueden variar. Añade paráfrasis y preguntas fuera de dominio al CSV y revisa resultados con una persona antes de ajustar el umbral.

## Trazas y métricas

Cada consulta lleva un `trace_id`. Los logs estructurados de `rag_retrieval` y `rag_generation` registran identificador de conversación, similitud, umbral, fragmentos seleccionados y latencias de recuperación/generación; no registran las preguntas, respuestas, correos ni contraseñas. La respuesta del chat también muestra similitud, páginas de origen, fragmentos, latencia y referencia de traza.

`GET /api/v1/metrics` presenta agregados de una ventana circular de hasta 5.000 consultas:

| Tipo | Métrica | Definición y uso |
| --- | --- | --- |
| Funcional | Consultas con contexto / rechazos | Conteo de recuperaciones que superan el umbral y rechazos por falta de evidencia. Vigila cambios al actualizar la guía o el umbral. |
| Funcional | Turnos medios por conversación | Total de consultas dividido entre conversaciones identificadas por `conversation_id`. Sirve para detectar conversaciones que no llegan a una respuesta útil. |
| Técnica | Latencia media por etapa | Milisegundos de recuperación, generación y petición completa. Aísla si el cuello de botella está en el RAG o en Bedrock. |
| Técnica | Latencia total p95 | Percentil 95 de latencia de las últimas consultas; úsalo como objetivo de servicio acordado, no como una garantía actual. |
| Técnica | Errores | Fallos de generación registrados. Contrástalos con logs por `trace_id`. |
| Calidad RAG | Similitud media y umbral | Diagnóstico de recuperación, no una medida de veracidad. Para precisión, recall y falsos rechazos usa la evaluación del golden dataset. |

Los agregados de `/metrics` son por proceso: se pierden al reiniciar y no se comparten entre varias réplicas. Para un entorno de producción, expórtalos a una base/servicio de observabilidad con retención y agregación centralizadas; no uses la memoria del proceso como histórico.

### Métricas para dimensionamiento y cliente

Estas medidas completan las métricas de aplicación y se deben recoger durante una prueba de carga representativa (misma guía, modelo, número de usuarios y región que producción):

| Métrica | Cómo medirla | Qué comunicar |
| --- | --- | --- |
| CPU y memoria | `docker stats --no-stream` durante la prueba, registrando valores cada intervalo acordado. | Consumo por instancia y margen antes de escalar. |
| Almacenamiento | `docker system df` para imágenes/volúmenes y tamaño del volumen PostgreSQL; medir crecimiento por semana con datos representativos. | Huella inicial, crecimiento y política de retención/backup. |
| Latencia y escala | Registrar p50/p95 y errores con `/api/v1/metrics` y el generador de carga; aumentar usuarios concurrentes por etapas. | Usuarios concurrentes probados, saturación observada y latencia objetivo. |
| Coste de inferencia | Multiplicar llamadas y tokens de entrada/salida observados por las tarifas vigentes del proveedor. | Coste estimado por consulta y por volumen mensual; el coste de Bedrock no se infiere de la similitud. |
| Disponibilidad | Comprobar el healthcheck de `web` y la base de datos en Docker; agregar periodos disponibles y errores en una ventana acordada. | Disponibilidad medida y procedimiento de recuperación. |

La aplicación aún no mide por sí sola el consumo de CPU, el almacenamiento histórico ni los tokens/coste de Bedrock. Mídelos en la prueba de carga y en la infraestructura del despliegue antes de presentar cifras como compromisos comerciales. Evita atribuir un valor de escala o coste no medido.

## Pruebas

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python scripts/evaluate_golden_dataset.py
```

`tests/test_api.py`, `tests/test_progress_api.py` y `tests/test_vector_rag.py` cubren health, frontend estático, chat/RAG, métricas, login, aislamiento por usuario, registros, logros, PDF y la configuración del recuperador vectorial. Los tests usan SQLite y dobles locales; no necesitan credenciales AWS ni PostgreSQL. GitHub Actions también ejecuta el baseline TF-IDF y construye la imagen Docker en PR y pushes a `main`; la evaluación real de pgvector requiere la base y acceso a Bedrock.

## GitHub Actions y despliegue a AWS

El workflow de `.github/workflows/ci-cd.yml` ejecuta tests, golden dataset y build de Docker en los PR y pushes a `main`. Solo después de que pasen esas comprobaciones, un push a `main` (o una ejecución manual sobre `main`) publica la imagen etiquetada con el SHA del commit en Amazon ECR y actualiza el servicio ECS. El workflow espera a que el servicio se estabilice y no despliega desde PR.

Antes de habilitar el workflow, prepara en AWS:

1. Un repositorio Amazon ECR y un servicio ECS Fargate existente, con su definición de tarea registrada y el contenedor de la aplicación escuchando en el puerto `8000`. Configura su health check con `/api/v1/health`.
2. Una base PostgreSQL persistente (por ejemplo, Amazon RDS) cuya versión admita pgvector. Un administrador de la base debe ejecutar `CREATE EXTENSION IF NOT EXISTS vector;` antes del primer arranque. La aplicación crea la tabla y el índice vectorial al iniciar.
3. Una definición de tarea con `DATABASE_URL` y `JWT_SECRET_KEY` referenciados desde AWS Secrets Manager, y las variables `AWS_REGION`, `BEDROCK_GENERATION_MODEL` y `BEDROCK_EMBEDDING_MODEL`. Asigna al **rol IAM de tarea** permisos `bedrock:InvokeModel` para los modelos configurados; `bedrock:InvokeModel` también autoriza las llamadas Converse. No inyectes claves AWS estáticas: ECS obtiene credenciales temporales del rol de tarea. Ubica RDS y las tareas en subredes privadas, limita el acceso mediante grupos de seguridad y habilita conectividad HTTPS al endpoint `bedrock-runtime` mediante un VPC endpoint o salida de red controlada.
4. Habilita los modelos de Bedrock en la región elegida y comprueba su disponibilidad. El valor predeterminado para generación es `amazon.nova-micro-v1:0` y para embeddings `amazon.titan-embed-text-v2:0`; ambos pueden cambiarse en la definición de tarea. Revisa permisos, límites de servicio, coste y compatibilidad regional antes de producción.
5. Un proveedor OIDC para GitHub Actions y un rol IAM de despliegue confiado solo para este repositorio y la rama `main`. Limita sus permisos a publicar en el repositorio ECR y a describir/registrar definiciones y actualizar/esperar el servicio ECS; permite `iam:PassRole` solo para los roles de ejecución y tarea de ECS. Este rol de despliegue es distinto del rol de tarea que invoca Bedrock.
6. En **Settings → Secrets and variables → Actions → Variables**, configura:

   | Variable | Valor |
   | --- | --- |
   | `AWS_ROLE_TO_ASSUME` | ARN del rol IAM asumible por GitHub Actions mediante OIDC. |
   | `AWS_REGION` | Región AWS del repositorio ECR y del servicio ECS. |
   | `ECR_REPOSITORY` | Nombre del repositorio ECR (sin URI ni etiqueta). |
   | `ECS_CLUSTER` | Nombre o ARN del clúster ECS. |
   | `ECS_SERVICE` | Nombre del servicio ECS. |
   | `ECS_CONTAINER_NAME` | Nombre exacto del contenedor de la aplicación en su definición de tarea. |

Un push a `main` sube una imagen etiquetada con el SHA del commit (`github.sha`) y actualiza la definición de tarea activa conservando su configuración y secretos. Configura ECR para impedir que se sobrescriban etiquetas y añade una política de ciclo de vida; los PR solo ejecutan CI. Protege `main` y exige que el workflow pase antes de fusionar. Para producción, gestiona los recursos AWS mediante infraestructura como código y ubica la base de datos y las tareas en redes/subredes adecuadas detrás de un balanceador. `render.yaml` es una configuración heredada de Render: no aprovisiona AWS ni configura la identidad necesaria para Bedrock; ECS es el destino preparado para este despliegue.

-- 0025 · De un archivo subido varias veces, la búsqueda se queda con su lectura MÁS RECIENTE que tenga extracción (arregla la 0024; NEX-627 «BS-02»,
-- 2026-12-07).
--
-- Dos fallas de la 0024, vistas en staging (solo lectura) con los datos del reporte de QA:
-- 1. Dejaba, de los documentos con los mismos bytes, el más antiguo (`min(documentId)`) aunque ese no tuviera extracción. Como las vistas base
--    (`nexus.vDocumentoExtraido`, `nexus.vDatoExtraido`) solo traen documentos con una corrida que no sea `error`, la copia elegida no aparecía y con
--    ella desaparecían TODAS. De `Asistencia_Persona1.pdf` y `Asistencia_Persona2.pdf` (4 copias cada uno) la más antigua nunca se extrajo: Carlos
--    Alberto Medina Ortega y María Fernanda López Ruiz se habrían ido de la búsqueda. En dev, Dorama veía 4 documentos de 5.
-- 2. Aunque se elija una copia con extracción, la más antigua puede ser una lectura vieja. Ahí mismo, la copia más antigua con extracción se leyó
--    como «PRUEBA-E2E Reporte de asistencia por empleado» y las recientes como «Reporte de asistencia por empleado». Quedaba la vieja y el modelo,
--    que filtra por el tipo que nombra la pregunta, no encontraba a nadie. Y contar cada lectura por separado (una por tipo) devolvía el 24 del
--    reporte (12 + 12): el «doble conteo» de BS-02 era justo ese archivo leído con dos tipos.
--
-- Ahora: de los documentos con los mismos bytes, se queda el MÁS RECIENTE de los que tienen extracción vigente (su última corrida no es `error`, la
-- misma que usan las vistas base), prefiriendo los que terminaron en `ok` (un `no_reconocido` no trae campos). Es la misma regla que ya sigue cada
-- documento con sus corridas: vale la última. Sigue siendo dentro de lo que se mira: desde un expediente, entre las copias de ese expediente.
-- `copias` no cambia: cuenta todas las veces que se subió el archivo en lo que se mira. Mismas columnas y mismo aislamiento que la 0024.
--
-- Medido con el modelo real sobre las 12 preguntas del reporte (staging, tres veces cada una, vistas reproducidas dentro de la consulta): con la
-- regla de la 0024 casi nada salía; contando una lectura por tipo, 33 de 36 y el 24 volvía cuando la consulta no filtraba por tipo; así, 34 de 36.

IF SCHEMA_ID('consulta') IS NULL
    THROW 51016, 'Falta el esquema consulta: lo crea el DBA (CREATE SCHEMA consulta AUTHORIZATION nexusOwner). Ver docs/solicitudes-dba.md §8.', 1;
GO

IF HAS_PERMS_BY_NAME(N'consulta', N'SCHEMA', N'ALTER') = 0
    THROW 51018, 'usrNexusDDL no tiene ALTER sobre el esquema consulta: falta GRANT ALTER ON SCHEMA::consulta TO usrNexusDDL. Ver docs/solicitudes-dba.md §8.', 1;
GO

IF (SELECT principal_id FROM sys.schemas WHERE name = N'consulta') <> (SELECT principal_id FROM sys.schemas WHERE name = N'nexus')
    THROW 51017, 'El esquema consulta no es del mismo dueño que nexus (nexusOwner): el encadenamiento de propiedad no funcionaría. Ver docs/solicitudes-dba.md §8.', 1;
GO

CREATE OR ALTER VIEW [consulta].[vDocumentoExtraido]
AS
SELECT
    v.documento,
    v.organizacionGuid,
    v.organizacion COLLATE Latin1_General_CI_AI AS organizacion,
    v.archivo COLLATE Latin1_General_CI_AI AS archivo,
    v.mime,
    v.canal,
    v.recibidoEn,
    v.extraccion,
    v.tipoDocumentalId,
    v.tipoDocumental COLLATE Latin1_General_CI_AI AS tipoDocumental,
    v.revisionTipoDocumental,
    v.estado,
    v.confianzaPromedio,
    v.confianzaMinima,
    v.paginas,
    v.extraidoEn,
    v.extracciones,
    v.campos,
    v.camposConValor,
    v.camposFaltantes,
    v.camposCorregidos,
    e.copias
FROM [nexus].[vDocumentoExtraido] v
JOIN [nexus].[documents] d ON d.publicId = v.documento
CROSS APPLY (
    -- Cuántas veces se subió el archivo (los MISMOS bytes) en lo que se mira: toda la organización o, desde un expediente, ese expediente.
    SELECT count(*) AS copias
    FROM [nexus].[documents] d2
    WHERE d2.tenant = d.tenant AND d2.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d2.tenant AND cd.documentId = d2.documentId
          )
      )
) e
CROSS APPLY (
    -- La copia que se queda: de las que tienen extracción vigente, primero las `ok`, y de ellas la más reciente.
    SELECT TOP (1) d3.documentId AS primero
    FROM [nexus].[documents] d3
    CROSS APPLY (
        SELECT TOP (1) r3.status
        FROM [nexus].[extractionRuns] r3
        WHERE r3.documentId = d3.documentId AND r3.status <> 'error'
        ORDER BY r3.runId DESC
    ) r
    WHERE d3.tenant = d.tenant AND d3.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d3.tenant AND cd.documentId = d3.documentId
          )
      )
    ORDER BY CASE WHEN r.status = 'ok' THEN 0 ELSE 1 END, d3.documentId DESC
) p
WHERE v.organizacionGuid = CAST(SESSION_CONTEXT(N'organizacion') AS varchar(63))
  AND d.documentId = p.primero;
GO

CREATE OR ALTER VIEW [consulta].[vDatoExtraido]
AS
SELECT
    v.documento,
    v.organizacionGuid,
    v.organizacion COLLATE Latin1_General_CI_AI AS organizacion,
    v.archivo COLLATE Latin1_General_CI_AI AS archivo,
    v.tipoDocumentalId,
    v.tipoDocumental COLLATE Latin1_General_CI_AI AS tipoDocumental,
    v.campo COLLATE Latin1_General_CI_AI AS campo,
    v.nombreCampo COLLATE Latin1_General_CI_AI AS nombreCampo,
    v.fila,
    v.valor COLLATE Latin1_General_CI_AI AS valor,
    v.valorNumero,
    v.valorFecha,
    v.confianza,
    v.pagina,
    v.corregido,
    v.motivoSinValor,
    v.extraidoEn,
    e.copias
FROM [nexus].[vDatoExtraido] v
JOIN [nexus].[documents] d ON d.publicId = v.documento
CROSS APPLY (
    SELECT count(*) AS copias
    FROM [nexus].[documents] d2
    WHERE d2.tenant = d.tenant AND d2.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d2.tenant AND cd.documentId = d2.documentId
          )
      )
) e
CROSS APPLY (
    -- La misma copia que en vDocumentoExtraido.
    SELECT TOP (1) d3.documentId AS primero
    FROM [nexus].[documents] d3
    CROSS APPLY (
        SELECT TOP (1) r3.status
        FROM [nexus].[extractionRuns] r3
        WHERE r3.documentId = d3.documentId AND r3.status <> 'error'
        ORDER BY r3.runId DESC
    ) r
    WHERE d3.tenant = d.tenant AND d3.sha256 = d.sha256
      AND (
          SESSION_CONTEXT(N'expediente') IS NULL
          OR EXISTS (
              SELECT 1
              FROM [nexus].[cases] c
              JOIN [nexus].[caseDocuments] cd ON cd.caseId = c.caseId
              WHERE c.publicId = CAST(SESSION_CONTEXT(N'expediente') AS varchar(63)) AND c.tenant = d3.tenant AND cd.documentId = d3.documentId
          )
      )
    ORDER BY CASE WHEN r.status = 'ok' THEN 0 ELSE 1 END, d3.documentId DESC
) p
WHERE v.organizacionGuid = CAST(SESSION_CONTEXT(N'organizacion') AS varchar(63))
  AND d.documentId = p.primero;
GO

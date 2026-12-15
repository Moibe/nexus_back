-- 0033 · Reejecutar con confianza (HU 6 de HITL, NEX-623; Moibe, 2026-12-14: «sigue con la 623»).
--
-- La historia pide:
--
--   «Dado que ejecuté con dudas pendientes, cuando consulto el historial de ejecuciones, entonces esa ejecución indica que se hizo con documentos sin
--    revisar.»
--   «Dada una ejecución anterior, cuando se corrige o descarta un documento que usó, entonces esa ejecución se marca como “Desactualizada” y se ofrece
--    ejecutar de nuevo.»
--
-- `processRuns.unreviewedCount`: cuántos documentos del expediente pedían revisión al ejecutarse (los mismos que cuenta «Con dudas · N»; cuáles son,
-- con su nombre, va en el detalle, `sinRevisar`). NULL en las ejecuciones de antes de esta migración: de ellas no se sabe.
--
-- `processRunDocuments`: los documentos que la ejecución USÓ (uno por tipo documental del proceso, los de su evidencia). Con ellos, al leer el
-- historial, se sabe si alguno se corrigió, se volvió a procesar o a clasificar, o salió del expediente DESPUÉS de ejecutarse: esa ejecución está
-- «Desactualizada». No se guarda la marca: se calcula al leer, y la foto de la ejecución no cambia. Las ejecuciones de antes se llenan aquí desde su
-- detalle (`$.evidencia[*].documentoId`).

IF OBJECT_ID('nexus.processRuns', 'U') IS NULL
    THROW 51033, 'Falta nexus.processRuns: la crea la migración 0009.', 1;
GO

ALTER TABLE [nexus].[processRuns] ADD [unreviewedCount] int NULL;
GO

ALTER TABLE [nexus].[processRuns] ADD CONSTRAINT [CK_processRuns_unreviewedCount] CHECK ([unreviewedCount] IS NULL OR [unreviewedCount] >= 0);
GO

CREATE TABLE [nexus].[processRunDocuments] (
    [processRunId] bigint NOT NULL,
    [documentId] bigint NOT NULL,
    CONSTRAINT [PK_processRunDocuments] PRIMARY KEY CLUSTERED ([processRunId], [documentId]),
    CONSTRAINT [FK_processRunDocuments_run] FOREIGN KEY ([processRunId]) REFERENCES [nexus].[processRuns] ([processRunId]) ON DELETE CASCADE,
    CONSTRAINT [FK_processRunDocuments_document] FOREIGN KEY ([documentId]) REFERENCES [nexus].[documents] ([documentId]) ON DELETE CASCADE
);
GO

CREATE NONCLUSTERED INDEX [IX_processRunDocuments_document] ON [nexus].[processRunDocuments] ([documentId], [processRunId]);
GO

-- Las ejecuciones que ya estaban: sus documentos salen de su evidencia (solo los que siguen existiendo y son de su organización).
INSERT INTO [nexus].[processRunDocuments] ([processRunId], [documentId])
SELECT DISTINCT r.[processRunId], d.[documentId]
FROM [nexus].[processRuns] r
CROSS APPLY OPENJSON(r.[detailJson], '$.evidencia') WITH ([documentoId] varchar(63) '$.documentoId') e
JOIN [nexus].[documents] d ON d.[publicId] = e.[documentoId] AND d.[tenant] = r.[tenant]
WHERE ISJSON(r.[detailJson]) = 1 AND e.[documentoId] IS NOT NULL;
GO

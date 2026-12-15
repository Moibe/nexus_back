-- 0031 · Clasificación DUDOSA: los tipos cercanos y quién decidió el tipo (HU 4 de HITL, NEX-621, entrega 2; Moibe, 2026-12-14: «si, adelante»).
--
-- La historia pide:
--
--   «Dado un documento con clasificación dudosa, cuando abro el panel, entonces veo el tipo propuesto con su confianza y los tipos alternativos
--    cercanos, y puedo confirmar el propuesto o elegir otro.»
--   «Dado que elijo otro tipo, cuando acepto, entonces el documento se vuelve a procesar con ese tipo y su estado se actualiza.»
--
-- Hasta aquí `documentClassifications` guardaba solo al ganador. Desde ahora:
--   - `alternativesJson`: los tipos que el clasificador puso DETRÁS del ganador, del más cercano al más lejano (dos a lo más), como
--     `[{"tipoId": "tipo-…", "nombre": "…", "confianza": 21.5}]`. El nombre es el que tenía al clasificar (el vigente se lee del tipo). NULL en las
--     clasificaciones de antes y en las que hace una persona.
--   - `source`: `modelo` (el clasificador de Document AI, lo de siempre) o `persona` (alguien confirmó el tipo o eligió otro en el expediente). Una
--     clasificación de persona es la última palabra: deja de ser dudosa aunque la del modelo lo fuera. `classifiedBy` dice quién.
-- Dudosa = la última clasificación es del modelo, reconoció un tipo y su confianza es menor a 75 (el mismo umbral por omisión de los campos). No se
-- guarda: se calcula al leer.

IF OBJECT_ID('nexus.documentClassifications', 'U') IS NULL
    THROW 51031, 'Falta nexus.documentClassifications: la crea la migración 0007.', 1;
GO

ALTER TABLE [nexus].[documentClassifications] ADD
    [alternativesJson] nvarchar(max) NULL
        CONSTRAINT [CK_documentClassifications_alternatives] CHECK ([alternativesJson] IS NULL OR ISJSON([alternativesJson]) = 1),
    [source] varchar(10) NOT NULL
        CONSTRAINT [DF_documentClassifications_source] DEFAULT ('modelo')
        CONSTRAINT [CK_documentClassifications_source] CHECK ([source] COLLATE Latin1_General_BIN2 IN ('modelo', 'persona'));
GO

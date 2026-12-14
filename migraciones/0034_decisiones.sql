-- 0034 · Decidir sobre el resultado (HU 7 de HITL, NEX-624; Moibe, 2026-12-14: «si y sigue con la 7»).
--
-- La historia pide:
--
--   «Dado un proceso cuyo Resultado tiene una salida marcada como “Requiere decisión humana”, cuando una ejecución termina en esa salida, entonces el
--    expediente queda Por decidir.»
--   «Dado el detalle, cuando elijo un resultado final entre los definidos en el propio proceso e ingreso una justificación, entonces el expediente queda
--    con ese resultado como final.»
--   «Dada una decisión tomada, cuando consulto el historial, entonces veo el resultado original, el resultado final, quién decidió, cuándo y la
--    justificación.»
--   «Dado un resultado que no está marcado, cuando una persona con permiso elige “Cuestionar resultado”, […] queda registrado igual que una decisión.»
--
-- `processRuns.decisionRequired`: la ejecución terminó en una salida que el proceso marcó «Requiere decisión humana» (la marca vive en el dibujo, en el
-- nodo Resultado: `decidir`, la lista de casos marcados). Se fija al guardar la ejecución, con el dibujo que tenía el proceso en ese momento. 0 en las de
-- antes de esta migración: ninguna salida estaba marcada.
--
-- `processRunDecisions`: UNA decisión por ejecución, a lo más. `kind` dice si fue la decisión que la ejecución pedía (`decision`) o el cuestionamiento
-- de un resultado que no la pedía (`cuestionamiento`). El resultado original se queda en `processRuns` (la foto no cambia); aquí va el final, con su
-- caso y su palabra, la justificación, quién y cuándo. Es historial: no se edita ni se borra (solo se va con la ejecución, si algún día se borra).

IF OBJECT_ID('nexus.processRuns', 'U') IS NULL
    THROW 51034, 'Falta nexus.processRuns: la crea la migración 0009.', 1;
GO

ALTER TABLE [nexus].[processRuns] ADD [decisionRequired] bit NOT NULL CONSTRAINT [DF_processRuns_decisionRequired] DEFAULT (0);
GO

CREATE TABLE [nexus].[processRunDecisions] (
    [decisionId] bigint IDENTITY(1, 1) NOT NULL,
    [processRunId] bigint NOT NULL,
    [kind] varchar(16) NOT NULL,
    [finalCase] varchar(6) NOT NULL,
    [finalText] nvarchar(60) NOT NULL,
    [justification] nvarchar(1000) NOT NULL,
    [decidedBy] varchar(254) NOT NULL,
    [decidedAt] datetime2(3) NOT NULL CONSTRAINT [DF_processRunDecisions_decidedAt] DEFAULT (sysutcdatetime()),
    CONSTRAINT [PK_processRunDecisions] PRIMARY KEY CLUSTERED ([decisionId]),
    CONSTRAINT [UQ_processRunDecisions_run] UNIQUE ([processRunId]),
    CONSTRAINT [FK_processRunDecisions_run] FOREIGN KEY ([processRunId]) REFERENCES [nexus].[processRuns] ([processRunId]) ON DELETE CASCADE,
    CONSTRAINT [CK_processRunDecisions_kind] CHECK ([kind] COLLATE Latin1_General_BIN2 IN ('decision', 'cuestionamiento')),
    CONSTRAINT [CK_processRunDecisions_finalCase] CHECK ([finalCase] COLLATE Latin1_General_BIN2 IN ('si', 'no', 'sin', 'alerta')),
    CONSTRAINT [CK_processRunDecisions_finalText] CHECK (len(ltrim(rtrim([finalText]))) > (0)),
    CONSTRAINT [CK_processRunDecisions_justification] CHECK (len(ltrim(rtrim([justification]))) > (0)),
    CONSTRAINT [CK_processRunDecisions_decidedBy] CHECK (len(ltrim(rtrim([decidedBy]))) > (0))
);
GO

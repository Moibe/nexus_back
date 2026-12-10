-- 0026 · El motivo de «No me sirvió» en la búsqueda (NEX-636 «BS-11»; Moibe, 2026-12-07: «a mi, y tus recomendaciones me parecen perfectas»: motivo
-- opcional, con pocas opciones fijas).
--
-- «¿Te sirvió?» guardaba solo Sí o No (`useful`, 0018). Ahora, quien contesta «No» puede decir además por qué, eligiendo una de cuatro opciones; no es
-- obligatorio. Son opciones fijas y no texto libre a propósito: Monitor las cuenta por organización (solo números, como todo lo de la búsqueda) y un texto
-- libre podría traer datos de personas.
--
--   ratingReason   no_entendio      no entendió la pregunta
--                  dato_incorrecto  el dato está mal
--                  faltan_datos     faltan resultados
--                  otro             otra cosa
--                  NULL             sin motivo (o la respuesta no se valoró, o se valoró «Sí»)
--
-- Solo puede haber motivo en una respuesta marcada «No». La columna nace vacía: lo valorado antes no tiene motivo.

IF OBJECT_ID('nexus.searchQuestions', 'U') IS NULL
    THROW 51019, 'Falta nexus.searchQuestions: la crea la migración 0018.', 1;
GO

ALTER TABLE [nexus].[searchQuestions] ADD [ratingReason] varchar(20) NULL;
GO

ALTER TABLE [nexus].[searchQuestions] ADD
    -- Un CHECK deja pasar NULL: por eso el IS NULL explícito.
    CONSTRAINT [CK_searchQuestions_ratingReason] CHECK (
        [ratingReason] IS NULL
        OR ([useful] = (0) AND [ratingReason] COLLATE Latin1_General_BIN2 IN ('no_entendio', 'dato_incorrecto', 'faltan_datos', 'otro'))
    );
GO

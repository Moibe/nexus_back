-- 0036 · Conectores con OAuth2, client credentials (NEX-660; Moibe, 2026-12-16: «quiero empezar a hacer las 3 que faltan […] vamonos una por una»).
--
-- La historia: «Como administrador, quiero conectar APIs cuyo token caduca, para no tener que renovarlo a mano.» Un quinto tipo de autenticación, además
-- de los cuatro de la 0023: Biblioratum le pide el token al servidor de autorización de la API con un client id y un secret, lo usa mientras sirve y lo
-- renueva solo.
--
--   authType       admite `oauth2`.
--   authTokenUrl   a dónde se pide el token (https://…/oauth/token). Solo en `oauth2`.
--   authScopes     los permisos que se piden, separados por espacios como viajan; NULL = no se pide ninguno en particular. Solo en `oauth2`.
--
-- El client id y el secret van JUNTOS y cifrados en `authSecretEncrypted` (un JSON `{id, secreto}` con la misma llave del servidor): por eso en `oauth2`
-- `authName` queda vacío, a diferencia de los otros tipos, donde guarda en claro el nombre de la cabecera, del parámetro o el usuario.
--
-- El TOKEN no se guarda aquí ni en ninguna tabla: vive en la memoria del servidor mientras sirve.
--
-- Nada de lo guardado cambia: los conectores de antes siguen con su tipo.

IF OBJECT_ID('nexus.connectors', 'U') IS NULL
    THROW 51036, 'Falta nexus.connectors: la crea la migración 0023.', 1;
GO

ALTER TABLE [nexus].[connectors] ADD
    [authTokenUrl] nvarchar(500) NULL,
    [authScopes] nvarchar(1000) NULL;
GO

ALTER TABLE [nexus].[connectors] DROP CONSTRAINT [CK_connectors_auth];
GO
ALTER TABLE [nexus].[connectors] DROP CONSTRAINT [CK_connectors_authType];
GO

ALTER TABLE [nexus].[connectors] WITH CHECK ADD CONSTRAINT [CK_connectors_authType]
    CHECK ([authType] IN ('none', 'header', 'query', 'basic', 'oauth2'));
GO

-- Sin autenticación no hay nada más; con cabecera, parámetro o usuario hay un nombre y ninguna dirección de token; con OAuth2 hay dirección y
-- credencial, y el client id no se ve (va cifrado con el secret).
ALTER TABLE [nexus].[connectors] WITH CHECK ADD CONSTRAINT [CK_connectors_auth] CHECK (
    ([authType] = 'none' AND [authName] IS NULL AND [authSecretEncrypted] IS NULL AND [authTokenUrl] IS NULL AND [authScopes] IS NULL)
    OR ([authType] IN ('header', 'query', 'basic') AND [authName] IS NOT NULL AND len(ltrim(rtrim([authName]))) > (0)
        AND [authTokenUrl] IS NULL AND [authScopes] IS NULL)
    OR ([authType] = 'oauth2' AND [authName] IS NULL AND [authSecretEncrypted] IS NOT NULL AND [authTokenUrl] IS NOT NULL
        AND [authTokenUrl] LIKE 'http%://%' AND ([authScopes] IS NULL OR len(ltrim(rtrim([authScopes]))) > (0)))
);
GO

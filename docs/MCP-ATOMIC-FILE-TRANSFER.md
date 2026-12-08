# Product MCP ÔÇö transfer├¬ncia at├┤mica de arquivos

O Runtime ├® o owner das a├º├Áes de transfer├¬ncia e staging. A Platform publica as ferramentas, valida argumentos e resolve OAuth, atesta├º├úo do dispositivo e grants. Nenhuma destas opera├º├Áes ignora a pol├¡tica local de diret├│rios.

1. `computer_transfer_begin(path, size_bytes, sha256, create?, expected_sha256?)` reserva uma sess├úo tempor├íria. Arquivo novo exige `create=true`; destino existente exige SHA-256 atual. No Windows, `path="@desktop/image.png"` resolve a pasta Desktop real pelo Known Folder API (incluindo redirecionamento/OneDrive), acrescenta o caminho relativo e ainda passa pela política normal de raízes autorizadas. O alias exige nome de arquivo e rejeita `..`.
2. `computer_transfer_chunk(transfer_id, offset, text_utf8 | data_base64)` acrescenta blocos de at├® 48 KiB. Escolher **exatamente um** formato: `text_utf8` para documentos/c├│digo, Base64 para bin├írios. Repeti├º├úo id├¬ntica n├úo duplica bytes; offset divergente ├® rejeitado.
3. `computer_transfer_status` indica offset para retomada. Sess├Áes expiram ap├│s 24 h; no m├íximo oito sess├Áes ativas por agente.
4. `computer_transfer_commit` valida tamanho, SHA-256 completo e hash original antes de substituir o destino por rename at├┤mico de um tempor├írio na mesma unidade. Nunca publica arquivo parcial.
5. `computer_transfer_abort` descarta staging n├úo confirmado.

Limites: transfer├¬ncia de 32 MiB por sess├úo; blocos decodificados at├® 48 KiB, texto UTF-8 at├® 32.768 caracteres por bloco. O gateway mant├®m limite global de 1 MiB, os limites espec├¡ficos de a├º├Áes e valida├º├Áes de grants. Nunca usar `append` no destino como substituto desta transa├º├úo. N├úo ativar publica├º├úo p├║blica sem comprovar Worker, grants e Runtime f├¡sico compat├¡veis.

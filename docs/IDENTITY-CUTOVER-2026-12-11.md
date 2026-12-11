# Corte de identidade OrdaX MCP → Forge MCP — 11/12/2026

## Decisão

Forge MCP é a única identidade de produto para a entrada MCP do Runtime. O nome OrdaX permanece no repositório, nos módulos internos e em componentes do Runtime quando identifica ownership técnico real; não deve permanecer como nome de uma segunda distribuição MCP ativa.

A mudança não reativa o antigo produto/repositório Forge. Não cria segundo Runtime, segundo banco, segundo catálogo ou nova autoridade de conta.

## Estado validado no computador DESKTOP-4UFL03B

| Verificação | Resultado |
|---|---|
| Forge MCP 0.5.1 instalado | Aprovado |
| Transporte local stdio | Aprovado |
| Autenticação / OAuth exigidos pelo MCP local | Nenhum |
| Endpoint remoto na configuração local | Nulo |
| Smoke test pós-instalação | Aprovado |
| Configuração Codex `forge_mcp` | Reconhecida pelo CLI |
| Antiga entrada HTTP OAuth do Codex | Removida da configuração ativa |
| Tarefas antigas OrdaX MCP | 0 restantes |
| Instalação antiga OrdaX MCP | Ausente |
| Atalhos antigos | Ausentes |
| Dados compartilhados Forge/Runtime | Preservados |
| Journals/receipts sem identidade segura | Arquivados, não apagados |

O CLI do Codex confirmou o servidor stdio habilitado, mas a sessão Codex já aberta ainda precisa ser recarregada e uma ferramenta precisa ser invocada pela sessão para comprovar o ciclo completo host → stdio → ferramenta.

## Repositório e distribuição

A branch de trabalho é `feat/forge-mcp-identity`, commit de referência inicial `f30a5b670f364c34cede5dde8461bb4fb1f780ea`. A branch estava limpa na auditoria inicial e ainda não havia sido publicada.

A entrada de pacote Python publicada pelo projeto é somente `forge-mcp`. O pacote Windows Forge MCP exclui módulos de transporte remoto legado e não inclui entrypoint de segundo produto.

Documentação antiga sobre a distribuição OrdaX MCP deve ser tratada como histórico de migração/recuperação. O workflow antigo de candidatos foi removido. O builder antigo agora falha imediatamente, e o instalador Inno antigo está explicitamente marcado como aposentado. O código de lifecycle permanece somente para compatibilidade de migração/recuperação e nunca deve ser instalado ao lado do Forge MCP.

## Preservação

Não apagar em massa `%LOCALAPPDATA%\OrdaX`, bancos, memória, recibos ou dados de projetos. Arquivar evidências sem identidade de processo verificável e preservar a cadeia de auditoria. Remover somente os componentes antigos de instalação que foram identificados e validados como pertencentes ao produto OrdaX MCP descontinuado.

## Primeiro teste de ferramenta no Codex

Uma execução isolada do Codex CLI conectou ao `forge_mcp` stdio e completou `projects_list`; a lista retornada está vazia. `forge_status` chegou ao servidor, mas não pode selecionar projeto porque `agent-settings.json` contém `projects: {}`. Nenhum projeto foi registrado automaticamente. O cadastro permanece pendente de decisão explícita de escopo/diretórios; Achegue-se não deve ser cadastrado como projeto Forge, conforme decisão do proprietário de 10/12/2026.
## Registro dinâmico de projetos

O registro de projetos começa vazio. Não há projeto padrão implícito, nem Hordax, nem seleção automática do primeiro diretório. O MCP resolve o projeto pela solicitação corrente: usa o identificador explícito quando fornecido; em continuidade inequívoca, pode reutilizar o projeto ativo; se não for possível identificar o projeto, pede esclarecimento. Para diretórios existentes, descobre e vincula o diretório autorizado sob a raiz de workspace; para projetos novos, cria e registra somente após a solicitação correspondente. O registro persistente cresce conforme o uso, sem lista de projetos hardcoded.

A configuração atual `projects: {}` é válida e não deve ser tratada como falha. `default_project` permanece nulo enquanto o usuário não escolher explicitamente um padrão. Um valor antigo apontando para projeto não registrado é ignorado; o Runtime não ressuscita diretórios antigos implicitamente.
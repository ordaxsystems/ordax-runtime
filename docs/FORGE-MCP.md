# Forge MCP

## Identidade e arquitetura vigente

**Forge MCP é a identidade única de produto**, tanto para o acesso local quanto para o remoto. Neste repositório, o Runtime fornece o host Windows, o executável local forge-mcp.exe, o transporte **stdio** e as capacidades do dispositivo. O comando de desenvolvimento é forge-mcp.

O ownership é dividido sem duplicação: ordaxsystems/forge é dono do produto Forge, Core/Store, semântica e catálogo de ferramentas de projeto (Tasks, Pages, claims e recibos de domínio); ordaxsystems/ordax-runtime é dono do host local, distribuição Windows stdio, Device Agent e execução das capacidades locais; ordaxsystems/ordax-platform é dono do transporte remoto Streamable HTTP, OAuth, grants, fila e auditoria. Essa divisão segue ordax-os/docs/contracts/repository-ownership.json. O repositório Forge continua ativo e canônico; não criar um segundo Core, catálogo, banco, Runtime, Worker ou registro MCP público.

O Runtime deste repositório fornece somente o host local, a distribuição Windows stdio e a execução de capacidades do dispositivo. O transporte remoto público é responsabilidade da Platform e faz parte do mesmo produto Forge MCP; módulos antigos de transporte remoto no Runtime não constituem uma segunda superfície pública.

Contrato da instalação oficial:

- transporte: stdio local, iniciado e supervisionado pelo host MCP;
- autenticação do servidor MCP: nenhuma;
- login, OAuth, token de conta e sessão remota: não exigidos nem usados pela entrada local;
- endpoint remoto: inexistente na configuração local;
- autoridade de conta/grants: não reivindicada pelo Forge MCP local;
- tarefa agendada ou serviço Windows para o servidor stdio: não existe nem deve ser criado;
- ferramentas: capacidades locais registradas no Runtime, sob as políticas locais aplicáveis.

A configuração local desabilita explicitamente o transporte Product MCP remoto e o wake remoto. Credenciais antigas que possam existir em outros diretórios de estado não são lidas como autorização para esta entrada stdio.

## Transportes do mesmo produto

- **Local:** forge-mcp.exe via stdio, iniciado pelo host MCP; sem OAuth, login ou endpoint HTTP remoto no processo local.
- **Remoto:** https://mcp.ordax.com.br/mcp via Streamable HTTP e OAuth 2.1, com projeção/dispatch pela Platform e ferramentas de projeto pertencentes ao Forge.
- **Infraestrutura:** o Worker existente permanece tecnicamente ordax-mcp; não criar outro Worker nem endpoint versionado. O nome apresentado ao usuário é **Forge MCP** nos dois transportes.

O corte da identidade remota ainda depende do merge/deploy da Platform e dos gates de readiness. A instalação local 0.5.1 aprovada não comprova que a superfície remota já anuncia o novo nome.

## Distribuição Windows

O instalador oficial é produzido por:

- `scripts/windows/build-forge-mcp.ps1`
- `packaging/windows/forge-mcp.iss`
- `packaging/windows/forge-mcp-requirements.lock.txt`
- `packaging/windows/forge_mcp_launcher.c`

O build prepara Python privado, instala dependências a partir do lock, remove módulos/entrypoints remotos que não pertencem ao pacote local, compila o forwarder nativo stdio e executa smoke test antes de gerar o instalador. A proveniência do manifesto registra o commit do Runtime usado na compilação.

Instalação validada no computador de desenvolvimento em 11/12/2026:

- produto: Forge MCP 0.5.1;
- diretório: `%LOCALAPPDATA%\Programs\Forge MCP`;
- executável: `forge-mcp.exe`;
- configuração de cliente gerada: `config\forge-mcp.client.json`;
- transporte: stdio;
- autenticação: none;
- tarefa agendada: nenhuma;
- smoke test pós-instalação: aprovado.

O instalador não deve iniciar o servidor por atalho, tarefa agendada ou serviço independente: sem os pipes do host MCP, não existe sessão stdio utilizável. Os atalhos Windows abrem o guia e a configuração.

## Configuração do Codex

A configuração validada no computador de desenvolvimento é:

```toml
[mcp_servers.forge_mcp]
command = 'C:\Users\ordax\AppData\Local\Programs\Forge MCP\forge-mcp.exe'
args = []
startup_timeout_sec = 30
```

O bloco antigo `forge_mcp_-_oauth_atual` com URL HTTP remota foi removido da configuração ativa do Codex. O CLI reconheceu `forge_mcp` como servidor stdio habilitado. Uma sessão do Codex já aberta precisa ser recarregada/reiniciada para consumir a configuração; não se deve encerrar uma sessão com trabalho em andamento apenas para atualizar a lista.

A configuração acima é específica do computador validado. Em outras máquinas, use o caminho efetivamente retornado pelo instalador em `config/forge-mcp.client.json`; não copie um caminho de usuário ou unidade de outra instalação.

## Corte do legado no computador validado

Em 11/12/2026, a migração física foi concluída e verificada:

- tarefas agendadas antigas `OrdaX MCP` e `OrdaX MCP Verified Upgrade`: ausentes;
- instalação antiga em `%LOCALAPPDATA%\Programs\OrdaX MCP`: ausente;
- atalhos antigos: ausentes;
- instalação Forge MCP 0.5.1: presente e smoke test aprovado;
- diretório de dados compartilhados do Forge e memória do Runtime: preservados.

Nove journals antigos `recovery-required` e três receipts de processos sem identidade de processo verificável foram arquivados, não apagados nem editados, em:

`%LOCALAPPDATA%\OrdaX\migrations\forge-mcp-legacy-archive-20261211`

O arquivo de configuração anterior do Codex também foi preservado nesse arquivo. O estado compartilhado em `%LOCALAPPDATA%\OrdaX` não deve ser limpo em bloco: contém dados do Runtime e de projetos que não pertencem ao instalador.

## Migração e recuperação

`scripts/windows/migrate-forge-mcp.ps1` é o procedimento versionado para migração controlada de instalações antigas. Ele valida a instalação Forge MCP e os artefatos antigos antes de alterar tarefas/atalhos. Não contorne seus preflights, não remova receipts de processos manualmente e não trate um PID isolado como prova de identidade de processo.

Os arquivos antigos de lifecycle e de distribuição OrdaX MCP são material de compatibilidade/recuperação histórica, não uma segunda entrada oficial. Não devem ser usados para construir, instalar ou reativar uma distribuição OrdaX MCP paralela.

## Testes e gates

A validação mínima antes de distribuir uma alteração é:

1. testes de contrato local-only e entrypoint canônico;
2. testes de worker persistente e distribuição Windows;
3. build do instalador em Windows com toolchain e dependências fixadas;
4. smoke test stdio no pacote instalado;
5. inspeção do manifesto: produto Forge MCP, transporte stdio, autenticação none, endpoint remoto nulo e ausência de tarefa agendada;
6. validação do host MCP consumidor, não apenas do executável isolado.

Um `codex mcp list` comprova que o CLI leu a configuração, mas não substitui um teste real de invocação de ferramenta pela sessão Codex. Não declarar essa última etapa concluída até executar uma ferramenta através do host.

## Limites de ownership

O Forge MCP local não substitui os serviços canônicos de Platform, Store, grants ou outras autoridades remotas. O Runtime executa as capacidades locais e aplica suas políticas. A identidade Forge MCP não transforma a conexão local em autorização remota, nem autoriza acesso a dados compartilhados sem as regras próprias desses dados.

## Resultado do primeiro teste real pelo Codex

Em 11/12/2026, uma nova execução não interativa do Codex CLI carregou o servidor `forge_mcp` pela configuração stdio e invocou ferramentas reais:

- projects_list: chamada MCP concluída; naquela primeira observação histórica retornou default_project: hordax e projects: []. O valor órfão foi identificado e o comportamento atual ignora defaults não registrados; essa observação não é o estado atual da configuração.
- `forge_status`: a chamada chegou ao servidor, mas retornou `no registered project directories are available`.

A causa foi localizada em `%LOCALAPPDATA%\OrdaX\DevAgent\agent-settings.json`: o campo `projects` está explicitamente definido como objeto vazio (`{}`). Esse é um estado inicial válido. O Runtime agora mantém o registro vazio, não cria Hordax implicitamente, não infere um projeto padrão e não escolhe arbitrariamente o primeiro diretório. O MCP deve descobrir e vincular um projeto somente quando a solicitação do usuário identificar a necessidade; se a solicitação não permitir determinar o projeto, deve perguntar.

**Não** copiar `config/projects.example.json`, não registrar automaticamente todos os repositórios encontrados em uma pasta e não criar outro catálogo. Para um repositório existente, o MCP usa descoberta limitada e vincula somente o diretório identificado pela solicitação; para um projeto novo, cria o projeto sob a raiz de workspace autorizada. O slug e o caminho são persistidos após essa decisão contextual, sem uma lista fixa no código. A base local existente em `%LOCALAPPDATA%\OrdaX\Forge\data\ordax-forge.sqlite` e as edições existentes foram preservadas; elas não substituem a allow-list de diretórios do Runtime.

A sessão gráfica do Codex já aberta não foi encerrada nem reiniciada. O teste acima comprova uma nova execução do Codex CLI com a configuração stdio, não a recarga da sessão gráfica preexistente.
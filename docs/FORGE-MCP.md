# Forge MCP

## Identidade e entrada oficial

**Forge MCP** é a única identidade pública do produto: app, servidor MCP, comando e configuração usam o mesmo nome. O Runtime continua sendo a infraestrutura interna de execução e política; não é um segundo produto. Esta é a renomeação do OrdaX MCP atual — não é a reativação do antigo produto/repositório Forge descontinuado, nem cria um segundo MCP, catálogo ou banco.

A entrada oficial é o servidor **local stdio**, iniciado pelo executável `forge-mcp.exe` no Windows ou pelo comando `forge-mcp` em instalações de desenvolvimento. Ela:

- não exige login, OAuth, token de conta ou sessão da Platform;
- executa no computador do proprietário e usa o `ActionRegistry`/`AgentConfig` local já existente;
- mantém projetos, arquivos, Git, terminal, processos, preview, Blender, Unity e demais capacidades registradas no Runtime, sujeitas à política local;
- desliga explicitamente `product_mcp_url` e `product_wake_enabled` na composição local, mesmo se as configurações/credenciais antigas continuarem no disco;
- não inicia o MCP remoto, não faz fallback para ele e não lê tokens para autenticar chamadas;
- mantém o Runtime como implementação interna, sem criar outro agente ou outra autoridade.

## Windows: instalador e configuração

O instalador oficial é produzido por `scripts/windows/build-forge-mcp.ps1` e `packaging/windows/forge-mcp.iss`. Ele usa Python embutido com hash verificado, dependências Windows com versões fixadas em `packaging/windows/forge-mcp-requirements.lock.txt`, empacota apenas o entrypoint local, e compila `forge-mcp.exe` como um forwarder stdio que herda stdin/stdout/stderr do host MCP. O forwarder encerra apenas o servidor stdio quando o host fecha; processos persistentes iniciados pelo Runtime saem do job de vida do launcher e mantêm seus recibos/gerações.

O instalador gera `config/forge-mcp.client.json` com o caminho absoluto do executável instalado. A configuração de referência para ambientes onde `forge-mcp` já está no PATH está em `config/forge-mcp.example.json`.

**Não há tarefa agendada para o novo MCP.** O transporte stdio precisa ser iniciado pelo host MCP que possui os pipes de entrada/saída. Um processo iniciado pelo Task Scheduler não teria o cliente conectado e não seria um servidor MCP utilizável. A antiga tarefa `OrdaX MCP` iniciava `ORDAX Runtime.exe`, que por sua vez iniciava `ordax_device_agent.main` e o transporte remoto autenticado; ela não pode ser renomeada e mantida sem misturar as duas arquiteturas. A migração valida o Forge MCP, encerra e remove essa tarefa antiga e não cria uma tarefa substituta.

Os atalhos Windows passam a abrir o guia e a configuração do Forge MCP; não tentam iniciar um servidor stdio sem cliente. O instalador preserva o diretório antigo `%LOCALAPPDATA%/Programs/OrdaX MCP` como rollback e não o move nem o apaga.

## Migração verificável do estado

`scripts/windows/migrate-forge-mcp.ps1` só altera a instalação antiga depois de validar o manifesto local-only do novo pacote e concluir o smoke test stdio real. A migração:

1. verifica o manifesto antigo e a tarefa que realmente aponta para o lifecycle antigo;
2. verifica a tarefa de atualização e exige que seu journal esteja `committed` e corresponda ao commit instalado;
3. registra e preserva journals históricos `recovery-required`; bloqueia journals ativos `staged`/`applying` e esquemas desconhecidos;
4. executa primeiro o preflight e depois o quiesce verificado do Runtime antigo, preservando workers persistentes elegíveis;
5. compara hashes das configurações, do token antigo preservado, dos recibos de processo e das gerações persistentes antes/depois;
6. remove as tarefas antigas e os atalhos que apontavam para a instalação antiga; cria e verifica os atalhos Forge MCP;
7. grava um recibo em `%LOCALAPPDATA%/OrdaX/migrations/forge-mcp/` com hashes, transações, journals preservados e resultado da migração.

O token antigo pode permanecer no diretório de estado para rollback, mas o Forge MCP local não o usa. Nenhum diretório de estado em `%LOCALAPPDATA%/OrdaX` é movido ou removido.

## Limite da etapa

O módulo `ordax_dev_agent/product_mcp_server.py` permanece no código-fonte apenas como transporte legado e se identifica como `OrdaX MCP Remote (legacy)`. Ele não tem entrypoint publicado, é removido do pacote Windows Forge MCP e não é iniciado pela configuração local. OAuth, endpoint remoto e grants da Platform não fazem parte desta instalação.
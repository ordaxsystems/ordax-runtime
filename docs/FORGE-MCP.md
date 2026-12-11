# Forge MCP

## Identidade e entrada oficial

**Forge MCP** é a única identidade pública do produto: app, servidor MCP, comando e configuração usam o mesmo nome. O Runtime continua sendo a infraestrutura interna de execução e política; não é um segundo produto. Esta é a renomeação do OrdaX MCP atual — não é a reativação do antigo produto/repositório Forge descontinuado, nem cria um segundo MCP, catálogo ou banco.

A entrada oficial é o servidor **local stdio**, iniciado por `forge-mcp` ou por `python -m ordax_dev_agent.mcp_server`. Ela:

- não exige login, OAuth, token de conta ou sessão da Platform;
- executa no computador do proprietário e usa o `ActionRegistry`/`AgentConfig` local já existente;
- preserva as capacidades locais existentes de projetos, arquivos, Git, terminal, processos, preview, Blender e Unity conforme a política do Runtime;
- não inicia o MCP remoto nem encaminha chamadas para autenticação remota;
- mantém o Runtime como implementação interna, sem criar outro agente ou outra autoridade.

## Configuração

Use a configuração de referência em `config/forge-mcp.example.json`:

```json
{
  "mcpServers": {
    "forge-mcp": {
      "command": "forge-mcp"
    }
  }
}
```

No Windows, `scripts/windows/mcp-start.ps1` prepara o ambiente de desenvolvimento e inicia o mesmo servidor local. `scripts/mcp_smoke.py` verifica o handshake, a identidade Forge MCP e as ferramentas locais essenciais.

## Limite da etapa

O endpoint remoto autenticado e seu código legado não são a entrada oficial nesta etapa. Não adicionar token, OAuth, URL de Platform ou fallback remoto à configuração `forge-mcp`. O módulo `ordax_dev_agent/product_mcp_server.py` permanece apenas como transporte legado sem entrypoint público no `pyproject.toml`; não é iniciado pelo Forge MCP local.

## Windows: migração física ainda pendente

A inspeção de 11/12/2026 encontrou a instalação antiga em `%LOCALAPPDATA%/Programs/OrdaX MCP`, com `product-manifest.json` declarando `product: OrdaX MCP`, `account_authority: ordax-platform` e endpoint remoto `https://mcp.ordax.com.br/mcp`. O processo `ORDAX Runtime.exe` estava ativo e a tarefa `OrdaX MCP` estava em execução. A tarefa `OrdaX MCP Verified Upgrade` também existia e apontava para uma transação já marcada como `committed`; há outros journals históricos `recovery-required`.

Por isso, não renomear manualmente a tarefa, diretório ou atalhos enquanto o pacote antigo continua ativo: isso apenas mudaria o rótulo de um supervisor ainda ligado ao transporte remoto autenticado, sem converter sua função para o MCP local stdio. O instalador Windows também não pôde ser reconstruído neste computador: não foram encontrados MSVC/Windows SDK, Inno Setup (`ISCC.exe`) nem o checkout `.ordax/platform` exigido pelo build atual.

A migração física só deve ocorrer por um instalador Forge MCP local validado, com uma etapa de migração que pare o supervisor antigo, preserve o estado, instale e teste o novo entrypoint, e só então remova a tarefa e os atalhos antigos. Até lá, a instalação Windows existente permanece intacta; não está sendo apresentada como já renomeada.
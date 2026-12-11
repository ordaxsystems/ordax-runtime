# AGENTS.md — OrdaX Runtime

Este repositório é o owner de código e contratos do Runtime; não copiar autoridade de outros serviços.

## Continuidade canônica Fabric/Aura/MCP — reconciliada em 17/11/2026

Se a tarefa for conectar apps, Aura ou Product MCP, consultar
[`docs/CURRENT-STATE.md` do OS](https://github.com/ordaxsystems/ordax-os/blob/main/docs/CURRENT-STATE.md)
e o guia de
[`Capability Fabric`](https://github.com/ordaxsystems/ordax-os/blob/main/docs/CAPABILITY-FABRIC.md)
**antes de retomar um plano antigo**. O `README.md` deste repo
é o handoff local de Product Actions/snapshot e do registro
`app_intelligence_registry.json` empacotado (não `CURRENT`).
O Runtime é dono de ferramentas suportadas pelo Device, adapter,
política de execução e recibos; **não** é dono da Store, OAuth/
grants ou inferência da Aura.

**Missão encerrada:** [Platform #291](https://github.com/ordaxsystems/ordax-platform/issues/291)
comprovou MCP DEV funcional no Windows físico e revogou cinco
devices antigos. Não repetir matrícula, limpeza ou grants.
**Handoff reconciliado em 17/11/2026:** a ponte Native Product
[`ordax-os#2400`](https://github.com/ordaxsystems/ordax-os/pull/2400)
foi **integrada em 04/11/2026** (merge `5eb9e2f8d6c95c457c307e872e6f953bd48e2a36`).
Não reabrir essa PR nem duplicar ponte/dispatcher. A leitura autenticada da
Store `CURRENT`, prontidão do Runtime no Device, credencial Product e grants
mantêm gates próprios: validar estado atual nos contratos e recibos dos owners
antes de alterar o código. Um processo local ou `capabilities_digest` não
substitui OAuth/consentimento/grant da Platform. A regra transversal de
composição/adoção permanece em [`ordax-os/docs/DEVELOPMENT-WORKFLOW.md`](https://github.com/ordaxsystems/ordax-os/blob/main/docs/DEVELOPMENT-WORKFLOW.md#integração-multi-repositório--composição-do-produto-2026-11-13)
e ADR-031; o Runtime não deve manter pins transitivos nem reconstruir source
alheio para sincronizar revisões.
O catálogo Product global (93 IDs no source verificado) não prova
tools habilitadas no dispositivo (snapshot limitado a 64).
Distinguir metadados estáticos, instalação atual e permissão
vigente; promover sucesso só com executor e recibo reais.

## Execução DEV — Evolução Rápida

Seguir a [política transversal canônica](https://github.com/ordaxsystems/ordax-os/blob/main/docs/DEVELOPMENT-WORKFLOW.md#regra-operacional-transversal--evolucao-rapida-dev-2026-11-04): modificar diretamente o owner necessário, integrar a correção, e validar proporcionalmente ao impacto, sem auditorias repetidas ou workflows extras. Respeitar os contratos e proteção de `main`; identidade, grants, trust, autorização, segurança e integridade são gates não dispensáveis.

## Retomada multichat e próximos passos — fonte canônica

Antes de editar um projeto com base em memória anterior, consultar
`docs/PRODUCT-MCP-PERSISTENT-PROCESSES.md`, `continuity.get` e os recibos
`process.status/list/logs`; conferir efeitos nas autoridades externas.
`next_action` em handoff, checkpoint ou estado é proposta não atestada.
`continuity.update` exige `expected_revision` da leitura corrente; conflito
impede substituição silenciosa e requer nova verificação. Handoffs e
checkpoints do Agent Orchestrator não promovem automaticamente sugestões
para o estado do projeto. Não criar outro Task Store, scheduler, polling
agressivo nem integração direta com SQLite do Forge.
Para Forge, a SSOT de Tasks/claims/observações é o próprio Forge App/SQLite
sob coordena��ǜo do Forge MCP; o Runtime deste reposit��rio fornece as capacidades locais.

## Banco da continuidade — migração sem perda

A SSOT do Runtime para memória e orquestração permanece o mesmo SQLite
resolvido por `ordax_core.memory.resolve_memory_db`. Instalações novas usam
`OrdaX/Runtime/memory/state.db`; antes de trocar uma instalação já existente,
consultar `docs/ORDAX_STUDIO_FOUNDATION.md` e usar o migrador explícito
`python -m ordax_core.memory_migration` (preflight) e `--apply` somente
com consumidores quiescentes e destino vazio. **Não remover nem renomear**
`OrdaX/Studio/state.db` antes da prova de cutover da instalação física.
O caminho antigo não pode ser atualizado em paralelo ao novo. Nunca
considerar o registro no Git como migração de dados físicos concluída.

## Contrato de trabalho das IAs (Forge único — F0)

Vale para qualquer agente (GPT/Muse, Claude, Codex) neste repositório. Definido pelo dono no plano "Forge único"; fonte versionada em `ordaxsystems/forge:docs/FORGE-UNICO-CONTRATO.md`. Em conflito com regras mais antigas deste arquivo, a regra mais restritiva vale até o dono decidir.

**Antes de começar**

1. ✓ **Entrar pelo Forge.** Primeira chamada de toda sessão: `forge_discover` e o handoff do Espaço. Nenhuma ação no PC fora do Forge.
2. **Retomar antes de criar.** Se já existe Task ou Spec para o assunto, continuar nela. Criar uma nova só quando nada existente cobre.
3. **Trabalho grande começa por Spec.** Mais de uma Task ou mais de um dia de trabalho → Spec com requisitos e critérios de aceite, desenho e tasks. Ajuste pequeno → Task direta.
4. ✓ **Reservar antes de mexer.** Sem reserva, sem efeito.

**Durante**

5. ✓ **Trabalhar só no worktree da Task.** O Forge abre worktree e branch com o nome da Task; a IA não cria pastas nem branches por conta própria e nunca troca branch de outro checkout.
6. **Atualizar a Task a cada passo que mude o estado:** começou, descobriu algo, mudou de plano, bloqueou, terminou. Quem chegar depois precisa entender sem perguntar.
7. **Um lugar para cada coisa.** Decisões e conhecimento em Pages ou na Spec do Espaço; nada de documento solto em pasta, nem `.md` novo na raiz do repositório sem Task que peça.
8. ✓ **Não repetir efeito incerto.** Conferir o recibo antes.
9. **Conversar pela Task.** Para pedir algo a outro agente, criar ou comentar uma Task. Duas IAs no mesmo arquivo: quem não tem a reserva espera ou pede.

**Antes de sair**

10. ✓ **Nada órfão.** Toda Task reservada termina em um destes estados: *pronta* (com evidência), *bloqueada* (com motivo e o que falta) ou *devolvida* (com handoff). Toda branch tem Task; todo PR aponta para a Task.
11. ✓ **Pronto é pronto.** Critério de aceite atendido, testes rodados, PR aberto ou mergeado, worktree limpo. "Fiz quase tudo" é *bloqueada*, não *pronta*.
12. ✓ **Limpar o que abriu.** Worktree removido depois do merge; arquivos temporários só na pasta de rascunho do Forge, apagados no fechamento.

**Regra de transição (até a F2):** ver o anexo em `ordaxsystems/forge:docs/FORGE-UNICO-CONTRATO.md` — ele suspende a forma absoluta da regra 1 até a F2 e expira quando o repositório virar projeto do Forge único.

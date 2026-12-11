# Histórico: distribuição Windows do antigo OrdaX MCP (superado pelo Forge MCP)
> **HISTORICAL ARCHIVE - DO NOT EXECUTE THESE PROCEDURES.** The old Windows OrdaX MCP distribution was replaced by **Forge MCP 0.5.1 local stdio**, without a Windows service or scheduled task. The public remote transport is also Forge MCP, at the existing Platform endpoint https://mcp.ordax.com.br/mcp with OAuth 2.1; the Worker slug remains ordax-mcp. This file preserves installation/upgrade evidence from the retired distribution and is not a current procedure. Use FORGE-MCP.md for the current contract.

> **Documento histórico, não é a configuração vigente.** A decisão de 11/12/2026 estabelece Forge MCP como identidade única e o servidor local stdio sem login como entrada oficial. Não usar os exemplos de OAuth, tokens, endpoint remoto ou identidade `ordax-mcp` abaixo para novas instalações. A referência atual é [FORGE-MCP.md](FORGE-MCP.md). Os detalhes abaixo permanecem apenas como histórico técnico da instalação anterior e não autorizam reativar o antigo Forge nem manter dois produtos.

## Produto e owner

**OrdaX MCP** e o nome apresentado ao usuario para conectar um computador
Windows a clientes autorizados (ChatGPT e outros). **ordax-runtime** permanece
o repositorio e executor unico. A Platform e a autoridade de Conta, OAuth,
dispositivos, MCP, grants e revogacao; o Studio pertence ao repositorio
`ordax-apps` e sera **um consumidor opcional** do Runtime, nunca sua fonte
de instalacao nem sua interface obrigatoria.

O candidato independente e
`OrdaX-MCP-Setup-<versao-do-ordax-runtime>-x64.exe`. Ele usa o **mesmo**
`packaging/windows/ordax_launcher.c`, com
`DORDAX_RUNTIME_LAUNCHER=1`, e inclui o Python privado, os executores
de capacidades e o CLI de autorizacao Owner. Nao empacota Electron,
`presentation` ou source `ordax-apps`. O processo visivel ao sistema
continua `ORDAX Runtime.exe`; o produto apresentado e `OrdaX MCP`.

O comando Python `ordax-mcp` e o exemplo `config/product-mcp.example.json`
apontam somente para `ordax_dev_agent.product_mcp_server:main`, com
identidade MCP `ordax-mcp`. As aliases de servidor remoto com nomes
`ordax-product-mcp` e `ordax-studio-remote-mcp` foram retiradas. Isso
nao muda a autoridade de grants na Platform, nem reinicia o Runtime
instalado. Os comandos opcionais do Studio devem ser migrados com seus
consumidores antes da retirada do restante do pacote Studio.

## Compatibilidade opcional no pacote Python

A identidade e o transporte do Windows independente são
**OrdaX MCP**: o servidor MCP remoto é
`ordax_dev_agent.product_mcp_server:main`, e o agente local é
`ordax_dev_agent.main`. O manifesto do candidato define
`studio_required=false`; não há UI Electron, apresentação do Studio,
checkout de `ordax-apps` nem dependência de uma janela Studio para
onboarding, supervisão ou transporte. No Windows físico em 29/11/2026,
a importação dos dois entrypoints não carregou nenhum módulo
`ordax_studio`.

O repositório continua mantendo o pacote `ordax_studio` e seus comandos para
construir o produto Studio em sua distribuição própria. O candidato MCP,
porém, aplica um perfil de estágio explícito após instalar as dependências:
remove `ordax_studio` do `site-packages` e elimina os entry points de host
`ordax-studio-mcp`, `ordax-studio` e `ordax-dev` do candidato. O antigo alias
`ordax-project-mcp`, duplicado de `ordax-studio-mcp`, já não é gerado pelo
`pyproject.toml`; o pruner mantém a rejeição explícita para impedir que um wheel
histórico o reintroduza. Os consumidores Studio e seu instalador não são alterados.

O script `scripts/windows/prune-mcp-standalone-package.py` aplica esse perfil e
remove tambem o servidor MCP Unity exclusivo dos utilitarios DEV
(`mcp_blender_unity/server.py`) e seus bytecodes. Ele preserva `config.py` e
`process.py`, usados pelas acoes atuais do Runtime. O source do servidor e os
scripts de captura/compilacao Unity continuam disponiveis no ambiente DEV/Studio;
apenas o produto MCP independente nao distribui esse transporte separado.
O script falha se o pacote, o servidor ou os entry points removidos voltarem a
aparecer, ou se os helpers obrigatorios faltarem. O teste monta um estagio
isolado e verifica esses limites, preservando o entry point `ordax-mcp`.
O registro opcional
de App Intelligence continua seguro sem o pacote: `load_app_intelligence_registry()`
retorna `available=false` e lista vazia; isso desativa apenas a descoberta
semântica opcional de apps, sem impedir o Runtime, o transporte Product, a
identidade do Device ou as ações autorizadas.
## Perfil de host do OrdaX Desktop (fonte, sem ativacao)

O Desktop Windows do OrdaX OS e um host do **mesmo produto OrdaX**,
nao o agente de controle do Windows. A entrada assinada/pacote canonico do
Runtime aceita um perfil **explicito** por ambiente:

- `ORDAX_RUNTIME_HOST_PROFILE=ordax-desktop`;
- `ORDAX_DESKTOP_USER_DATA` = userData privado do Electron OrdaX;
- `ORDAX_AGENT_STATE_DIR` = `<userData>/native-state/product-runtime`.

A inscricao **Owner OAuth** deve ser concluida nessa pasta, com ID
de dispositivo e token distintos dos do agente auxiliar do Windows.
O comando `ordax-owner-device-connect --connect` reconhece o perfil de host
exato, rejeita qualquer estado fora dessa raiz, usa um `home` privado
para impedir importacao automatica de projetos do Windows e registra o
nome `OrdaX Desktop (<nome-do-computador>)`. O navegador exige a aprovacao
Owner explicita, sem credenciais no argv. O cadastro usa o seletor de
entrada ja canonico do mesmo Worker PostgreSQL: se e somente se a conexao
TCP/DNS falhar antes de enviar a requisicao para `mcp.ordax.com.br`,
pode tentar `ordax-mcp.ordaxsystems.workers.dev`. Nenhum HTTP 401/403/5xx,
ReadTimeout ou confirmacao ambigua autoriza repeticao do POST de enrollment.

O seletor `TrustedProductIngress` aceita o fallback **apenas** quando
`ConnectTimeout` indica falha anterior à entrega ou `ConnectError`
carrega uma causa verificável de DNS/TCP (incluindo códigos de rede Winsock
do Windows). Um `ConnectError` genérico, erro de permissão local ou
falha TLS/validacao de certificado, mesmo encapsulada em várias exceções,
**não autoriza mudar o hostname nem repetir o POST**. O mesmo vale quando
a entrada de contingência estava temporariamente selecionada e sua
verificação TLS falha: propagar a falha, não disfarçá-la sondando a
entrada principal. O timeout TCP real observado no Windows permanece
elegível para o mesmo Worker alternativo, sem criar nova autoridade,
identidade, token ou override de certificado.

Falta
credencial, existe link de pasta, ou IDs/transport divergem? Falha
fechada sem publicar uma falsa disponibilidade MCP.

Essa composicao usa o mesmo `ordax_dev_agent.main.run`, nao um segundo
dispatcher, mas o seu `ActionRegistry` declara somente
`agent.status` na primeira fatia: nao expor Win32, terminal, browser,
workspace ou controle de arquivos Windows por causa do nome "OrdaX OS".
Se a Surface apresentar presença, ela nao pode transformar isso em
`capability_digest`, grant ou acao autorizada. Novas capacidades devem
vir dos adaptadores Native do OS, com comprovacao da fronteira de Space.

A invocacao canônica deve ser feita **somente** pelo Supervisor de
`ordax-os` a partir de um pacote verificado. Esta fonte não instala
o Runtime no Electron, não cria credenciais automaticamente e não faz
prova de execução MCP no OrdaX Desktop. Enquanto a custódia/trust do
runtime component não estiver pronta, a ativação permanece bloqueada.
O launcher Windows mantém `Local\\ORDAXRuntime` como mutex de instância
unica: não assumir que uma identidade Windows auxiliar e uma identidade
Desktop podem executar simultaneamente sem contrato de coexistência
ou handoff atestado. Na execução final, o OS é o dono do lifecycle.

## Estado real — candidato de validacao, nao instalador publico

`scripts/windows/build-ordax-mcp.ps1` consome exclusivamente o Runtime
desta revisao e `control-plane-source.lock.json` existente. O endpoint
e validado pelo resolver canonico. O workflow
`.github/workflows/windows-mcp-candidate.yml` prova build x64,
pacote privado, instalacao, CLI, Runtime e desinstalacao, em runner Windows
descartavel. Publica apenas artefato de curta retencao da CI, sem release,
assinatura falsa ou deploy de servico. **Este candidato nao esta autorizado
para distribuicao publica** ate existir assinador Authenticode/Publisher
aprovado e validacao E2E completa de onboarding/consentimento/dispositivo.

O candidato independente passa pela mesma validação no PR e, **somente
quando arquivos relevantes do MCP mudam**, é reconstruído a partir da
`main` consolidada. Ambos os eventos compartilham uma lista única de
caminhos e são serializados por ref, sem cancelar um build já em execução.
A lista única de caminhos é derivada das raízes reais de pacotes Python
instalados por `pip install` no candidato, conforme
`pyproject.toml:[tool.setuptools.packages.find].include`. O trigger do
Windows observa cada raiz inteira (`/**`), pois editar
`remote_protocol.py`, `product_device_control_plane.py` ou
`terminal_outbox.py` altera os bytes empacotados mesmo que o nome não
conste da antiga lista de entrypoints. A CI compara todas as raízes
exatamente com esse SSOT e protege também o script de proveniência
do endpoint. Alterações apenas em documentação e testes de protocolos
não alteram o pacote e não justificam uma compilação de instalador.

Cada candidato da `main` contém `runtime_source_commit` igual ao SHA
verificado pelo runner e expira após três dias; não se promove um
candidato do SHA da PR (anterior ao squash merge) como se fosse de
`main`. O acionamento manual permanece possível. Nenhum desses
artefatos é uma release pública ou uma assinatura Authenticode.


O candidato independente possui agora um atalho **Conectar dispositivo**
no menu Iniciar. Ele abre uma interface Windows minima, executada pelo
`pythonw.exe` privado do instalador, que pede confirmacao antes de chamar o
**mesmo** fluxo Owner OAuth PKCE e o `device_setup` canonico do CLI.
Nao usa Node.js, `npx`, `irm | iex`, shell interativo ou um segundo agente.
O retorno do navegador identifica OrdaX MCP, sem expor credenciais no aviso.
Cancelamento e erro nao concedem acesso nem iniciam Runtime alternativo.

A interface completa de gerenciamento de conexao e politicas **ainda e
pendencia**: o atalho apenas solicita cadastro da identidade e informa
explicitamente que isso nao comprova prontidao nem emite grants. O Runtime
permanece sob o ciclo de vida existente. Os testes Windows validam a existencia
e o alvo exato do atalho, importacao do codigo de onboarding, casos de recusa e
remocao do atalho na desinstalacao. Isso nao prova OAuth real em um dispositivo
fisico, nem autoriza release publico antes de assinatura e gates E2E. O aplicativo do ChatGPT e um conector que acessa
`https://mcp.ordax.com.br/mcp`; **nao** e um segundo Runtime e nao
precisa de `npx` ou Node.js no Windows. A conexao remota requer
autenticacao Owner, vinculacao do dispositivo e grants explicitos.

## Primeiro uso no Windows — fluxo explícito

No instalador com assistente normal, a tela final oferece a opção
**Conectar este computador ao OrdaX MCP**, executando o mesmo
`owner_device_connect_gui` privado do atalho do menu Iniciar. O usuário
pode desmarcar a opção. A janela informa antes do navegador que o
registro **não** concede acesso automático a arquivos, terminal ou
controle do computador. Só a aprovação Owner OAuth dá início ao cadastro;
capabilities e grants são decisões separadas da Platform.

Instalações `/SILENT` e `/VERYSILENT`, inclusive CI, nunca abrem a
janela de autorização. O Runtime único continua supervisionado pelo
mesmo launcher. Isso não substitui a aplicação completa de gerenciamento
de conexões e revogação, que segue pendente.

### Inicialização, supervisão e reconexão — Windows sem OrdaX OS

**Contrato vigente desde as PRs [#313](https://github.com/ordaxsystems/ordax-runtime/pull/313) e [#314](https://github.com/ordaxsystems/ordax-runtime/pull/314).**
A instalação canônica permanece em `%LOCALAPPDATA%\\Programs\\OrdaX MCP`,
com um único `ORDAX Runtime.exe` e o mutex `Local\\ORDAXRuntime`.
`packaging/windows/ordax-mcp.iss` registra **uma tarefa por usuário** no
Agendador do Windows, chamada `OrdaX MCP`, com início no logon, manutenção
periódica de um minuto, execução interativa limitada ao usuário atual e
`MultipleInstances=IgnoreNew`. A tarefa usa prioridade normal (`4`) para
manter o bootstrap do Python responsivo sob carga. A tarefa aciona
`scripts/windows/ordax-mcp-lifecycle.ps1 -Operation Launch` e acompanha
o **mesmo launcher**; não cria agente, identidade, grants nem credenciais
novas. A entrada antiga `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`
é removida **depois** do registro validado da tarefa, para evitar dois
owners de inicialização. A desinstalação retira a tarefa.

O launcher continua responsável pelo mutex e pelo restart progressivo do
Python. O watchdog Windows já existente em
`scripts/windows/ordax-agent-watchdog.ps1` observa o processo Python e,
antes de pará-lo, confere PID, instante de criação e caminho do executável.
Na instalação empacotada, o launcher nativo inicia o sucessor do Python.
A tarefa `OrdaX MCP` recupera o **launcher** quando ele encerra, inclusive
sem novo logon. Enquanto um instalador canônico estiver substituindo os
arquivos, o supervisor não deve concorrer com o upgrade. Não há segundo
Runtime ou serviço permanente adicional.

O menu Iniciar mantém **Iniciar ou reativar OrdaX MCP** (launcher canônico).
O atalho **OrdaX MCP** (menu Iniciar e Área de Trabalho, quando selecionada)
abre apenas o diagnóstico no Python privado; não cadastra dispositivo nem
concede acesso. A UI Owner é separada. O host `ordax-desktop` e o USB têm
seus próprios supervisores/identidades; **não** reutilizam a credencial
da instalação Windows independente.

**Disponibilidade:** nenhuma implementação impede fisicamente um intervalo
de desconexão durante reinicialização de processo, atualização de binário,
ausência de rede ou indisponibilidade da Platform. O requisito é recuperar
automaticamente quando as condições voltarem, sem pedido de novo login ou
nova instalação. `online` e heartbeat de presença não equivalem a sessão
central autorizada ou ação despachável: verificar também
`product_dispatch_ready`, grant, sessão e recibo MCP independente.

### Atualização segura a partir do próprio MCP

O instalador Inno detecta a marca herdada
`ORDAX_RUNTIME_SUPERVISED=1` e **recusa antes do quiesce** uma
autossubstituição disparada de dentro do Job Object do Runtime. Esse
caminho poderia matar o próprio instalador quando o agente encerrasse.
Não retirar a marca, forçar `SendInput`, usar outro agente nem executar
um segundo setup paralelo para contornar a recusa.

**Atualização DEV do Runtime instalado** usa o pacote portátil
`OrdaX-MCP-Dev-<commit>.zip` produzido pelo workflow canônico
`.github/workflows/windows-mcp-candidate.yml`; não usa o instalador Inno
como segundo executor nem instala um agente paralelo. O comando do
lifecycle existente é `-Operation Upgrade` e os parâmetros obrigatórios
são `-PackagePath`, `-PackageSha256` e `-ExpectedCommit`:

```powershell
& .\ordax-mcp-lifecycle.ps1 -Operation Upgrade `
  -PackagePath 'C:\candidatos\OrdaX-MCP-Dev-<commit>.zip' `
  -PackageSha256 '<sha256-do-zip>' `
  -ExpectedCommit '<commit-git-de-40-hex>'
```

O nome do ZIP deve ser exatamente
`OrdaX-MCP-Dev-<ExpectedCommit>.zip`. Antes de chamar o lifecycle,
o operador deve verificar a **proveniência autorizada** do artefato:
repositório `ordaxsystems/ordax-runtime`, workflow exato
`.github/workflows/windows-mcp-candidate.yml` e digest de source igual
ao commit solicitado. A igualdade do SHA-256 fornecido pelo chamador,
sozinha, não autentica um arquivo de terceiro. O lifecycle confere
novamente o SHA do arquivo, o nome/formato/tamanho, o manifesto e o
commit interno do pacote.

Quando o lifecycle instalado já corresponde ao source esperado, a
operação pode ser iniciada por ele. Se estiver desatualizado, o fluxo
deve iniciar `ordax-mcp-lifecycle.ps1` **do mesmo ZIP portátil já
verificado**, extraído em área de staging controlada. Esse bootstrap
externo só é aceito após `Assert-VerifiedUpgradeBootstrap` comparar
os controladores do bootstrap com os bytes do pacote; não copiar scripts
manualmente, não editar o controlador instalado e não trocar o helper
por uma versão avulsa. O pacote validado é a fonte do Runtime e dos
controladores usados nessa transação.

O `Upgrade` executa preflight de processos supervisionados antes do
staging e novamente antes da ativação. Identidades não comprovadas,
filhos ainda vivos, recibos ilegíveis ou processos não conciliados
bloqueiam a troca. Workers cuja identidade e continuidade sejam
comprovadas podem ser preservados com recibos; nenhum PID é encerrado
apenas por coincidência numérica. O fluxo não usa `taskkill`, não
remove recibos para liberar atualização e não dispensa o preflight.

Após o preflight, o lifecycle valida o ZIP completo, prepara a árvore
privada e calcula seu digest. A tarefa temporária
`OrdaX MCP Verified Upgrade`, fora do Job Object do Runtime, recebe
o `apply.ps1` da transação e exige journal
`ordax.mcp-dev-upgrade/4` na fase `staged`. Antes de modificar a
instalação, a tarefa revalida journal, SHA, manifesto, commit e digest
de todos os arquivos preparados. A ativação desabilita somente a tarefa
canônica cuja identidade foi validada e troca atomicamente, no mesmo
volume, a instalação única por meio do diretório anterior
`<installRoot>.previous-dev`.

A tarefa relança o mesmo produto `OrdaX MCP` e só registra
`committed` depois de confirmar, em conjunto: manifesto com o
`runtime_source_commit` esperado, um único `ORDAX Runtime.exe`
canônico, `local_dispatch_ready=true`,
`transport_state=connected` e
`product_dispatch_ready=true` em
`http://127.0.0.1:8765/readiness`. A prontidão local não substitui
OAuth, consentimento, grants ou atestação da sessão Product; esses
permanecem gates próprios da Platform e devem ser validados pela sessão
e por uma ação/recibo autorizado.

Falhas antes do commit devem restaurar a instalação anterior quando
isso for seguro; qualquer recuperação inconclusiva fica registrada como
`recovery-required`, que **não** significa rollback concluído.
Uma transação `committed` não pode ser repetida. Se a resposta do
executor for incerta, consultar o recibo original, journal, tarefa,
manifesto, processos e readiness antes de qualquer nova operação.
Nunca reenviar cegamente Upgrade nem criar outro supervisor.

A verificação de retomada usa o endpoint leve `/readiness`, não o
`/status` completo, que pode bloquear ao inspecionar aplicativos ou
adapters opcionais. A identidade, credenciais e grants persistentes
permanecem fora do pacote de instalação; atualização do Runtime não
autoriza copiar credenciais entre Devices, alterar grants ou migrar/
apagar `OrdaX/Studio/state.db`. O ciclo Windows independente não
altera os supervisores Native de `ordax-os` nem cria contrato de
coexistência com o Studio legado.

O artefato DEV validado por esse fluxo não é, por si só, um release
público assinado: proveniência CI/Sigstore não equivale a assinatura
Authenticode/Publisher. Publicação pública continua bloqueada até
assinatura e gates de distribuição/onboarding próprios.

## Prova física do Windows MCP independente — 2026-11-29

A main do ordax-runtime foi validada no commit
**a8a44aeaf48ed81c6f22ed6f6b72bcdaa202c34e**. O workflow Windows
[46321129250](https://github.com/ordaxsystems/ordax-runtime/actions/runs/46321129250)
passou nos gates de contrato, instalador e atestação de proveniência.
Os artefatos foram verificados contra o repositório e o workflow exatos:
- ZIP portátil OrdaX-MCP-Dev-a8a44aeaf48ed81c6f22ed6f6b72bcdaa202c34e.zip,
  SHA-256 **8060f4aa7a93b6e048ce8653ce2e5c8f4c9c4965e8b4dc7b78ed52b04680bab3**;
- Setup candidato OrdaX-MCP-Setup-0.4.8-x64.exe,
  SHA-256 **fb9440034cfba57c8fd70fbcea9fc9b5a87422f0ad907da7840d28955b7b550d**.

No Windows físico DESKTOP-4UFL03B, a instalação existente em
%LOCALAPPDATA%\Programs\OrdaX MCP foi atualizada pelo ZIP portátil
atestado, não pelo Connect novo nem por um segundo instalador/agente.
A transação **b7a5bd4883df4aae859268de2c18033a** terminou com journal
ordax.mcp-dev-upgrade/4, fase committed, e
runtime_source_commit=a8a44aeaf48ed81c6f22ed6f6b72bcdaa202c34e.
O manifesto permaneceu product=OrdaX MCP, version=0.4.8,
studio_required=false e signed_public_release=false. Os três
controladores instalados foram comparados byte a byte com os do ZIP
verificado.

A reconciliação física confirmou a tarefa permanente OrdaX MCP,
um único processo ORDAX Runtime.exe, nenhum processo ou instalação
OrdaX Connect, e prontidão local com
local_dispatch_ready=true, transport_state=connected e
product_dispatch_ready=true. A sessão Product ativa ficou vinculada
ao Device Windows, com device_binding.state=bound,
attested=true e dispatch_target_resolved=true; uma ação real
computer.terminal_exec posterior ao upgrade também terminou com
recibo succeeded.

O registro antigo OrdaX Desktop continua sendo outro Device
(51ad4baf-7805-499e-9c48-b89f52af1953), offline nesta verificação.
Ele não é o host da instalação MCP Windows e não compartilha sua
identidade. Não copiar credenciais, grants ou tokens entre esses
Devices. A conexão atualmente atestada é a do Windows independente.

A regressão
WindowsMcpDistributionTests.test_product_mcp_and_local_runtime_do_not_import_optional_studio_modules
passou no Windows após esta atualização. Isso prova a fronteira de
importação dos entrypoints; não prova a remoção física de todo o pacote
opcional de compatibilidade Studio descrito acima. O catálogo
App Intelligence opcional permaneceu indisponível (available=false,
zero apps) na distribuição MCP independente, sem bloquear Runtime,
transporte ou ações autorizadas.

**Limite da evidência:** este é um candidato DEV com proveniência CI
verificada, não um release público assinado. A atestação GitHub/Sigstore
não é assinatura Authenticode/Publisher. Não foi feita homologação
completa de cada ferramenta gráfica nem publicação pública.
## Prova física de supervisão e atualização — 2026-11-04

A investigação e os recibos estão na
[issue #311](https://github.com/ordaxsystems/ordax-runtime/issues/311).
A [PR #313](https://github.com/ordaxsystems/ordax-runtime/pull/313)
introduziu o supervisor, o handoff e o watchdog no Runtime; a
[PR #314](https://github.com/ordaxsystems/ordax-runtime/pull/314)
corrigiu o padding `VERSIONINFO` do Inno e a substituição de journal no
Windows PowerShell 5.1. Ambas estão integradas à `main`. Revisão
canônica após a segunda integração:
`ad032bcebb14cb10f8e8de84ddfee5d0b422a189`.

No Windows físico `DESKTOP-4UFL03B` (Windows 10 x64), o instalador
privado da `main` anterior (`0ffb1ccec57efb0e9a931c12970fc5a09d20d14a`)
foi obtido do run oficial
[`41861204113`](https://github.com/ordaxsystems/ordax-runtime/actions/runs/41861204113):
ZIP SHA-256 `63b5ca38c1809bdd28ecde783bf9e3f78628fba0101959e8894e4f7c94c63b0f`;
setup SHA-256
`1820924d9e5624d6a8dad182b3daa0c2c22f16031ee3704216258d18a4c45404`.
A instalação única terminou com código 0, manifesto no SHA esperado,
tarefa `OrdaX MCP` registrada com dois gatilhos e
entrada antiga de autostart ausente.

**Crash controlado:** launcher PID `17444` encerrado apenas quando o
Runtime estava ocioso; o mesmo supervisor iniciou automaticamente
launcher PID `13552`, sem reinício do computador, nova identidade,
re-enrollment, grants ou uso do teclado/mouse global.
O estado voltou a `ready`, `paired=true`,
`transport_state=connected` e `product_dispatch_ready=true`.
Essa é uma prova de recuperação em máquina real, não de sessão pública
permanente ou disponibilidade sem interrupções.

**Upgrade independente:** a transação
`7fcf126e230746238c65b73811f65a7d` avançou
`staged → applying → committed`, com o instalador fora do Job Object
que estava sendo atualizado; a sessão local retornou a
`ready/connected/true`. A tarefa temporária foi removida **após**
o recibo `committed`; permaneceu um launcher canônico e a tarefa
permanente `Running`. As duas correções de compatibilidade da PR #314
foram aplicadas ao script físico para concluir o teste. Ao final dessa
prova, **o manifesto binário ainda apontava para `0ffb1cce`**;
o script do lifecycle já incluía as correções incorporadas depois na
`ad032bce`. Essa primeira prova **não** comprovava que a instalação inteira estava
reempacotada no novo commit; o alinhamento posterior está registrado abaixo.

**Alinhamento físico concluído na `ad032bce` (mesmo dia):**
o run oficial da `main`
[`41872593233`](https://github.com/ordaxsystems/ordax-runtime/actions/runs/41872593233)
passou nos jobs Windows de contrato e instalador. O ZIP
`ordax-mcp-windows-candidate-ad032bcebb14cb10f8e8de84ddfee5d0b422a189` foi verificado no Windows
com SHA-256 `bf3234d482369eb2bc4b762cda3611ded1fbc549fa30fbcb95b87c6cfe29babc`;
o setup `OrdaX-MCP-Setup-0.4.8-x64.exe` tinha SHA-256
`b7cde178f3399dda53374a78e4d1b7f5e0ab4d19e30272f9d5f43db050ac3b4c`.
O handoff independente criou a transação
`2a61d375339540149965c4077d270dc7`, que encerrou em
`committed`. A checagem física final confirmou
`runtime_source_commit=ad032bcebb14cb10f8e8de84ddfee5d0b422a189`,
`ready/connected/product_dispatch_ready=true`, tarefa permanente
`OrdaX MCP` em `Running`, exatamente um launcher, nenhuma
entrada `HKCU Run` antiga e remoção da tarefa temporária após
o recibo. Não foi preciso reativar o dispositivo manualmente.
Esta prova alinha **binário e script** ao commit consolidado, mas
não substitui a homologação pública de ferramentas e grants.

**Gates separados:** o controle remoto independente permaneceu
disponível como observador, mas a presença do dispositivo ou o endpoint
local `/status` não atestam `central_session_pending`, grant,
capacidade pública ou o esquema publicado de `computer_type`.
Validar esses fatores de ponta a ponta pela Platform e pelo
MCP público, sem transformar heartbeat em autorização.
O instalador segue privado/não assinado e não deve ser anunciado
como release pública.

## Histórico: primeiro teste físico de entrada Windows — 2026-11-01

O teste físico no Windows 10 x64 autorizado usou o **candidato privado
de CI**, não uma release pública: workflow GitHub Actions
`41302165556`, artefato `13081327874`, versão `0.4.8`.
O ZIP passou no digest SHA-256
`954963d913a4afa8005889a09ec7d7ae6d14c00f9aaabe9918cb967f92c40fbe`
e o executável de setup no digest SHA-256
`1629b814d7a5d6a73a7bba112d3d08390d4fb29280a77f5314be4058eda56f4b`.
O Windows confirmou `Get-AuthenticodeSignature = NotSigned`.
O instalador recebeu marca de origem Internet (ZoneId 3) e foi iniciado
**sem argumentos silenciosos ou remoção da proteção de reputação**,
mas o assistente não apresentou uma janela utilizável no desktop remoto.
A tentativa foi encerrada sem concluir instalação, alterar grants,
enrollment, arquivos do usuário ou estado do Runtime. Não houve listener
local na porta 8765, logo não existe prova E2E de ação MCP.

Observação de rede no mesmo Windows, independente da instalação:
`mcp.ordax.com.br` resolveu DNS, mas **ambos os endereços IPv4**
retornaram timeout ao conectar diretamente à porta 443; `github.com`
e o domínio de contingência `ordax-mcp.ordaxsystems.workers.dev`
aceitaram TCP/443. Um `GET /mcp` no domínio de contingência retornou
HTTP 404, o que **não** demonstra autenticação, capacidade ou que uma
requisição MCP válida funcionaria. Essas observações não autorizam
alterar endpoints/pins nem improvisar fallback no cliente.

**Gates remanescentes:** #49 (assinador Authenticode e bytes finais
confiáveis), #61 (prontidão/roteamento canônico da Platform), e uma
execução física completa com instalador final assinado, aceite explícito
Owner OAuth, presença, `capability_digest`, grants e ações reais
autorizadas. Não se declara conexão concluída ou release homologada
enquanto esses gates permanecerem abertos.

### Diagnóstico no menu Iniciar — HTTPS e Runtime local, sem autorização

A pasta **OrdaX MCP** do menu Iniciar oferece duas ações separadas,
construídas a partir do mesmo `pythonw.exe` privado e do mesmo módulo
`owner_device_connect_gui`:

- **Conectar dispositivo**: solicita consentimento do proprietário e usa
  o fluxo canônico Owner OAuth, cadastro e grants independentes.
- **Verificar conexão**: somente quando clicada, executa dois
  `GET /v3/device/setup` sem token, cookie, dispositivo ou corpo, usando
  HTTPS verificado nos hosts **fixos** já previstos no seletor canônico:
  `mcp.ordax.com.br` e
  `ordax-mcp.ordaxsystems.workers.dev`. Também consulta exclusivamente
  `GET http://127.0.0.1:8765/health`, o status read-only do próprio
  Runtime instalado. Não altera o roteamento, o ingress ou a identidade.

A consulta local usa somente a biblioteca HTTP padrão, endereço e porta
fixos, timeout de 1,5 segundo, leitura limitada a 4 KiB, validação estrita
do JSON e **nenhuma credencial**. Falha de transporte, redirecionamento,
resposta excessiva ou formato inválido são apresentados como status local
não verificável, sem expor exceções. A tela distingue resposta HTTP da
Platform, resposta da porta de status local e autorização efetiva.

Uma resposta HTTP, inclusive 200, **nunca** comprova a identidade
criptográfica do processo local, a sessão atestada, `capability_digest`,
execução de ação MCP ou grants. O campo `ok` local é somente saúde do
servidor de status. Essa opção não abre OAuth nem altera arquivos, chaves,
sessão ou permissões. Não há polling ou consulta em background.
Se o servidor principal falhar, o diagnóstico não trata uma resposta
apenas local como conexão remota bem-sucedida.

Na verificação somente de leitura da conta Cloudflare OrdaX em
01/11/2026, `mcp.ordax.com.br` estava associado ao Worker
`ordax-mcp`, domínio habilitado, com um deployment atribuído a
100% desde 30/10/2026. Isso comprova **configuração do Worker**,
não acesso TCP, resposta autenticada ou readiness em todos os clientes.
O timeout TCP/443 no Windows físico permanece uma falha real a
investigar por rota/rede e Platform, sem override local do endpoint.

### Seleção Owner na interface Windows (fonte candidata)

O atalho **Selecionar dispositivo para sessão** executa o mesmo
`owner_device_connect_gui` com `--selecionar-sessao`. A sequência exige:

1. Consentimento explícito antes de abrir OAuth Owner PKCE no navegador.
2. Resolução da identidade da instalação Windows local (sem usar o
   Product Device distinto do OrdaX Desktop).
3. Consulta à autoridade Owner e aos endpoints canônicos
   `central-session-targets` / `central-session-selections`, para
   clientes OAuth previamente consentidos e elegíveis.
4. Exibição do **cliente OAuth exato**, `device_id`, `challenge_id`
   e expiração; o proprietário confirma uma solicitação específica.
5. Reutilização literal de `owner_grants_cli.perform(central-select)`
   para a única alteração, que é selecionar o alvo no desafio existente.

A escolha **não** concede grants, não confirma o challenge com credenciais
nativas, não despacha trabalho e não representa prontidão MCP. O Runtime
selecionado ainda deve atestar o desafio na Platform. Todas as decisões de
autorização permanecem no Control Plane; não existe cache de tokens,
segundo agente, polling automático ou renovação silenciosa.

A expiração mostrada nessa UI pertence **somente ao challenge pendente**.
Depois da confirmação Native válida, o binding conversa Product MCP →
dispositivo é persistente na Platform e não deve ser renovado pelo heartbeat,
pelo instalador, pelo supervisor ou por um temporizador local. Offline/restart
não escolhem outro target; revogação de OAuth/grant/device continua sendo a
invalidação autoritativa.

Solicitações vencidas, ausência de alvo elegível, resposta inconsistente
ou fila excessiva falham fechadas. Se a resposta ao POST for perdida, a
interface **não repete a seleção**; o usuário deverá consultar novamente.
Essa apresentação é específica do Windows, mas a autenticação Owner e
o comando canônico são compartilháveis por uma interface Native no
OrdaX OS USB, com identidade e Supervisor próprios.

A implementação nesta árvore ainda precisa ser incorporada a uma
compilação verificada, assinatura e prova física interativa de OAuth,
escolha de dispositivo e confirmação Runtime. O código-fonte ou os testes
não significam que o atalho já exista na instalação atual, nem que o
recurso esteja disponível em todas as instalações públicas.

## Proveniencia do Python privado — SSOT Windows

Os dois empacotadores em `ordax-runtime` usam exclusivamente
`packaging/windows/embedded-python.lock.json` e o verificador
`scripts/windows/get-locked-embedded-python.ps1`. O lock fixa versao,
arquitetura, nome, URL HTTPS oficial e SHA-256 do arquivo
`python-3.12.10-embeddable-amd64.zip`, conforme o manifesto publico do
Python.org `windows-3.12.10.json`. Arquivos presentes em cache sao
verificados novamente **antes** de qualquer extracao. Cache adulterado ou
lock divergente bloqueia o build, sem redownload silencioso nem origem
alternativa. Arquivo ausente e baixado para nome temporario, validado e
entao movido ao cache.

A CI executa verificacao negativa offline com ZIP de cache adulterado e
prova a construcao do candidato MCP. Essa prova de integridade da base
Python **nao** equivale a reproducibilidade total das dependencias Python,
assinatura Authenticode, consentimento Owner real ou release publico.
Essas etapas permanecem com suas autoridades e gates proprios.

## Coexistencia e migracao com instalacoes Studio existentes

O instalador Studio historico usa a raiz
`%LOCALAPPDATA%\\Programs\\ORDAX` e mantem um Runtime proprio, com
AppId Inno preexistente. O candidato independente usa **outra** raiz e
AppId; sua instalacao e bloqueada se detectar aquele Studio ou Runtime,
em vez de iniciar duas instancias concorrentes, sobrescrever arquivos,
destruir identidade ou compartilhar raiz de desinstalacao. O Windows
mutex `Local\\ORDAXRuntime` continua sendo o unico owner local.

Para coexistencia definitiva, deve-se migrar o instalador do Studio para
**descobrir e consumir** o OrdaX MCP instalado, e provar upgrade
in-place, rollback, estado e desinstalacao com uma so identidade executora
e nenhum conflito de processo. Essa migracao e responsabilidade coordenada
entre os owners `ordax-runtime` (host/instalacao) e `ordax-apps`
(UI Studio), sem fazer do Studio dependencia do MCP.

## Escopo

Nao alterar `ordax-os` USB Dev PR #2243, `ordax-flow` ou `ordax-gpt`
por motivo deste empacotamento; nao inferir que um dispositivo offline
foi atualizado por uma build de CI.

## Encerramento seguro sem dependencia WMI/CIM (04/11/2026)

Em teste fisico, a atualizacao transacional foi bloqueada no
`PrepareToInstall` (`ORDAX_MCP_QUIESCE_FAILED`, Inno exit 7).
A instalacao anterior foi preservada e o Supervisor restaurou a prontidao;
uma tentativa controlada posterior com o **mesmo hash oficial** concluiu
`committed`. O quiesce antigo varria todos os processos por WMI/CIM,
que pode travar no Windows fisico.

O script unico `scripts/windows/ordax-upgrade-quiesce.ps1` agora usa
`Get-Process`, seleciona somente nomes instalaveis e exige o **caminho
sob a raiz canonica**, a identidade do PID e o horario de criacao antes
de `Stop-Process -InputObject`. Revalidacao falha fechada em qualquer
troca de identidade; so um PID comprovadamente ausente tolera corrida de
encerramento. Nunca interromper arvore inteira, Python/Node externo,
novo agente, nem remover o journal `recovery-required` antes da prova.
A mesma rotina e usada pelos candidatos MCP e Studio, com gates existentes.


## Recuperação de atualização DEV — 20/11/2026

No DESKTOP-4UFL03B, a transação verificada
80b83746db6f4c709e6ec0fcd37d7c1f tentou ativar o portable canônico
da main 25d0cd198956c4b0355a1fab342dc349b01d28f5 (SHA-256
37478ba1c8a713046df090de24d2e69e05561a48eb48ccd6e660e44edecb507d).
O pacote, manifesto e hash foram verificados. A fase applying terminou em
recovery-required porque Windows recusou a movimentação da pasta de
instalação devido a um arquivo em uso. A instalação anterior 2c9bd2af
permaneceu no diretório canônico, sem transação committed.

Falha estrutural na fonte anterior: o Scheduled Task permanente OrdaX MCP
executava PowerShell com WorkingDirectory dentro da própria pasta a ser
renomeada. Desativar o agendamento e encerrar o launcher não assegurava o
fim da instância PowerShell já em execução, capaz de manter um handle da
pasta. Para corrigir sem serviço paralelo:
- a tarefa Launch passa a usar o diretório permanente de atualizações
  fora da instalação, já pertencente ao mesmo Owner e ciclo de vida;
- antes de mover o pacote, a tarefa de Upgrade termina a instância ativa
  somente da tarefa canônica OrdaX MCP, verifica que ela deixou de estar
  Running, desativa a programação e executa a quiescência de processos
  já existente, sob identidade/pasta verificadas;
- o esquema de journal, o executável, o mutex, os grants, o dispositivo,
  o pacote e a autoridade de rollback não mudam.

Esta correção de código e os contratos CI não significam que o mesmo
desktop já recebeu o novo pacote. A confirmação física exige outra
transação canônica com recibo committed e manifesto atualizado, sem
reutilizar a transação recovery-required. A investigação deve verificar
também locks independentes se o erro de movimentação persistir.

## Catálogo explícito de projetos no agente Windows independente (DEV)

O agente Windows `ORDAX Runtime.exe` usa o **registro `projects` já existente** em
`%LOCALAPPDATA%\\OrdaX\\DevAgent\\agent-settings.json`. Não existe um segundo banco,
serviço ou registro de grants. Para um vínculo futuro criado pelo **OrdaX Owner**,
o usuário registra uma identidade local opaca `project-N` e uma pasta Git real:

```json
{
  "projects": {
    "project-7": {
      "path": "C:\\\\Users\\\\ordax\\\\Documents\\\\GitHub\\\\ordax-runtime",
      "cloud_project_id": "<UUID real do Project criado pelo Owner>",
      "space_id": "<UUID real do Space existente>"
    }
  }
}
```

Os campos acima são **exemplo de estrutura**, não IDs que o Runtime gera ou
aceita como autorização; preservar as demais configurações ao editar o arquivo.
A vinculação continua dependendo do fluxo assinado Owner → intenção de 5 minutos
→ confirmação pelo Device matriculado e verificação local de `git origin`.
O Runtime valida UUIDs canônicos, identidade `project-N`, ausência de
caminhos redirecionados e correspondência exata entre repositório autorizado e
checkout cadastrado; não infere o projeto a partir do nome da pasta ou de um
repositório que o ChatGPT digitou. O retorno à Platform não contém caminho local.

O mesmo reconciliador de `ProductDeviceControlPlane` atende ao perfil
`ordax-desktop` usando a ponte Native Project Catalog do OS e ao agente
Windows usando somente o allowlist explícito. **Com 0 vínculos locais o
reconciliador não consulta o endpoint de intenções/SQL**, preservando o
orçamento de Hyperdrive. O processo precisa reiniciar pelo supervisor canônico
após um cadastro local novo; não reiniciar por uma operação de leitura.

Essa implementação **não ativa** `OWNER_PROJECT_DEVICE_BINDING_ENABLED`, não
configura automaticamente GitHub App, não cria `ordax_projects`, não emite
grants e não habilita `project-browser-automation` sozinho. Esses passos são
Owner-only; a prova E2E positiva permanece bloqueada enquanto faltarem.
O vínculo confirmado também passa a rebinder as ações `browser.*`,
`artifacts.list` e `artifact.preview` ao mesmo projeto local verificado.

The independent package-pruning step also removes Studio-only console wrappers from `site-packages/bin`, in addition to `Scripts`/`scripts`, and fails closed if any remain.

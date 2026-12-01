# OrdaX MCP — terminal vinculado ao dispositivo

## Escopo e SSOT

O comando `computer_terminal_exec` executa no dispositivo autorizado sem exigir
Space, projeto GitHub ou slug local. É uma capacidade **distinta** da já
existente `terminal_exec`, que continua restrita a projetos versionados.

- `computer.terminal_exec`: escopo **device**; fica disponível ao OrdaX MCP quando o cliente OAuth consentido está conectado à Conta OrdaX e o dispositivo exato está ativo/online. Não exige perfil Owner, grant de terminal separado nem `full_access` local.
- `terminal.exec`: escopo **project**; mantém o vínculo obrigatório de projeto/repositório, Space e autorização de projeto.
- A Platform (PostgreSQL + catálogo) autentica a Conta/cliente, verifica a propriedade e presença do dispositivo, resolve a capability e cria o receipt. O Runtime valida o contexto Product atestado, o `device_id` exato, o payload e os limites do processo.
- Ambos reutilizam `DeveloperActions._run_terminal_payload` e o executor
  `process_runner.run_command`: limites de argumentos, ambiente e timeout
  de 1 a 1800 segundos; stdout/stderr limitados; encerramento do processo
  e descendentes em timeout, sem retornar argv ou variáveis de ambiente.
- Diretório padrão no modo device: home do usuário do Runtime. `cwd`
  explícito deve ser absoluto e um diretório existente; caminhos relativos
  não serão convertidos em projetos sintéticos.
- Terminal remoto roda com as permissões do usuário do sistema operacional. Scripts podem modificar recursos aos quais esse usuário possua acesso, sempre limitados também por Windows ACL/UAC e diretórios internos protegidos do Runtime.
- A conexão device-wide não é herdada por outra máquina, por outro usuário, nem por operações de projeto.

## Gates

1. Ações de projeto não perdem as suas validações de repository binding.
2. Requisição sem sessão/consentimento ativo, sem dispositivo correspondente ou sem capability registrada não entra na fila.
3. Escopo device exige `project=null` e `space_id=null`; request com projeto continua sujeito ao binding/grant de projeto.
4. Assinatura/capabilities do Runtime precisam concordar com Platform.
5. Publicação de Runtime/Platform e prova E2E pela própria conexão OrdaX são necessárias antes de anunciar o fluxo como entregue.
6. Não modificar o instalador nem o computador por cópia manual.

## Processos persistentes de dispositivo

O Runtime reutiliza o supervisor persistente canônico (`PersistentProcessActions`)
para os seis comandos `computer_process_{start,status,list,logs,write_stdin,stop}`.
O estado reside em `state_dir/device-processes/<device_id>`, **nunca** no
diretório `processes/<project>`, e cada recibo mantém a identidade do
dispositivo, verificada na leitura. Nenhum projeto GitHub é criado.

- `computer.process_*` compartilha a autoridade device-wide da conexão ativa do OrdaX MCP; não exige perfil/process grant separado nem `full_access` local.
- O Control Plane atestado exige Conta/cliente consentidos, UUID do mesmo dispositivo, capability/receipt atual, `project=null` e operações limitadas antes da fila canônica.
- O supervisor continua responsável pelo processo filho, token de propriedade,
  handshake, logs persistentes, stdin limitado, parada cooperativa e retomada
  após reinício. Processos arbitrários do sistema ficam fora deste namespace.
- `process.*` continua usando o estado antigo por projeto sem migração
  implícita e sem herdar grants de dispositivo.
- CWD omitido usa a home do usuário Runtime. Um CWD explícito não-padrão deve
  ser absoluto e existente. A raiz de estado e a identidade do Runtime nunca
  são inferidas do argumento enviado pelo cliente.
- Não há CLI Owner nem preflight de Full Access para liberar o computador ao cliente conectado. A Platform permanece a autoridade de identidade, conexão, presença, fila e receipt.

A disponibilização ao usuário final requer CI das duas PRs, Runtime instalado
pelo mecanismo oficial, atualização do catálogo MCP no cliente e prova E2E
na própria conexão OrdaX. Nenhuma PR ativa grants por conta própria.

## Diagnóstico de compatibilidade Runtime (v1.31.0)

A ação já autorizada `computer_access_status` retorna `runtime_capabilities`
com `agent_version` e uma lista de `implemented_actions` obtida diretamente
pelo `ActionRegistry`, sem checar GitHub, Studio ou Space. Essa lista representa
**somente implementação local**: não representa grants OAuth, nem autorização
para executá-las, nem disponibilidade das ferramentas no catálogo carregado
pela conversa ChatGPT. A ausência da ação revela Runtime desatualizado.

Identidade do agente incrementada de 1.30.3 para 1.31.0; a versão de produto
Windows e a revisão do catálogo MCP continuam indicadores **independentes**,
não devem ser confundidos com a versão do executor instalado.

## Catálogo local real de Computer Control (Windows e OrdaX Native)

`computer.access_status` preserva `runtime_capabilities.implemented_actions` como
a lista histórica das sete ações de terminal/processos. **Não é o catálogo completo.**
O mesmo objeto agora inclui `registered_computer_actions` (lista ordenada) e
`registered_computer_action_count`, derivados do **ActionRegistry final** do host,
sem duplicar listas de ações. No Windows refletem as ações `computer.*` realmente
registradas; no OS Native, somente os handlers de tela/janela/entrada entregues
pelo OS aparecem, e allowlists do host são aplicadas antes da descoberta.

Esses campos indicam **registro local de implementação**, não grants OAuth,
consentimento, prontidão, autoridade de despacho, acesso remoto nem execução
comprovada. A Platform continua sendo SSOT de grants Device/Space e o OS segue
owner de políticas/handlers Native. Não habilitar ações em função da lista.

## USB OrdaX Owner DEV — leitura fisica pelo MCP (2026-11-22)

As acoes usb.list e usb.inspect sao Device, nao operacoes do Creator GUI
nem comandos livres. O Runtime Windows usa um checkout ordax-os/main
local verificado (origem Git, branch, arquivos rastreados/limpos), encontrado
de maneira inequivoca no workspace do host ou configurado pelo owner em
ORDAX_OS_SOURCE_ROOT / os_source_root. O caminho nao vem da requisicao MCP.
O adaptador canonico creator/tools/owner_dev_usb_inventory.py reutiliza as
verificacoes existentes de identidade fisica, layout das tres particoes
e superbloco Linux. O retorno distingue identificacao da midia de revisao
do OS realmente instalada (installed_revision_proven=false ate prova real).

Nao disponibilizar usb.update nem usb.repair antes de integrar o executor
fisico e readback canonicos do OS. Registro local, ferramenta Product,
catalogo no Worker, autorizacao Platform e instalacao do Runtime sao gates
diferentes. O source destas duas operacoes nao adiciona grant em producao,
nao modifica o USB, nao atualiza a EFI e nao ativa o OS. O Creator grafico
e opcional para inspecao, mas a instalacao fisica ainda nao foi entregue.

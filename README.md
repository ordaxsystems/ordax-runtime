# Forge MCP / ORDAX Runtime

**Forge MCP** is the single user-facing MCP product identity across local and remote transports. This repository owns the Windows/device Runtime and the local forge-mcp stdio distribution (no OAuth or remote token in that local process). The authenticated remote transport remains at https://mcp.ordax.com.br/mcp, owned by ordaxsystems/ordax-platform, and uses OAuth 2.1; its existing Cloudflare Worker slug ordax-mcp is an infrastructure identifier, not a second product. Forge product tools/Core/Tasks/Pages are owned by ordaxsystems/forge. The former OrdaX-branded Windows installer is retired; that retirement does not retire the remote OAuth endpoint. See docs/FORGE-MCP.md, docs/ORDAX_STUDIO_MCP_ARCHITECTURE.md and docs/IDENTITY-CUTOVER-2026-12-11.md.

## Governança documental multi-repositório

A [entrada canônica da documentação transversal](https://github.com/ordaxsystems/ordax-os/blob/main/docs/README.md) e o [contrato de ownership](https://github.com/ordaxsystems/ordax-os/blob/main/docs/contracts/repository-ownership.json) definem **onde encontrar a autoridade**, não transferem para o OS o código, as APIs locais ou as responsabilidades dos outros owners.

- Normas globais de arquitetura, composição, segurança e integração pertencem aos documentos e contratos canônicos indicados pelo índice do OS. Não duplicar essas regras aqui nem criar um SSOT paralelo.
- Este repositório continua autoridade para seu próprio source, contratos que produz, guias de operação, testes e evidências. Documentos locais não podem alterar silenciosamente contratos de outro owner.
- Em conflito, prevalecem o source/contrato vigente do owner aplicável e o índice de autoridades; planos, handoffs e evidências datadas não substituem estado vivo.
- Alterações cross-repo devem atualizar a autoridade primária e somente os links/consumidores afetados, sem sincronização artificial de versões, rebuilds ou PRs.


Canonical Windows/external-host ORDAX Runtime, device agent and specialized host adapters.

## Dois modos oficiais de IA — decisão 2026-10-15

O Runtime participa de dois fluxos distintos e eles não devem ser confundidos:

1. **ChatGPT direto do usuário** — a conversa acontece na conta ChatGPT do próprio usuário e o ChatGPT chama o **Forge MCP** remoto, publicado pela Platform, para acessar o dispositivo autorizado. Não existe OrdaX Central de inferência no caminho da conversa. Windows entrega Studio + Runtime; no OrdaX OS o Runtime é nativo. O contrato lógico de ferramentas, grants e segurança deve ser o mesmo nos dois sistemas.
2. **OrdaX Central** — apps/PCs enviam mensagens à Central, que multiplexa solicitações, chama o Model Router/provedor autorizado e devolve cada resposta à origem correta por `request_id`/sessão/dispositivo. Esse fluxo é separado do MCP direto.

A referência arquitetural canônica fica em `ordaxsystems/ordax-platform/docs/ORDAX-AI-CONNECTION-MODES.md`. O endpoint MCP atual `https://mcp.ordax.com.br/mcp` é o caminho de validação do modo direto e não deve ser descrito como “Central chamando o GPT”. O control-plane pode autenticar, registrar dispositivos, resolver grants e auditar sem se tornar relay de inferência.

Túnel e URL não são conceitos opostos: um MCP direto por dispositivo pode futuramente usar uma URL HTTPS estável publicada por um túnel/conexão segura iniciado pelo Runtime. Já clientes do modo Central normalmente usam conexões outbound HTTPS/WebSocket; se a própria Central estiver em uma máquina privada, um único túnel nela pode publicar o serviço.

## Capability Fabric, Aura e Product MCP — SSOT de execução (04/11/2026)

**Estado exato:** o Runtime não é a autoridade da instalação de apps
OrdaX nem o mecanismo de inferência da Aura. Os owners continuam
separados, sem segundo catálogo de execução:

- **OrdaX OS**: Native Store `CURRENT`, identidade/versão de
  componente instalado, semântica viva de Application Actions e
  descoberta `ordax.capability-discovery/1` do Fabric, sem
  authority de execução.
- **ordax-apps**: `app.json`, `ai/manifest.json`,
  `actions/manifest.json`, providers, compatibilidade e UI semântica
  quando houver; nenhum app precisa registrar ferramentas MCP próprias.
- **Runtime (este repositório)**:
  `ordax_dev_agent/product_gateway.py` é o catálogo de ações Product
  admitidas. No `main` observado, `PRODUCT_ACTIONS` possui **93 IDs
  declarados**; isso não representa 93 tools MCP habilitadas.
  `ordax_dev_agent/actions.py` registra as ações locais e aplica
  `allowed_action_names` de host confiável e adaptadores existentes.
  `ordax_dev_agent/capability_snapshot.py` anuncia somente a
  interseção entre Product Actions e ações locais realmente
  suportadas, **máximo 64** por snapshot de Device
  (`ordax.device-agent-capabilities/1`).
- **ordax-platform**: única autoridade remota de Device, OAuth,
  grants, leases e revogação. `capability_digest` não é a
  revisão de sessão do Fabric. A autorização do cliente MCP nunca
  decorre do manifesto do app ou da escolha do modelo local.

**Checkpoint DEV de continuidade (04/11/2026):**
a [Platform #291](https://github.com/ordaxsystems/ordax-platform/issues/291)
está **CLOSED**: o MCP executou ferramentas com recibos no Windows
físico, e cinco identidades DEV obsoletas foram revogadas. **Não**
reabrir a missão de enrollment/limpeza/grants sem regressão nova.
A integração diferente entre **Aura/Store `CURRENT` do OrdaX
Desktop Native** e as consultas Product continua pendente;
[`OS #2400`](https://github.com/ordaxsystems/ordax-os/pull/2400)
permaneceu aberta/com conflito na checagem. O plano de Owner
[`OS #2405`](https://github.com/ordaxsystems/ordax-os/pull/2405)
não é dependência do MCP DEV e mantém gates próprios de release.
O handoff atual está no
[`ordax-os`](https://github.com/ordaxsystems/ordax-os/blob/main/INTELLIGENCE-HANDOFF.md);
não implementar novamente missões concluídas nem tratar este
texto como autorização de deploy.

### Dois catálogos diferentes: evitar falso “sincronizado”

`ordax_dev_agent/application_intelligence_actions.py` implementa
`intelligence.app_catalog` e `intelligence.app_detail`, que leem
`ordax_studio/app_intelligence_registry.json` **na inicialização**.
O registro, quando fornecido no pacote/ambiente, contém
proveniência/manifestos, não comprova instalação **atual** no OS
Native. **Não há esse arquivo versionado na árvore source atual do
Runtime**, e o teste `tests/test_application_intelligence_actions.py`
prova que sua ausência retorna `available=false` (sem inventar
aplicativos). Um build específico pode trazer o arquivo, mas isso
exige verificação do artefato instalado.

A Aura usa no OS `live-verified-app-semantics.mjs` e a Store
`CURRENT`, que mudam com instalação/remoção. Portanto, não tratar
o registry empacotado do Runtime como cópia viva do Fabric nem
atualizá-lo por segundo watcher/scan. Se uma futura tool Product
afirmar “aplicativo instalado/agora disponível”, deverá observar
o **port Native OS autenticado** com Device, app ID, versão, revisão,
slot e revogação atuais. Quando essa fonte não existir, a tool
pode expor **catálogo informativo estático** com indicação clara
ou `unavailable`, nunca `installed=true` inferido.

### Gates para a próxima integração (não estão homologados)

1. Consultar quantas ações **efetivamente** constam da
   `ActionRegistry.names` do Device após os filtros de host;
   comparar com `PRODUCT_ACTIONS` e o snapshot publicado. Não
   comparar as 93 ações globais com a UI do usuário.
2. O limite atual `MAX_DEVICE_CAPABILITIES=128` lança erro se
   a interseção habilitada ultrapassar 128. Na leitura estática do
   source, cerca de 90 IDs Product correspondem aos registros
   padrão da ActionRegistry **antes dos filtros de host**;
   isso é **risco condicional**, não prova de falha no Device.
   Se ocorrer, resolver no **contrato proprietário** com
   atestação e versão/escopo compatíveis; não truncar
   silenciosamente, ampliar apenas neste repositório ou anunciar
   sucesso apesar de snapshot inválido.
3. Provar `intelligence.app_catalog/detail` com e sem registro,
   depois com instalação/atualização/remoção Native real, sem
   confundir metadado empacotado com `CURRENT`; testar token
   inválido e Device errado.
4. Provar uma Action Product real com grant e receipt, seguida de
   revogação. O modelo local Aura usa consentimento próprio do
   Personal/OS; **não** reutilizar grant OAuth como permissão da Aura.
5. Reaproveitar as PRs/owners existentes: a ponte Desktop Native
   está na [OS #2400](https://github.com/ordaxsystems/ordax-os/pull/2400);
   o gateway Conta [OS #2405](https://github.com/ordaxsystems/ordax-os/pull/2405)
   **não é dependência do MCP DEV**, pois exige release coordenado.
   Não criar outra ponte nem habilitar deploys ou grants para
   fechar um gate documental.

**Referência canônica de arquitetura/aceite:**
[Capability Fabric — SSOT e matriz operacional](https://github.com/ordaxsystems/ordax-os/blob/main/docs/CAPABILITY-FABRIC.md).
A entrada documentada aqui não implementa a ponte nem torna
as tools Product executáveis pela Aura. Os testes de source
`tests/test_device_capability_snapshot.py` e
`tests/test_application_intelligence_actions.py` não substituem
testes E2E no Device autenticado.

## OrdaX Intelligence transversal — decisão 2026-10-10

O [handoff do OS](https://github.com/ordaxsystems/ordax-os/blob/main/INTELLIGENCE-HANDOFF.md) fixa a fronteira: Runtime possui o host do dispositivo, execução/política local e adapters host autorizados; **não** passa a ser owner do Intelligence, de inferência global, do plugin Product MCP ou do Studio. A [PR #63](https://github.com/ordaxsystems/ordax-runtime/pull/63) é um experimento DEV de bridge ChatGPT Web: testes fake de loopback não autorizam ativação nem provam login real. O plugin externo (Platform) e o chat OrdaX (OS/provider) são fluxos distintos. Nenhuma mudança nesta documentação ativa provider, serviço, grant ou conexão.

Migrated from the retired `washingtonmsdj/mcp-blender` repository at commit `ce31808f950e04207f028c5925cca2da17d18553` on 2026-10-05. It is historical provenance only and is not a product authority or runtime dependency.

`ordaxsystems/ordax-runtime` is the canonical Runtime repository. Migration code may recognize the retired `mcp-blender` remote and the previous `washingtonmsdj/ordax-runtime` owner only to repoint existing managed checkouts; neither old URL is a product authority or an architectural dependency. New installs clone the `ordaxsystems` repository directly.

Product remote action recovery reuses `ProductRemoteClient` and the existing
authenticated action-status endpoint. See [Product action recovery](docs/PRODUCT-ACTION-RECOVERY.md)
for request identity, transport limits, uncertain submission/completion and the
separate PostgreSQL cutover dependencies. Source version is owned exclusively by
`pyproject.toml`; source tests do not establish an installed or production release.


### Product MCP session binding: persistent routing, not heartbeat lease

For the direct ChatGPT Product MCP path, a confirmed conversation-to-device
binding is persistent routing owned by `ordax-platform`. Runtime heartbeats
publish presence/readiness and may schedule checks for a pending short-lived
challenge, but they do **not** renew the binding and inactivity must not force
periodic re-attestation. Current OAuth consent and grants remain independently
revalidated by Platform. Do not add a 30-minute Runtime session TTL, sliding
lease, target auto-switch, or heartbeat-based authorization.

Device-only presence uses the existing [Product presence client](docs/PRODUCT-DEVICE-PRESENCE-CLIENT.md)
with a verified canonical UUID/credential, bounded receipts and a total deadline.
It rejects inherited account authentication. The normal legacy heartbeat is not
rewired automatically; production cutover remains a separate coordinated gate.

**Forge MCP is the only active MCP distribution identity.** Its Windows
installer configures a local stdio executable launched by the MCP host; it
does not register a Scheduled Task, start a detached MCP daemon, or configure
a remote OAuth endpoint. The former OrdaX MCP Windows distribution is
historical migration/recovery material, not a supported parallel installer.
See [Forge MCP](docs/FORGE-MCP.md) and the
[identity cutover record](docs/IDENTITY-CUTOVER-2026-12-11.md).

Native OS composition can call `ordax_dev_agent.main.run(config,
device_credential_provider=identity_store.read_enrolled_credential)` in the owning
process's main thread. `config` is an explicit `AgentConfig` supplied by the OS;
this entry does not read Windows environment defaults or create a second device
token. It uses the same dispatch loop, Product transport, Central attestation,
lease renewal and terminal-result recovery as the existing CLI. Local policy and
remote device grants still apply; this API does not authorize itself.

The host may choose `status_port=0` for an OS-assigned loopback port, keeping the
Runtime status listener separate from the Native Surface listener. Native calls
exclude Win32 graphical actions by default. `computer_adapter` may supply a
mapping of implemented graphical action names to typed handlers; only the
existing graphical contracts can be replaced, and shared local policy and
dispatch locking apply before those handlers run. Unsupported actions are not
advertised and cannot fall back to Windows handlers.

This is a source composition seam, not an installed OS Runtime. Native activation
still requires OS-owned packaging and lifecycle (one heartbeat owner), native
policy, device-scoped grants and device verification. The existing graphical
computer-control handlers remain Windows-specific; Linux graphical control is
not claimed by this change. The source integration test executes a real file
action with isolated transport and verifies local denial, shutdown and no token
duplication; it is not evidence of a command executed on a physical notebook.

The [native executable recipe](native/ordax-product-agent/README.md) builds an
unsigned Owner USB candidate with pinned build inputs and an offline executable
probe. It bundles the Python executor; no device-side Python or Bash installation
is required. Candidate creation does not install or activate the OS Runtime.


## Local application hosts: semantic capability negotiation

`ordax_dev_agent.local_host_client` is a generic loopback-only consumer of
a local application's `GET /api/capabilities` manifest. It does not copy
application-specific business rules into the Runtime and does not install
another MCP, host, HTTP server or OAuth grant. The existing authorized
`computer.terminal_exec` transport may invoke the client.

The owner can add new operations to the application's manifest without adding
another Product MCP tool for each new button. Each operation declares an ID,
method, safe route and read/write effect. The caller supplies the exact
expected versioned host contract; mismatched contracts, unlisted routes,
redirects and unsafe paths are rejected.

Example for a local host on port 8769 (the application remains the authority):

```python
from ordax_dev_agent.local_host_client import LocalAppHost

host = LocalAppHost(port=8769, expected_contract="tonart.curadoria.host/2")
print(host.capabilities()["operations"])
print(host.invoke("models.list", params={"page": 1, "limit": 2}))

# Write calls additionally require a user-authorized local token file:
# host = LocalAppHost(port=8769, expected_contract="...",
#                     token_file="C:/path/to/private/token.txt")
# host.invoke("gallery.append", body={"group_key": "...",
#                                     "revision": 3, "message_ids": [100]})
```

CLI: `python -m ordax_dev_agent.local_host_client --port 8769
--contract tonart.curadoria.host/2`. Use `--operation` with
`--params` (JSON) for reads; `--body` (JSON) and `--token-file`
for explicit writes. Images use `--output-file` (create-only), never
unbounded binary output on stdout. Page and batch limits bound individual
requests, not the total number of models or images a host can manage.

This bridge does not authorize publication, editorial approval, grants,
or unauthorized access; host-side checks remain authoritative.

# ORDAX Studio — Computer Control policy

Computer Control is a typed capability of ORDAX Runtime. It can provide broad remote-desktop-class computer control, but it remains auditable and bounded by the authority Windows actually grants to the installed Runtime/session.

## Authority model

A remote Product MCP device action is executable when the Platform authenticates the connected OAuth client, confirms the account-owned device is active/online, resolves the exact device destination and capability, and commits its audit/queue receipt. The Runtime then validates the typed payload and dispatch provenance.

For device-wide `computer.*` actions, the active Product connection is the computer-access authority. There is no second Full Access toggle, Owner Dev profile, or separate grant per computer tool. The Runtime applies this connection only during the authenticated dispatch for its own exact `device_id`, and only when the request has no project/Space scope.

Project-scoped operations such as `terminal.exec`, `process.*`, and project browser/workspace access retain their own canonical project binding and project grants. Local-only Computer Control continues to use the local policy below. An online status alone never authorizes a different account, device, project, or unauthenticated caller.

## Local policy SSOT

The canonical local policy is the `computer_access` section of:

`%LOCALAPPDATA%\OrdaX\DevAgent\agent-settings.json`

Example:

```json
{
  "computer_access": {
    "enabled": true,
    "full_access": false,
    "full_filesystem": false,
    "allowed_roots": ["C:\\Users\\USER\\Documents\\github"],
    "allowed_applications": ["notepad.exe"]
  }
}
```

Existing installations that do not yet contain `full_access` are interpreted as `false`.

## Local-only modes

These settings govern local Computer Control invocations and remain useful for bounded local operation. They are not a second permission gate for an authenticated, device-wide Product MCP dispatch:

### Bounded

`full_access=false` keeps the existing least-privilege controls:

- filesystem actions use `allowed_roots`, unless the owner separately enables `full_filesystem=true`;
- application launch uses `allowed_applications`;
- `allowed_applications` defaults to an empty list, so `computer.launch_app` is denied until the owner allows an executable.

Entries in `allowed_applications` may be absolute `.exe` paths or `.exe` basenames. Basenames are resolved to a concrete executable path before use; policy compares normalized resolved paths.

### Full Access

`full_access=true` is an explicit local owner choice for users who want Remote Desktop Commander-class coverage.

In this mode:

- ORDAX `allowed_roots` restrictions are not applied to supported filesystem actions;
- ORDAX `allowed_applications` restrictions are not applied to supported application launch/control actions;
- the normal typed Computer Control gateway, action validation, remote identity/grants and receipt/audit path remain in force;
- Windows/UAC remains the final platform boundary. Full Access does not bypass elevation, protected resources, another user/session or permissions the Runtime process does not possess.

A remote MCP/AI client cannot edit or persist local settings. However, the authenticated Product Gateway may supply a temporary, unforgeable device-dispatch context after Platform verification. For the exact online device and no project scope, the Runtime applies the device-wide connected-computer policy for that dispatch without writing `full_access` to local settings. Local-only invocations continue to respect these settings.

## Managed deployment overrides

Environment overrides exist for managed deployments:

- `ORDAX_COMPUTER_ACCESS_ENABLED`
- `ORDAX_COMPUTER_FULL_ACCESS`
- `ORDAX_COMPUTER_FULL_FILESYSTEM`
- `ORDAX_COMPUTER_ALLOWED_ROOTS`
- `ORDAX_COMPUTER_ALLOWED_APPLICATIONS`

On Windows, path-list environment values use the platform path separator (`;`). Invalid policy fails closed. Environment-managed fields are exposed as managed in Studio and are not overwritten by local UI saves.

## Studio surface

The Studio computer panel no longer administers device-wide permission profiles or a second local Full Access approval for Product MCP. It reports the connected-device rule and live activity. Local bounded policy remains a Runtime/host concern for local-only calls or managed deployments; it is not required again for the remote device dispatch.

## App launch

`computer.launch_app` does not use a shell. The Runtime resolves one Windows `.exe` and validates bounded arguments. The shared external-process environment removes inherited `ELECTRON_RUN_AS_NODE` so a GUI Electron app is not silently executed as Node.js; explicitly authorized terminal overrides remain available.

- Bounded mode requires the resolved executable in `allowed_applications`.
- Full Access accepts supported `.exe` applications without maintaining an ORDAX per-app allowlist.

This does not convert Computer Control into an unaudited shell. If terminal/shell capabilities are supported, they remain separate typed actions with their own authorization and validation.

## Terminal nativo e processos supervisionados

O Runtime **já oferece** execução nativa de processos; não se deve criar outro executor/MCP para substituir `computer.type`. Estas ações atendem necessidades diferentes:

- `terminal.exec`: execução pontual de `argv` diretamente no host (`shell=false` por padrão). Somente `command` com `shell=true` explícito passa pelo interpretador do sistema. O diretório de trabalho pertence a um projeto registrado, mas **isso não é sandbox**: o processo conserva as permissões do usuário Windows.
- `process.start`, `process.status`, `process.logs`, `process.write_stdin` e `process.stop`: processos persistentes supervisionados, pertencentes ao projeto, com identidade e logs; não usar automação de teclado para executar CLI.
- O token interno de propriedade do supervisor permanece no estado local do Runtime; respostas de start/status/list não o expõem ao cliente MCP.
- `computer.type`, `computer.click`, `computer.focus_window` e demais ações gráficas: interação legítima com aplicativos GUI, não um canal substituto para comando de terminal.

**Escopo device versus projeto:** `computer.terminal_exec` e `computer.process_*` são device-wide: no OrdaX MCP, a conexão ativa da Conta OrdaX com esse dispositivo habilita essas capacidades sem perfil extra por ferramenta. `terminal.exec` e `process.*` continuam project-scoped e exigem vínculo canônico de repositório/Space/projeto e grant de projeto; conexão do dispositivo não transforma uma ação de projeto em ação global.

**Contrato de execução:** argumentos estruturados são preferenciais para evitar problemas de quoting e de injeção por concatenar strings; `shell` só aceita booleano real. Ambiente, diretório, tempo máximo e saída possuem limites validados. Uma falha ao iniciar o executável retorna `terminal_launch_failed`, sem republicar argumentos ou valores do ambiente. Para trabalhos duradouros, usar o supervisor `process.*`, não um `terminal.exec` de duração indefinida.

**Recuperação MCP:** uma chamada remota pode ter conclusão incerta após timeout de rede. Recuperar o `request_id` por `product_action_status` / status da ação; não reenviar o mesmo comando às cegas. Quando a superfície MCP publicada não anunciar as ferramentas `terminal_exec` / `process_*`, isso é uma pendência de publicação/autoridade do gateway, **não evidência de ausência do executor nativo**. A descoberta deve diferenciar ferramenta indisponível de grant inexistente.

## Filesystem

- Bounded mode restricts filesystem actions to `allowed_roots`.
- `full_filesystem=true` removes only the filesystem root restriction while retaining the application allowlist.
- `full_access=true` removes both ORDAX filesystem-root and application allowlist restrictions.

## Auditability

`computer.access_status` exposes the effective non-secret local policy so Studio and authorized MCP clients can explain the active mode.

Remote Computer Control actions continue through Product MCP, Cloudflare authorization, ORDAX Runtime validation and the existing receipt/audit path. Full Access changes the local resource allowlist decision; it does not remove authentication, grants, typed validation or audit.

## Princípio de acesso do proprietário

O acesso remoto de computador é autorizado pela **Conta OrdaX conectada, cliente OAuth consentido, dispositivo registrado e presença ativa desse mesmo dispositivo**. Para ações device-wide, não existe uma segunda escolha Owner Dev nem autorização Full Access separada. A autoridade de execução continua restrita à identidade e ao `device_id` verificados pela Platform; texto de prompt não cria autoridade.

O Runtime preserva a integridade de seus próprios arquivos de estado e de execução, que devem ser modificados somente pelas superfícies oficiais de configuração e atualização. Não há classificação automática confiável de arquivos pessoais por nome ou extensão: o proprietário deve considerar que Full Access pode alcançar também conteúdos privados armazenados no computador. Autorizar acesso integral tem efeito amplo, inclusive sobre o material sensível legível pelo processo, e **avisos do GPT/Grok não substituem a autorização da Conta OrdaX nem o controle de destino**. Nenhum provedor externo recebe dados automaticamente apenas por estar conectado; as ferramentas acionadas continuam seguindo seu fluxo de autorização, resultado e auditoria.

A revogação do consentimento/conexão do cliente ou a desativação do dispositivo na Conta OrdaX impede novos despachos Product. O bloqueio administrativo local continua disponível para operação local/gerenciada. As proteções de identidade, cliente, dispositivo, sessão, audit receipt, diretórios protegidos e Windows/UAC permanecem ativas.

## Adaptador gráfico do OrdaX OS Native (contrato de integração)

O Runtime é o mesmo no Windows e no OrdaX OS, mas **não** usa Win32,
Pillow ou a automação do desktop Windows como fallback Native. Para o OS
habilitar suas próprias interfaces gráficas, o componente Native pode importar
**somente** o módulo entregue pela imagem verificada do OS em
`<system-root>/surface/runtime/product_computer_adapter.py`. O módulo deve
exportar `build_computer_adapter() -> Mapping[str, Callable]`, com handlers
`(payload: dict) -> ActionResult` para um subconjunto das ações já
definidas em `COMPUTER_GRAPHICAL_ACTIONS` (ex.: `computer.windows`,
`computer.screen_info`, `computer.click`, `computer.type`).

O OS é **owner** das implementações reais de compositor, janela, entrada,
captura e política/consentimento local. O Runtime apenas valida nomes e handlers,
registra capacidades efetivamente implementadas e reaproveita a fila, locks,
grant remoto, recibo e validação tipada do MCP canônico. O módulo é carregado
somente em `--run --distribution-profile owner-development --product-mode usb
--full-access`, após validação da identidade/visibilidade Owner. Arquivo
ausente gera catálogo gráfico vazio; arquivo simbólico, inseguro, sem factory
ou com ação não permitida falha fechado. Não criar alternativa de UI no Runtime.

**Não confundir** `--full-access` DEV com autorização remota: cada ação ainda
exige grant Device/Space/Product e política local correspondente. A integração
física e a implementação do adaptador são responsabilidade de
`ordaxsystems/ordax-os`; a presença do contrato neste repositório não é
evidência de que o compositor/Surface Native do OS já disponibilize mouse,
teclado ou screenshots. Preservar o mesmo `ProductDeviceIdentityStore`, o
Supervisor OS e a única instância nativa.

Teste de contrato: `tests.test_native_product_package` no runner Linux.

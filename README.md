# Esteira de acessos da Nimbus

Agente + workflow com **Google ADK 2.16.0** que transforma um pedido do RH em texto livre
(admissão ou desligamento) em **exatamente** os acessos previstos na política, criados **uma
única vez**, com **aprovação do gestor** para o que é sensível e **trilha de auditoria** por pedido.

> O modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.

- [Arquitetura](#arquitetura)
- [Garantias](#garantias)
- [Como rodar](#como-rodar)
- [Limitações do framework e contornos](#limitações-do-framework-e-contornos)

---

## Arquitetura

### Visão geral

```
                  ┌──────────────── API FastAPI :8000 (esteira/api.py) ────────────────┐
 RH / gestor ───► │ POST /pedidos · POST /pedidos/{id}/respostas · GET /pedidos/{id}    │
                  │ GET /pedidos/{id}/trilha                                            │
                  └───────────────┬─────────────────────────────────────────────────────┘
                                  │ Runner + App do ADK (esteira/execucao.py)
                                  │ sessões em SQLite (DatabaseSessionService) + AuditoriaPlugin
                                  ▼
                        Workflow do ADK (esteira/workflow.py)
                   │                 │                         │
         diretório via MCP     dados/politica.json      sistemas simulados :8100
         :8765/mcp             (esteira/politica.py)    (esteira/sistemas/*)
         (esteira/diretorio.py)
```

O único componente não determinístico é o agente `extrair`. Todo o resto é código: a conferência
no diretório, a política, as chamadas aos sistemas, o roteamento, a junção e a persistência.

### O grafo do workflow

Definido em [`criar_workflow`](esteira/workflow.py#L259-L283):

```
START → preparar → extrair (LlmAgent) → validar_pedido ─┬─ "faltante"     → perguntar_rh ──(volta)──► preparar
                                                        │
                                                        ├─ "admissao"     → calcular_acessos_pedido ─┬→ prov_email  ─┐
                                                        │                                           ├→ prov_github ─┤
                                                        │                                           ├→ prov_chat   ─┼→ juntar_admissao → concluir_admissao
                                                        │                                           ├→ prov_nuvem  ─┤
                                                        │                                           └→ aprovacao_gestor → prov_sensiveis ─┘
                                                        │
                                                        └─ "desligamento" → planejar_revogacao ─┬→ rev_email  ─┐
                                                                                                ├→ rev_github ─┼→ juntar_desligamento → concluir_desligamento
                                                                                                ├→ rev_chat   ─┤
                                                                                                └→ rev_nuvem  ─┘
```

### Cada nó e por que ele é assim

| Nó | Tipo | O que faz | Por quê |
|---|---|---|---|
| [`preparar`](esteira/workflow.py#L64-L80) | código | Guarda o texto original e cada resposta do RH no estado da sessão; consulta o catálogo (`listar_times`, `listar_cargos`) **pelo MCP** e monta a entrada do agente. | O agente recebe o catálogo real do diretório e o histórico de perguntas e respostas, sem precisar chamar ferramentas. Isso reduz chamadas ao modelo e evita a resposta vazia depois de uma chamada de ferramenta. |
| `extrair` ([`criar_agente_extrator`](esteira/agente.py#L53-L61)) | **LlmAgent** | Transforma o texto em [`PedidoExtraido`](esteira/agente.py#L18-L33) (`output_schema`): tipo, pessoa, time, cargo e nível, com `null` no que não foi dito. | Única etapa que precisa de linguagem natural. O output schema força uma saída estruturada. O agente não decide acesso nenhum. |
| [`validar_pedido`](esteira/workflow.py#L84-L103) | código | Confere o extraído no diretório **pelo MCP** ([`validacao.py`](esteira/validacao.py#L53-L129)), grava o pedido estruturado na trilha e roteia com `Event(route=...)`. | O que o modelo devolve nunca é aceito sem conferência. Dado faltante ou inexistente vira uma **pergunta** montada em código, sem chute. |
| [`perguntar_rh`](esteira/workflow.py#L107-L112) | código + `RequestInput` | Pausa o fluxo com a pergunta (`tipo: dado_faltante`). A resposta vira a saída do nó e volta para `preparar`. | É um ciclo no grafo, com aresta roteada. Nada é criado antes de o pedido passar pela validação. |
| [`calcular_acessos_pedido`](esteira/workflow.py#L121-L126) | código | Aplica [`dados/politica.json`](esteira/politica.py#L55-L77) ao time e ao nível. | **Garantia 1**: a política decide, não o modelo. |
| `prov_email`, `prov_github`, `prov_chat`, `prov_nuvem` ([`_no_provisionar`](esteira/workflow.py#L129-L140)) | código, em paralelo | Cada um atende **um** sistema com os acessos **não sensíveis**, usando os clientes idempotentes. | **Garantias 3 e 4**: o ADK roda cada ramo como uma task asyncio, e os quatro sistemas são atendidos ao mesmo tempo. |
| [`aprovacao_gestor`](esteira/workflow.py#L144-L168) | código + `RequestInput`, em paralelo | Quinto ramo. Se há sensíveis, pausa com `tipo: aprovacao`, o gestor (vindo do diretório) e os acessos sensíveis (vindos da política). | **Garantia 2**: a pausa vale só para este ramo, e os irmãos terminam de criar os não sensíveis. |
| [`prov_sensiveis`](esteira/workflow.py#L172-L201) | código | Cria os sensíveis **só** com `aprovado: true`. Com recusa, termina sem eles e sem erro. | A lista de sensíveis é recalculada pela política, e não tirada da resposta. |
| `juntar_admissao` / `juntar_desligamento` | `JoinNode` | Espera **todos** os ramos concluírem. | O pedido só conclui quando todos os sistemas terminaram. |
| [`concluir_admissao`](esteira/workflow.py#L205-L218) / [`concluir_desligamento`](esteira/workflow.py#L243-L251) | código | Consolida `criados` / `revogados` e marca o pedido como concluído. | Saída terminal única do workflow. |
| [`planejar_revogacao`](esteira/workflow.py#L227-L228) + `rev_*` ([`_no_revogar`](esteira/workflow.py#L231-L239)) | código, em paralelo | Revoga tudo da pessoa nos quatro sistemas. | **Garantia 5**. |

### Os outros componentes

- **Diretório pelo MCP**: [`esteira/diretorio.py`](esteira/diretorio.py) é um cliente MCP (streamable HTTP) das ferramentas `listar_times`, `consultar_time`, `listar_cargos` e `consultar_colaborador`. O código **nunca** lê `dados/diretorio.json`, e as consultas aparecem em `var/diretorio-consultas.log`.
- **Clientes dos sistemas**: [`esteira/sistemas/`](esteira/sistemas/) tem um módulo por sistema, cada um com a sua estratégia de idempotência, e uma base comum de retentativa ([`base.py`](esteira/sistemas/base.py)).
- **Execução e persistência**: [`esteira/execucao.py`](esteira/execucao.py) tem o `Runner` e o `App` do ADK, com `DatabaseSessionService` em `var/sessoes.db` e `ResumabilityConfig(is_resumable=True)`. O `pedido_id` é o id da sessão. [`esteira/repositorio.py`](esteira/repositorio.py) guarda a situação e a pendência de cada pedido em `var/esteira.db`.
- **Auditoria**: [`esteira/auditoria.py`](esteira/auditoria.py) tem o `AuditoriaPlugin`, um plugin do ADK, e os registros explícitos, numa tabela SQLite.
- **API**: [`esteira/api.py`](esteira/api.py) é uma FastAPI no contrato do enunciado. Cada chamada só devolve quando o pedido conclui ou pausa esperando uma pessoa.

### Escolha do modelo

O modelo vem de `GEMINI_MODEL` no `.env` (padrão: **`gemini-3.5-flash`**). Medimos com
[`scripts/medir_latencia.py`](scripts/medir_latencia.py), usando as frases do fluxo do avaliador:

| Modelo | Latência por chamada | Extração | Uso |
|---|---|---|---|
| `gemini-3.5-flash` | 3 a 5 s | correta | **padrão**; fluxo do avaliador (passos 1 a 11) validado com ele |
| `gemini-2.5-flash` | ~1 s | correta | usado no desenvolvimento; fluxo completo também validado |
| `gemini-3.5-flash-lite` | ~1 s | correta | desaconselhado como principal: modelos menores trocam cargo e nível |

Escolhemos o `gemini-3.5-flash` como padrão por ser o mais capaz entre os que acertaram tudo e por ter
uma cota separada da que foi usada no desenvolvimento (a cota gratuita é diária e por modelo). Com ele,
cada pedido leva de 4 a 10 s na API. O fluxo completo do avaliador faz cerca de 12 chamadas ao modelo.
Para trocar, basta mudar `GEMINI_MODEL` no `.env`.

---

## Garantias

### Garantia 1: quem decide acesso é a política

- **Onde:** [`esteira/politica.py` → `calcular_acessos`](esteira/politica.py#L55-L77), chamada pelo nó [`calcular_acessos_pedido`](esteira/workflow.py#L121-L126).
- **Como:**
  - Soma os blocos `todos`, `por_time[time]` e `por_nivel[nivel]` de `dados/politica.json`, sem repetição.
  - Marca `sensivel=True` no que aparece em `sensiveis` ([linha 76](esteira/politica.py#L76)).
  - Time ou nível sem bloco na política geram erro, e nada é inventado.
- **Por que não depende do modelo:**
  - O agente só devolve texto estruturado (time, cargo e nível). Ele não tem ferramenta nem campo para listar acessos.
  - Time e nível ainda são conferidos no diretório pelo MCP ([`validacao.py`](esteira/validacao.py#L77-L129)) antes de chegarem à política.
  - Os sensíveis aprovados também saem da política ([`prov_sensiveis`, linha 194](esteira/workflow.py#L194)), e não da resposta do gestor.
  - O código não importa nada de `nimbus/`.

### Garantia 2: nada sensível sem o gestor

- **Onde:**
  - [`aprovacao_gestor`](esteira/workflow.py#L144-L168) e [`prov_sensiveis`](esteira/workflow.py#L172-L201), no grafo [linha 279](esteira/workflow.py#L279).
  - Retomada pela API em [`Esteira.responder`](esteira/execucao.py#L74-L100).
  - Pendência lida dos eventos da sessão em [`_pendencia_aberta`](esteira/execucao.py#L159-L182).
  - 409 garantido por [`repositorio.fechar_pendencia`](esteira/repositorio.py#L79-L91).
- **Como:**
  - Ramo paralelo com `RequestInput` (`tipo: aprovacao`, `gestor`, `acessos_sensiveis`). Os ramos `prov_*` só recebem os acessos **não sensíveis**.
  - O `RequestInput` pausa só aquele ramo; os irmãos terminam antes de a API responder.
  - A resposta vira um `FunctionResponse(id=<pendencia_id>, name="adk_request_input")` enviado ao `Runner`.
  - `prov_sensiveis` só cria com `aprovado is True` ([linha 189](esteira/workflow.py#L189)). Recusa conclui o pedido sem erro.
- **Sobrevive ao reinício:**
  - Sessões e eventos ficam no `DatabaseSessionService` (SQLite), e pedidos e pendências em `var/esteira.db`.
  - Ao receber a resposta depois de um reinício, o ADK reconstrói o estado dos nós a partir dos eventos salvos e não roda de novo os ramos já concluídos. O registro dos sistemas mostra só as duas escritas sensíveis depois da retomada.
- **Por que não depende do modelo:** o gestor vem do diretório (MCP), os sensíveis vêm da política e a decisão vem de uma resposta booleana validada em [`_validar_resposta`](esteira/execucao.py#L185-L193). O modelo não participa.

### Garantia 3: cada acesso acontece uma vez só

- **Onde:**
  - Base em [`esteira/sistemas/base.py`](esteira/sistemas/base.py): [`com_retentativa`](esteira/sistemas/base.py#L125-L144) e [`STATUS_TRANSITORIOS`](esteira/sistemas/base.py#L31).
  - Um módulo por sistema (tabela abaixo).
  - Segunda camada com `RetryConfig` nos nós ([`RETENTATIVA_NO`](esteira/workflow.py#L39)).
- **Como:** toda falha transitória (503, 504, outros 5xx, 429 e erro de rede) é repetida com backoff exponencial até concluir. A segurança vem de **cada tentativa ser idempotente**:

| Sistema | Estratégia | Código |
|---|---|---|
| E-mail | 409 = já existe. Depois de um 504 que gravou, a repetição recebe 409, tratado como sucesso. Remoção: 204 ou 404 contam como sucesso. | [`email.py` L15-L32](esteira/sistemas/email.py#L15-L32) |
| GitHub | PUT e DELETE já são idempotentes. | [`github.py` L30-L44](esteira/sistemas/github.py#L30-L44) |
| Chat | Lê o canal antes. Toda tentativa reenvia a **mesma** `Idempotency-Key` (`pedido:canal:email`): 503 não aplica, e depois de um 504 a repetição devolve 200 com o registro anterior. | [`chat.py` L35-L55](esteira/sistemas/chat.py#L35-L55) |
| Nuvem | Sem chave de idempotência: **relê `GET /nuvem/papeis?email=` antes de cada tentativa** e só faz POST se o papel não existe. Depois de um 504 que gravou, a releitura encontra a atribuição e não escreve de novo. | [`nuvem.py` L23-L39](esteira/sistemas/nuvem.py#L23-L39) |

- **Por que não depende do modelo:**
  - A estratégia é código determinístico. Nenhuma chamada do registro chega a ter efeito `duplicado`, porque não existe "criar o repetido e limpar depois".
  - Repetir um nó inteiro (`RetryConfig`) ou retomar após reinício também é seguro, pelo mesmo motivo.

### Garantia 4: os quatro sistemas em paralelo

- **Onde:**
  - Arestas [`(calcular_acessos_pedido, provisionamentos, juntar_admissao)`](esteira/workflow.py#L278) e [`(planejar_revogacao, revogacoes, juntar_desligamento, ...)`](esteira/workflow.py#L281).
  - Os nós vêm de [`_no_provisionar`](esteira/workflow.py#L129-L140) e [`_no_revogar`](esteira/workflow.py#L231-L239).
- **Como:**
  - Uma tupla de nós numa cadeia de arestas é um *fan-out* no ADK: cada ramo vira uma task asyncio do `Workflow`, e o `JoinNode` só dispara quando todos concluem.
  - Dentro de cada sistema, os recursos também são atendidos em paralelo com `asyncio.gather` ([`operacoes.py`](esteira/sistemas/operacoes.py#L16-L31)).
- **Evidência:** a admissão da Carla faz oito escritas de cerca de 0,8 s cada e conclui em ~2 s. No `GET /admin/registro`, as chamadas a sistemas diferentes têm intervalos sobrepostos.
- **Por que não depende do modelo:** o paralelismo é a forma do grafo, fixada em código.

### Garantia 5: desligamento não deixa sobra

- **Onde:** [`operacoes.revogar`](esteira/sistemas/operacoes.py#L34-L48), [`_revogar_nuvem`](esteira/sistemas/operacoes.py#L51-L64) e [`politica.universo_revogacao`](esteira/politica.py#L80-L94). A rota é escolhida em [`validar_pedido`](esteira/workflow.py#L84-L103).
- **Como:**
  - A pessoa é confirmada como colaboradora ativa no diretório (MCP), e o e-mail vem de lá.
  - Os quatro `rev_*` rodam em paralelo:
    - **E-mail:** DELETE da conta.
    - **GitHub e chat:** varrem **todos** os times e canais que aparecem em qualquer bloco da política, incluindo sensíveis.
    - **Nuvem:** parte das atribuições **reais** daquele e-mail e relê até a lista ficar vazia.
  - Sistema fora do ar: retentativa até concluir.
  - Todas as operações usam o e-mail da pessoa no caminho ou no filtro, então ninguém mais é tocado.
- **Por que não depende do modelo:** o modelo só identifica que é um desligamento e de quem. A pessoa é confirmada no diretório, e o que revogar é decidido por código.

### Trilha de auditoria

- **Onde:** [`esteira/auditoria.py`](esteira/auditoria.py), exposta em [`GET /pedidos/{id}/trilha`](esteira/api.py#L81-L86).
- **Fontes:**
  - [`AuditoriaPlugin.on_event_callback`](esteira/auditoria.py#L88-L121) registra a conclusão de cada nó (saída e rota), as pausas (`pergunta_rh` e `pedido_aprovacao`) e os erros.
  - Registros explícitos cobrem o resto:
    - `pedido_estruturado`, gravado em [`validar_pedido`](esteira/workflow.py#L84-L103);
    - `resposta_rh`, `resposta_gestor`, `pedido_recebido` e `situacao`, gravados em [`execucao.py`](esteira/execucao.py);
    - `decisao_gestor`, gravado em [`prov_sensiveis`](esteira/workflow.py#L172-L201);
    - `chamada_sistema`, uma por chamada HTTP, inclusive tentativas que falharam, com o corpo enviado, o status e a resposta, via [`observador_de`](esteira/auditoria.py#L75-L81) nos clientes.
- **Persistência:** a trilha fica no SQLite e continua disponível depois de reiniciar a API.

---

## Como rodar

### Pré-requisitos

- Python 3.12+ e [uv](https://docs.astral.sh/uv/).
- Uma chave do [Google AI Studio](https://aistudio.google.com/apikey).

### Variáveis do `.env`

Copie o exemplo e preencha a chave. O `.env` não é versionado.

```bash
cp .env.example .env
```

| Variável | Obrigatória | Padrão | Uso |
|---|---|---|---|
| `GOOGLE_API_KEY` | sim | — | Chave do Google AI Studio |
| `GEMINI_MODEL` | não | `gemini-3.5-flash` | Modelo do agente extrator |
| `NIMBUS_SISTEMAS_URL` | não | `http://127.0.0.1:8100` | Sistemas simulados |
| `NIMBUS_DIRETORIO_URL` | não | `http://127.0.0.1:8765/mcp` | Diretório (MCP) |

> Os padrões usam `127.0.0.1` em vez de `localhost`: no Windows, `localhost` tenta IPv6 primeiro e
> cada nova conexão fica cerca de 2 s mais lenta. Os serviços são os mesmos.

### Subir tudo

Na raiz do projeto, em **três terminais**:

```bash
uv sync

uv run nimbus-sistemas     # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio    # terminal 2: diretório em http://localhost:8765/mcp
uv run esteira-api         # terminal 3: a API da esteira em http://localhost:8000
```

Os dados da esteira (sessões, pedidos e trilha) ficam em `var/sessoes.db` e `var/esteira.db`. Para
começar do zero, pare a API e apague esses dois arquivos.

### Exemplo de uso

```bash
curl -X POST http://localhost:8000/pedidos -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'

curl -X POST http://localhost:8000/pedidos/<pedido_id>/respostas -H "Content-Type: application/json" \
  -d '{"pendencia_id": "<id>", "resposta": {"aprovado": true}}'

curl http://localhost:8000/pedidos/<pedido_id>
curl http://localhost:8000/pedidos/<pedido_id>/trilha
```

> No Git Bash do Windows, um `curl -d` com acentos pode sair com a codificação errada e a API
> responde 422. Nesse caso, use o PowerShell (`Invoke-RestMethod`) ou mande o corpo de um arquivo
> UTF-8 (`--data-binary @pedido.json`).

### Conferir com o verificador

```bash
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
uv run nimbus-verificar --pessoa marcos.vieira@nimbus.dev --desligado
```

---

## Limitações do framework e contornos

| O que encontramos no ADK 2.16 | Como contornamos |
|---|---|
| Para responder a uma pausa fora do `adk web`, é preciso enviar ao `Runner` um `FunctionResponse` com o `id` da pausa. O ADK só procura a pausa por esse `id`, e a mensagem não pode misturar texto com a resposta. | [`Esteira.responder`](esteira/execucao.py#L74-L100) usa o `interrupt_id` do `RequestInput` como `pendencia_id` da API e envia `FunctionResponse(id=pendencia_id, name="adk_request_input", response={"result": ...})`. |
| O `RequestInput` pausa só o próprio ramo, e o `run_async` termina quando os ramos irmãos acabam. | A API só responde depois que o `run_async` termina. Por isso, numa pendência de aprovação, os não sensíveis já estão criados quando a resposta chega ao RH. |
| A saída de um `LlmAgent` não é garantida ao plugin como saída de nó. | O pedido estruturado é registrado explicitamente na trilha pelo nó de código [`validar_pedido`](esteira/workflow.py#L84-L103). |
| Na retomada com `is_resumable`, o ADK reemite eventos de nós já concluídos. | A trilha usa uma chave de deduplicação por nó e saída ([`_registrar_evento`](esteira/auditoria.py#L101-L121)). O estado da pendência é recalculado dos eventos da sessão ([`_pendencia_aberta`](esteira/execucao.py#L159-L182)). |
| Ramos paralelos que escrevem na mesma chave de `ctx.state` disputam o valor. | Cada ramo usa a sua própria chave (`criados_email`, `criados_chat` etc.), consolidadas pela API. |
| A contagem de tentativas do `RetryConfig` não é persistida entre retomadas. | A garantia de não duplicar não depende dessa contagem: cada operação é idempotente, e a retentativa principal fica no cliente HTTP. |

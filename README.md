# Esteira de acessos da Nimbus

Uma API que recebe pedidos de admissão e desligamento escritos em português pelo RH e os transforma exatamente nos acessos previstos na política. Cada acesso é criado uma única vez nos quatro sistemas da Nimbus (e-mail, GitHub, chat e nuvem), e os acessos sensíveis só entram com aprovação do gestor do time.

Construída com Google ADK 2.17.1 (workflow em grafo, `LlmAgent` com `output_schema`, `RequestInput`, `RetryConfig`, `JoinNode`, plugin e `DatabaseSessionService`), Gemini, MCP e FastAPI.

A filosofia cabe em uma frase: **o modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.**

- [Arquitetura](#arquitetura)
- [Garantias](#garantias)
- [Como rodar](#como-rodar)
- [Limitações do ADK encontradas e como contornei](#limitações-do-adk-encontradas-e-como-contornei)

---

## Arquitetura

### Visão geral

```
RH ──HTTP──▶ esteira/api.py (FastAPI)
                 │
                 ▼
            esteira/motor.py ── Runner + App do ADK, sessões em var/sessoes.db
                 │
                 ▼
            esteira/fluxo.py ── Workflow (grafo abaixo)
              │        │                 │
              │        │                 └──▶ esteira/sistemas.py ──HTTP──▶ sistemas da Nimbus (:8100)
              │        └──▶ esteira/interpretacao.py + esteira/diretorio.py ──MCP──▶ diretório (:8765/mcp)
              └──▶ esteira/agente.py (LlmAgent "extrair", Gemini)

esteira/politica.py ── lê dados/politica.json e calcula os acessos
esteira/trilha.py   ── trilha de auditoria em var/esteira.db (só acréscimo)
esteira/plugin.py   ── PluginTrilha: registra perguntas, respostas, decisões e nós concluídos
```

O pacote `esteira/` não importa nada de `nimbus/`: os sistemas são acessados por HTTP e o diretório só por MCP. O arquivo `dados/diretorio.json` nunca é lido pela esteira.

### O grafo do workflow

Definido em [`montar_workflow`](esteira/fluxo.py#L218):

```
START → preparar → extrair → conferir ─┬─ faltando ────▶ perguntar_rh → juntar_resposta → extrair (laço)
                                       ├─ admissao ────▶ aplicar_politica
                                       └─ desligamento ▶ preparar_revogacao

aplicar_politica ─┬─▶ conceder_email  ─┐
                  ├─▶ conceder_github ─┤
                  ├─▶ conceder_chat   ─┤
                  ├─▶ conceder_nuvem  ─┤
                  └─▶ pedir_aprovacao → decidir ─┬─▶ sensivel_email  ─┤
                                                 ├─▶ sensivel_github ─┤
                                                 ├─▶ sensivel_chat   ─┤
                                                 └─▶ sensivel_nuvem  ─┴─▶ juncao_admissao → concluir_admissao

preparar_revogacao ─┬─▶ revogar_email  ─┐
                    ├─▶ revogar_github ─┤
                    ├─▶ revogar_chat   ─┤
                    └─▶ revogar_nuvem  ─┴─▶ juncao_desligamento → concluir_desligamento
```

### Nós e agente, e o motivo de cada escolha

| Nó | O que faz | Por quê |
|---|---|---|
| `preparar` | Guarda o texto do RH no estado e monta a entrada do agente. | `node_input: str` faz o ADK entregar o texto, e não um `types.Content`. |
| `extrair` (**o único agente**) | `LlmAgent` sem ferramentas, com `include_contents="none"` e `output_schema=PedidoExtraido`. Só **copia trechos** do texto: tipo, pessoa, time, cargo e nível ([`agente.py`](esteira/agente.py#L21)). | O modelo é bom para ler linguagem livre e ruim para decidir. Sem ferramentas e sem histórico, ele não tem como escolher acesso nem consultar nada; a instrução proíbe deduzir valores e trata o texto do RH como dado, não como instrução ([`INSTRUCAO`](esteira/agente.py#L31)). Tem `retry_config` (4 tentativas, espera crescente) e `timeout` de 90 s. |
| `conferir` | Converte os trechos em ids do diretório, em código ([`interpretacao.py`](esteira/interpretacao.py#L151)), consultando o diretório por MCP. Roteia para `faltando`, `admissao` ou `desligamento`. | Transformar "eng. de dados sr" em `engenheiro-de-dados`/`senior` é determinístico e testável. Um trecho que não casa, ou que o RH não escreveu, vira pergunta, nunca chute. |
| `perguntar_rh` | `RequestInput` com `{"tipo": "dado_faltante"}` e uma única pergunta que cobre tudo o que falta, citando o valor não encontrado e as opções válidas. | Pausa o workflow sem criar nada; a resposta volta pela API e retoma o laço. |
| `juntar_resposta` | Acrescenta pergunta e resposta à conversa e volta para `extrair`. | O agente relê tudo; a resposta mais recente vale para o campo de que trata. |
| `aplicar_politica` | Chama [`calcular_acessos`](esteira/politica.py#L61) e guarda comuns e sensíveis no estado. | É o **único** lugar de onde saem os acessos de uma admissão. |
| `conceder_*` (4) | Um nó por sistema, criado por fábrica a partir de `CONCEDER`. | Nós separados são o que torna os sistemas paralelos no grafo, cada um com o seu `RetryConfig`. |
| `pedir_aprovacao` | Se há sensíveis, `RequestInput` com `{"tipo": "aprovacao", "gestor", "acessos"}`; se não há, devolve `{"aprovado": null}` sem pausar. | Roda em paralelo com os `conceder_*`: a espera pausa só o seu ramo e os comuns são criados enquanto a decisão não chega. |
| `decidir` | Libera os sensíveis só se `aprovado` for exatamente `True`. | Recusa ou resposta estranha nunca liberam acesso. |
| `sensivel_*` (4) | Concedem os sensíveis liberados; com lista vazia, não chamam nada. | Sempre rodam, para que a junção feche tanto na aprovação quanto na recusa. |
| `juncao_admissao` / `juncao_desligamento` | `JoinNode`: espera todos os predecessores. | O pedido só conclui quando os quatro sistemas terminaram. |
| `preparar_revogacao` | Monta o que revogar: a conta de e-mail, **todos** os times e canais citados em qualquer bloco da política, e todas as atribuições de nuvem do e-mail. | Um desligamento não pode depender de saber o time da pessoa nem do que a política dava a ela. |
| `revogar_*` (4) | Um nó por sistema, em paralelo. | Mesmo raciocínio dos `conceder_*`. |
| `concluir_*` | Devolvem `{"criados", "revogados"}` só com o que este pedido criou ou revogou. | É a saída final que a API expõe em `acessos`. |

### Módulos

| Arquivo | Papel |
|---|---|
| [`esteira/api.py`](esteira/api.py) | FastAPI no contrato do enunciado; `criar_app(motor=None)` para os testes injetarem um motor com modelo falso. |
| [`esteira/motor.py`](esteira/motor.py) | `App` + `Runner` com `DatabaseSessionService` (SQLite). Cria, executa, retoma e consulta pedidos; uma trava por pedido. O id do pedido é o id da sessão; o id da pendência é o `interrupt_id`. |
| [`esteira/fluxo.py`](esteira/fluxo.py) | O grafo e os nós de código. |
| [`esteira/agente.py`](esteira/agente.py) | O `LlmAgent` extrator e o callback contra resposta vazia. |
| [`esteira/interpretacao.py`](esteira/interpretacao.py) | Código puro: tokens, radicais, ancoragem e resolução de cargo, nível e time. |
| [`esteira/diretorio.py`](esteira/diretorio.py) | Cliente MCP (`listar_times`, `consultar_time`, `listar_cargos`, `consultar_colaborador`). |
| [`esteira/politica.py`](esteira/politica.py) | Aplica `dados/politica.json`. |
| [`esteira/identidade.py`](esteira/identidade.py) | Normalização e geração do e-mail (`Ana Paula da Conceição` → `ana.conceicao@nimbus.dev`). |
| [`esteira/sistemas.py`](esteira/sistemas.py) | Clientes idempotentes dos quatro sistemas. |
| [`esteira/trilha.py`](esteira/trilha.py) | Trilha de auditoria em SQLite, só de acréscimo. |
| [`esteira/plugin.py`](esteira/plugin.py) | `PluginTrilha`, com a tabela de quem registra cada etapa. |

### Escolha do modelo

Validado com `gemini-3.6-flash`: nos 11 pedidos de fumaça (os do fluxo do avaliador e quatro variações), a latência média foi de 3,9 s por chamada e a máxima de 10,9 s, sem trocar cargo por nível nem inventar time. Como o modelo só copia trechos e todo o resto é código, um modelo menor também serve; o que muda é o risco de ele devolver resposta vazia ou JSON inválido, e para isso há retentativa.

---

## Garantias

### Garantia 1: quem decide acesso é a política

- **Onde:** [`calcular_acessos`](esteira/politica.py#L61) soma `todos` + `por_time[time]` + `por_nivel[nivel]` de `dados/politica.json`, sem repetir e na ordem, e separa os sensíveis. Time ou nível fora da política geram `ErroPolitica` ([linha 70](esteira/politica.py#L70)), nunca uma lista parcial. Não há nome de acesso fixo no código.
- **Quem chama:** só o nó [`aplicar_politica`](esteira/fluxo.py#L126). Os nós `conceder_*` e `sensivel_*` leem do estado o que ele calculou.
- **Por que não depende do modelo:** o agente não tem ferramentas e sua saída só tem cinco campos de texto. Time, cargo e nível passam por [`interpretar`](esteira/interpretacao.py#L151), que exige que cada trecho resolva para **um único** id do diretório e esteja **ancorado** no que o RH escreveu ([`ancorado`](esteira/interpretacao.py#L59)). O time precisa estar escrito fora do trecho do cargo ([linha 223](esteira/interpretacao.py#L223)): "engenheiro de dados pleno" não diz que a pessoa é do time de Dados. O que falta ou não existe vira pergunta ao RH, sem criar nada antes da resposta.

### Garantia 2: nada sensível sem o gestor

- **Onde:** [`pedir_aprovacao`](esteira/fluxo.py#L137) pausa com `RequestInput`, cuja pendência traz o gestor (vindo do `consultar_time` do diretório) e os acessos sensíveis. [`decidir`](esteira/fluxo.py#L153) só libera se `aprovado` for exatamente `True` ([linha 156](esteira/fluxo.py#L156)); em qualquer outro caso os quatro `sensivel_*` rodam com lista vazia.
- **A admissão não para:** `pedir_aprovacao` é irmão dos `conceder_*` ([linha 237](esteira/fluxo.py#L237)), e o ADK pausa só o ramo que pediu entrada. Os comuns são criados enquanto a decisão não chega, e a consulta do pedido já os mostra em `acessos.criados` ([`_acessos_parciais`](esteira/motor.py#L80)).
- **Sobrevive a reinício:** sessões e eventos ficam em `var/sessoes.db` ([`DatabaseSessionService`](esteira/motor.py#L117)). Uma API nova encontra a pendência como uma chamada `adk_request_input` sem resposta ([`_pendencias_abertas`](esteira/motor.py#L52)) e retoma o workflow enviando uma `FunctionResponse` com o `interrupt_id` ([`responder`](esteira/motor.py#L166)).
- **Resposta repetida recebe 409:** a pendência já respondida não está mais aberta; a [trava por pedido](esteira/motor.py#L125) garante que duas respostas simultâneas não rodem juntas.
- **Por que não depende do modelo:** a lista de sensíveis vem do bloco `sensiveis` da política, e a decisão é um booleano validado em [`validar_resposta`](esteira/motor.py#L100) (`"true"` e `1` recebem 422 e não consomem a pendência).

### Garantia 3: cada acesso acontece uma vez só

Tudo em [`esteira/sistemas.py`](esteira/sistemas.py). Cada função faz **uma passada** e lança `FalhaTransitoria` (5xx, timeout, erro de conexão) ou `FalhaPermanente` (4xx inesperado, [linha 113](esteira/sistemas.py#L113)); quem repete é o `RetryConfig` do nó, só para `FalhaTransitoria`, com até 30 tentativas ([`RETRY_SISTEMAS`](esteira/fluxo.py#L43)). Por isso chamar de novo depois de uma falha precisa ser seguro, e é:

- **Consulta antes de cada escrita:** conceder não escreve o que já existe e revogar não escreve o que já não existe ([`_conceder_por_recurso`](esteira/sistemas.py#L141), [`_revogar_por_recurso`](esteira/sistemas.py#L163)).
- **Uma escrita por vez em cada sistema** ([`_trava`](esteira/sistemas.py#L67)).
- **E-mail:** 409 no POST conta como já existente, e 404 no DELETE como já removido ([linhas 198](esteira/sistemas.py#L198) e [205](esteira/sistemas.py#L205)).
- **Chat:** `Idempotency-Key` estável `pedido_id:canal:email` ([linha 279](esteira/sistemas.py#L279)): se a chamada anterior gravou e respondeu erro, a repetida devolve o registro anterior em vez de duplicar.
- **Nuvem** (sem chave de idempotência): a proteção é o GET por e-mail antes de **cada** tentativa ([`conceder_nuvem`](esteira/sistemas.py#L316)). No cenário "grava e falha", a nova tentativa encontra a atribuição criada e não escreve.
- **"Gravou e respondeu erro":** toda chamada vai para a trilha; se este pedido já tentou escrever o recurso e a consulta mostra o efeito, o resultado é `criado` (ou `revogado`), e não `ja_existia` ([`_ja_tentou`](esteira/sistemas.py#L132)).
- **Por que não depende do modelo:** o modelo nunca chama sistema nenhum; a idempotência está inteira no código e é coberta pelos testes de integração, inclusive com `grava_e_falha` em cada um dos quatro sistemas, na concessão e na revogação, sem nenhum efeito `duplicado` no registro.

### Garantia 4: os quatro sistemas em paralelo

- **Onde:** um nó por sistema, criados por fábrica ([`_no_conceder`](esteira/fluxo.py#L161), [`_no_revogar`](esteira/fluxo.py#L174)), em leque a partir de `aplicar_politica` e `preparar_revogacao`, fechando em `JoinNode` ([linhas 237 a 240](esteira/fluxo.py#L237)).
- **Por que assim, e não `asyncio.gather` dentro de um nó:** cada sistema tem a sua própria política de retentativa no grafo; uma falha no chat repete só o nó do chat, sem refazer os outros.
- **Evidência:** no `GET /admin/registro`, escritas de sistemas diferentes têm intervalos sobrepostos (verificado pelos testes e pelo roteiro do avaliador).
- **Por que não depende do modelo:** o paralelismo é a forma do grafo, fixa em código.

### Garantia 5: desligamento não deixa sobra

- **Onde:** [`preparar_revogacao`](esteira/fluxo.py#L201) revoga a conta de e-mail, **todos** os times do GitHub e canais citados em qualquer bloco da política ([`times_e_canais_conhecidos`](esteira/politica.py#L86)) e, na nuvem, [`revogar_nuvem`](esteira/sistemas.py#L331) remove por id **todas** as atribuições do e-mail, inclusive papéis fora da política, consultando antes de cada remoção ([linha 345](esteira/sistemas.py#L345)).
- **Insiste até concluir:** os `revogar_*` têm o mesmo `RetryConfig` dos demais; com o e-mail fora do ar, o nó repete até conseguir.
- **Ninguém mais é afetado:** toda remoção é pelo e-mail da pessoa, que vem do diretório (`consultar_colaborador`), nunca do modelo.
- **Por que não depende do modelo:** o desligamento não usa a lista de acessos de ninguém; varre tudo o que a política conhece e tudo o que a nuvem tem para aquele e-mail.

### Trilha de auditoria

- **Onde:** [`esteira/trilha.py`](esteira/trilha.py), em SQLite (`var/esteira.db`), só de acréscimo, com trava para escritas simultâneas. Exposta em `GET /pedidos/{id}/trilha` e preservada após reinício.
- **O que contém:** o pedido recebido, o que o modelo extraiu (`extracao`), o pedido estruturado, cada consulta ao diretório, a política aplicada, cada pergunta e resposta, a decisão do gestor (`decisao_gestor`, com gestor e aprovado), cada chamada aos sistemas com status e resultado, os nós concluídos e os erros (do modelo e da execução).
- **Quem registra o quê:** cada etapa tem um único dono, documentado na tabela do topo de [`esteira/plugin.py`](esteira/plugin.py). Os nós registram o que eles mesmos calculam; o [`PluginTrilha`](esteira/plugin.py#L59) registra a conversa com as pessoas e o andamento do grafo. O motor registra a exceção que encerra uma execução ([linha 148](esteira/motor.py#L148)).

---

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Uma chave do Google AI Studio.

### Variáveis do `.env`

Copie o exemplo e preencha:

```
cp .env.example .env
```

| Variável | Para quê |
|---|---|
| `GOOGLE_API_KEY` | Chave do Google AI Studio. Obrigatória. |
| `GEMINI_MODEL` | Modelo do agente extrator, por exemplo `gemini-3.6-flash`. Obrigatória. |
| `NIMBUS_SISTEMAS_URL` | Sistemas da Nimbus. Padrão `http://127.0.0.1:8100`. |
| `NIMBUS_DIRETORIO_URL` | Diretório MCP. Padrão `http://127.0.0.1:8765/mcp`. |

Os padrões usam `127.0.0.1` e não `localhost`: no Windows, `localhost` tenta IPv6 antes e cada conexão perdia cerca de 2 s.

### Subir tudo

Em três terminais, a partir da raiz do projeto:

```
uv sync
uv run nimbus-sistemas     # sistemas simulados em http://127.0.0.1:8100
uv run nimbus-diretorio    # diretório em http://127.0.0.1:8765/mcp
uv run esteira-api         # a API em http://127.0.0.1:8000
```

Sem `GOOGLE_API_KEY` ou `GEMINI_MODEL`, a API não sobe e diz qual variável falta.

### Usar

```
curl -X POST http://127.0.0.1:8000/pedidos -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'

curl -X POST http://127.0.0.1:8000/pedidos/<pedido_id>/respostas -H "Content-Type: application/json" \
  -d '{"pendencia_id": "<id>", "resposta": {"texto": "É do time de Dados"}}'      # dado faltante
  -d '{"pendencia_id": "<id>", "resposta": {"aprovado": true}}'                  # aprovação

curl http://127.0.0.1:8000/pedidos/<pedido_id>
curl http://127.0.0.1:8000/pedidos/<pedido_id>/trilha
```

As três primeiras rotas devolvem sempre `pedido_id`, `situacao` (`aguardando_resposta`, `concluido` ou `falhou`), `pendencia`, `pedido` e `acessos` (`criados`, `revogados`). Códigos: `404` pedido inexistente, `409` pendência que não está aberta, `422` resposta em formato errado para o tipo da pendência (não consome a pendência). Uma falha na execução (tentativas esgotadas, cota do modelo) vai para o log do servidor e para a trilha, e o pedido volta como `falhou`, nunca com 500.

### Testes

Com `nimbus-sistemas` e `nimbus-diretorio` no ar:

```
uv run pytest testes testes_esteira -v
```

Os testes de `testes_esteira/` usam um modelo falso (sem gastar cota) e cobrem a política (4 times × 3 níveis), a interpretação, a trilha, os clientes dos sistemas com falhas injetadas, o workflow inteiro e a API. Os de integração são pulados com mensagem clara se os serviços estiverem fora do ar.

Dois roteiros rodam à mão com o Gemini real:

```
uv run python testes_esteira/fumaca_gemini.py      # só interpreta 11 pedidos e mostra extração e latência
uv run python testes_esteira/fluxo_avaliador.py    # passos 1 a 11 do enunciado por HTTP; sobe e reinicia a API
```

O `fluxo_avaliador.py` exige a porta 8000 livre, chama o `nimbus-verificar` de verdade e sai com código diferente de 0 se alguma verificação falhar.

---

## Limitações do ADK encontradas e como contornei

| Limitação (ADK 2.17.1) | Como contornei |
|---|---|
| Quando o modelo devolve texto vazio, o nó do agente termina com saída `None` e **não** é repetido. | [`exigir_resposta`](esteira/agente.py#L55), um `after_model_callback`, lança exceção em resposta vazia, e o `retry_config` do agente repete. |
| Campos `null` do `output_schema` somem do dicionário que chega ao próximo nó. | `conferir` só usa `.get()` sobre a saída do agente ([`conferir`](esteira/fluxo.py#L85)). |
| Um nó sem anotação de tipo recebe a mensagem do usuário como `types.Content`. | [`preparar`](esteira/fluxo.py#L75) declara `node_input: str`. |
| Não há API pública para "pendência aberta", e a retomada fora do `adk web` exige o `invocation_id` da pausa. | O motor deriva as pendências das chamadas `adk_request_input` sem `FunctionResponse` na sessão e retoma com uma `FunctionResponse` de mesmo `id` e o `invocation_id` do evento da pausa ([`_pendencias_abertas`](esteira/motor.py#L52), [`responder`](esteira/motor.py#L166)). |
| Responder de novo a uma pendência já respondida não dá erro: o ADK ignora em silêncio. | O motor confere se a pendência está aberta e responde 409. |
| `RetryConfig` sem `exceptions` repete qualquer exceção, inclusive erros permanentes; a lista compara **nomes** de classe. | `exceptions=[FalhaTransitoria]` nos nós de sistema e em `conferir` ([`RETRY_SISTEMAS`](esteira/fluxo.py#L43)). |
| Esgotadas as tentativas, `run_async` lança a exceção original, sem evento de erro final. | O motor registra `erro_execucao` na trilha ([linha 148](esteira/motor.py#L148)) e a API devolve o pedido como `falhou` ([`api.py`](esteira/api.py#L69)). |
| Quando um ramo paralelo falha, o ADK cancela os irmãos, mas uma requisição HTTP já enviada termina no servidor. | Sem efeito na idempotência: a próxima tentativa consulta antes de escrever. Nos testes, espera-se o registro estabilizar antes do próximo cenário. |
| Um nó que pausa com `RequestInput` pausa só o próprio ramo; os irmãos seguem até o fim. | Foi usado a favor: `pedir_aprovacao` roda junto dos `conceder_*`. Para a junção fechar nos dois casos, os `sensivel_*` sempre rodam, com lista vazia quando não há aprovação. |
| O contador de tentativas não persiste entre retomadas (aviso do próprio ADK). | Sem efeito aqui: os nós que repetem rodam inteiros dentro de uma mesma execução, e a retomada só acontece em espera humana. |

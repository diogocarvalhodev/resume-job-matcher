# Decisões técnicas

## 1. Stack e infraestrutura

- Python 3.12, FastAPI e Pydantic v2 para o contrato HTTP.
- SQLAlchemy 2, Alembic e PostgreSQL 17 para persistência e migrações. A URL é lida de `DATABASE_URL`. A metadata descreve as tabelas de cache, orçamento diário e uso.
- uv com dependências travadas, Ruff, mypy e pytest para um ambiente de desenvolvimento reproduzível.
- Docker executa a API como usuário sem privilégios, com portas publicadas apenas em loopback.

## 2. Origem do código

O tooling foi adaptado do projeto próprio `network-asset-monitor`: script de checagem, Makefile, Dockerfile, .dockerignore, Compose (API e banco), CI, .gitignore, .python-version, LICENSE, configuração do Alembic e das ferramentas, rota de saúde e respectivo teste.

A estrutura de módulos, a metadata do SQLAlchemy, a documentação e o exemplo de configuração foram escritos para este projeto. A configuração do banco usa o mesmo padrão de leitura de variável de ambiente da infraestrutura reaproveitada.

A fronteira HTTP adapta do `network-asset-monitor` a comparação da chave, a validação de `API_KEY`, o tratamento 422 sem eco, o desligamento do log de acesso e os parâmetros de conexão do engine. A contagem de bytes recebidos, as rotas e o resumo de uso foram escritos para este projeto.

## 3. O que fica fora da LLM e por quê

A nota, os termos presentes, os termos ausentes e a remoção de contatos são código comum.

- **Mesma entrada, mesma resposta.** A LLM pode responder diferente a cada chamada; uma nota não pode.
- **Dá para explicar.** A nota é a parte dos termos da vaga que aparece no currículo, de 0 a 100, com metades arredondadas para cima. Cada ponto se justifica por um termo da lista.
- **Dá para testar** sem rede, sem chave e sem custo.
- **Um texto malicioso não muda a nota**, porque a LLM não participa do cálculo.
- **Contato se remove antes do envio.** Pedir à LLM que ignore o dado já seria enviar o dado.

A LLM fica com o que é redação: o resumo e as sugestões. A saída dela é tratada como não confiável e só é aceita se passar no contrato (campos fixos, tamanhos máximos e termos que existam na vaga).

Limites conhecidos:

- Só conta o termo que está no vocabulário versionado. Palavras que também são comuns, como "Go", "R" e "C", ficam de fora ou só entram por forma inequívoca ("Golang"): melhor perder um termo do que inventar.
- O código reconhece a palavra, não o sentido: "nunca usei Docker" conta como Docker.
- Nomes que também são palavras, como React, Rust, Celery, Pandas, Oracle e Vue, contam sempre: o texto esperado é técnico e é assim que as vagas escrevem. Por isso "React to feedback" conta como React. `R` e `C` continuam fora.
- Versão grudada no nome só vale para alguns termos ("C++17", "C#12", ".NET8", "Java17", "NodeJS20").

## 4. Remoção de contatos é melhor esforço

E-mail, URL, CPF e telefone brasileiro viram marcadores. Na dúvida entre apagar um contato e preservar um texto técnico, cada regra abaixo escolhe um lado, e sobra o seguinte:

- Nomes de pessoas e endereços físicos passam.
- Telefone fixo sem DDD passa, e um número que pareça período de anos sem "+55" nem parênteses também (por exemplo "9 2019-2024").
- Onze dígitos seguidos podem ser CPF ou celular. O valor inteiro é removido; o marcador é `[PHONE]` se tiver formato de celular e `[CPF]` nos demais casos.
- Endereço sem `http` ou `www` só é reconhecido com terminações comuns. `.com`, `.br`, `.org`, `.io` e `.dev` saem mesmo sozinhos; `.net`, `.me` e `.app` só com porta, caminho, consulta ou fragmento. Outras terminações passam.
- Nomes técnicos como Socket.IO e ASP.NET são preservados por uma lista curta; um nome fora dela que termine em `.io` ou `.dev` é apagado.
- Uma URL termina em espaço, vírgula, ponto e vírgula ou barra vertical, para não levar junto as palavras vizinhas. Se o próprio endereço tiver um desses sinais, o resto fica.
- O que estiver grudado antes de um e-mail por símbolo válido em endereço (como `|` ou `/`) é removido junto.

## 5. Reserva e acerto de orçamento

Antes de chamar o provedor, o banco cria a linha do dia UTC e do provedor, se necessário, e aumenta o comprometido somente se ainda couber no teto. O registro da tentativa entra na mesma transação. Se o registro falhar, a reserva também é desfeita. Se duas requisições disputam os últimos recursos, o PostgreSQL serializa as atualizações da mesma linha e reavalia a condição após a primeira efetivar a reserva. Uma recusa deixa o banco sem a reserva e sem o registro da tentativa.

A transação termina antes de chamar o provedor. Depois, outra transação muda o estado da tentativa somente se ela ainda estiver reservada. Se houver dois acertos, apenas um consegue alterar esse estado e o total do dia. O dia usado no acerto é o dia que foi gravado na reserva, mesmo depois da meia-noite UTC.

- Custo conhecido: substitui a reserva pelo custo real. Se o custo real ultrapassar a estimativa, o banco registra o custo real e produzimos um aviso em log.
- Custo desconhecido: a reserva continua contando por inteiro. Se o processo morrer antes do acerto, a tentativa permanece reservada e compromete o orçamento daquele dia. O dia seguinte tem sua própria linha de orçamento.
- Sem cobrança: devolve a reserva e registra custo zero.

Tudo é calculado em micro-USD inteiros, com arredondamento para cima. Para estimar os tokens de entrada, somamos os bytes UTF-8 do system, da mensagem e do esquema JSON, mais 1024 tokens de margem. Somamos também o custo de max_tokens de saída. Os preços por milhão de tokens e a data de referência estão no código. O modelo simulado tem preço fictício e orçamento por provedor próprio. O teto é do aplicativo e a estimativa pode ser superada pelo custo real do provedor.

A fixture de PostgreSQL temporário dos testes foi adaptada de network-asset-monitor/tests/integration/conftest.py. Os testes abrem conexões reais e sincronizam os pontos de disputa com barreiras, sem pausas artificiais.

## 6. Cache de resultados validados

O banco guarda somente a saída validada da LLM, o modelo, a versão do prompt e os horários de criação e expiração. A chave é um HMAC-SHA256 com a chave da API e os seis campos codificados em uma lista JSON de ordem fixa, incluindo os textos depois da remoção de contatos. A lista preserva os limites entre os campos, e a troca da chave da API muda o hash. O banco usa seu próprio relógio para determinar a validade. A gravação seguinte elimina registros vencidos, e existe uma operação para apagar todos. A validade padrão é de 24 horas. O resultado pode citar partes dos textos, e duas chamadas simultâneas iguais podem consumir orçamento separadamente.

O contrato rejeita caracteres que o PostgreSQL não armazena em JSONB, como o caractere nulo e substitutos Unicode isolados. A validação oculta os valores recebidos nas mensagens de erro. Se uma saída antiga deixar de passar pelo contrato, a leitura considera o cache ausente. Erros do banco nas leituras e gravações expõem somente o código fixo `cache_database_error`, sem encadear o erro original do banco, pois ele pode incluir partes do resultado.

A API exige `X-API-Key` em comparação de tempo constante antes de receber o corpo, com exceção da saúde e da documentação (`/docs` e `/openapi.json`). A chave precisa ter pelo menos 16 caracteres ASCII imprimíveis, sem espaços nas pontas. O Compose usa uma chave fictícia para uso local. Um middleware conta até 256 KiB de corpo recebido, independentemente de `Content-Length`, e recusa o excesso antes de acumulá-lo. A entrada tem limites de caracteres, recusa campos extras, textos em branco, nulos e substitutos Unicode isolados. Remoção de contatos e extração de termos rodam em threads. A normalização de termos decompõe cada caractere separadamente para evitar que a reordenação de longas sequências de acentos retenha o GIL e trave o loop.

Respostas de erro trazem códigos fixos, inclusive na validação, sem nomes de campos enviados. Corpo ilegível recebe 422 `invalid_request`, rota inexistente recebe 404 `not_found` e método inválido recebe 405 `method_not_allowed` com `Allow`. A correção automática de barras finais fica desativada para evitar repetir a URL em um redirecionamento. O Uvicorn não registra URLs de acesso, e o logger do engine fica em WARNING porque DEBUG mostra linhas de resultado mesmo com parâmetros SQL ocultos. O engine testa conexões reutilizadas e limita a espera por conexão, a conexão inicial e cada comando SQL. `DELETE /cache` apaga os resultados, enquanto `GET /usage/summary` consulta o dia UTC e o provedor configurado em uma única instrução SQL, com o mesmo snapshot para comprometido, gasto conhecido, reservas em aberto e contagem por estado. O 429 de orçamento informa quantos segundos faltam até a meia-noite UTC.

## 7. Tentativas, prazo e falhas da LLM

O provedor fica atrás de uma interface pequena: recebe o pedido montado e devolve texto bruto, motivo de parada e uso de tokens. O serviço não conhece SDK, e valida a resposta com o mesmo código para o simulado e para um provedor real.

Uma análise faz no máximo duas chamadas, cada uma com a própria reserva. A segunda repete o mesmo pedido, sem reenviar a saída inválida.

| Resultado | Repete? | Erro final | Orçamento |
|---|---|---|---|
| Saída fora do contrato | sim | `llm_invalid_output` | custo real |
| 429 | sim, após espera curta | `llm_unavailable` | devolvido |
| 5xx | sim, após espera curta | `llm_unavailable` | reserva mantida |
| Falha de conexão | sim | `llm_unavailable` | reserva mantida |
| Demais 4xx | não | `llm_unavailable` | devolvido |
| Recusa | não | `llm_refused` | custo real |
| Saída cortada ou motivo de parada não previsto | não | `llm_invalid_output` | custo real |
| Prazo esgotado | não | `llm_timeout` | conforme o que se sabe da chamada |
| Exceção não prevista do provedor | não | `llm_unavailable` | reserva mantida |

- **Resposta sem uso de tokens** também mantém a reserva, mesmo que o texto seja válido.
- **O prazo de 60 s é um só** para reservas, chamadas, acerto entre elas e espera. Ao estourar, a chamada é interrompida. Quem decide é o relógio, conferido no início da chamada e depois da validação: vencido o prazo, nenhuma chamada começa e nenhuma resposta é aceita. `Retry-After` só é respeitado se couber no tempo restante; se não couber, a análise falha na hora. A leitura do cache, antes, e o último acerto e a gravação do cache, depois, ficam fora desse prazo.
- **O banco é síncrono e roda em thread**, para não travar o loop. Uma thread não pode ser interrompida: se o prazo vencer durante a reserva, ela ainda pode ser gravada sem que haja chamada. O erro é para o lado seguro, porque a reserva continua contando. Já a espera pelo acerto entre as tentativas termina no prazo, e a thread conclui o acerto sozinha.
- **O prazo muda o erro, não a cobrança.** Se a chamada interrompida ainda entregar o uso de tokens, o acerto é pelo custo real; se entregar um 429 ou outro 4xx, a reserva é devolvida. Sem essa informação, a reserva é mantida.
- **O provedor roda em uma tarefa própria.** Se ele falhar enquanto é cancelado, a exceção fica nessa tarefa. Quem cancelou a análise recebe um cancelamento novo, sem a exceção nem o traceback do provedor, que podem citar o currículo.
- **Cancelamento externo** interrompe a chamada e sempre encerra a análise, mesmo que o provedor o ignore e responda. Se ele chegar antes do início da chamada, ela não acontece. O que se sabe do custo é acertado; sem isso, a tentativa fica como reservada. A aplicação espera o provedor parar: a interface exige que ele obedeça ao cancelamento.
- **Falha do banco:** na reserva, impede a chamada (`budget_database_error`); no acerto ou no cache, registra um código e a análise segue. Uma falha inesperada no acerto tem o mesmo tratamento, com o nome do tipo no log, inclusive quando a análise já terminou e ninguém espera pela thread.
- **Sem resultado parcial.** Se a LLM falhar, a análise falha, embora a nota já esteja calculada.
- **Erros têm código fixo** e não encadeiam a exceção original. O erro de validação mostra nomes de campos inventados pela LLM, e uma mensagem do provedor pode citar o currículo.

Os testes usam um loop cujo relógio salta até o próximo temporizador. O prazo testado é o do código de produção, sem espera real.

## 8. Prompt injection

Currículo e vaga são dados não confiáveis. Eles vão só na mensagem do usuário, codificados em JSON e já sem contatos; as instruções fixas ficam no `system`. A LLM não tem ferramentas nem executa ações.

Pedir no prompt que ela ignore instruções dos textos ajuda, mas não é a defesa. A defesa que não depende da LLM é:

- a nota e os termos são calculados antes, por código, e nada do que ela responde os altera;
- campo extra, termo que não está na vaga e texto longo demais são recusados;
- somente saída validada entra no cache.

Limite: uma instrução maliciosa ainda pode piorar o texto do resumo ou das sugestões, inclusive com uma afirmação falsa como "nota 100". Esse texto passa no contrato; a nota devolvida continua a do código.

**O que os testes simulados não provam:**

- que um modelo real siga o prompt, resista a instruções maliciosas ou escreva sugestões boas;
- com que frequência um modelo real sai do contrato, recusa ou corta a resposta;
- que o provedor real responda como o transporte falso, que segue a documentação e o SDK oficiais;
- que cancelar a chamada local interrompa o processamento ou a cobrança no provedor.

Eles provam o que a aplicação faz diante de cada um desses resultados.

## 9. Adaptador da Anthropic

O adaptador traduz a interface do provedor para o SDK oficial `anthropic` e de volta. Nenhum tipo ou exceção do SDK sai dele. O SDK só é importado com `LLM_PROVIDER=anthropic`.

- **Uma chamada é um pedido HTTP.** `max_retries=0`: quem repete é o serviço, com uma reserva para cada chamada. O tempo limite do SDK (90 s por operação de rede) é maior que o prazo de 60 s do serviço, que continua sendo a regra.
- **O destino é fixo.** O endereço está no código, então `ANTHROPIC_BASE_URL` não desvia o currículo. Redirecionamentos, que o SDK segue por padrão, ficam desligados: um 307 reenviaria os textos a outro endereço. Um proxy HTTP configurado no sistema continua valendo.
- **A credencial é uma só.** A chave é passada explicitamente, e o SDK ignora as demais fontes. `ANTHROPIC_CUSTOM_HEADERS` impede a inicialização, porque poderia substituir a credencial em cada pedido.
- **O esquema enviado é menor que o contrato.** A API responde 400 a `maxItems`, então ele sai do esquema enviado. `maxLength` fica: a API aceita, mas não aplica. A validação local continua cobrando tudo. A reserva conta o mesmo texto que é enviado, e um teste percorre o esquema e recusa palavra-chave fora da lista aceita.
- **Motivo de parada desconhecido nunca é sucesso.** Vira `other`, que termina em `llm_invalid_output` sem nova tentativa, com o custo real acertado: nada indica que repetir o mesmo pedido ajudaria.
- **Uso de tokens incompleto é desconhecido.** A entrada e a saída só valem como inteiros não negativos no JSON recebido; sem isso, a reserva inteira é mantida. O pedido não usa cache, que tem outros preços: qualquer valor de cache diferente de ausente, nulo ou zero, inclusive no detalhamento, também torna o uso desconhecido. O adaptador lê a resposta bruta, porque os modelos do SDK convertem valores: `"7"` viraria 7.
- **O texto é o do último bloco `text`.** Se ele vier sem texto válido, o resultado é vazio, nunca o de um bloco anterior, e a validação local o recusa.
- **Resposta ilegível, JSON que não seja uma mensagem ou redirecionamento** conta como falha de conexão: não se sabe se houve cobrança, e a reserva é mantida.
- **Logs.** Em DEBUG, o SDK registra o corpo do pedido. O adaptador fixa os loggers do SDK e do cliente HTTP em WARNING depois da importação, que é quando `ANTHROPIC_LOG` é lida. Isso inclui os descendentes que já existem, porque um nível próprio vence o do logger pai. Limite: reconfigurar esses loggers depois da inicialização desfaz a proteção. O rastreamento OpenTelemetry do SDK fica desligado.

Os testes trocam só o transporte do cliente HTTP, e o SDK real monta o pedido e lê a resposta. Um bloqueio em toda a suíte faz falhar qualquer teste que alcance o transporte real do SDK ou tente resolver um endereço da Anthropic. Ele vale também nos processos Python que os testes abrem: um `sitecustomize` no `PYTHONPATH` o instala na partida, encerra o processo na tentativa e a registra em um arquivo que reprova o teste, mesmo que o adaptador capture o erro.

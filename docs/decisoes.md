# Decisões técnicas

## 1. Stack, infraestrutura e origem

Python 3.12, FastAPI e Pydantic v2 dão um contrato HTTP tipado. SQLAlchemy 2, Alembic e PostgreSQL 17 dão transações, migrações e persistência para cache, orçamento e uso. O uv trava dependências. Ruff, mypy e pytest verificam o projeto. O Docker roda a API sem privilégios e o Compose publica portas em loopback. Manter um banco e migrações custa mais infraestrutura que uma solução em memória.

A origem dos arquivos está registrada abaixo.

- Do projeto próprio `network-asset-monitor` foram adaptados o script de checagem, Makefile, Dockerfile, .dockerignore, Compose (API e banco), CI, .gitignore, .python-version, LICENSE, configuração do Alembic e das ferramentas, rota de saúde e teste. A fixture de bancos PostgreSQL temporários também veio desse projeto.
- A fronteira HTTP adapta a comparação e validação da chave, o tratamento 422 sem eco, o desligamento do log de acesso e os parâmetros do engine. A leitura da variável de conexão segue o mesmo padrão.
- Foram escritos para este projeto a estrutura de módulos, metadata do SQLAlchemy, migração, lógica de domínio, prompt, adaptadores, serviço, orçamento, cache, contagem de bytes, rotas de análise, cache e resumo de uso, demais testes, documentação e exemplo de configuração.

## 2. Cálculo determinístico

A nota é a proporção de termos reconhecidos da vaga que aparecem no currículo, em porcentagem inteira, com metades arredondadas para cima. Se nenhum termo da vaga for reconhecido, a nota é `null`. A LLM pode responder de forma diferente a cada chamada. Por isso, calculamos a nota por código, garantindo o mesmo valor para os mesmos textos e vocabulário. A LLM recebe as listas e só produz resumo e sugestões.

O vocabulário versionado torna a nota explicável, testável sem rede e independente do texto produzido pela LLM. É pequeno e fixo. Reconhece palavras, inclusive em negações, e não avalia experiência, contexto ou qualificação.

Formas ambíguas como R e C ficam fora, e Go exige Golang. Aceitamos perder alguns termos para evitar correspondências falsas. React, Rust, Celery, Pandas, Oracle e Vue contam mesmo em usos comuns porque esperamos textos técnicos e as vagas usam esses nomes. Versões grudadas só valem para alguns termos, por exemplo C++17, C#12, .NET8, Java17 e NodeJS20.

## 3. Privacidade e fronteira HTTP

A entrada passa pela remoção de e-mail, URL, CPF e telefone brasileiro antes da extração dos termos e do envio ao provedor. Pedir à LLM que ignore os contatos já seria enviá-los. A remoção reduz a exposição de dados e evita contar tecnologias citadas apenas em contatos. É de melhor esforço e tem limitações.

- Nomes e endereços físicos passam. Telefone fixo sem DDD e sequências parecidas com períodos de anos também podem passar. Onze dígitos seguidos viram marcador de telefone ou CPF conforme o formato.
- Domínios sem protocolo ou www só são reconhecidos com terminações comuns. `.com`, `.br`, `.org`, `.io` e `.dev` saem sozinhos. Os domínios `.net`, `.me` e `.app` exigem porta, caminho, consulta ou fragmento. Outras terminações podem passar.
- Uma lista curta preserva nomes como Socket.IO e ASP.NET. Outros nomes técnicos podem ser apagados. URLs terminam em espaço, vírgula, ponto e vírgula ou barra vertical, podendo deixar parte do endereço. Símbolos válidos no e-mail podem levar junto o texto grudado antes dele.

A API exige `X-API-Key` em comparação de tempo constante antes de ler o corpo, exceto em `/health`, `/docs` e `/openapi.json`. A chave precisa de pelo menos 16 caracteres ASCII imprimíveis, sem espaços nas pontas. Há uma única chave compartilhada e HTTP sem TLS no Compose.

O middleware mede o corpo recebido (até 256 KiB) sem depender de Content-Length. O contrato limita o currículo a 20.000 caracteres e a vaga a 10.000. Rejeita campos extras, texto em branco, nulos e substitutos Unicode isolados. Remoção e extração usam threads. Ao normalizar os termos, decompomos um caractere por vez. Decompor o texto inteiro com uma sequência enorme de acentos poderia reter o GIL por muito tempo e travar o loop do servidor.

Os textos originais não são gravados como entrada. O cache pode conter trechos na saída (§5). Erros têm códigos fixos, sem eco de campos, valores ou exceções originais, como 422 `invalid_request`, 404 `not_found` e 405 `method_not_allowed` com Allow, entre outros. Desativamos o log de acesso e o redirecionamento de barras finais para evitar expor URLs. O engine oculta parâmetros e usa WARNING porque DEBUG pode mostrar resultados. Também testa conexões reutilizadas e limita espera por conexão, conexão inicial e comandos SQL.

## 4. Reserva e acerto de orçamento

Cada tentativa cria, se necessário, a linha do dia UTC e provedor, e reserva custo com um UPDATE condicional (`comprometido + reserva <= teto`). O registro da tentativa entra na mesma transação. Se falhar, toda a reserva é desfeita. O PostgreSQL serializa atualizações concorrentes da mesma linha e reavalia a condição. Sem saldo, a API retorna 429 com Retry-After até a meia-noite UTC, sem chamar o provedor.

A chamada ocorre fora da transação. Em outra transação, o acerto muda a tentativa somente enquanto reservada, uma única vez e no dia original, mesmo após a meia-noite.

- Custo conhecido substitui a reserva pelo valor real. Se ultrapassar a estimativa, registra o valor e um aviso.
- Custo desconhecido mantém a reserva inteira. Se o processo morrer, a tentativa fica reservada. O dia seguinte tem orçamento próprio.
- Sem cobrança (4xx informado pelo provedor), devolve a reserva e registra zero.

Valores são micro-USD inteiros, arredondados para cima. A estimativa soma os bytes UTF-8 de system, mensagem e esquema JSON, mais 1024 tokens de margem, e o custo de 8000 tokens máximos de saída. A tabela de preços versionada (23/12/2026) tem US$ 4/20 por milhão de tokens de entrada/saída no modelo real padrão. Um modelo sem preço impede a inicialização. O fake tem preço fictício e orçamento por provedor separado. O custo real pode superar a estimativa e o teto da aplicação não garante a fatura.

A rota `GET /usage/summary` consulta o dia UTC e o provedor configurado em uma instrução SQL, com o mesmo snapshot para comprometido, gasto conhecido, reservas e chamadas por status. Os testes concorrentes usam conexões reais e barreiras sem pausas artificiais.

## 5. Cache de saída validada

Persistimos a saída validada (resumo e sugestões), modelo, versão do prompt e horários de criação e expiração. A nota e as listas de termos são sempre recalculadas.

A chave é HMAC-SHA256 com a chave de API como segredo. Codificamos uma lista JSON com seis campos em ordem fixa. Os campos são o provedor, o modelo, as versões do prompt e do vocabulário, e os textos do currículo e da vaga após remoção de contatos. A codificação preserva os limites dos campos. A troca da chave ou de qualquer campo muda o hash. Isso impede reaproveitar uma resposta antiga quando mudam o provedor, o modelo, o prompt, o vocabulário ou os textos já sem contatos.

O relógio do banco controla a validade de 24 h por padrão. Itens vencidos nunca são retornados e são removidos na próxima gravação. `DELETE /cache` apaga resultados. Não há leitura por hash. Uma saída antiga que viola o contrato atual equivale a cache ausente. Se a leitura ou a gravação falhar, usamos o código fixo `cache_database_error` e a análise segue. Não encadeamos o erro original do banco porque ele pode incluir partes do resultado. O contrato também evita caracteres inválidos em JSONB.

A saída pode citar partes dos textos, por isso tem expiração e remoção. Dois pedidos iguais simultâneos podem gerar chamadas independentes, cada uma com reserva própria. O histórico de uso e orçamento não é eliminado ao apagar o cache.

## 6. Interface, tentativas e prazo

O provedor implementa uma interface pequena que recebe o pedido e devolve texto bruto, motivo de parada e uso de tokens. Para trocar de provedor, criamos um adaptador que implemente essa interface. Cadastramos o modelo e seu preço em `app/llm/pricing.py` e acrescentamos a escolha em `llm_provider` (`app/api/main.py`). Revemos o modelo padrão em `app/settings.py` e testamos o adaptador com transporte falso. O serviço continua responsável por orçamento, prazo e validação.

São no máximo duas chamadas, cada uma reservada. A segunda repete o mesmo pedido, sem reenviar a saída inválida. O limite evita custo e latência ilimitados.

| Resultado | Repete? | Erro final | Orçamento |
|---|---|---|---|
| Saída inválida ou falha de esquema | sim | `llm_invalid_output` | custo conhecido |
| 429 | sim, após espera | `llm_unavailable` | devolvido |
| 5xx | sim, após espera | `llm_unavailable` | reserva mantida |
| Conexão | sim | `llm_unavailable` | reserva mantida |
| Demais 4xx | não | `llm_unavailable` | devolvido |
| Recusa | não | `llm_refused` | custo conhecido |
| Saída cortada ou parada desconhecida | não | `llm_invalid_output` | custo conhecido |
| Prazo esgotado | não | `llm_timeout` | conforme informação da chamada |
| Exceção imprevista do provedor | não | `llm_unavailable` | reserva mantida |

Sem uso confiável de tokens, mesmo com uma saída válida, a reserva é mantida. O prazo de 60 s cobre reservas, chamadas, acerto entre tentativas e espera. A leitura inicial do cache, último acerto e gravação ficam fora. O relógio é conferido antes da chamada e após a validação. Retry-After só é aceito se couber no prazo.

As operações síncronas do banco rodam em threads para evitar travar o loop. O cancelamento da tarefa não interrompe uma thread em execução. Se o prazo vencer durante uma reserva, ela pode ser gravada sem que haja chamada. Nesse caso, manter a reserva contando é a escolha mais segura para o orçamento. Um acerto intermediário também pode terminar na thread depois do prazo.

O provedor roda em tarefa própria e precisa respeitar cancelamento. O serviço espera a tarefa parar, sem propagar exceções da tarefa que possam citar o currículo. Cancelamento externo encerra a análise mesmo que o provedor entregue resposta. O custo conhecido é acertado. Se não houver informação, a reserva continua contando. Cancelar localmente não garante interromper processamento ou cobrança remota.

Falha ao reservar impede a chamada (`budget_database_error`). Falha de acerto ou cache é registrada e a análise segue, inclusive quando a thread termina depois da análise. Sem saída válida da LLM, a análise inteira falha. Erros expõem códigos fixos. Não encadeamos a exceção original porque uma mensagem do provedor ou um erro de validação pode expor trechos do currículo. Os testes do prazo usam um relógio virtual que salta até o próximo temporizador.

## 7. Contrato e prompt injection

Currículo e vaga são dados não confiáveis enviados na mensagem do usuário em JSON, após remoção de contatos. As instruções fixas ficam no system e o provedor não executa ferramentas ou ações.

O mesmo Pydantic valida o simulado e o real e só aceita summary de até 600 caracteres e 1 a 5 sugestões com action de até 300 caracteres e term da vaga ou null. Campos extras e textos em branco ou incompatíveis com JSONB são rejeitados. O esquema enviado ao provedor ajuda, mas a validação local decide o que entra no cache.

Uma instrução maliciosa pode piorar a redação (até afirmar uma nota falsa no texto). A LLM não altera o cálculo da nota e dos termos e a saída fora do contrato é recusada. Os testes simulados demonstram o comportamento da aplicação diante de respostas válidas, inválidas e falhas. Eles não provam que o modelo real seguirá o prompt, resistirá a instruções maliciosas, escreverá boas sugestões ou respeitará o esquema com determinada frequência.

## 8. Adaptador Anthropic e testes sem rede

O SDK oficial é importado somente com `LLM_PROVIDER=anthropic`. A chave é obrigatória nesse modo. O padrão é fake-1, sem rede, custo ou chave de LLM, com frases de demonstração preenchidas por contagem e termos. O modo real usa o modelo cadastrado, esforço medium e até 8000 tokens de saída (incluindo raciocínio), sem troca automática.

- Uma chamada gera um pedido HTTP. Usamos `max_retries=0` porque quem repete é o serviço, com uma reserva por chamada. O prazo de operação do SDK (90 s) é subordinado aos 60 s do serviço. O destino é fixo, usa TLS e não pode ser alterado por `ANTHROPIC_BASE_URL`. Desligamos redirecionamentos porque um 307 reenviaria os textos para outro endereço. O proxy HTTP do sistema continua valendo.
- A chave é explícita e `ANTHROPIC_CUSTOM_HEADERS` impede a inicialização para evitar troca de credencial. O esquema enviado remove maxItems, que a API rejeita, e mantém maxLength, que ela aceita sem aplicar. A reserva conta o esquema enviado e um teste confere as palavras-chave aceitas.
- O adaptador lê o JSON bruto para evitar coerção de tipos do SDK. Uso só vale com inteiros não negativos de entrada e saída. Qualquer valor de cache diferente de ausente, nulo ou zero, inclusive no detalhamento, torna o custo desconhecido. O pedido não usa cache do provedor.
- O último bloco text fornece o texto, que fica vazio se inválido. Um motivo de parada desconhecido vira `other` e termina em `llm_invalid_output`. Acertamos o custo real quando conhecido. Não repetimos porque nada indica que repetir o pedido ajudaria. JSON ilegível, envelope diferente de mensagem (type message e content em lista) ou redirecionamento vira falha de conexão. Mantemos a reserva porque não sabemos se houve cobrança.
- Fixamos os loggers do SDK e do cliente HTTP em WARNING após a importação porque o SDK registra o corpo do pedido, incluindo o currículo, em DEBUG. Incluímos os descendentes existentes porque podem ter nível próprio. OpenTelemetry é desativado. Reconfigurar loggers depois da inicialização desfaz a proteção.

Os testes usam o SDK real com transporte HTTP falso para montar pedidos e ler respostas. Uma barreira contra o transporte real e resolução de endereços da Anthropic cobre os processos Python dos testes. O sitecustomize instalado nos subprocessos encerra e registra tentativas, reprovando o teste mesmo que o resultado seja ignorado.

O transporte falso segue o SDK e a documentação e não demonstra a compatibilidade efetiva com a API real. Ativar o modo real é consentir com o envio dos textos, sujeitos à retenção de 30 dias do provedor no modelo padrão. Use textos fictícios e configure limite de custo no painel do provedor.

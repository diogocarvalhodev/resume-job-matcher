# Resume Job Matcher

API para comparar os textos de um currículo e de uma vaga por aderência de termos técnicos, com resumo e sugestões em JSON validado.

Por padrão, usa um provedor simulado sem rede, chave de LLM ou custo. A nota e os termos são calculados de verdade. No simulado, `summary` e `suggestions` são frases fixas de demonstração, preenchidas com a contagem e os termos ausentes, sem análise semântica.

[![CI](https://github.com/diogocarvalhodev/resume-job-matcher/actions/workflows/ci.yml/badge.svg)](https://github.com/diogocarvalhodev/resume-job-matcher/actions/workflows/ci.yml)

![Análise, cache e orçamento da demonstração](docs/demo.gif)

## Como testar em 2 minutos

Com Docker e Compose instalados, execute na raiz do projeto. A primeira construção pode levar alguns minutos. As migrações rodam automaticamente.

A API local fica em <http://127.0.0.1:8020/docs> e a chave fictícia do Compose é `local-demo-api-key` (cabeçalho `X-API-Key`). O arquivo [demo/request.json](demo/request.json) contém textos fictícios e contatos de exemplo, removidos antes da análise.

Execute no Bash.

```bash
export LLM_PROVIDER=fake API_KEY=local-demo-api-key
docker compose up --build -d --wait
curl -H "X-API-Key: local-demo-api-key" -H "Content-Type: application/json" --data-binary @demo/request.json http://127.0.0.1:8020/analyses
curl -H "X-API-Key: local-demo-api-key" -H "Content-Type: application/json" --data-binary @demo/request.json http://127.0.0.1:8020/analyses
curl -H "X-API-Key: local-demo-api-key" http://127.0.0.1:8020/usage/summary
curl -i -X DELETE -H "X-API-Key: local-demo-api-key" http://127.0.0.1:8020/cache
```

Execute no PowerShell.

```powershell
$env:LLM_PROVIDER = "fake"
$env:API_KEY = "local-demo-api-key"
docker compose up --build -d --wait
curl.exe -H "X-API-Key: local-demo-api-key" -H "Content-Type: application/json" --data-binary "@demo/request.json" http://127.0.0.1:8020/analyses
curl.exe -H "X-API-Key: local-demo-api-key" -H "Content-Type: application/json" --data-binary "@demo/request.json" http://127.0.0.1:8020/analyses
curl.exe -H "X-API-Key: local-demo-api-key" http://127.0.0.1:8020/usage/summary
curl.exe -i -X DELETE -H "X-API-Key: local-demo-api-key" http://127.0.0.1:8020/cache
```

Em um banco novo, a primeira análise retorna HTTP 200 com o exemplo abaixo (`id` muda a cada pedido). Três dos cinco termos da vaga aparecem no currículo.

```json
{
  "id": "12345678-1234-4234-8234-123456789abc",
  "score": 60,
  "matched_terms": ["Python", "FastAPI", "PostgreSQL"],
  "missing_terms": ["Redis", "Docker"],
  "summary": "Resposta simulada: o currículo cita 3 de 5 termos reconhecidos na vaga.",
  "suggestions": [
    {
      "term": "Redis",
      "action": "Se tiver experiência com Redis, descreva um projeto real."
    },
    {
      "term": "Docker",
      "action": "Se tiver experiência com Docker, descreva um projeto real."
    }
  ],
  "cached": false,
  "simulated": true,
  "model": "fake-1"
}
```

A segunda análise retorna `cached: true`. O resumo de uso mostra o dia UTC, o provedor, o teto, o gasto conhecido, as reservas (em micro-USD fictícios no simulado) e as chamadas por status. Em um banco novo, haverá uma chamada em `calls_by_status.settled`. Apagar o cache retorna HTTP 204. O próximo pedido volta a gerar uma chamada. O histórico de uso é preservado.

Encerre com `docker compose down`. O volume do PostgreSQL preserva os dados. Veja as configurações em [`.env.example`](.env.example).

## O que ele faz

- Calcula a aderência de 0 a 100 e identifica termos presentes e ausentes com um vocabulário técnico versionado.
- Remove contatos por melhor esforço e valida o resumo e as sugestões retornados pelo provedor.
- Limita a análise a duas tentativas com prazo compartilhado e reserva de orçamento antes de cada chamada.
- Guarda a saída validada em cache com expiração e permite apagá-la pela API.
- Expõe o resumo diário de uso e protege as rotas de análise, cache e uso com uma chave de API.

## Arquitetura

```mermaid
flowchart TD
    Client[Cliente HTTP] --> API[FastAPI: chave e contrato de entrada]
    API --> Match[Remoção de contatos e cálculo de termos e nota]
    Match --> Cache{Saída válida em cache?}
    Cache <-->|HMAC e expiração| DB[(PostgreSQL)]
    Cache -->|Sim| Result[Resposta JSON]
    Cache -->|Não| Reserve[Reserva de orçamento]
    Reserve -->|Transação curta| DB
    Reserve -->|Autorizada| Provider[Provedor simulado ou Anthropic]
    Provider --> Validate[Validação Pydantic e acerto da tentativa]
    Validate -->|Acerto| DB
    Validate -->|Válida: grava cache| DB
    Validate -->|Válida| Result
    Validate -->|Falha repetível e prazo disponível| Reserve
    Reserve -->|Teto excedido| Error[Erro HTTP]
    Validate -->|Falha final| Error
```

## Decisões e trade-offs

- A nota é a proporção de termos reconhecidos da vaga presentes no currículo, arredondada para o inteiro mais próximo (metades para cima). Quando a vaga não tem termos reconhecidos, a nota é `null`. O cálculo é reproduzível, mas depende do vocabulário.
- A LLM recebe os textos como dados e devolve somente resumo e sugestões. O contrato Pydantic valida campos, tamanhos e termos. A validação não garante a qualidade da redação.
- O PostgreSQL reserva o custo máximo estimado por tentativa com uma atualização condicional atômica. Isso impede reservas concorrentes acima do teto, ao custo de manter a reserva se a cobrança for desconhecida.

Veja [docs/decisoes.md](docs/decisoes.md).

## Modo real (opcional, somente local)

O padrão permanece `LLM_PROVIDER=fake`. Para usar o adaptador real, defina `LLM_PROVIDER=anthropic` e `ANTHROPIC_API_KEY` no ambiente antes de subir o Compose. Sem a chave, a API não inicia.

**Definir `LLM_PROVIDER=anthropic` é o consentimento para enviar os textos do currículo e da vaga à Anthropic após a remoção de contatos por melhor esforço.** O provedor tem retenção própria de 30 dias para o modelo padrão `claude-opus-5-6`. Use somente textos fictícios.

Chamadas reais podem gerar cobrança. O teto diário da aplicação (`LLM_DAILY_BUDGET_USD`, padrão US$ 1,00) não garante a fatura do provedor. Configure também um limite no painel dele.

O adaptador real foi testado com transporte HTTP falso, sem nenhuma chamada à API real.

## Testes

Com Python 3.12, uv, GNU Make e Docker Compose, rode `make check`. O comando verifica lint, formato, tipos e testes. A suíte cobre contrato, cálculo de aderência, remoção de contatos, cache, autenticação, concorrência de reservas, acerto de custo, falhas, tentativas, cancelamento e prazo. Usa PostgreSQL real, provedor simulado e transporte falso para o SDK. Há uma barreira contra chamadas reais à Anthropic nos testes Python, inclusive em subprocessos.

Com `DATABASE_URL` no ambiente, os testes criam e removem bancos isolados no servidor indicado (o usuário precisa de permissão `CREATEDB`). Sem a variável, o comando sobe um PostgreSQL temporário via Compose.

## Limites conhecidos

- O vocabulário é fixo e pequeno. Reconhece palavras e alguns apelidos, mesmo em uma negação ou em usos comuns de nomes como React. A nota não é uma nota de ATS e não avalia experiência, contexto ou qualificação profissional.
- E-mails, URLs, CPF e telefones brasileiros são removidos por melhor esforço. Nomes e endereços físicos passam, assim como telefones fixos sem DDD e alguns domínios sem protocolo. Termos técnicos também podem ser removidos.
- Uma instrução maliciosa nos textos (prompt injection) ainda pode piorar o resumo e as sugestões. A nota e as listas de termos permanecem determinadas pelo código.
- Se o provedor falhar, a análise inteira falha, sem resultado parcial. O prazo de 60 s cobre as tentativas, reservas, espera e acerto intermediário. Cache, acerto final e outras etapas ficam fora dele. Uma reserva em andamento no banco pode ser concluída após o prazo, mesmo sem chamada. Cancelar localmente pode não interromper a cobrança remota.
- O cache guarda somente a saída validada, que pode citar o currículo. Expira em 24 h por padrão. A próxima gravação elimina os registros vencidos. Dois pedidos iguais simultâneos podem gerar duas chamadas. Não existe rota de leitura por hash. O histórico de orçamento e uso permanece no banco, sem limpeza automática.
- O adaptador real tem preço cadastrado para o modelo padrão e não troca de modelo automaticamente. O custo real pode ultrapassar a estimativa, e uma reserva desconhecida continua contando no dia UTC da tentativa. Falha no banco ao reservar impede a chamada. Erros no acerto ou no cache são registrados e a análise segue.
- A API usa uma única chave compartilhada e o Compose serve HTTP sem TLS, com portas publicadas apenas em loopback. `/health`, `/docs` e `/openapi.json` são públicos. A saúde indica resposta HTTP do processo.
- No modo real, o proxy HTTP configurado no sistema continua valendo. Reconfigurar os loggers do SDK após a inicialização pode expor dados dos pedidos em DEBUG.
- Os testes simulados não comprovam a qualidade da redação, a resistência do modelo real a instruções maliciosas, a frequência de erros ou a compatibilidade efetiva com a API real. Os detalhes estão nas [decisões técnicas](docs/decisoes.md).

## Uso de IA

Desenvolvido com apoio de agentes de IA; especificação, revisão e decisões são minhas.

# Resume Job Matcher

API para avaliar a aderência entre os textos de um currículo e de uma vaga. Neste estágio, a API expõe a rota de saúde e a infraestrutura de desenvolvimento.

## Como testar em 2 minutos

Com Docker e Docker Compose instalados, execute na pasta do projeto.

```bash
docker compose up --build --wait
curl http://127.0.0.1:8020/health
```

A resposta esperada é `{"status":"ok"}`. Para encerrar, execute `docker compose down`.

## O que ele faz

- Responde à consulta de saúde da API.
- Inicializa o PostgreSQL e executa o Alembic ao subir o Compose.

## Usar um modelo real

O padrão é o provedor simulado, sem chave, rede ou custo. Para usar a Anthropic, defina `LLM_PROVIDER=anthropic` e `ANTHROPIC_API_KEY` no ambiente antes de subir o Compose. Sem a chave, a API não sobe.

- **Definir `LLM_PROVIDER=anthropic` é o consentimento** para enviar os textos do currículo e da vaga à Anthropic. E-mail, telefone, CPF e URL são removidos antes, por melhor esforço; nomes e endereços passam.
- O provedor retém os dados por 30 dias no modelo padrão, `claude-opus-5-6`. Use textos fictícios.
- Cada análise gera cobrança. O teto diário (`LLM_DAILY_BUDGET_USD`) é da aplicação e não garante a fatura: configure também um limite no painel do provedor.
- O adaptador foi testado somente com transporte falso, sem chamada real.

## Arquitetura

```mermaid
flowchart LR
    Client[Cliente] --> API[FastAPI]
    Alembic --> DB[(PostgreSQL)]
```

## Decisões e trade-offs

O projeto usa FastAPI, Pydantic, SQLAlchemy, Alembic e PostgreSQL. Consulte [as decisões técnicas](docs/decisoes.md).

## Testes

Com Python 3.12, uv, make e Docker instalados, execute `make check`. O comando roda lint, formatação, análise de tipos e pytest. Cria um PostgreSQL temporário quando `DATABASE_URL` está ausente. Com um banco existente, exporte a variável para usar esse banco.

## Limites conhecidos

A integração com o modelo real ainda não foi exercitada contra a API do provedor. A rota de saúde confirma a resposta HTTP do processo.

## Uso de IA

Desenvolvido com apoio de agentes de IA; especificação, revisão e decisões são minhas.

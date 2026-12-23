# Decisões técnicas

## 1. Stack e infraestrutura

- Python 3.12, FastAPI e Pydantic v2 para o contrato HTTP.
- SQLAlchemy 2, Alembic e PostgreSQL 17 para persistência e migrações. A URL é lida de `DATABASE_URL`. A metadata começa vazia.
- uv com dependências travadas, Ruff, mypy e pytest para um ambiente de desenvolvimento reproduzível.
- Docker executa a API como usuário sem privilégios, com portas publicadas apenas em loopback.

## 2. Origem do código

O tooling foi adaptado do projeto próprio `network-asset-monitor`: script de checagem, Makefile, Dockerfile, .dockerignore, Compose (API e banco), CI, .gitignore, .python-version, LICENSE, configuração do Alembic e das ferramentas, rota de saúde e respectivo teste.

A estrutura de módulos, a metadata vazia do SQLAlchemy, a documentação e o exemplo de configuração foram escritos para este projeto. A configuração do banco usa o mesmo padrão de leitura de variável de ambiente da infraestrutura reaproveitada.

# Decisões técnicas

## 1. Stack e infraestrutura

- Python 3.12, FastAPI e Pydantic v2 para o contrato HTTP.
- SQLAlchemy 2, Alembic e PostgreSQL 17 para persistência e migrações. A URL é lida de `DATABASE_URL`. A metadata começa vazia.
- uv com dependências travadas, Ruff, mypy e pytest para um ambiente de desenvolvimento reproduzível.
- Docker executa a API como usuário sem privilégios, com portas publicadas apenas em loopback.

## 2. Origem do código

O tooling foi adaptado do projeto próprio `network-asset-monitor`: script de checagem, Makefile, Dockerfile, .dockerignore, Compose (API e banco), CI, .gitignore, .python-version, LICENSE, configuração do Alembic e das ferramentas, rota de saúde e respectivo teste.

A estrutura de módulos, a metadata vazia do SQLAlchemy, a documentação e o exemplo de configuração foram escritos para este projeto. A configuração do banco usa o mesmo padrão de leitura de variável de ambiente da infraestrutura reaproveitada.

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


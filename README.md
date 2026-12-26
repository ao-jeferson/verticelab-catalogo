# verticelab-catalogo

Composes e ícones de apps auto-hospedados, montados e conferidos todo dia a partir do [selfh.st](https://selfh.st). O [VerticeLab](https://github.com/ao-jeferson/VerticeLab) lê o `catalogo.json` daqui.

O número de apps e as pendências estão em [SITUACAO.md](SITUACAO.md).

## O que há aqui

| Caminho | Conteúdo | Quem altera |
|---|---|---|
| `apps/<app>/` | `docker-compose.yml` e ícone | gerador |
| `catalogo.json` | todos os apps, em um arquivo só; a Loja mostra os que têm `compose` | gerador |
| `estado/` | o que já foi lido dos registros | gerador |
| `fontes/curados.json` | apps conferidos à mão, com descrição e variáveis | pessoas |
| `fontes/imagens.json` | imagem, porta e pastas de outros apps | pessoas |
| `fontes/ignorados.json` | ids que a busca automática não deve incluir | pessoas |

## Como a verificação funciona

O GitHub Actions roda `gerador/gerar.py` às 3h17 (São Paulo) e quando `fontes/` ou `gerador/` mudam:

1. Lê a lista de apps e ícones do selfh.st, nos repositórios `selfhst/icons` e `selfhst/cdn`.
2. Confere cada imagem no registro e lê a versão atual.
3. Para app sem imagem, procura `ghcr.io/<dono>/<projeto>` do repositório oficial. Só o dono publica nesse endereço, então não há palpite pelo nome.
4. Se o compose do projeto cita outros serviços, como PostgreSQL, o app fica marcado com `needs` e não ganha compose pronto.
5. Só ganha `compose`, e aparece na Loja, o app com imagem confirmada no registro e compose pronto. Se o Docker Compose recusar algum arquivo, nada é publicado. Os outros ficam contados em `SITUACAO.md`.
6. Grava um commit só se algo mudou.

Quando um registro não responde, vale o que já se sabia. Uma imagem só sai do catálogo depois de 3 verificações seguidas em que o registro diz que ela não existe.

Os apps encontrados automaticamente (`"origin": "automatico"`) não passaram por teste de instalação.

## Usar um compose sem o VerticeLab

```bash
docker compose -f apps/jellyfin/docker-compose.yml up -d
```

Os dados ficam em `/srv/stacks/<app>`. Variáveis marcadas com `:?` são senhas, e o Compose pede que você as defina.

## Rodar localmente

```bash
python3 gerador/gerar.py
python3 -m unittest discover testes   # precisa de pyyaml
```

## Licenças

Código sob [AGPL-3.0](LICENSE). Os ícones são do [selfh.st/icons](https://github.com/selfhst/icons), sob [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), copiados sem alteração. Os logotipos pertencem aos respectivos projetos.

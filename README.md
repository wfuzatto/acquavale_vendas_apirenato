# Cadastro Catraca APIRenato Web

Aplicação web independente criada do zero. Não importa módulos nem arquivos do aplicativo EXE.

O plano completo, limites da API e critérios de homologação estão em [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md).

## Desenvolvimento local

1. Instale Python 3.13.
2. Copie `.env.example` para `.env`, gere `APP_SECRET` e `APP_ENCRYPTION_KEY` com os comandos e cole os valores no arquivo:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

3. Crie ambiente e instale dependências:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

4. Preencha `.env` (carregado automaticamente pelo serviço) e execute:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

No primeiro acesso, crie o administrador. Para desenvolvimento local, mantenha `APP_SECURE_COOKIES=false`. Para produção, publique atrás de um proxy HTTPS em um host que tenha rota de rede até o HikCentral e defina `APP_SECURE_COOKIES=true`. Não exponha o servidor embutido diretamente à internet.

## Implantação no XAMPP (Windows)

O caminho de implantação previsto é o XAMPP já usado no ambiente: Apache atende HTTPS e encaminha ao FastAPI, que roda como serviço Python local em `127.0.0.1`. Siga o [guia de instalação e proxy Apache](deploy/xampp/README.md). O app não deve ficar em `htdocs` e a porta do FastAPI não deve ser aberta à rede.

Antes de iniciar operações reais, configure conexão ao HikCentral e sincronize grupos e níveis na tela de Configurações. O host precisa ter rota à rede do HikCentral. Neste host, o XAMPP publica APIRenato por HTTPS em `https://192.168.51.94:8443/`; o VirtualHost está ativo, `httpd.exe -t` retorna `Syntax OK`, e `/health` e `/login` foram verificados por HTTPS. O E2E reproduzível `scripts/xampp_proxy_smoke.py` também valida, por HTTPS no Apache temporário, o fluxo completo contra um HikCentral simulado com HMAC verificado, sem alterar o Apache ativo. Esses testes não substituem a homologação no HikCentral real nem a confiança do certificado nos computadores clientes.

## Implantação alternativa com Docker

O Compose com Uvicorn, volume SQLite e Caddy permanece como alternativa para um host compatível. Ele não é necessário para a implantação no XAMPP. No servidor Docker, a rede ainda precisa permitir acesso ao HikCentral; o Compose não cria essa rota.

1. Instale Docker Engine/Compose. Por padrão, o proxy publica as portas 80/443 em todas as interfaces.
2. Copie `.env.example` para `.env`; gere `APP_SECRET` e `APP_ENCRYPTION_KEY`. Configure DNS, `APP_DOMAIN` e `APP_SECURE_COOKIES=true`.
3. Inicie com `docker compose up --build -d` e configure o administrador e as integrações.
4. Instale nos clientes a autoridade certificadora interna do Caddy, se usar o HTTPS local padrão.
5. Agende backup diário e preserve o `.env` e o volume `caddy_data`.

## Integrações

- As credenciais de HikCentral e Renato ficam no servidor. Valores secretos salvos na tela são criptografados com `APP_ENCRYPTION_KEY`.
- HikCentral usa POST Artemis assinado por HMAC-SHA256, timestamp/nonce novos e validação TLS obrigatória.
- Renato/Expresso usa POST de CPF/senha para `obter_token` e depois POST do token com `numero_reserva`. A busca por apartamento não existe nesta entrega. Cadastro pode ser preenchido manualmente.
- Na tela de cadastro, “Consultar reserva” usa esse fluxo no servidor e preenche hóspede principal, apartamento, entrada, saída e diárias; o operador revisa e complementa o cadastro. A integração Expresso conhecida fornece contagem de hóspedes, mas nem sempre a lista individual de nomes.
- O app usa SQLite transacional, armazenado em `data/`, fora do diretório público.

## Backup e restauração

Agende diariamente `python -m app.backup` no mesmo host. O comando usa a API de backup do SQLite, verifica a integridade e mantém 30 dias em `data/backups/`.

Para restaurar, pare o serviço, preserve o banco atual e copie o arquivo de backup selecionado para `data/catraca.sqlite3`. Guarde o `.env` (em especial `APP_ENCRYPTION_KEY`) separadamente em local seguro: sem essa chave, as credenciais salvas não podem ser descriptografadas.

## Fluxos implementados

- Cadastro confirmado pelo operador antes de criar Visitor Information + reserva no HikCentral.
- O formulário de cadastro usa uma chave aleatória de uso único registrada no SQLite antes da chamada remota; repetição do mesmo POST é bloqueada e a tela desativa o botão durante o envio.
- A confirmação do cadastro valida por leitura o Visitor ID, o perfil básico e cada cartão/foto facial enviados; se o HikCentral não devolver uma credencial, a operação fica incerta e o app orienta conferência manual, sem sugerir novo envio.
- Ingressos de 1 a 9 dias corridos, contados incluindo as datas de entrada e saída; cadastro e troca de reserva exibem a contagem e o servidor valida o limite.
- Foto facial pode ser escolhida em JPEG ou capturada pela webcam no navegador em contexto HTTPS seguro.
- Edição de nome, sobrenome e apartamento/Remark em Visitor Information independentemente da reserva; permite também substituir o cartão e/ou a foto facial sem alterar a reserva, com reaplicação e leitura de confirmação no HikCentral.
- Troca da reserva: confirma a anterior, verifica que o visitante ainda está no status “reservado”, exclui somente o agendamento e cria uma nova vinculada ao mesmo Visitor ID.
- Cancelamento verifica o status atual no HikCentral; só remove reserva ainda “reservada” e preserva o Visitor Information. Se houver check-in, aprovação pendente ou falha na leitura de status, não apaga.
- Busca de reservas no HikCentral por entrada a partir de uma data e/ou saída até uma data; cada critério filtra seu próprio campo e os resultados remotos são conferidos localmente. Se o HikCentral estiver indisponível, o histórico local aplica os mesmos filtros usando a data local do ISO 8601.
- Configurações e diagnóstico de grupos/níveis de acesso, horários diários de validade e API Renato.

## Limitações desta entrega

- Pesquisa por apartamento/UH requer endpoint ou base autorizada que ofereça o filtro.
- A consulta disponível nesta versão é pelo código completo da reserva; ela não procura reservas a partir do número do apartamento.
- Check-in automático e leitor ACR122U local ainda não estão integrados à interface web inicial.
- A validade cobre também a data do checkout, até o horário final configurado (padrão 23:59:59); essa regra ainda precisa ser conferida no HikCentral real.
- Homologação real exige acesso do servidor ao HikCentral e credenciais configuradas; testes automatizados usam respostas sintéticas.



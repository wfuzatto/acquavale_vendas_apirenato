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

## Implantação interna com Docker

O projeto inclui Docker Compose com Uvicorn, volume persistente para o SQLite e Caddy para HTTPS interno. No servidor que alcança o HikCentral:

1. Instale Docker Desktop ou Docker Engine com Compose. Por padrão, o proxy publica as portas 80/443 em todas as interfaces.
2. Copie `.env.example` para `.env`; gere `APP_SECRET` e `APP_ENCRYPTION_KEY` como acima. Troque `APP_DOMAIN` por um nome DNS interno resolvido pelos computadores autorizados. Mantenha `APP_SECURE_COOKIES=true`. Se as portas padrão estiverem ocupadas, ajuste `HTTP_PORT` e `HTTPS_PORT`; para acesso apenas local, defina também `HTTP_BIND_ADDRESS=127.0.0.1`.
3. Inicie com `docker compose up --build -d` e abra `https://<APP_DOMAIN>` para configurar a primeira conta e as conexões.
4. Como o Caddy usa uma autoridade interna, exporte o certificado raiz com `docker compose cp proxy:/data/caddy/pki/authorities/local/root.crt ./root.crt` e instale-o como autoridade confiável nos computadores clientes. Sem essa confiança, o navegador exibirá erro de certificado. A rede DNS/firewall deve encaminhar o hostname ao servidor.
5. Agende diariamente `docker compose exec -T web python -m app.backup` e depois `docker compose cp web:/app/data/backups ./backups` para copiar os snapshots para o host. Faça backup separado do `.env` e do volume `caddy_data`; guarde `.env` com acesso restrito porque contém as chaves de sessão e descriptografia.

Antes de iniciar operações reais, confirme conexão com HikCentral e sincronize grupos e níveis na tela de Configurações. O servidor Docker precisa estar na rede local do HikCentral; o Compose não cria essa rota.

Para instalar em um Windows que já use XAMPP, consulte o [guia de proxy Apache para o FastAPI](deploy/xampp/README.md). Nesse modo, Apache/XAMPP atende HTTPS e o serviço Python roda separado em `127.0.0.1`; não é necessário Docker.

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

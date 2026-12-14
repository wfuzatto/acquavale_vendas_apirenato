# Publicar atrás do XAMPP/Apache no Windows

O aplicativo continua sendo Python/FastAPI. O Apache do XAMPP recebe HTTPS e encaminha as requisições para o Uvicorn, que escuta somente em `127.0.0.1`. O XAMPP não executa FastAPI diretamente; o processo Python precisa permanecer em execução separadamente.

## Pré-requisitos

- Windows Server ou computador ligado durante o uso, com Python 3.13 e XAMPP/Apache.
- Um nome DNS acessível pelos operadores e certificado TLS válido instalado no Apache.
- O host consegue alcançar o HikCentral pela rede.
- Os módulos Apache `proxy_module`, `proxy_http_module`, `headers_module` e `ssl_module` carregados.

## Preparar o app

1. Clone o repositório em uma pasta de aplicação, por exemplo `C:\apps\acquavale_vendas_apirenato`; não coloque a pasta dentro de `htdocs`.
2. Crie o ambiente Python e instale o runtime:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements-runtime.txt
   ```
3. Crie `.env` a partir de `.env.example`; gere `APP_SECRET` e `APP_ENCRYPTION_KEY`, configure `APP_SECURE_COOKIES=true` e defina `APP_DATA_DIR` e `APP_DB_PATH` em uma pasta persistente com acesso de gravação para a conta da tarefa. Restrinja as permissões do `.env` e da pasta de dados.
4. Na primeira inicialização, abra a URL do app e crie a conta administradora. Configure HikCentral pela tela web; não coloque AppSecret no arquivo Apache.

## Iniciar o FastAPI

Crie uma tarefa do Agendador do Windows com gatilho **Ao iniciar o sistema**, executando sob uma conta dedicada que tenha leitura no checkout e gravação na pasta de dados. Use:

- Programa: `C:\apps\acquavale_vendas_apirenato\.venv\Scripts\python.exe`
- Argumentos: `-m uvicorn app.main:app --host 127.0.0.1 --port 8080 --proxy-headers --forwarded-allow-ips=127.0.0.1`
- Iniciar em: `C:\apps\acquavale_vendas_apirenato`

Configure a tarefa para reiniciar após falha. Confirme localmente `http://127.0.0.1:8080/health`; não abra a porta 8080 no firewall.

## Configurar o Apache

Copie [apirenato-vhosts.conf.example](apirenato-vhosts.conf.example), substitua o domínio e os caminhos do certificado, e inclua o arquivo em `conf/extra/httpd-vhosts.conf`. Faça backup da configuração vigente e valide com `C:\xampp\apache\bin\httpd.exe -t` antes de reiniciar o serviço Apache.

O exemplo redireciona HTTP para HTTPS e encaminha o domínio ao Uvicorn local. O Uvicorn só aceita conexões locais; mantenha a porta 8080 fechada para a rede. Como o Apache já publica as portas 80/443 nesta máquina, inclua o VirtualHost no serviço existente em vez de iniciar outro Apache.

Se o XAMPP já hospeda outros sites, não substitua o VirtualHost padrão nem o DocumentRoot deles. Use um hostname dedicado com certificado correspondente ou uma porta HTTPS separada; confira o roteamento com `httpd.exe -S` e mantenha os sites atuais intactos. Certificado autoassinado exige que as estações clientes confiem nele.

### Opção isolada para um XAMPP já em uso

O exemplo [apirenato-isolated-port.conf.example](apirenato-isolated-port.conf.example) publica o app em uma porta HTTPS própria (`8444`), mantendo os VirtualHosts atuais em 80/443.

1. Copie o exemplo para `C:\xampp\apache\conf\extra\httpd-apirenato.conf`; ajuste `ServerName` e os caminhos do certificado e da chave. O certificado precisa cobrir o DNS ou IP usado pelos clientes.
2. Em `C:\xampp\apache\conf\httpd.conf`, adicione uma única linha `Include conf/extra/httpd-apirenato.conf`. Faça backup antes de editar.
3. Rode `C:\xampp\apache\bin\httpd.exe -t`. Só reinicie o serviço Apache se retornar `Syntax OK`; a reinicialização interrompe por alguns segundos os demais sites do XAMPP.
4. Restrinja a porta 8444 ao segmento de rede dos operadores no Firewall do Windows. Configure o FastAPI para iniciar em `127.0.0.1:8080` pelo Agendador de Tarefas e teste `/health` e `https://<servidor>:8444/`.
5. Instale o certificado raiz confiável nas estações se o certificado for autoassinado. Confira também, após a reinicialização, que os sites antigos continuam acessíveis.

Para automatizar as etapas de Apache e firewall, execute `install-isolated-vhost.ps1` como Administrador. Primeiro rode sem `-Apply` para conferir o plano; ele não grava arquivos nesse modo. O instalador valida validade e SAN do certificado contra o nome/IP, confere se a chave privada corresponde ao certificado e exige os módulos de proxy, SSL, headers e rewrite. Depois de iniciar o FastAPI local e confirmar `/health`, rode com `-Apply -AllowLocalNetwork`; o script pede a palavra `APLICAR`, cria backup do VirtualHost e das regras compartilhadas, verifica `httpd.exe -t` antes do restart e reverte os arquivos se a validação ou reinicialização falhar. A exceção `env=!APIRenato` impede que os redirects do login e das demais rotas do app sejam reescritos para `/pms/`; o prefixo do HUB continua aplicado nas demais portas e sites. A regra de firewall usa o perfil de rede ativo e restringe a origem a `LocalSubnet`. O script não instala Python nem cria a tarefa do FastAPI; essas etapas continuam no guia acima.

Para atualizar um VirtualHost APIRenato já instalado, use os mesmos parâmetros com `-Update`. A prévia informa que `httpd.conf` será preservado; ao aplicar, o instalador salva backup do VirtualHost anterior, valida a nova configuração e reinicia o Apache. Por exemplo:

```powershell
.\install-isolated-vhost.ps1 -ServerName 192.168.51.94 -CertificateFile C:\xampp\apache\conf\ssl.crt\vale_bench_cert.crt -CertificateKeyFile C:\xampp\apache\conf\ssl.key\vale_bench_key.pem -Port 8444 -AllowLocalNetwork -Update -Apply
```

Para reverter, remova o `Include` e a linha `Listen 8444` da configuração incluída, valide com `httpd.exe -t` e reinicie o Apache. A aplicação e seus dados ficam fora de `htdocs`.

Para repetir um smoke test isolado sem editar ou reiniciar o XAMPP ativo, execute no ambiente virtual do projeto:

```powershell
.\.venv\Scripts\python.exe scripts\xampp_proxy_smoke.py --httpd C:\xampp\apache\bin\httpd.exe
```

O teste abre FastAPI e um Apache temporário em portas livres, usa um certificado de QA temporário e percorre setup/login/logout, configurações, sincronização e o ciclo cadastral completo por HTTPS. Um HikCentral sintético local valida a assinatura HMAC de cada POST e simula cadastro, edição do perfil/cartão/foto, substituição da reserva, busca por entrada/saída/apartamento e cancelamento mantendo o Visitor Information. Também verifica `/health`, cookie `Secure`, ausência de segredos no HTML e criptografia das credenciais. Encerra os processos e remove os dados temporários. Isso valida a pilha Apache→FastAPI e o contrato simulado; não substitui a homologação no HikCentral real.

## Backup e atualização

Agende `python -m app.backup` diariamente usando o mesmo ambiente e `APP_DATA_DIR`. Copie os backups para armazenamento separado. Atualizações do código devem preservar `.env` e a pasta de dados; pare a tarefa Python, atualize o checkout, instale dependências e reinicie a tarefa. Valide `/health` antes de liberar o acesso.

Este XAMPP está configurado e ativo na porta 8444. A homologação do fluxo cadastral no HikCentral real foi concluída; mantenha esta instalação como alvo de atualização e preserve `.env` e os dados fora de `htdocs`.






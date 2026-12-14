# Projeto: Cadastro Catraca Web — APIRenato

**Status:** Aplicação web independente executando via XAMPP HTTPS na porta 8444, com FastAPI como serviço local. Fluxos automatizados e homologação real no HikCentral foram concluídos: cadastro, edição básica, atualização de reserva, busca por datas/apartamento e cancelamento com perfil preservado. Dados sintéticos removidos após a verificação. NFC é encaminhado ao HikCentral exatamente como lido, sem conversão.
**Repositório alvo:** [wfuzatto/acquavale_vendas_apirenato](https://github.com/wfuzatto/acquavale_vendas_apirenato).

## 1. Objetivo

Criar do zero uma aplicação web para cadastro de visitantes e reservas no HikCentral, usando a API de consulta de reservas do Renato. A equipe acessa uma URL no navegador; a interface é atualizada centralmente, sem compilar e distribuir um executável a cada versão.

**Objetivo de conclusão:** desenvolver, configurar, documentar, validar e entregar o sistema web funcional de ponta a ponta, incluindo cadastro, edição de perfil e reserva, cancelamento, busca por datas de entrada e saída, configuração, QA automatizado e homologação operacional. A busca por UH/apartamento fica fora da primeira entrega; os dados de QA serão informados manualmente ou por código de reserva.

O projeto não copiará arquivos, classes, funções ou testes da aplicação EXE. Vamos usar somente o conhecimento do fluxo operacional, do contrato da API Renato e da autenticação OpenAPI HikCentral para implementar uma solução nova.

## 2. O que já foi verificado

- O repositório `acquavale_vendas_apirenato` contém o MVP web independente; não compartilha arquivos com o EXE.
- O backend AcquaVale Vendas usa PHP/MySQL. A consulta de reserva existente é uma rota JSON, mas depende de sessão web/CSRF; a API de integração usa uma chave Bearer estática.
- O cliente Expresso do backend faz `POST /api/obter_token` com CPF/senha e depois `POST /api/reserva` com o token e o **código completo** da reserva. Os dados retornados podem conter hóspedes, apartamento/UH e datas.
- A API atual não busca reserva por apartamento: o Expresso só consulta pelo código completo; o apartamento é um dado retornado depois. As sugestões antigas do iPlate procuram código/nome, não UH. A busca por apartamento precisa de um endpoint oficial ou de uma fonte autorizada de reservas que permita filtrar por UH.
- A chamada ao HikCentral usa HTTPS e assinatura Artemis HMAC-SHA256 por requisição (`x-ca-key`, nonce, timestamp em milissegundos, `Content-MD5`, assinatura e caminho exato). O fluxo de cadastro cria a reserva de Visitor com `visitorInfoList`, recebe `appointRecordId`/`visitorId` e, conforme a configuração, pode executar check-in em chamada separada. Para editar os dados básicos independentemente de uma reserva, a aplicação atualiza Person pelo `personId` (`resource/v1/person/single/update`), atualiza face em endpoint próprio quando enviada e solicita reapplication; então relê Person e Visitor Information. A edição do agendamento usa `POST /artemis/api/visitor/v2/appointment/update`, que exige o ID atual e pode retornar um novo `appointRecordId`. A aplicação confirma a reserva relida, mantém o mesmo Visitor ID e atualiza o nível associado ao grupo; o perfil básico é então atualizado por Person API e conferido no PersonInfo. A homologação real confirmou esse fluxo.
- O HikCentral precisa estar alcançável pela rede onde o backend web rodar. Publicar o site em uma hospedagem externa sem VPN/conectividade até a rede local não permitirá cadastrar visitantes.

Referências lidas: [cliente Expresso](https://github.com/wfuzatto/iplate/blob/main/backend/lib/ExpressoReservationClient.php), [busca do iPlate](https://github.com/wfuzatto/iplate/blob/main/backend/api/reservation-search.php), [API AcquaVale](https://github.com/wfuzatto/acquavale_vendas/blob/main/docs/API.md), [guia oficial OpenAPI HikCentral](https://enpinfo.hikvision.com/hkwsen/unzip/20260723200832_95640_doc/index.html), [guia OpenAPI com operações Visitor e Person](https://qhub.md/upload/iblock/ce0/4rz6pxxg6l5rx3aoejhzugdj49p08f9s/OpenAPI.pdf#page=270), [integração HikCentral](https://tpp.hikvision.com/HCPIntegration).

## 3. Arquitetura proposta

Aplicação web em **Python 3.13 + FastAPI**, com páginas HTML/CSS/JavaScript próprias e banco SQLite transacional para a operação de recepção. Será hospedada como serviço em uma máquina/servidor dentro da rede do HikCentral. Toda chamada externa será feita pelo servidor; navegador não receberá AppSecret, senha Expresso, API key do backend ou token permanente. Não haverá empacotamento do cliente como EXE.

```text
Navegador (HTTPS)
  └─ sessão web protegida + CSRF
       └─ aplicação APIRenato (FastAPI, na rede local)
            ├─ cliente da API Renato (JSON, token obtido no servidor)
            ├─ cliente novo HikCentral (HTTPS + Artemis HMAC por POST)
            └─ SQLite (usuários, configurações, auditoria e operações pendentes)
```

**Condição de hospedagem:** antes da implementação, confirmar um host web com rota de rede até o HikCentral e HTTPS válido para webcam. O primeiro MVP não depende de MySQL; usa SQLite local com backup operacional. Se não houver um servidor interno disponível, será necessário instalar o serviço web em um computador/servidor local sempre ligado ou desenhar um conector de rede separado.

## 4. Autenticação e credenciais

- A autenticação existente do AcquaVale Vendas não é OAuth 2.0: hoje usa uma API key Bearer estática; o cliente Expresso usa o token retornado por `/api/obter_token`. O projeto web terá login de operador por sessão protegida (`HttpOnly`, `Secure`, `SameSite`), com perfis e auditoria.
- A API Renato atual não oferece OAuth 2.0. O serviço web guardará a credencial Bearer de integração no servidor, se necessária, e executará no servidor o fluxo Expresso `POST /api/obter_token` com CPF/senha → token → `POST /api/reserva`. Não apresentar esse fluxo como OAuth nem expor credenciais/tokens no navegador. Se existir um servidor OAuth oficial separado para o Renato, sua URL e grant deverão ser configurados antes de integração.
- A chamada ao HikCentral não usa OAuth: cada POST é assinado com Artemis HMAC e timestamp/nonce novos. Configurar relógio sincronizado e TLS confiável.
- AppKey/AppSecret do HikCentral ficam no servidor, em configuração fora do diretório público ou variáveis de ambiente. Não desativar validação TLS; CA ou certificado aprovado deve ser configurado.

## 5. Fluxos de tela e operação

1. **Entrar e conectar:** autenticar operador; backend testa conexão com Renato e HikCentral e mostra estados separados.
2. **Reserva (primeira entrega):** informar dados manualmente ou consultar pelo código completo. O servidor executa token Renato e reserva por POST; a tela preenche hóspede principal, quantidade de hóspedes, UH e datas, calcula as diárias e deixa a conferência ao operador. Sem busca por apartamento/UH nesta entrega.
3. **Preencher cadastro:** após seleção ou manualmente, preencher os campos; operador confere, adiciona foto facial por arquivo ou captura da webcam, pulseira, grupo Visitor e nível de acesso.
4. **Confirmar envio:** mostrar claramente visitante, grupo, validade e níveis. O perfil da catraca continua responsável pelas faixas de horário; a aplicação não vai inventar validação de horário por catraca. Ingresso de 1 a 9 dias corridos, contando entrada e saída, e validade diária configurada seguem a regra operacional já definida.
5. **Criar:** pedir confirmação do operador, enviar a reserva/Visitor Information ao HikCentral uma vez, persistir estado antes do POST e guardar IDs retornados. O check-in automático não faz parte do MVP.
6. **Confirmar:** consultar o HikCentral por leitura para conferir Visitor ID, reserva e campos essenciais. Em timeout após escrita, marcar como “resultado incerto”, consultar antes de permitir nova tentativa e nunca repetir POST automaticamente.
7. **Editar:** nome, sobrenome e Remark atualizam Visitor Information independentemente da reserva; cartão e foto facial podem ser substituídos sem tocar no agendamento, com reapplication e confirmação por leitura. Se os dados da reserva mudarem, usar o endpoint de edição `/visitor/v2/appointment/update`, preservar o Visitor ID, conferir o período, apartamento e nível do grupo por leitura e gravar o novo `appointRecordId`. Antes da escrita, reler a reserva e confirmar estado “reservado” (0). Em resposta incerta, reconciliar por leitura e nunca repetir às cegas.
8. **Cancelar agendamento:** consultar status atual e excluir somente se estiver “reservado” (0); manter Visitor Information e histórico. Bloquear check-in, outros status e falha ao consultar status.
9. **Histórico:** buscar por hóspede, apartamento/Remark, período, estado e IDs HikCentral; exibir ações permitidas conforme a reserva/check-in selecionados.

## 6. Decisão confirmada e pontos pendentes

1. **Fonte da busca por apartamento:** endpoint oficial do Renato com filtro por UH ou acesso autorizado à base da hotelaria e seu esquema. A API verificada hoje não fornece esse filtro. Sem essa fonte, não é possível preencher reserva apenas digitando apartamento.
2. **Validade no checkout (confirmada):** a validade do Visitor cobre as datas de entrada e de saída, aplicando em cada data o horário configurado (padrão 00:00:00–23:59:59). Assim, uma reserva de 10 a 12 corresponde a 2 diárias e 3 datas de acesso; o app mantém esses cálculos separados.
3. **Lista de hóspedes:** confirmar se o provedor retorna os nomes individuais. O retorno atualmente normalizado garante nome principal/contagem, não necessariamente todos os nomes.
4. **Infraestrutura:** endereço e máquina onde o site rodará, alcance de rede ao HikCentral, certificado HTTPS, volume e rotina de backup do SQLite e política de contas de operador.
5. **NFC:** o campo envia ao HikCentral, sem conversão, a sequência que o leitor entregar. A homologação real confirmou que o valor digitado no campo é salvo igual no PersonInfo. Integração direta por PC/SC com leitores ACR122U pode exigir um conector local; a tela web não modifica o padrão decimal little-endian.

## 7. Segurança, integridade e recuperação

- HTTPS obrigatório em produção; sessão e CSRF no site; rate limit de login e consultas externas; logs sem senha, token, AppSecret, CPF, foto ou corpo integral da reserva. O MVP tem uma conta inicial de administrador; gestão de múltiplos operadores não foi incluída.
- Segredos fora do diretório público e nunca no HTML/JavaScript, Git ou banco sem proteção.
- Banco local para trilha de operação e recuperação: estados `started`, `appointment_created`, `profile_updated`, `checkin_created`, `confirmed`, `failed/uncertain`; gravação transacional antes de qualquer escrita remota.
- Chave de idempotência interna por ação, verificação remota antes de repetir uma escrita, auditoria com operador/hora/IDs e política de retenção para fotos e dados pessoais.
- Isolamento total do programa EXE e do atualizador `catraca_vale`; este projeto terá identidade, URL, dados, credenciais e deploy próprios.

## 8. Plano de desenvolvimento e testes

1. Preparar estrutura limpa e documentação no repositório dedicado; não importar código do EXE. Usar Python/FastAPI, que está disponível no host de desenvolvimento; o processo ficará rodando como serviço web.
2. Criar autenticação, tela de configurações e diagnóstico (API Renato, HikCentral, TLS, grupos e níveis).
3. Criar o cliente Renato e consulta por código completo com token no servidor, sem busca por apartamento nesta entrega. Cobrir token, expiração, timeout e erros usando fixtures.
4. Criar o cliente HikCentral do zero e testar assinatura HMAC, payloads, TLS, respostas e confirmações por leitura com transporte simulado.
5. Implementar cadastro de Visitor Information e reserva com persistência de estado para recuperar falhas.
6. Implementar edição de Visitor Information independente da reserva, substituição de reserva por exclusão + nova criação, cancelamento apenas do agendamento e busca por datas de entrada/saída.
7. Executar QA sintético de: cadastro completo; alteração de todos os campos básicos; alteração de datas; exclusão da reserva antiga e criação/confirmação da nova; cancelamento preservando perfil; busca por entrada e por saída; configurações/conexão; timeout, duplicidade e recuperação.
8. Homologar no HikCentral com visitantes sintéticos, conferir as gravações por leitura e limpar somente os dados criados para o QA.
9. Revisar segurança/privacidade, documentar instalação, backup e atualização, e implantar em host interno HTTPS.

### Evidência do estado atual

- Aplicação e telas de login/configuração/cadastro/histórico/edição foram criadas no repositório local isolado.
- A consulta por código completo da reserva agora chama os dois POSTs Expresso no servidor e preenche nome principal, UH, entrada, saída e diárias; não consulta por UH. A API conhecida fornece contagem, mas não garante nomes individuais de todos os hóspedes.
- A busca remota por período lê páginas do HikCentral, e a operação registra estados sem guardar cartão, foto, código da reserva, token, CPF ou senhas no diário.
- QA sintético: a suíte valida cadastro web somente facial sem cartão, replay do mesmo POST de cadastro sem duplicar visitante, edição de nome/Remark/cartão/foto com reserva preservada, troca→busca→cancelamento, filtros independentes por entrada/saída inclusive reservas que cruzam as datas selecionadas, normalização do VisitorInfo aninhado retornado pelo HikCentral, edição após cancelamento, bloqueio por status HikCentral/check-in e falha de consulta, consulta Renato simulada, confirmação/reconciliação além da página 5, falhas de persistência local após escrita remota, preservação do Visitor Information no cancelamento, edição incerta sem repetição cega, controle de frequência, horários configuráveis, assinatura, reapplication para dispositivos e backup/verificação de integridade do SQLite. O cadastro agora também só é marcado como confirmado após leitura do cartão e/ou foto facial enviados; respostas incompletas ficam em estado incerto para evitar duplicar visitantes.
- O cadastro e a substituição de reserva calculam e limitam ingresso de 1 a 9 dias corridos, incluindo as datas de entrada e saída. A interface mostra a contagem; a validação definitiva ocorre no servidor.
- Cadastro oferece captura facial por webcam em HTTPS e envio como JPEG junto ao formulário. Além da verificação de sintaxe e da suíte local, um harness isolado com MediaStream simulado abriu a câmera, capturou JPEG, atualizou a prévia e parou a trilha da câmera; a câmera física ainda precisa de validação no navegador/estação de produção.
- Smoke test em servidor Uvicorn real no localhost: health, criação da primeira conta, cookie/sessão HTTP de desenvolvimento, gravação de configurações, segredos ausentes do HTML e criptografados no SQLite.
- XAMPP implantado: Apache2.4 atende o VirtualHost APIRenato isolado em `*:8444`; a tarefa `APIRenato FastAPI` está em execução e `/health` respondeu HTTP 200 com verificação TLS. Os VirtualHosts existentes em 80/443 e o DocumentRoot permanecem preservados. O certificado usado é autoassinado; as estações clientes precisam confiar na CA apropriada. A senha bootstrap continua no `.env` local (`APP_ADMIN_PASSWORD`) e não foi copiada para a documentação.
- E2E do XAMPP: `scripts/xampp_proxy_smoke.py` inicia FastAPI e Apache temporários com TLS verificado, sem alterar a instalação ativa. O E2E inclui agora um proxy global sintético do PMS que intercepta `/login`; verificou que APIRenato continua recebendo login, além de setup/logout, configurações, sincronização, cadastro, edição de nome/apartamento/cartão/foto, troca de reserva, buscas e cancelamento. O mock HikCentral valida HMAC, nonce e timestamp nos POSTs; o cancelamento preserva Visitor Information. Os processos e dados temporários são removidos ao final. A suíte local atual tem 56 testes.
- Homologação real via formulários HTTPS do XAMPP executada em cadastro sintético autorizado: login web, criação, confirmação de Visitor ID/cartão, edição de nome/sobrenome/Remark, mudança de datas e grupo Vale→Serra pela API de update, confirmação do novo appointRecordId com o mesmo Visitor ID e nível VISITANTE_SERRA, cancelamento do agendamento e confirmação de Visitor Information preservado. O perfil e o histórico sintéticos foram removidos depois das verificações. Credenciais permaneceram no servidor e TLS foi validado pela CA configurada.
- O XAMPP já hospeda outros sistemas em `htdocs`; o deploy isolado preserva seu DocumentRoot e o VirtualHost 80/443. O certificado TLS atual é autoassinado e o repositório de certificados raiz do host não o contém. Para uso em navegadores, as estações precisam confiar numa autoridade apropriada ou usar certificado emitido por CA confiável. O [VirtualHost isolado na porta 8444](../deploy/xampp/apirenato-isolated-port.conf.example) e o instalador fazem backup, validam certificado/SAN/chave e sintaxe antes do restart, aplicam rollback e restringem firewall a `LocalSubnet`; o modo `-Update` mantém `httpd.conf` intacto.
- O projeto é implantado exclusivamente no XAMPP desta máquina. Os arquivos de implantação Docker foram removidos; não há etapa de container no fluxo operacional.
- O utilitário `python -m app.backup` cria snapshots consistentes do SQLite, confere integridade e aplica retenção; o backup diário ainda precisa ser agendado no host de produção.
- O `.env.example` usa cookies compatíveis com HTTP local; o XAMPP ativo usa HTTPS e `APP_SECURE_COOKIES=true`.

## 9. Critérios de aceite

- Usuário acessa o site de outra estação autorizada sem instalar ou compilar o aplicativo desktop.
- A primeira entrega permite cadastro/teste sem busca por apartamento; busca por UH fica explicitamente fora do escopo inicial.
- A criação gera uma única reserva e Visitor ID, e uma leitura posterior confirma os campos no HikCentral.
- Edição básica não exige reserva; mudança de datas edita somente o agendamento via endpoint dedicado e mantém o Visitor ID; cancelamento remove somente o agendamento.
- Falha de autenticação, token expirado, indisponibilidade, resposta incompleta e escrita incerta aparecem separadamente; reenvio não cria duplicidade.
- Segredos não chegam ao navegador e nenhuma operação depende de HTML automatizado ou controle do Chrome.

## Pendências após a homologação

- Busca por UH/apartamento na API de reservas não faz parte desta entrega; a consulta continua pelo código completo da reserva.
- Instalar a CA/certificado HTTPS confiável nas estações clientes e validar acesso de outra estação na rede autorizada.
- Agendar e verificar o backup diário do SQLite no host.
- Integrar o leitor ACR122U por PC/SC diretamente à interface, caso a estação não entregue os números como entrada de teclado. O app mantém o conteúdo do campo como texto e não converte o valor NFC.

# Bancadash JP no Railway

Precisa de uma conta em railway.com com um plano que permita volume (disco). Confira o preço no site.
Rode um comando por vez, no Terminal do Mac.

## 1. Instalar e entrar

    bash <(curl -fsSL railway.com/install.sh) -y

Feche o Terminal, abra de novo e rode:

    railway login

## 2. Enviar o sistema

    cd ~/Downloads/bancadash-jp
    railway init --name bancadash-jp
    railway up
    railway volume add --mount-path /data
    railway domain
    railway up

Se perguntar o serviço, escolha bancadash-jp. O `railway domain` mostra o seu link.
O último `railway up` faz o sistema reconhecer o link.

## 3. Levar seus dados atuais
Feche o Bancadash do Mac (Ctrl+C) e rode:

    python3 -c "import sqlite3,os; h=os.path.expanduser('~/Downloads/'); a=sqlite3.connect('file:'+h+'bancadash-novo/data/bancadash.sqlite3?mode=rw',uri=True); b=sqlite3.connect(h+'importar.sqlite3'); a.backup(b); b.close(); a.close()"
    railway volume files upload ~/Downloads/importar.sqlite3 /importar.sqlite3
    railway redeploy

Depois entre no link com o seu usuário e confira os lançamentos.

## 4. Conta do seu amigo
Abra o cadastro:

    railway variable set BANCADASH_SIGNUP=1

Depois que ele criar a conta, feche:

    railway variable set BANCADASH_SIGNUP=0

## Domínio próprio (opcional)

    railway domain banca.seudominio.com
    railway variable set BANCADASH_DOMAIN=banca.seudominio.com

Crie no painel do seu domínio os registros DNS que o Railway mostrar.
Depois disso, use só o domínio próprio (o link antigo passa a recusar o login).

## Cópia de segurança

    railway volume files download /bancadash.sqlite3 ~/Downloads/copia.sqlite3

Faça com o sistema sem uso. Guarde a cópia: ela contém todos os dados.

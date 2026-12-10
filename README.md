# AURA – AI for Understanding, Reasoning and Automation

Repository del **Proof of Concept (PoC)** di **AURA**, realizzato dal gruppo **5ive Stars** (Gruppo 5) per il capitolato C1 proposto da Vimar S.p.A., nel progetto didattico di Ingegneria del Software dell'Università degli Studi di Padova, A.A. 2026/2027.

## Il prodotto atteso

AURA permette a un servizio di intelligenza artificiale basato su LLM di interagire con un impianto domotico residenziale Vimar: l'utente chiede in linguaggio naturale, per esempio, lo stato di un ambiente o l'accensione di una luce, e il servizio AI esegue la richiesta sull'impianto.

Il cuore del progetto è un server MCP (Model Context Protocol), con il relativo client, che rende lo standard KNX IoT 3rd Party API (v2.1.0) utilizzabile dai servizi AI. L'accesso all'impianto avviene con l'account MyVimar dell'utente, tramite OAuth2.

Il capitolato prevede tre componenti:

1. un'infrastruttura cloud-ready basata su Docker e Docker Compose, che si avvia con un solo comando e si configura con un file di variabili d'ambiente;
2. il server MCP e il client MCP, che si interfacciano con le KNX IoT 3rd Party API;
3. un agente o modello AI esterno collegato al server MCP.

Il prodotto si prova con un kit portatile di impianto View Wireless fornito da Vimar.

## Stato del progetto

Il gruppo lavora alla prima revisione di avanzamento, la Requirements and Technology Baseline (RTB), prevista entro il 2027-01-15. Per la RTB realizza un Proof of Concept (PoC) sui casi base: accesso all'impianto, elenco degli impianti e stato di una luce.

Il PoC serve a dimostrare le tecnologie scelte ed è usa-e-getta: dopo la RTB il codice dell'MVP si scrive da zero nel repository `aura-mvp`, sulla base della Specifica Architetturale, senza riusare codice, test o configurazione di questo repository (Norme di Progetto, §2.2.2).

Oggi il server espone cinque strumenti in sola lettura: verifica dell'accesso, elenco degli impianti, elenco delle funzioni dell'impianto, elenco delle luci e stato di una luce. Funzionano sia sull'impianto simulato sia sull'impianto reale, tramite l'adattatore verso le KNX IoT 3rd Party API. I comandi (per esempio accendere una luce) non ci sono ancora.

## Tecnologie

- Python 3.14.
- FastMCP 4.2.0 per il server e il client MCP, con la versione fissata in `pyproject.toml`.
- httpx2 2.16.2 per le chiamate HTTP alle KNX IoT 3rd Party API (è già una dipendenza dell'SDK MCP).
- Docker e Docker Compose.
- pytest, pytest-cov e ruff per i test, la copertura e il controllo dello stile.

## Avvio del PoC

### Con Docker

```bash
docker compose up --build
```

Il server MCP risponde su `http://localhost:8000/mcp` e usa un impianto simulato con la disposizione del kit Vimar: quattro ambienti e tre luci. Per cambiare la configurazione si copia `config.env.example` in `config.env` e lo si modifica: `config.env` è escluso da git e dall'immagine Docker.

### Con l'impianto reale

1. Copiare `config.env.example` **fuori dalla cartella del progetto** (es. `$HOME/aura-config/config.env`) e impostare `AURA_BACKEND=knx`, `AURA_KNX_BASE_URL` e il metodo di accesso (token fisso, `client_credentials` o `authorization_code`, documentati nel file). Non copiare mai credenziali nel repository.
2. Avviare il server passando il file di configurazione:

```bash
AURA_CONFIG_FILE="$HOME/aura-config/config.env" docker compose up --build
```

#### Autenticazione OAuth2

Prima dell'avvio si può verificare `client_credentials` oppure completare una volta sola il login utente (`authorization_code`):

```bash
# Verifica con client_credentials (rinnovo automatico, nessun login interattivo)
AURA_CONFIG_FILE="$HOME/aura-config/config.env" docker compose run --rm aura aura-knx-login

# Login utente (authorization_code): pubblicare la porta di AURA_KNX_REDIRECT_URI (es. 5000)
AURA_CONFIG_FILE="$HOME/aura-config/config.env" docker compose run --rm -p 127.0.0.1:5000:5000 aura aura-knx-login
```

Con `authorization_code`, il comando stampa il link di login, riceve il redirect su `localhost` e salva il refresh token nel volume Docker `aura-state` (rinnovato automaticamente dal server; `aura-knx-logout` chiude la sessione).

#### Diagnosi rapida

- **URL base incompleto** (`"Elemento non trovato"`): ricavarlo da `/.well-known/knx` con `AURA_CONFIG_FILE="$HOME/aura-config/config.env" docker compose run --rm -T aura aura-knx-discover` (non condividere l'output: contiene l'URL reale).
- **Accesso e luci**: controllare con `aura-client call check_access`; se `list_lights` non trova luci, verificare i tipi esposti da `list_functions` e adattare `AURA_KNX_LIGHT_TYPES`.
- **Trace HTTP**: impostare `AURA_KNX_HTTP_TRACE=true` per vedere richieste e risposte complete in `docker compose logs aura` (i segreti compaiono solo come lunghezza, ma indirizzi e dati compaiono: non condividere i log e rimettere `false` a fine prova).

### Senza Docker, per lo sviluppo

Serve Python 3.14.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
aura-server
```

In un altro terminale, con lo stesso ambiente attivo, il client MCP da riga di comando chiama gli strumenti del server:

```bash
aura-client tools
aura-client call list_installations
aura-client call list_functions --arg installation_id=kit-demo
aura-client call list_lights --arg installation_id=kit-demo
aura-client call get_light_state --arg installation_id=kit-demo --arg light_id=luce-1
```

Senza Docker le variabili di `config.env` vanno esportate prima di avviare il server, per esempio con `set -a; source "$HOME/aura-config/config.env"; set +a`. Il login dell'utente, se serve, si fa con `aura-knx-login`, con `AURA_KNX_TOKEN_FILE` impostato in `config.env`: il link si apre da solo nel browser e il ritorno arriva da solo al comando.

### Controlli e test

```bash
ruff check .
ruff format --check .
pytest
```

`pytest` misura anche la copertura, delle righe e dei rami, e fallisce sotto il 75%, la soglia minima del capitolato. Le regole di ruff comprendono quelle delle norme di codifica (Norme di Progetto, §2.2.3), con la complessità ciclomatica entro 15. Gli stessi controlli, più la build dell'immagine Docker, li esegue la GitHub Action **CI** a ogni pull request; il riepilogo dell'esecuzione riporta le metriche del Piano di Qualifica: copertura delle righe (MPS-1) e dei rami (MPS-9), complessità massima (MPS-5) e avvisi di ruff (MPS-6).

## Struttura del codice

```
src/aura/
├── server.py         server MCP: gli strumenti esposti al servizio AI
├── gateway.py        interfaccia verso l'impianto, l'unica da cui dipende il server
├── fake_gateway.py   impianto simulato in memoria, per lo sviluppo e i test
├── knx_gateway.py    adattatore verso le KNX IoT 3rd Party API: impianti, funzioni, luci, stato
├── knx_client.py     client HTTP delle KNX IoT 3rd Party API: JSON:API, pagine, errori
├── knx_auth.py       token OAuth2: token fisso, client_credentials, refresh_token, login
├── knx_login.py      login dell'utente o prova di client_credentials (aura-knx-login), logout
├── login_receiver.py riceve da solo il ritorno del browser durante il login (niente copia e incolla)
├── knx_discover.py   diagnosi dell'URL base da /.well-known/knx (aura-knx-discover)
├── token_store.py    file del refresh token, per non rifare il login a ogni avvio
├── http_trace.py     traccia completa degli scambi HTTP, per il debug (AURA_KNX_HTTP_TRACE)
├── bootstrap.py      sceglie l'implementazione in base ad AURA_BACKEND
├── config.py         configurazione dalle variabili d'ambiente
├── domain.py         modello: impianti, funzioni, luci, stato delle luci
├── errors.py         errori del dominio
├── client.py         client MCP da riga di comando (aura-client)
├── terminal.py       messaggi dei comandi da riga di comando, attraverso il log
└── __main__.py       avvio del server (aura-server)
tests/                test con pytest (knx_api.py è un finto servizio KNX IoT per i test)
```

Il server riceve l'implementazione dell'impianto dall'esterno (dependency injection): per passare dall'impianto simulato a quello reale basta cambiare `AURA_BACKEND` in `config.env`.

L'adattatore segue la specifica pubblica KNX IoT 3rd Party API 2.1.0 di KNX Association (licenza MIT). Due limiti noti:

- secondo la specifica gli endpoint dei dati restituiscono insieme gli elementi di tutti gli impianti del servizio, quindi l'id dell'impianto serve solo a controllare che esista;
- con il login dell'utente il refresh token si rinnova solo quando serve un token nuovo: se il server resta inutilizzato più a lungo della durata della sessione decisa dal servizio, serve un nuovo login. Con `AURA_KNX_GRANT=client_credentials` il problema non c'è, ma tutti gli utenti di AURA vedono gli impianti del client e non i propri.

## Documentazione di progetto

La documentazione del gruppo è pubblicata nel repository [5ivestars/docs](https://github.com/5ivestars/docs) e sul sito https://5ivestars.github.io/docs/.

## Regole per chi contribuisce

- Le regole di lavoro del gruppo (rami, commit, pull request e verifica) sono definite nelle Norme di Progetto.
- Credenziali, token e dati di accesso all'impianto non vanno mai inseriti nel repository, né nel codice né nei commit: si configurano solo nel file di variabili d'ambiente, e il file con i valori reali resta escluso dal versionamento.

## Gruppo

5ive Stars – Gruppo 5: Niccolò Bassan, Sofia Bortolotto, Lorenzo Cisco, Enrico Esperti, Laura Granese, Alessandro Monni, Eric Vanzetto.

## Licenza

Il codice è distribuito con licenza MIT: vedi il file [LICENSE](LICENSE).

## Contatti

5ive.stars.swe@gmail.com

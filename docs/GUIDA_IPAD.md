# Guida rapida da iPad

Tutto si fa dal browser (Safari) e dall'app Telegram. Non serve un computer.

> **Aggiornamento del Codespace e passaggio al server**: la procedura blocco per blocco è in
> [MIGRAZIONE.md](MIGRAZIONE.md). Questa pagina resta il riferimento generale.

## 0. Credenziali (Codespaces Secrets)

ATLAS legge le credenziali **solo da variabili d'ambiente**, in un unico punto (`atlas/config.py`).
Nel Codespace le variabili si creano come **Codespaces Secrets**: GitHub → foto profilo → **Settings** →
**Codespaces** → **Secrets** → **New secret**, scegliendo il repository `Mdalbianco/Atlas` in
"Repository access". Nomi esatti:

| Nome | Obbligatorio | Valore |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | sì | token del bot da @BotFather |
| `TELEGRAM_CHAT_ID` | sì | il tuo ID numerico (da @userinfobot) |
| `TELEGRAM_ALLOWED_USERS` | sì | il tuo ID numerico (più ID separati da virgola) |
| `TELEGRAM_ADMIN_USERS` | consigliato | il tuo ID numerico (serve per /pausa, /riprendi, /chiudi, /config) |
| `KRAKEN_API_KEY`, `KRAKEN_API_SECRET` | no | solo per vedere il saldo reale con /saldo; chiave con il SOLO permesso "Query Funds" |

Dopo aver creato o modificato un secret il Codespace **va fermato e riavviato** (github.com/codespaces →
⋯ → Stop codespace, poi riaprirlo): i secret vengono letti solo all'avvio. Verifica con
`python -m atlas doctor`. Se manca qualcosa, ATLAS si ferma con un messaggio del tipo
"Manca TELEGRAM_BOT_TOKEN: aggiungila in GitHub → Settings → Codespaces → Secrets".
Il vecchio nome `TELEGRAM_TOKEN` non è più letto: ATLAS chiede di rinominarlo.

## A. Provare e sviluppare in GitHub Codespaces

1. Apri il repository su github.com → pulsante **Code** → **Codespaces** → apri il codespace sul branch
   `claude/atlas-crypto-trading-system-6ugata`.
2. Nel terminale del codespace:
   ```bash
   git pull
   pip install -r requirements-dev.txt
   python -m pytest              # deve finire con "passed"
   python -m atlas doctor        # verifica completa: paper, ordini bloccati, Kraken, Telegram, strategie
   python -m atlas cycle         # un ciclo con dati reali Kraken (paper)
   python -m atlas run           # bot Telegram + scheduler (si ferma se chiudi il codespace)
   ```
3. Il tuo `.env` resta solo nel codespace: non va mai committato (è in `.gitignore`).

> Se aggiorni da una versione precedente e ATLAS non parte con "Variabili ATLAS_* non riconosciute",
> correggi il nome indicato nel `.env`: è una protezione contro gli errori di battitura nei limiti di rischio.

## B. Attivare il funzionamento 24/7 (Google Cloud gratuito)

Scelta motivata in [HOSTING.md](HOSTING.md). Tempo: ~20 minuti.

1. **Crea la VM** su console.cloud.google.com (serve un account di fatturazione con carta: resta a 0 €
   solo rispettando esattamente questi parametri):
   - Compute Engine → Istanze VM → **Crea istanza**
   - Regione **us-central1** (o us-west1 / us-east1), tipo macchina **e2-micro**
   - Disco di avvio: **Ubuntu 24.04 LTS**, tipo **Disco permanente standard**, **30 GB**
   - Firewall: lascia tutto disattivato (ATLAS non riceve connessioni)
   - Fatturazione → Budget e avvisi → crea un budget di 1 € con avviso via email
2. **Apri il terminale**: nella lista delle VM premi **SSH** (si apre una finestra nel browser).
3. **Aggiungi memoria di swap** (consigliato con 1 GB di RAM, una sola volta):
   ```bash
   sudo fallocate -l 1G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ```
4. **Installa ATLAS**:
   ```bash
   sudo apt-get update && sudo apt-get install -y git
   git clone --branch claude/atlas-crypto-trading-system-6ugata https://github.com/Mdalbianco/Atlas.git ~/atlas
   bash ~/atlas/deploy/install.sh
   ```
   La prima esecuzione installa Docker e crea `~/atlas/.env`. Se compare "permission denied" su Docker,
   chiudi la finestra SSH, riaprila e rilancia lo stesso comando.
5. **Inserisci i segreti** direttamente sul server (non in chat, non su GitHub):
   ```bash
   nano ~/atlas/.env
   ```
   Compila `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ALLOWED_USERS`, `TELEGRAM_ADMIN_USERS`
   (gli stessi valori del `.env` di Codespaces). Salva con Ctrl+O, Invio, Ctrl+X.
6. **Avvia**: `bash ~/atlas/deploy/install.sh` → deve terminare con "ATLAS è attivo".
7. **Ferma la copia in Codespaces** se era in esecuzione: due bot con lo stesso token si contendono
   i messaggi (Telegram restituisce errore 409; ATLAS te lo segnala con un messaggio al massimo una volta all'ora).
   Per portare sul server anche lo storico dei portafogli segui [MIGRAZIONE.md](MIGRAZIONE.md), parte C.
8. Su Telegram invia `/status`: deve rispondere il server.

Da quel momento ATLAS gira anche con l'iPad spento, si riavvia da solo dopo crash o riavvii della VM
e salva un backup del database ogni giorno.

## B2. Avviso se ATLAS smette di funzionare (healthchecks.io, gratuito)

Un processo fermo non può mandare messaggi: per accorgersene serve un servizio esterno che riceve un
segnale da ATLAS a ogni ciclo (ogni 5 minuti) e ti avvisa quando smette di arrivare.

1. Su **healthchecks.io** crea un account gratuito (piano "Hobbyist").
2. **Add Check** → nome "ATLAS", **Period: 5 minutes**, **Grace: 20 minutes** → Save.
3. Copia l'indirizzo di ping del check (formato `https://hc-ping.com/…`).
4. In **Integrations** aggiungi l'email (già attiva) e, se vuoi, **Telegram**: segui le istruzioni a schermo
   (si apre il bot di healthchecks.io su Telegram, distinto dal tuo bot ATLAS).
5. Inserisci l'indirizzo in ATLAS come `ATLAS_HEARTBEAT_URL`:
   - sul server: nel file `~/atlas/.env` (`nano ~/atlas/.env`), poi `bash ~/atlas/deploy/update.sh`
     oppure `docker compose -f ~/atlas/deploy/docker-compose.yml up -d`;
   - nel Codespace: come Codespaces Secret con quel nome, poi riavvio del Codespace.
6. Verifica: dopo qualche minuto il check su healthchecks.io diventa verde ("up").

Cosa ricevi: un avviso se per 25 minuti non arrivano segnali (processo fermo, server spento, rete
assente) e subito se ATLAS segnala un problema esplicito (serie di cicli falliti). Quando fermi ATLAS
di proposito, metti in pausa il check (Pause) per non ricevere l'avviso.

**Riavvio automatico.** Oltre al riavvio dopo un crash, ATLAS ha un *watchdog*: se un ciclo resta
bloccato più di 20 minuti (`ATLAS_WATCHDOG_SECONDS`), ti avvisa su Telegram ("Riavvio automatico") e si
riavvia da solo sul server (Docker). Nel Codespace non c'è nessuno che lo riavvii: va rilanciato a mano.

## C. Manutenzione

| Operazione | Comando (nella finestra SSH) |
|---|---|
| Vedere i log | `docker compose -f ~/atlas/deploy/docker-compose.yml logs -f --tail 100` |
| Stato | `docker compose -f ~/atlas/deploy/docker-compose.yml exec atlas python -m atlas status` |
| Aggiornare (con ritorno automatico se qualcosa va storto) | `bash ~/atlas/deploy/update.sh` |
| Backup immediato verificato | `docker compose -f ~/atlas/deploy/docker-compose.yml exec atlas python -m atlas backup` |
| Diagnosi completa | `docker compose -f ~/atlas/deploy/docker-compose.yml exec atlas python -m atlas doctor` |
| Fermare | `docker compose -f ~/atlas/deploy/docker-compose.yml down` (i dati restano nel volume) |
| Ripartire da zero con 100 € virtuali | fermare, poi `docker volume rm deploy_atlas-data` e riavviare (cancella lo storico!) |

## D. Gestione da Telegram

Uso quotidiano: `/status`, `/posizioni`, `/performance`, `/mercato`, `/analisi BTC`.

| Comando | Cosa fa |
|---|---|
| `/start`, `/help` | elenco comandi |
| `/status` | stato, ultimo ciclo, capitale |
| `/saldo` | capitale simulato |
| `/prezzo BTC` | prezzo, spread, variazione 24h |
| `/watchlist` | coppie monitorate (admin: `add SOL`, `remove SOL`) |
| `/analisi BTC` | analisi completa con la decisione e i motivi, senza eseguire nulla |
| `/segnali` | ultime decisioni del portafoglio principale |
| `/mercato` | panoramica della watchlist |
| `/strategie` | strategie, stato di validazione, principale/ombra |
| `/diagnosi` | perché ogni strategia opera o non opera (motivi di rifiuto più frequenti, esiti delle uscite) |
| `/posizioni`, `/operazioni` | posizioni aperte e chiuse |
| `/performance` | statistiche del portafoglio principale |
| `/report` | stato + performance + confronto portafogli + proposte |
| `/rischio` | limiti e blocchi attivi |
| `/pausa`, `/riprendi` (admin) | sospende/riprende nuove operazioni; dopo un arresto serve `/riprendi conferma` |
| `/chiudi BTC` (admin) | chiude una posizione simulata |
| `/modalita`, `/config` (admin) | modalità (sempre PAPER) e configurazione senza segreti |

Notifiche automatiche: avvio, apertura/chiusura di posizioni del portafoglio principale, blocchi di
rischio (solo quando cambiano), arresti di sicurezza, errori ripetuti (dopo 5 cicli falliti), backup
falliti, riepilogo giornaliero (20:00 UTC) e report settimanale (domenica) con il confronto tra
portafogli e le sole proposte *nuove*.

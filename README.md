# Marina di Venezia — Notifiche Disponibilità Piazzole

Sistema automatico per monitorare la disponibilità delle piazzole su [booking.marinadivenezia.it](https://booking.marinadivenezia.it/) e ricevere notifiche istantanee su **Telegram**.

Gira **24/7 nel cloud gratuitamente** tramite **GitHub Actions** su repository **pubblico** (controllo ogni 10 minuti, senza tenere il PC acceso).

## Caratteristiche

- Interroga direttamente le API Scidoo di `booking.marinadivenezia.it` (ricerca standard con `2 Adulti` sotto `Piazzole`).
- Monitora una lista configurabile di **finestre generiche** (`window_start` / `window_end` con durata minima `min_nights`) oppure periodi (`checkin` / `checkout`) con tolleranza su arrivo e partenza, filtrando per **categorie specifiche** in [`config.yaml`](config.yaml):
  - `Piazzola ADRIA`
  - `Piazzola ALBA`
  - `Piazzola ALMAR`
  - `Piazzola SUPER`
  - `Piazzola Nest - New 2027`
- **Anti-spam sui cambi di stato**: salva lo stato tra le esecuzioni (`actions/cache`) e invia un messaggio Telegram raggruppato per categoria solo quando una combinazione di date:
  - passa da esaurita a **disponibile** (con numero di posti liberi, numeri piazzola, prezzo indicativo e link diretto con date precompilate), oppure
  - torna **esaurita**.
- **Avvisi errori persistenti**: invia una notifica Telegram solo dopo `3` errori consecutivi (e un avviso di ripristino quando torna operativo).

---

## Guida rapida alla configurazione

### 1. Crea il Bot Telegram
1. Su Telegram cerca **`@BotFather`**, avvialo e invia `/newbot`.
2. Segui le istruzioni e copia il **Bot Token** (es. `123456789:ABCdef...`).
3. Apri una chat con il tuo nuovo bot e premi **Avvia / Start** (altrimenti non può scriverti).
4. Per ottenere il tuo **`TELEGRAM_CHAT_ID`**:
   - scrivi un messaggio qualsiasi al tuo bot (es. `ciao`), poi apri nel browser `https://api.telegram.org/bot<IL_TUO_TOKEN>/getUpdates` e copia il valore numerico di `"chat":{"id": ...}` (oppure usa `@userinfobot`).

### 2. Modifica `config.yaml`
In [`config.yaml`](config.yaml) trovi già configurata la ricerca nella finestra **9–21 agosto 2027** per qualsiasi soggiorno di **almeno 8 notti** (15 combinazioni possibili) su `Piazzola ALMAR`, `Piazzola SUPER` e `Piazzola ADRIA`:

```yaml
categories:
  - "Piazzola ALMAR"
  - "Piazzola SUPER"
  - "Piazzola ADRIA"

periods:
  - name: "Agosto 2027 (9-21, min 8 notti)"
    window_start: "2027-08-09"
    window_end: "2027-08-21"
    min_nights: 8
    # max_nights: 12
```

In alternativa puoi anche usare un periodo puntuale con `checkin` / `checkout` (ed eventuali `checkin_tolerance_days` / `checkout_tolerance_days`). *(Lasciando `categories: []` vengono monitorate tutte le categorie sotto Piazzole.)*

### 3. Pubblica su un repository pubblico GitHub
1. Crea un nuovo repository **pubblico** su GitHub (es. `marina-venezia-notifier`).
2. Fai push di questa cartella sul repository:
   ```bash
   git init
   git add .
   git commit -m "Initial commit: Marina di Venezia notifier"
   git branch -M main
   git remote add origin https://github.com/<TUO_UTENTE>/marina-venezia-notifier.git
   git push -u origin main
   ```
3. Nel repository GitHub vai su **Settings → Secrets and variables → Actions → New repository secret** e aggiungi:
   - `TELEGRAM_BOT_TOKEN` → il token ottenuto da `@BotFather`
   - `TELEGRAM_CHAT_ID` → il tuo chat ID numerico

### 4. Verifica il funzionamento su GitHub
1. Vai nella scheda **Actions** del repository → **Check Marina di Venezia Availability**.
2. Clicca **Run workflow**:
   - prima con `test_telegram: true` per verificare che il bot ti scriva su Telegram;
   - poi con `dry_run: true` (o avvio normale) per verificare i risultati reali.
3. Da quel momento il workflow girerà automaticamente **ogni 10 minuti**.

> **Nota sulla regola dei 60 giorni di GitHub:** GitHub sospende automaticamente i workflow `schedule` nei repository che non ricevono commit per 60 giorni consecutivi. Se ricevi una mail da GitHub o noti che si è fermato dopo 2 mesi, ti basta cliccare **"Enable workflow"** nella tab Actions (o modificare una riga in `config.yaml`).

---

## Test in locale

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python main.py --config config.yaml --dry-run
```

Per provare anche l'invio reale su Telegram da locale:

```powershell
$env:TELEGRAM_BOT_TOKEN="il_tuo_token"
$env:TELEGRAM_CHAT_ID="il_tuo_chat_id"
python main.py --test-telegram
```

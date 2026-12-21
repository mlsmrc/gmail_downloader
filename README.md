# Gmail Downloader

Script in Python per collegarsi alla casella di posta Gmail via IMAP SSL e scaricare localmente gli allegati di tutte le email ricevute il giorno precedente (ieri).

---

## 📋 Prerequisiti e Configurazione Gmail

Google richiede l'uso di una **Password per le app** (*App Password*) per l'accesso IMAP:

1. Assicurati che **IMAP** sia abilitato nelle impostazioni di Gmail:
   - Apri Gmail > **Impostazioni** > **Inoltro e POP/IMAP** > seleziona **Attiva IMAP** > Salva modifiche.
2. Attiva la **Verifica in due passaggi** sul tuo account Google (se non già attiva).
3. Genera una Password per le app:
   - Vai su [https://myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
   - Crea una nuova password per le app (es. nome "Gmail Downloader").
   - Verrà generata una password a 16 caratteri.

---

## 🚀 Installazione

1. Clona o entra nella directory del progetto:
   ```bash
   cd /Users/marco/Documents/GitHub/gmail_downloader
   ```

2. (Opzionale) Installa le dipendenze:
   ```bash
   pip install -r requirements.txt
   ```
   *(Lo script funziona anche senza dipendenze esterne usando la libreria standard di Python).*

3. Crea il file `.env` a partire dal template:
   ```bash
   cp .env.example .env
   ```

4. Modifica il file `.env` inserendo la tua email e la password per le app:
   ```env
   GMAIL_USER=tua_email@gmail.com
   GMAIL_APP_PASSWORD=xxxx_xxxx_xxxx_xxxx
   ```

---

## ⚙️ Configurazione Etichette (`config.yaml`)

Definisci nel file [`config.yaml`](config.yaml) la cartella base comune (`base_dir`), le etichette gestite e le etichette da ignorare silenziosamente. **Ogni etichetta sotto `labels` è anche il percorso in cui vengono salvati gli allegati, a partire da `base_dir`**:

```yaml
# Cartella base comune per tutti i download
base_dir: "downloads"

# Etichette gestite: la chiave è l'etichetta Gmail e anche il path sotto base_dir
# (es. "ibm/stipendio" -> downloads/ibm/stipendio). Il valore è facoltativo e non viene usato.
labels:
  Fatture:
  Report:
  ibm/stipendio:

# Etichette da ignorare silenziosamente (non scaricate e non riportate come errore)
ignored_labels:
  - "Newsletter"
  - "Notifiche"
  - "Promozioni"
  - "Spam"
```

> **Sicurezza del path:** un'etichetta con percorso assoluto (`/etc/...`) o con `..` non viene usata (viene segnalato un errore nei log), per evitare di scrivere fuori da `base_dir`.
>
> **Ordine di Priorità:**
> 1. **`labels` (Priorità Massima):** Se un'email possiede un'etichetta mappata in `labels` (es. `Fatture`), i suoi allegati **verranno sempre scaricati** nella cartella configurata, anche se la stessa email contiene contemporaneamente un'altra etichetta presente in `ignored_labels` (es. `Newsletter`).
> 2. **`ignored_labels`:** Se nessuna etichetta è mappata in `labels`, ma l'email contiene almeno un'etichetta inclusa in `ignored_labels`, l'email viene **skippata silenziosamente** e **NON** comparirà tra le *Etichette non gestite*.
> 3. **Non gestite:** Se un'email non ha regole in `labels` e nessuna delle sue etichette appare in `ignored_labels`, viene segnalata a fine esecuzione nel report delle **Etichette non gestite**.

---

## 💻 Utilizzo

Esegui lo script (utilizzerà automaticamente `config.yaml` se presente):

```bash
python3 main.py
```

### Opzioni aggiuntive

- **Specificare un file di configurazione YAML alternativo**:
  ```bash
  python3 main.py --config /percorso/mio_config.yaml
  ```

- **Filtro etichette (Default: attivo)**:
  Di default lo script scarica solo le email del giorno prima che hanno **etichette/labels personalizzate** assegnate.
  
- **Specificare il numero di giorni da controllare** (`--days` / `-n`, default: `1` = solo ieri):
  ```bash
  # Controlla tutte le email degli ultimi 3 giorni
  python3 main.py --days 3

  # Controlla tutte le email dell'ultima settimana
  python3 main.py --days 7
  ```

- **Specificare una singola data specifica** (`--date` / `-d` formato `YYYY-MM-DD`):
  ```bash
  python3 main.py --date 2026-12-16
  ```

- **Includere tutte le email** (anche quelle senza etichette personalizzate):
  ```bash
  python3 main.py --all-emails
  ```

- **Specificare una cartella di output di default personalizzata**:
  ```bash
  python3 main.py --output-dir ./miei_allegati
  ```

- **Specificare un file `.env` personalizzato**:
  ```bash
  python3 main.py --env-file /percorso/mio_file.env
  ```

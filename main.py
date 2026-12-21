#!/usr/bin/env python3
"""
Gmail Attachment Downloader
Legge la casella di posta Gmail e scarica localmente gli allegati di tutte le email del giorno precedente (ieri).
"""

import argparse
from datetime import date, datetime, timedelta
import email
from email import policy
from email.header import decode_header
from email.message import EmailMessage
import imaplib
import logging
import os
from pathlib import Path
import re
import sys
from typing import List, Optional, Tuple

# Configurazione logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("gmail_downloader")


def load_env_file(filepath: Path) -> None:
    """Carica variabili d'ambiente da un file .env senza dipendenze esterne obbligatorie."""
    if not filepath.exists():
        return

    try:
        from dotenv import load_dotenv
        load_dotenv(filepath)
        return
    except ImportError:
        pass

    # Fallback semplice per parsing manuale .env
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip("\"'")
                if key and key not in os.environ:
                    os.environ[key] = val


def load_yaml_config(filepath: Path) -> dict:
    """Carica la configurazione delle etichette e cartelle da un file YAML."""
    if not filepath.exists():
        return {}

    try:
        import yaml

        with open(filepath, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            return data if isinstance(data, dict) else {}
    except ImportError:
        pass

    # Fallback semplice per parsing manuale YAML (blocchi labels: e ignored_labels:)
    config: dict = {"labels": {}, "ignored_labels": []}
    current_section = None
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            raw_line = line.strip()
            if not raw_line or raw_line.startswith("#"):
                continue
            if raw_line.startswith("labels:"):
                current_section = "labels"
                continue
            if raw_line.startswith("ignored_labels:") or raw_line.startswith("skip_labels:"):
                current_section = "ignored_labels"
                continue
            if current_section == "labels":
                if line.startswith("  ") or line.startswith("\t"):
                    if ":" in raw_line:
                        k, v = raw_line.split(":", 1)
                        config["labels"][k.strip().strip("\"'")] = v.strip().strip("\"'")
                    continue
                else:
                    current_section = None
            if current_section == "ignored_labels":
                if line.startswith("  ") or line.startswith("\t") or raw_line.startswith("-"):
                    val = raw_line.lstrip("-").strip().strip("\"'")
                    if val:
                        config["ignored_labels"].append(val)
                    continue
                else:
                    current_section = None
            if ":" in raw_line:
                k, v = raw_line.split(":", 1)
                config[k.strip().strip("\"'")] = v.strip().strip("\"'")
    return config


def label_to_path(label: str, base_dir: Optional[Path] = None) -> Optional[Path]:
    """
    Converte un'etichetta Gmail nel percorso di destinazione: l'etichetta stessa è il path
    relativo a base_dir (es. 'ibm/stipendio' -> base_dir/ibm/stipendio).
    Restituisce None se l'etichetta non è un percorso relativo sicuro (assoluto o con '..'),
    per impedire di scrivere fuori da base_dir.
    """
    relative = Path(label.strip())
    if not label.strip() or relative.is_absolute() or ".." in relative.parts:
        return None
    return base_dir / relative if base_dir else relative


def resolve_output_dir(
    email_labels: List[str],
    label_mapping: Optional[dict],
    base_dir: Optional[Path] = None,
) -> Tuple[Optional[Path], Optional[str]]:
    """
    Determina la directory di destinazione in base alle etichette dell'email.
    Restituisce (cartella_destinazione, etichetta_che_ha_fatto_match).
    Un'etichetta presente tra le chiavi di label_mapping è considerata gestita e la sua
    chiave è usata come path a partire da base_dir (il valore associato non viene usato).
    Se nessuna etichetta corrisponde alla configurazione, restituisce (None, None).
    """
    if label_mapping:
        normalized_mapping = {k.lower(): k for k in label_mapping}
        for label in email_labels:
            if label.lower() in normalized_mapping:
                orig_label = normalized_mapping[label.lower()]
                target = label_to_path(orig_label, base_dir)
                if target is None:
                    logger.error("Etichetta '%s' ignorata: non è un percorso relativo sicuro.", orig_label)
                    continue
                return target, orig_label
    return None, None


def sanitize_filename(filename: str) -> str:
    """Pulisce il nome file per prevenire directory traversal e caratteri non validi."""
    # Rimuove percorsi directory
    cleaned = os.path.basename(filename)
    # Rimuove caratteri non validi per i filesystem comuni
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", cleaned)
    # Rimuove spazi vuoti o caratteri di controllo iniziali/finali
    cleaned = cleaned.strip()
    return cleaned or "unnamed_attachment"


def decode_str(header_value: Optional[str]) -> str:
    """Decodifica un'intestazione email MIME (Subject, From, ecc.)."""
    if not header_value:
        return ""
    decoded_fragments = decode_header(header_value)
    result = []
    for fragment, encoding in decoded_fragments:
        if isinstance(fragment, bytes):
            try:
                result.append(fragment.decode(encoding or "utf-8", errors="replace"))
            except (LookupError, UnicodeDecodeError):
                result.append(fragment.decode("latin-1", errors="replace"))
        else:
            result.append(str(fragment))
    return "".join(result)


MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Etichette standard di sistema Gmail da escludere quando si cercano etichette personalizzate
SYSTEM_LABELS = {
    "\\inbox",
    "\\important",
    "\\starred",
    "\\draft",
    "\\drafts",
    "\\sent",
    "\\trash",
    "\\spam",
    "\\junk",
    "\\all",
    "\\archive",
    "\\flagged",
    "\\categorypersonal",
    "\\categorysocial",
    "\\categorypromotions",
    "\\categoryupdates",
    "\\categoryforums",
}


def format_imap_date(target_date: date) -> str:
    """Formatta la data nel formato standard IMAP (es. 16-Dec-2026)."""
    month_str = MONTHS_EN[target_date.month - 1]
    return f"{target_date.day:02d}-{month_str}-{target_date.year}"


def extract_gmail_labels(fetch_header: bytes) -> List[str]:
    """Estrae l'elenco delle etichette (labels) di Gmail dalla risposta IMAP FETCH X-GM-LABELS."""
    match = re.search(rb"X-GM-LABELS\s*\(([^)]*)\)", fetch_header, re.IGNORECASE)
    if not match:
        return []
    labels_raw = match.group(1).decode("utf-8", errors="replace")
    labels: List[str] = []
    # Estrae stringhe con virgolette o singoli token separati da spazi
    for token in re.findall(r'"([^"]*)"|(\S+)', labels_raw):
        label = token[0] if token[0] else token[1]
        if label:
            labels.append(label)
    return labels


def get_user_labels(all_labels: List[str]) -> List[str]:
    """Filtra e restituisce solo le etichette personalizzate utente (escludendo i tag di sistema Gmail come \\Inbox)."""
    return [
        lbl
        for lbl in all_labels
        if not lbl.startswith("\\") and lbl.lower() not in SYSTEM_LABELS and not lbl.lower().startswith("\\category")
    ]


class GmailAttachmentDownloader:
    """Gestore per il collegamento a Gmail via IMAP e download degli allegati."""

    def __init__(
        self,
        user: str,
        password: str,
        imap_server: str = "imap.gmail.com",
        imap_port: int = 993,
        output_dir: str = "downloads",
    ):
        self.user = user
        self.password = password
        self.imap_server = imap_server
        self.imap_port = imap_port
        self.output_dir = Path(output_dir)
        self.mail: Optional[imaplib.IMAP4_SSL] = None

    def connect(self) -> None:
        """Stabilisce la connessione IMAP SSL con Gmail."""
        logger.info("Connessione al server IMAP %s:%d...", self.imap_server, self.imap_port)
        self.mail = imaplib.IMAP4_SSL(self.imap_server, self.imap_port)
        self.mail.login(self.user, self.password)
        logger.info("Autenticazione riuscita per l'utente %s", self.user)

    def close(self) -> None:
        """Chiude la connessione IMAP."""
        if self.mail:
            try:
                self.mail.close()
            except Exception:
                pass
            try:
                self.mail.logout()
            except Exception:
                pass
            self.mail = None
            logger.info("Connessione IMAP chiusa.")

    def _save_attachments_from_message(
        self,
        msg: EmailMessage,
        destination_dir: Optional[Path] = None,
    ) -> List[Path]:
        """Estrae e salva su disco tutti gli allegati di un messaggio email nella cartella specificata."""
        downloaded_files: List[Path] = []
        attachment_counter = 1
        target_directory = destination_dir or self.output_dir
        target_directory.mkdir(parents=True, exist_ok=True)

        # Estrazione allegati tramite iter_attachments
        for part in msg.iter_attachments():
            filename = part.get_filename()
            if not filename:
                ext = part.get_content_type().split("/")[-1] or "bin"
                filename = f"allegato_{attachment_counter}.{ext}"

            filename = sanitize_filename(decode_str(filename))
            target_path = target_directory / filename

            # Se il file esiste già nella cartella di destinazione, non creiamo duplicati con suffissi
            if target_path.exists():
                logger.info("File già presente sul disco, salto: %s", target_path)
                downloaded_files.append(target_path)
                attachment_counter += 1
                continue

            payload = part.get_content()
            if isinstance(payload, str):
                target_path.write_text(payload, encoding=part.get_content_charset() or "utf-8")
            elif isinstance(payload, bytes):
                target_path.write_bytes(payload)
            else:
                payload_bytes = part.get_payload(decode=True)
                if isinstance(payload_bytes, (bytes, bytearray)):
                    target_path.write_bytes(payload_bytes)

            logger.info("Allegato scaricato: %s (%d bytes)", target_path, target_path.stat().st_size)
            downloaded_files.append(target_path)
            attachment_counter += 1

        # Fallback per messaggi che non usano iter_attachments (es. RFC vecchi / non conformi)
        if not downloaded_files:
            for part in msg.walk():
                if part.get_content_maintype() == "multipart":
                    continue
                content_disp = str(part.get("Content-Disposition", ""))
                filename = part.get_filename()
                if "attachment" in content_disp or filename:
                    if not filename:
                        filename = f"allegato_{attachment_counter}.bin"
                    filename = sanitize_filename(decode_str(filename))
                    target_path = target_directory / filename

                    if target_path.exists():
                        logger.info("File già presente sul disco, salto: %s", target_path)
                        downloaded_files.append(target_path)
                        attachment_counter += 1
                        continue

                    payload_bytes = part.get_payload(decode=True)
                    if isinstance(payload_bytes, (bytes, bytearray)):
                        target_path.write_bytes(payload_bytes)
                        logger.info("Allegato scaricato: %s (%d bytes)", target_path, target_path.stat().st_size)
                        downloaded_files.append(target_path)
                        attachment_counter += 1

        return downloaded_files

    def download_attachments(
        self,
        target_date: Optional[date] = None,
        days: int = 1,
        mailbox: str = "INBOX",
        require_labels: bool = True,
        label_mapping: Optional[dict] = None,
        ignored_labels: Optional[List[str]] = None,
        base_dir: Optional[Path] = None,
    ) -> Tuple[List[Tuple[dict, List[Path]]], List[dict]]:
        """
        Cerca le email ricevute (per data specifica o per gli ultimi N giorni),
        filtrando solo quelle che hanno etichette/labels, e scarica i relativi allegati
        nella cartella specifica associata all'etichetta (se configurata).

        :param target_date: Data specifica singola (se indicata ha precedenza su days).
        :param days: Numero di giorni precedenti da controllare (default: 1 = solo ieri).
        :param mailbox: Nome della casella IMAP (default: 'INBOX').
        :param require_labels: Se True, processa solo le email con etichette personalizzate.
        :param label_mapping: Dizionario le cui chiavi sono le etichette gestite; la chiave è usata come path da base_dir.
        :param ignored_labels: Lista di etichette da ignorare/skippare silenziosamente.
        :param base_dir: Cartella base comune per prefissare percorsi relativi.
        :return: Tupla contenente:
                 1. Lista di (email_info, lista_percorsi_allegati) per le email gestite con successo.
                 2. Lista di email_info per le email le cui etichette non sono gestite in config.yaml.
        """
        if not self.mail:
            raise RuntimeError("Non connesso al server IMAP. Chiamare connect() prima.")

        status, _ = self.mail.select(mailbox)
        if status != "OK":
            raise RuntimeError(f"Impossibile accedere alla casella '{mailbox}'")

        if target_date is not None:
            # Ricerca per singola data specifica
            imap_date_str = format_imap_date(target_date)
            logger.info(
                "Ricerca email del giorno %s (%s) nella casella '%s'...",
                target_date.strftime("%Y-%m-%d"),
                imap_date_str,
                mailbox,
            )
            status, messages = self.mail.search(None, "ON", imap_date_str)
            period_label = target_date.strftime("%Y-%m-%d")
        elif days <= 1:
            # Default: solo il giorno precedente (ieri)
            calc_date = date.today() - timedelta(days=1)
            imap_date_str = format_imap_date(calc_date)
            logger.info(
                "Ricerca email del giorno precedente %s (%s) nella casella '%s'...",
                calc_date.strftime("%Y-%m-%d"),
                imap_date_str,
                mailbox,
            )
            status, messages = self.mail.search(None, "ON", imap_date_str)
            period_label = f"{calc_date.strftime('%Y-%m-%d')} (Ieri)"
        else:
            # Ricerca per gli ultimi N giorni (a partire da N giorni fa)
            start_date = date.today() - timedelta(days=days)
            imap_date_str = format_imap_date(start_date)
            logger.info(
                "Ricerca email degli ultimi %d giorni (a partire dal %s [%s]) nella casella '%s'...",
                days,
                start_date.strftime("%Y-%m-%d"),
                imap_date_str,
                mailbox,
            )
            status, messages = self.mail.search(None, "SINCE", imap_date_str)
            period_label = f"ultimi {days} giorni (dal {start_date.strftime('%Y-%m-%d')})"

        if status != "OK" or not messages or not messages[0]:
            logger.warning("Nessuna email trovata per il periodo (%s) nella casella '%s'.", period_label, mailbox)
            return [], []

        msg_ids = messages[0].split()
        if not msg_ids:
            logger.warning("Nessuna email trovata per il periodo (%s) nella casella '%s'.", period_label, mailbox)
            return [], []

        logger.info("Trovate %d email per il periodo (%s).", len(msg_ids), period_label)

        results: List[Tuple[dict, List[Path]]] = []
        unhandled_emails: List[dict] = []

        for idx, msg_id in enumerate(msg_ids, start=1):
            try:
                status, msg_data = self.mail.fetch(msg_id, "(RFC822 X-GM-LABELS)")
            except Exception:
                status, msg_data = self.mail.fetch(msg_id, "(RFC822)")

            if status != "OK" or not msg_data or not msg_data[0]:
                continue

            fetch_header = msg_data[0][0] if isinstance(msg_data[0], tuple) and len(msg_data[0]) > 0 else b""
            all_labels = extract_gmail_labels(fetch_header if isinstance(fetch_header, bytes) else b"")
            user_labels = get_user_labels(all_labels)

            # Filtro labels: prendi solo quelle che hanno etichette personalizzate
            if require_labels and not user_labels:
                logger.info(
                    "[%d/%d] Salto email ID %s: nessuna etichetta personalizzata assegnata (etichette di sistema: %s)",
                    idx,
                    len(msg_ids),
                    msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id),
                    all_labels,
                )
                continue

            raw_email = msg_data[0][1]
            if not isinstance(raw_email, (bytes, bytearray)):
                continue
            msg = email.message_from_bytes(raw_email, policy=policy.default)

            subject = decode_str(str(msg.get("Subject", "")))
            sender = decode_str(str(msg.get("From", "")))
            date_str = str(msg.get("Date", ""))

            # PRIORITÀ 1: Verifica 'labels' -> se almeno un'etichetta ha una cartella mappata, l'email viene gestita e scaricata
            relevant_labels = user_labels if user_labels else all_labels
            target_dir, matched_label = resolve_output_dir(relevant_labels, label_mapping, base_dir=base_dir)

            email_info = {
                "id": msg_id.decode() if isinstance(msg_id, bytes) else str(msg_id),
                "from": sender,
                "subject": subject,
                "date": date_str,
                "labels": relevant_labels,
                "destination_dir": str(target_dir) if target_dir else None,
                "matched_label": matched_label,
            }

            labels_display = ", ".join(email_info["labels"]) if email_info["labels"] else "Nessuna"

            if target_dir is None:
                # PRIORITÀ 2: Se nessuna etichetta è mappata in 'labels', controlliamo 'ignored_labels'.
                # Se un'etichetta dell'email è presente in 'ignored_labels', l'email viene scartata e NON va in 'ETICHETTE NON GESTITE'.
                if ignored_labels:
                    normalized_ignored = {lbl.lower() for lbl in ignored_labels}
                    has_ignored_label = any(lbl.lower() in normalized_ignored for lbl in relevant_labels)
                    if has_ignored_label:
                        logger.info(
                            "[%d/%d] Email [ID: %s] | Da: %s | Etichette: [%s] -> Ignorata (presente in ignored_labels)",
                            idx,
                            len(msg_ids),
                            email_info["id"],
                            email_info["from"],
                            labels_display,
                        )
                        continue

                # PRIORITÀ 3: Altrimenti contiene solo etichette non censite: la registriamo come NON GESTITA
                logger.warning(
                    "[%d/%d] ETICHETTA NON GESTITA per email [ID: %s] | Da: %s | Data: %s | Etichette: [%s] | Oggetto: '%s' (Salto il download)",
                    idx,
                    len(msg_ids),
                    email_info["id"],
                    email_info["from"],
                    email_info["date"],
                    labels_display,
                    email_info["subject"],
                )
                unhandled_emails.append(email_info)
                continue

            logger.info(
                "[%d/%d] Controllo email [ID: %s] | Da: %s | Data: %s | Etichette: [%s] -> destinazione '%s' [Regola: '%s'] | Oggetto: '%s'",
                idx,
                len(msg_ids),
                email_info["id"],
                email_info["from"],
                email_info["date"],
                labels_display,
                target_dir,
                matched_label,
                email_info["subject"],
            )

            downloaded_files = self._save_attachments_from_message(msg, destination_dir=target_dir)
            if not downloaded_files:
                logger.info("Nessun allegato presente per l'email ID %s.", email_info["id"])

            results.append((email_info, downloaded_files))

        return results, unhandled_emails


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scarica localmente gli allegati delle email ricevute su Gmail filtrando per etichette."
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        default="downloads",
        help="Directory locale dove salvare gli allegati di default (default: downloads)",
    )
    parser.add_argument(
        "--env-file",
        "-e",
        default=".env",
        help="Percorso al file .env (default: .env)",
    )
    parser.add_argument(
        "--config",
        "-c",
        default="config.yaml",
        help="Percorso al file di configurazione YAML con le etichette gestite (default: config.yaml)",
    )
    parser.add_argument(
        "--days",
        "-n",
        type=int,
        default=1,
        help="Numero di giorni precedenti da controllare (default: 1, ovvero solo il giorno prima / ieri)",
    )
    parser.add_argument(
        "--date",
        "-d",
        default=None,
        help="Data specifica singola da controllare in formato YYYY-MM-DD (ha precedenza su --days)",
    )
    parser.add_argument(
        "--all-emails",
        action="store_true",
        help="Includi tutte le email, anche quelle senza etichette personalizzate",
    )

    args = parser.parse_args()

    # Carica configurazione da file .env se presente
    env_path = Path(args.env_file)
    if env_path.exists():
        load_env_file(env_path)

    gmail_user = os.environ.get("GMAIL_USER") or os.environ.get("EMAIL_USER")
    gmail_password = os.environ.get("GMAIL_APP_PASSWORD") or os.environ.get("EMAIL_PASSWORD")

    if not gmail_user or not gmail_password:
        logger.error(
            "Credenziali mancanti! Imposta le variabili d'ambiente GMAIL_USER e GMAIL_APP_PASSWORD "
            "o crea un file .env basandoti su .env.example."
        )
        sys.exit(1)

    # Carica configurazione YAML per le etichette se presente
    config_path = Path(args.config)
    yaml_config = load_yaml_config(config_path) if config_path.exists() else {}
    label_mapping = yaml_config.get("labels", {})
    ignored_labels = yaml_config.get("ignored_labels", []) or yaml_config.get("skip_labels", [])
    base_dir_str = yaml_config.get("base_dir") or yaml_config.get("base_output_dir")
    base_dir = Path(base_dir_str) if base_dir_str else Path(args.output_dir)

    if label_mapping:
        logger.info(
            "Caricata configurazione etichette da '%s' (Cartella base: '%s', %d regole mappate, %d ignorate):",
            config_path.name,
            base_dir,
            len(label_mapping),
            len(ignored_labels),
        )
        for lbl in label_mapping:
            full_dest = label_to_path(lbl, base_dir)
            if full_dest is None:
                logger.error("  - Etichetta '%s' NON valida come percorso (assoluto o con '..'): verrà ignorata", lbl)
            else:
                logger.info("  - Etichetta: '%s' -> '%s'", lbl, full_dest)
        if ignored_labels:
            logger.info("  - Ignorate: %s", ", ".join(ignored_labels))
    else:
        logger.warning(
            "Nessuna regola di etichette trovata in '%s'. "
            "Le email senza corrispondenza verranno segnalate come non gestite.",
            config_path.name,
        )

    target_date: Optional[date] = None
    if args.date:
        try:
            target_date = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            logger.error("Formato data non valido per --date ('%s'). Utilizzare YYYY-MM-DD.", args.date)
            sys.exit(1)

    if args.days < 1:
        logger.error("Il parametro --days deve essere un numero intero positivo (>= 1).")
        sys.exit(1)

    downloader = GmailAttachmentDownloader(
        user=gmail_user,
        password=gmail_password,
        output_dir=args.output_dir,
    )

    try:
        downloader.connect()

        require_labels = not args.all_emails

        results, unhandled_emails = downloader.download_attachments(
            target_date=target_date,
            days=args.days,
            mailbox="INBOX",
            require_labels=require_labels,
            label_mapping=label_mapping,
            ignored_labels=ignored_labels,
            base_dir=base_dir,
        )

        handled_count = len(results)
        total_attachments = sum(len(files) for _, files in results)
        emails_with_attachments = sum(1 for _, files in results if files)
        unhandled_count = len(unhandled_emails)

        if target_date:
            period_display = f"DEL {target_date.strftime('%Y-%m-%d')}"
        elif args.days == 1:
            yesterday_str = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
            period_display = f"DEL {yesterday_str} (Ieri)"
        else:
            start_date_str = (date.today() - timedelta(days=args.days)).strftime("%Y-%m-%d")
            period_display = f"DEGLI ULTIMI {args.days} GIORNI (dal {start_date_str})"

        print("\n" + "=" * 60)
        label_note = " (Solo con etichette)" if require_labels else " (Tutte le email)"
        print(f"RIASSUNTO CONTROLLO EMAIL {period_display}{label_note}:")
        print(f"  Email gestite con successo     : {handled_count}")
        print(f"  Email con allegati scaricati   : {emails_with_attachments}")
        print(f"  Totale allegati scaricati      : {total_attachments}")
        print(f"  Email con etichette NON GESTITE: {unhandled_count}")
        print("=" * 60)

        if results:
            print("\n📁 ALLEGATI SCARICATI:")
            for idx, (info, files) in enumerate(results, start=1):
                status_str = f"{len(files)} allegato/i" if files else "Nessun allegato"
                lbls = ", ".join(info.get("labels", [])) or "Nessuna"
                dest_dir = info.get("destination_dir")
                print(f"\n  [{idx}/{handled_count}] {info['subject']}")
                print(f"      Da          : {info['from']}")
                print(f"      Data        : {info['date']}")
                print(f"      Etichette   : [{lbls}]")
                print(f"      Destinazione: {dest_dir}")
                print(f"      Esito       : {status_str}")
                for f in files:
                    print(f"        -> {f.resolve()}")

        if unhandled_emails:
            print("\n" + "!" * 60)
            print("⚠️  ETICHETTE NON GESTITE (non presenti in config.yaml):")
            print("!" * 60)
            for idx, info in enumerate(unhandled_emails, start=1):
                lbls = ", ".join(info.get("labels", [])) or "Nessuna"
                print(f"  [{idx}] ID: {info['id']} | Da: {info['from']} | Data: {info['date']}")
                print(f"      Oggetto  : '{info['subject']}'")
                print(f"      Etichette: [{lbls}] -> Nessuna cartella associata in config.yaml")
            print("\n  👉 Per scaricare gli allegati di queste email, aggiungi le etichette")
            print("     e le relative cartelle di destinazione nel file config.yaml.")
            print("!" * 60)

        if not results and not unhandled_emails:
            print(f"Nessuna email trovata per il periodo {period_display}.")

        print("=" * 60 + "\n")

    except Exception as e:
        logger.error("Errore durante l'operazione: %s", e)
        sys.exit(1)
    finally:
        downloader.close()


if __name__ == "__main__":
    main()

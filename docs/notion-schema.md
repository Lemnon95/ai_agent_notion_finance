# Notion Finance Schema

Questa pagina documenta lo schema Notion usato dal bot Telegram finance.

## Pagina Finance

La pagina `Finance` contiene i database principali:

- `Transactions`: database delle transazioni salvate dal bot.
- `Outcome`: categorie di uscita.
- `Income`: categorie di entrata.
- `Accounts`: conti/strumenti finanziari.
- `Months`: riepiloghi mensili usati da Notion.

## Transactions

Proprieta richieste dal codice:

- `Name`: `title`
- `Amount`: `number`, formato euro
- `Date`: `date`
- `Account`: `relation` verso `Accounts`
- `Outcome`: `relation` verso `Outcome`
- `Income`: `relation` verso `Income`
- `Notes`: `rich_text`, opzionale ma supportata dal bot

Regole applicative:

- Una transazione deve avere `Account`.
- Una transazione deve avere `Outcome` oppure `Income`, mai entrambe.
- Il bot salva importi positivi; il significato entrata/uscita deriva dalla relation.
- I titoli delle pagine collegate sono la tassonomia runtime del bot.

## Accounts

Il bot legge i titoli dalla property `Name`. L'elenco reale si legge da Notion
(`make taxonomy-dump`) e non va copiato nei documenti; nei test si usa una tassonomia finta.

Property rilevate il 2026-12-03:

- `Name`: `title`
- `Starting Balance`: `number`. Saldo di partenza del conto. **Letto dal bot** per i risparmi
  liberi (vuoto = 0). La colonna e obbligatoria solo se `[free_savings]` e configurata.
- `Income`, `Outcome`: `rollup` (somma) di `Income Counter` / `Outcome Counter` delle transazioni.
- `Current Balance`: `formula` `Starting Balance - Outcome + Income`.
- `This Month Income`, `This Month Outcome`: `rollup` del mese corrente; `Balance Label`,
  `Cash Flow Label`, `Divider`: formule di sola visualizzazione.
- `Transactions`: relation inversa; `🗃️ Subscriptions`: relation.

Nel DB transazioni `Income Counter` vale `Amount` se la riga ha `Income` e non `Outcome`;
`Outcome Counter` il contrario; una riga con entrambe o con nessuna vale 0. Nessun filtro per data:
`Current Balance` conta anche le righe senza data e quelle con data futura.

Il bot **non legge** rollup e formule: per i risparmi liberi ricalcola il saldo con la stessa regola
dalle transazioni del conto, ma fino a oggi (vedi
[`financeguardian-design.md`](financeguardian-design.md#risparmio-libero)). Il valore coincide con
`Current Balance` a meno delle righe con data futura e delle righe non valide, che il bot segnala.

## Outcome

Esempi di categorie reali:

- Macro: `Wants`, `Needs`, `Savings`
- Specifiche: `Supermarket`, `Eating Out and Takeway`, `Bollette`, `Travel`, `Fun`,
  `Gifts & Donations`, `Prelievo`, `Risparmio`, `Other Outcome`

Il bot puo salvare una o due categorie outcome. Per le spese ordinarie preferisce
`[MACRO, SPECIFICA]`, ad esempio `["Needs", "Supermarket"]`.

## Income

Esempi di categorie reali:

- `Salary`
- `Gifts`
- `Prelievo`
- `Risparmio`
- `Other Income`

Il bot salva una sola categoria income.

## Property Dei DB Categorie (Rilevate Il 2026-11-30)

DB `Outcome`:

- `Name`: `title` (valore della tassonomia)
- `Budget`: `number`, euro. Limite mensile della categoria per FinanceGuardian. **Colonna
  obbligatoria** per il report (mancante o di altro tipo → report `UNKNOWN`, "dati in Notion non
  validi"); il valore vuoto vuol dire "nessun budget". Oggi valorizzato solo su alcune categorie; le macro `Wants`/`Needs` vengono ignorate dal motore e le categorie del
  vecchio sistema di risparmio sono legacy.
- `Spent This Month`: `rollup` (somma di una formula sulle transazioni del mese corrente)
- `Budget Label`, `Label`: `formula`, solo visualizzazione in Notion
- `Transactions`: `relation` inversa verso il DB principale

DB `Income`: `Name`, `Spent This Month`, `Label`, `Transactions`. Nessun `Budget`.

Il motore non usa ne rollup ne formule Notion per i calcoli: ricalcola tutto dalle transazioni.

## Categorie Con Significato Per Il Motore

- `Poker` (in `Outcome` e `Income`, dal 2026-11-30): solo gioco online. Depositi sui siti e
  tornei online in uscita, prelievi e vincite in entrata. Partite e tornei dal vivo restano
  `Wants, Fun` (vincite `Other Income`). Tipo `poker` nel ledger; muove la busta bankroll.
- `AI` (solo `Outcome`, dal 2026-11-30): ricariche di crediti per servizi AI a consumo (es.
  DeepSeek), salvate come `Wants, AI`. Gli abbonamenti mensili restano `Subscriptions`.
- `Apparamento` (in `Outcome` e `Income`, dal 2026-11-30): rettifica che allinea Notion al saldo
  reale di un conto, senza causale. Tipo `adjustment` nel ledger.
- `Risparmio` (account e categorie) e altre categorie di risparmio storiche: vecchio sistema, non
  piu usato; righe spesso senza `Account`. Tipo `legacy` nel ledger.

Le categorie si scelgono al salvataggio (LLM); il motore legge solo le etichette salvate. Come
l'utente registra davvero questi casi e la qualita dei dati storici sono nel file locale non
committato [`docs/private/user-finance-context.md`](private/user-finance-context.md).

## Accantonamenti (Buste Virtuali)

DB creato il 2026-11-30 sotto la pagina dei DB transazioni; letto in sola lettura dal motore
(passo 9) solo se `config/finance_rules.toml` contiene `[envelopes] database_id = "..."` (l'id
reale sta solo nel file locale). Modello e regole di calcolo in
[`financeguardian-design.md`](financeguardian-design.md#accantonamenti-buste-virtuali).

Tutte le colonne della tabella devono **esistere** nel DB (il gateway le verifica anche con il DB
vuoto, `ENVELOPE_PROPS` in `app/notion_gateway.py`), anche quando il **valore** e facoltativo;
fanno eccezione `Chiusa il` (la colonna puo mancare) e `Quota mensile` (solo visuale, non letta).
La colonna "Valore obbligatorio" riguarda le righe attive.

| Property | Tipo | Valore obbligatorio | Note |
|---|---|---|---|
| `Name` | `title` | si (righe attive) | piu righe con lo stesso nome (senza distinguere maiuscole) solo come cicli senza sovrapposizioni |
| `Tipo` | `select`: `accantonamento` / `bankroll` | si | al massimo un ciclo `bankroll` in corso, cicli bankroll senza sovrapposizioni |
| `Saldo iniziale` | `number` € | si | saldo a fine giornata del ribasamento |
| `Data saldo iniziale` | `date` | si | data del ribasamento; contano solo le righe con data successiva |
| `Importo previsto` | `number` € | con `Scadenza` | spesa attesa alla scadenza |
| `Scadenza` | `date` | no | senza scadenza serve la `Quota manuale` |
| `Periodicita (mesi)` | `number` intero | no | solo informativa (per il ribasamento manuale) |
| `Quota manuale` | `number` € | per un `accantonamento` senza `Scadenza` | vietata se c'e la scadenza e sul bankroll |
| `Quota mensile` | `formula` | — | solo visualizzazione: il motore non la legge, ricalcola la quota |
| `Parole chiave` | `rich_text` | no | separate da virgola, abbinate al `Name` delle transazioni a parola intera; vietate sul bankroll |
| `Attivo` | `checkbox` | si | le righe non attive vengono ignorate senza altri controlli (per righe create per errore) |
| `Chiusa il` | `date` | no (property facoltativa) | fine del ciclo: vuota = ciclo in corso. Se la property non esiste ogni riga e un ciclo in corso; se esiste deve essere `date` |

Ogni riga attiva e un **ciclo** della busta (dal 2026-12-02, regole in
[`financeguardian-design.md`](financeguardian-design.md#cicli-delle-buste-2026-12-02)): conta le
transazioni con data dopo `Data saldo iniziale` e, se chiusa, fino a `Chiusa il` inclusa; matura le
quote fino al mese di chiusura incluso.

Un ciclo e **in corso a oggi** se `Data saldo iniziale` e entro oggi e `Chiusa il` e vuota o
successiva a oggi (il giorno di chiusura il ciclo vecchio non e piu in corso).

**Ribasare una busta** (es. dopo il pagamento a scadenza, quando il report la segna "da ribasare"):
1. sulla riga attuale scrivere in `Chiusa il` la data del ribasamento (a fine giornata, dopo aver
   registrato i pagamenti del giorno);
2. **dopo** il passo 1, aprire `/report` del mese del ribasamento e leggere il saldo del ciclo
   vecchio (la riga con 🔒 "chiusa il ..."): e il saldo a fine giornata della chiusura. Non usare il
   saldo letto **prima** del passo 1 (il report conta fino a fine mese, quindi anche movimenti
   successivi) ne `/accantonamenti` (dal giorno di chiusura non mostra piu il ciclo vecchio);
3. creare una riga nuova con lo stesso `Name`, `Data saldo iniziale` = la data di chiusura,
   `Saldo iniziale` = il saldo del passo 2, nuova `Scadenza` e `Importo previsto` (o `Quota
   manuale`), stesse `Parole chiave`, `Attivo` spuntato.

Effetto sui report: i mesi **precedenti** a quello di chiusura non cambiano. Il report del mese di
chiusura mostra due cicli (il vecchio fino alla chiusura, il nuovo dopo) e i movimenti successivi
alla chiusura passano al ciclo nuovo. La quota del mese di chiusura resta al ciclo vecchio; il nuovo
matura dal mese dopo.

Per chiudere una busta che non serve piu basta il passo 1. Non usare `Attivo` per chiudere: una riga
non attiva sparisce anche dai mesi passati.

Una riga attiva incoerente (property mancante, tipo sconosciuto, numero non valido, scadenza senza
importo previsto, quota manuale insieme alla scadenza, `Chiusa il` prima della data saldo, due cicli
in corso o sovrapposti con lo stesso nome, lo stesso nome con `Tipo` diversi, due bankroll in corso
o sovrapposti) rende il report `UNKNOWN` con "Dati in Notion non validi" e il nome della busta.

## Trasferimenti

Notion rappresenta spesso un trasferimento tra account con due righe nello stesso database:

- riga `Outcome` sull'account di origine;
- riga `Income` sull'account di destinazione.

Esempio: `prelievo 100 euro da Hype`

- `Hype`, `Outcome = Prelievo`, `Amount = 100`
- `Contanti`, `Income = Prelievo`, `Amount = 100`

Il bot crea automaticamente due righe solo quando origine e destinazione sono chiare. Per frasi
ambigue crea una singola riga o passa al parser LLM.

## Note Per Sviluppo

- Non hardcodare la tassonomia come fonte di verita: leggerla da Notion.
- Se si rinominano property Notion, aggiornare `app/notion_gateway.py`.
- Se si aggiungono categorie, aggiornare eventualmente prompt e normalizzatore solo per migliorare
  il mapping; la validazione deve continuare a dipendere dalla tassonomia runtime.
- `Risparmio Car` non e una categoria attuale. `Risparmio` stesso e legacy: i nuovi accantonamenti
  seguono il modello delle buste (vedi `financeguardian-design.md`).

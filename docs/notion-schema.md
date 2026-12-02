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

| Property | Tipo | Obbligatoria | Note |
|---|---|---|---|
| `Name` | `title` | si (righe attive) | nome unico fra le buste attive (senza distinguere maiuscole) |
| `Tipo` | `select`: `accantonamento` / `bankroll` | si | al massimo un `bankroll` attivo |
| `Saldo iniziale` | `number` € | si | saldo a fine giornata del ribasamento |
| `Data saldo iniziale` | `date` | si | data del ribasamento; contano solo le righe con data successiva |
| `Importo previsto` | `number` € | con `Scadenza` | spesa attesa alla scadenza |
| `Scadenza` | `date` | no | senza scadenza serve la `Quota manuale` |
| `Periodicita (mesi)` | `number` intero | no | solo informativa (per il ribasamento manuale) |
| `Quota manuale` | `number` € | per un `accantonamento` senza `Scadenza` | vietata se c'e la scadenza e sul bankroll |
| `Quota mensile` | `formula` | — | solo visualizzazione: il motore non la legge, ricalcola la quota |
| `Parole chiave` | `rich_text` | no | separate da virgola, abbinate al `Name` delle transazioni a parola intera; vietate sul bankroll |
| `Attivo` | `checkbox` | si | le righe non attive vengono ignorate senza altri controlli |

Una riga attiva incoerente (property mancante, tipo sconosciuto, numero non valido, scadenza senza
importo previsto, quota manuale insieme alla scadenza, nomi duplicati, due bankroll) rende il report
`UNKNOWN`. L'errore interno nomina la busta, ma bot e `month_check` mostrano solo "Notion non
raggiungibile" (il dettaglio non arriva all'utente: punto aperto nel checkpoint).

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
